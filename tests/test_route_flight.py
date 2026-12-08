import ctypes
from collections import deque
import math
import unittest
from threading import Event
from unittest.mock import Mock, patch

from bsm.locator import Fix
from bsm.route_flight import Input, RouteFlight


CLIENT = (10, 1920, 1080)


class SimulatedFlight:
    def __init__(self, turn_gain=.27, delay=0, launch_time=0, latched=False):
        self.position = (0, 0)
        self.yaw = -80
        self.turn_gain = turn_gain
        self.held = False
        self.moves = []
        self.brakes = []
        self.digit_events = []
        self.turns = []
        self.window = CLIENT[0]
        self.delay = delay
        self.launch_time = launch_time
        self.now = 0
        self.commands = deque()
        self.remote_forward_since = None
        self.latched = latched

    def foreground(self):
        return self.window

    def manual_control(self, _forward, _backward):
        return False

    def forward(self, pressed):
        self.held = pressed
        self.moves.append(pressed)
        self.commands.append((self.now + self.delay, "forward", pressed))

    def backward(self, pressed):
        self.brakes.append(pressed)
        self.commands.append((self.now + self.delay, "brake", pressed))
        return True

    def select_digit(self, digit, pressed):
        self.digit_events.append((self.now, digit, pressed))
        return True

    def turn(self, counts):
        assert self.held
        self.turns.append(counts)
        self.commands.append((self.now + self.delay, "turn", counts))

    def advance(self, elapsed):
        self.now += elapsed
        while self.commands and self.commands[0][0] <= self.now:
            at, command, value = self.commands.popleft()
            if command == "turn":
                self.yaw += value * self.turn_gain
            elif command == "brake":
                if value:
                    self.remote_forward_since = None
            elif value or not self.latched:
                self.remote_forward_since = at if value else None
        if self.remote_forward_since is not None and self.now - self.remote_forward_since >= self.launch_time:
            x, y = self.position
            angle = math.radians(self.yaw)
            self.position = x + 14 * elapsed * math.sin(angle), y - 14 * elapsed * math.cos(angle)


class RouteFlightTests(unittest.TestCase):
    def setUp(self):
        self.flight = RouteFlight(Event())
        self.flight.thread = Mock()  # Tick the controller against a simulated clock.
        self.flight.next_line_key = Mock()
        self.flight.toggle_key = Mock()
        self.flight.input = self.game = SimulatedFlight()

    def sample(self, at):
        fix = Fix("xysg", *self.game.position, 1, .8)
        self.flight.sample(at, CLIENT, 1, fix)

    def start(self, at=1):
        self.flight.tick(at - .01)
        self.sample(at - .2)
        self.sample(at)
        self.toggle(at)
        self.assertEqual(self.flight.status[0], "running")

    def toggle(self, at):
        with patch("bsm.route_flight.perf_counter", return_value=at):
            self.flight.toggle()

    def next_line(self, at):
        with patch("bsm.route_flight.perf_counter", return_value=at):
            self.flight.next_line()

    def run_leg(self, at):
        for step in range(1, 2501):
            self.game.advance(.02)
            now = at + step * .02
            if step % 10 == 0:
                self.sample(now)
            self.flight.tick(now)
            if self.flight.status[0] != "running":
                return now
        self.fail("Flight did not finish or pause")

    def test_follows_turns_and_waits_at_each_disconnected_line(self):
        self.game.turn_gain = -.27  # The measured movement must correct a reversed camera.
        strokes = [{"points": [(0, 0), (35, 0), (35, 35), (68, 35)]},
                   {"points": [(150, 100), (172, 100)]}]
        self.assertIsNone(self.flight.arm("xysg", strokes, 1))
        self.start()
        at = self.run_leg(1)
        self.assertEqual(self.flight.status[:1], ("line_complete",), self.flight.status)
        self.assertEqual(self.flight.status[2:4], (1, 2))
        self.assertFalse(self.game.held)
        self.assertGreater(len(self.game.turns), 2)
        self.assertEqual(self.game.moves, [True, False])
        self.flight.tick(at + .5)
        self.assertFalse(self.game.held)
        self.toggle(at + .5)
        self.assertEqual(self.flight.status[0], "line_complete")
        self.next_line(at + .5)
        self.assertEqual(self.flight.status[0], "transfer")
        self.assertEqual(self.flight.status[-1], 2)
        self.game.position = (150, 100)
        self.start(at + 1)
        finished_at = self.run_leg(at + 1)
        self.assertEqual(self.flight.status[:4], ("line_complete", "全部完成，按 = 切换下一条", 2, 2))
        self.assertFalse(self.game.held)
        self.next_line(finished_at + .5)
        self.assertEqual(self.flight.status[2:], (2, 2, "xysg", (0, 0), 1))
        self.game.position = (0, 0)
        self.start(finished_at + 1)
        self.assertEqual(self.flight.status[-1], 1)

    def test_pause_resume_and_abort_release_forward(self):
        self.flight.arm("xysg", [{"points": [(0, 0), (150, 0)]}], 1)
        self.start()
        self.sample(1.2)
        self.flight.tick(1.2)
        self.assertTrue(self.game.held)
        self.toggle(1.25)
        self.assertEqual(self.flight.status[0], "paused")
        self.assertFalse(self.game.held)
        self.start(2)
        self.sample(2.2)
        self.flight.tick(2.2)
        self.assertTrue(self.game.held)
        with patch("bsm.route_flight.perf_counter", return_value=2.25):
            self.flight.abort()
        self.assertFalse(self.game.held)
        self.assertEqual(self.flight.status[0], "aborted")
        self.flight.tick(3.3)
        self.assertFalse(self.game.held)

    def test_delayed_stream_keeps_forward_held_and_completes_route(self):
        self.flight.input = self.game = SimulatedFlight(turn_gain=.12, delay=.42, launch_time=.40)
        self.game.yaw = 90
        strokes = [{"points": [(0, 0), (33, 0), (33, 32), (77, 32)]}]
        self.assertIsNone(self.flight.arm("xysg", strokes, 1))
        self.start()
        self.run_leg(1)
        self.assertEqual(self.flight.status[0], "complete", self.flight.status)
        self.assertFalse(self.game.held)
        self.assertGreaterEqual(len(self.game.turns), 2)
        self.assertEqual(self.game.moves, [True, False])

    def test_converges_from_off_route_using_displacement(self):
        self.game.position = (3, 8)
        self.game.yaw = 30
        self.flight.arm("xysg", [{"points": [(0, 0), (100, 0)]}], 1)
        self.start()
        self.run_leg(1)
        self.assertEqual(self.flight.status[0], "complete", self.flight.status)
        self.assertEqual(self.game.moves, [True, False])
        self.assertGreater(len(self.game.turns), 0)
        self.assertLess(math.dist(self.game.position, (100, 0)), 5)

    def test_slow_turn_response_keeps_progress_through_two_corners(self):
        self.flight.input = self.game = SimulatedFlight(turn_gain=.04, delay=.42, launch_time=.4)
        self.game.yaw = 90
        self.flight.arm("xysg", [{"points": [(0, 0), (35, 0), (35, 35), (85, 35)]}], 1)
        self.start()
        self.run_leg(1)
        self.assertEqual(self.flight.status[0], "complete", self.flight.status)
        self.assertEqual(self.game.moves, [True, False])

    def test_persistent_turn_without_route_progress_releases_forward(self):
        self.game.position = (7, 0)
        self.flight.arm("xysg", [{"points": [(0, 0), (100, 0)]}], 1)
        self.start()
        for step in range(1, 32):
            angle = math.radians(step * 12)
            self.game.position = 7 * math.cos(angle), 7 * math.sin(angle)
            now = 1 + step * .2
            self.sample(now)
            self.flight.tick(now)
            if self.flight.status[0] == "paused":
                break
        self.assertLess(step, 30)
        self.assertIn("转向过多", self.flight.status[1])
        self.assertEqual(self.game.moves, [True, False])

    def test_brakes_for_visual_obstacle_and_rejoins_after_manual_detour(self):
        self.flight.arm("xysg", [{"points": [(0, 0), (200, 0)]}], 1)
        self.game.yaw = 90
        self.start()
        for step in range(1, 5):
            self.game.advance(.2)
            self.sample(1 + step * .2)
            self.flight.tick(1 + step * .2)
        context = self.flight.scene_context()
        self.assertIsNotNone(context)
        self.flight.scene_obstacle = (context, 1.8, 1.2)
        self.game.advance(.2)
        self.sample(2)
        self.flight.tick(2)
        self.assertEqual(self.flight.status[:3],
                         ("paused", "疑似接近障碍，请手动绕开或调整高度，按 - 继续", 0))
        self.assertFalse(self.game.held)
        self.assertEqual(self.game.brakes, [True])
        self.game.position = (34, 12)
        self.start(2.6)
        self.run_leg(2.6)
        self.assertEqual(self.flight.status[0], "complete", self.flight.status)

    def test_current_positions_with_no_movement_report_possible_stall(self):
        self.flight.arm("xysg", [{"points": [(0, 0), (90, 0)]}], 1)
        self.start()
        for step in range(1, 17):
            now = 1 + step * .2
            self.sample(now)
            self.flight.tick(now)
        self.assertEqual(self.flight.status[0], "paused")
        self.assertIn("疑似卡住", self.flight.status[1])
        self.assertEqual(self.flight.status[2], 0)
        self.assertFalse(self.game.held)

    def test_recovers_when_samples_stall_or_a_fix_disappears_without_search_status(self):
        for stalled in (True, False):
            with self.subTest(stalled=stalled):
                self.setUp()
                self.flight.arm("xysg", [{"points": [(0, 0), (150, 0)]}], 1)
                self.start()
                self.sample(1.2)
                self.flight.tick(1.2)
                self.assertTrue(self.game.held)
                if not stalled:
                    self.flight.sample(1.6, CLIENT, 1, None)
                self.flight.tick(1.6)
                self.assertEqual(self.game.held, stalled)
                self.flight.tick(1.8)
                self.assertFalse(self.game.held)
                self.assertEqual(self.flight.status[0], "reacquiring")
                self.assertIn("更新滞后" if stalled else "暂不可用", self.flight.status[1])
                self.flight.tick(2.1)
                self.assertEqual(self.flight.status[0], "reacquiring")
                for at in (2.2, 2.4, 2.6):
                    self.sample(at)
                    self.flight.tick(at)
                self.assertEqual(self.flight.status[0], "running")
                self.assertEqual(self.game.moves, [True, False, True])

    def test_losing_game_focus_while_reacquiring_requires_manual_resume(self):
        self.flight.arm("xysg", [{"points": [(0, 0), (150, 0)]}], 1)
        self.start()
        self.sample(1.2)
        self.flight.tick(1.2)
        self.flight.tick(1.8)
        self.assertEqual(self.flight.status[0], "reacquiring")
        self.game.window = None
        self.flight.tick(1.9)
        self.game.window = CLIENT[0]
        for at in (2.2, 2.4, 2.6):
            self.sample(at)
            self.flight.tick(at)
        self.assertEqual(self.flight.status[0], "paused")
        self.assertEqual(self.game.moves, [True, False])

    def test_consistent_provisional_fixes_start_and_keep_flight_running(self):
        self.flight.arm("xysg", [{"points": [(0, 0), (150, 0)]}], 1)
        for index in range(4):
            self.flight.sample(1 + index * .2, CLIENT, 1,
                               Fix("xysg", index * 2, 0, 1.68, .45), provisional=True)
        self.toggle(1.6)
        self.assertEqual(self.flight.phase, "running")
        for index in range(4, 9):
            now = 1 + index * .2
            self.flight.sample(now, CLIENT, 1, Fix("xysg", index * 2, 0, 1.68, .45),
                               provisional=index != 5)
            self.flight.tick(now)
        self.assertEqual(self.flight.phase, "running")
        self.assertEqual(self.game.moves, [True])

    def test_provisional_position_jump_cannot_use_previous_consistency(self):
        self.flight.arm("xysg", [{"points": [(0, 0), (150, 0)]}], 1)
        self.start()
        self.sample(1.2)
        self.flight.tick(1.2)
        self.flight.sample(1.4, CLIENT, 1, Fix("xysg", 120, 0, 1, .45), provisional=True)
        self.flight.tick(1.4)
        self.assertEqual(self.flight.phase, "reacquiring")
        self.assertEqual(self.game.moves, [True, False])

    def test_reacquires_after_search_and_steers_using_only_new_positions(self):
        self.flight.input = self.game = SimulatedFlight(latched=True)
        self.flight.arm("xysg", [{"points": [(0, 0), (100, 0)]}], 1)
        self.start()
        self.sample(1.2)
        self.flight.tick(1.2)
        self.assertEqual(self.game.moves, [True])
        self.game.advance(.15)
        self.assertIsNotNone(self.game.remote_forward_since)
        self.flight.last_turn = (1.2, -80, 95)
        for step in range(15):
            now = 1.4 + step * .2
            self.flight.sample(now, CLIENT, 1, None, searching=True)
            self.flight.tick(now)
            self.game.advance(.2)
        self.assertEqual(self.flight.status[0], "reacquiring")
        self.assertEqual(self.game.moves, [True, False])
        self.assertEqual(self.game.brakes, [True, False])
        self.assertIsNone(self.game.remote_forward_since)
        self.assertEqual(self.game.turns, [])

        self.game.position = (6, 2)
        self.sample(4.4)
        self.flight.tick(4.4)
        self.assertEqual(self.flight.status[0], "reacquiring")
        self.sample(4.6)
        self.flight.tick(4.6)
        self.assertEqual(self.flight.status[0], "running")
        self.assertIsNone(self.flight.last_turn)
        self.assertEqual(list(self.flight.positions), [])
        self.sample(4.8)
        self.flight.tick(4.8)
        self.assertEqual(self.game.moves, [True, False, True])
        self.run_leg(4.8)
        self.assertEqual(self.flight.status[0], "complete", self.flight.status)
        self.assertTrue(self.game.turns)

    def test_search_timeout_or_manual_pause_requires_user_to_continue(self):
        for manual in (False, True):
            with self.subTest(manual=manual):
                self.setUp()
                self.flight.arm("xysg", [{"points": [(0, 0), (100, 0)]}], 1)
                self.start()
                self.sample(1.2)
                self.flight.tick(1.2)
                for step in range(153):
                    now = 1.4 + step * .2
                    self.flight.sample(now, CLIENT, 1, None, searching=True)
                    self.flight.tick(now)
                    if manual:
                        self.toggle(now)
                        break
                    if step == 149:
                        self.assertEqual(self.flight.status[0], "reacquiring")
                self.assertEqual(self.flight.status[0], "paused")
                self.sample(33.0)
                self.flight.tick(33.0)
                self.sample(33.2)
                self.flight.tick(33.2)
                self.assertEqual(self.flight.status[0], "paused")
                self.assertEqual(self.game.moves, [True, False])

    def test_starts_midway_on_nearest_line_and_reports_actual_progress(self):
        self.game.position, self.game.yaw = (60, 103), 90
        strokes = [{"points": [(0, 0), (100, 0)]}, {"points": [(0, 100), (40, 100), (112, 100)]}]
        self.flight.arm("xysg", strokes, 1)
        self.start()
        self.assertEqual((self.flight.line, self.flight.waypoint), (1, 2))
        self.assertEqual(self.flight.status[2:4], (0, 2))
        self.assertEqual(self.flight.status[-1], 2)
        end_at = self.run_leg(1)
        self.assertEqual(self.flight.status[:4], ("line_complete", "本条已完成，按 = 切换下一条", 1, 2))
        self.flight.tick(end_at + .3)
        self.assertEqual(self.game.brakes, [True, False])

    def test_cannot_start_far_from_prepared_route(self):
        self.game.position = (52, 101)
        self.flight.arm("xysg", [{"points": [(0, 0), (100, 0)]}], 1)
        self.sample(.8)
        self.sample(1)
        self.toggle(1)
        self.assertEqual(self.flight.status[0], "ready")
        self.assertIn("101 米，飞到 100 米内", self.flight.status[1])
        self.assertEqual(self.game.moves, [])

    def test_starts_at_100_meters_and_joins_route_before_normal_tracking(self):
        self.game.position, self.game.yaw = (40, 100), 0
        self.flight.arm("xysg", [{"points": [(0, 0), (220, 0)]}], 1)
        self.start()
        self.assertIn("接近路线", self.flight.status[1])
        self.run_leg(1)
        self.assertEqual(self.flight.status[0], "complete", self.flight.status)
        self.assertEqual(self.game.moves, [True, False])

    def test_stopping_at_100_meters_completes_line_but_101_meters_pauses(self):
        for endpoint, expected in ((100, "line_complete"), (101, "paused")):
            with self.subTest(endpoint=endpoint):
                self.setUp()
                self.flight.arm("xysg", [{"points": [(0, 0), (endpoint, 0)]},
                                         {"points": [(0, 500), (100, 500)]}], 1)
                self.start()
                self.sample(1.2)
                self.flight.tick(1.2)
                self.toggle(1.25)
                self.assertEqual(self.flight.status[0], expected)
                self.assertEqual(self.flight.status[2], int(expected == "line_complete"))
                self.assertEqual(self.game.moves, [True, False])

    def test_switching_before_finishing_selects_next_line_without_counting_skip(self):
        strokes = [{"points": [(0, 0), (200, 0)]}, {"points": [(0, 500), (200, 500)]}]
        self.flight.arm("xysg", strokes, 1)
        self.start()
        self.sample(1.2)
        self.flight.tick(1.2)
        self.next_line(1.25)
        self.assertEqual(self.flight.status[0], "transfer")
        self.assertEqual(self.flight.status[2:], (0, 2, "xysg", (0, 500), 2))
        self.assertEqual(self.game.moves, [True, False])
        self.game.position = (0, 500)
        self.start(2)
        self.assertEqual(self.flight.line, 1)

    def test_can_cycle_line_selection_before_flying(self):
        strokes = [{"points": [(0, y), (100, y)]} for y in (0, 100, 200)]
        self.flight.arm("xysg", strokes, 1)
        for step, line_number in enumerate((2, 3, 1, 2), 1):
            self.next_line(step)
            self.assertEqual(self.flight.status[2:], (0, 3, "xysg", (0, (line_number - 1) * 100), line_number))
        self.assertEqual(self.game.moves, [])

    def test_passing_the_end_off_center_completes_when_flight_stops(self):
        self.flight.arm("xysg", [{"points": [(0, 0), (100, 0)]},
                                 {"points": [(0, 500), (200, 500)]}], 1)
        self.game.position = (90, 12)
        self.start()
        self.sample(1.2)
        self.flight.tick(1.2)
        self.game.position = (109, 12)
        self.sample(1.4)
        self.flight.tick(1.4)
        self.assertEqual(self.flight.status[:4], ("line_complete", "本条已完成，按 = 切换下一条", 1, 2))
        self.assertEqual(self.game.moves, [True, False])

    def test_manual_brake_key_near_finish_completes_line(self):
        self.flight.arm("xysg", [{"points": [(0, 0), (180, 0)]}], 1)
        self.game.position = (110, 0)
        self.start()
        self.sample(1.2)
        self.flight.tick(1.2)
        self.game.manual_control = Mock(return_value="brake")
        self.flight.tick(1.25)
        self.assertEqual(self.flight.status[0], "complete")
        self.assertEqual(self.flight.status[2], 1)

    def test_digits_cycle_with_independent_delays_while_flying(self):
        self.game.yaw = 90
        self.flight.arm("xysg", [{"points": [(0, 0), (200, 0)]}], 1)
        self.start()
        with patch("bsm.route_flight.uniform", side_effect=[2.2, 2.8, 2.4, 2.6, 2.7]) as interval:
            for step in range(1, 536):
                self.game.advance(.02)
                now = 1 + step * .02
                if step % 10 == 0:
                    self.sample(now)
                self.flight.tick(now)
        self.assertTrue(all(call.args == (2, 3) for call in interval.call_args_list))
        events = self.game.digit_events
        presses = [(at, digit) for at, digit, pressed in events if pressed]
        self.assertEqual([digit for _, digit in presses], ["1", "2", "3", "1"])
        for (previous, _), (current, _), delay in zip(presses, presses[1:], [2.8, 2.4, 2.6]):
            self.assertAlmostEqual(current - previous, delay, delta=.03)
        self.assertEqual([(digit, pressed) for _, digit, pressed in events],
                         [(digit, state) for digit in "1231" for state in (True, False)])
        self.assertEqual(self.game.moves, [True])

    def test_search_releases_pending_digit_and_resumes_the_sequence(self):
        self.game.yaw = 90
        self.flight.arm("xysg", [{"points": [(0, 0), (200, 0)]}], 1)
        self.start()
        with patch("bsm.route_flight.uniform", return_value=2):
            for step in range(1, 111):
                now = 1 + step * .02
                self.game.advance(.02)
                if step % 10 == 0:
                    self.sample(now)
                self.flight.tick(now)
            self.assertEqual([(digit, down) for _, digit, down in self.game.digit_events], [("1", True)])
            for step in range(111, 201):
                if step % 10 == 1:
                    self.flight.sample(1 + step * .02, CLIENT, 1, None, searching=True)
                self.flight.tick(1 + step * .02)
            self.assertEqual(self.flight.phase, "reacquiring")
            self.assertEqual([(digit, down) for _, digit, down in self.game.digit_events],
                             [("1", True), ("1", False)])
            for step in range(201, 341):
                now = 1 + step * .02
                self.game.advance(.02)
                if step % 10 == 0:
                    self.sample(now)
                self.flight.tick(now)
        self.assertEqual(self.flight.phase, "running")
        self.assertEqual([(digit, down) for _, digit, down in self.game.digit_events],
                         [("1", True), ("1", False), ("2", True), ("2", False)])

    @unittest.skipUnless(hasattr(ctypes, "WinDLL"), "Windows ABI")
    def test_windows_input_structure_matches_native_size(self):
        self.assertEqual(ctypes.sizeof(Input), 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28)


if __name__ == "__main__":
    unittest.main()
