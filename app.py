"""蓝原更好的地图（APbetterMap）入口。"""
import argparse
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import logging
from pathlib import Path
from queue import Empty, SimpleQueue
import sys
from tempfile import TemporaryFile
from threading import Event, Thread
from time import perf_counter

import cv2

from bsm.assets import download_all, download_bundle, missing_assets
from bsm.capture import Capture, configure_process
from bsm.config import load, setup_logging
from bsm.heading import estimate_heading
from bsm.kibo_catch import CatchMonitor, WinOcr, analyze_catch_frame
from bsm.automark import (AutoMarkMonitor, EXP_INTERVAL, FIX_MAX_AGE, TOAST_INTERVAL, classify_toasts,
                         exp_popup_region, has_exp_badge, has_pickup_text, pickup_region,
                         pickup_text_band, read_exp)
from bsm.overlay import intersects_roi
from bsm.mount import MountMonitor, detect_mount_state
from bsm.poi import FILES, POIIndex
from bsm.locator import Matcher, SCALES, Tracker
from bsm.mapdata import ROOT, MapData, build_maps, read_image


def map_error_message(error):
    return f"地图文件读取失败：{error}。请完整解压到可写的普通文件夹后重试"


class LiveWorker:
    def __init__(self, hz, region):
        self.events = SimpleQueue()
        self.selection = SimpleQueue()
        self.stop = Event()
        self.sweep_active = Event()
        self.auto_done_options = False, None
        self.asset_stop = Event()
        self.asset_thread = None
        self.asset_results = SimpleQueue()
        self.map_retry = Event()
        self.region = region
        self.tracking_selection = 0, region
        self.tracking_maps = None
        self.sampling_errors = {"自动标记": deque(), "刷奇波识别": deque()}
        self.sampling_logged = set()
        self.sampling_paused = set()
        self.map_error = None
        self.period = 1 / min(15, max(1, hz))

    def drain(self):
        while True:
            try:
                yield self.events.get_nowait()
            except Empty:
                return

    def status(self, value):
        self.events.put(("status", value))

    def start_asset_download(self):
        if self.stop.is_set() or (self.asset_thread and self.asset_thread.is_alive()):
            return False
        self.asset_stop = Event()
        self.asset_thread = Thread(target=self.download_assets, args=(self.asset_stop,),
                                   daemon=True, name="素材下载")
        self.asset_thread.start()
        return True

    def cancel_asset_download(self):
        self.asset_stop.set()

    def download_assets(self, stop_event):
        report = lambda *progress: self.events.put(("assets_progress", progress))  # noqa: E731
        try:
            try:
                # 首选本项目 GitHub 发布页的素材包：一次下载，不给原站逐张抓取增加负担。
                download_bundle(report, stop_event)
            except Exception:  # noqa: BLE001 — 素材包不可用时再回退到原站
                if stop_event.is_set():
                    raise
                logging.warning("GitHub 素材包不可用，改从原站下载", exc_info=True)
            if not stop_event.is_set():
                download_all(report, stop_event)  # 只会补齐仍缺的文件；素材包齐全时这里几乎不发请求
        except Exception:
            logging.exception("地图素材下载失败")
            self.asset_results.put("下载失败，请检查网络和文件夹写入权限")
        else:
            self.asset_results.put("已取消下载" if stop_event.is_set() else None)

    def assets_finished(self):
        if self.asset_thread is None or self.asset_thread.is_alive():
            return False
        try:
            error = self.asset_results.get_nowait()
        except Empty:
            return False
        if error:
            self.events.put(("assets_error", error))
            return False
        return True

    def publish_pois(self, regions):
        points = {}
        for region in regions:
            if not (ROOT / "maps" / "poi" / FILES[region]).is_file():
                continue
            try:
                points[region] = POIIndex.load(region)
            except (OSError, ValueError, KeyError):
                logging.exception("区域 %s 的点位载入失败", region)
        self.events.put(("pois", points))

    def load_maps(self):
        """逐个区域准备地图：先上次所在的区域，准备好一个就立刻显示，不必等三张都好。"""
        from bsm.mapdata import REGIONS, cache_paths
        first = self.region or getattr(self, "prefer", None)
        order = sorted(REGIONS, key=lambda region: region != first)
        cache = ROOT / "maps" / "cache"
        maps, points = {}, {}
        errors = []
        for i, region in enumerate(order, 1):
            name = REGIONS[region]
            try:
                cold = not all(path.is_file() for path in cache_paths(cache, region, 2))
                self.events.put(("loading", f"正在生成地图缓存 {i}/{len(order)}：{name}" if cold
                                 else f"正在读取地图 {i}/{len(order)}：{name}"))
                for available in build_maps(regions=[region]):
                    maps[available] = MapData(available)
            except (OSError, cv2.error) as error:
                logging.exception("区域 %s 的地图载入失败", region)
                errors.append(f"{name}：{error}")
                continue
            if region not in maps:
                continue
            self.events.put(("maps", dict(maps)))
            if (ROOT / "maps" / "poi" / FILES[region]).is_file():
                try:
                    points[region] = POIIndex.load(region)
                except (OSError, ValueError, KeyError):
                    logging.exception("区域 %s 的点位载入失败", region)
                self.events.put(("pois", dict(points)))
        self.map_error = map_error_message(errors[0]) if errors else None
        self.events.put(("loading", self.map_error))
        if self.map_error:
            self.status(self.map_error)
        return maps

    def report_missing_assets(self):
        summary = missing_assets()
        if any(tile["missing"] for tile in summary["tiles"].values()) or summary["poi"]["missing"]:
            self.events.put(("assets_missing", summary))

    def reload_requested(self):
        if self.assets_finished():
            self.map_retry.clear()
            return self.refresh_assets()
        if self.map_retry.is_set():
            self.map_retry.clear()
            maps = self.load_maps()
            self.report_missing_assets()
            if not maps and self.map_error is None:
                self.events.put(("loading", "地图文件读取失败：未找到地图瓦片"))
            return maps
        return None

    def refresh_assets(self):
        maps = self.load_maps()
        if not maps and self.map_error:
            self.events.put(("assets_error", self.map_error))
            self.report_missing_assets()
            return None
        self.events.put(("assets_ready", None))
        self.report_missing_assets()
        if not maps:
            self.events.put(("loading", "地图文件读取失败：未找到地图瓦片"))
        return maps

    def run(self):
        try:
            # Cache building already discovers usable regions independently,
            # including native maps and regions with partial tile coverage.
            maps = self.load_maps()
            if self.stop.is_set():
                return
            self.report_missing_assets()
            if not maps and self.map_error is None:
                self.events.put(("loading", "地图文件读取失败：未找到地图瓦片"))
            while not maps and not self.stop.wait(.1):
                maps = self.reload_requested() or {}
            if self.stop.is_set() or not maps:
                return
            self.tracking_maps = maps
            failures = deque()
            while not self.stop.is_set():
                try:
                    matcher = Matcher(self.tracking_maps)
                    capture = Capture()
                    try:
                        with ThreadPoolExecutor(max_workers=1) as executor:
                            self.track(capture, matcher, executor)
                    finally:
                        capture.close()
                    return
                except Exception:
                    logging.exception("地图工作线程错误")
                    if self.stop.is_set():
                        return
                    if self.count_recent_failure(failures) > 5:
                        self.status("运行错误，请查看日志")
                        return
                    self.status("定位出错，正在重启定位…")
                    if self.stop.wait(1):
                        return
        except Exception:
            logging.exception("地图工作线程错误")
            self.status("运行错误，请查看日志")

    @staticmethod
    def count_recent_failure(failures):
        now = perf_counter()
        while failures and now - failures[0] > 60:
            failures.popleft()
        failures.append(now)
        return len(failures)

    def sample_optional(self, feature, sample, *args):
        if feature in self.sampling_paused:
            return
        try:
            sample(*args)
        except Exception as error:
            key = feature, type(error)
            if key not in self.sampling_logged:
                self.sampling_logged.add(key)
                logging.exception("%s出错", feature)
            if self.count_recent_failure(self.sampling_errors[feature]) >= 3:
                self.sampling_paused.add(feature)
                suffix = "（详见日志）" if feature == "自动标记" else ""
                self.events.put(("sampling_paused", f"{feature}出错，已暂停{suffix}"))

    def track(self, capture, matcher, executor):
        generation, region = self.tracking_selection
        tracker = Tracker(matcher, region)
        epoch = 0
        pending = None
        last_time = None
        previous_state = None
        previous_window = (None, None, None)
        sweep = SweepSampler(capture, self.events)
        while not self.stop.is_set():
            refreshed = self.reload_requested()
            if refreshed:
                self.tracking_maps = refreshed
                matcher = Matcher(refreshed)
                tracker = Tracker(matcher, tracker.region)
                epoch += 1
            start = perf_counter()
            try:
                while True:
                    generation, region = self.selection.get_nowait()
                    self.tracking_selection = generation, region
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
                previous_circle = capture.circle
                frame, capture_state = capture.grab(start, show_calibration)
            except Exception:
                if previous_state != "抓屏失败":
                    logging.exception("抓屏失败")
                frame, capture_state = None, "抓屏失败"
            snapshot = capture.window_snapshot
            if capture.circle != previous_circle or snapshot[0] != previous_window[0]:
                tracker = Tracker(matcher, tracker.region)
                epoch += 1
            if snapshot != previous_window:
                previous_window = snapshot
                self.events.put(("roi", snapshot))
            was_visible = tracker.visible
            fix, state, _ = tracker.step(frame, start)
            if tracker.visible != was_visible or (pending and fix):
                epoch += 1
            if pending and pending[0].done():
                future, request_epoch, sample_time, scope = pending
                try:
                    vote, elapsed = future.result()
                    logging.debug("全图搜索 %.1f 毫秒", elapsed)
                    if request_epoch == epoch and tracker.visible and start-sample_time <= 5:
                        fix = tracker.verify_search(vote, frame, start, sample_time, scope)
                        if fix:
                            state = "已定位"
                except Exception:
                    logging.exception("全图搜索失败")
                pending = None
            state = capture_state or state
            capture.report(state, start)
            if tracker.visible and not fix and pending is None and tracker.search_due(start):
                scope = tracker.search_region
                pending = executor.submit(timed_search, matcher, frame, scope), epoch, start, scope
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
            if "刷奇波识别" not in self.sampling_paused:
                args = start, snapshot, fix if located else None, generation
                if self.sweep_active.is_set():
                    self.sample_optional("刷奇波识别", sweep.sample, *args)
                elif sweep.active:
                    self.sample_optional("刷奇波识别", sweep.reset)
            self.sample_optional("自动标记", sweep.sample_auto, start, snapshot,
                                 fix if located else None, generation, self.auto_done_options)
            period = 1 if capture_state == "未找到游戏" else self.period
            self.stop.wait(max(0, period - (perf_counter()-start)))


class SweepSampler:
    """游戏前台时读取按键状态和结算/HUD 像素。"""

    def __init__(self, capture, events):
        self.capture, self.events = capture, events
        self.mount = MountMonitor()
        self.catch = CatchMonitor()
        self.ocr = WinOcr()
        self.context = None
        self.auto_context = None
        self.reset()

    def sample_auto(self, now, snapshot, fix, generation, options):
        enabled, overlay_rect = options
        hwnd, client, _ = snapshot
        context = hwnd, client[2:] if client else None, generation, enabled
        if context != self.auto_context:
            self.auto_context = context
            self.auto = AutoMarkMonitor()
            self.auto_fix = self.auto_start_fix = None
            self.next_exp = self.next_pickup = 0
        if not enabled or not client or self.ocr.unavailable:
            return
        if fix is not None:
            self.auto_fix = now, fix
        fresh = self.auto_fix is not None and now - self.auto_fix[0] <= FIX_MAX_AGE
        if not fresh:
            self.auto.finish(now, next_episode=True)
            self.auto_start_fix = None
            if self.auto.pending_puzzle is None:
                return
        size = client[2:]
        if now >= self.next_exp:
            self.next_exp = now + EXP_INTERVAL
            crop = self.capture.grab_client(region=exp_popup_region(*size))
            if crop is None:
                self.auto.pending_puzzle = None
                return
            visible = has_exp_badge(crop) and read_exp(crop, self.ocr.recognize) is not None
            started = self.auto.observe(now, visible, self.auto_fix[0] if fresh else None)
            puzzle = self.auto.finish_puzzle(now)
            if puzzle is not None:
                self.events.put(("auto_done", (generation, puzzle[1], "puzzle_loot", now)))
            event = self.auto.finish(now, next_episode=started)
            if event and self.auto_start_fix is not None:
                self.events.put(("auto_done", (generation, self.auto_start_fix, event[2], now)))
                self.auto_start_fix = None
            if started:
                self.auto.start(now)
                self.auto_start_fix = self.auto_fix[1]
        if fresh and now >= self.next_pickup:
            self.next_pickup = now + TOAST_INTERVAL
            left = pickup_region(*size)
            left_screen = left[0] + client[0], left[1] + client[1], *left[2:]
            if overlay_rect is not None and intersects_roi(overlay_rect, left_screen, margin=0):
                return
            pickup = self.capture.grab_client(region=left)
            if pickup is None:
                return
            band = pickup_text_band(pickup)
            if has_pickup_text(band):
                hint = self.auto.observe_toast(now, classify_toasts(self.ocr.recognize(band)),
                                               self.auto_fix[1])
                if hint:
                    self.events.put(("auto_done", (generation, self.auto_fix[1], hint, now)))

    def reset(self):
        self.active = False
        self.keys = None
        self.pressed_until = -1
        self.anchor = None
        self.next_mount = self.next_catch = 0
        self.mount.reset()
        self.catch.reset()

    def sample(self, now, snapshot, fix, generation):
        hwnd, client, _ = snapshot
        context = hwnd, client[2:] if client else None, generation
        if context != self.context:
            self.context = context
            self.reset()
        keys = self.capture.character_keys()
        if keys is None or not client:
            if self.active:
                self.reset()
            return
        down, tapped = keys
        if self.keys is not None and (down - self.keys or (tapped and not down)):
            self.pressed_until = now + 1
        self.keys = down
        if not self.active:
            self.active = True
            self.ocr.initialize()
        if fix is not None:
            if now >= self.next_mount:
                self.next_mount = now + .25
                hud = self.capture.grab_client(mount_only=True)
                if hud is not None:
                    self.mount.update(detect_mount_state(hud, client[2:]))
            self.catch.reset()
            self.anchor = now, fix
            pressed = now <= self.pressed_until
            self.pressed_until = -1
            self.events.put(("sweep_fix", (generation, fix, self.mount.state.mounted, pressed, now)))
            return
        if self.ocr.unavailable or not self.anchor or now < self.next_catch:
            return
        anchor_time, anchor = self.anchor
        # 结算会隐藏小地图，只使用进入结算前的近期位置。
        if now - anchor_time > 30:
            return
        self.next_catch = now + .6
        frame = self.capture.grab_client()
        if frame is None:
            return
        result = analyze_catch_frame(frame, self.ocr.recognize, enhance=True)
        action = self.catch.evaluate(result, now)
        if action is None:
            return
        if action[0] == "new":
            catch_id = uuid.uuid4().hex[:12]
            self.catch.bind_id(catch_id)
        else:
            catch_id = action[1]
        self.events.put(("sweep_catch", (generation, anchor, catch_id, action[0], result, frame)))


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
            scope = tracker.search_region
            vote, global_ms = timed_search(matcher, frame, scope)
            fix = tracker.finish_search(vote, now, scope)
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


def make_lan(maps_getter):
    from bsm.lan import LanServer
    return LanServer(maps_getter)


def bring_existing_window_to_front():
    """已经开着一个时：把它的窗口调到最前面（用户主动双击启动，属于正常激活）；
    如果窗口所在的显示器已断开（窗口在所有屏幕之外），先挪回主屏幕。"""
    import ctypes
    from ctypes import wintypes as w
    user = ctypes.windll.user32
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except OSError:
        pass
    hwnd = user.FindWindowW(None, "蓝原更好的地图 · APbetterMap")
    if not hwnd:
        return
    if user.IsIconic(hwnd):
        user.ShowWindow(hwnd, 9)  # SW_RESTORE
    user.MonitorFromWindow.restype = w.HMONITOR
    if not user.MonitorFromWindow(w.HWND(hwnd), 0):  # MONITOR_DEFAULTTONULL：不在任何显示器上
        user.SetWindowPos(w.HWND(hwnd), None, 80, 80, 0, 0, 0x0001 | 0x0004)  # NOSIZE | NOZORDER
    user.ShowWindow(hwnd, 5)  # SW_SHOW
    user.SetForegroundWindow(hwnd)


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
        bring_existing_window_to_front()
        return
    configure_process()
    startup_error = None
    try:
        with TemporaryFile(dir=ROOT):
            pass
        setup_logging(console=sys.stderr is not None)
    except OSError as error:
        startup_error = map_error_message(f"软件目录或日志目录无法写入（{error}）")
    import tkinter as tk
    from bsm.ui import MapWindow
    settings = load()
    from bsm.hotkey import GlobalHotkey
    hotkey = GlobalHotkey()
    done_hotkey = GlobalHotkey(binding_id=2)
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
        from bsm.mapdata import RESOURCES
        icon = RESOURCES / "assets" / "app.ico"
        if icon.exists():
            root.iconbitmap(default=str(icon))
        worker = LiveWorker(float(settings["hz"]),
                            None if settings["region"] == "auto" else settings["region"])
        worker.prefer = settings.get("last_region")  # 先加载上次所在的区域
        if startup_error:
            worker.events.put(("loading", startup_error))
            worker.status(startup_error)
        Thread(target=worker.run, daemon=True, name="地图定位").start()
        window = MapWindow(root, settings, worker, make_lan, hotkey, done_hotkey)
        window.show(previous)
        if not hotkey.start(window.overlay.settings["hotkey"]):
            window.overlay_key_notice.set("快捷键被占用")
        if not done_hotkey.start(window.overlay.settings["done_hotkey"]):
            window.done_key_notice.set("快捷键被占用")
        window.search_migration()
        root.mainloop()
    except Exception:
        logging.exception("蓝原更好的地图启动失败")
    finally:
        hotkey.stop()
        done_hotkey.stop()


if __name__ == "__main__":
    main()

