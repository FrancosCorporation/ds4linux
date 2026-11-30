"""Auto-profile detection tests: asynchronous, non-blocking behaviour."""

from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from src.engine.auto_profile import AutoProfileManager, AutoProfileRule


def _qt_app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def wait_until(predicate, timeout=2.0):
    """Poll while pumping Qt events (queued cross-thread signals deliver
    through the main-thread event loop)."""
    app = _qt_app()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        app.processEvents()
        time.sleep(0.01)
    return predicate()


class TestAutoProfileAsync(unittest.TestCase):
    def test_empty_rule_never_matches_every_game(self):
        self.assertFalse(AutoProfileRule(name="bad", profile="Xbox 360").is_match("game.exe", "Game"))
        self.assertFalse(AutoProfileRule(name="bad", program=" ", profile="Xbox 360").is_match("game.exe", "Game"))

    def setUp(self):
        import src.engine.auto_profile as ap_mod

        self._tmp = tempfile.TemporaryDirectory()
        self._old_file = ap_mod.AUTO_PROFILE_FILE
        ap_mod.AUTO_PROFILE_FILE = Path(self._tmp.name) / "auto_profiles.json"

    def tearDown(self):
        import src.engine.auto_profile as ap_mod

        ap_mod.AUTO_PROFILE_FILE = self._old_file
        self._tmp.cleanup()

    def test_x11_foreground_reads_title_and_pid_in_one_window_query(self):
        ap = AutoProfileManager()
        outputs = [
            "_NET_ACTIVE_WINDOW(WINDOW): window id # 0x1234\n",
            '_NET_WM_NAME(UTF8_STRING) = "Game Window"\n_NET_WM_PID(CARDINAL) = 4321\n',
        ]
        with mock.patch("src.engine.auto_profile.subprocess.run") as run, \
                mock.patch.object(ap, "_proc_name_from_pid", return_value="game") as proc_name:
            run.side_effect = [mock.Mock(stdout=output) for output in outputs]
            self.assertEqual(ap._get_foreground_x11(), ("game", "Game Window"))
            self.assertEqual(run.call_count, 2)
            self.assertEqual(run.call_args_list[1].args[0],
                             ["xprop", "-id", "0x1234", "_NET_WM_NAME", "_NET_WM_PID"])
            proc_name.assert_called_once_with(4321)
        ap.stop()

    def test_check_now_returns_immediately(self):
        """xprop must never run on the caller's (GUI) thread."""
        ap = AutoProfileManager()
        started = threading.Event()
        release = threading.Event()

        def slow_detection():
            started.set()
            release.wait(2.0)
            return ("steam", "Game")

        ap.get_foreground_info = slow_detection  # type: ignore[method-assign]

        t0 = time.monotonic()
        ap.check_now()
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.2, "check_now must not block the caller")
        self.assertTrue(started.wait(1.0), "detection thread must start")

        # While busy, a second tick must not spawn another detection run
        with mock.patch.object(
            threading.Thread, "start", side_effect=AssertionError("overlap")
        ):
            ap.check_now()

        release.set()
        self.assertTrue(wait_until(lambda: not ap._detect_busy))
        ap.stop()

    def test_applies_profile_asynchronously(self):
        ap = AutoProfileManager()
        ap._rules = [AutoProfileRule(
            name="r", program="steam", title="", profile="CS2", enabled=True,
        )]
        ap.get_foreground_info = lambda: ("steam", "Counter-Strike 2")  # type: ignore

        applied = []
        ap.profile_apply_requested.connect(applied.append)
        ap.check_now()
        self.assertTrue(wait_until(lambda: applied), "profile must be applied")
        self.assertEqual(applied, ["CS2"])
        ap.report_profile_application("CS2", True)

        # Same foreground again: no re-apply
        ap.check_now()
        self.assertTrue(wait_until(lambda: not ap._detect_busy))
        self.assertEqual(applied, ["CS2"])
        ap.stop()

    def test_rule_change_reapplies_same_foreground_and_failed_apply_can_retry(self):
        ap = AutoProfileManager()
        ap._rules = [AutoProfileRule(
            name="r", program="steam", title="", profile="CS2", enabled=True,
        )]
        ap.get_foreground_info = lambda: ("steam", "Counter-Strike 2")  # type: ignore
        applied = []
        ap.profile_apply_requested.connect(applied.append)

        ap._apply_detection(("steam", "Counter-Strike 2"))
        self.assertEqual(applied, ["CS2"])
        ap.report_profile_application("CS2", False)
        ap._apply_detection(("steam", "Counter-Strike 2"))
        self.assertEqual(applied, ["CS2", "CS2"])
        ap.report_profile_application("CS2", True)

        # Editing a rule invalidates the cached foreground decision even when
        # the window key is unchanged, and re-evaluates through the async path.
        ap.update_rule(0, AutoProfileRule(
            name="r", program="steam", title="", profile="CS2-Updated", enabled=True,
        ))
        self.assertTrue(wait_until(lambda: "CS2-Updated" in applied))
        ap.stop()

    def test_missing_profile_is_not_announced_or_applied(self):
        from PySide6.QtCore import QObject, Signal

        class ProfileCatalog(QObject):
            profiles_changed = Signal()

            def __init__(self):
                super().__init__()
                self.available = []

            def list_profiles(self):
                return self.available

        catalog = ProfileCatalog()
        ap = AutoProfileManager(profile_manager=catalog)
        ap._rules = [AutoProfileRule(
            name="r", program="game", title="", profile="Missing", enabled=True,
        )]
        ap.get_foreground_info = lambda: ("game", "Game")  # type: ignore
        applied = []
        ap.profile_apply_requested.connect(applied.append)
        ap._apply_detection(("game", "Game"))
        self.assertEqual(applied, [])

        catalog.available = ["Missing"]
        catalog.profiles_changed.emit()
        self.assertTrue(wait_until(lambda: applied == ["Missing"]))
        ap.stop()

    def test_wayland_does_not_treat_a_running_process_as_foreground(self):
        ap = AutoProfileManager()
        with mock.patch.dict("os.environ", {"DISPLAY": ""}):
            self.assertIsNone(ap.get_foreground_info())
            states = []
            ap.detection_state_changed.connect(states.append)
            ap._apply_detection(None)
        self.assertEqual(len(states), 1)
        self.assertIn("foco não confirmado", states[0])
        ap.stop()

    def test_skips_detection_when_nothing_to_apply(self):
        ap = AutoProfileManager()
        ap._rules = []
        ap._revert_to_default = False
        ap.get_foreground_info = mock.Mock()  # type: ignore[method-assign]
        ap.check_now()
        time.sleep(0.05)
        ap.get_foreground_info.assert_not_called()
        ap.stop()

    def test_disabled_guard_ignores_late_result(self):
        ap = AutoProfileManager()
        gate = threading.Event()

        def gated():
            gate.wait(2.0)
            return ("wine", "game.exe")

        ap.get_foreground_info = gated  # type: ignore[method-assign]
        applied = []
        ap.profile_apply_requested.connect(applied.append)
        ap.check_now()
        self.assertTrue(wait_until(lambda: ap._detect_busy))
        ap.set_enabled(False)  # user flips the switch mid-detection
        gate.set()
        self.assertTrue(wait_until(lambda: not ap._detect_busy))
        self.assertEqual(applied, [], "late result must be discarded")
        ap.stop()

    def test_stop_disables_detection(self):
        """Cleanup stop() must disarm detection: late calls must not
        re-arm the poll timer (regression: stop() left _enabled=True)."""
        ap = AutoProfileManager()
        self.assertTrue(ap.is_enabled())
        ap.stop()
        self.assertFalse(ap.is_enabled())
        ap.check_now()  # must be a no-op, never spawn a detection thread
        self.assertFalse(ap._detect_busy)
        self.assertFalse(ap.is_enabled())

    def test_load_skips_malformed_rules_without_losing_the_rest(self):
        """One unknown/renamed field used to wipe every rule (list
        comprehension inside a try), and the next save() persisted it."""
        import json as _json

        import src.engine.auto_profile as ap_mod

        ap = AutoProfileManager()  # loads the (empty) temp file
        ap._rules = []
        data = {
            "enabled": True,
            "rules": [
                {"name": "good", "program": "steam", "title": "",
                 "profile": "CS2", "enabled": True},
                {"name": "bad", "program": "wine", "title": "",
                 "profile": "X", "enabled": True, "unexpected_field": 1},
                {"totally": "wrong"},
            ],
        }
        ap_mod.AUTO_PROFILE_FILE.parent.mkdir(parents=True, exist_ok=True)
        ap_mod.AUTO_PROFILE_FILE.write_text(_json.dumps(data))

        ap2 = AutoProfileManager()
        self.assertEqual(len(ap2._rules), 1)
        self.assertEqual(ap2._rules[0].profile, "CS2")
        ap.stop()
        ap2.stop()

    def test_thread_start_failure_clears_busy_latch(self):
        ap = AutoProfileManager()
        ap._rules = [AutoProfileRule(
            name="r", program="steam", title="", profile="CS2", enabled=True,
        )]
        with mock.patch(
            "threading.Thread.start", side_effect=RuntimeError("no threads")
        ):
            ap.check_now()  # must not raise, must not stay busy
        self.assertFalse(ap._detect_busy)
        # Detection still works afterwards (latch not stuck).
        ap.get_foreground_info = lambda: ("steam", "Counter-Strike 2")  # type: ignore
        applied = []
        ap.profile_apply_requested.connect(applied.append)
        ap.check_now()
        self.assertTrue(wait_until(lambda: applied))
        self.assertEqual(applied, ["CS2"])
        ap.stop()


if __name__ == "__main__":
    unittest.main()
