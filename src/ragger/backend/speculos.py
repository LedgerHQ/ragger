"""
Copyright 2022 Ledger SAS

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
"""

import select
import socket
from collections.abc import Generator
from contextlib import contextmanager
from copy import deepcopy
from io import BytesIO
from os import environ, urandom
from pathlib import Path
from re import match
from time import sleep, time
from typing import TypeVar

from ledgered import binary
from ledgered.devices import Device
from mnemonic import Mnemonic
from PIL import Image
from speculos.client import (
    ApduException,
    ApduResponse,
    SpeculosClient,
    screenshot_equal,
)
from speculos.mcu.seproxyhal import TICKER_DELAY

from ragger.error import ExceptionRAPDU, StatusWords
from ragger.logger import get_default_logger
from ragger.utils import RAPDU, Crop

from .interface import BackendInterface, GraphicalLibrary

STARTING_RANGE = 7000
# Each pytest-xdist worker draws its ports from its own block, so parallel workers never collide.
XDIST_PORTS_START = 10000
XDIST_PORTS_PER_WORKER = 100
T = TypeVar("T", bound="SpeculosBackend")


def _xdist_worker_ports_start() -> int | None:
    """Return the first port of the current pytest-xdist worker block, or None outside xdist."""
    worker = environ.get("PYTEST_XDIST_WORKER", "")
    if not worker.startswith("gw") or not worker[2:].isdigit():
        return None
    return XDIST_PORTS_START + int(worker[2:]) * XDIST_PORTS_PER_WORKER


def _is_port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("localhost", port)) == 0


def _get_unused_port_from(starting_port: int) -> int:
    while _is_port_in_use(starting_port):
        starting_port += 1
    return starting_port


def raise_policy_enforcer(function):

    def decoration(self: "SpeculosBackend", *args, **kwargs) -> RAPDU:
        # Catch backend raise
        try:
            rapdu: RAPDU = function(self, *args, **kwargs)
        except ApduException as error:
            rapdu = RAPDU(error.sw, error.data)

        self.apdu_logger.info("<= %s%4x", rapdu.data.hex(), rapdu.status)

        if self.is_raise_required(rapdu):
            raise ExceptionRAPDU(rapdu.status, rapdu.data)
        else:
            return rapdu

    return decoration


class SpeculosBackend(BackendInterface):
    _DEFAULT_API_PORT = 5000
    _ARGS_KEY = "args"
    _ARGS_API_PORT_KEY = "--api-port"
    _ARGS_APDU_PORT_KEY = "--apdu-port"

    def __init__(
        self,
        application: Path,
        device: Device,
        log_apdu_file: Path | None = None,
        coverage_trace_dir: Path | None = None,
        **kwargs,
    ):
        super().__init__(device=device, log_apdu_file=log_apdu_file)
        # ELF and trace directory used for firmware C coverage (see
        # ragger.utils.coverage). Coverage is off unless a trace dir is given.
        self._application = Path(application)
        self._coverage_trace_dir = coverage_trace_dir
        self._coverage_device_name = device.name
        # crafting Speculos arguments
        args: list[str] = []
        speculos_args: list = kwargs.get(self._ARGS_KEY, list())
        if not isinstance(speculos_args, list):
            raise TypeError(f"'{self._ARGS_KEY}' ({speculos_args}) keyword argument must be a list of arguments")
        # Inferring the API port
        if self._ARGS_API_PORT_KEY in speculos_args:
            index = speculos_args.index(self._ARGS_API_PORT_KEY)
            self._api_port = int(speculos_args[index + 1])
        else:
            self._api_port = _get_unused_port_from(_xdist_worker_ports_start() or self._DEFAULT_API_PORT)
            args.extend([self._ARGS_API_PORT_KEY, str(self._api_port)])
        # Inferring the APDU port
        if self._ARGS_APDU_PORT_KEY in speculos_args:
            index = speculos_args.index(self._ARGS_APDU_PORT_KEY)
            self._apdu_port = int(speculos_args[index + 1])
        else:
            self._apdu_port = _get_unused_port_from(self._api_port + 1)
            args.extend([self._ARGS_APDU_PORT_KEY, str(self._apdu_port)])
        speculos_args.extend(args)
        kwargs[self._ARGS_KEY] = speculos_args

        # SDK graphic library used by the App, retrieved from the elf sections
        self.sdk_graphics: GraphicalLibrary | None = None
        if Path(application).is_file():
            # test just for the unit-test to pass.
            # In real life, the application is the path to the elf file, always present
            bin_data = binary.LedgerBinaryApp(application)
            self.sdk_graphics = GraphicalLibrary.from_string(bin_data.sections.sdk_graphics)
            # Speculos emulates the device the elf was built for
            target = bin_data.sections.target
            if target is None:
                raise ValueError(f"'{application}' has no 'ledger.target' section, its device model is unknown")
            if target != device.name and target not in device.names:
                raise ValueError(f"'{application}' was built for '{target}', not for '{device.name}'")

        self.logger.info("Speculos binary: '%s'", application)
        self.logger.info("SDK Library: '%s'", self.sdk_graphics)
        self.logger.info("Speculos options: '%s'", " ".join(kwargs[self._ARGS_KEY]))
        self._client: SpeculosClient = SpeculosClient(app=str(application), api_url=self.url, **kwargs)
        self._pending: ApduResponse | None = None
        self._pending_async_response: ApduResponse | None = None
        self._last_screenshot: BytesIO | None = None
        self._home_screenshot: BytesIO | None = None
        self._ticker_paused_count = 0
        self._apdu_timeout = 0.3

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._api_port}"

    @property
    def apdu_timeout(self) -> float:
        return self._apdu_timeout

    @apdu_timeout.setter
    def apdu_timeout(self, value: float) -> None:
        self._apdu_timeout = value

    def _check_async_error(self) -> None:
        """Check for async APDU errors and raise if present."""
        if self._pending_async_response is not None and self._last_async_response is None:
            if has_data_available(self._pending_async_response, timeout=0):
                self.logger.info("[Ragger] Early async data available, retrieving it now.")
                # This will raise ExceptionRAPDU immediately if status != 9000
                self._last_async_response = self._get_last_async_response(self._pending_async_response)

    def _retrieve_client_screen_content(self) -> dict:
        raw_content = self._client.get_current_screen_content()
        # Keep only text events
        # This removes events such as: {'text': ' ', 'x': 0, 'y': 464}
        # They probably comes from long press progress bar on Stax/Flex
        # and if not removed they falsely make wait_for_screen_change
        # consider screen as changed when screen text didn't and that's
        # what we want here.
        events = []
        for event in raw_content.get("events", []):
            if event.get("text", "").strip():
                events.append(event)
        return {"events": events}

    def pause_ticker(self) -> None:
        if self._ticker_paused_count == 0:
            self._client.ticker_ctl("pause")
        self._ticker_paused_count += 1

    def resume_ticker(self) -> None:
        self._ticker_paused_count -= 1
        if self._ticker_paused_count == 0:
            self._client.ticker_ctl("resume")
        if self._ticker_paused_count < 0:
            raise RuntimeError("Ticker resume called more times than pause")

    def send_tick(self) -> None:
        self._client.ticker_ctl("single-step")

    def __enter__(self) -> "SpeculosBackend":
        self.logger.info(f"Starting {self.__class__.__name__} stream")
        # Enable QEMU tracing before Speculos spawns it: the env vars are
        # inherited by the QEMU process (Speculos uses Popen without env).
        if self._coverage_trace_dir is not None:
            from ragger.utils import coverage

            coverage.enable(self._coverage_device_name, self._application, self._coverage_trace_dir)
        self._client.__enter__()

        # Wait until some text is displayed on the screen.
        start = time()
        while not self._retrieve_client_screen_content()["events"]:
            # Send a ticker event and let the app process it
            sleep(0.1)
            if time() - start > 20.0:
                raise TimeoutError("Timeout waiting for screen content upon Ragger Speculos Instance start")

        self._last_screenshot = BytesIO(self._client.get_screenshot())

        # Save current screenshot as _home_screenshot.
        self._home_screenshot = self._last_screenshot

        return self

    def __exit__(self, *args):
        self._client.__exit__(*args)

    def handle_usb_reset(self) -> None:
        pass

    def send_raw(self, data: bytes = b"") -> None:
        self.apdu_logger.info("=> %s", data.hex())
        self._pending = ApduResponse(self._client._apdu_exchange_nowait(data))

    @raise_policy_enforcer
    def receive(self) -> RAPDU:
        if self._pending is None:
            raise RuntimeError("No pending APDU to receive")
        result = RAPDU(StatusWords.SWO_SUCCESS, self._pending.receive())
        return result

    @raise_policy_enforcer
    def exchange_raw(self, data: bytes = b"", tick_timeout: int = 5 * 60 * 10) -> RAPDU:
        self.apdu_logger.info("=> %s", data.hex())
        return RAPDU(
            StatusWords.SWO_SUCCESS,
            self._client._apdu_exchange(data, tick_timeout=tick_timeout),
        )

    @raise_policy_enforcer
    def _get_last_async_response(self, response) -> RAPDU:
        return RAPDU(StatusWords.SWO_SUCCESS, response.receive())

    @contextmanager
    def exchange_async_raw(self, data: bytes = b"") -> Generator[bool, None, None]:
        self.apdu_logger.info("=> %s", data.hex())
        # Reset state for this new async exchange
        self._last_async_response = None
        with self._client.apdu_exchange_nowait(cla=data[0], ins=data[1], p1=data[2], p2=data[3], data=data[5:]) as response:
            self._pending_async_response = response
            self._async_exchange_pending = True
            try:
                yield has_data_available(response, timeout=self.apdu_timeout)
                # Only retrieve if not already retrieved by _check_async_error during navigation
                if self._last_async_response is None:
                    self._last_async_response = self._get_last_async_response(response)
            finally:
                # Clear pending async response flag in all cases
                self._pending_async_response = None
                self._async_exchange_pending = False

    def right_click(self) -> None:
        self._client.press_and_release("right")

    def left_click(self) -> None:
        self._client.press_and_release("left")

    def both_click(self) -> None:
        self._client.press_and_release("both")

    def finger_touch(self, x: int = 0, y: int = 0, delay: float = 0.1) -> None:
        self._client.finger_touch(x, y, delay=delay)

    def finger_swipe(self, x: int = 0, y: int = 0, direction: str = "left", delay: float = 0.1) -> None:
        self._client.finger_swipe(x, y, direction=direction, delay=delay)

    def _save_screen_snapshot(self, snap: BytesIO, path: Path) -> None:
        self.logger.info(f"Saving screenshot to image '{path}'")
        img = Image.open(snap)
        img.save(path)

    def compare_screen_with_snapshot(
        self,
        golden_snap_path: Path,
        crop: Crop | None = None,
        tmp_snap_path: Path | None = None,
        golden_run: bool = False,
    ) -> bool:
        snap = BytesIO(self._client.get_screenshot())

        # Save snap in tmp folder.
        # It allows the user to access the screenshots in case of comparison failure
        if tmp_snap_path:
            self._save_screen_snapshot(snap, tmp_snap_path)

        # Allow to generate golden snapshots
        if golden_run:
            self._save_screen_snapshot(snap, golden_snap_path)

        if crop is not None:
            return screenshot_equal(
                f"{golden_snap_path}",
                snap,
                left=crop.left,
                upper=crop.upper,
                right=crop.right,
                lower=crop.lower,
            )
        else:
            return screenshot_equal(f"{golden_snap_path}", snap)

    def get_current_screen_content(self) -> dict:
        return self._retrieve_client_screen_content()

    def compare_screen_with_text(self, text: str) -> bool:
        logger = get_default_logger()
        logger.debug(f"Looking for pattern '{text}' in current screen")
        for event in self._retrieve_client_screen_content()["events"]:
            event_text = event.get("text", "")
            logger.debug(f"Candidate event text '{event_text}'")
            if match(text, event_text):
                return True
        return False

    def _wait_for_text_on_screen_or_not(self, should_be_on_screen: bool, text: str, timeout: float = 10.0) -> None:
        endtime = time() + timeout
        # Only manual ticks sent by compare_screen_with_text in this function because
        # we don't want a desync between screen and events
        self.pause_ticker()
        # Save current snapshot in case its content already matches and we never
        # call wait_for_screen_change
        self._last_screenshot = BytesIO(self._client.get_screenshot())
        while True:
            if self.compare_screen_with_text(text) == should_be_on_screen:
                self.resume_ticker()
                return
            else:
                self.wait_for_screen_change(endtime - time())

    def wait_for_text_on_screen(self, text: str, timeout: float = 10.0) -> None:
        self._wait_for_text_on_screen_or_not(True, text, timeout)

    def wait_for_text_not_on_screen(self, text: str, timeout: float = 10.0) -> None:
        self._wait_for_text_on_screen_or_not(False, text, timeout)

    def wait_for_screen_change(self, timeout: float = 10.0) -> None:
        screenshot = BytesIO(self._client.get_screenshot())
        for _ in range(int(timeout / TICKER_DELAY)):
            if not screenshot_equal(screenshot, self._last_screenshot):
                # An application answers an APDU before displaying its status screen: check the
                # answer here too, or an error would be missed when the new screen is seen first.
                self._check_async_error()
                break

            # Check for async APDU errors before sending a tick. This ensures that if the
            # application has already refused the APDU (e.g., due to an error), we detect and raise
            # the error immediately instead of waiting for a screen change that will never occur.
            # This makes navigation robust and prevents hanging.
            self._check_async_error()

            # Send a ticker event and let the app process it
            self.send_tick()
            screenshot = BytesIO(self._client.get_screenshot())
        else:
            raise TimeoutError("Timeout waiting for screen change")

        # Update self._last_screenshot to use it as reference for next calls
        self._last_screenshot = screenshot

    def update_reference_screen(self) -> None:
        """
        Use the current screen as reference for the next screen change, without waiting.

        :return: None
        :rtype: NoneType
        """
        self._check_async_error()
        self._last_screenshot = BytesIO(self._client.get_screenshot())

    def wait_for_home_screen(self, timeout: float = 10.0) -> None:
        if screenshot_equal(self._last_screenshot, self._home_screenshot):
            return

        endtime = time() + timeout
        while True:
            self.wait_for_screen_change(endtime - time())
            if screenshot_equal(self._last_screenshot, self._home_screenshot):
                return

    @classmethod
    def clean_args(cls: type[T], speculos_args: list) -> None:
        logger = get_default_logger()
        for argument in [cls._ARGS_APDU_PORT_KEY, cls._ARGS_API_PORT_KEY]:
            if argument in speculos_args:
                logger.warning("'%s' argument is ignored on batch mode", argument)
                index = speculos_args.index(argument)
                # popping argument and its value
                speculos_args.pop(index)
                speculos_args.pop(index)

    @classmethod
    def batch(
        cls: type[T],
        application: Path,
        device: Device,
        number: int,
        *args,
        different_seeds: bool = True,
        different_rng: bool = True,
        different_private: bool = True,
        different_attestation: bool = False,
        **kwargs,
    ) -> list["SpeculosBackend"]:
        logger = get_default_logger()
        logger.info("Request to spawn %d Speculos instances of '%s'", number, application)
        worker_ports_start = _xdist_worker_ports_start()
        if worker_ports_start is None:
            test_port = STARTING_RANGE
        else:
            test_port = worker_ports_start + XDIST_PORTS_PER_WORKER // 2
        result: list[SpeculosBackend] = list()
        while len(result) < number:
            tmp_kwargs = deepcopy(kwargs)
            api_port = _get_unused_port_from(test_port)
            apdu_port = _get_unused_port_from(api_port + 1)
            logger.info(
                "Instance %d ports: %d (API) and %s (APDU)",
                len(result) + 1,
                api_port,
                apdu_port,
            )
            test_port = apdu_port + 1
            additional_args = [
                cls._ARGS_API_PORT_KEY,
                str(api_port),
                "--apdu-port",
                str(apdu_port),
            ]
            if different_seeds:
                additional_args.extend(["--seed", Mnemonic("english").generate(strength=256)])
            if different_rng:
                additional_args.extend(["--deterministic-rng", f"{apdu_port}{api_port}"])
            if different_private:
                additional_args.extend(["--user-private-key", urandom(32).hex()])
            if different_attestation:
                additional_args.extend(["--attestation-key", urandom(32).hex()])
            if "args" in tmp_kwargs:
                existing_args = tmp_kwargs.pop("args")
                cls.clean_args(existing_args)
                additional_args = existing_args + additional_args
            tmp_kwargs["args"] = additional_args
            logger.info("Args: %s", tmp_kwargs["args"])
            result.append(cls(application, device, *args, **tmp_kwargs))
        return result


def has_data_available(response: ApduResponse, timeout: float = 0) -> bool:
    """Check if data is available without blocking by peeking at the socket"""
    sock = response.response.raw._original_response.fp.raw._sock
    if sock:
        ready, _, _ = select.select([sock], [], [], timeout)
        return len(ready) > 0
    return False
