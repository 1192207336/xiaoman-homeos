"""数据集标注工具：校验 JSONL、统计覆盖、固定切分训练/测试集、导出 SFT 中间格式。

规范见 train/README.md。标注 evidence 与 redact 均为像素坐标 `[x1, y1, x2, y2]`。
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

PRESETS = ("living", "kitchen", "door", "table")
KINDS = ("normal", "gas", "water", "package", "door", "person", "item")
IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png")
FIELDS = ("file", "preset", "abnormal", "kind", "evidence", "note", "redact")

SFT_PROMPT = (
    "判断这张家庭摄像头画面是否需要告警复核。只输出 JSON："
    "{\"abnormal\": bool, \"kind\": \"normal|gas|water|package|door|person|item\", "
    "\"conclusion\": \"简短中文结论\", "
    "\"evidence\": [{\"bbox\": [x, y, w, h], \"label\": \"...\"}]}。"
    "bbox 用 0–1 归一化 [x, y, w, h]；无异常时 abnormal=false、kind=normal、evidence=[]。"
)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def safe_relative_path(rel: Any, field: str = "file") -> str:
    text = str(rel or "").replace("\\", "/").strip()
    if not text:
        raise ValueError("%s 不能为空" % field)
    if text.startswith("/") or Path(text).drive:
        raise ValueError("%s 必须是数据目录内的相对路径，收到 %r" % (field, rel))
    p = Path(text)
    if p.is_absolute() or p.anchor or ".." in p.parts:
        raise ValueError("%s 必须是数据目录内的相对路径，收到 %r" % (field, rel))
    return p.as_posix()


def resolve_under(root: Any, rel: str) -> Path:
    base = Path(root).resolve()
    target = (base / rel).resolve()
    if base != target and base not in target.parents:
        raise ValueError("路径越出数据目录: %s" % rel)
    return target


def _validate_boxes(raw: Any, field: str, idx: int) -> List[List[Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("第 %d 条 %s 应为数组" % (idx, field))
    out: List[List[Any]] = []
    for j, box in enumerate(raw):
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            raise ValueError("第 %d 条 %s[%d] 应为 [x1, y1, x2, y2]" % (idx, field, j))
        if not all(_is_number(v) for v in box):
            raise ValueError("第 %d 条 %s[%d] 坐标必须是数字" % (idx, field, j))
        x1, y1, x2, y2 = box
        if x1 < 0 or y1 < 0 or x2 <= x1 or y2 <= y1:
            raise ValueError("第 %d 条 %s[%d] 需满足 0<=x1<x2、0<=y1<y2，收到 %r"
                             % (idx, field, j, list(box)))
        out.append([int(v) if float(v).is_integer() else v for v in box])
    return out


def _image_size(path: Path) -> Tuple[int, int]:
    try:
        from PIL import Image
    except ImportError as e:
        raise ValueError("校验图片存在与边界需要 Pillow") from e
    try:
        with Image.open(path) as im:
            return im.size
    except OSError as e:
        raise ValueError("图片无法读取: %s (%s)" % (path, e)) from e


def validate_record(raw: Any, idx: int = 1, data_root: Any = None,
                    check_images: bool = False) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("第 %d 条应为 JSON object" % idx)
    unknown = sorted(set(raw) - set(FIELDS))
    if unknown:
        raise ValueError("第 %d 条含未知字段: %s" % (idx, ", ".join(unknown)))

    try:
        rel = safe_relative_path(raw.get("file"), "file")
    except ValueError as e:
        raise ValueError("第 %d 条 %s" % (idx, e)) from e
    parts = Path(rel).parts
    if len(parts) != 3 or parts[0] != "images":
        raise ValueError("第 %d 条 file 应形如 images/<preset>/<文件名>" % idx)
    if Path(rel).suffix.lower() not in IMAGE_SUFFIXES:
        raise ValueError("第 %d 条 file 仅支持 %s" % (idx, "/".join(IMAGE_SUFFIXES)))

    preset = raw.get("preset")
    if preset not in PRESETS:
        raise ValueError("第 %d 条 preset 必须是 %s 之一，收到 %r"
                         % (idx, "/".join(PRESETS), preset))
    if parts[1] != preset:
        raise ValueError("第 %d 条 file 的目录 %r 与 preset %r 不一致"
                         % (idx, parts[1], preset))

    abnormal = raw.get("abnormal")
    if not isinstance(abnormal, bool):
        raise ValueError("第 %d 条 abnormal 必须是布尔值" % idx)
    kind = raw.get("kind")
    if kind not in KINDS:
        raise ValueError("第 %d 条 kind 必须是 %s 之一，收到 %r"
                         % (idx, "/".join(KINDS), kind))
    if abnormal and kind == "normal":
        raise ValueError("第 %d 条 abnormal=true 时 kind 不能是 normal" % idx)
    if not abnormal and kind != "normal":
        raise ValueError("第 %d 条 abnormal=false 时 kind 必须是 normal" % idx)

    evidence = _validate_boxes(raw.get("evidence", []), "evidence", idx)
    note = raw.get("note", "")
    if note is None:
        note = ""
    if not isinstance(note, str):
        raise ValueError("第 %d 条 note 必须是字符串" % idx)
    redact = _validate_boxes(raw.get("redact"), "redact", idx)

    out: Dict[str, Any] = {"file": rel, "preset": preset, "abnormal": abnormal,
                           "kind": kind, "evidence": evidence}
    if note:
        out["note"] = note
    if redact:
        out["redact"] = redact

    if check_images:
        if data_root is None:
            raise ValueError("--check-images 需要同时提供 data_root")
        image_path = resolve_under(data_root, rel)
        if not image_path.is_file():
            raise ValueError("第 %d 条图片不存在: %s" % (idx, rel))
        width, height = _image_size(image_path)
        for field, boxes in (("evidence", evidence), ("redact", redact)):
            for j, box in enumerate(boxes):
                if box[2] > width or box[3] > height:
                    raise ValueError("第 %d 条 %s[%d] %r 超出图片尺寸 %dx%d"
                                     % (idx, field, j, box, width, height))
    return out


def load_annotations(path: Any, data_root: Any = None,
                     check_images: bool = False) -> List[Dict[str, Any]]:
    p = Path(path)
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except OSError as e:
        raise ValueError("读不到标注文件: %s" % e) from e
    records: List[Dict[str, Any]] = []
    seen = set()
    for lineno, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except ValueError as e:
            raise ValueError("第 %d 行不是合法 JSON: %s" % (lineno, e)) from e
        rec = validate_record(raw, lineno, data_root=data_root, check_images=check_images)
        if rec["file"] in seen:
            raise ValueError("第 %d 行 file 重复: %s" % (lineno, rec["file"]))
        seen.add(rec["file"])
        records.append(rec)
    if not records:
        raise ValueError("标注文件为空: %s" % p)
    return records


def write_annotations(records: Sequence[Dict[str, Any]], path: Any) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8", newline="\n") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return p


def dataset_stats(records: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    presets = {p: {"total": 0, "abnormal": 0, "normal": 0} for p in PRESETS}
    kinds = {k: 0 for k in KINDS}
    abnormal = 0
    boxes = 0
    for rec in records:
        p = presets.setdefault(rec["preset"], {"total": 0, "abnormal": 0, "normal": 0})
        p["total"] += 1
        p["abnormal" if rec["abnormal"] else "normal"] += 1
        kinds[rec["kind"]] = kinds.get(rec["kind"], 0) + 1
        if rec["abnormal"]:
            abnormal += 1
        boxes += len(rec.get("evidence") or [])
    normal = len(records) - abnormal
    return {
        "total": len(records), "abnormal": abnormal, "normal": normal,
        "abnormal_ratio": round(abnormal / len(records), 4) if records else 0.0,
        "evidence_boxes": boxes,
        "presets": presets, "kinds": kinds,
    }


def split_records(records: Sequence[Dict[str, Any]], test_size: int = 300,
                  seed: int = 42) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """按 (preset, kind) 分层、确定性切分；同一份输入与种子结果完全一致。"""
    if test_size <= 0:
        raise ValueError("test_size 必须大于 0")
    if test_size >= len(records):
        raise ValueError("test_size=%d 必须小于样本总数 %d" % (test_size, len(records)))
    grouped: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for rec in records:
        grouped.setdefault((rec["preset"], rec["kind"]), []).append(rec)
    keys = sorted(grouped.keys())
    rng = random.Random(seed)
    quotas: Dict[Tuple[str, str], int] = {k: 0 for k in keys}
    remaining = test_size
    if test_size >= len(keys):
        for k in keys:
            quotas[k] = 1
        remaining -= len(keys)

    pool = {k: len(grouped[k]) - quotas[k] for k in keys}
    capacity = sum(pool.values())
    if remaining > 0 and capacity > 0:
        shares = {k: remaining * pool[k] / capacity for k in keys}
        for k in keys:
            quotas[k] += int(shares[k])
        leftover = remaining - sum(int(shares[k]) for k in keys)
        order = sorted(keys, key=lambda k: (shares[k] - int(shares[k]), k[0], k[1]),
                       reverse=True)
        for k in order:
            if leftover <= 0:
                break
            if quotas[k] < len(grouped[k]):
                quotas[k] += 1
                leftover -= 1

    test: List[Dict[str, Any]] = []
    train: List[Dict[str, Any]] = []
    for k in keys:
        items = sorted(grouped[k], key=lambda r: r["file"])
        rng.shuffle(items)
        n = quotas[k]
        test.extend(items[:n])
        train.extend(items[n:])
    test.sort(key=lambda r: r["file"])
    train.sort(key=lambda r: r["file"])
    assert len(test) == test_size
    assert not ({r["file"] for r in test} & {r["file"] for r in train})
    return train, test


def _normalized_boxes(boxes: Sequence[Sequence[Any]], width: int,
                      height: int) -> List[List[float]]:
    out = []
    for x1, y1, x2, y2 in boxes:
        out.append([round(x1 / width, 4), round(y1 / height, 4),
                    round((x2 - x1) / width, 4), round((y2 - y1) / height, 4)])
    return out


def build_sft_example(rec: Dict[str, Any], data_root: Any) -> Dict[str, Any]:
    image_path = resolve_under(data_root, rec["file"])
    if not image_path.is_file():
        raise ValueError("图片不存在: %s" % rec["file"])
    width, height = _image_size(image_path)
    boxes = _normalized_boxes(rec.get("evidence") or [], width, height)
    if rec["abnormal"]:
        conclusion = rec.get("note") or ("发现 %s 类异常" % rec["kind"])
        evidence = [{"bbox": box, "label": rec["kind"]} for box in boxes]
    else:
        conclusion = "画面无异常"
        evidence = []
    target = {"abnormal": rec["abnormal"], "kind": rec["kind"],
              "conclusion": conclusion, "evidence": evidence}
    return {
        "image": rec["file"],
        "prompt": SFT_PROMPT,
        "answer": json.dumps(target, ensure_ascii=False, separators=(",", ":")),
    }


def export_sft(records: Sequence[Dict[str, Any]], data_root: Any,
               out_path: Any) -> int:
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with p.open("w", encoding="utf-8", newline="\n") as fh:
        for rec in records:
            fh.write(json.dumps(build_sft_example(rec, data_root),
                                ensure_ascii=False) + "\n")
            count += 1
    return count


def _print_stats(stats: Dict[str, Any]) -> None:
    print("样本总数 %d：异常 %d（%.1f%%），正常 %d；证据框 %d 个"
          % (stats["total"], stats["abnormal"], stats["abnormal_ratio"] * 100,
             stats["normal"], stats["evidence_boxes"]))
    print("机位：" + "，".join("%s %d（异常 %d）" % (p, v["total"], v["abnormal"])
                              for p, v in stats["presets"].items()))
    print("类别：" + "，".join("%s %d" % (k, v) for k, v in stats["kinds"].items() if v))


def main(argv: Optional[Sequence[str]] = None) -> int:
    from agent.console import utf8_stdio

    utf8_stdio()
    parser = argparse.ArgumentParser(prog="python -m train.dataset",
                                     description="数据集标注校验、统计、切分与 SFT 导出")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_common(p):
        p.add_argument("--annotations", required=True)
        p.add_argument("--data-root")
        p.add_argument("--check-images", action="store_true")

    v = sub.add_parser("validate", help="校验标注 JSONL")
    add_common(v)

    st = sub.add_parser("stats", help="统计机位/类别覆盖")
    add_common(st)

    sp = sub.add_parser("split", help="分层切分训练/测试集（固定随机种子）")
    add_common(sp)
    sp.add_argument("--test-size", type=int, default=300)
    sp.add_argument("--seed", type=int, default=42)
    sp.add_argument("--train-out", required=True)
    sp.add_argument("--test-out", required=True)

    sft = sub.add_parser("sft", help="导出 SFT 中间格式 JSONL")
    add_common(sft)
    sft.add_argument("--out", required=True)

    args = parser.parse_args(argv)
    try:
        records = load_annotations(args.annotations, data_root=args.data_root,
                                   check_images=args.check_images)
    except ValueError as e:
        print("错误：%s" % e, file=sys.stderr)
        return 1

    if args.command == "validate":
        print("校验通过：%d 条标注，无重复 file，字段与坐标合法" % len(records))
        return 0
    if args.command == "stats":
        _print_stats(dataset_stats(records))
        return 0
    if args.command == "split":
        try:
            train, test = split_records(records, test_size=args.test_size, seed=args.seed)
        except ValueError as e:
            print("错误：%s" % e, file=sys.stderr)
            return 1
        write_annotations(train, args.train_out)
        write_annotations(test, args.test_out)
        print("切分完成：训练 %d → %s，测试 %d → %s（seed=%d）"
              % (len(train), args.train_out, len(test), args.test_out, args.seed))
        return 0
    if args.command == "sft":
        if not args.data_root:
            print("错误：sft 需要 --data-root 读取图片尺寸", file=sys.stderr)
            return 1
        try:
            count = export_sft(records, args.data_root, args.out)
        except ValueError as e:
            print("错误：%s" % e, file=sys.stderr)
            return 1
        print("已导出 %d 条 SFT 样本 → %s" % (count, args.out))
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
