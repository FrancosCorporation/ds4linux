"""Kernel I/O on evdev nodes that never freezes the whole application.

python-evdev (2.x) performs its ioctl/write calls in C *without releasing the
GIL*. When the kernel stalls one of those calls — e.g. the evdev mutex of a
Bluetooth DualShock 4 is held while the game also drives force feedback, or
the pad is mid-reconnect — every Python thread (GUI, tray, DSU server and the
input loop) waits on the GIL and DS4Linux looks frozen: tray clicks time out
and the virtual pad stops updating.

``fcntl.ioctl`` and ``os.write`` release the GIL around the syscall, so a
stalled call only blocks the thread that issued it. The helpers below are
drop-in replacements for the hot-path calls (force-feedback upload/play/stop
and axis info).
"""

from __future__ import annotations

import ctypes
import fcntl
import os
import struct

from evdev import AbsInfo

_IOC_WRITE = 1
_IOC_READ = 2

# struct input_event on 64-bit Linux: timeval (2 x long) + u16 type + u16 code + s32 value
_INPUT_EVENT = struct.Struct("llHHi")
_ABSINFO = struct.Struct("6i")
EV_SYN = 0
SYN_REPORT = 0


def _ioc(direction: int, nr: int, size: int) -> int:
    return (direction << 30) | (size << 16) | (ord("E") << 8) | nr


def eviocgabs(code: int) -> int:
    return _ioc(_IOC_READ, 0x40 + code, _ABSINFO.size)


def eviocsff(effect_size: int) -> int:
    return _ioc(_IOC_WRITE, 0x80, effect_size)


def write_events(fd: int, events) -> None:
    """Write (type, code, value) events followed by SYN_REPORT, GIL released."""
    payload = b"".join(_INPUT_EVENT.pack(0, 0, etype, code, value) for etype, code, value in events)
    payload += _INPUT_EVENT.pack(0, 0, EV_SYN, SYN_REPORT, 0)
    os.write(fd, payload)


def absinfo(fd: int, code: int) -> AbsInfo:
    buf = bytearray(_ABSINFO.size)
    fcntl.ioctl(fd, eviocgabs(code), buf, True)
    return AbsInfo(*_ABSINFO.unpack(buf))


def upload_effect(fd: int, effect) -> int:
    """EVIOCSFF with id write-back (same contract as InputDevice.upload_effect)."""
    size = ctypes.sizeof(effect)
    buf = bytearray(bytes(effect))
    fcntl.ioctl(fd, eviocsff(size), buf, True)
    ctypes.memmove(ctypes.addressof(effect), bytes(buf), size)
    return int(effect.id)
