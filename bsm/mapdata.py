"""地图坐标与缓存。"""
from functools import lru_cache
import json
from pathlib import Path
import time

import cv2
import numpy as np

import sys

# 可写数据目录：源码运行时是项目根目录；打包成 exe 后是 exe 所在目录（设置、缓存、用户数据都放这里）。
ROOT = (Path(sys.executable).resolve().parent if getattr(sys, "frozen", False)
        else Path(__file__).resolve().parents[1])
# 只读资源目录（图标等）：打包后在 PyInstaller 的解包目录里。
RESOURCES = Path(getattr(sys, "_MEIPASS", ROOT))
REGIONS = {"xysg": "新芽山谷", "fls": "弗利斯城邦", "xll": "夏露露村"}
SIZE = 8192
# 这些区域的底图来自 B站 Wiki 瓦片（z7，8192² 画布）。
TILE_REGIONS = ("xysg", "fls")
# 这些区域只有一张整图（来自星原档案室 promilia.wiki），放在 8192 画布正中，切成同规格瓦片复用整套流程。
# 值：(文件名, 边长, 画布偏移)。点位坐标：x = lng + 偏移，y = 边长 - lat + 偏移。
NATIVE = {"xll": ("tex_minimap_200000.webp", 2048, 3072)}
# 缓存只保留 1/2 和 1/8 缩小版；全分辨率直接读原始瓦片（界面放大、手机网页、离线工具都这样取）。
LEVELS = (2, 8)


def tile_pixel(x, y, px=0, py=0):
    return ((x + 16) * 256 + px, (y + 16) * 256 + py)


def read_image(path, mode=cv2.IMREAD_COLOR):
    return cv2.imread(str(path), mode)


@lru_cache(maxsize=64)
def read_tile(path):
    image = read_image(path) if path.is_file() else None
    return image if image is not None and image.shape == (256, 256, 3) else None


def tile_paths(root, region):
    result = []
    for path in sorted((root / "tiles" / region).glob("*.png")):
        try:
            x, y = map(int, path.stem.split("_"))
        except ValueError:
            continue
        if -16 <= x < 16 and -16 <= y < 16:
            result.append((x, y, path))
    return result


def cache_paths(cache, region, factor):
    stem = f"{region}_z7" + (f"_d{factor}" if factor > 1 else "")
    return cache / f"{stem}.png", cache / f"{stem}_mask.png"


def ensure_native_tiles(root=ROOT / "maps"):
    """把整图区域切成 256 像素瓦片（maps/tiles/<区域>/x_y.png），已切好且比原图新就跳过。"""
    for region, (name, size, offset) in NATIVE.items():
        source = root / "native" / name
        if not source.is_file():
            continue
        target = root / "tiles" / region
        first = offset // 256 - 16
        count = size // 256
        names = [target / f"{first + i}_{first + j}.png" for j in range(count) for i in range(count)]
        mtime = source.stat().st_mtime_ns
        if all(n.is_file() and n.stat().st_mtime_ns >= mtime for n in names):
            continue
        image = cv2.imread(str(source), cv2.IMREAD_UNCHANGED)
        if image is None or image.shape[0] != size or image.shape[1] != size:
            continue
        if image.ndim == 3 and image.shape[2] == 4:  # 透明处铺深色底
            alpha = image[:, :, 3:4].astype(np.float32) / 255
            image = (image[:, :, :3] * alpha + 24 * (1 - alpha)).astype(np.uint8)
        target.mkdir(parents=True, exist_ok=True)
        for j in range(count):
            for i in range(count):
                tile = image[j * 256:(j + 1) * 256, i * 256:(i + 1) * 256]
                cv2.imwrite(str(target / f"{first + i}_{first + j}.png"), tile)


def _drop_full_resolution(cache, region):
    """旧版本生成过全分辨率缓存（每张约 100 MB），现在不再使用，顺手删掉。"""
    for path in cache_paths(cache, region, 1):
        path.unlink(missing_ok=True)


def build_maps(root=ROOT / "maps", status=None, regions=None):
    ensure_native_tiles(root)
    cache = root / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    available = []
    for region in (regions or REGIONS):
        tiles = tile_paths(root, region)
        if not tiles:
            continue
        signature = [(p.name, p.stat().st_size, p.stat().st_mtime_ns) for _, _, p in tiles]
        stamp = cache / f"{region}.json"
        if (stamp.exists() and stamp.read_text(encoding="utf-8") == json.dumps(signature)
                and all(p.is_file() for d in LEVELS for p in cache_paths(cache, region, d))):
            _drop_full_resolution(cache, region)
            available.append(region)
            continue
        if status:
            status("正在生成地图缓存")
        canvas = np.zeros((SIZE, SIZE, 3), np.uint8)
        coverage = np.zeros((SIZE, SIZE), np.uint8)
        complete = True
        for x, y, path in tiles:
            tile = read_image(path)
            if tile is None or tile.shape != (256, 256, 3):
                complete = False
                continue
            left, top = tile_pixel(x, y)
            canvas[top:top+256, left:left+256] = tile
            coverage[top:top+256, left:left+256] = 255
        if not cv2.countNonZero(coverage):
            del canvas, coverage
            continue
        for factor in LEVELS:
            for array, path in zip((canvas, coverage), cache_paths(cache, region, factor)):
                level = cv2.resize(array, (SIZE // factor, SIZE // factor), interpolation=cv2.INTER_AREA)
                temporary = path.with_name(f"{path.stem}.{time.time_ns()}.tmp.png")
                if not cv2.imwrite(str(temporary), level, [cv2.IMWRITE_PNG_COMPRESSION, 1]):
                    raise OSError(f"无法写入地图缓存 {path}")
                temporary.replace(path)
        del canvas, coverage, array, level
        _drop_full_resolution(cache, region)
        if complete:
            temporary = stamp.with_name(f"{stamp.stem}.{time.time_ns()}.tmp")
            temporary.write_text(json.dumps(signature), encoding="utf-8")
            temporary.replace(stamp)
        available.append(region)
    return available


class MapData:
    def __init__(self, region, cache=ROOT / "maps" / "cache"):
        self.region = region
        self.cache = cache
        self.tiles = cache.parent / "tiles" / region
        self.display = {}
        self.levels = {}
        for factor in LEVELS:
            image, mask = cache_paths(cache, region, factor)
            bgr = read_image(image)
            coverage = read_image(mask, cv2.IMREAD_GRAYSCALE)
            if bgr is None or coverage is None:
                raise OSError(f"无法读取地图缓存 {region}")
            self.display[factor] = bgr
            x, y, w, h = cv2.boundingRect(coverage)
            self.levels[factor] = (bgr[y:y+h, x:x+w], coverage[y:y+h, x:x+w], x, y)

    @property
    def image(self):
        """整张全分辨率画布（约 200 MB），只给离线测试和工具用；运行时请用 original_crop 取局部。"""
        return self.original_crop(0, 0, SIZE, SIZE)

    def original_crop(self, left, top, right, bottom):
        crop = np.empty((bottom-top, right-left, 3), np.uint8)
        for ty in range(top//256, (bottom-1)//256+1):
            y = ty*256
            y1, y2 = max(top, y), min(bottom, y+256)
            for tx in range(left//256, (right-1)//256+1):
                x = tx*256
                x1, x2 = max(left, x), min(right, x+256)
                tile = read_tile(self.tiles / f"{tx-16}_{ty-16}.png")
                if tile is None:
                    fallback = self.display[2][y//2:y//2+128, x//2:x//2+128]
                    tile = cv2.resize(fallback, (256, 256), interpolation=cv2.INTER_LINEAR)
                crop[y1-top:y2-top, x1-left:x2-left] = tile[y1-y:y2-y, x1-x:x2-x]
        return crop
