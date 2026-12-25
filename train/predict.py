"""基线/微调模型的测试集预测器：逐张调用视觉裁判，输出与评测器约定的预测 JSONL。

预测记录：`{file, preset, kind, conclusion, confidence, inconclusive, abnormal,
evidence: [[x1,y1,x2,y2]...] 像素坐标, labels: [...], latency_s, error}`。
模型返回的归一化 xywh 证据框在这里转成像素 xyxy；`inconclusive=true` 不计为异常；
单张失败只记录 error 不中断整批，配合 `--resume` 可续跑。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .dataset import _image_size, load_annotations, resolve_under

DEFAULT_QUESTION = (
    "你是家庭安防复核助手。判断这张家庭摄像头画面是否存在异常："
    "燃气泄漏/烟雾、漏水/地面积水、门窗异常开启、陌生人闯入、门口可疑包裹、"
    "危险或不该出现的物品等。只输出 JSON："
    "{\"abnormal\": bool, \"inconclusive\": bool, "
    "\"kind\": \"normal|gas|water|package|door|person|item\", "
    "\"conclusion\": \"简短中文结论\", \"confidence\": 0-1, "
    "\"evidence\": [{\"bbox\": [x, y, w, h], \"label\": \"...\"}]}。"
    "bbox 为 0-1 归一化 [x, y, w, h]；正常时 abnormal=false、kind=normal、evidence=[]。"
)


def normalized_to_pixel(evidence: Any, width: int,
                        height: int) -> Tuple[List[List[int]], List[str]]:
    boxes: List[List[int]] = []
    labels: List[str] = []
    if not isinstance(evidence, list):
        return boxes, labels
    for item in evidence:
        if not isinstance(item, dict):
            continue
        bbox = item.get("bbox")
        if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            continue
        vals = []
        for v in bbox:
            if isinstance(v, bool):
                vals = []
                break
            try:
                vals.append(float(v))
            except (TypeError, ValueError):
                vals = []
                break
        if len(vals) != 4:
            continue
        x, y, w, h = vals
        x1 = max(0.0, min(1.0, x))
        y1 = max(0.0, min(1.0, y))
        x2 = max(0.0, min(1.0, x + w))
        y2 = max(0.0, min(1.0, y + h))
        if x2 <= x1 or y2 <= y1:
            continue
        px1, py1 = int(round(x1 * width)), int(round(y1 * height))
        px2, py2 = int(round(x2 * width)), int(round(y2 * height))
        px1, px2 = max(0, min(width, px1)), max(0, min(width, px2))
        py1, py2 = max(0, min(height, py1)), max(0, min(height, py2))
        if px2 <= px1 or py2 <= py1:
            continue
        boxes.append([px1, py1, px2, py2])
        labels.append(str(item.get("label", "")))
    return boxes, labels


def predict_one(rec: Dict[str, Any], data_root: Any, cloud: Any,
                question: str = DEFAULT_QUESTION) -> Dict[str, Any]:
    path = resolve_under(data_root, rec["file"])
    frame = {"id": rec["file"], "path": str(path), "preset": rec.get("preset", "")}
    out: Dict[str, Any] = {
        "file": rec["file"], "preset": rec.get("preset", ""),
        "kind": "normal", "conclusion": "", "confidence": 0.0,
        "inconclusive": False, "abnormal": False,
        "evidence": [], "labels": [], "latency_s": 0.0, "error": "",
    }
    started = time.monotonic()
    try:
        width, height = _image_size(path)
        obs = cloud.vision_judge(question, [frame], evidence=True)
        if not isinstance(obs, dict):
            raise ValueError("vision_judge 返回了非对象结果")
        inconclusive = bool(obs.get("inconclusive", False))
        abnormal = bool(obs.get("abnormal", False)) and not inconclusive
        boxes, labels = normalized_to_pixel(obs.get("evidence"), width, height)
        confidence = obs.get("confidence", 0.0)
        try:
            confidence = float(confidence or 0.0)
        except (TypeError, ValueError):
            confidence = 0.0
        out.update({
            "kind": str(obs.get("kind") or ("normal" if not abnormal else "check")),
            "conclusion": str(obs.get("conclusion", "")),
            "confidence": confidence,
            "inconclusive": inconclusive,
            "abnormal": abnormal,
            "evidence": boxes,
            "labels": labels,
        })
    except Exception as e:  # 单张失败写进记录，不中断整批评测
        out.update({"abnormal": False, "evidence": [], "labels": [],
                    "error": "%s: %s" % (type(e).__name__, e)})
    out["latency_s"] = round(time.monotonic() - started, 3)
    return out


def _existing_files(path: Path) -> set:
    if not path.exists():
        return set()
    done = set()
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError as e:
            raise ValueError("已有预测文件第 %d 行不是合法 JSON，请检查或换输出路径: %s"
                             % (lineno, e)) from e
        if isinstance(obj, dict) and obj.get("file"):
            done.add(str(obj["file"]))
    return done


def run_predictions(records: Sequence[Dict[str, Any]], data_root: Any, cloud: Any,
                    output_path: Any, *, question: str = DEFAULT_QUESTION,
                    resume: bool = False, start: int = 0,
                    limit: Optional[int] = None,
                    on_progress: Optional[Callable[[int, int, Dict[str, Any]], None]] = None
                    ) -> List[Dict[str, Any]]:
    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    done = _existing_files(out_path) if resume else set()
    mode = "a" if resume else "w"
    selected = list(records)[max(0, int(start or 0)):]
    if limit is not None:
        selected = selected[:max(0, int(limit))]
    pending = [r for r in selected if r["file"] not in done]
    written: List[Dict[str, Any]] = []
    with out_path.open(mode, encoding="utf-8", newline="\n") as fh:
        for i, rec in enumerate(pending, 1):
            pred = predict_one(rec, data_root, cloud, question)
            fh.write(json.dumps(pred, ensure_ascii=False) + "\n")
            fh.flush()
            written.append(pred)
            if on_progress:
                on_progress(i, len(pending), pred)
    return written


def _llm_problems(cfg: Any) -> List[str]:
    problems = []
    for problem in cfg.validate():
        if ("llm" in problem or "binding.json" in problem
                or "device_p256.pem" in problem or "设备绑定" in problem):
            problems.append(problem)
    return problems


def main(argv: Optional[Sequence[str]] = None) -> int:
    from agent.cloud import LLMCloud
    from agent.config import Config
    from agent.console import utf8_stdio
    from agent.llm import build_client

    utf8_stdio()
    parser = argparse.ArgumentParser(prog="python -m train.predict",
                                     description="用视觉模型逐张预测测试集，输出预测 JSONL")
    parser.add_argument("--annotations", required=True)
    parser.add_argument("--data-root", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--config", help="配置文件路径（默认读 config.json / 环境变量）")
    parser.add_argument("--start", type=int, default=0, help="从第几条开始（跳过前面样本）")
    parser.add_argument("--limit", type=int, help="最多预测多少条")
    parser.add_argument("--resume", action="store_true", help="跳过输出中已有 file，续跑")
    parser.add_argument("--dry-run", action="store_true", help="只校验标注与图片，不调用模型")
    parser.add_argument("--question", default=DEFAULT_QUESTION)
    args = parser.parse_args(argv)

    try:
        records = load_annotations(args.annotations, data_root=args.data_root,
                                   check_images=True)
    except ValueError as e:
        print("错误：%s" % e, file=sys.stderr)
        return 1

    if args.dry_run:
        selected = records[max(0, args.start):]
        if args.limit is not None:
            selected = selected[:max(0, args.limit)]
        done = _existing_files(Path(args.output)) if args.resume else set()
        pending = [r for r in selected if r["file"] not in done]
        print("预检通过：标注 %d 条、图片全部可读；本次将预测 %d 条（dry-run 不调用模型）"
              % (len(records), len(pending)))
        return 0

    cfg = Config.load(Path(args.config) if args.config else None)
    if cfg.llm.backend != "openai_compat":
        print("错误：predict 需要 llm.backend=openai_compat，当前为 %r（请检查配置或环境变量）"
              % cfg.llm.backend, file=sys.stderr)
        return 1
    problems = _llm_problems(cfg)
    if problems:
        print("错误：模型配置不可用：", file=sys.stderr)
        for p in problems:
            print("  - %s" % p, file=sys.stderr)
        return 1

    try:
        client = build_client(cfg.llm)
        cloud = LLMCloud(client, cfg.llm.vision_model, cfg.llm.ocr_model,
                         cfg.llm.tts_model)
        done = _existing_files(Path(args.output)) if args.resume else set()

        def progress(i: int, total: int, pred: Dict[str, Any]) -> None:
            if pred.get("error"):
                tail = "错误：%s" % pred["error"]
            else:
                tail = "异常=%s kind=%s 框=%d" % (
                    "是" if pred["abnormal"] else "否", pred["kind"],
                    len(pred["evidence"]))
            print("  [%d/%d] %s  %.2fs  %s"
                  % (i, total, pred["file"], pred["latency_s"], tail))

        written = run_predictions(
            records, args.data_root, cloud, args.output,
            question=args.question, resume=args.resume, start=args.start,
            limit=args.limit, on_progress=progress)
    except Exception as e:
        print("错误：%s: %s" % (type(e).__name__, e), file=sys.stderr)
        return 1

    if not written:
        print("无新增预测（已存在 %d 条）→ %s" % (len(done), args.output))
        return 0
    abn = sum(1 for p in written if p["abnormal"])
    errs = sum(1 for p in written if p.get("error"))
    print("预测完成：新增 %d 条（异常 %d、错误 %d）→ %s"
          % (len(written), abn, errs, args.output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
