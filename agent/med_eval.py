"""药盒 OCR 防误服批量评测：按清单跑多药盒/多条件/多次试跑，输出可审计准确率。

清单 JSON 示例（image 相对清单目录或绝对路径；repeat 可选，默认 1）：

    {
      "name": "药盒 OCR 20 次评测",
      "cases": [
        {"id": "buprofen-normal", "image": "labels/buprofen_normal.jpg",
         "expected": "布洛芬", "dose": "0.3g", "expect_verdict": "match",
         "box": "布洛芬", "condition": "normal", "repeat": 5},
        {"id": "vitc-normal", "image": "labels/vitc_normal.jpg",
         "expected": "布洛芬", "dose": "0.3g", "expect_verdict": "mismatch",
         "box": "维生素C", "condition": "normal", "repeat": 5}
      ]
    }

用法：
    python -m agent.med_eval --manifest .tmp/med_eval/manifest.json --report .tmp/med_eval/report.json
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .cloud import LLMCloud
from .config import Config
from .console import utf8_stdio
from .llm import build_client
from .med import (MED_OCR_FIELDS, VERDICT_MATCH, VERDICT_MISMATCH, VERDICT_UNCERTAIN,
                  normalize_rule, verify_medication)
from .privacy import redact_fields

VERDICTS = (VERDICT_MATCH, VERDICT_MISMATCH, VERDICT_UNCERTAIN)


def _split_list(raw: Any) -> List[str]:
    if isinstance(raw, str):
        raw = raw.replace("，", ",").replace("/", ",").split(",")
    return [str(x).strip() for x in (raw or []) if str(x).strip()]


def load_manifest(path: Path) -> Dict[str, Any]:
    """读取并校验评测清单，展开 repeat 为逐次 trial。"""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as e:
        raise ValueError("读不到评测清单: %s" % e) from e
    except json.JSONDecodeError as e:
        raise ValueError("评测清单不是合法 JSON: %s" % e) from e
    if not isinstance(raw, dict):
        raise ValueError("评测清单顶层应为 object")
    items = raw.get("cases")
    if not isinstance(items, list) or not items:
        raise ValueError("评测清单缺少非空 cases 数组")
    base = Path(path).resolve().parent
    seen = set()
    cases: List[Dict[str, Any]] = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError("cases[%d] 应为 object" % idx)
        cid = str(item.get("id") or "").strip()
        if not cid:
            raise ValueError("cases[%d] 缺少 id" % idx)
        if cid in seen:
            raise ValueError("case id 重复: %s" % cid)
        seen.add(cid)
        image_raw = str(item.get("image") or "").strip()
        if not image_raw:
            raise ValueError("case %s 缺少 image" % cid)
        image = Path(image_raw)
        if not image.is_absolute():
            image = (base / image).resolve()
        if not image.is_file():
            raise ValueError("case %s 的图片不存在: %s" % (cid, image))
        expected = str(item.get("expected") or "").strip()
        if not expected:
            raise ValueError("case %s 缺少 expected 药品名" % cid)
        expect_verdict = str(item.get("expect_verdict") or "").strip()
        if expect_verdict not in VERDICTS:
            raise ValueError("case %s 的 expect_verdict 必须是 match/mismatch/uncertain" % cid)
        try:
            repeat = int(item.get("repeat", 1))
        except (TypeError, ValueError) as e:
            raise ValueError("case %s 的 repeat 必须是正整数" % cid) from e
        if repeat < 1 or repeat > 50:
            raise ValueError("case %s 的 repeat 需在 1–50 内" % cid)
        rule = normalize_rule({
            "name": expected,
            "aliases": _split_list(item.get("aliases")),
            "dose": str(item.get("dose") or "").strip(),
            "dose_aliases": _split_list(item.get("dose_aliases")),
        })
        meta = {k: item[k] for k in ("box", "condition", "light", "angle", "note")
                if item.get(k) not in (None, "")}
        for trial in range(1, repeat + 1):
            cases.append({
                "case_id": cid,
                "trial": trial,
                "trial_id": cid if repeat == 1 else "%s#%d" % (cid, trial),
                "image": str(image),
                "image_ref": image_raw,
                "rule": rule,
                "expect_verdict": expect_verdict,
                **meta,
            })
    return {"name": str(raw.get("name") or Path(path).stem),
            "source": str(Path(path)),
            "cases": cases}


def ocr_medicine(cloud: Any, frame: Dict[str, Any]) -> Dict[str, Any]:
    """与 med_demo 相同的 OCR 读取口径：异常不抛出，记为 error 并返回空字段。"""
    try:
        try:
            raw = cloud.ocr_extract(frame, MED_OCR_FIELDS, doc_type="medicine")
        except TypeError:
            raw = cloud.ocr_extract(frame, MED_OCR_FIELDS)
        if not isinstance(raw, dict):
            raise RuntimeError("OCR 返回格式异常")
        fields = redact_fields({str(k): str(v) for k, v in (raw.get("fields") or {}).items()})
        return {"fields": fields, "error": "", "backend": str(raw.get("backend", ""))}
    except Exception as e:
        return {"fields": {}, "error": "%s: %s" % (type(e).__name__, e), "backend": ""}


def _group_stats(rows: List[Dict[str, Any]], key: str) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        name = str(row.get(key) or "未标注")
        bucket = out.setdefault(name, {"total": 0, "ok": 0})
        bucket["total"] += 1
        if row["correct"]:
            bucket["ok"] += 1
    for bucket in out.values():
        bucket["accuracy"] = round(bucket["ok"] / bucket["total"], 4)
    return out


def evaluate(manifest: Dict[str, Any], cloud: Any,
             clock: Callable[[], float] = time.perf_counter) -> Dict[str, Any]:
    """逐次调用 OCR + 规则核验并统计；单次失败只记入该次结果，不中断整批评测。"""
    rows: List[Dict[str, Any]] = []
    for case in manifest["cases"]:
        started = clock()
        ocr = ocr_medicine(cloud, {"id": case["trial_id"], "path": case["image"]})
        verification = verify_medication(ocr["fields"], case["rule"])
        latency = round(max(0.0, clock() - started), 3)
        verdict = verification["verdict"]
        correct = verdict == case["expect_verdict"] and not ocr["error"]
        row = {
            "id": case["trial_id"],
            "case_id": case["case_id"],
            "trial": case["trial"],
            "image": case["image_ref"],
            "expected": verification["expected"],
            "expect_verdict": case["expect_verdict"],
            "observed_name": verification["observed_name"],
            "observed_dose": verification["observed_dose"],
            "verdict": verdict,
            "correct": bool(correct),
            "reasons": list(verification["reasons"]),
            "fields": ocr["fields"],
            "ocr_error": ocr["error"],
            "latency_s": latency,
        }
        for key in ("box", "condition", "light", "angle", "note"):
            if key in case:
                row[key] = case[key]
        rows.append(row)

    total = len(rows)
    ok = sum(1 for r in rows if r["correct"])
    errors = sum(1 for r in rows if r["ocr_error"])
    summary = {
        "total": total,
        "ok": ok,
        "failed": total - ok,
        "accuracy": round(ok / total, 4) if total else 0.0,
        "ocr_errors": errors,
        "mean_latency_s": round(sum(r["latency_s"] for r in rows) / total, 3) if total else 0.0,
        "by_expect_verdict": _group_stats(rows, "expect_verdict"),
        "by_condition": _group_stats(rows, "condition"),
        "by_box": _group_stats(rows, "box"),
    }
    return {
        "name": manifest.get("name", ""),
        "source": manifest.get("source", ""),
        "generated_at": datetime.now().replace(microsecond=0).isoformat(),
        "summary": summary,
        "results": rows,
    }


def format_summary(report: Dict[str, Any]) -> str:
    s = report["summary"]
    lines = [
        "评测：%s" % (report.get("name") or "未命名"),
        "总计 %d 次：正确 %d / 失败 %d，准确率 %.2f%%，OCR 错误 %d，平均耗时 %.2fs"
        % (s["total"], s["ok"], s["failed"], s["accuracy"] * 100.0,
           s["ocr_errors"], s["mean_latency_s"]),
    ]
    for label, key in (("期望结论", "by_expect_verdict"), ("条件", "by_condition"),
                       ("药盒", "by_box")):
        groups = s.get(key) or {}
        if groups:
            lines.append("%s：" % label + "，".join(
                "%s %d/%d（%.0f%%）" % (name, g["ok"], g["total"], g["accuracy"] * 100.0)
                for name, g in groups.items()))
    failed = [r for r in report["results"] if not r["correct"]]
    if failed:
        lines.append("失败样例：")
        for r in failed[:10]:
            lines.append("  - %s 期望=%s 实际=%s 识别药名=%s%s" % (
                r["id"], r["expect_verdict"], r["verdict"],
                r["observed_name"] or "（空）",
                (" OCR错误=" + r["ocr_error"]) if r["ocr_error"] else ""))
    return "\n".join(lines)


def main(argv=None) -> int:
    utf8_stdio()
    p = argparse.ArgumentParser(description="药盒 OCR 防误服批量评测")
    p.add_argument("--manifest", required=True, help="评测清单 JSON 路径")
    p.add_argument("--report", default="", help="结果报告 JSON 路径（缺省写到清单同目录）")
    p.add_argument("--config", default="", help="可选：Agent 配置文件路径")
    p.add_argument("--min-accuracy", type=float, default=None,
                   help="可选：低于该准确率（0-1）返回非零退出码")
    args = p.parse_args(argv)

    try:
        manifest = load_manifest(Path(args.manifest))
    except ValueError as e:
        print("清单错误：%s" % e, file=sys.stderr)
        return 2

    cfg = Config.load(Path(args.config) if args.config else None)
    if cfg.llm.backend != "openai_compat":
        print("未配置真实模型后端（config.json 的 llm.backend 应为 openai_compat）", file=sys.stderr)
        return 2
    try:
        client = build_client(cfg.llm)
    except Exception as e:
        print("模型客户端初始化失败：%s: %s" % (type(e).__name__, e), file=sys.stderr)
        return 2
    cloud = LLMCloud(client, cfg.llm.vision_model, cfg.llm.ocr_model, cfg.llm.tts_model)

    report = evaluate(manifest, cloud)
    print(format_summary(report))
    if args.report:
        out_path = Path(args.report)
    else:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        out_path = Path(args.manifest).resolve().with_name("med-eval-%s.json" % stamp)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("报告：%s" % out_path)
    print(json.dumps(report["summary"], ensure_ascii=False))
    if args.min_accuracy is not None and report["summary"]["accuracy"] < args.min_accuracy:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
