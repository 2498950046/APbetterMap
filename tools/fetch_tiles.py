"""下载 B站 Wiki 社区地图的底图瓦片（缩放级 7）。4 路并发、限速，已有文件会跳过。"""
import os, sys, time, threading, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor
BASE = "https://wiki-dev-patch-oss.oss-cn-hangzhou.aliyuncs.com/res/ap/map/{m}/1.0/G/7/tile-{x}_{y}.png"
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "maps", "tiles")
_lock = threading.Lock(); _last = [0.0]
def _throttle(gap=0.25):
    with _lock:
        w = _last[0] + gap - time.time()
        if w > 0: time.sleep(w)
        _last[0] = time.time()
def get(m, x, y):
    p = os.path.join(ROOT, m, f"{x}_{y}.png")
    if os.path.exists(p) or os.path.exists(p + ".404"): return 0
    for attempt in range(3):
        _throttle()
        try:
            data = urllib.request.urlopen(BASE.format(m=m, x=x, y=y), timeout=20).read()
            with open(p + ".part", "wb") as f: f.write(data)
            os.replace(p + ".part", p); return 1
        except urllib.error.HTTPError as e:
            if e.code in (403, 404): open(p + ".404", "w").close(); return 0
        except Exception as e:
            err = e
    print("ERR", m, x, y, err, flush=True); return 0
for m in sys.argv[1:] or ["xysg", "fls"]:
    os.makedirs(os.path.join(ROOT, m), exist_ok=True)
    # 从中心往外下载，先拿到可玩区域
    cells = sorted(((x, y) for y in range(-16, 16) for x in range(-16, 16)), key=lambda c: (c[0] + .5) ** 2 + (c[1] + .5) ** 2)
    with ThreadPoolExecutor(4) as ex:
        n = sum(ex.map(lambda c: get(m, *c), cells))
    print(m, "done, new tiles:", n, flush=True)
