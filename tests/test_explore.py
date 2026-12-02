import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from statistics import median
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import numpy as np
from PIL import Image

from bsm.explore import CELL, ExploreGrid, playable_mask, scan_radius, tint_image
from bsm.render import viewport_image
from bsm.store import UserStore, sanitize
from bsm.theme import C
from bsm.ui import MapWindow


def render_timings(grid):
    data = SimpleNamespace(display={2: np.full((1300, 1800, 3), 120, np.uint8)})
    center = (1600, 1200)
    width, height, zoom = 1280, 800, .5
    timings = []
    for index in range(45):
        start = perf_counter()
        grid.mark(1400 + CELL * index, 1200, scan_radius())
        image, x, y = viewport_image(data, center, zoom, width, height)
        tint_image(image, grid.cells, center, zoom, width, height, (x, y), C.EXPLORED)
        timings.append((perf_counter() - start) * 1000)
    return timings[5:]


class ExploreTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.grid = ExploreGrid(self.path / "explored" / "xysg.png")

    def test_disc_capsule_and_teleport(self):
        grid = self.grid
        radius = scan_radius()
        grid.mark(1600, 1600, radius)
        expected = math.pi * (radius / CELL) ** 2
        self.assertAlmostEqual(np.count_nonzero(grid.cells), expected, delta=expected * .08)
        grid.mark(1600, 1600, radius)
        self.assertEqual(grid.version, 1)
        grid.mark_segment((1600, 1600), (1952, 1600), radius)
        self.assertTrue(np.all(grid.cells[110, 100:123]))
        grid.mark_segment((1952, 1600), (4000, 1600), radius)
        self.assertEqual(grid.cells[100, 185], 0)
        self.assertEqual(grid.cells[100, 250], 255)

    def test_persistence_reset_and_corrupt_png(self):
        self.grid.mark(1600, 1600, scan_radius())
        self.assertFalse(self.grid.path.exists())
        self.grid.save()
        reloaded = ExploreGrid(self.grid.path)
        np.testing.assert_array_equal(reloaded.cells, self.grid.cells)
        reloaded.reset()
        reloaded.save()
        self.assertFalse(ExploreGrid(self.grid.path).cells.any())
        self.grid.path.write_bytes(b"bad png")
        with self.assertLogs(level="WARNING"):
            self.assertFalse(ExploreGrid(self.grid.path).cells.any())

    def test_progress_roundtrip_merge(self):
        source = UserStore(self.path / "source" / "user.json")
        dest = UserStore(self.path / "dest" / "user.json")
        source.explore_grid("fls").mark(800, 800, 100)
        dest.explore_grid("fls").mark(4000, 4000, 100)
        expected = source.explore_grid("fls").cells | dest.explore_grid("fls").cells
        progress = self.path / "progress.json"
        source.export_to(progress)
        raw = json.loads(progress.read_text(encoding="utf-8"))
        raw["explored"].update({"xll": "bad!", "../bad": raw["explored"]["fls"]})
        progress.write_text(json.dumps(raw), encoding="utf-8")
        dest.import_from(progress)
        np.testing.assert_array_equal(UserStore(dest.path).explore_grid("fls").cells, expected)
        self.assertFalse(dest.explore_grid("xll").cells.any())
        self.assertNotIn("../bad", dest.explored)
        version = dest.explore_grid("fls").version
        dest.import_from(progress)
        self.assertEqual(dest.explore_grid("fls").version, version)

    def test_fraction_counts_intersection(self):
        points = [SimpleNamespace(x=1600, y=1600), SimpleNamespace(x=4000, y=4000)]
        mask = playable_mask(points)
        self.grid.mark(1600, 1600, scan_radius() * 1.2)
        self.grid.mark(6000, 6000, scan_radius() * 1.2)
        self.assertEqual(self.grid.fraction(mask), .5)
        self.assertIsNone(self.grid.fraction(playable_mask([])))

    def test_toggle_fix_gate_and_tint(self):
        win = MapWindow.__new__(MapWindow)
        win.store = UserStore(self.path / "user.json")
        win.choice = "auto"
        win.region = "xysg"
        win.explore_previous = None
        win.explore_radii = {}
        win.explore_published = {}
        win.request_draw = Mock()
        win.schedule_save = Mock()
        win.explore_pause = Mock()
        win.explore_show = Mock()
        win.store.data["scan_meters"] = 54  # 约等于旧版 209 像素半径，便于检查边缘轮廓
        fix = SimpleNamespace(region="xysg", x=1600, y=1600, scale=1.74)
        grid = win.store.explore_grid("xysg")
        win.record_explore(fix, "跟踪中(弱)")
        self.assertEqual(grid.version, 0)
        win.record_explore(fix, "已定位")
        win.publish_explore(win.region)

        def render():
            image = Image.new("RGB", (512, 512))
            _, cells = win.visible_coverage("xysg")
            return np.asarray(tint_image(image, cells, (1600, 1600), 1, 512, 512, (0, 0), C.EXPLORED))

        visible = render()
        self.assertTrue(visible[256, 256].any())
        self.assertFalse(visible[5, 5].any())
        # 覆盖区外缘有一圈比内部更亮的轮廓线（位置随平滑略有浮动，取一段范围找）
        self.assertGreater(visible[256, 30:80, 1].max(), visible[256, 256, 1])
        win.toggle_explore("show_explored")
        self.assertFalse(render().any())
        win.toggle_explore("explore_paused")
        self.assertIsNone(win.explore_previous)
        fix.x = 2400
        win.record_explore(fix, "已定位")
        self.assertEqual(grid.version, 1)
        self.assertTrue(sanitize({"show_explored": "false"})["show_explored"])

    def test_mark_and_render_performance(self):
        self.assertLess(median(render_timings(self.grid)), 15)


class ScanMetersTests(unittest.TestCase):
    def test_radius_follows_meters_per_region(self):
        from bsm.render import METERS_PER_PIXEL
        for region, mpp in METERS_PER_PIXEL.items():
            self.assertAlmostEqual(scan_radius(region) * mpp, 100)
            self.assertAlmostEqual(scan_radius(region, 50) * mpp, 50)
            self.assertAlmostEqual(scan_radius(region, 999) * mpp, 200)
            self.assertAlmostEqual(scan_radius(region, 1) * mpp, 30)

    def test_store_sanitizes_scan_meters(self):
        from bsm.store import sanitize
        self.assertEqual(sanitize({})["scan_meters"], 100)
        self.assertEqual(sanitize({"scan_meters": 140})["scan_meters"], 140)
        self.assertEqual(sanitize({"scan_meters": 5000})["scan_meters"], 200)
        self.assertEqual(sanitize({"scan_meters": "x"})["scan_meters"], 100)
        self.assertEqual(sanitize({"scan_meters": True})["scan_meters"], 100)
