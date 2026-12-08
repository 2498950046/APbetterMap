"""Follow a route using observed travel direction and bounded Windows input."""
from collections import deque
import ctypes as c
from ctypes import wintypes as w
import logging
import math
from random import uniform
from threading import Event, Lock, Thread
from time import perf_counter, sleep

from . import capture
from .hotkey import GlobalHotkey
from .locator import MAX_SPEED


START_RADIUS = 100.0
FINISH_RADIUS = 100.0
JOIN_DISTANCE = 15.0
MAX_DEVIATION = 45.0
MAX_SAMPLE_AGE = .55
PROVISIONAL_FIX_SAMPLES = 3
REACQUIRE_TIMEOUT = 30.0
BRAKE_DURATION = .25
FLIGHT_DIGITS = "123"
DIGIT_HOLD = .08
TURN_SETTLE = .48
HEADING_WINDOW = .35
TURN_INTERVAL = .17
TURN_FEEDBACK_DELAY = .38
GAIN_SAMPLE_INTERVAL = .80
MIN_TRAVEL_DISTANCE = 1.8
NO_MOVEMENT_TIMEOUT = 2.8
MIN_ROUTE_PROGRESS = 4.0
MAX_TURN_WITHOUT_PROGRESS = 270
KEY_UP_SETTLE = .06
CONTROLLING = {"running", "reacquiring"}
ACTIVE = CONTROLLING | {"ready", "paused", "line_complete", "transfer"}


class MouseInput(c.Structure):
    _fields_ = [("x", w.LONG), ("y", w.LONG), ("data", w.DWORD),
                ("flags", w.DWORD), ("time", w.DWORD), ("extra", c.c_size_t)]


class KeyboardInput(c.Structure):
    _fields_ = [("vk", w.WORD), ("scan", w.WORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("extra", c.c_size_t)]


class InputData(c.Union):
    _fields_ = [("mouse", MouseInput), ("keyboard", KeyboardInput)]


class Input(c.Structure):
    _fields_ = [("kind", w.DWORD), ("data", InputData)]


class FlightInput:
    def __init__(self):
        self.send_input = capture.bind(capture.user, "SendInput", w.UINT,
                                       w.UINT, c.POINTER(Input), c.c_int)
        map_key = capture.bind(capture.user, "MapVirtualKeyW", w.UINT, w.UINT, w.UINT)
        self.forward_scan, self.backward_scan = (map_key(ord(key), 0) for key in "WS")
        self.digit_scans = {digit: map_key(ord(digit), 0) for digit in FLIGHT_DIGITS}
        if not self.forward_scan or not self.backward_scan or not all(self.digit_scans.values()):
            raise OSError("无法识别飞行按键")
        self.foreground = capture.foreground
        self.key_state = capture.bind(capture.user, "GetAsyncKeyState", c.c_short, c.c_int)

    def send(self, event):
        if self.send_input(1, c.byref(event), c.sizeof(event)) != 1:
            raise OSError(c.get_last_error(), "Windows 未接收键鼠输入")

    def key(self, scan, pressed):
        flags = 0x0008 | (0 if pressed else 0x0002)  # SCANCODE, KEYUP
        self.send(Input(1, InputData(keyboard=KeyboardInput(0, scan, flags))))

    def forward(self, pressed):
        self.key(self.forward_scan, pressed)

    def backward(self, pressed):
        if pressed and self.key_state(ord("S")) & 0x8000:  # Already pressed by the player.
            return False
        self.key(self.backward_scan, pressed)
        return True

    def select_digit(self, digit, pressed):
        if pressed and self.key_state(ord(digit)) & 0x8000:
            return False
        self.key(self.digit_scans[digit], pressed)
        return True

    def turn(self, delta):
        flags = 0x0001 | 0x2000  # MOUSEEVENTF_MOVE, MOUSEEVENTF_MOVE_NOCOALESCE
        self.send(Input(0, InputData(mouse=MouseInput(delta, 0, 0, flags))))

    def manual_control(self, ignore_forward, ignore_backward):
        if not ignore_backward and self.key_state(ord("S")) & 0x8000:
            return "brake"
        keys = (0x01, 0x02, 0x11, 0x12, 0x20, ord("A"), ord("D"))
        if any(self.key_state(key) & 0x8000 for key in keys) or (
                not ignore_forward and self.key_state(ord("W")) & 0x8000):
            return "other"
        return None


def bearing(first, second):
    return math.degrees(math.atan2(second[0] - first[0], first[1] - second[1]))


def angle_difference(target, current):
    return (target - current + 180) % 360 - 180


def projection(position, start, end):
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = math.hypot(dx, dy)
    along = ((position[0] - start[0]) * dx + (position[1] - start[1]) * dy) / length
    cross = (dx * (position[1] - start[1]) - dy * (position[0] - start[0])) / length
    return along, cross, length


class RouteFlight:
    def __init__(self, stop):
        self.stop = stop
        self.lock = Lock()
        self.input = None
        self.thread = None
        self.next_line_key = GlobalHotkey(3, action=self.next_line)
        self.toggle_key = GlobalHotkey(4, action=self.toggle)
        self.samples = None, None
        self.last_candidate = None
        self.consistent_fixes = 0
        self.status = ("idle", "", 0, 0, None, None, 0)
        self.phase = "idle"
        self.forward_until = None
        self.released_at = -math.inf
        self.retry_release_at = 0
        self.brake_until = None
        self.brake_released_at = -math.inf
        self.brake_requested = False
        self.digit_down = None
        self.next_digit_at = None
        self.scene_obstacle = None

    def scene_context(self):
        with self.lock:
            if (self.phase == "running" and self.forward_until is not None
                    and self.last_observed_yaw is not None):
                settled_at = max(self.flight_started_at, self.last_command + TURN_SETTLE + TURN_FEEDBACK_DELAY)
                return self.client, self.generation, settled_at
        return None

    def sample(self, at, client, generation, fix, *, searching=False, provisional=False):
        # One writer (the capture thread), immutable snapshot for the control thread.
        previous = self.last_candidate
        self.last_candidate = (at, client, generation, fix) if fix is not None and client is not None else None
        if self.last_candidate is None:
            self.consistent_fixes = 0
        else:
            self.consistent_fixes = 1 + self.consistent_fixes if self.continues_track(previous) else 1
        if provisional and self.consistent_fixes < PROVISIONAL_FIX_SAMPLES:
            fix = None
        self.samples = (at, client, generation, fix, searching), self.samples[0]

    def continues_track(self, previous):
        if previous is None:
            return False
        at, client, generation, fix = self.last_candidate
        last_at, last_client, last_generation, last_fix = previous
        elapsed = at - last_at
        return (client == last_client and generation == last_generation and fix.region == last_fix.region
                and 0 < elapsed <= MAX_SAMPLE_AGE
                and abs(fix.scale - last_fix.scale) <= .08 * last_fix.scale
                and math.hypot(fix.x - last_fix.x, fix.y - last_fix.y) <= 10 + MAX_SPEED * elapsed)

    def arm(self, region, strokes, meters_per_pixel):
        if self.phase in ACTIVE:
            return "已有自动跑会话"
        if self.forward_until is not None or self.brake_until is not None:
            return "正在停飞，请稍后再试"
        # Keep a snapshot of the selected route if someone edits their drawing mid-flight.
        lines = []
        for stroke in strokes:
            points = []
            for x, y in stroke["points"]:
                point = x * meters_per_pixel, y * meters_per_pixel
                if not points or math.dist(points[-1], point) >= .05:
                    points.append(point)
            if len(points) >= 2:
                lines.append(tuple(points))
        if not lines:
            return "这条路线没有可运行的线段"
        lines = tuple(lines)

        try:
            if self.input is None:
                self.input = FlightInput()
            for hotkey, key in ((self.next_line_key, "="), (self.toggle_key, "-")):
                if not hotkey.start(key):
                    self.release_hotkeys()
                    return f"无法注册全局快捷键 {key}，请检查是否被占用"
        except (AttributeError, OSError):
            logging.exception("无法初始化自动跑输入")
            self.release_hotkeys()
            return "无法初始化 Windows 键鼠输入"

        with self.lock:
            same_route = self.phase == "aborted" and self.region == region and self.lines == lines
            if same_route:
                self.line = self.rearm_line
            else:
                self.line = 0
                self.completed_lines = set()
            self.can_choose_line = not same_route or self.can_choose_line
            self.region = region
            self.scale = meters_per_pixel
            self.lines = lines
            self.waypoint = 1
            self.position = None
            self.digit_index = 0
            self.gain = .30
            self.measured_turn = False
            self.steering_client = None
            self.set_phase("ready", "飞到路线附近，切回游戏后按 - 开始")
        if self.thread is None:
            self.thread = Thread(target=self.run, daemon=True, name="沿路线飞行")
            self.thread.start()
        return None

    def release_hotkeys(self):
        self.toggle_key.stop()
        self.next_line_key.stop()

    def close(self):
        self.abort()
        self.release_hotkeys()
        if self.thread is not None:
            self.thread.join(timeout=1)

    def set_phase(self, phase, message):
        self.phase = phase
        start = None
        if phase in ACTIVE:
            start = tuple(value / self.scale for value in self.lines[self.line][0])
        line_number = self.line + 1
        status = phase, message, len(self.completed_lines), len(self.lines), self.region, start, line_number
        if status != self.status:
            self.status = status
            logging.info("沿路线飞行 第 %s/%s 条 %s", min(self.line + 1, len(self.lines)),
                         len(self.lines), message)

    def release_forward(self, now):
        if self.forward_until is None:
            return
        try:
            self.input.forward(False)
        except OSError:
            logging.exception("释放自动跑前进键失败，将重试")
            self.retry_release_at = now + .2
        else:
            self.forward_until = None
            self.released_at = now

    def stop_motion(self, now):
        if self.forward_until is not None:
            self.brake_requested = True
            self.release_forward(now)
        self.update_brake(now)
        self.next_digit_at = None
        self.release_digit(now)

    def release_digit(self, now):
        if self.digit_down is not None:
            digit, _ = self.digit_down
            try:
                self.input.select_digit(digit, False)
            except OSError:
                logging.exception("释放自动寻路数字键 %s 失败，将重试", digit)
                self.digit_down = digit, now + .2
            else:
                self.digit_down = None

    def switch_digit(self, now):
        if self.next_digit_at is None:
            self.next_digit_at = now + uniform(2, 3)
        elif now >= self.next_digit_at and self.digit_down is None:
            digit = FLIGHT_DIGITS[self.digit_index]
            if self.input.select_digit(digit, True):
                self.digit_down = digit, now + DIGIT_HOLD
                self.digit_index = (self.digit_index + 1) % len(FLIGHT_DIGITS)
            self.next_digit_at = now + uniform(2, 3)

    def update_brake(self, now):
        if not self.brake_requested and self.brake_until is None:
            return
        focused = self.input.foreground() == self.client[0]
        if self.brake_until is not None and (not focused or now >= self.brake_until):
            try:
                self.input.backward(False)
            except OSError:
                logging.exception("释放自动寻路 S 键失败，将重试")
                self.brake_until = now + .2
            else:
                self.brake_until = None
                self.brake_released_at = now
        if self.brake_requested and not focused:
            self.brake_requested = False
        if self.brake_requested and self.forward_until is None and self.brake_until is None:
            self.brake_requested = False
            try:
                if self.input.backward(True):
                    self.brake_until = now + BRAKE_DURATION
                    logging.info("沿路线飞行 已松开 W，短按 S 停飞")
            except OSError:
                logging.exception("发送自动寻路 S 键失败")

    def abort(self):
        with self.lock:
            self.stop_motion(perf_counter())
            if self.phase in ACTIVE:
                self.rearm_line = (self.line + (self.phase == "line_complete")) % len(self.lines)
                self.set_phase("aborted", "已中止")

    def pause(self, reason, now, *, allow_finish=False):
        distance = self.distance_to_finish(now) if allow_finish else None
        if distance is not None:
            self.finish_leg(now, distance)
            return
        self.stop_motion(now)
        self.set_phase("paused", reason + "，按 - 继续")

    def toggle(self):
        with self.lock:
            now = perf_counter()
            if self.phase in CONTROLLING:
                self.pause("已手动暂停", now, allow_finish=self.phase == "running")
            elif self.phase in {"ready", "paused", "transfer"} and self.forward_until is None:
                if self.brake_until is not None:
                    self.set_phase(self.phase, "正在停飞，稍后按 - 继续")
                else:
                    self.start_leg(now)

    def next_line(self):
        with self.lock:
            if self.phase not in ACTIVE or len(self.lines) < 2:
                return
            now = perf_counter()
            distance = self.distance_to_finish(now) if self.phase in {"running", "paused"} else None
            if distance is not None:
                self.finish_leg(now, distance)
            self.stop_motion(now)
            if self.line not in self.completed_lines and self.phase != "transfer":
                logging.info("沿路线飞行 第 %s/%s 条手动跳过", self.line + 1, len(self.lines))
            self.line = (self.line + 1) % len(self.lines)
            self.waypoint = 1
            self.can_choose_line = False
            self.set_phase("transfer", "已切换路线，手动传送到本条附近后按 -")

    def distance_to_finish(self, now):
        current, _ = self.samples
        if current is None:
            return None
        at, client, generation, fix, _ = current
        if (not fix or not client or client != self.client or generation != self.generation
                or fix.region != self.region or now - at > MAX_SAMPLE_AGE
                or self.input.foreground() != client[0]):
            return None
        distance = math.dist((fix.x * self.scale, fix.y * self.scale), self.lines[self.line][-1])
        return distance if distance <= FINISH_RADIUS else None

    def start_leg(self, now):
        current, previous = self.samples
        if not current or not previous:
            self.set_phase(self.phase, "等待小地图稳定定位后按 -")
            return
        at, client, generation, fix, _ = current
        last_at, last_client, last_generation, last_fix, _ = previous
        phase = self.phase
        if not client or self.input.foreground() != client[0]:
            self.set_phase(phase, "切回游戏窗口后按 -")
            return
        if (not fix or not last_fix or not 0 < at - last_at <= MAX_SAMPLE_AGE
                or now - at > MAX_SAMPLE_AGE or client != last_client
                or generation != last_generation or fix.region != self.region
                or last_fix.region != self.region):
            self.set_phase(phase, "等待小地图稳定定位后按 -")
            return
        point = fix.x * self.scale, fix.y * self.scale
        prior = last_fix.x * self.scale, last_fix.y * self.scale
        if math.dist(point, prior) > 8:
            self.set_phase(phase, "等待角色稳定后按 -")
            return
        distance, line, waypoint = self.nearest_segment(point)
        if distance > START_RADIUS:
            self.set_phase(phase, f"距可接入路线 {distance:.0f} 米，飞到 {START_RADIUS:.0f} 米内后按 -")
            return
        self.line, self.waypoint = line, waypoint
        self.can_choose_line = False
        self.client = client
        self.generation = generation
        start, end = self.lines[line][waypoint - 1:waypoint + 1]
        along, _, length = projection(point, start, end)
        self.joining_route = distance > JOIN_DISTANCE or along > length + 7
        self.reset_motion(now, at, point)
        self.set_phase("running", "正在接近路线" if self.joining_route else "正在沿路线飞行")

    def nearest_segment(self, point):
        nearest = math.inf, self.line, self.waypoint
        candidates = range(len(self.lines)) if self.can_choose_line else (self.line,)
        for line in candidates:
            points = self.lines[line]
            first = 1 if self.can_choose_line else self.waypoint
            for waypoint in range(first, len(points)):
                along, cross, length = projection(point, points[waypoint - 1], points[waypoint])
                distance = math.hypot(cross, max(0, -along, along - length))
                nearest = min(nearest, (distance, line, waypoint))
        return nearest

    def reset_motion(self, now, at, point):
        self.flight_started_at = now
        self.position = point
        self.last_sample = at
        self.positions = deque()
        self.motion_origin, self.motion_at = point, now
        self.last_turn = None
        self.turn_history = deque()
        self.gain_sample = None
        self.last_command = -math.inf
        self.last_observed_yaw = None
        self.opposite_turns = 0
        self.unanswered_turns = 0
        if self.client != self.steering_client:
            self.steering_client = self.client
            self.gain = .30
            self.measured_turn = False
        self.best_along = None
        self.best_join_distance = math.inf
        self.progress_at = now
        self.rotation_since_progress = 0

    def run(self):
        try:
            while not self.stop.is_set():
                with self.lock:
                    try:
                        self.tick(perf_counter())
                    except Exception:
                        logging.exception("沿路线飞行控制失败")
                        if self.phase in CONTROLLING:
                            self.pause("键鼠控制出错", perf_counter())
                self.stop.wait(.02)
        finally:
            self.abort()
            if self.brake_until is not None:
                sleep(max(0, min(BRAKE_DURATION, self.brake_until - perf_counter())))
                with self.lock:
                    self.update_brake(perf_counter())

    def tick(self, now):
        if self.digit_down is not None and now >= self.digit_down[1]:
            self.release_digit(now)
        expired = self.forward_until is not None and now >= self.forward_until
        if expired and self.phase != "running" and now >= self.retry_release_at:
            self.release_forward(now)
        self.update_brake(now)
        if self.phase not in CONTROLLING:
            return
        if self.input.foreground() != self.client[0]:
            self.pause("游戏窗口离开前台", now)
            return
        current, previous = self.samples
        if not current:
            self.begin_reacquire(now, "定位采样暂不可用")
            return
        at, client, generation, fix, searching = current
        if ((client is not None and client != self.client)
                or (generation is not None and generation != self.generation)
                or (fix and fix.region != self.region)):
            self.pause("地图或游戏窗口已变化", now)
        elif manual := self.input.manual_control(
                self.forward_until is not None or now - self.released_at < KEY_UP_SETTLE,
                self.brake_until is not None or now - self.brake_released_at < KEY_UP_SETTLE):
            self.pause("检测到手动操作", now, allow_finish=manual == "brake" and self.phase == "running")
        elif self.phase == "reacquiring" and now - self.reacquire_at >= REACQUIRE_TIMEOUT:
            self.pause("小地图重定位超时", now)
        elif expired or now - at > MAX_SAMPLE_AGE:
            self.begin_reacquire(now, "定位更新滞后")
        elif not fix or not client:
            reason = "小地图搜索中" if searching else "小地图定位暂不可用"
            self.begin_reacquire(now, reason)
        elif self.phase == "reacquiring":
            self.recover(now, at, fix, previous)
        elif at > self.last_sample:
            position = fix.x * self.scale, fix.y * self.scale
            if math.dist(self.position, position) > 25:
                self.pause("定位发生跳变", now)
                return
            before = self.position
            self.last_sample, self.position = at, position
            self.follow(now, at, position, before)
        if self.phase == "running" and self.forward_until is not None:
            self.switch_digit(now)

    def begin_reacquire(self, now, reason):
        if self.phase != "running":
            return
        self.stop_motion(now)
        if self.forward_until is not None:
            self.pause("释放前进键失败", now)
            return
        self.reacquire_at = now
        self.set_phase("reacquiring", f"{reason}，停飞等待定位恢复")

    def recover(self, now, at, fix, previous):
        if previous is None or self.brake_until is not None:
            return
        prior_at, client, generation, prior, _ = previous
        if (prior_at < max(self.reacquire_at, self.brake_released_at) or not 0 < at - prior_at <= MAX_SAMPLE_AGE
                or not prior or prior.region != self.region
                or client != self.client or generation != self.generation):
            return
        position = fix.x * self.scale, fix.y * self.scale
        if math.dist(position, (prior.x * self.scale, prior.y * self.scale)) > 8:
            return
        if math.dist(self.position, position) > 25:
            self.pause("重定位后位置变化过大", now)
            return
        self.reset_motion(now, at, position)
        logging.info("沿路线飞行 小地图重定位耗时 %.2f 秒，重新采集位移", now - self.reacquire_at)
        action = "正在接近路线" if self.joining_route else "正在沿路线飞行"
        self.set_phase("running", f"已恢复定位，{action}")

    def follow(self, now, at, position, before):
        points = self.lines[self.line]
        while self.waypoint < len(points):
            start, end = points[self.waypoint - 1:self.waypoint + 1]
            along, cross, length = projection(position, start, end)
            distance = math.dist(position, end)
            final = self.waypoint == len(points) - 1
            corner_width = 6 if final else min(14, max(6, length * .4))
            reached = distance <= (4 if final else corner_width * .65)
            if not reached and along >= length:
                prior_along, _, _ = projection(before, start, end)
                if prior_along < length:
                    fraction = (length - prior_along) / (along - prior_along)
                    _, prior_cross, _ = projection(before, start, end)
                    reached = abs(prior_cross + (cross - prior_cross) * fraction) <= corner_width
            if not final and not reached and along >= length - corner_width:
                outgoing_along, outgoing_cross, outgoing_length = projection(
                    position, end, points[self.waypoint + 1])
                prior_outgoing, _, _ = projection(before, end, points[self.waypoint + 1])
                entry_limit = min(outgoing_length, 18)
                reached = (min(3, outgoing_length * .35) <= outgoing_along <= entry_limit
                           and outgoing_along > prior_outgoing
                           and abs(outgoing_cross) <= max(corner_width, 12))
            if not reached:
                break
            self.waypoint += 1
            if final:
                self.finish_leg(now)
                return
            self.best_along = None

        deviation = math.hypot(cross, max(0, -along, along - length))
        if self.joining_route and (deviation <= JOIN_DISTANCE and (not final or along <= length)):
            self.joining_route = False
            self.set_phase("running", "已接入，正在沿路线飞行")
        max_deviation = self.best_join_distance + MAX_DEVIATION if self.joining_route else MAX_DEVIATION
        if deviation > max_deviation:
            self.pause(f"距当前路线 {deviation:.0f} 米，偏离过远", now,
                       allow_finish=final and not self.joining_route)
            return
        if not self.joining_route and final and along > length + 7:
            self.pause("已飞过终点，请手动飞回路线后继续", now, allow_finish=True)
            return
        if self.joining_route:
            progressed = deviation <= self.best_join_distance - MIN_ROUTE_PROGRESS
            if progressed:
                self.best_join_distance = deviation
        else:
            progressed = self.best_along is None or (
                abs(cross) <= 16 and along >= self.best_along + MIN_ROUTE_PROGRESS)
            if progressed:
                self.best_along = min(along, length)
        if progressed:
            self.progress_at = now
            self.rotation_since_progress = 0
        elif now - self.progress_at > 16:
            self.pause("长时间未接近路线" if self.joining_route else "长时间未沿路线前进", now,
                       allow_finish=final and not self.joining_route)
            return

        if self.forward_until is None:
            self.input.forward(True)
            self.retry_release_at = 0
        self.forward_until = at + MAX_SAMPLE_AGE

        if math.dist(self.motion_origin, position) >= MIN_TRAVEL_DISTANCE:
            self.motion_origin, self.motion_at = position, at
        elif now - self.motion_at >= NO_MOVEMENT_TIMEOUT:
            logging.info("沿路线飞行 疑似卡住，地图坐标 (%.1f, %.1f)",
                         position[0] / self.scale, position[1] / self.scale)
            self.pause("疑似卡住，请手动绕开或调整高度", now)
            return

        obstacle = self.scene_obstacle
        if obstacle is not None:
            (client, generation, settled_at), observed_at, rate = obstacle
            if (client == self.client and generation == self.generation
                    and settled_at == max(self.flight_started_at, self.last_command + TURN_SETTLE + TURN_FEEDBACK_DELAY)
                    and 0 <= now - observed_at <= MAX_SAMPLE_AGE and now - self.motion_at <= MAX_SAMPLE_AGE):
                logging.info("沿路线飞行 前方画面扩张 %.2f/s，地图坐标 (%.1f, %.1f)",
                             rate, position[0] / self.scale, position[1] / self.scale)
                self.pause("疑似接近障碍，请手动绕开或调整高度", now)
                return

        self.positions.append((at, position))
        while len(self.positions) > 2 and at - self.positions[1][0] >= HEADING_WINDOW:
            self.positions.popleft()
        previous_at, previous_position = self.positions[0]
        elapsed = at - previous_at
        displacement = math.dist(previous_position, position)
        if elapsed < HEADING_WINDOW or displacement < MIN_TRAVEL_DISTANCE:
            return
        yaw = bearing(previous_position, position)
        if self.last_observed_yaw is not None:
            self.rotation_since_progress += angle_difference(yaw, self.last_observed_yaw)
        self.last_observed_yaw = yaw
        if abs(self.rotation_since_progress) >= MAX_TURN_WITHOUT_PROGRESS:
            self.pause("转向过多且未沿路线推进，请手动转向后继续", now)
            return

        if self.last_turn is not None:
            if previous_at < self.last_turn[0] + TURN_SETTLE:
                return
            _, before_turn, counts = self.last_turn
            self.last_turn = None
            self.observe_turn(before_turn, yaw, counts)

        # The observed direction represents the middle of the displacement window.
        # Include mouse input sent since then before deciding on another correction.
        observed_at = (previous_at + at) / 2 - TURN_FEEDBACK_DELAY
        if self.measured_turn:
            yaw = self.predicted_yaw(yaw, observed_at)

        # Follow the segment's direction and steer gently toward its centerline.
        # Chasing a nearby waypoint after flying past it can create a stable orbit.
        ahead = min(24, max(9, displacement / elapsed * 1.45))
        desired = bearing(start, end)
        correction = math.degrees(math.atan2(-cross, ahead))
        corner = 0
        if not final and abs(cross) < corner_width:
            upcoming = bearing(end, points[self.waypoint + 1])
            approach = min(1, max(0, 1 - (length - along) / ahead))
            corner = angle_difference(upcoming, desired) * min(.6, approach * .6)
        desired += max(-65, min(65, correction + corner))
        if self.joining_route:
            # Leave space to turn along the segment after approaching from beyond its end.
            target_along = max(0, min(along + ahead, length - min(ahead, length / 2)))
            fraction = target_along / length
            target = tuple(a + (b - a) * fraction for a, b in zip(start, end))
            desired = bearing(position, target)
        error = angle_difference(desired, yaw)
        if abs(error) > 10 and now - self.last_command >= TURN_INTERVAL:
            logging.debug("沿路线飞行 航点 %d，沿线 %.1f/%.1f 米，横偏 %+.1f 米，目标航向 %+.0f°",
                          self.waypoint, along, length, cross, desired)
            self.steer(now, yaw, error)

    def predicted_yaw(self, yaw, observed_at):
        if self.gain_sample is None:
            self.gain_sample = observed_at, yaw
        sample_at, before = self.gain_sample
        if observed_at - sample_at >= GAIN_SAMPLE_INTERVAL:
            commands = [counts for at, counts in self.turn_history if sample_at < at <= observed_at]
            net = sum(commands)
            if abs(net) >= 80 and abs(net) >= .75 * sum(map(abs, commands)):
                self.observe_turn(before, yaw, net)
            self.gain_sample = observed_at, yaw
            sample_at = observed_at
        while self.turn_history and self.turn_history[0][0] <= sample_at:
            self.turn_history.popleft()
        pending = sum(counts for at, counts in self.turn_history if at > observed_at)
        return yaw + self.gain * pending

    def observe_turn(self, before, yaw, counts):
        change = angle_difference(yaw, before)
        if not 4 <= abs(change) <= 110:
            self.unanswered_turns += 1
        else:
            self.unanswered_turns = 0
            observed = math.copysign(min(1.8, max(.025, abs(change / counts))), change / counts)
            if self.gain * observed < 0:
                self.opposite_turns += 1
            else:
                self.opposite_turns = 0
            if not self.measured_turn or self.opposite_turns >= 2:
                self.gain = observed
                self.measured_turn = True
                self.opposite_turns = 0
            elif self.opposite_turns == 0:
                self.gain = .65 * self.gain + .35 * observed
        logging.info("沿路线飞行 转向反馈 鼠标 %+d，位移航向 %+.0f° → %+.0f°，响应 %+.0f°",
                     counts, before, yaw, change)

    def steer(self, now, yaw, error):
        limit = min(330, 23 / abs(self.gain)) if self.measured_turn else min(260, 155 + 50 * self.unanswered_turns)
        counts = round(math.copysign(min(limit, max(6, abs(error * .75 / self.gain))), error / self.gain))
        self.input.turn(counts)
        self.last_command = now
        if self.measured_turn:
            self.turn_history.append((now, counts))
        else:
            self.last_turn = now, yaw, counts

    def finish_leg(self, now, distance=None):
        self.stop_motion(now)
        self.completed_lines.add(self.line)
        if distance is not None:
            logging.info("沿路线飞行 第 %s/%s 条在距终点 %.1f 米处停飞并完成",
                         self.line + 1, len(self.lines), distance)
        if len(self.lines) == 1:
            self.set_phase("complete", "全部完成")
        else:
            result = "全部完成" if len(self.completed_lines) == len(self.lines) else "本条已完成"
            self.set_phase("line_complete", result + "，按 = 切换下一条")
