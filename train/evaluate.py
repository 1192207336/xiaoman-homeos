"""数据集评测：对比测试集标注与基线/微调模型预测，计算 recall、FPR 与证据框 IoU。

指标目标（见 train/README.md）：异常召回率 recall ≥ 0.90、正常误报率 FPR ≤ 0.10、
证据框平均 IoU ≥ 0.50。预测文件为 `train.predict` 输出的 JSONL，evidence 为像素 xyxy。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .dataset import KINDS, _validate_boxes, safe_relative_path

TARGET_RECALL = 0.90
TARGET_FPR = 0.10
TARGET_IOU = 0.50


def iou_xyxy(a: Sequence[float], b: Sequence[float]) -> float:
    ax1, ay1, ax2, ay2 = (float(v) for v in a)
    bx1, by1, bx2, by2 = (float(v) for v in b)
    iw = max(0.0, min(ax2, bx2) - max(ax1, bx1))
    ih = max(0.0, min(ay2, by2) - max(ay1, by1))
    inter = iw * ih
    if inter <= 0:
        return 0.0
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def max_iou(pred_boxes: Sequence[Sequence[float]],
            gt_boxes: Sequence[Sequence[float]]) -> float:
    best = 0.0
    for p in pred_boxes:
        for g in gt_boxes:
            best = max(best, iou_xyxy(p, g))
    return best


def _prediction_boxes(raw: Any, idx: int) -> List[List[Any]]:
    if raw is None:
        return []
    return _validate_boxes(raw, "evidence", idx)


def load_predictions(path: Any) -> Dict[str, Dict[str, Any]]:
    p = Path(path)
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except OSError as e:
        raise ValueError("读不到预测文件: %s" % e) from e
    out: Dict[str, Dict[str, Any]] = {}
    for lineno, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except ValueError as e:
            raise ValueError("预测文件第 %d 行不是合法 JSON: %s" % (lineno, e)) from e
        if not isinstance(raw, dict):
            raise ValueError("预测文件第 %d 行应为 JSON object" % lineno)
        rel = safe_relative_path(raw.get("file"), "file")
        if rel in out:
            raise ValueError("预测文件第 %d 行 file 重复: %s" % (lineno, rel))
        abnormal = raw.get("abnormal")
        if not isinstance(abnormal, bool):
            raise ValueError("预测文件第 %d 行 abnormal 必须是布尔值" % lineno)
        boxes = _prediction_boxes(raw.get("evidence"), lineno)
        error = raw.get("error") or ""
        if not isinstance(error, str):
            raise ValueError("预测文件第 %d 行 error 必须是字符串" % lineno)
        pred: Dict[str, Any] = {
            "file": rel, "abnormal": abnormal, "evidence": boxes,
            "kind": str(raw.get("kind") or "normal"),
            "conclusion": str(raw.get("conclusion") or ""),
            "inconclusive": bool(raw.get("inconclusive", False)),
            "error": error,
        }
        if isinstance(raw.get("labels"), list):
            pred["labels"] = [str(x) for x in raw["labels"]]
        out[rel] = pred
    if not out:
        raise ValueError("预测文件为空: %s" % p)
    return out


def _rate(num: int, den: int) -> float:
    return num / den if den else 0.0


def evaluate(records: Sequence[Dict[str, Any]],
             predictions: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    gt_files = [rec["file"] for rec in records]
    missing = [f for f in gt_files if f not in predictions]
    if missing:
        sample = "、".join(missing[:3]) + (" 等" if len(missing) > 3 else "")
        raise ValueError("预测缺少 %d 个测试文件（如 %s）" % (len(missing), sample))
    known = set(gt_files)
    extra = sorted(f for f in predictions if f not in known)
    if extra:
        raise ValueError("预测包含 %d 个测试集之外的文件（如 %s）"
                         % (len(extra), "、".join(extra[:3])))

    counts = {"tp": 0, "fn": 0, "fp": 0, "tn": 0}
    errors = 0
    ious: List[float] = []
    failures: List[Dict[str, Any]] = []
    per_kind: Dict[str, Dict[str, Any]] = {}

    sorted_records = sorted(records, key=lambda r: r["file"])
    for rec in sorted_records:
        pred = predictions[rec["file"]]
        gt_abn = bool(rec["abnormal"])
        pr_abn = bool(pred["abnormal"])
        if gt_abn and pr_abn:
            counts["tp"] += 1
        elif gt_abn:
            counts["fn"] += 1
        elif pr_abn:
            counts["fp"] += 1
        else:
            counts["tn"] += 1

        kind = rec["kind"]
        bucket = per_kind.setdefault(kind, {
            "total": 0, "gt_abnormal": 0, "gt_normal": 0,
            "pred_abnormal": 0, "tp": 0, "fn": 0, "fp": 0,
        })
        bucket["total"] += 1
        bucket["gt_abnormal" if gt_abn else "gt_normal"] += 1
        if pr_abn:
            bucket["pred_abnormal"] += 1
        if gt_abn and pr_abn:
            bucket["tp"] += 1
        elif gt_abn:
            bucket["fn"] += 1
        elif pr_abn:
            bucket["fp"] += 1

        reasons: List[str] = []
        iou = None
        if pred.get("error"):
            errors += 1
            reasons.append("预测失败：%s" % pred["error"])
        elif gt_abn and not pr_abn:
            reasons.append("漏报（GT=%s）" % kind)
        elif not gt_abn and pr_abn:
            reasons.append("误报（预测 kind=%s）" % pred.get("kind", "?"))

        gt_boxes = rec.get("evidence") or []
        pred_boxes = pred.get("evidence") or []
        if gt_abn and gt_boxes:
            iou = max_iou(pred_boxes, gt_boxes) if pred_boxes else 0.0
            ious.append(iou)
            if not pred.get("error") and pr_abn and iou < TARGET_IOU:
                if pred_boxes:
                    reasons.append("证据框 IoU=%.2f < %.2f" % (iou, TARGET_IOU))
                else:
                    reasons.append("缺少证据框（IoU=0）")

        if reasons:
            failures.append({
                "file": rec["file"], "preset": rec["preset"], "kind": kind,
                "gt_abnormal": gt_abn, "pred_abnormal": pr_abn,
                "pred_kind": pred.get("kind", ""), "iou": iou,
                "reasons": reasons,
            })

    gt_abn_total = counts["tp"] + counts["fn"]
    gt_norm_total = counts["fp"] + counts["tn"]
    recall = _rate(counts["tp"], gt_abn_total)
    fpr = _rate(counts["fp"], gt_norm_total)
    evidence_iou = sum(ious) / len(ious) if ious else 0.0
    ordered_kinds = [k for k in KINDS if k in per_kind] + sorted(
        k for k in per_kind if k not in KINDS)

    targets = {
        "recall": {"value": round(recall, 4), "target": TARGET_RECALL,
                   "ok": gt_abn_total > 0 and recall >= TARGET_RECALL},
        "fpr": {"value": round(fpr, 4), "target": TARGET_FPR,
                "ok": gt_norm_total > 0 and fpr <= TARGET_FPR},
        "evidence_iou": {"value": round(evidence_iou, 4), "target": TARGET_IOU,
                         "ok": bool(ious) and evidence_iou >= TARGET_IOU},
    }
    return {
        "meta": {
            "samples": len(sorted_records),
            "abnormal": gt_abn_total, "normal": gt_norm_total,
            "evidence_samples": len(ious), "errors": errors,
        },
        "counts": counts,
        "recall": round(recall, 4),
        "fpr": round(fpr, 4),
        "evidence_iou": round(evidence_iou, 4),
        "evidence_samples": len(ious),
        "per_kind": {k: per_kind[k] for k in ordered_kinds},
        "errors": errors,
        "failures": failures,
        "targets": targets,
        "meets_targets": all(t["ok"] for t in targets.values()),
    }


def _pct(num: int, den: int) -> str:
    if not den:
        return "—"
    return "%.1f%%（%d/%d）" % (100.0 * num / den, num, den)


def render_report(result: Dict[str, Any], name: str = "测试集",
                  generated_at: Optional[str] = None) -> str:
    meta = result["meta"]
    counts = result["counts"]
    targets = result["targets"]
    stamp = generated_at or datetime.now().strftime("%Y-%m-%d %H:%M")
    lines: List[str] = []
    lines.append("# 小满数据集评测报告：%s" % name)
    lines.append("")
    lines.append("- 生成时间：%s" % stamp)
    lines.append("- 测试集：%d 张（异常 %d / 正常 %d）；其中带证据框的异常样本 %d 张"
                 % (meta["samples"], meta["abnormal"], meta["normal"],
                    meta["evidence_samples"]))
    lines.append("- 评测口径：固定测试集由 `train.dataset split --seed 固定` 预先切分并冻结；"
                 "异常判定看 recall 与 FPR，证据框为像素 xyxy，取与 GT 的最大 IoU，"
                 "阈值 %.2f；证据框只统计 GT 带框的异常样本" % TARGET_IOU)
    lines.append("- 预测失败（error 非空）：%d 条" % result["errors"])
    lines.append("")
    lines.append("## 指标总览")
    lines.append("")
    lines.append("| 指标 | 实测 | 目标 | 达标 |")
    lines.append("| --- | --- | --- | --- |")
    r = targets["recall"]
    f = targets["fpr"]
    i = targets["evidence_iou"]
    lines.append("| 异常召回率 recall | %s | ≥ %.2f | %s |"
                 % (_pct(counts["tp"], counts["tp"] + counts["fn"]), r["target"],
                    "是" if r["ok"] else "否"))
    lines.append("| 正常误报率 FPR | %s | ≤ %.2f | %s |"
                 % (_pct(counts["fp"], counts["fp"] + counts["tn"]), f["target"],
                    "是" if f["ok"] else "否"))
    iou_txt = ("%.4f（%d 个样本）" % (i["value"], result["evidence_samples"])
               if result["evidence_samples"] else "—（0 个样本）")
    lines.append("| 证据框平均 IoU | %s | ≥ %.2f | %s |"
                 % (iou_txt, i["target"], "是" if i["ok"] else "否"))
    lines.append("")
    if result["meets_targets"]:
        lines.append("**结论：全部达标。**")
    else:
        missed = []
        if not r["ok"]:
            missed.append("recall")
        if not f["ok"]:
            missed.append("FPR")
        if not i["ok"]:
            missed.append("证据框 IoU")
        lines.append("**结论：未达标**（未达标项：%s）" % "、".join(missed))
    lines.append("")
    lines.append("## 混淆计数")
    lines.append("")
    lines.append("| GT \\ 预测 | 判异常 | 判正常 |")
    lines.append("| --- | --- | --- |")
    lines.append("| 异常 | %d（TP） | %d（FN） |" % (counts["tp"], counts["fn"]))
    lines.append("| 正常 | %d（FP） | %d（TN） |" % (counts["fp"], counts["tn"]))
    lines.append("")
    lines.append("## 分类别")
    lines.append("")
    lines.append("| 类别 | 总数 | GT异常 | GT正常 | 预测异常 | TP | FN | FP | 召回率 | 误报率 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for kind, b in result["per_kind"].items():
        recall_txt = _pct(b["tp"], b["gt_abnormal"]) if b["gt_abnormal"] else "—"
        fpr_txt = _pct(b["fp"], b["gt_normal"]) if b["gt_normal"] else "—"
        lines.append("| %s | %d | %d | %d | %d | %d | %d | %d | %s | %s |"
                     % (kind, b["total"], b["gt_abnormal"], b["gt_normal"],
                        b["pred_abnormal"], b["tp"], b["fn"], b["fp"],
                        recall_txt, fpr_txt))
    lines.append("")
    lines.append("## 失败样例")
    lines.append("")
    failures = result["failures"]
    if not failures:
        lines.append("无。")
    else:
        lines.append("共 %d 条。" % len(failures))
        lines.append("")
        lines.append("| 文件 | GT | 预测 | 原因 |")
        lines.append("| --- | --- | --- | --- |")
        shown = failures[:50]
        for item in shown:
            gt_txt = ("异常/%s" % item["kind"]) if item["gt_abnormal"] else "正常"
            pr_txt = ("异常/%s" % item.get("pred_kind", "")) if item["pred_abnormal"] else "正常"
            lines.append("| %s | %s | %s | %s |"
                         % (item["file"], gt_txt, pr_txt, "；".join(item["reasons"])))
        if len(failures) > len(shown):
            lines.append("")
            lines.append("仅列前 %d 条，其余 %d 条见 `--json` 导出。"
                         % (len(shown), len(failures) - len(shown)))
    lines.append("")
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    from agent.console import utf8_stdio

    utf8_stdio()
    parser = argparse.ArgumentParser(prog="python -m train.evaluate",
                                     description="评测测试集预测：recall / FPR / 证据框 IoU")
    parser.add_argument("--annotations", required=True, help="冻结的测试集标注 JSONL")
    parser.add_argument("--predictions", required=True, help="预测 JSONL（train.predict 输出）")
    parser.add_argument("--report", help="写出 Markdown 评测报告")
    parser.add_argument("--name", default="测试集")
    parser.add_argument("--json", dest="json_out", help="写出机器可读 JSON 结果")
    parser.add_argument("--strict", action="store_true", help="有指标未达标时返回非 0")
    args = parser.parse_args(argv)
    try:
        from .dataset import load_annotations

        records = load_annotations(args.annotations)
        predictions = load_predictions(args.predictions)
        result = evaluate(records, predictions)
    except ValueError as e:
        print("错误：%s" % e, file=sys.stderr)
        return 1

    result["name"] = args.name
    report = render_report(result, name=args.name)
    if args.report:
        rp = Path(args.report)
        rp.parent.mkdir(parents=True, exist_ok=True)
        with rp.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(report)
    if args.json_out:
        jp = Path(args.json_out)
        jp.parent.mkdir(parents=True, exist_ok=True)
        with jp.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    meta = result["meta"]
    print("%s：%d 张（异常 %d / 正常 %d）｜recall=%.4f（目标≥%.2f）｜FPR=%.4f（目标≤%.2f）"
          "｜证据 IoU=%.4f（目标≥%.2f，%d 个样本）｜%s"
          % (args.name, meta["samples"], meta["abnormal"], meta["normal"],
             result["recall"], TARGET_RECALL, result["fpr"], TARGET_FPR,
             result["evidence_iou"], TARGET_IOU, result["evidence_samples"],
             "全部达标" if result["meets_targets"] else "未达标"))
    if args.report:
        print("报告 → %s" % args.report)
    if args.json_out:
        print("JSON → %s" % args.json_out)
    if args.strict and not result["meets_targets"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
