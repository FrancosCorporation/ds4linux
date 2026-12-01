import unittest
from unittest.mock import patch

from evdev import ecodes as e

from src.engine.input_mapper import AxisConfig, InputMapper, ProfileConfig


class TestButtonMapping(unittest.TestCase):
    def test_xbox_trigger_buttons_are_suppressed_but_axes_remain(self):
        mapper = InputMapper(ProfileConfig(button_maps={e.BTN_TR2: e.BTN_TR2}))
        self.assertIsNone(mapper.map_button(e.BTN_TR2, 1))
        self.assertIsNone(mapper.map_button(e.BTN_TR2, 0))
        self.assertEqual(mapper.map_axes(e.ABS_RZ, 255), [(e.ABS_RZ, 255)])

    def test_ev_key_repeat_does_not_release_held_destination(self):
        mapper = InputMapper(ProfileConfig(button_maps={e.BTN_SOUTH: e.BTN_A}))
        self.assertEqual(mapper.map_button(e.BTN_SOUTH, 1), (e.BTN_A, 1))
        self.assertIsNone(mapper.map_button(e.BTN_SOUTH, 2))
        self.assertTrue(mapper.button_state[e.BTN_SOUTH])
        self.assertEqual(mapper.map_button(e.BTN_SOUTH, 0), (e.BTN_A, 0))

    def test_shared_destination_stays_pressed_until_last_source_releases(self):
        mapper = InputMapper(ProfileConfig(button_maps={
            e.BTN_SOUTH: e.BTN_A,
            e.BTN_EAST: e.BTN_A,
        }))
        self.assertEqual(mapper.map_button(e.BTN_SOUTH, 1), (e.BTN_A, 1))
        self.assertIsNone(mapper.map_button(e.BTN_EAST, 1))
        self.assertIsNone(mapper.map_button(e.BTN_SOUTH, 0))
        self.assertEqual(mapper.map_button(e.BTN_EAST, 0), (e.BTN_A, 0))

    def test_release_uses_the_destination_that_was_pressed(self):
        mapper = InputMapper(ProfileConfig(button_maps={e.BTN_SOUTH: e.BTN_A}))
        self.assertEqual(mapper.map_button(e.BTN_SOUTH, 1), (e.BTN_A, 1))
        mapper.profile.button_maps[e.BTN_SOUTH] = e.BTN_B
        self.assertEqual(mapper.map_button(e.BTN_SOUTH, 0), (e.BTN_A, 0))

    def test_unmapped_input_is_suppressed(self):
        mapper = InputMapper(ProfileConfig(button_maps={}))
        self.assertIsNone(mapper.map_button(e.BTN_SOUTH, 1))
        self.assertIsNone(mapper.map_button(e.BTN_SOUTH, 0))

    def test_short_contact_is_filtered_and_held_press_is_released(self):
        mapper = InputMapper(ProfileConfig(
            button_maps={e.BTN_SOUTH: e.BTN_A}, button_debounce_ms=10,
        ))
        with patch("src.engine.input_mapper.time.monotonic", return_value=1.0):
            self.assertIsNone(mapper.map_button(e.BTN_SOUTH, 1))
            self.assertTrue(mapper.has_pending_button_press(e.BTN_SOUTH))
        with patch("src.engine.input_mapper.time.monotonic", return_value=1.005):
            self.assertIsNone(mapper.map_button(e.BTN_SOUTH, 0))
            self.assertEqual(mapper.flush_pending_buttons(), [])
            self.assertIsNone(mapper.map_button(e.BTN_SOUTH, 1))
        with patch("src.engine.input_mapper.time.monotonic", return_value=1.016):
            self.assertEqual(mapper.flush_pending_buttons(), [(e.BTN_A, 1)])
        self.assertEqual(mapper.map_button(e.BTN_SOUTH, 0), (e.BTN_A, 0))

    def test_center_calibration_preserves_full_travel(self):
        mapper = InputMapper(ProfileConfig(
            left_stick=AxisConfig(deadzone=0.0, center_x=13 / 127),
        ))
        self.assertEqual(mapper.map_axes(e.ABS_X, 141)[0], (e.ABS_X, 0))
        self.assertIn((e.ABS_X, 32767), mapper.map_axes(e.ABS_X, 255))

    def test_range_calibration_reaches_full_output_early(self):
        mapper = InputMapper(ProfileConfig(
            left_stick=AxisConfig(deadzone=0.0, min_x=-0.8, max_x=0.8),
        ))
        self.assertIn((e.ABS_X, 32767), mapper.map_axes(e.ABS_X, 230))
        self.assertIn((e.ABS_X, -32767), mapper.map_axes(e.ABS_X, 25))

    def test_calibration_extreme_values_do_not_divide_by_zero(self):
        mapper = InputMapper(ProfileConfig(
            left_stick=AxisConfig(deadzone=0.0, center_x=0.3, max_x=0.3),
        ))
        self.assertEqual(mapper.map_axes(e.ABS_X, 255)[0], (e.ABS_X, 32767))


if __name__ == "__main__":
    unittest.main()
