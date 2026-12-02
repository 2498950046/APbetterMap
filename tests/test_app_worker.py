import unittest
from unittest.mock import Mock, patch

import app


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
        self.assertEqual(list(worker.drain()),
                         [("maps", {"xysg": data.return_value}), ("assets_missing", summary)])
        matcher.assert_called_once_with({"xysg": data.return_value})
        worker.track.assert_called_once()

    def test_unavailable_game_polls_at_one_hz(self):
        worker = app.LiveWorker(15, None)
        worker.stop = Mock()
        worker.stop.is_set.side_effect = [False, True]
        capture = Mock()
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


if __name__ == "__main__":
    unittest.main()
