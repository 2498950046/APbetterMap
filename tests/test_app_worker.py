from queue import SimpleQueue
import unittest
from unittest.mock import Mock, patch

import numpy as np

import app
from bsm.kibo_catch import CatchFrame
from bsm.locator import Fix
from bsm.mount import MountState


class WorkerTests(unittest.TestCase):
    def test_missing_region_does_not_block_local_tracking(self):
        summary = {"tiles": {"xysg": {"present": 10, "expected": 10, "marked": 0, "missing": 0},
                             "fls": {"present": 0, "expected": 10, "marked": 0, "missing": 10}},
                   "poi": {"present": 0, "expected": 1, "missing": ["native/village.webp"]}}
        worker = app.LiveWorker(5, None)
        worker.track = Mock()
        worker.publish_pois = Mock()
        with (patch.object(app, "missing_assets", return_value=summary),
              patch.object(app, "build_maps", return_value=["xysg"]),
              patch.object(app, "MapData") as data,
              patch.object(app, "Matcher") as matcher,
              patch.object(app, "Capture")):
            worker.run()
        events = list(worker.drain())
        relevant = [event for event in events if event[0] in ("maps", "assets_missing")]
        self.assertEqual(relevant, [("maps", {"xysg": data.return_value}), ("assets_missing", summary)])
        loading = [payload for kind, payload in events if kind == "loading"]
        self.assertTrue(loading and loading[0].startswith(("正在读取地图", "正在生成地图缓存")))
        self.assertIsNone(loading[-1])  # 加载结束时收起加载卡片
        matcher.assert_called_once_with({"xysg": data.return_value})
        worker.track.assert_called_once()

    def test_unavailable_game_polls_at_one_hz(self):
        worker = app.LiveWorker(15, None)
        worker.stop = Mock()
        worker.stop.is_set.side_effect = [False, True]
        capture = Mock(window_snapshot=(None, None, None))
        capture.grab.return_value = None, "未找到游戏"
        executor = Mock()
        with patch.object(app, "perf_counter", return_value=0):
            worker.track(capture, Mock(), executor)
        worker.stop.wait.assert_called_once_with(1)
        executor.submit.assert_not_called()

    def test_publish_pois_loads_local_regions(self):
        worker = app.LiveWorker(5, None)
        worker.publish_pois(("xysg", "fls"))
        events = list(worker.drain())
        pois = next(payload for event, payload in events if event == "pois")
        self.assertTrue(set(pois) <= {"xysg", "fls"})


    def test_sweep_samples_mount_and_records_one_result_at_last_fix(self):
        capture = Mock()
        capture.character_keys.side_effect = [(frozenset(), False), (frozenset(), True),
                                               (frozenset(), False), (frozenset(), False),
                                               (frozenset(), False), None]
        frame = np.zeros((720, 1280, 3), np.uint8)
        capture.grab_client.return_value = frame
        sampler = app.SweepSampler(capture, SimpleQueue())
        sampler.ocr = Mock(unavailable=False)
        snapshot = (101, (0, 0, 1280, 720), (20, 10, 160, 160))
        fix = Fix("xysg", 100, 200, .9, 1, .2)
        special = CatchFrame(True, True, prefix="星彩", shiny=True)
        with (patch.object(app, "detect_mount_state", return_value=MountState(True)) as mount,
              patch.object(app, "analyze_catch_frame", return_value=special) as analyze):
            sampler.sample(1, snapshot, fix, 2)
            sampler.sample(1.1, snapshot, fix, 2)
            sampler.sample(2, snapshot, None, 2)
            sampler.sample(2.1, snapshot, None, 2)
            sampler.sample(2.7, snapshot, None, 2)
            sampler.sample(3, snapshot, None, 2)
        mount.assert_called_once_with(frame, (1280, 720))
        self.assertEqual(analyze.call_count, 2)
        self.assertEqual(sampler.events.get_nowait(), ("sweep_fix", (2, fix, True, False, 1)))
        self.assertEqual(sampler.events.get_nowait(), ("sweep_fix", (2, fix, True, True, 1.1)))
        name, (generation, anchor, _, action, result, screenshot) = sampler.events.get_nowait()
        self.assertEqual((name, generation, anchor, action, result), ("sweep_catch", 2, fix, "new", special))
        self.assertIs(screenshot, frame)
        self.assertTrue(sampler.events.empty())
        self.assertFalse(sampler.active)


if __name__ == "__main__":
    unittest.main()
