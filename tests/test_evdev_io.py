"""evdev_io: GIL-releasing replacements must match the kernel ABI."""

import ctypes
import os
import struct

import evdev.ff as ff
from evdev import ecodes as e

from src.engine import evdev_io


def test_ioctl_numbers_match_kernel_abi():
    # EVIOCGABS(ABS_X) = _IOR('E', 0x40, struct input_absinfo) = 0x80184540
    assert evdev_io.eviocgabs(e.ABS_X) == 0x80184540
    # EVIOCSFF = _IOW('E', 0x80, struct ff_effect) = 0x40304580 on x86_64
    assert evdev_io.eviocsff(ctypes.sizeof(ff.Effect)) == 0x40304580


def test_write_events_appends_syn_report():
    r, w = os.pipe()
    try:
        evdev_io.write_events(w, [(e.EV_FF, 3, 1)])
        data = os.read(r, 1024)
    finally:
        os.close(r)
        os.close(w)
    size = struct.calcsize("llHHi")
    assert len(data) == 2 * size
    assert struct.unpack("llHHi", data[:size])[2:] == (e.EV_FF, 3, 1)
    assert struct.unpack("llHHi", data[size:])[2:] == (e.EV_SYN, e.SYN_REPORT, 0)


def test_absinfo_and_upload_effect_release_the_gil(monkeypatch):
    calls = []

    def fake_ioctl(fd, request, buf, mutate):
        calls.append(request)
        assert mutate is True and isinstance(buf, bytearray)
        if request == evdev_io.eviocgabs(e.ABS_RX):
            buf[:] = struct.pack("6i", 128, 0, 255, 0, 16, 0)
        else:
            buf[2:4] = struct.pack("h", 7)  # kernel writes the allocated id back
        return 0

    monkeypatch.setattr(evdev_io.fcntl, "ioctl", fake_ioctl)
    info = evdev_io.absinfo(5, e.ABS_RX)
    assert (info.value, info.max, info.flat) == (128, 255, 16)
    effect = ff.Effect(e.FF_RUMBLE, -1, 0, ff.Trigger(0, 0), ff.Replay(100, 0),
                       ff.EffectType(ff_rumble_effect=ff.Rumble(strong_magnitude=1, weak_magnitude=2)))
    assert evdev_io.upload_effect(5, effect) == 7
    assert effect.id == 7
