"""Inventory and opt-in downloads for third-party map assets."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Event, Lock
from time import monotonic
from urllib.error import HTTPError
from urllib.request import urlopen
import zipfile

from .mapdata import NATIVE, REGIONS, ROOT, TILE_REGIONS
from .poi import FILES

TILE_BASE = "https://wiki-dev-patch-oss.oss-cn-hangzhou.aliyuncs.com/res/ap/map"
POI_BASE = "https://promilia.wiki/interactive-map"
ICONS = ("teleport-portal", "teleport-star", "teleport-simple", "kibo-puzzle", "challenge", "wumi",
         "astraxiom", "kibo", "viewpoint", "chest", "reading", "repair", "altar-part", "other-play",
         "egg", "sidequest", "task-point", "pending-task", "check")
CELLS = sorted(((x, y) for y in range(-16, 16) for x in range(-16, 16)),
               key=lambda cell: (cell[0] + .5)**2 + (cell[1] + .5)**2)
REQUEST_GAP = .25
_request_lock = Lock()
_last_request = -float("inf")


def _tiles(root, region):
    for x, y in CELLS:
        yield (root / "tiles" / region / f"{x}_{y}.png",
               f"{TILE_BASE}/{region}/1.0/G/7/tile-{x}_{y}.png")


def _pois(root):
    for name, *_ in NATIVE.values():
        yield root / "native" / name, f"{POI_BASE}/native/{name}"
    for name in FILES.values():
        yield root / "poi" / name, f"{POI_BASE}/data/cn-3217420/{name}"
    for name in (*(f"{icon}.png" for icon in ICONS), "boss.svg"):
        yield root / "poi" / "icons" / name, f"{POI_BASE}/assets/game-map-icons/pins/{name}"


def _marker(path):
    return path.with_suffix(path.suffix + ".404")


def missing_assets(root=ROOT / "maps"):
    tiles = {}
    for region in TILE_REGIONS:
        paths = [path for path, _ in _tiles(root, region)]
        present = sum(path.is_file() for path in paths)
        marked = sum(not path.is_file() and _marker(path).is_file() for path in paths)
        tiles[region] = {"present": present, "expected": len(paths), "marked": marked,
                         "missing": len(paths) - present - marked}
    paths = [path for path, _ in _pois(root)]
    missing = [(path.relative_to(root / "poi") if path.is_relative_to(root / "poi")
                else path.relative_to(root)).as_posix() for path in paths if not path.is_file()]
    return {"tiles": tiles, "poi": {"present": len(paths) - len(missing),
                                     "expected": len(paths), "missing": missing}}


def _request_slot(stop_event):
    global _last_request
    with _request_lock:
        delay = max(0, _last_request + REQUEST_GAP - monotonic())
        if stop_event.wait(delay):
            return False
        _last_request = monotonic()
        return True


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    output = NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", suffix=".part",
                                delete=False)
    temporary = Path(output.name)
    try:
        with output:
            output.write(data)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _fetch(path, url, tile, stop_event):
    for attempt in range(3):
        if not _request_slot(stop_event):
            return 0
        try:
            with urlopen(url, timeout=20 if tile else 30) as response:
                data = response.read()
        except (OSError, HTTPException) as error:
            if tile and isinstance(error, HTTPError) and error.code == 404:
                error.close()
                if not stop_event.is_set():
                    _write(_marker(path), b"")
                return 0
            if isinstance(error, HTTPError):
                error.close()
            if stop_event.is_set():
                return 0
            if attempt == 2:
                raise
        else:
            if not stop_event.is_set():
                _write(path, data)
                return 1
            return 0
    return 0


def download_all(progress, stop_event, *, root=ROOT / "maps", regions=TILE_REGIONS,
                 include_poi=True, tile_finished=None, tile_error=None):
    """Report completed missing files (including confirmed absent tiles), then return new files."""
    groups = {
        region: [(path, url) for path, url in _tiles(root, region)
                 if not path.is_file() and not _marker(path).is_file()]
        for region in regions
    }
    pois = [(path, url) for path, url in _pois(root) if not path.is_file()] if include_poi else []
    total = sum(map(len, groups.values())) + len(pois)
    done = new_files = 0
    lock = Lock()
    progress(done, total, "正在准备下载")

    def report(label):
        nonlocal done
        with lock:
            if not stop_event.is_set():
                done += 1
                progress(done, total, label)

    for region, jobs in groups.items():
        if stop_event.is_set():
            break
        remaining = iter(jobs)

        def fetch_tiles():
            count = 0
            while not stop_event.is_set():
                with lock:
                    job = next(remaining, None)
                if job is None:
                    break
                path, url = job
                try:
                    count += _fetch(path, url, True, stop_event)
                except Exception as error:
                    if tile_error is None:
                        stop_event.set()
                        raise
                    tile_error(region, path.stem, error)
                report(f"底图 · {REGIONS.get(region, region)}")
            return count

        count = 0
        if jobs:
            with ThreadPoolExecutor(max_workers=4) as pool:
                workers = [pool.submit(fetch_tiles) for _ in range(min(4, len(jobs)))]
                count = sum(worker.result() for worker in workers)
        new_files += count
        if tile_finished:
            tile_finished(region, count)

    for path, url in pois:
        if stop_event.is_set():
            break
        new_files += _fetch(path, url, False, stop_event)
        report("点位 · 星原档案室")
    return new_files


# —— 从本项目 GitHub 发布页下载素材包（首选；原站逐张抓取只作备用）——
_BUNDLE_MEMBER = re.compile(
    r"maps/(?:tiles/(?:xysg|fls)/-?\d{1,2}_-?\d{1,2}\.png(?:\.404)?"
    r"|poi/tc-\d{6}\.js|poi/icons/[a-z-]{2,32}\.(?:png|svg)|native/tex_minimap_\d{6}\.webp)")
BUNDLE_LIMIT = 300_000_000  # 素材包大小上限（防止异常响应占满磁盘）


def download_bundle(progress, stop_event, *, root=ROOT / "maps", release=None, opener=urlopen):
    """下载 GitHub 发布页的 APbetterMap-assets-*.zip 并只解出缺失文件。

    返回新写入的文件数。取消时返回 0；找不到素材包或网络失败时抛出异常，由调用方改用原站备用。
    """
    from .update import assets_bundle, latest_release
    release = release or latest_release(opener=opener)
    bundle = assets_bundle(release)
    if bundle is None:
        raise LookupError("最新发布里没有素材包")
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    archive = root / ".assets-bundle.zip.part"
    total = bundle["size"] or 0
    received = 0
    progress(0, max(total, 1), "正在从 GitHub 下载素材包")
    try:
        with opener(bundle["url"], timeout=60) as reply, open(archive, "wb") as output:
            while not stop_event.is_set():
                chunk = reply.read(1 << 20)
                if not chunk:
                    break
                received += len(chunk)
                if received > BUNDLE_LIMIT:
                    raise ValueError("素材包大小异常")
                output.write(chunk)
                progress(min(received, total or received), max(total, received, 1),
                         f"GitHub 素材包 · {received / 1e6:.0f}/{(total or received) / 1e6:.0f} MB")
        if stop_event.is_set():
            return 0
        written = 0
        with zipfile.ZipFile(archive) as bundle_zip:
            members = [m for m in bundle_zip.infolist() if not m.is_dir()]
            for member in members:
                name = member.filename.replace("\\", "/")
                if not _BUNDLE_MEMBER.fullmatch(name) or member.file_size > 20_000_000:
                    continue  # 白名单之外的条目（说明文件、异常路径）一律跳过
                target = root / name[len("maps/"):]
                if target.is_file():
                    continue
                _write(target, bundle_zip.read(member))
                written += 1
        return written
    finally:
        archive.unlink(missing_ok=True)
