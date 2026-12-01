from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from bsm import assets


class AssetTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(dir=Path(__file__).resolve().parents[1])
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        gap = patch.object(assets, "REQUEST_GAP", 0)
        gap.start()
        self.addCleanup(gap.stop)
        self.stop = Event()
        self.progress = []

    def download(self, **options):
        return assets.download_all(lambda *progress: self.progress.append(progress),
                                   self.stop, root=self.root, **options)

    def write(self, relative):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"existing")

    def test_summary(self):
        self.write("tiles/xysg/-1_-1.png")
        self.write("tiles/xysg/-1_-1.png.404")
        self.write("tiles/xysg/0_0.png.404")
        self.write("tiles/xysg/1_1.png.part")
        self.write("poi/tc-100000.js")
        self.write("poi/icons/boss.svg")
        summary = assets.missing_assets(self.root)
        self.assertEqual(summary["tiles"]["xysg"],
                         {"present": 1, "expected": 1024, "marked": 1, "missing": 1022})
        self.assertEqual(summary["tiles"]["fls"]["missing"], 1024)
        self.assertEqual(summary["poi"]["present"], 2)
        self.assertEqual(summary["poi"]["expected"], 22)
        self.assertIn("tc-101000.js", summary["poi"]["missing"])
        self.assertNotIn("icons/boss.svg", summary["poi"]["missing"])

    def test_tiles_skip_existing_and_mark_404(self):
        self.write("tiles/xysg/-1_-1.png")
        self.write("tiles/xysg/0_-1.png.404")

        def open_tile(url, *, timeout):
            if url.endswith("-1_0.png"):
                raise HTTPError(url, 404, "Missing", None, None)
            self.assertTrue(url.endswith("0_0.png"))
            return BytesIO(b"new tile")

        with patch.object(assets, "CELLS", assets.CELLS[:4]), patch.object(
                assets, "urlopen", side_effect=open_tile) as network:
            self.assertEqual(self.download(regions=("xysg",), include_poi=False), 1)
            self.assertEqual(network.call_count, 2)
            self.assertEqual(self.download(regions=("xysg",), include_poi=False), 0)
            self.assertEqual(network.call_count, 2)
        tiles = self.root / "tiles" / "xysg"
        self.assertEqual((tiles / "-1_-1.png").read_bytes(), b"existing")
        self.assertTrue((tiles / "-1_0.png.404").is_file())
        self.assertEqual((tiles / "0_0.png").read_bytes(), b"new tile")
        self.assertEqual([entry[:2] for entry in self.progress], [(0, 2), (1, 2), (2, 2), (0, 0)])

    def test_atomic_poi_write(self):
        original_replace = Path.replace
        replacements = []

        def inspect_replace(part, target):
            self.assertEqual(part.suffix, ".part")
            self.assertEqual(part.parent, target.parent)
            self.assertFalse(target.exists())
            self.assertEqual(part.read_bytes(), b"download")
            replacements.append(target.name)
            return original_replace(part, target)

        with patch.object(assets, "urlopen", side_effect=lambda *a, **k: BytesIO(b"download")), patch.object(
                Path, "replace", inspect_replace):
            self.assertEqual(self.download(regions=()), 22)
        self.assertEqual(len(replacements), 22)
        self.assertFalse(list(self.root.rglob("*.part")))
        self.assertEqual([entry[:2] for entry in self.progress], [(i, 22) for i in range(23)])

    def test_cancel_during_request(self):
        def cancel(*args, **kwargs):
            self.stop.set()
            return BytesIO(b"discard")

        with patch.object(assets, "urlopen", side_effect=cancel) as network:
            self.assertEqual(self.download(regions=()), 0)
            network.assert_called_once()
        self.assertEqual([entry[:2] for entry in self.progress], [(0, 22)])
        self.assertFalse(list(self.root.rglob("*")))

    def test_retries_network_error(self):
        with patch.object(assets, "urlopen", side_effect=URLError("offline")) as network:
            with self.assertRaises(URLError):
                self.download(regions=())
        self.assertEqual(network.call_count, 3)
        self.assertFalse(list(self.root.rglob("*")))
