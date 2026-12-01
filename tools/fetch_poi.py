"""下载互动地图点位数据与图标（来源：星原档案室 promilia.wiki）。

仓库里不附带这些第三方素材；首次使用时运行一次：
    python tools/fetch_poi.py
已存在的文件会跳过。请求之间留间隔，避免给原站带来压力。
"""
import os
import time
import urllib.request

BASE = "https://promilia.wiki/interactive-map"
DATA = ("tc-100000", "tc-101000")  # 新芽山谷、弗利斯城邦
ICONS = ("teleport-portal", "teleport-star", "teleport-simple", "kibo-puzzle", "challenge", "wumi",
         "astraxiom", "kibo", "viewpoint", "chest", "reading", "repair", "altar-part", "other-play",
         "egg", "sidequest", "task-point", "pending-task", "check")
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "maps", "poi")


def fetch(url, path):
    if os.path.exists(path):
        return False
    data = urllib.request.urlopen(url, timeout=30).read()
    with open(path + ".part", "wb") as output:
        output.write(data)
    os.replace(path + ".part", path)
    time.sleep(.3)
    return True


def main():
    os.makedirs(os.path.join(ROOT, "icons"), exist_ok=True)
    count = 0
    for name in DATA:
        count += fetch(f"{BASE}/data/cn-3217420/{name}.js", os.path.join(ROOT, f"{name}.js"))
    for name in ICONS:
        count += fetch(f"{BASE}/assets/game-map-icons/pins/{name}.png",
                       os.path.join(ROOT, "icons", f"{name}.png"))
    count += fetch(f"{BASE}/assets/game-map-icons/pins/boss.svg", os.path.join(ROOT, "icons", "boss.svg"))
    print("点位数据下载完成，新文件", count, "个")


if __name__ == "__main__":
    main()
