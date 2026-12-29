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

import logging
from time import sleep

from .element import Element
from .positions import Position

# Maximum time, in seconds, given to a digit to be displayed on the keypad
KEYPAD_DIGIT_TIMEOUT = 2.0
# Delay, in seconds, between two tries
KEYPAD_DIGIT_DELAY = 0.1

# Center
########


class ChoiceList(Element):
    def choose(self, index: int):
        if index not in self.positions:
            raise ValueError(f"Choice index must be in [1, {len(self.positions)}]")
        self.client.finger_touch(*self.positions[index])


class Suggestions(Element):
    def choose(self, index: int):
        if index not in self.positions:
            raise ValueError(f"Suggestion index must be in [1, {len(self.positions)}]")
        self.client.finger_touch(*self.positions[index])


# Keyboards
class _GenericKeyboard(Element):
    def write(self, word: str):
        for letter in word.lower():
            logging.info("Writing letter '%s', position '%s'", letter, self.positions[letter])
            self.client.finger_touch(*self.positions[letter])

    def back(self):
        self.client.finger_touch(*self.positions["back"])


class LetterOnlyKeyboard(_GenericKeyboard):
    pass


class _FullKeyboard(_GenericKeyboard):
    def change_layout(self):
        self.client.finger_touch(*self.positions["change_layout"])


class FullKeyboardLetters(_FullKeyboard):
    def change_case(self):
        self.client.finger_touch(*self.positions["change_case"])


class _FullKeyboardSpecialCharacters(_FullKeyboard):
    def more_specials(self):
        self.client.finger_touch(*self.positions["more_specials"])


class FullKeyboardSpecialCharacters1(_FullKeyboardSpecialCharacters):
    pass


class FullKeyboardSpecialCharacters2(_FullKeyboardSpecialCharacters):
    pass


class Keypad(_GenericKeyboard):
    """
    Numeric keypad. Shuffled digits are located from the screen content when the backend provides it,
    otherwise the digits are expected in the regular order.
    """

    def _find_digit(self, digit: str, events: list[dict]) -> Position | None:
        """Return the position of the key displaying the digit, if any."""
        slots = [self.positions[key] for key in "0123456789"]
        half_key_height = (self.positions["4"].y - self.positions["1"].y) // 2
        keypad_top = self.positions["1"].y - half_key_height
        # The most recent events are the last ones
        for event in reversed(events):
            if event["text"] == digit and event["y"] >= keypad_top:
                x, y = event["x"], event["y"]
                return min(slots, key=lambda slot: (slot.x - x) ** 2 + (slot.y - y) ** 2)
        return None

    def _digit_position(self, digit: str) -> Position:
        regular_position = self.positions[digit]
        for _ in range(int(KEYPAD_DIGIT_TIMEOUT / KEYPAD_DIGIT_DELAY)):
            content = self.client.get_current_screen_content()
            if not isinstance(content, dict):
                return regular_position
            position = self._find_digit(digit, content["events"])
            if position is not None:
                return position
            # The ticker may be paused: send a tick to let the app display the keypad.
            self.client.send_tick()
            sleep(KEYPAD_DIGIT_DELAY)
        raise TimeoutError(f"Digit '{digit}' not found on the keypad")

    def write(self, word: str):
        for digit in word:
            position = self._digit_position(digit)
            logging.info("Writing digit '%s', position '%s'", digit, position)
            self.client.finger_touch(*position)

    def validate(self):
        self.client.finger_touch(*self.positions["validate"])


class _TappableElement(Element):
    def tap(self):
        self.client.finger_touch(*self.positions)


# Center Info
class TappableCenter(_TappableElement):
    pass


# Headers
#########
class RightHeader(_TappableElement):
    pass


ExitHeader = RightHeader
InfoHeader = RightHeader


class LeftHeader(_TappableElement):
    pass


NavigationHeader = LeftHeader


# Footers
#########
class CenteredFooter(_TappableElement):
    pass


class LeftFooter(_TappableElement):
    pass


class CancelFooter(_TappableElement):
    pass


ExitFooter = CancelFooter
InfoFooter = CancelFooter
SettingsFooter = CancelFooter
