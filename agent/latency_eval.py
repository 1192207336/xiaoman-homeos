"""实板+云端链路分段耗时实测：/health、取帧下载、端侧门控速率、真实视觉复核。

用法：
    python -m agent.latency_eval --endpoint http://<板IP>:8080 --config config.json --vision \
        --report .tmp/latency_eval/report.json

只测各段墙钟耗时并把原始样本与汇总落盘；不把计划书里的目标值当实测。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .cli import Runtime
from .config import Config
from .console import utf8_stdio
from .gate_eval import GateStatsError, collect as collect_gate
from .tools.registry import ToolContext, ToolError

QUESTION = "画面里有没有需要处理的异常？"
NOTES = [
    "capture 含板端取帧与关键帧下载到 PC 的耗时；vision 为真实模型 vision.judge 调用（可能触发四角裁剪复核）。",
    "gate 为 /gate/stats 窗口采样折算的检查速率，受 config.json 的 interval_s 与门控计算耗时共同决定。",
    "未测模型规划、屏幕显示与播报耗时；不把计划书目标值当实测，也不把本报告折算成完整告警端到端延迟。",
]


class LatencyError(ValueError):
    """耗时实测无法进行（配置或板端状态不满足）。"""


def summarize(samples: List[float]) -> Dict[str, Any]:
    vals = [round(float(x), 3) for x in samples]
    if not vals:
        return {"n": 0, "mean_s": None, "min_s": None, "max_s": None, "samples_s": []}
    return {
        "n": len(vals),
        "mean_s": round(sum(vals) / len(vals), 3),
        "min_s": min(vals),
        "max_s": max(vals),
        "samples_s": vals,
    }


def _health_once(endpoint: str, timeout: float) -> Dict[str, Any]:
    url = endpoint.rstrip("/") + "/health"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise LatencyError("请求 %s 失败: %s" % (url, e)) from e
    try:
        data = json.loads(body)
    except json.JSONDecodeError as e:
        raise LatencyError("健康检查返回不是合法 JSON: %s" % e) from e
    if not isinstance(data, dict) or data.get("ok") is not True:
        raise LatencyError("板端健康检查未通过: %r" % (data,))
    return data


def _gate_stage(endpoint: str, seconds: float, timeout: float) -> Dict[str, Any]:
    try:
        report = collect_gate(endpoint, seconds=seconds, timeout=timeout)
    except GateStatsError as e:
        return {"error": str(e)}
    s = report["summary"]
    elapsed = s.get("gate_elapsed_s") or 0.0
    frames = s.get("frames_checked") or 0
    rate = round(frames / elapsed, 3) if elapsed > 0 and frames > 0 else None
    return {
        "window_s": s.get("window_wall_s"),
        "gate_elapsed_s": elapsed,
        "frames_checked": frames,
        "checks_per_s": rate,
        "passed": s.get("passed"),
        "blocked": s.get("blocked"),
        "triggered": s.get("triggered"),
        "uploads": s.get("uploads"),
        "route_hits": s.get("route_hits"),
        "upload_url_configured": s.get("upload_url_configured"),
        "last": s.get("last"),
    }


def _vision_info(res: Dict[str, Any]) -> Dict[str, Any]:
    evidence = [ev for ev in (res.get("evidence") or [])
                if isinstance(ev, dict) and len(ev.get("bbox") or []) == 4]
    recheck = res.get("recheck")
    return {
        "conclusion": str(res.get("conclusion", ""))[:120],
        "abnormal": bool(res.get("abnormal")),
        "inconclusive": bool(res.get("inconclusive")),
        "confidence": res.get("confidence"),
        "evidence_bbox_count": len(evidence),
        "has_bbox": bool(evidence),
        "recheck": recheck if isinstance(recheck, dict) else None,
        "backend": str(res.get("backend", "")),
    }


def collect(cfg: Any, endpoint: str, question: str = QUESTION, preset: str = "home",
            capture_repeats: int = 3, vision_repeats: int = 1,
            enable_vision: bool = False, gate_seconds: float = 5.0,
            health_repeats: int = 3, timeout: float = 10.0,
            runtime_factory: Optional[Callable[[Any], Any]] = None,
            health_fn: Optional[Callable[[str, float], Any]] = None,
            gate_fn: Optional[Callable[[str, float, float], Dict[str, Any]]] = None,
            clock: Callable[[], float] = time.perf_counter) -> Dict[str, Any]:
    """采集各段耗时并返回可落盘报告；不修改业务数据（帧只落在 cfg 的 frames 目录）。"""
    endpoint = endpoint.rstrip("/")
    if not endpoint:
        raise LatencyError("缺少 endpoint")
    capture_repeats = int(capture_repeats)
    vision_repeats = int(vision_repeats)
    if capture_repeats < 0 or vision_repeats < 0 or health_repeats < 0:
        raise LatencyError("重复次数不能为负")
    if enable_vision and capture_repeats < 1:
        raise LatencyError("启用视觉复核至少需要 1 次取帧（--captures >= 1）")
    if enable_vision and getattr(cfg.llm, "backend", "") != "openai_compat":
        raise LatencyError("启用视觉实测需要真实模型后端（llm.backend=openai_compat）")

    started_at = datetime.now().replace(microsecond=0).isoformat()
    health_call = health_fn or _health_once
    gate_call = gate_fn or _gate_stage
    report: Dict[str, Any] = {
        "endpoint": endpoint,
        "generated_at": started_at,
        "preset": preset,
        "question": question,
        "device_backend": getattr(cfg.device, "backend", ""),
        "llm_backend": getattr(cfg.llm, "backend", ""),
        "health": {"latency": summarize([])},
        "capture": {"latency": summarize([]), "frames": 0},
        "gate": {"skipped": True},
        "vision": {"skipped": True},
        "notes": NOTES,
    }

    health_samples: List[float] = []
    for _ in range(int(health_repeats)):
        t0 = clock()
        info = health_call(endpoint, timeout)
        health_samples.append(clock() - t0)
        if isinstance(info, dict):
            report["health"]["hal"] = info.get("hal", "")
            report["health"]["preset"] = info.get("preset", "")
    report["health"]["latency"] = summarize(health_samples)

    if gate_seconds > 0:
        report["gate"] = gate_call(endpoint, float(gate_seconds), float(timeout))

    factory = runtime_factory or Runtime
    rt = factory(cfg)
    try:
        ctx = ToolContext(backend=rt.backend, cloud=getattr(rt, "cloud", None),
                          config=cfg, now=datetime.now)
        capture_samples: List[float] = []
        frames_seen = 0
        for _ in range(capture_repeats):
            t0 = clock()
            obs = rt.registry.call("camera.capture", {"preset": preset, "burst": 1}, ctx)
            capture_samples.append(clock() - t0)
            frames = (obs or {}).get("frames") or []
            if not frames:
                raise LatencyError("camera.capture 未返回帧")
            frames_seen = len(frames)
        report["capture"] = {"latency": summarize(capture_samples), "frames": frames_seen}

        if enable_vision:
            runs: List[Dict[str, Any]] = []
            vision_samples: List[float] = []
            for _ in range(vision_repeats):
                t0 = clock()
                res = rt.registry.call("vision.judge",
                                       {"question": question, "evidence": True}, ctx)
                elapsed = clock() - t0
                vision_samples.append(elapsed)
                item = _vision_info(res or {})
                item["elapsed_s"] = round(elapsed, 3)
                runs.append(item)
            report["vision"] = {
                "latency": summarize(vision_samples),
                "model": getattr(cfg.llm, "vision_model", "") or getattr(cfg.llm, "model", ""),
                "runs": runs,
                "bbox_hits": sum(1 for r in runs if r["has_bbox"]),
                "recheck_hits": sum(1 for r in runs
                                    if (r.get("recheck") or {}).get("hit") is True),
                "recheck_triggered": sum(1 for r in runs
                                         if (r.get("recheck") or {}).get("triggered") is True),
            }
            cap_mean = report["capture"]["latency"]["mean_s"]
            vis_mean = report["vision"]["latency"]["mean_s"]
            if cap_mean is not None and vis_mean is not None:
                report["capture_plus_vision_s"] = round(cap_mean + vis_mean, 3)
    finally:
        close = getattr(rt, "close", None)
        if callable(close):
            close()
    report["finished_at"] = datetime.now().replace(microsecond=0).isoformat()
    return report


def format_summary(report: Dict[str, Any]) -> str:
    lines = ["实板+云端分段耗时：%s" % report.get("endpoint", "")]
    hs = report["health"]["latency"]
    if hs["n"]:
        lines.append("健康检查 /health：均值 %.3fs（%d 次，%s）"
                     % (hs["mean_s"], hs["n"], report["health"].get("hal") or "-"))
    cs = report["capture"]["latency"]
    if cs["n"]:
        lines.append("取帧 camera.capture（含下载到 PC）：均值 %.3fs（%d 次，区间 %.3f–%.3fs）"
                     % (cs["mean_s"], cs["n"], cs["min_s"], cs["max_s"]))
    gate = report.get("gate") or {}
    if gate.get("skipped"):
        pass
    elif gate.get("error"):
        lines.append("端侧门控采样：跳过（%s）" % gate["error"])
    else:
        rate = gate.get("checks_per_s")
        lines.append("端侧门控检查速率：%.2f 帧/秒（窗口 %.1fs 检查 %s 帧，触发 %s 次）"
                     % (rate if rate is not None else 0.0, gate.get("window_s") or 0.0,
                        gate.get("frames_checked"), gate.get("triggered")))
    vis = report.get("vision") or {}
    if vis.get("skipped"):
        lines.append("视觉复核：未启用（加 --vision 用真实模型实测）")
    else:
        vs = vis["latency"]
        lines.append("视觉复核 vision.judge（%s）：均值 %.3fs（%d 次，区间 %.3f–%.3fs），带 bbox %d/%d 次"
                     % (vis.get("model") or "-", vs["mean_s"], vs["n"], vs["min_s"], vs["max_s"],
                        vis.get("bbox_hits", 0), vs["n"]))
        if vis.get("recheck_triggered"):
            lines.append("其中触发四角裁剪复核 %d 次，命中 %d 次"
                         % (vis.get("recheck_triggered", 0), vis.get("recheck_hits", 0)))
        for idx, run in enumerate(vis.get("runs") or [], 1):
            lines.append("  #%d %.3fs abnormal=%s inconclusive=%s bbox=%d 结论：%s"
                         % (idx, run["elapsed_s"], run["abnormal"], run["inconclusive"],
                            run["evidence_bbox_count"], run["conclusion"] or "-"))
        if "capture_plus_vision_s" in report:
            lines.append("取帧+视觉复核合计（不含规划/屏幕/播报）：%.3fs"
                         % report["capture_plus_vision_s"])
    return "\n".join(lines)


def main(argv=None) -> int:
    utf8_stdio()
    p = argparse.ArgumentParser(description="实板+云端链路分段耗时实测")
    p.add_argument("--endpoint", default=os.environ.get("XIAOMAN_DEVICE_ENDPOINT", ""),
                   help="板端 harness 地址（默认取 XIAOMAN_DEVICE_ENDPOINT）")
    p.add_argument("--config", default="", help="可选：Agent 配置文件路径")
    p.add_argument("--data-dir", default="", help="可选：帧与数据的存放目录")
    p.add_argument("--preset", default="home", help="取帧机位（默认 home）")
    p.add_argument("--question", default=QUESTION, help="视觉复核问题")
    p.add_argument("--captures", type=int, default=3, help="取帧实测次数（默认 3）")
    p.add_argument("--gate-seconds", type=float, default=5.0,
                   help="端侧门控采样窗口秒数，0 跳过（默认 5）")
    p.add_argument("--vision", action="store_true", help="用真实视觉模型实测 vision.judge")
    p.add_argument("--vision-repeats", type=int, default=1, help="视觉复核实测次数（默认 1）")
    p.add_argument("--timeout", type=float, default=10.0, help="单次 HTTP 超时秒数（默认 10）")
    p.add_argument("--report", default="", help="可选：报告 JSON 落盘路径")
    args = p.parse_args(argv)

    cfg = Config.load(Path(args.config) if args.config else None)
    if args.endpoint:
        cfg.device.backend = "device"
        cfg.device.endpoint = args.endpoint
    if args.data_dir:
        cfg.data_dir = Path(args.data_dir)
    if cfg.device.backend != "device":
        print("未启用设备后端：请加 --endpoint，或设置 XIAOMAN_DEVICE_BACKEND=device / XIAOMAN_DEVICE_ENDPOINT",
              file=sys.stderr)
        return 2
    if args.vision and cfg.llm.backend != "openai_compat":
        print("未配置真实模型后端（config.json 的 llm.backend 应为 openai_compat），不能实测视觉复核",
              file=sys.stderr)
        return 2
    try:
        report = collect(cfg, cfg.device.endpoint, question=args.question, preset=args.preset,
                         capture_repeats=args.captures, vision_repeats=args.vision_repeats,
                         enable_vision=args.vision, gate_seconds=args.gate_seconds,
                         timeout=args.timeout)
    except (LatencyError, ToolError) as e:
        print("耗时实测失败：%s" % e, file=sys.stderr)
        return 2
    print(format_summary(report))
    if args.report:
        out_path = Path(args.report)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print("报告：%s" % out_path)
    print(json.dumps({
        "health_mean_s": report["health"]["latency"]["mean_s"],
        "capture_mean_s": report["capture"]["latency"]["mean_s"],
        "gate_checks_per_s": (report.get("gate") or {}).get("checks_per_s"),
        "vision_mean_s": (report.get("vision") or {}).get("latency", {}).get("mean_s"),
        "capture_plus_vision_s": report.get("capture_plus_vision_s"),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
