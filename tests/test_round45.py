"""Manual walk/ride override and mount re-detection."""
import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock

from app import SweepSampler
from bsm.mount import MountState
from bsm.ui import MOVE_MODES, MapWindow


class MoveModeTests(unittest.TestCase):
    def window(self):
        window = MapWindow.__new__(MapWindow)
        window.move_mode, window.detected_mounted = "auto", False
        window.move_picker, window.move_info, window.status = MagicMock(), MagicMock(), MagicMock()
        window.worker = SimpleNamespace(mount_reset=Event())
        return window

    def test_manual_override_wins_over_detection(self):
        window = self.window()
        window.detected_mounted = False
        window.set_move_mode("mount")
        self.assertTrue(window.effective_mounted())
        window.detected_mounted = True
        window.set_move_mode("foot")
        self.assertFalse(window.effective_mounted())
        window.set_move_mode("auto")
        self.assertTrue(window.effective_mounted())
        self.assertEqual([key for key, _ in MOVE_MODES], ["auto", "foot", "mount"])

    def test_redetect_returns_to_auto_and_signals_worker(self):
        window = self.window()
        window.detected_mounted = True
        window.set_move_mode("foot")
        window.redetect_mount()
        self.assertEqual(window.move_mode, "auto")
        self.assertFalse(window.detected_mounted)
        self.assertTrue(window.worker.mount_reset.is_set())
        window.move_info.configure.assert_called_with(text="当前：步行（自动识别）")


class SamplerResetTests(unittest.TestCase):
    def test_reset_request_clears_debounced_mount_state(self):
        sampler = SweepSampler.__new__(SweepSampler)
        sampler.mount = MagicMock()
        sampler.reset_request = Event()
        sampler.reset_request.set()
        sampler.next_mount = 99
        sampler.context = None
        sampler.active = False
        sampler.capture = SimpleNamespace(character_keys=lambda: None)
        sampler.reset = MagicMock()
        sampler.sample(0, (1, None, None), None, 0)
        sampler.mount.reset.assert_called_once_with()
        self.assertFalse(sampler.reset_request.is_set())

    def test_unreadable_hud_keeps_previous_mount_state(self):
        import numpy as np
        from unittest.mock import patch
        from queue import SimpleQueue
        import app
        from bsm.mount import MountState
        capture = MagicMock()
        capture.cloud = False
        capture.grab_client.return_value = np.zeros((10, 10, 3), np.uint8)
        sampler = app.SweepSampler(capture, SimpleQueue())
        snapshot = (101, (0, 0, 1280, 720), (20, 10, 160, 160))
        fix = MagicMock()
        results = iter([MountState(True), None, None, MountState(False), MountState(False)])
        with patch.object(app, "detect_mount_state", side_effect=lambda *a: next(results)):
            seen = []
            for t in range(5):
                sampler.sample(t * 10, snapshot, fix, 1)
                seen.append(sampler.mount.state.mounted)
        self.assertEqual(seen, [True, True, True, True, False])


if __name__ == "__main__":
    unittest.main()
