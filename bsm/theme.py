"""深色游戏地图界面。"""
import ctypes as c
from ctypes import wintypes as w
from tkinter import ttk

PANEL = "#1B2331"
TEXT = "#E8ECF3"
MUTED = "#9AA8BC"
ACCENT = "#EBC57A"
FIELD = "#131A26"
BORDER = "#2C3849"


def dark_title(hwnd):
    set_attribute = c.windll.dwmapi.DwmSetWindowAttribute
    set_attribute.argtypes = (w.HWND, w.DWORD, c.c_void_p, w.DWORD)
    value = w.BOOL(True)
    if set_attribute(hwnd, 20, c.byref(value), c.sizeof(value)):
        set_attribute(hwnd, 19, c.byref(value), c.sizeof(value))


def set_noactivate(hwnd, enabled):
    get_style = c.windll.user32.GetWindowLongW
    set_style = c.windll.user32.SetWindowLongW
    get_style.argtypes = (w.HWND, c.c_int)
    set_style.argtypes = (w.HWND, c.c_int, w.LONG)
    style = get_style(hwnd, -20)
    flag = 0x08000000
    set_style(hwnd, -20, style | flag if enabled else style & ~flag)
    return bool(style & flag)


def apply_theme(root):
    root.configure(background=PANEL)
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=PANEL, foreground=TEXT, fieldbackground=FIELD,
                    bordercolor=BORDER, lightcolor=PANEL, darkcolor=PANEL,
                    insertcolor=TEXT, font=("Microsoft YaHei UI", 10))
    style.configure("TButton", padding=(9, 4))
    style.configure("TNotebook.Tab", padding=(8, 6))
    style.configure("Muted.TLabel", foreground=MUTED)
    style.configure("Card.TFrame", background=FIELD, bordercolor=BORDER, relief="solid", borderwidth=1)
    style.configure("Title.TLabel", foreground=TEXT, font=("Microsoft YaHei UI", 10, "bold"))
    style.configure("Status.TLabel", background="#151C28", foreground=MUTED, font=("Microsoft YaHei UI", 9))
    style.configure("Card.TLabel", background=FIELD)
    style.configure("Dark.Vertical.TScrollbar", background="#3D4B60", troughcolor=FIELD,
                    arrowcolor=MUTED, bordercolor=FIELD, lightcolor=FIELD, darkcolor=FIELD,
                    arrowsize=10)
    style.map("Dark.Vertical.TScrollbar", background=[("active", "#566980")])
    style.map("TButton", background=[("active", "#34445A")])
    style.map("TCombobox", fieldbackground=[("readonly", FIELD)],
              foreground=[("readonly", TEXT)])
    style.map("TNotebook.Tab", background=[("selected", "#34445A")],
              foreground=[("selected", ACCENT)])
