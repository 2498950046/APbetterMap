"""蓝原更好的地图（APbetterMap）入口。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import logging
from pathlib import Path
from queue import Empty, SimpleQueue
import sys
from threading import Event, Thread
from time import perf_counter

import cv2

from bsm.capture import Capture, configure_process
from bsm.config import load, setup_logging
from bsm.heading import estimate_heading
from bsm.poi import POIIndex
from bsm.locator import Matcher, SCALES, Tracker
from bsm.mapdata import MapData, build_maps, read_image


class LiveWorker:
    def __init__(self, hz, region):
        self.events = SimpleQueue()
        self.selection = SimpleQueue()
        self.stop = Event()
        self.region = region
        self.period = 1 / min(15, max(1, hz))

    def drain(self):
        while True:
            try:
                yield self.events.get_nowait()
            except Empty:
                return

    def status(self, value):
        self.events.put(("status", value))

    def run(self):
        try:
            maps = {region: MapData(region) for region in build_maps(status=self.status)}
            self.events.put(("maps", maps))
            if not maps:
                self.status("未找到地图瓦片")
                return
            points = {}
            for region in maps:
                try:
                    points[region] = POIIndex.load(region)
                except (OSError, ValueError, KeyError):
                    logging.exception("区域 %s 的点位载入失败", region)
            self.events.put(("pois", points))
            matcher = Matcher(maps)
            capture = Capture()
            try:
                with ThreadPoolExecutor(max_workers=1) as executor:
                    self.track(capture, matcher, executor)
            finally:
                capture.close()
        except Exception:
            logging.exception("地图工作线程错误")
            self.status("运行错误，请查看日志")

    def track(self, capture, matcher, executor):
        tracker = Tracker(matcher, self.region)
        generation = epoch = 0
        pending = None
        submitted = -float("inf")
        last_time = None
        previous_state = None
        while not self.stop.is_set():
            start = perf_counter()
            try:
                while True:
                    generation, region = self.selection.get_nowait()
                    tracker = Tracker(matcher, region)
                    epoch += 1
            except Empty:
                pass
            calibrating = False

            def show_calibration():
                nonlocal calibrating
                calibrating = True
                self.status("正在校准小地图")

            try:
                frame, capture_state = capture.grab(start, show_calibration)
            except Exception:
                if previous_state != "抓屏失败":
                    logging.exception("抓屏失败")
                frame, capture_state = None, "抓屏失败"
            if pending and pending[0].done():
                future, request_epoch, sample_time = pending
                try:
                    vote, elapsed = future.result()
                    logging.debug("全图搜索 %.1f 毫秒", elapsed)
                    if request_epoch == epoch and start-sample_time <= 1.2:
                        tracker.offer_global(vote, sample_time)
                except Exception:
                    logging.exception("全图搜索失败")
                pending = None
            fix, state, _ = tracker.step(frame, start)
            state = capture_state or state
            capture.report(state, start)
            if state in ("小地图不可见", "未找到游戏", "抓屏失败"):
                epoch += 1
            elif not fix and pending is None and start-submitted >= 1:
                pending = (executor.submit(timed_search, matcher, frame, tracker.region), epoch, start)
                submitted = start
            located = frame is not None and fix is not None and state == "已定位"
            heading = estimate_heading(frame) if located else None
            elapsed = (perf_counter()-start)*1000
            fps = 1/(start-last_time) if last_time is not None else 0
            last_time = start
            if state != previous_state:
                logging.info("%s", state)
                previous_state = state
            display_state = "正在校准小地图" if calibrating and capture_state != "抓屏失败" else state
            self.events.put(("frame", (generation, fix, display_state, elapsed, fps, heading)))
            self.stop.wait(max(0, self.period - (perf_counter()-start)))


def timed_search(matcher, frame, region):
    start = perf_counter()
    fix = matcher.global_search(frame, SCALES, region)
    return fix, (perf_counter()-start)*1000


def replay(folder, matcher, region=None):
    tracker = Tracker(matcher, region)
    paths = sorted(folder.glob("*.png"))
    if not paths:
        raise ValueError(f"目录中没有截图 {folder}")
    for index, path in enumerate(paths):
        now = int(path.stem)/5 if path.stem.isdecimal() else index/5
        frame = read_image(path)
        start = perf_counter()
        fix, state, mode = tracker.step(frame, now)
        tracking_ms = (perf_counter()-start)*1000 if mode else None
        global_ms = None
        if not fix and state != "小地图不可见" and tracker.search_due(now):
            vote, global_ms = timed_search(matcher, frame, region)
            fix = tracker.offer_global(vote, now)
            if fix:
                state = "已定位"
        yield path, now, fix, state, tracking_ms, global_ms


def selftest(folder):
    maps = {region: MapData(region) for region in build_maps(status=print)}
    matcher = Matcher(maps)
    total = locked = 0
    for path, now, fix, state, _, _ in replay(folder, matcher):
        frame = read_image(path)
        heading = estimate_heading(frame) if state != "小地图不可见" else None
        total += state != "小地图不可见"
        locked += state == "已定位"
        coordinates = (f"{fix.region} {fix.x:.0f},{fix.y:.0f} "
                       f"分数={fix.score:.3f}") if fix else "—"
        angle = "—" if heading is None else f"{heading:.0f}°"
        print(f"{path.name} {state} {coordinates} 朝向={angle}")
    if total:
        print(f"定位 {locked}/{total} ({locked/total:.1%})")


def main():
    parser = argparse.ArgumentParser(description="蓝原更好的地图 APbetterMap")
    parser.add_argument("--selftest", type=Path, metavar="截图目录", help="离线跟踪截图")
    args = parser.parse_args()
    cv2.setNumThreads(2)
    if args.selftest:
        selftest(args.selftest)
        return
    import ctypes
    # 单实例：已经开着就直接退出（不弹窗、不抢焦点）
    _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\APbetterMap.single")
    if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        return
    configure_process()
    setup_logging(console=sys.stderr is not None)
    import tkinter as tk
    from bsm.ui import MapWindow
    settings = load()
    try:
        from bsm.capture import foreground
        previous = foreground()  # 启动前的前台窗口（通常是游戏），稍后还给它
        try:  # 让任务栏显示本软件自己的图标，而不是 Python 的
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("APbetterMap")
        except (AttributeError, OSError):
            pass
        root = tk.Tk()
        root.withdraw()
        icon = Path(__file__).resolve().parent / "assets" / "app.ico"
        if icon.exists():
            root.iconbitmap(default=str(icon))
        worker = LiveWorker(float(settings["hz"]),
                            None if settings["region"] == "auto" else settings["region"])
        window = MapWindow(root, settings, worker)
        window.show(previous)
        Thread(target=worker.run, daemon=True, name="地图定位").start()
        root.mainloop()
    except Exception:
        logging.exception("蓝原更好的地图启动失败")


if __name__ == "__main__":
    main()

