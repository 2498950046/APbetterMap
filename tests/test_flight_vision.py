import unittest

import cv2
import numpy as np

from bsm.flight_vision import CENTER, HEIGHT, WIDTH, FlightVision


class FlightVisionTests(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(42)
        image = rng.integers(0, 256, (HEIGHT, WIDTH), dtype=np.uint8)
        self.scene = cv2.GaussianBlur(image, (5, 5), 1)
        x = np.abs(np.arange(WIDTH) - CENTER[0])
        self.blend = np.clip((95 - x) / 20, 0, 1)[None, :]

    def frame(self, step, movement):
        if movement == "pan":
            transform = np.array(((1, 0, step * 6), (0, 1, 0)), dtype=float)
        else:
            transform = cv2.getRotationMatrix2D(tuple(CENTER), 0, 1.16**step)
        image = cv2.warpAffine(self.scene, transform, (WIDTH, HEIGHT), borderMode=cv2.BORDER_REFLECT)
        if movement == "local":
            image = (self.blend * image + (1 - self.blend) * self.scene).astype(np.uint8)
        return cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)

    def test_confirms_sustained_local_expansion(self):
        vision = FlightVision()
        for step in range(3):
            self.assertIsNone(vision.observe(step * .2, self.frame(step, "local")))
        self.assertGreater(vision.observe(.6, self.frame(3, "local")), .65)

    def test_rejects_panning_and_whole_frame_zoom(self):
        for movement in ("pan", "zoom"):
            with self.subTest(movement=movement):
                vision = FlightVision()
                for step in range(5):
                    self.assertIsNone(vision.observe(step * .2, self.frame(step, movement)))

    def test_discarded_frame_breaks_confirmation(self):
        vision = FlightVision()
        for step in range(3):
            self.assertIsNone(vision.observe(step * .2, self.frame(step, "local")))
        self.assertIsNone(vision.observe(.5, None))
        self.assertIsNone(vision.observe(.6, self.frame(3, "local")))
