"""合成帧渲染与证据像素校验。

模拟器画的每一帧都带真实可查的物体区域：SimCloud 给出的证据 bbox 会被
verify_evidence() 拿回图像上比对颜色，对不上就判为「证据不成立」，
所以演示里的证据卡不是凭空写的。
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

from .world import SimObject, World

W, H = 640, 480
_ROOM_BG = {
    "home": (228, 228, 222),
    "door": (212, 206, 196),
    "table": (204, 198, 188),
    "kitchen": (216, 216, 210),
    "living": (206, 202, 192),
}
_FONT_CANDIDATES = [
    r"C:\Windows\System32\msyh.ttc",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]
_font_cache = {}


def _font(size: int):
    if size in _font_cache:
        return _font_cache[size]
    font = None
    for path in _FONT_CANDIDATES:
        if Path(path).exists():
            try:
                font = ImageFont.truetype(path, size)
                break
            except OSError:
                continue
    if font is None:
        font = ImageFont.load_default()
    _font_cache[size] = font
    return font


def _abs_box(bbox: Tuple[float, float, float, float]) -> Tuple[int, int, int, int]:
    x, y, w, h = bbox
    return int(x * W), int(y * H), int((x + w) * W), int((y + h) * H)


def render(world: World, preset: str, index: int = 0, unocclude: bool = False) -> Tuple[Image.Image, List[SimObject]]:
    """画一帧。unocclude=True 时不画遮挡物（模拟换个角度或走近一点）。"""
    bg = _ROOM_BG.get(preset, (220, 220, 215))
    img = Image.new("RGB", (W, H), bg)
    draw = ImageDraw.Draw(img)

    # 墙面与地面分界，给画面一点结构
    floor_y = int(H * 0.82)
    draw.rectangle([0, floor_y, W, H], fill=tuple(max(0, c - 28) for c in bg))
    draw.line([0, floor_y, W, floor_y], fill=tuple(max(0, c - 60) for c in bg), width=2)

    visible = world.objects_at(preset)
    for obj in visible:
        x0, y0, x1, y1 = _abs_box(obj.bbox)
        draw.rectangle([x0, y0, x1, y1], fill=obj.color, outline=(30, 30, 30), width=2)
        if obj.occluded and not unocclude:
            cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
            hw, hh = max(4, (x1 - x0) // 3), max(4, (y1 - y0) // 3)
            # 遮挡物用中灰纸箱色，与白色充电器及各物体声明色差异都大于校验容差
            draw.rectangle([cx - hw, cy - hh, cx + hw, cy + hh], fill=(150, 150, 150))
        label_y = y0 - 18 if y0 > 22 else y1 + 4
        draw.text((x0, label_y), obj.label, fill=(20, 20, 20), font=_font(14))

    draw.text((12, 10), "SIM FRAME / 模拟画面，非真实拍摄", fill=(150, 40, 40), font=_font(16))
    draw.text((12, H - 26), "preset=%s  #%d  %s" % (preset, index,
                                                  datetime.now().strftime("%H:%M:%S")),
              fill=(60, 60, 60), font=_font(13))
    return img, visible


def save(image: Image.Image, frames_dir: Path, preset: str, ts: datetime, index: int) -> Path:
    frames_dir = Path(frames_dir)
    frames_dir.mkdir(parents=True, exist_ok=True)
    path = frames_dir / ("%s-%s-%d.jpg" % (ts.strftime("%Y%m%d-%H%M%S"), preset, index))
    image.save(path, format="JPEG", quality=88)
    return path


def verify_evidence(image_path: str, bbox, color, tolerance: int = 45) -> bool:
    """在帧上取 bbox 中心区域平均色，与声明的物体颜色比对。"""
    try:
        img = Image.open(image_path).convert("RGB")
    except (OSError, ValueError):
        return False
    x0, y0, x1, y1 = _abs_box(tuple(bbox))
    cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
    hw = max(2, (x1 - x0) // 5)
    hh = max(2, (y1 - y0) // 5)
    region = img.crop((cx - hw, cy - hh, cx + hw, cy + hh))
    pixels = list(region.getdata())
    if not pixels:
        return False
    n = len(pixels)
    avg = [sum(p[i] for p in pixels) / n for i in range(3)]
    return all(abs(avg[i] - color[i]) <= tolerance for i in range(3))
