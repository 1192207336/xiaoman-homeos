"""图片入库前脱敏：马赛克/模糊指定区域（含可选自动人脸检测）、去除 EXIF、不覆盖原图。

标注记录可选 `redact: [[x1, y1, x2, y2], ...]` 指定需要遮挡的人脸/面单/药盒文字区域。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .dataset import load_annotations, resolve_under, write_annotations

METHODS = ("mosaic", "blur")


def _resampling():
    from PIL import Image

    return getattr(Image, "Resampling", Image)


def _clamp_boxes(boxes: Sequence[Sequence[Any]], width: int,
                 height: int) -> List[Tuple[int, int, int, int]]:
    out = []
    for box in boxes or []:
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            continue
        x1, y1, x2, y2 = (int(round(float(v))) for v in box)
        x1, y1 = max(0, min(width, x1)), max(0, min(height, y1))
        x2, y2 = max(0, min(width, x2)), max(0, min(height, y2))
        if x2 > x1 and y2 > y1:
            out.append((x1, y1, x2, y2))
    return out


def _mosaic(img: Any, box: Tuple[int, int, int, int], block: int = 12):
    from PIL import Image

    x1, y1, x2, y2 = box
    w, h = x2 - x1, y2 - y1
    res = _resampling()
    crop = img.crop(box)
    small = crop.resize((max(1, w // block), max(1, h // block)), res.BILINEAR)
    img.paste(small.resize((w, h), res.NEAREST), (x1, y1))


def _blur(img: Any, box: Tuple[int, int, int, int]):
    from PIL import ImageFilter

    x1, y1, x2, y2 = box
    img.paste(img.crop(box).filter(ImageFilter.GaussianBlur(radius=12)), (x1, y1))


def detect_faces(img: Any) -> List[List[int]]:
    """用 OpenCV Haar 级联检测人脸（像素 xyxy）；未装 opencv 时明确报错，不静默跳过。"""
    try:
        import cv2
        import numpy as np
    except ImportError as e:
        raise RuntimeError("--auto-face 需要 opencv-python 与 numpy（pip install opencv-python）") from e
    arr = np.array(img.convert("RGB"))[:, :, ::-1]
    gray = cv2.cvtColor(arr, cv2.COLOR_BGR2GRAY)
    cascade_path = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
    cascade = cv2.CascadeClassifier(str(cascade_path))
    if cascade.empty():
        raise RuntimeError("OpenCV 人脸级联文件缺失: %s" % cascade_path)
    faces = cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5,
                                     minSize=(24, 24))
    return [[int(x), int(y), int(x + w), int(y + h)] for x, y, w, h in faces]


def sanitize_image(src: Any, dst: Any, boxes: Sequence[Sequence[Any]] = (),
                   method: str = "mosaic", auto_face: bool = False,
                   detector: Optional[Callable[[Any], List[Sequence[Any]]]] = None) -> Dict[str, Any]:
    from PIL import Image

    if method not in METHODS:
        raise ValueError("遮挡方式只支持 %s" % " / ".join(METHODS))
    src_path, dst_path = Path(src), Path(dst)
    if src_path.resolve() == dst_path.resolve():
        raise ValueError("脱敏输出不能覆盖原图: %s" % src_path)
    if not src_path.is_file():
        raise ValueError("图片不存在: %s" % src_path)

    with Image.open(src_path) as raw:
        rgb = raw.convert("RGB")
        width, height = rgb.size
        img = Image.frombytes("RGB", (width, height), rgb.tobytes())

    manual = _clamp_boxes(boxes, width, height)
    faces: List[Tuple[int, int, int, int]] = []
    if auto_face:
        found = (detector or detect_faces)(img)
        faces = _clamp_boxes(found, width, height)
    for box in manual + faces:
        if method == "mosaic":
            _mosaic(img, box)
        else:
            _blur(img, box)

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(dst_path, format="JPEG", quality=95)
    return {"size": [width, height], "manual_boxes": len(manual),
            "face_boxes": len(faces), "boxes": len(manual) + len(faces)}


def sanitize_record(rec: Dict[str, Any], src_root: Any, dst_root: Any,
                    method: str = "mosaic", auto_face: bool = False,
                    detector: Optional[Callable[[Any], List[Sequence[Any]]]] = None
                    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    src = resolve_under(src_root, rec["file"])
    dst = resolve_under(dst_root, rec["file"])
    info = sanitize_image(src, dst, rec.get("redact") or [], method=method,
                          auto_face=auto_face, detector=detector)
    clean = {k: v for k, v in rec.items() if k != "redact"}
    return clean, info


def sanitize_dataset(records: Sequence[Dict[str, Any]], src_root: Any, dst_root: Any,
                     method: str = "mosaic", auto_face: bool = False,
                     detector: Optional[Callable[[Any], List[Sequence[Any]]]] = None
                     ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    cleaned: List[Dict[str, Any]] = []
    summary = {"images": 0, "manual_boxes": 0, "face_boxes": 0, "boxes": 0}
    for rec in records:
        clean, info = sanitize_record(rec, src_root, dst_root, method=method,
                                      auto_face=auto_face, detector=detector)
        cleaned.append(clean)
        summary["images"] += 1
        for key in ("manual_boxes", "face_boxes", "boxes"):
            summary[key] += info[key]
    return cleaned, summary


def main(argv: Optional[Sequence[str]] = None) -> int:
    from agent.console import utf8_stdio

    utf8_stdio()
    parser = argparse.ArgumentParser(prog="python -m train.sanitize",
                                     description="训练图片脱敏：区域马赛克/模糊 + 去 EXIF")
    parser.add_argument("--annotations", required=True)
    parser.add_argument("--src-root", required=True)
    parser.add_argument("--dst-root", required=True)
    parser.add_argument("--method", choices=METHODS, default="mosaic")
    parser.add_argument("--auto-face", action="store_true", help="自动检测并遮挡人脸")
    parser.add_argument("--out-annotations", help="写出脱敏后的标注 JSONL（去掉 redact 字段）")
    args = parser.parse_args(argv)
    try:
        records = load_annotations(args.annotations)
        cleaned, summary = sanitize_dataset(
            records, args.src_root, args.dst_root, method=args.method,
            auto_face=args.auto_face)
        if args.out_annotations:
            write_annotations(cleaned, args.out_annotations)
    except (ValueError, RuntimeError) as e:
        print("错误：%s" % e, file=sys.stderr)
        return 1
    print("已脱敏 %d 张 → %s（%s：手动框 %d，人脸框 %d）"
          % (summary["images"], args.dst_root, args.method,
             summary["manual_boxes"], summary["face_boxes"]))
    if args.out_annotations:
        print("脱敏标注 → %s" % args.out_annotations)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
