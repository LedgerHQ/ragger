import logging
import os
import warnings
from collections.abc import Generator
from dataclasses import fields
from pathlib import Path

import pytest
from ledgered.devices import Device, Devices
from ledgered.manifest import Manifest

from ragger.backend import (
    BackendInterface,
    LedgerCommBackend,
    LedgerWalletBackend,
    SpeculosBackend,
)
from ragger.error import ExceptionRAPDU, MissingElfError, StatusWords
from ragger.firmware import Firmware
from ragger.logger import init_loggers, standalone_conf_logger
from ragger.navigator import (
    ManualNavigator,
    NanoNavigator,
    NavigateWithScenario,
    Navigator,
    TouchNavigator,
)
from ragger.utils import (
    find_application,
    find_library_application,
    find_project_root_dir,
)
from ragger.utils.misc import (
    exit_current_app,
    get_current_app_name_and_version,
    open_app_from_dashboard,
)
from ragger.utils.structs import RAPDU

from . import configuration as conf

BACKENDS = ["speculos", "ledgercomm", "ledgerwallet"]

DEVICES = [device.name for device in Devices()] + ["all", "all_nano", "all_eink"]

# Directory (under the pytest root) where QEMU coverage traces are written.
COVERAGE_TRACE_ROOT = ".ragger_coverage"


def pytest_addoption(parser):
    parser.addoption("--device", choices=DEVICES, required=True)
    parser.addoption("--backend", choices=BACKENDS, default="speculos")
    parser.addoption("--no-nav", action="store_true", default=False, help="Disable the navigation")
    parser.addoption(
        "--display",
        action="store_true",
        default=False,
        help="Pops up a Qt interface displaying either the emulated device (Speculos "
        "backend) or the expected screens and actions (physical backend)",
    )
    parser.addoption(
        "--golden_run",
        action="store_true",
        default=False,
        help="Do not compare the snapshots during testing, but instead save the live "
        "ones. Will only work with 'speculos' as the backend",
    )
    parser.addoption(
        "--pki_prod",
        action="store_true",
        default=False,
        help="Have Speculos accept prod PKI certificates instead of test",
    )
    parser.addoption(
        "--log_apdu_file",
        action="store",
        default=None,
        nargs="?",
        const="apdu.log",
        help="Log the APDU in a file. If no pattern provided, uses 'apdu_xxx.log'.",
    )
    parser.addoption("--seed", action="store", default=None, help="Set a custom seed")
    parser.addoption(
        "--api-level",
        type=int,
        default=None,
        help="Set the API level used by Speculos. Only needed when the application is built from "
        "the SDK master branch, otherwise it is read from the application binary.",
    )
    parser.addoption(
        "--ignore-missing-binaries",
        action="store_true",
        default=False,
        help="Skip tests instead of failing when application binaries are missing",
    )
    parser.addoption(
        "--get-stack-consumption",
        action="store_true",
        default=False,
        help="Send APDUs to measure stack consumption. Based on CLA=0xB0, INS=0x57.",
    )
    # Always allow "default" even if application conftest does not define it
    allowed_setups = conf.OPTIONAL.ALLOWED_SETUPS
    if "default" not in allowed_setups:
        allowed_setups.insert(0, "default")
    parser.addoption(
        "--setup",
        action="store",
        default="default",
        help="Specify the setup fixture (e.g., 'prod_build')",
        choices=allowed_setups,
    )
    parser.addoption(
        "--coverage",
        action="store_true",
        default=False,
        help="Trace the app inside Speculos/QEMU and, at the end of the session, "
        "emit an lcov firmware coverage file (speculos backend only). The app must "
        "be built with debug symbols.",
    )
    parser.addoption(
        "--coverage_output",
        action="store",
        default="coverage.info",
        help="Output lcov file for --coverage (default: 'coverage.info'). With "
        "several devices, one file per device is written as '<stem>-<device>.info'. "
        "An HTML report ('<stem>_html/') is also rendered if 'genhtml' is installed.",
    )
    parser.addoption(
        "--coverage_exclude",
        action="append",
        default=None,
        help="Exclude matching source paths (repo-relative) from --coverage, e.g. a "
        "vendored submodule '--coverage_exclude ethereum-plugin-sdk'. Repeatable, and "
        "each value may be a comma-separated list. Patterns match a path, a leading "
        "directory of it, or an fnmatch glob.",
    )


@pytest.fixture(scope="session")
def navigation(pytestconfig):
    return not pytestconfig.getoption("no_nav")


@pytest.fixture(scope="session")
def backend_name(pytestconfig):
    return pytestconfig.getoption("backend")


@pytest.fixture(scope="session")
def display(pytestconfig):
    return pytestconfig.getoption("display") or pytestconfig.getoption("no_nav")


@pytest.fixture(scope="session")
def golden_run(pytestconfig):
    return pytestconfig.getoption("golden_run")


@pytest.fixture(scope=conf.OPTIONAL.BACKEND_SCOPE)
def log_apdu_file(request, pytestconfig, full_test_name: str):
    filename = pytestconfig.getoption("log_apdu_file")
    if filename is None:
        return None

    path = Path(filename)
    # Get nb of collected tests to be executed
    collected_items = len(request.session.items)
    if collected_items == 1:
        # Single test - use filename directly
        return path.resolve()
    # Multiple tests - create a file per test
    MAX_TEST_NAME_LENGTH = 100  # Define a safe maximum length for test names
    truncated_test_name = full_test_name[:MAX_TEST_NAME_LENGTH]  # Truncate if necessary
    new_filename = f"{path.stem}_{truncated_test_name}{path.suffix}"
    return Path(new_filename).resolve()


@pytest.fixture(scope="session")
def cli_user_seed(pytestconfig):
    return pytestconfig.getoption("seed")


@pytest.fixture(scope="session")
def cli_api_level(pytestconfig) -> int | None:
    return pytestconfig.getoption("api_level")


@pytest.fixture(scope="session")
def ignore_missing_binaries(pytestconfig):
    return pytestconfig.getoption("ignore_missing_binaries")


@pytest.fixture(scope="session")
def get_stack_consumption(pytestconfig):
    return pytestconfig.getoption("get_stack_consumption")


# Storage for stack consumption results across tests (populated by stack_consumption_hooks)
_stack_consumption_results: dict = {}


@pytest.fixture(autouse=True)
def stack_consumption_hooks(request, get_stack_consumption: bool):
    # This fixture is marked `autouse=True` so that it happens automatically
    # on tests that interact with the device. However, it should do nothing if
    # running tests that _do not_ interact with the device.
    # We detect that by verifying if the `backend` fixture is present.
    if not get_stack_consumption:
        yield
        return
    try:
        backend = request.getfixturevalue("backend")
        _backend_name = request.getfixturevalue("backend_name")
    except pytest.FixtureLookupError:
        yield
        return
    if _backend_name.lower() == "speculos":
        try:
            backend.exchange(cla=0xB0, ins=0x57, p1=0x00, p2=0x01, data=b"")
        except ExceptionRAPDU as e:
            if e.status == StatusWords.SWO_INVALID_CLA:
                pytest.fail("Stack consumption not supported: app not built with DEBUG_OS_STACK_CONSUMPTION=1")

        yield

        try:
            rapdu_retrieve: RAPDU = backend.exchange(cla=0xB0, ins=0x57, p1=0x01, p2=0x01, data=b"")
            consumption = int.from_bytes(rapdu_retrieve.data, byteorder="big")
            print(f"\n[stack consumption] {consumption} bytes.")
            _stack_consumption_results[request.node.nodeid] = consumption
        except Exception:
            logging.debug(
                "Failed to retrieve stack consumption for test %s. Continuing.",
                request.node.nodeid,
            )
    else:
        yield


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    if _stack_consumption_results:
        terminalreporter.write_sep("=", "stack consumption summary")
        for test_name, consumption in sorted(_stack_consumption_results.items()):
            terminalreporter.write_line(f"  {consumption:>8} bytes  {test_name}")
        worst_test, worst_value = max(_stack_consumption_results.items(), key=lambda x: x[1])
        terminalreporter.write_sep("-", f"worst case: {worst_value} bytes  ({worst_test})")

    if config.getoption("coverage"):
        from ragger.utils import coverage

        project_root = find_project_root_dir(Path(config.rootpath).resolve())
        output = Path(config.getoption("coverage_output"))
        if not output.is_absolute():
            output = Path(config.invocation_params.dir) / output
        # Flatten the repeatable option and allow comma-separated values.
        exclude = [pat for opt in (config.getoption("coverage_exclude") or []) for pat in opt.split(",")]
        results = coverage.finalize(project_root, output, exclude=exclude)
        terminalreporter.write_sep("=", "firmware coverage")
        if not results:
            terminalreporter.write_line("  no coverage produced (see warnings above)")
        for device, files, cov, total, out, html in results:
            pct = 100.0 * cov / total if total else 0.0
            terminalreporter.write_line(f"  {device}: {cov}/{total} lines ({pct:.1f}%), {files} files -> {out}")
            if html is not None:
                terminalreporter.write_line(f"  {' ' * len(device)}  HTML: {html}")


@pytest.fixture(scope="session")
def pki_prod(pytestconfig):
    return pytestconfig.getoption("pki_prod")


@pytest.fixture(scope="session")
def coverage_enabled(pytestconfig):
    return pytestconfig.getoption("coverage")


@pytest.fixture(scope="session")
def root_pytest_dir(request) -> Path:
    return Path(request.config.rootpath).resolve()


@pytest.fixture(scope="session")
def supported_devices(root_pytest_dir: Path) -> list[str]:
    project_root_dir = find_project_root_dir(root_pytest_dir)
    manifest = Manifest.from_path(project_root_dir / "ledger_app.toml")
    return ["nanosp" if d == "nanos+" else d for d in manifest.app.devices.json]


@pytest.fixture(scope="session")
def skip_tests_for_unsupported_devices(supported_devices: list[str], device: Device):
    if device.name not in supported_devices:
        pytest.skip(f"Device {device.name} is not supported according to the manifest")


@pytest.fixture(autouse="session")
def default_screenshot_path(root_pytest_dir: Path) -> Path:
    # Alias reflecting the use case to avoid exposing internal helper fixtures
    return root_pytest_dir


@pytest.fixture(scope=conf.OPTIONAL.BACKEND_SCOPE)
def full_test_name(request) -> str:
    # Get the name of current pytest test
    test_name = request.node.name

    if "[" in test_name:
        # Split all parameters
        base_name, params = test_name.rsplit("[", 1)
        params = params.rstrip("]")

        # Split parameters by '-' and filter out device names
        param_list = [p for p in params.split("-") if p not in DEVICES]

        # Rebuild test name with remaining parameters
        if param_list:
            test_name = f"{base_name}[{'-'.join(param_list)}]"
        else:
            test_name = base_name

    # Clean up for filename friendliness by replacing special characters with underscores
    translation_table = str.maketrans(
        {
            "[": "_",
            "]": "",
            "-": "_",
            "/": "_",
            "'": "",
        }
    )
    clean_name = test_name.translate(translation_table)
    return clean_name


@pytest.fixture
def test_name(request) -> str:
    # Get the name of current pytest test
    test_name = request.node.name

    # Remove device suffix:
    # -  test_xxx_transaction_ok[nanox]
    # => test_xxx_transaction_ok
    return test_name.split("[")[0]


# This fixture allows to inject arbitrary arguments into the Speculos backend.
# These arguments are added to the pre-configured ones (such as the display,
# libraries, seed, ... Argument duplication could result in unexpected behavior.
# To inject custom argument, one just needs to override this fixture in its own
# `conftest.py` file, like this:
#
# >  @pytest.fixture
# >  def additional_speculos_arguments() -> List[str]:
# >      return ["--api-port", "5000"]
#
# Be aware that the fixture scope must respect the `backend` fixture scope.
@pytest.fixture(scope=conf.OPTIONAL.BACKEND_SCOPE)
def additional_speculos_arguments() -> list[str]:
    return []


# Glue to call every test that depends on the device once for each required firmware
def pytest_generate_tests(metafunc):
    if "device" in metafunc.fixturenames:
        device_list = []
        ids = []

        device = metafunc.config.getoption("device")
        backend_name = metafunc.config.getoption("backend")

        # Enable firmware for requested devices
        for fw in Devices():
            if (
                device == fw.name
                or device == "all"
                or (device == "all_nano" and fw.is_nano)
                or (device == "all_eink" and not fw.is_nano)
            ):
                device_list.append(fw)
                ids.append(fw.name)

        if len(device_list) > 1 and backend_name != "speculos":
            raise ValueError("Invalid device parameter on this backend")

        metafunc.parametrize("device", device_list, ids=ids, scope="session")

    if "firmware" in metafunc.fixturenames:
        firmware_list = []
        ids = []

        device = metafunc.config.getoption("device")
        backend_name = metafunc.config.getoption("backend")

        # Enable firmware for requested devices
        for fw in Firmware:
            if (
                device == fw.name
                or device == "all"
                or (device == "all_nano" and fw.is_nano)
                or (device == "all_eink" and not fw.is_nano)
            ):
                firmware_list.append(fw)
                ids.append(fw.name)

        if len(firmware_list) > 1 and backend_name != "speculos":
            raise ValueError("Invalid device parameter on this backend")

        metafunc.parametrize("firmware", firmware_list, ids=ids, scope="session")


def prepare_speculos_args(
    root_pytest_dir: Path,
    device: Device,
    display: bool,
    pki_prod: bool,
    cli_user_seed: str,
    additional_args: list[str],
    verbose_speculos: bool = False,
    ignore_missing_binaries: bool = False,
    api_level: int | None = None,
):
    speculos_args = additional_args.copy()

    if display:
        speculos_args += ["--display", "qt"]
    if pki_prod:
        speculos_args += ["-p"]

    if verbose_speculos:
        speculos_args += ["--verbose"]

    if api_level is not None:
        speculos_args += ["--apiLevel", str(api_level)]

    device_name = device.name
    if device_name == "nanosp":
        device_name = "nanos2"

    # Find the project root repository
    project_root_dir = find_project_root_dir(root_pytest_dir)

    manifest = Manifest.from_path(project_root_dir / "ledger_app.toml")

    # Find the main application for the requested device
    # If the app is to be loaded as a library, the main app should be located in a subfolder of
    # project_root_dir / conf.OPTIONAL.MAIN_APP_DIR. There should be only one subfolder in the path.
    main_app_path = None
    if conf.OPTIONAL.MAIN_APP_DIR is not None:
        app_dir_content = list((project_root_dir / conf.OPTIONAL.MAIN_APP_DIR).iterdir())
        app_dir_subdirectories = [child for child in app_dir_content if child.is_dir()]
        if len(app_dir_subdirectories) != 1:
            raise ValueError(f"Expected a single folder in {manifest.app.build_directory}, found {len(app_dir_subdirectories)}")
        main_app_path = find_application(app_dir_subdirectories[0], device_name, "c")

        # This repo holds the library, not the standalone app: search in build_directory
        lib_path = find_application(
            project_root_dir / manifest.app.build_directory,
            device_name,
            manifest.app.sdk,
        )
        speculos_args.append(f"-l{lib_path}")
    # If the app is standalone, the main app should be located in project_root_dir / manifest.app.build_directory
    else:
        main_app_path = find_application(
            project_root_dir / manifest.app.build_directory,
            device_name,
            manifest.app.sdk,
        )

    # Legacy lib method, remove once exchange is ported
    if len(conf.OPTIONAL.SIDELOADED_APPS) != 0:
        # We are testing a standalone app that needs libraries: search in SIDELOADED_APPS_DIR
        if conf.OPTIONAL.SIDELOADED_APPS_DIR is None:
            raise ValueError('Configuration "SIDELOADED_APPS_DIR" is mandatory if "SIDELOADED_APPS" is used')
        libs_dir = Path(project_root_dir / conf.OPTIONAL.SIDELOADED_APPS_DIR)
        # Add "-l Appname:filepath" to Speculos command line for every required lib app
        for coin_name, lib_name in conf.OPTIONAL.SIDELOADED_APPS.items():
            try:
                lib_path = find_library_application(libs_dir, coin_name, device_name)
                speculos_args.append(f"-l{lib_name}:{lib_path}")
            except MissingElfError as e:
                if ignore_missing_binaries:
                    warnings.warn(
                        f"Could not find sideloaded app library for '{lib_name}': {e}",
                        UserWarning,
                        stacklevel=2,
                    )
                else:
                    raise
    else:
        # Keep this method instead
        # Find all external libraries that have to be sideloaded
        if conf.OPTIONAL.SIDELOADED_APPS_DIR is not None:
            sideloaded_dir = project_root_dir / conf.OPTIONAL.SIDELOADED_APPS_DIR
            subdirs = sorted(filter(lambda d: (sideloaded_dir / d).is_dir(), os.listdir(sideloaded_dir)))
            for subdir in subdirs:
                try:
                    # Currently only C apps are used as additional binaries by ragger (Ethereum and Exchange)
                    # TODO: add support for Rust SDK libraries if needed
                    lib_path = find_application(sideloaded_dir / subdir, device_name, "c")
                    speculos_args.append(f"-l{lib_path}")
                except MissingElfError as e:
                    if ignore_missing_binaries:
                        warnings.warn(
                            f"Could not find sideloaded app binary for '{subdir}': {e}",
                            UserWarning,
                            stacklevel=2,
                        )
                    else:
                        raise

    # Check if custom user seed has been provided through CLI or optional configuration.
    # CLI user seed has priority over the optional configuration seed.
    if cli_user_seed:
        speculos_args += ["--seed", cli_user_seed]
    elif not len(conf.OPTIONAL.CUSTOM_SEED) == 0:
        speculos_args += ["--seed", conf.OPTIONAL.CUSTOM_SEED]

    return (main_app_path, {"args": speculos_args})


# Depending on the "--backend" option value, a different backend is
# instantiated, and the tests will either run on Speculos or on a physical
# device depending on the backend
def create_backend(
    root_pytest_dir: Path,
    backend_name: str,
    device: Device,
    display: bool,
    pki_prod: bool,
    log_apdu_file: Path | None,
    cli_user_seed: str,
    additional_speculos_arguments: list[str],
    verbose_speculos: bool = False,
    ignore_missing_binaries: bool = False,
    coverage_trace_dir: Path | None = None,
    api_level: int | None = None,
) -> BackendInterface:
    if backend_name.lower() == "ledgercomm":
        return LedgerCommBackend(
            device=device,
            interface="hid",
            log_apdu_file=log_apdu_file,
            with_gui=display,
        )
    elif backend_name.lower() == "ledgerwallet":
        return LedgerWalletBackend(device=device, log_apdu_file=log_apdu_file, with_gui=display)
    elif backend_name.lower() == "speculos":
        main_app_path, speculos_args = prepare_speculos_args(
            root_pytest_dir,
            device,
            display,
            pki_prod,
            cli_user_seed,
            additional_speculos_arguments,
            verbose_speculos,
            ignore_missing_binaries,
            api_level,
        )
        return SpeculosBackend(
            main_app_path,
            device=device,
            log_apdu_file=log_apdu_file,
            coverage_trace_dir=coverage_trace_dir,
            **speculos_args,
        )
    else:
        raise ValueError(f"Backend '{backend_name}' is unknown. Valid backends are: {BACKENDS}")


# Backend scope can be configured by the user
# fixture skip_tests_for_unsupported_devices is a dependency because we want to skip the test
# before trying to find the binary
@pytest.fixture(scope=conf.OPTIONAL.BACKEND_SCOPE)
def backend(
    skip_tests_for_unsupported_devices,
    root_pytest_dir: Path,
    backend_name: str,
    device: Device,
    display: bool,
    pki_prod: bool,
    log_apdu_file: Path | None,
    cli_user_seed: str,
    additional_speculos_arguments: list[str],
    verbose_speculos: bool,
    ignore_missing_binaries: bool,
    coverage_enabled: bool,
    cli_api_level: int | None,
) -> Generator[BackendInterface, None, None]:
    # to separate the test name and its following logs
    print("")
    coverage_trace_dir = None
    if coverage_enabled:
        coverage_trace_dir = root_pytest_dir / COVERAGE_TRACE_ROOT / device.name
    backend_instance = None
    try:
        backend_instance = create_backend(
            root_pytest_dir,
            backend_name,
            device,
            display,
            pki_prod,
            log_apdu_file,
            cli_user_seed,
            additional_speculos_arguments,
            verbose_speculos,
            ignore_missing_binaries,
            coverage_trace_dir,
            cli_api_level,
        )
    except MissingElfError as e:
        pytest.fail(f"Missing ELF: {e}")

    if backend_instance is None:
        raise RuntimeError("Backend instance should be initialized")
    with backend_instance as b:
        if backend_name.lower() != "speculos" and conf.OPTIONAL.APP_NAME:
            # Make sure the app is restarted as this is what is requested by the fixture scope
            app_name, _version = get_current_app_name_and_version(b)
            requested_app = conf.OPTIONAL.APP_NAME
            if app_name == requested_app:
                exit_current_app(b)
                b.handle_usb_reset()
            elif app_name != "BOLOS":
                raise ValueError(f"Unexpected app opened: {app_name}")
            open_app_from_dashboard(b, requested_app)
            b.handle_usb_reset()
        yield b


@pytest.fixture(scope=conf.OPTIONAL.BACKEND_SCOPE)
def navigator(
    backend: BackendInterface,
    device: Device,
    golden_run: bool,
    display: bool,
    navigation: bool,
):
    if not navigation:
        return ManualNavigator(backend, device, golden_run)

    if device.is_nano:
        return NanoNavigator(backend, device, golden_run)
    else:
        return TouchNavigator(backend, device, golden_run)


@pytest.fixture(scope="function")
def scenario_navigator(
    backend: BackendInterface,
    navigator: Navigator,
    device: Device,
    test_name: str,
    default_screenshot_path: Path,
):
    return NavigateWithScenario(backend, navigator, device, test_name, default_screenshot_path)


@pytest.fixture(autouse=True)
def use_only_on_backend(request, backend_name):
    marker = request.node.get_closest_marker("use_on_backend")
    if marker:
        current_backend = marker.args[0]
        if current_backend != backend_name:
            pytest.skip(f'skipped on this backend: "{current_backend}"')


@pytest.fixture(autouse=True)
def auto_skip_on_backend(request, backend_name):
    """Auto-skip tests marked with skip_on_backend when running on the specified backend."""
    marker = request.node.get_closest_marker("skip_on_backend")
    if marker:
        excluded_backend = marker.args[0]
        if excluded_backend == backend_name:
            pytest.skip(f"⚠️ Not supported on {excluded_backend} backend")


@pytest.fixture(autouse=True)
def auto_skip_nano(request):
    """Auto-skip tests marked with skip_nano when running on Nano devices."""
    if request.node.get_closest_marker("skip_nano"):
        try:
            device = request.getfixturevalue("device")
            if device.is_nano:
                pytest.skip("⚠️ Not yet supported on Nano devices")
        except pytest.FixtureLookupError:
            # 'device' is not available when running Ragger's own test suite;
            # it is always defined in application test suites.
            pass


# This function will look for the 'needs_setup' marker. Example:
# @pytest.mark.needs_setup('prod_build')
# If the needed setup is not the one requested, a skip marker will be added
def pytest_collection_modifyitems(config, items):
    current = config.getoption("--setup")
    for item in items:
        marker = item.get_closest_marker("needs_setup")
        needed = marker.args[0] if marker else "default"
        if needed != current:
            item.add_marker(pytest.mark.skip(reason=f"Test requires setup '{needed}' but setup is '{current}'"))


# Fixture like function that will configure the ragger log level
# Called by pytest_configure and not a fixture to ensure it always runs first
def _setup_log_level(config):
    level_name = (config.getoption("--log-level") or "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    # Force new init of logger module with the requested level
    init_loggers(level)
    config._log_level = level


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "use_on_backend(backend): skip test if not on the specified backend",
    )

    config.addinivalue_line(
        "markers",
        "skip_on_backend(backend): skip test if on the specified backend",
    )

    # fixture with parameter, use with the following syntax
    # # @pytest.mark.needs_setup('prod_build')
    # if not decorated, defaults to
    # # @pytest.mark.needs_setup('default')
    # will apply a skip filter against the "--setup <setup_name>" command line argument
    # Update configuration.OPTIONAL.ALLOWED_SETUPS when adding new setups to allow the command line to accept them
    config.addinivalue_line(
        "markers",
        "needs_setup(setup_name): skip test if not on the specified setup",
    )

    config.addinivalue_line(
        "markers",
        "skip_nano: skip test on Nano devices",
    )

    _setup_log_level(config)
    _check_xdist_compatible_options(config)


# Options whose results are gathered in the pytest process itself, hence lost across pytest-xdist workers.
_XDIST_INCOMPATIBLE_OPTIONS = {"get_stack_consumption": "--get-stack-consumption", "coverage": "--coverage"}


def _check_xdist_compatible_options(config):
    if not config.getoption("numprocesses", None):
        return
    for dest, flag in _XDIST_INCOMPATIBLE_OPTIONS.items():
        if config.getoption(dest):
            raise pytest.UsageError(f"{flag} is not supported with pytest-xdist (-n): run it without -n")


def pytest_sessionstart(session):
    # Start each coverage run from a clean trace directory so stale traces from
    # a previous run are not mixed in.
    if session.config.getoption("coverage"):
        import shutil

        trace_root = Path(session.config.rootpath).resolve() / COVERAGE_TRACE_ROOT
        shutil.rmtree(trace_root, ignore_errors=True)


# TODO: forward robust log level instead of boolean to Speculos
@pytest.fixture(scope="session")
def verbose_speculos(request):
    return request.config._log_level == logging.DEBUG


def log_full_conf():
    logger = standalone_conf_logger()
    logger.info("Running Ragger with the following conf:")
    for field in fields(conf.OPTIONAL):
        logger.info(f"\t{field.name} = '{getattr(conf.OPTIONAL, field.name)}'")


# RUN ON IMPORT
log_full_conf()
