"""Windows thread-owned overlay hotkey."""
import ctypes as c
from ctypes import wintypes as w
from queue import SimpleQueue
from threading import Event, Thread

from . import capture

WM_QUIT, WM_HOTKEY = 0x12, 0x312
MODIFIERS = 0x0002 | 0x0001 | 0x4000  # Ctrl, Alt, no repeat


def parse_hotkey(value):
    if isinstance(value, str):
        letter = value.strip()
        if len(letter) == 1 and letter.isascii() and letter.isalpha():
            return letter.upper()
    return None


class GlobalHotkey:
    def __init__(self):
        self.events = SimpleQueue()
        self.binding = None

    def start(self, letter):
        if self.binding and self.binding.letter == letter:
            return True
        replacement = _Binding(letter, self.events)
        replacement.start()
        replacement.ready.wait()
        if not replacement.registered:
            replacement.join()
            return False
        self.stop()
        self.binding = replacement
        return True

    def stop(self):
        if self.binding:
            self.binding.close()
            self.binding = None


class _Binding(Thread):
    def __init__(self, letter, events):
        super().__init__(daemon=True, name="悬浮窗快捷键")
        self.letter = letter
        self.events = events
        self.ready = Event()
        self.registered = False
        self.thread_id = None

    def run(self):
        try:
            bind, user = capture.bind, capture.user
            peek = bind(user, "PeekMessageW", w.BOOL, c.POINTER(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT)
            receive = bind(user, "GetMessageW", w.BOOL, c.POINTER(w.MSG), w.HWND, w.UINT, w.UINT)
            register = bind(user, "RegisterHotKey", w.BOOL, w.HWND, c.c_int, w.UINT, w.UINT)
            unregister = bind(user, "UnregisterHotKey", w.BOOL, w.HWND, c.c_int)
            msg = w.MSG()
            peek(c.byref(msg), None, 0, 0, 0)
            self.thread_id = capture.thread_id()
            self.registered = bool(register(None, 1, MODIFIERS, ord(self.letter)))
        finally:
            self.ready.set()
        if self.registered:
            try:
                while receive(c.byref(msg), None, 0, 0) > 0:
                    if msg.message == WM_HOTKEY and msg.wParam == 1:
                        self.events.put("toggle")
            finally:
                unregister(None, 1)

    def close(self):
        if self.is_alive():
            post = capture.bind(capture.user, "PostThreadMessageW", w.BOOL,
                                w.DWORD, w.UINT, w.WPARAM, w.LPARAM)
            post(self.thread_id, WM_QUIT, 0, 0)
        self.join()
