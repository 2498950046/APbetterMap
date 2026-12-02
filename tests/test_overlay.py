import sys
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from bsm import capture
from bsm.hotkey import parse_hotkey
from bsm.overlay import (LAYERED, NOACTIVATE, TOOLWINDOW, TOPMOST, TRANSPARENT,
                         OverlayWindow, clamp_rect, intersects_roi, overlay_style,
                         relative_to_screen, screen_to_relative)
from bsm.store import overlay_defaults


class OverlayMathTests(unittest.TestCase):
    def test_relative_position_follows_client(self):
        client = (-2560, 20, 2560, 1440)
        relative = (.025, .32)
        screen = relative_to_screen(relative, client)
        self.assertEqual(screen, (-2496, 481))
        self.assertEqual(relative_to_screen(screen_to_relative(screen, client), (0, 0, 2560, 1440)),
                         (64, 461))

    def test_clamp_size_and_position(self):
        self.assertEqual(clamp_rect((9999, -500, 700, 50), (20, 30, 800, 600)), (220, 30, 600, 160))
        self.assertEqual(clamp_rect((20, 30, 180, 200), (20, 30, 100, 120)), (20, 30, 100, 120))

    def test_intersection_includes_margin(self):
        roi = (200, 200, 100, 100)
        self.assertTrue(intersects_roi((100, 100, 89, 89), roi))
        self.assertFalse(intersects_roi((100, 100, 88, 89), roi))
        self.assertFalse(intersects_roi((200, 200, 89, 89), None))

    def test_styles_and_hotkey(self):
        base = TOPMOST | TOOLWINDOW | LAYERED | NOACTIVATE | 0x100
        self.assertEqual(overlay_style(0x100, False), base | TRANSPARENT)
        self.assertEqual(overlay_style(base | TRANSPARENT, True), base)
        self.assertEqual(parse_hotkey(" m "), "M")
        for value in (None, 4, "", "MM", "È", "1", "ß"):
            self.assertIsNone(parse_hotkey(value))


@unittest.skipUnless(sys.platform == "win32", "Windows overlay")
class WithdrawnOverlayTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(str(error))
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.overlay = OverlayWindow(self.root, overlay_defaults(), Mock())

    def test_wrapper_is_styled_before_first_show(self):
        before = capture.foreground()
        self.overlay.create()
        self.root.update_idletasks()
        self.assertFalse(capture.visible(self.overlay.hwnd))
        style = self.overlay.get_style(self.overlay.hwnd, -20)
        self.assertTrue(style & NOACTIVATE)
        self.assertTrue(style & TRANSPARENT)
        self.overlay.set_editing(True, 0)
        self.assertEqual(self.overlay.get_style(self.overlay.hwnd, -20), style & ~TRANSPARENT)
        self.assertEqual(capture.foreground(), before)

    def test_render_gate_and_stale_transition(self):
        overlay = self.overlay
        overlay.create()
        maps, pins = {}, Mock()
        overlay.last_fix = ("fls", (200, 250), 0)

        def draw(now, stale=False):
            overlay.draw(now, 180, 180, stale, maps, pins, 0)
            return str(overlay.photo)

        first = draw(1)
        overlay.last_fix = ("fls", (200, 250), 1)
        self.assertEqual(draw(1.1), first)
        second = draw(1.21)
        self.assertNotEqual(second, first)
        self.assertEqual(draw(1.5), second)
        self.assertNotEqual(draw(1.51, stale=True), second)
        self.assertFalse(capture.visible(overlay.hwnd))
