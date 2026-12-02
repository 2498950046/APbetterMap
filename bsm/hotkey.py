"""Windows thread-owned overlay hotkey."""
import ctypes as c
from ctypes import wintypes as w
from queue import SimpleQueue
from threading import Lock, Thread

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
        self.lock = Lock()
        self.thread = self.thread_id = None
        self.stopping = False

    def start(self, letter):
        self.stop()
        self.stopping = False
        self.thread = Thread(target=self.run, args=(ord(letter),), daemon=True, name="悬浮窗快捷键")
        self.thread.start()

    def run(self, vk):
        bind, user = capture.bind, capture.user
        peek = bind(user, "PeekMessageW", w.BOOL, c.POINTER(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT)
        receive = bind(user, "GetMessageW", w.BOOL, c.POINTER(w.MSG), w.HWND, w.UINT, w.UINT)
        register = bind(user, "RegisterHotKey", w.BOOL, w.HWND, c.c_int, w.UINT, w.UINT)
        unregister = bind(user, "UnregisterHotKey", w.BOOL, w.HWND, c.c_int)
        msg = w.MSG()
        peek(c.byref(msg), None, 0, 0, 0)  # Create the message queue before publishing the ID.
        with self.lock:
            if self.stopping:
                return
            self.thread_id = capture.thread_id()
        try:
            if not register(None, 1, MODIFIERS, vk):
                self.events.put("conflict")
                return
            try:
                while receive(c.byref(msg), None, 0, 0) > 0:
                    if msg.message == WM_HOTKEY and msg.wParam == 1:
                        self.events.put("toggle")
            finally:
                unregister(None, 1)
        finally:
            with self.lock:
                self.thread_id = None

    def stop(self):
        if self.thread is None:
            return
        with self.lock:
            self.stopping = True
            if self.thread_id is not None:
                post = capture.bind(capture.user, "PostThreadMessageW", w.BOOL,
                                    w.DWORD, w.UINT, w.WPARAM, w.LPARAM)
                post(self.thread_id, WM_QUIT, 0, 0)
        self.thread.join()
        self.thread = None
        self.events = SimpleQueue()
