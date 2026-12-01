from __future__ import annotations

import logging

import evdev
import pyudev
from PySide6.QtCore import QObject, QThread, QTimer, Signal

from ..constants import DS4_VID, SUPPORTED_CONTROLLER_PIDS

logger = logging.getLogger(__name__)


class DeviceMonitor(QObject):
    """
    Monitors udev/input for DS4 hot-plug events.
    Runs in a background QThread with a QTimer that polls pyudev Monitor.
    Emits device_added / device_removed signals when a DS4 is connected/disconnected.
    """

    device_added = Signal(str)        # input event path (e.g. /dev/input/event27)
    device_removed = Signal(str)
    scan_finished = Signal(list)      # list of initial paths
    stop_requested = Signal()         # queued: stop timers in the monitor thread

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._ctx: pyudev.Context | None = None
        self._monitor: pyudev.Monitor | None = None
        self._running = False
        self._thread: QThread | None = None
        self._timer: QTimer | None = None
        self._rescan_timer: QTimer | None = None
        # QTimer objects are created in the monitor thread and must only be
        # touched there; stop() runs on the GUI thread, so it queues this.
        self.stop_requested.connect(self._stop_timers)

    def start(self) -> None:
        self._thread = QThread()
        self.moveToThread(self._thread)
        self._thread.started.connect(self._init)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        # Never call QTimer.stop() directly here: this method runs on the
        # caller's (GUI) thread while the timers belong to the monitor
        # thread. The queued slot stops both timers; quit() is processed
        # after it (event queue is FIFO).
        self.stop_requested.emit()
        if self._thread:
            self._thread.quit()
            self._thread.wait(2000)

    def _stop_timers(self) -> None:
        for timer in (self._timer, self._rescan_timer):
            if timer is not None:
                timer.stop()

    def _init(self) -> None:
        self._running = True

        try:
            self._ctx = pyudev.Context()
            self._monitor = pyudev.Monitor.from_netlink(self._ctx)
            self._monitor.filter_by(subsystem="input")
        except Exception as e:
            logger.error(f"pyudev error: {e}")
            self._running = False
            return

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll_events)
        self._timer.start(500)

        # Also do periodic rescan to catch reconnections
        self._rescan_timer = QTimer(self)
        self._rescan_timer.timeout.connect(self._periodic_rescan)
        self._rescan_timer.start(2000)  # Rescan every 2 seconds

    def _periodic_rescan(self) -> None:
        """Periodically rescan to detect reconnections with new event numbers."""
        if not self._running:
            return
        self._scan_existing()

    def _poll_events(self) -> None:
        if not self._monitor or not self._running:
            return
        try:
            device = self._monitor.poll(timeout=0.1)
            if device:
                self._on_udev_event(device)
        except (BlockingIOError, InterruptedError):
            pass

    def _on_udev_event(self, device: pyudev.Device) -> None:
        if device.action == "add" and device.device_node:
            self._check_and_emit(device.device_node, added=True)
        elif device.action == "remove" and device.device_node:
            self._check_and_emit(device.device_node, added=False)

    def _is_real_ds4(self, device_path: str) -> bool:
        """Check if a device is a genuine DS4 main controller (not sub-devices)."""
        try:
            dev = evdev.InputDevice(device_path)
            # Skip virtual uinput devices
            if "uinput" in (dev.phys or "").lower():
                return False
            # Must be a DS4 vendor and recognized PID
            if dev.info.vendor != DS4_VID or dev.info.product not in SUPPORTED_CONTROLLER_PIDS:
                return False
            # Must have button capabilities (EV_KEY = 0x01)
            caps = dev.capabilities()
            if 0x01 not in caps:
                return False
            # Verify it has typical DS4 buttons (cross = 0x130, etc.)
            keys = caps[0x01]
            has_ds4_btn = any(k in keys for k in (
                0x130, 0x131, 0x133, 0x134,
            ))
            if not has_ds4_btn:
                return False
            # CRITICAL: Only accept the MAIN controller device
            # Reject motion sensors and touchpad sub-devices
            name = dev.name.lower()
            if "motion" in name or "touchpad" in name:
                logger.debug(f"Skipping sub-device: {dev.name}")
                return False
            return True
        except (OSError, PermissionError):
            return False

    def _check_and_emit(self, device_path: str, added: bool) -> None:
        if not self._is_real_ds4(device_path):
            return

        if added:
            self.device_added.emit(device_path)
        else:
            self.device_removed.emit(device_path)

    def _scan_existing(self) -> None:
        paths: list[str] = []
        for p in evdev.list_devices():
            if self._is_real_ds4(p):
                paths.append(p)
        self.scan_finished.emit(paths)
