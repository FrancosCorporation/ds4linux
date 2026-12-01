import unittest
from unittest.mock import patch

from evdev import ecodes as e

from src.constants import DUALSENSE_PID
from src.engine.input_mapper import ProfileConfig
from src.engine.led_controller import LEDController
from src.engine.motion_source import parse_dualsense_motion, parse_touch_points
from src.engine.pointer_output import PointerOutput


def _point(x, y, active=True):
    return bytes((0 if active else 0x80, x & 255,
                  ((x >> 8) & 15) | ((y & 15) << 4), y >> 4))


def _ds4_touch(*points):
    report = bytearray(64)
    report[0] = 1
    report[33] = 1
    for index, point in enumerate(points):
        report[35 + index * 4:39 + index * 4] = _point(*point)
    for index in range(len(points), 2):
        report[35 + index * 4] = 0x80
    return bytes(report)


class FakeUInput:
    def __init__(self, *args, **kwargs):
        self.events = []
        self.closed = False

    def write(self, event_type, code, value):
        self.events.append((event_type, code, value))

    def syn(self):
        pass

    def close(self):
        self.closed = True


class TestPointerFeatures(unittest.TestCase):
    def test_dualsense_does_not_receive_ds4_led_reports(self):
        led = LEDController()
        led.set_hid_output_enabled(False)
        with patch.object(led, "_open_hid") as opener:
            self.assertFalse(led._send_hid_report(b"\x05"))
            opener.assert_not_called()

    def test_ds4_and_dualsense_touch_coordinates(self):
        self.assertEqual(parse_touch_points(_ds4_touch((300, 500))), ((300, 500),))
        report = bytearray(64)
        report[0] = 1
        report[33:37] = _point(1234, 678)
        report[37] = 0x80
        self.assertEqual(parse_touch_points(bytes(report), DUALSENSE_PID), ((1234, 678),))

    def test_dualsense_motion_offsets(self):
        report = bytearray(64)
        report[0] = 1
        report[16:22] = (1024).to_bytes(2, "little", signed=True) * 3
        sample = parse_dualsense_motion(bytes(report))
        self.assertEqual(sample[3:], (1.0, 1.0, 1.0))
        bt = bytearray(78)
        bt[0] = 0x31
        bt[18:24] = (2048).to_bytes(2, "little", signed=True) * 3
        self.assertEqual(parse_dualsense_motion(bytes(bt))[3:], (2.0, 2.0, 2.0))

    def test_touch_tap_and_two_finger_scroll(self):
        with patch("src.engine.pointer_output.UInput", FakeUInput):
            pointer = PointerOutput(0)
            pointer.configure(ProfileConfig(touchpad_mode="gestures"))
            fake = pointer._device
            with patch("src.engine.pointer_output.time.monotonic", side_effect=[1.0, 1.1, 2.0, 2.1]):
                pointer.on_report(_ds4_touch((300, 400)), None, 0)
                pointer.on_report(_ds4_touch(), None, 0)
                pointer.on_report(_ds4_touch((300, 400), (500, 400)), None, 0)
                pointer.on_report(_ds4_touch((300, 500), (500, 500)), None, 0)
            self.assertIn((e.EV_KEY, e.BTN_LEFT, 1), fake.events)
            self.assertIn((e.EV_REL, e.REL_WHEEL, -2), fake.events)
            pointer.close()
            self.assertTrue(fake.closed)

    def test_two_finger_tap_is_right_click(self):
        with patch("src.engine.pointer_output.UInput", FakeUInput):
            pointer = PointerOutput(0)
            pointer.configure(ProfileConfig(touchpad_mode="gestures"))
            fake = pointer._device
            with patch("src.engine.pointer_output.time.monotonic", side_effect=[3.0, 3.1]):
                pointer.on_report(_ds4_touch((300, 400), (500, 400)), None, 0)
                pointer.on_report(_ds4_touch(), None, 0)
            self.assertIn((e.EV_KEY, e.BTN_RIGHT, 1), fake.events)

    def test_gyro_mouse_requires_enabled_profile(self):
        with patch("src.engine.pointer_output.UInput", FakeUInput):
            pointer = PointerOutput(0)
            pointer.configure(ProfileConfig(gyro_mode="mouse"))
            fake = pointer._device
            sample = (0, 0, 1, 0, 20, 0)
            with patch("src.engine.pointer_output.time.monotonic", side_effect=[1.0, 1.05]):
                pointer.on_report(b"", sample, 0)
                pointer.on_report(b"", sample, 0)
            self.assertIn((e.EV_REL, e.REL_X, 8), fake.events)
            pointer.configure(ProfileConfig())
            self.assertTrue(fake.closed)


if __name__ == "__main__":
    unittest.main()
