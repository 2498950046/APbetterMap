"""Shared dark controls and sidebar row layout."""
from dataclasses import dataclass
import tkinter as tk
from tkinter import font, ttk

from .poi import CATEGORIES, FALLBACK
from .theme import C

ROW_HEIGHT = 32
SCALE = 1.0  # 界面缩放比例（Windows 显示缩放 150% 时约为 1.5），由 set_scale() 在建界面前设置


def set_scale(value):
    """按系统缩放放大控件的像素尺寸；字体本身已由 Tk 按 DPI 缩放。"""
    global SCALE, ROW_HEIGHT
    SCALE = max(1.0, min(float(value), 3.0))
    ROW_HEIGHT = round(32 * SCALE)


def px(value):
    return value * SCALE
FONT = ("Microsoft YaHei UI", 9)
GROUPS = (
    ("传送", None, "teleport-star teleport-simple", "飞空艇"),
    ("收集", None, "chest astraxiom wumi viewpoint reading",
     "伐木场 采石场 采矿场 采集小屋 采集建筑 采集物"),
    ("玩法", None, "", ""),
    ("生物", None, "egg kibo", "投食点 奇波刷新位置"),
    ("首领", None, "boss", ""),
    ("任务", None, "sidequest task-point", ""),
    ("我的", None, "", "自定义标记"),
)


@dataclass(frozen=True)
class Row:
    label: str
    category: str = ""
    suffix: str = ""
    toggle: bool | None = None
    color: str | None = None  # None = 跟随主题文字色
    done: bool = False


def row_color(row):
    """行文字颜色：None 跟随主题文字色，"group:名称" 取当前主题的分组色。"""
    if row.color is None:
        return C.TEXT
    if row.color.startswith("group:"):
        return C.GROUPS[row.color[6:]]
    return row.color


def layer_groups(categories, totals, completed, is_enabled):
    grouped = {name: [] for name, *_ in GROUPS}
    by_icon = {icon: name for name, _, icons, _ in GROUPS for icon in icons.split()}
    by_label = {label: name for name, _, _, labels in GROUPS for label in labels.split()}
    for category in sorted(categories):
        icon = CATEGORIES.get(category, FALLBACK)[0]
        group = by_label.get(category, by_icon.get(icon, "玩法"))
        grouped[group].append(Row(category, category, f"{completed[category]}/{totals[category]}",
                                  is_enabled(category)))
    return [(Row(name, toggle=all(row.toggle for row in grouped[name]), color="group:" + name),
             grouped[name]) for name, *_ in GROUPS if grouped[name]]


def rounded(canvas, x1, y1, x2, y2, radius, **options):
    return canvas.create_polygon(*rounded_coords(x1, y1, x2, y2, radius),
                                 smooth=True, splinesteps=16, **options)


def rounded_coords(x1, y1, x2, y2, r):
    return (x1+r, y1, x2-r, y1, x2, y1, x2, y1+r, x2, y2-r, x2, y2,
            x2-r, y2, x1+r, y2, x1, y2, x1, y2-r, x1, y1+r, x1, y1)


class Pill(tk.Canvas):
    def __init__(self, parent, command, text="", compact=False, kind="normal", background=None):
        super().__init__(parent, background=background or C.PANEL, highlightthickness=0,
                         height=round(px(30)), cursor="hand2", takefocus=True)
        self.command = command
        self.kind = kind
        self.font = font.Font(self, font=FONT)
        self.label, self.on, self.hover = text, False, False
        self.compact = compact
        self.bind("<Configure>", lambda _: self.paint())
        self.tip = None
        self.tip_label = self.tip_job = None
        self.bind("<Enter>", lambda _: self.highlight(True))
        self.bind("<Leave>", lambda _: self.highlight(False))
        self.bind("<FocusIn>", lambda _: self.paint())
        self.bind("<FocusOut>", lambda _: self.paint())
        self.bind("<Unmap>", lambda _: self.highlight(False))
        self.bind("<Destroy>", lambda _: self.hide_tip())
        for event in ("<Button-1>", "<space>", "<Return>"):
            self.bind(event, self.activate)
        self.update_label(text)

    def update_label(self, text, on=False):
        self.label, self.on = text, on
        self.configure(width=max(round(px(28)), self.font.measure(text)+round(px(14 if self.compact else 22))))
        self.paint()

    def highlight(self, hovered):
        self.hover = hovered
        self.paint()
        self.hide_tip()
        if hovered and self.tip:
            self.tip_job = self.after(350, self.show_tip)

    def activate(self, _):
        self.hide_tip()
        return self.command()

    def hide_tip(self):
        if self.tip_job is not None:
            self.after_cancel(self.tip_job)
            self.tip_job = None
        if self.tip_label is not None:
            self.tip_label.destroy()
            self.tip_label = None

    def show_tip(self):
        """悬停提示：贴在本窗口里的小标签（不新建窗口，不抢焦点）。"""
        self.tip_job = None
        top = self.winfo_toplevel()
        label = self.tip_label = tk.Label(top, text=self.tip, bg=C.FIELD, fg=C.TEXT,
                                          font=FONT, padx=6, pady=2, highlightthickness=1,
                                          highlightbackground=C.BORDER)
        x = self.winfo_rootx() - top.winfo_rootx() + self.winfo_width() // 2
        y = self.winfo_rooty() - top.winfo_rooty() + self.winfo_height() + 4
        x = max(4, min(x - label.winfo_reqwidth() // 2, top.winfo_width() - label.winfo_reqwidth() - 4))
        label.place(x=x, y=y)
        label.lift()

    def paint(self):
        width = self.winfo_width()
        if width <= 1:
            return
        self.delete("all")
        if self.on:
            fill, color = (C.ON_HOVER if self.hover else C.ON_FILL), C.ON_TEXT
        elif self.kind == "primary":
            fill, color = (C.PRIMARY_HOVER if self.hover else C.ACCENT), C.PRIMARY_TEXT
        elif self.kind == "danger":
            fill, color = (C.DANGER_HOVER if self.hover else C.DANGER), C.DANGER_TEXT
        else:
            fill, color = (C.HOVER if self.hover else C.FIELD), C.TEXT
        height = self.winfo_height()
        rounded(self, 1, 1, width-1, height-1, px(10), fill=fill,
                outline=C.MUTED if self.focus_get() == self else (C.BORDER if self.kind == "normal" and not self.on else ""))
        self.create_text(width/2, height/2, text=self.label, fill=color, font=self.font)


class DarkList(ttk.Frame):
    def __init__(self, parent, on_click, image_for):
        super().__init__(parent)
        self.pack(fill="both", expand=True)
        self.rows = ()
        self.points = []
        self.selected = self.hover = None
        self.offset = 0
        self.on_click, self.image_for = on_click, image_for
        self.canvas = tk.Canvas(self, bg=C.FIELD, highlightthickness=0, takefocus=True)
        self.thumb_hover = False
        self.thumb_drag = None  # (按下时的 y, 按下时的 offset)
        c = self.canvas
        c.pack(fill="both", expand=True)
        c.bind("<Configure>", lambda _: self.paint())
        c.bind("<MouseWheel>", lambda e: self.scroll("scroll", -int(e.delta/120)*3, "units"))
        c.bind("<Motion>", self.motion)
        c.bind("<Leave>", lambda _: self.leave())
        c.bind("<Button-1>", self.click)
        c.bind("<B1-Motion>", self.drag_thumb)
        c.bind("<ButtonRelease-1>", self.release_thumb)
        c.bind("<Up>", lambda _: self.step(-1))
        c.bind("<Down>", lambda _: self.step(1))
        c.bind("<Return>", lambda _: self.activate())
        c.bind("<space>", lambda _: self.activate())
        self.font = font.Font(c, font=FONT)

    def set_rows(self, rows, selected=None):
        rows = tuple(rows)
        if rows != self.rows or selected != self.selected:
            self.rows, self.selected = rows, selected
            self.paint()

    def scroll(self, action, value, units="units"):
        if action == "moveto":
            self.offset = round(float(value)*len(self.rows)*ROW_HEIGHT)
        else:
            self.offset += int(value)*(ROW_HEIGHT if units == "units" else self.canvas.winfo_height())
        self.paint()
        return "break"

    # —— 自绘细滚动条：贴右边缘，悬停变粗变亮，可拖动，点轨道翻页 ——
    def thumb(self):
        height = self.canvas.winfo_height()
        total = len(self.rows)*ROW_HEIGHT
        if total <= height or height <= 1:
            return None
        size = max(28, height*height/total)
        top = (height-size)*self.offset/max(1, total-height)
        return top, top+size

    def on_bar(self, x):
        return x >= self.canvas.winfo_width()-px(12) and self.thumb() is not None

    def drag_thumb(self, event):
        if self.thumb_drag is None:
            return
        y0, offset0 = self.thumb_drag
        height = self.canvas.winfo_height()
        total = len(self.rows)*ROW_HEIGHT
        bounds = self.thumb()
        if bounds is None:  # 拖动途中列表变短，不再需要滚动条
            self.thumb_drag = None
            return
        top, bottom = bounds
        track = max(1, height-(bottom-top))
        self.offset = round(offset0+(event.y-y0)*(total-height)/track)
        self.paint()

    def release_thumb(self, _):
        if self.thumb_drag is not None:
            self.thumb_drag = None
            self.paint()

    def motion(self, event):
        over = self.on_bar(event.x)
        if over != self.thumb_hover:
            self.thumb_hover = over
            self.paint()
        if over:
            self.set_hover(None)
            return
        row = (event.y+self.offset)//ROW_HEIGHT
        self.set_hover(row if row < len(self.rows) else None)

    def leave(self):
        self.thumb_hover = False
        self.hover = None
        self.paint()

    def set_hover(self, row):
        if row != self.hover:
            self.hover = row
            self.paint()

    def click(self, event):
        self.canvas.focus_set()
        if self.on_bar(event.x):
            top, bottom = self.thumb()
            if top <= event.y <= bottom:
                self.thumb_drag = (event.y, self.offset)
            else:  # 点轨道：翻一页
                self.scroll("scroll", -1 if event.y < top else 1, "pages")
            return
        row = (event.y+self.offset)//ROW_HEIGHT
        if row < len(self.rows):
            self.selected = row
            self.paint()
            self.activate()

    def step(self, delta):
        if self.rows:
            current = self.selected if self.selected is not None else (-1 if delta > 0 else len(self.rows))
            self.selected = min(len(self.rows)-1, max(0, current+delta))
            top = self.selected*ROW_HEIGHT
            self.offset = min(top, max(self.offset, top+ROW_HEIGHT-self.canvas.winfo_height()))
            self.paint()
        return "break"

    def activate(self):
        if self.selected is not None and self.selected < len(self.rows):
            self.on_click(self.selected)
        return "break"

    def paint(self):
        c = self.canvas
        width, height = c.winfo_width(), c.winfo_height()
        total = len(self.rows)*ROW_HEIGHT
        self.offset = min(max(self.offset, 0), max(0, total-height))
        c.delete("all")
        scrollable = total > height
        for i in range(self.offset//ROW_HEIGHT, min(len(self.rows), (self.offset+height)//ROW_HEIGHT+1)):
            row = self.rows[i]
            y = i*ROW_HEIGHT-self.offset
            if i in (self.hover, self.selected):
                rounded(c, 3, y+1, width-3, y+ROW_HEIGHT-1, px(7), fill=C.SELECTED if i == self.selected else C.HOVER)
            mid = y + ROW_HEIGHT/2
            left, right = px(10), width-px(15 if scrollable else 9)
            if row.toggle is not None:
                rounded(c, right-px(26), mid-px(7), right, mid+px(7), px(7), fill=C.ON if row.toggle else C.OFF)
                knob = right-px(7) if row.toggle else right-px(19)
                c.create_oval(knob-px(4), mid-px(4), knob+px(4), mid+px(4), fill=C.KNOB, outline="")
                right -= px(34)
            if row.suffix:
                c.create_text(right, mid, text=row.suffix, fill=C.MUTED, font=self.font, anchor="e")
                right -= self.font.measure(row.suffix)+8
            if row.category:
                c.create_image(px(17), mid, image=self.image_for(row.category, row.done))
                left = px(33)
            label = row.label
            if self.font.measure(label) > right-left:
                while label and self.font.measure(label+"…") > right-left:
                    label = label[:-1]
                label += "…"
            c.create_text(left, mid, text=label, fill=row_color(row), font=self.font, anchor="w")
        bounds = self.thumb()
        if bounds:
            active = self.thumb_hover or self.thumb_drag is not None
            top, bottom = bounds
            w = px(6 if active else 4)
            x2 = width-px(3)
            rounded(c, x2-w, top+3, x2, bottom-3, w/2, fill=C.THUMB_ACTIVE if active else C.THUMB)


class Segmented(tk.Canvas):
    """深色分段选择器：区域切换、侧栏页签共用。"""

    def __init__(self, parent, options, command, value=None, height=None, background=None, shrink=False):
        height = height or round(px(30))
        super().__init__(parent, background=background or C.PANEL, highlightthickness=0, height=height,
                         cursor="hand2")
        self.options = list(options)
        self.command = command
        self.value = value if value is not None else self.options[0][0]
        self.hover = None
        self.h = height
        self.font = font.Font(self, font=FONT)
        self.bold = font.Font(self, font=(FONT[0], FONT[1], "bold"))
        widths = [self.bold.measure(label) + round(px(26)) for _, label in self.options]
        self.natural = sum(widths) + 6
        # shrink=True：跟随父容器宽度，空间不够时均匀压缩留白（文字不缩），不会把最后一项挤出去。
        self.shrink = shrink
        self.configure(width=1 if shrink else self.natural)
        self.bind("<Configure>", lambda _: self.paint())
        self.bind("<Motion>", self.motion)
        self.bind("<Leave>", lambda _: self.set_hover(None))
        self.bind("<Button-1>", self.click)

    def slots(self):
        actual = self.winfo_width()
        width = actual if self.shrink and actual > 1 else max(actual, self.natural)
        texts = [self.bold.measure(label) for _, label in self.options]
        if width < self.natural:
            pad = max(0, (width - 6 - sum(texts)) / len(texts))
            weights = [text + pad for text in texts]
        else:
            weights = [text + round(px(26)) for text in texts]
        scale = (width - 6) / sum(weights)
        x, result = 3, []
        for weight in weights:
            result.append((x, x + weight * scale))
            x += weight * scale
        return result

    def index_at(self, x):
        return next((i for i, (a, b) in enumerate(self.slots()) if a <= x < b), None)

    def motion(self, event):
        self.set_hover(self.index_at(event.x))

    def set_hover(self, index):
        if index != self.hover:
            self.hover = index
            self.paint()

    def click(self, event):
        index = self.index_at(event.x)
        if index is not None:
            self.set(self.options[index][0])
            self.command(self.value)

    def set(self, value):
        self.value = value
        self.paint()

    def paint(self):
        width = self.winfo_width()
        if width <= 1:
            return
        self.delete("all")
        rounded(self, 0, 0, width, self.h, 11, fill=C.FIELD)
        for i, ((key, label), (a, b)) in enumerate(zip(self.options, self.slots())):
            active = key == self.value
            if active:
                rounded(self, a, 3, b, self.h - 3, 9, fill=C.SEGMENT_ON)
            elif i == self.hover:
                rounded(self, a, 3, b, self.h - 3, 9, fill=C.HOVER)
            self.create_text((a + b) / 2, self.h / 2, text=label, font=self.bold if active else self.font,
                             fill=C.ACCENT_TEXT if active else C.MUTED)


class StatusChip(tk.Canvas):
    """顶栏右侧的定位状态：彩色圆点 + 状态文字。"""

    COLORS = {"ok": "#65D5A1", "wait": "#EBC57A", "off": "#7B8799"}

    def __init__(self, parent):
        super().__init__(parent, background=C.PANEL, highlightthickness=0, height=round(px(30)),
                         width=round(px(120)))
        self.font = font.Font(self, font=FONT)
        self.text, self.level = "等待地图", "off"
        self.bind("<Configure>", lambda _: self.paint())

    def update_state(self, text, level):
        if (text, level) != (self.text, self.level):
            self.text, self.level = text, level
            self.configure(width=self.font.measure(text) + round(px(40)))
            self.paint()

    def paint(self):
        width = self.winfo_width()
        if width <= 1:
            return
        self.delete("all")
        color = self.COLORS[self.level]
        height = self.winfo_height()
        mid = height / 2
        rounded(self, 1, 1, width - 1, height - 1, px(11), fill=C.FIELD, outline=C.BORDER)
        if self.level == "ok":
            self.create_oval(px(10), mid-px(6), px(22), mid+px(6), fill="", outline=C.OK_RING, width=3)
        self.create_oval(px(12), mid-px(4), px(20), mid+px(4), fill=color, outline="")
        self.create_text(px(28), mid, text=self.text, fill=C.TEXT, font=self.font, anchor="w")


class SearchField(tk.Frame):
    """深色输入框，带占位提示文字。"""

    def __init__(self, parent, variable, placeholder):
        super().__init__(parent, background=C.FIELD, highlightthickness=1,
                         highlightbackground=C.BORDER, highlightcolor=C.ACCENT)
        self.variable, self.placeholder = variable, placeholder
        self.icon = tk.Label(self, text="⌕", bg=C.FIELD, fg=C.MUTED, font=(FONT[0], 12))
        self.icon.pack(side="left", padx=(8, 0))
        self.entry = tk.Entry(self, textvariable=variable, bg=C.FIELD, fg=C.TEXT, relief="flat",
                              insertbackground=C.TEXT, font=(FONT[0], 10), borderwidth=0,
                              selectbackground=C.SELECTED, selectforeground=C.TEXT)
        self.entry.pack(side="left", fill="x", expand=True, padx=(4, 8), pady=6)
        self.hint = tk.Label(self, text=placeholder, bg=C.FIELD, fg=C.HINT, font=(FONT[0], 10))
        self.hint.bind("<Button-1>", lambda _: self.entry.focus_set())
        variable.trace_add("write", lambda *_: self.update_hint())
        self.entry.bind("<FocusIn>", lambda _: self.update_hint(), add=True)
        self.entry.bind("<FocusOut>", lambda _: self.update_hint(), add=True)
        self.update_hint()

    def update_hint(self):
        if self.variable.get():
            self.hint.place_forget()
        else:
            self.hint.place(in_=self.entry, x=1, rely=.5, anchor="w")
