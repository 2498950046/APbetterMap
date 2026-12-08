"""Look for sustained expansion in the flight path using game frames."""

import cv2
import numpy as np


SCENE_INTERVAL = .20
SCENE_MAX_GAP = .45
CONFIRMATION_PAIRS = 3
MIN_EXPANSION_RATE = .65
WIDTH, HEIGHT = 320, 180
CENTER = np.array((WIDTH / 2, HEIGHT * .43), dtype=np.float32)
LK_OPTIONS = dict(winSize=(19, 19), maxLevel=2)


class FlightVision:
    def __init__(self):
        self.reset()

    def reset(self):
        self.previous = None
        self.rates = []

    def observe(self, at, frame):
        if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.size == 0:
            self.reset()
            return None
        small = cv2.resize(frame, (WIDTH, HEIGHT), interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        previous, self.previous = self.previous, (at, gray)
        if previous is None or not 0 < at - previous[0] <= SCENE_MAX_GAP:
            self.rates.clear()
            return None
        rate = approach_rate(previous[1], gray, at - previous[0])
        if rate is None:
            self.rates.clear()
            return None
        self.rates.append(rate)
        self.rates = self.rates[-CONFIRMATION_PAIRS:]
        return min(self.rates) if len(self.rates) == CONFIRMATION_PAIRS else None


def approach_rate(previous, current, elapsed):
    # Use an upper-middle band, away from most HUD elements and the mount.
    mask = np.zeros_like(previous)
    mask[32:117, 20:300] = 255
    mask[82:117, 143:177] = 0
    points = cv2.goodFeaturesToTrack(previous, 160, .015, 7, mask=mask)
    if points is None:
        return None
    moved, tracked, _ = cv2.calcOpticalFlowPyrLK(previous, current, points, None, **LK_OPTIONS)
    if moved is None:
        return None
    returned, reverse, _ = cv2.calcOpticalFlowPyrLK(current, previous, moved, None, **LK_OPTIONS)
    if returned is None:
        return None
    valid = ((tracked[:, 0] == 1) & (reverse[:, 0] == 1)
             & (np.linalg.norm(returned[:, 0] - points[:, 0], axis=1) < 1.25))
    origins, ends = points[valid, 0], moved[valid, 0]
    offsets = origins - CENTER
    delta = ends - origins
    x = offsets[:, 0]
    left = (x >= -70) & (x <= -13)
    right = (x >= 13) & (x <= 70)
    edges = np.abs(x) >= 92
    if min(np.count_nonzero(zone) for zone in (left, right, edges)) < 8:
        return None

    # Translation sends both sides the same way. A close object expands both
    # halves of the corridor more strongly than the far background at the sides.
    rates = np.divide(np.sum(delta * offsets, axis=1), np.maximum(1, np.sum(offsets**2, axis=1))) / elapsed
    near_rate = min(float(np.median(rates[zone])) for zone in (left, right))
    side_rate = float(np.median(rates[edges]))
    outward = all(np.mean(rates[zone] >= MIN_EXPANSION_RATE * .65) >= .65 for zone in (left, right))
    if outward and near_rate >= max(MIN_EXPANSION_RATE, side_rate + .45):
        return near_rate
    return None
