"""Optional virtual pointer for controller motion and touch gestures."""
from __future__ import annotations

import logging
import math
import threading
import time

from evdev import UInput
from evdev import ecodes as e

from .motion_source import parse_touch_points

logger = logging.getLogger(__name__)


class PointerOutput:
    def __init__(self, slot_id: int):
        self._slot_id = slot_id
        self._lock = threading.RLock()
        self._device: UInput | None = None
        self._profile = None
        self._last_motion_at: float | None = None
        self._remainder = [0.0, 0.0]
        self._previous_points: tuple[tuple[int, int], ...] = ()
        self._touch_started = 0.0
        self._touch_origin: tuple[int, int] | None = None
        self._touch_fingers = 0
        self._touch_moved = False
        self._scroll_remainder = 0.0

    def configure(self, profile) -> None:
        with self._lock:
            self._profile = profile
            self._last_motion_at = None
            self._previous_points = ()
            enabled = profile.gyro_mode != "off" or profile.touchpad_mode != "off"
            if not enabled:
                self._close_locked()
            elif self._device is None:
                try:
                    self._device = UInput(
                        {e.EV_REL: [e.REL_X, e.REL_Y, e.REL_WHEEL],
                         e.EV_KEY: [e.BTN_LEFT, e.BTN_RIGHT]},
                        name=f"DS4Linux Pointer {self._slot_id + 1}",
                    )
                except OSError as exc:
                    logger.warning("Pointer output unavailable: %s", exc)

    def close(self) -> None:
        with self._lock:
            self._close_locked()

    def _close_locked(self) -> None:
        if self._device is not None:
            self._device.close()
            self._device = None

    def _write(self, event_type: int, code: int, value: int) -> None:
        if self._device is None:
            return
        try:
            self._device.write(event_type, code, value)
            self._device.syn()
        except OSError as exc:
            logger.warning("Pointer output lost: %s", exc)
            self._close_locked()

    def _click(self, code: int) -> None:
        self._write(e.EV_KEY, code, 1)
        self._write(e.EV_KEY, code, 0)

    def on_report(self, report: bytes, sample: tuple | None,
                  product_id: int, aiming: bool = False) -> None:
        with self._lock:
            profile = self._profile
            if profile is None or self._device is None:
                return
            now = time.monotonic()
            if profile.gyro_mode != "off" and sample is not None:
                self._gyro(sample, now, aiming)
            if profile.touchpad_mode != "off":
                points = parse_touch_points(report, product_id)
                if points is not None:
                    self._touch(points, now)

    def _gyro(self, sample: tuple, now: float, aiming: bool) -> None:
        previous = self._last_motion_at
        self._last_motion_at = now
        if previous is None or self._profile.gyro_mode == "aim" and not aiming:
            self._remainder = [0.0, 0.0]
            return
        dt = max(0.0, min(0.05, now - previous))
        pitch = sample[3] - self._profile.gyro_bias_pitch
        yaw = sample[4] - self._profile.gyro_bias_yaw
        if abs(pitch) < 0.3:
            pitch = 0.0
        if abs(yaw) < 0.3:
            yaw = 0.0
        gain = 8.0 * self._profile.gyro_sensitivity
        self._remainder[0] += yaw * gain * dt
        self._remainder[1] += pitch * gain * dt
        for axis, code in ((0, e.REL_X), (1, e.REL_Y)):
            pixels = math.trunc(self._remainder[axis])
            self._remainder[axis] -= pixels
            if pixels:
                self._write(e.EV_REL, code, max(-100, min(100, pixels)))

    def _touch(self, points: tuple[tuple[int, int], ...], now: float) -> None:
        previous = self._previous_points
        count = len(points)
        if not previous and points:
            self._touch_started = now
            self._touch_origin = points[0]
            self._touch_fingers = count
            self._touch_moved = False
        elif points:
            self._touch_fingers = max(self._touch_fingers, count)
            if self._touch_origin and math.dist(points[0], self._touch_origin) > 30:
                self._touch_moved = True
            if previous and len(previous) == count:
                dx = points[0][0] - previous[0][0]
                dy = points[0][1] - previous[0][1]
                jitter = 2 + self._profile.touchpad_jitter * 10
                if count == 1 and self._profile.touchpad_mode == "mouse":
                    for delta, code in ((dx, e.REL_X), (dy, e.REL_Y)):
                        if abs(delta) >= jitter:
                            self._write(e.EV_REL, code, max(-80, min(80, round(delta * 0.7))))
                elif count == 2:
                    self._scroll_remainder += dy / 40.0
                    steps = math.trunc(self._scroll_remainder)
                    self._scroll_remainder -= steps
                    if steps:
                        self._write(e.EV_REL, e.REL_WHEEL, max(-5, min(5, -steps)))
        elif previous:
            if (not self._touch_moved and now - self._touch_started <= 0.25
                    and self._touch_origin is not None):
                self._click(e.BTN_RIGHT if self._touch_fingers >= 2 else e.BTN_LEFT)
            self._touch_origin = None
            self._touch_fingers = 0
            self._scroll_remainder = 0.0
        self._previous_points = points
