"""骑乘状态识别：基于游戏右下角技能栏与按键胶囊特征。"""
from dataclasses import dataclass
from functools import lru_cache

import cv2
import numpy as np


@dataclass(frozen=True)
class MountState:
    mounted: bool = False


@lru_cache(maxsize=16)
def _keycap_kernel(height):
    sigma = max(2.0, height * .008)
    return cv2.getGaussianKernel(round(6 * sigma + 1) | 1, sigma, cv2.CV_32F)


def _keycap_metrics(frame_bgr, dx_h, height, top):
    """测量右下角技能槽正下方按键胶囊（Space / Shift / E）的高对比文本跨度。"""
    h, w = height, frame_bgr.shape[1]
    cx = int(round(w - dx_h * h))
    y1, y2 = int(round(0.954 * h)), min(h, int(round(0.985 * h)))
    x1, x2 = max(0, cx - int(round(0.032 * h))), min(w, cx + int(round(0.032 * h)))
    if y2 <= y1 or x2 <= x1:
        return 0.0, 0.0
    strip = frame_bgr[y1-top:y2-top, x1:x2]
    gray = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(strip, cv2.COLOR_BGR2HSV)
    kernel = _keycap_kernel(h)
    bg = cv2.sepFilter2D(gray, -1, kernel, kernel)
    diff = cv2.subtract(gray, bg)
    mask = (diff > 26) & (hsv[:, :, 2] > 140) & (hsv[:, :, 1] < 95)
    cols = np.where(mask.any(axis=0))[0]
    span = (cols[-1] - cols[0] + 1) / h if cols.size >= 2 else 0.0
    return span, float(mask.any(axis=0).mean())


def _slot_metrics(frame_bgr, dx_h, cy_h, height, top):
    """提取右下角单个圆形技能槽的内盘亮度、外环高亮与亮像素横向分布特征。"""
    h, w = height, frame_bgr.shape[1]
    cx, cy = int(round(w - dx_h * h)), int(round(cy_h * h))
    r_out = max(8, int(round(0.036 * h)))
    y1, y2 = max(0, cy - r_out), min(h, cy + r_out + 1)
    x1, x2 = max(0, cx - r_out), min(w, cx + r_out + 1)
    if y2 <= y1 or x2 <= x1:
        return {
            "med_v": 255.0, "p95_v": 0.0, "w150": 0.0,
            "big_ring_hi": 0.0, "sm_ring_v": 255.0, "color_frac": 0.0,
        }
    patch = frame_bgr[y1-top:y2-top, x1:x2]
    ph, pw = patch.shape[:2]
    yy, xx = np.ogrid[:ph, :pw]
    dist = np.sqrt((xx - (cx - x1)) ** 2 + (yy - (cy - y1)) ** 2) / h
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    v, s = hsv[:, :, 2], hsv[:, :, 1]

    in_c = dist <= 0.022
    sm_ring = (dist >= 0.023) & (dist <= 0.030)
    big_ring = (dist >= 0.028) & (dist <= 0.036)

    med_v = float(np.median(v[in_c])) if in_c.any() else 255.0
    p95_v = float(np.percentile(v[in_c], 95)) if in_c.any() else 0.0
    bright = in_c & (v > 150) & (s < 80)
    w150 = float(bright.sum()) / max(1, int(in_c.sum()))
    big_ring_hi = float((v[big_ring] > 180).mean()) if big_ring.any() else 0.0
    sm_ring_v = float(v[sm_ring].mean()) if sm_ring.any() else 255.0
    color_frac = float(((s > 75) & (v > 95))[in_c].mean()) if in_c.any() else 0.0
    return {
        "med_v": med_v,
        "p95_v": p95_v,
        "w150": w150,
        "big_ring_hi": big_ring_hi,
        "sm_ring_v": sm_ring_v,
        "color_frac": color_frac,
    }


def mount_crop(width, height):
    return max(0, width - round(.36 * height)), round(.88 * height)


def detect_mount_state(frame_bgr, client_size=None):
    """检测是否处于坐骑骑乘状态，使用右下角技能栏。"""
    if frame_bgr is None or frame_bgr.size == 0:
        return MountState()
    w, h = client_size or frame_bgr.shape[1::-1]
    top = h - frame_bgr.shape[0]
    if h < 200 or w < 320:
        return MountState()

    s1 = _slot_metrics(frame_bgr, 0.068, 0.922, h, top)
    s2 = _slot_metrics(frame_bgr, 0.152, 0.925, h, top)
    s3 = _slot_metrics(frame_bgr, 0.225, 0.925, h, top)
    s4 = _slot_metrics(frame_bgr, 0.308, 0.926, h, top)
    k2_span, k2_cols = _keycap_metrics(frame_bgr, 0.152, h, top)
    k3_span, k3_cols = _keycap_metrics(frame_bgr, 0.225, h, top)
    k4_span, _ = _keycap_metrics(frame_bgr, 0.308, h, top)

    slot2_dark_disc = (
        s2["med_v"] <= 85.0
        and s2["big_ring_hi"] < 0.15
        and s2["sm_ring_v"] < 95.0
        and s2["color_frac"] < 0.25
    )
    slot2_has_icon = s2["p95_v"] >= 95.0
    slot2_shift_keycap = k2_span >= 0.018 and k2_cols >= 0.24
    no_foot_rings = (
        s1["big_ring_hi"] < 0.25
        and s1["sm_ring_v"] < 130.0
        and s3["big_ring_hi"] < 0.18
        and s3["sm_ring_v"] < 120.0
    )
    no_foot_shift = not (k4_span >= 0.018 and s4["w150"] >= 0.10)
    has_space_keycap = k3_span >= 0.022 and k3_cols >= 0.28

    mounted = bool(
        slot2_dark_disc
        and slot2_has_icon
        and slot2_shift_keycap
        and no_foot_rings
        and (no_foot_shift or has_space_keycap)
    )
    return MountState(mounted)



# 手机版界面（如 TapTap 云玩）：右下角大按钮在战斗界面一直存在；走路时它左侧有两个圆形技能按钮，
# 骑乘（地面或飞行）时这两个按钮消失。比例按游戏画面高度，x 从画面右边算
# （实测 2404x1352 画面：大按钮 (1925,988,120)，技能按钮 (1684,892,72)、(1692,1098,68)）。
MOBILE_MAIN_BUTTON = (.3543, .7308, .0888)
MOBILE_SKILL_BUTTONS = ((.5325, .6598, .0533), (.5266, .8121, .0503))
MOBILE_HUD_MIN = 8.0       # 大按钮圆环得分：战斗界面 12~15，菜单/过场 < 3
MOBILE_WALK_MIN = 12.0     # 两个技能按钮得分之和：走路 >= 22，骑乘 < 4
MOBILE_RIDE_MAX = 6.0


def _mobile_circles(width, height, specs):
    return np.array([(width - dx * height, cy * height, r * height) for dx, cy, r in specs], np.float32)


def detect_mobile_mount_state(view_bgr):
    """手机版界面骑乘识别；view_bgr 为游戏画面（已去掉黑边/标题栏）。看不到战斗界面或拿不准时返回 None。"""
    if view_bgr is None or view_bgr.size == 0:
        return None
    height, width = view_bgr.shape[:2]
    if height < 300 or width < 500:
        return None
    from .calibrate import _ridge
    gray = cv2.cvtColor(view_bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
    main, _ = _ridge(gray, _mobile_circles(width, height, (MOBILE_MAIN_BUTTON,)))
    if float(main[0]) < MOBILE_HUD_MIN:
        return None
    skills, _ = _ridge(gray, _mobile_circles(width, height, MOBILE_SKILL_BUTTONS))
    total = float(skills.sum())
    if total >= MOBILE_WALK_MIN:
        return MountState(False)
    if total < MOBILE_RIDE_MAX:
        return MountState(True)
    return None


class MountMonitor:
    """骑乘状态去抖器：退出骑乘需连续数帧未命中才清零，防止单帧遮挡/特效闪烁误停。"""

    def __init__(self, drop_frames=2):
        self.drop_frames = max(1, int(drop_frames))
        self.state = MountState()
        self._absent = 0

    def reset(self):
        self.state = MountState()
        self._absent = 0

    def update(self, detected):
        if detected.mounted:
            self._absent = 0
            self.state = detected
            return self.state
        if self.state.mounted:
            self._absent += 1
            if self._absent < self.drop_frames:
                return self.state
        self._absent = 0
        self.state = MountState()
        return self.state
