"""地图底图、点位图标和标尺的共用渲染逻辑。"""
from functools import lru_cache
import math

import cv2
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .mapdata import SIZE
from .poi import CATEGORIES, FALLBACK, ICONS
from .theme import C

BACKGROUND = "#161D28"
# Fit world X/Z against map lng/(8192-lat), excluding spawners.
# RMS residuals: 1.06e-5 m for xysg and 1.23e-5 m for fls.
METERS_PER_PIXEL = {"xysg": 2100 / SIZE, "fls": 2500 / SIZE, "xll": 350 / 2048}


def viewport_image(data, center, zoom, width, height):
    factor = 8 if zoom <= .125 else 2
    if zoom >= .75 and hasattr(data, "original_crop"):
        factor = 1
    z = zoom*factor
    limit = SIZE//factor
    left = center[0]/factor-width/(2*z)
    top = center[1]/factor-height/(2*z)
    x1, y1 = max(0, math.floor(left)), max(0, math.floor(top))
    x2, y2 = min(limit, math.ceil(left+width/z)), min(limit, math.ceil(top+height/z))
    if x2 <= x1 or y2 <= y1:
        return None
    crop = (data.original_crop(x1, y1, x2, y2) if factor == 1
            else data.display[factor][y1:y2, x1:x2])
    size = max(1, round((x2-x1)*z)), max(1, round((y2-y1)*z))
    scaled = cv2.resize(crop, size, interpolation=cv2.INTER_AREA if z < 1 else cv2.INTER_LINEAR)
    return Image.fromarray(cv2.cvtColor(scaled, cv2.COLOR_BGR2RGB)), round((x1-left)*z), round((y1-top)*z)


def screen_point(x, y, center, zoom, width, height):
    return width/2+(x-center[0])*zoom, height/2+(y-center[1])*zoom


@lru_cache(maxsize=128)
def pin(category, done=False):
    icon, color, _ = CATEGORIES.get(category, FALLBACK)
    if done:
        icon, color = "check", "#525A67"
    disk = Image.new("RGBA", (42, 42))
    draw = ImageDraw.Draw(disk)
    draw.ellipse((1, 1, 40, 40), fill=color, outline="#F5F4EB", width=3)
    path = ICONS / f"{icon}.png"
    try:
        with Image.open(path) as source:
            glyph = source.convert("RGBA")
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        glyph = None
    if glyph is not None and (bounds := glyph.getbbox()):
        glyph = glyph.crop(bounds)
        glyph.thumbnail((22, 22), Image.Resampling.LANCZOS)  # 保持比例，避免蛋形等图标被拉满整个圆
        gw, gh = glyph.size
        left, top = 21 - gw // 2, 21 - gh // 2
        disk.paste("#FFFFFF", (left, top, left + gw, top + gh), glyph.getchannel("A"))
    elif icon == "boss":
        draw.polygon([(21, 7), (34, 21), (21, 35), (8, 21)], fill="#FFFFFF")
        draw.ellipse((18, 17, 24, 25), fill=color)
    else:
        draw.line((13, 21, 29, 21), fill="white", width=3)
        draw.line((21, 13, 21, 29), fill="white", width=3)
    return disk.resize((21, 21), Image.Resampling.LANCZOS)


def scale_length(zoom):
    target = 100/zoom
    power = 10**math.floor(math.log10(target))
    return int(max(value for value in (1, 2, 5) if value*power <= target)*power)


@lru_cache(maxsize=32)
def scale_pill(region, zoom, theme=None):  # theme 只用于区分缓存
    ratio = METERS_PER_PIXEL.get(region, 1)
    length = scale_length(zoom/ratio)
    line = round(length*zoom/ratio)
    label = f"{length} " + ("米" if region in METERS_PER_PIXEL else "地图像素")
    font = ui_font(13)
    image = Image.new("RGBA", (max(line, math.ceil(font.getlength(label)))+20, 35))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, image.width-1, 34), radius=11, fill=C.SCALE_BG)
    draw.text((10, 4), label, font=font, fill=C.SCALE_TEXT)
    draw.line(((10, 23), (10, 27), (10+line, 27), (10+line, 23)), fill=C.SCALE_TEXT, width=2)
    return image


@lru_cache(maxsize=16)
def ui_font(size):
    try:
        return ImageFont.truetype("msyh.ttc", size)
    except OSError:
        return ImageFont.load_default(size=size)


@lru_cache(maxsize=1)
def _player_base():
    """玩家箭头底图（朝北），4 倍超采样后缩小，带柔和阴影与光圈。"""
    k, size = 4, 64
    big = size * k
    image = Image.new("RGBA", (big, big))
    halo = Image.new("RGBA", (big, big))
    ImageDraw.Draw(halo).ellipse((big*.16, big*.16, big*.84, big*.84), fill=(235, 197, 122, 70))
    image.alpha_composite(halo.filter(ImageFilter.GaussianBlur(6*k)))
    c = big / 2
    arrow = [(c, c-17*k), (c+11*k, c+12*k), (c, c+6*k), (c-11*k, c+12*k)]
    shadow = Image.new("RGBA", (big, big))
    ImageDraw.Draw(shadow).polygon([(x+1.5*k, y+2.5*k) for x, y in arrow], fill=(0, 0, 0, 150))
    image.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(2*k)))
    draw = ImageDraw.Draw(image)
    draw.polygon(arrow, fill="#F2C46D", outline="#FFF6E0", width=int(2.2*k))
    draw.polygon([(c, c-17*k+5*k), (c, c+6*k-2*k), (c-11*k+5*k, c+12*k-5*k)], fill="#D9A447")
    return image.resize((size, size), Image.Resampling.LANCZOS)


@lru_cache(maxsize=72)
def player_marker(heading_step):
    """heading_step = 朝向/5° 取整；None 表示没有朝向，画圆点。"""
    if heading_step is None:
        k, size = 4, 64
        big = size * k
        image = Image.new("RGBA", (big, big))
        halo = Image.new("RGBA", (big, big))
        ImageDraw.Draw(halo).ellipse((big*.2, big*.2, big*.8, big*.8), fill=(235, 197, 122, 80))
        image.alpha_composite(halo.filter(ImageFilter.GaussianBlur(5*k)))
        c = big / 2
        ImageDraw.Draw(image).ellipse((c-8*k, c-8*k, c+8*k, c+8*k), fill="#F2C46D",
                                      outline="#FFF6E0", width=int(2.5*k))
        return image.resize((size, size), Image.Resampling.LANCZOS)
    return _player_base().rotate(-heading_step*5, resample=Image.Resampling.BICUBIC)
