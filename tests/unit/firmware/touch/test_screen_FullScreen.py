from unittest import TestCase
from unittest.mock import MagicMock, patch

from ledgered.devices import Devices, DeviceType

from ragger.firmware.touch import FullScreen
from ragger.firmware.touch.positions import POSITIONS


class TestFullScreen(TestCase):
    def setUp(self):
        self.backend = MagicMock()
        self.device = Devices.get_by_type(DeviceType.STAX)
        self.screen = FullScreen(self.backend, self.device)

    def test_non_variable_layouts(self):
        # all of this layouts only have a 'tap' method with no argument,
        # which translate to a backend.touch_finger on a fixed position
        layout_positions = [
            (self.screen.right_header, POSITIONS["RightHeader"][self.device.type]),
            (self.screen.exit_header, POSITIONS["RightHeader"][self.device.type]),
            (self.screen.info_header, POSITIONS["RightHeader"][self.device.type]),
            (self.screen.left_header, POSITIONS["LeftHeader"][self.device.type]),
            (self.screen.navigation_header, POSITIONS["LeftHeader"][self.device.type]),
            (
                self.screen.tappable_center,
                POSITIONS["TappableCenter"][self.device.type],
            ),
            (
                self.screen.centered_footer,
                POSITIONS["CenteredFooter"][self.device.type],
            ),
            (self.screen.cancel_footer, POSITIONS["CancelFooter"][self.device.type]),
            (self.screen.exit_footer, POSITIONS["CancelFooter"][self.device.type]),
            (self.screen.info_footer, POSITIONS["CancelFooter"][self.device.type]),
            (self.screen.settings_footer, POSITIONS["CancelFooter"][self.device.type]),
        ]
        call_number = 0
        self.assertEqual(self.backend.finger_touch.call_count, call_number)
        for layout, position in layout_positions:
            # each of this
            layout.tap()
            call_number += 1
            self.assertEqual(self.backend.finger_touch.call_count, call_number)
            self.assertEqual(self.backend.finger_touch.call_args, ((*position,),))

    def test_choosing_layouts(self):
        layout_index_positions = [
            (self.screen.choice_list, 1, POSITIONS["ChoiceList"][self.device.type]),
            (self.screen.suggestions, 2, POSITIONS["Suggestions"][self.device.type]),
        ]
        call_number = 0
        self.assertEqual(self.backend.finger_touch.call_count, call_number)
        for layout, index, position in layout_index_positions:
            # each of this
            layout.choose(index)
            call_number += 1
            self.assertEqual(self.backend.finger_touch.call_count, call_number)
            self.assertEqual(self.backend.finger_touch.call_args, ((*position[index],),))

    def test_choice_list_bounds(self):
        for device_type, last_index in [
            (DeviceType.STAX, 6),
            (DeviceType.FLEX, 5),
            (DeviceType.APEX_P, 5),
            (DeviceType.APEX_M, 5),
        ]:
            device = Devices.get_by_type(device_type)
            choice_list = FullScreen(self.backend, device).choice_list
            for index in range(1, last_index + 1):
                choice_list.choose(index)
                _, y = self.backend.finger_touch.call_args.args
                self.assertLess(y, device.resolution.y)
            for index in (0, last_index + 1):
                with self.assertRaises(ValueError):
                    choice_list.choose(index)

    def test_suggestions_bounds(self):
        for device_type, last_index in [
            (DeviceType.STAX, 4),
            (DeviceType.FLEX, 2),
            (DeviceType.APEX_P, 2),
            (DeviceType.APEX_M, 2),
        ]:
            suggestions = FullScreen(self.backend, Devices.get_by_type(device_type)).suggestions
            for index in range(1, last_index + 1):
                suggestions.choose(index)
            for index in (0, last_index + 1):
                with self.assertRaises(ValueError):
                    suggestions.choose(index)
            # suggestions are displayed by rows of two
            self.assertEqual(suggestions.positions[1].y, suggestions.positions[2].y)

    def test_keyboards_common_functions(self):
        layouts_word_positions = [
            (
                self.screen.letter_only_keyboard,
                "basicword",
                POSITIONS["LetterOnlyKeyboard"][self.device.type],
            ),
            (
                self.screen.full_keyboard_letters,
                "still basic",
                POSITIONS["FullKeyboardLetters"][self.device.type],
            ),
            (
                self.screen.full_keyboard_special_characters_1,
                "12)&@'.",
                POSITIONS["FullKeyboardSpecialCharacters1"][self.device.type],
            ),
            (
                self.screen.full_keyboard_special_characters_2,
                "[$?~+*|",
                POSITIONS["FullKeyboardSpecialCharacters2"][self.device.type],
            ),
            (
                self.screen.keypad,
                "0123456789",
                POSITIONS["Keypad"][self.device.type],
            ),
        ]
        self.assertEqual(self.backend.finger_touch.call_count, 0)
        for layout, word, positions in layouts_word_positions:
            layout.write(word)
            argument_list = [((*positions[letter],),) for letter in word]
            call_number = len(word)
            self.assertEqual(self.backend.finger_touch.call_count, call_number)
            self.assertEqual(self.backend.finger_touch.call_args_list, argument_list)

            layout.back()
            self.assertEqual(self.backend.finger_touch.call_count, call_number + 1)
            self.assertEqual(self.backend.finger_touch.call_args, ((*positions["back"],),))

            self.backend.finger_touch.reset_mock()

    def test_address_confirmation_show_qr(self):
        self.screen.address_confirmation.show_qr()
        self.backend.finger_touch.assert_called_once_with(*POSITIONS["UseCaseAddressConfirmation"][self.device.type]["show_qr"])

    def test_keypad_shuffled(self):
        positions = POSITIONS["Keypad"][self.device.type]
        # "1" is also displayed above the keypad, and is on the key of the regular "7"
        self.backend.get_current_screen_content.return_value = {
            "events": [
                {"text": "8", "x": 189, "y": 284, "w": 1, "h": 416},
                {"text": "1", "x": 59, "y": 492, "w": 1, "h": 416},
                {"text": "1", "x": 200, "y": 160, "w": 10, "h": 40},
            ]
        }
        self.screen.keypad.write("18")
        self.assertEqual(
            self.backend.finger_touch.call_args_list,
            [((*positions["7"],),), ((*positions["2"],),)],
        )

    def test_keypad_intermediate_screen(self):
        self.backend.get_current_screen_content.side_effect = [
            {"events": [{"text": "Processing", "x": 100, "y": 300, "w": 200, "h": 40}]},
            {"events": [{"text": "1", "x": 59, "y": 492, "w": 1, "h": 416}]},
        ]
        with patch("ragger.firmware.touch.layouts.sleep"):
            self.screen.keypad.write("1")
        self.backend.send_tick.assert_called_once_with()
        self.backend.finger_touch.assert_called_once_with(*POSITIONS["Keypad"][self.device.type]["7"])

    def test_keypad_digit_not_found(self):
        self.backend.get_current_screen_content.return_value = {"events": []}
        with patch("ragger.firmware.touch.layouts.sleep"):
            with self.assertRaises(TimeoutError):
                self.screen.keypad.write("1")
        self.backend.finger_touch.assert_not_called()

    def test_keypad_validate(self):
        self.screen.keypad.validate()
        self.backend.finger_touch.assert_called_once_with(*POSITIONS["Keypad"][self.device.type]["validate"])

    def test_keyboards_change_layout(self):
        layouts_positions = [
            (
                self.screen.full_keyboard_letters,
                POSITIONS["FullKeyboardLetters"][self.device.type],
            ),
            (
                self.screen.full_keyboard_special_characters_1,
                POSITIONS["FullKeyboardSpecialCharacters1"][self.device.type],
            ),
            (
                self.screen.full_keyboard_special_characters_2,
                POSITIONS["FullKeyboardSpecialCharacters2"][self.device.type],
            ),
        ]
        call_number = 0
        self.assertEqual(self.backend.finger_touch.call_count, call_number)
        for layout, positions in layouts_positions:
            layout.change_layout()
            call_number += 1
            self.assertEqual(self.backend.finger_touch.call_count, call_number)
            self.assertEqual(self.backend.finger_touch.call_args, ((*positions["change_layout"],),))

    def test_keyboards_change_case(self):
        self.assertEqual(self.backend.finger_touch.call_count, 0)
        self.screen.full_keyboard_letters.change_case()
        self.assertEqual(self.backend.finger_touch.call_count, 1)
        self.assertEqual(
            self.backend.finger_touch.call_args,
            ((*POSITIONS["FullKeyboardLetters"][self.device.type]["change_case"],),),
        )

    def test_keyboards_change_special_characters(self):
        layouts_positions = [
            (
                self.screen.full_keyboard_special_characters_1,
                POSITIONS["FullKeyboardSpecialCharacters2"][self.device.type],
            ),
            (
                self.screen.full_keyboard_special_characters_2,
                POSITIONS["FullKeyboardSpecialCharacters2"][self.device.type],
            ),
        ]
        call_number = 0
        self.assertEqual(self.backend.finger_touch.call_count, call_number)
        for layout, positions in layouts_positions:
            layout.more_specials()
            call_number += 1
            self.assertEqual(self.backend.finger_touch.call_count, call_number)
            self.assertEqual(self.backend.finger_touch.call_args, ((*positions["more_specials"],),))
