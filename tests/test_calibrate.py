import math
from pathlib import Path
import tempfile
from time import perf_counter
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from bsm.calibrate import crop_roi, detect_minimap, roi_bounds, search_size
from bsm.capture import Capture, capture_roi
from bsm import config
from bsm.mapdata import read_image


SAMPLES = Path(__file__).resolve().parents[1] / "samples"
# 定位器参考圆映射到原始客户区的坐标。
REFERENCE = np.array([193, 165, 123])
CASES = (
    (1280, 720, 1), (1600, 900, 1), (1920, 1080, 1), (2560, 1440, 1),
    (3840, 2160, 1), (1920, 1200, 1), (3440, 1440, 1), (5120, 1440, 1),
    (1600, 1200, 1), (2560, 1440, .8), (2560, 1440, 1.2),
)


def synthetic_hud(hud, width, height, ui_scale):
    scale = height / 1440
    factor = scale * ui_scale
    if ui_scale == 1:
        interpolation = cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC
        image = hud if scale == 1 else cv2.resize(hud, None, fx=scale, fy=scale,
                                                 interpolation=interpolation)
        canvas = np.full((height, width, 3), 12, dtype=np.uint8)
        canvas[:image.shape[0], :image.shape[1]] = image
    else:
        x, y = REFERENCE[:2] * (scale-factor)
        transform = np.float32([[factor, 0, x], [0, factor, y]])
        canvas = cv2.warpAffine(hud, transform, (width, height), borderValue=(12, 12, 12))
    return canvas, REFERENCE * [scale, scale, factor]


def measure_cases():
    hud = read_image(SAMPLES / "hud_topleft_2560.png")
    for width, height, ui_scale in CASES:
        frame, expected = synthetic_hud(hud, width, height, ui_scale)
        start = perf_counter()
        detected = detect_minimap(frame)
        yield (width, height, ui_scale), detected, expected, (perf_counter()-start)*1000


class CalibrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.threads = cv2.getNumThreads()
        cv2.setNumThreads(2)

    @classmethod
    def tearDownClass(cls):
        cv2.setNumThreads(cls.threads)

    def test_detection(self):
        for case, detected, expected, _ in measure_cases():
            with self.subTest(case=case):
                self.assertIsNotNone(detected)
                x, y, r = np.array(detected[:3]) - expected
                self.assertLessEqual(math.hypot(x, y), .03*expected[2])
                self.assertLessEqual(abs(r), .04*expected[2])
                if case == (2560, 1440, 1):
                    self.assertEqual(roi_bounds(*detected[:3]), (40, 20, 350, 310))

    def test_cutscenes(self):
        w, h = 2560, 1440
        frame = np.full((h, w, 3), 12, dtype=np.uint8)
        for name in ("0594.png", "0615.png"):
            with self.subTest(name=name):
                image = read_image(SAMPLES / "seq5" / name)
                frame[20:310, 40:350] = image
                self.assertIsNone(detect_minimap(frame))

    def test_dim_and_bright_low_contrast_crops(self):
        hud = read_image(SAMPLES / "hud_topleft_2560.png")
        for bias in (0, 130):
            with self.subTest(bias=bias):
                frame = np.uint8(hud * .45 + bias)
                detected = detect_minimap(frame, (2560, 1440))
                self.assertIsNotNone(detected)
                np.testing.assert_allclose(detected[:3], REFERENCE, atol=2)

    def test_dense_texture_is_not_a_ring(self):
        rng = np.random.default_rng(6)
        texture = rng.integers(0, 256, (90, 144, 3), dtype=np.uint8)
        area = cv2.resize(texture, search_size(2560, 1440))
        self.assertIsNone(detect_minimap(area, (2560, 1440)))

    def test_window_settings_save_preserves_new_calibration(self):
        with tempfile.TemporaryDirectory(dir=SAMPLES.parent) as temporary:
            with patch.object(config, "PATH", Path(temporary) / "config.json"):
                config.save_calibration("2560x1440", (193, 165, 123))
                window_settings = config.load()
                config.save_calibration("2560x1440", (190, 160, 120))
                config.save_calibration("1280x720", (96, 82, 61))
                config.save({**window_settings, "zoom": 2})
                self.assertEqual(config.load()["calibration"],
                                 {"2560x1440": [190, 160, 120], "1280x720": [96, 82, 61]})
                self.assertEqual(config.load()["zoom"], 2)

    def test_shifted_hud_in_partial_capture(self):
        w, h = 1920, 1080
        frame, expected = synthetic_hud(read_image(SAMPLES / "hud_topleft_2560.png"), w, h, 1)
        sw, sh = search_size(w, h)
        shift = (130, 75)
        area = cv2.warpAffine(frame[:sh, :sw], np.float32([[1, 0, shift[0]], [0, 1, shift[1]]]),
                              (sw, sh))
        detected = detect_minimap(area, (w, h))
        self.assertIsNotNone(detected)
        np.testing.assert_allclose(detected[:3], expected + (*shift, 0), atol=2)

    def test_window_offset_and_padding(self):
        self.assertEqual(capture_roi(-350, 240, 2560, 1440, (193, 165, 123)),
                         (dict(left=-310, top=260, width=310, height=290), (0, 0, 0, 0)))
        circle = (130, 130, 123)
        roi, padding = capture_roi(400, 200, 800, 600, circle)
        self.assertEqual(roi, dict(left=400, top=200, width=287, height=275))
        self.assertEqual(padding, (15, 0, 23, 0))
        frame = crop_roi(np.full((600, 800, 3), 255, dtype=np.uint8), roi_bounds(*circle))
        self.assertEqual(frame.shape, (290, 310, 3))
        self.assertFalse(frame[:15].any())
        self.assertFalse(frame[:, :23].any())
        self.assertTrue((frame[15:, 23:] == 255).all())

    def test_capture_reuses_cache_and_retries_only_in_foreground(self):
        from bsm import capture

        with (patch("mss.mss"), patch.object(capture, "find_game", return_value=17),
              patch.object(capture, "window_client", return_value=(50, 100, 2560, 1440)) as client,
              patch.object(capture, "foreground", return_value=17, create=True) as focus,
              patch.object(capture, "window_from_point", create=True),
              patch.object(capture, "ancestor", return_value=17, create=True),
              patch.object(capture, "load", return_value={"calibration": {"2560x1440": [193, 165, 123]}}),
              patch.object(Capture, "_calibrate") as calibrate,
              patch.object(Capture, "_grab", return_value=np.zeros((290, 310, 3))) as grab):
            source = Capture()
            source.grab(0)
            calibrate.assert_not_called()
            grab.assert_called_with(dict(left=90, top=120, width=310, height=290))
            client.return_value = (400, 200, 2560, 1440)
            source.grab(1)
            grab.assert_called_with(dict(left=440, top=220, width=310, height=290))
            source.report("小地图不可见", 1)
            source.grab(6)
            calibrate.assert_not_called()
            focus.return_value = 18
            source.grab(7)
            calibrate.assert_not_called()
            source.report("小地图不可见", 7)
            focus.return_value = 17
            source.report("小地图不可见", 8)
            source.grab(14)
            calibrate.assert_called_once_with(400, 200, 2560, 1440, "2560x1440")
            client.return_value = (400, 200, 1920, 1080)
            source.grab(15)
            self.assertEqual(calibrate.call_count, 1)
            source.grab(17)
            calibrate.assert_called_with(400, 200, 1920, 1080, "1920x1080")


if __name__ == "__main__":
    unittest.main()
