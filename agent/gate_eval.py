"""端侧门控 vs 全量上云：按时间窗采样 GET /gate/stats，折算帧数/事件包与节省比例。

用法（板端 harness 带 --with-gate 启动）：
    python -m agent.gate_eval --endpoint http://<板IP>:8080 --seconds 30 --report .tmp/gate_eval/report.json
    python -m agent.gate_eval --endpoint http://<板IP>:8080 --seconds 0   # 只看累计快照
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
from typing import Any, Callable, Dict, Optional

from .console import utf8_stdio


class GateStatsError(ValueError):
    """读取或计算门控统计失败。"""


def _get_json(url: str, timeout: float = 5.0) -> Any:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8")
    try:
        return json.loads(body)
    except json.JSONDecodeError as e:
        raise GateStatsError("门控统计返回不是合法 JSON: %s" % e) from e


def fetch_stats(endpoint: str, timeout: float = 5.0,
                opener: Optional[Callable[..., Any]] = None) -> Dict[str, Any]:
    url = endpoint.rstrip("/") + "/gate/stats"
    fn = opener or _get_json
    try:
        raw = fn(url, timeout)
    except GateStatsError:
        raise
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise GateStatsError("请求 %s 失败: %s" % (url, e)) from e
    if not isinstance(raw, dict):
        raise GateStatsError("门控统计返回应为 JSON 对象")
    if raw.get("ok") is False:
        raise GateStatsError("板端返回失败: %s" % raw.get("error", raw))
    return raw


def _require_enabled(stats: Dict[str, Any]) -> None:
    if stats.get("enabled") is False:
        raise GateStatsError("门控未启动（启动 harness 时加 --with-gate）")
    if stats.get("enabled") is not True:
        raise GateStatsError("板端响应缺少 enabled 字段，无法确认门控状态")


def _num(stats: Dict[str, Any], key: str) -> float:
    value = stats.get(key, 0)
    try:
        return float(value or 0)
    except (TypeError, ValueError) as e:
        raise GateStatsError("字段 %s 不是数字: %r" % (key, value)) from e


def _route_hits(stats: Dict[str, Any]) -> Dict[str, float]:
    raw = stats.get("route_hits") or {}
    if not isinstance(raw, dict):
        raise GateStatsError("route_hits 应为对象")
    out: Dict[str, float] = {}
    for key in ("motion", "model", "sound", "imu"):
        out[key] = _num(raw, key)
    return out


def summarize(before: Dict[str, Any], after: Dict[str, Any], wall_s: float = 0.0) -> Dict[str, Any]:
    """由前后两次 /gate/stats 快照计算窗口增量与折算指标。"""
    _require_enabled(before)
    _require_enabled(after)
    keys = ("frames_checked", "passed", "blocked", "triggered", "uploads", "false_alarms",
            "elapsed_s")
    b = {k: _num(before, k) for k in keys}
    a = {k: _num(after, k) for k in keys}
    for k in keys:
        if a[k] < b[k]:
            raise GateStatsError("计数 %s 回退（%s → %s），门控可能已重启" % (k, b[k], a[k]))
    bh = _route_hits(before)
    ah = _route_hits(after)
    for k in bh:
        if ah[k] < bh[k]:
            raise GateStatsError("route_hits.%s 回退，门控可能已重启" % k)

    frames = int(round(a["frames_checked"] - b["frames_checked"]))
    passed = int(round(a["passed"] - b["passed"]))
    blocked_delta = a["blocked"] - b["blocked"]
    blocked = int(round(frames - passed)) if frames >= 0 else 0
    if blocked_delta >= 0 and int(round(blocked_delta)) != blocked:
        # blocked 在板端由 frames_checked-passed 派生；不一致时以帧增量重算
        blocked = int(round(blocked_delta))
    triggered = int(round(a["triggered"] - b["triggered"]))
    uploads = int(round(a["uploads"] - b["uploads"]))
    false_alarms = int(round(a["false_alarms"] - b["false_alarms"]))
    elapsed_delta = round(a["elapsed_s"] - b["elapsed_s"], 3)
    route_delta = {k: int(round(ah[k] - bh[k])) for k in bh}

    interval = None
    if frames > 0 and elapsed_delta > 0:
        interval = round(elapsed_delta / frames, 3)
    elif frames > 0 and wall_s > 0:
        interval = round(wall_s / frames, 3)

    def rate(n: int) -> float:
        return round(n / frames, 4) if frames > 0 else 0.0

    # 口径：全量上云=每检查一帧就交给云端理解一次；门控=每次触发产生一个事件包（uploads）。
    saving_rate = round(max(0.0, 1.0 - uploads / frames), 4) if frames > 0 else 0.0
    return {
        "frames_checked": frames,
        "passed": passed,
        "blocked": blocked,
        "triggered": triggered,
        "uploads": uploads,
        "false_alarms": false_alarms,
        "route_hits": route_delta,
        "pass_rate": rate(passed),
        "block_rate": rate(blocked),
        "event_rate": rate(uploads),
        "frames_per_event": round(frames / uploads, 1) if uploads > 0 else None,
        "full_cloud_calls": frames,
        "gate_event_packages": uploads,
        "frame_saving_rate": saving_rate,
        "window_wall_s": round(max(0.0, wall_s), 3),
        "gate_elapsed_s": elapsed_delta,
        "est_interval_s": interval,
        "threshold": after.get("threshold"),
        "base_threshold": after.get("base_threshold"),
        "upload_url_configured": bool(after.get("upload_url_configured")),
        "last": after.get("last") or {},
    }


def collect(endpoint: str, seconds: float = 30.0, interval: float = 1.0,
            timeout: float = 5.0,
            fetch: Optional[Callable[[str], Dict[str, Any]]] = None,
            sleep: Callable[[float], None] = time.sleep,
            clock: Callable[[], float] = time.monotonic) -> Dict[str, Any]:
    """采样一个时间窗（seconds<=0 为读取累计快照），返回可落盘报告。"""
    fetch = fetch or (lambda ep: fetch_stats(ep, timeout=timeout))
    started_at = datetime.now().replace(microsecond=0).isoformat()
    first = fetch(endpoint)
    _require_enabled(first)
    t0 = clock()
    if seconds > 0:
        if first.get("running") is False:
            raise GateStatsError("门控循环未在运行（running=false）")
        before = first
        step = max(0.05, min(float(interval), float(seconds)))
        remaining = float(seconds)
        while remaining > 0:
            sleep(min(step, remaining))
            remaining -= step
        after = fetch(endpoint)
        wall_s = clock() - t0
        mode = "window"
    else:
        before = {
            "enabled": True, "running": first.get("running"),
            "frames_checked": 0, "passed": 0, "blocked": 0,
            "triggered": 0, "uploads": 0, "false_alarms": 0, "elapsed_s": 0,
            "route_hits": {"motion": 0, "model": 0, "sound": 0, "imu": 0},
        }
        after = first
        wall_s = 0.0
        mode = "cumulative"
    delta = summarize(before, after, wall_s)
    return {
        "endpoint": endpoint.rstrip("/"),
        "mode": mode,
        "generated_at": started_at,
        "finished_at": datetime.now().replace(microsecond=0).isoformat(),
        "summary": delta,
        "before": {k: before.get(k) for k in (
            "frames_checked", "passed", "blocked", "triggered", "uploads",
            "false_alarms", "elapsed_s", "running", "enabled")},
        "after": {k: after.get(k) for k in (
            "frames_checked", "passed", "blocked", "triggered", "uploads",
            "false_alarms", "elapsed_s", "running", "enabled")},
        "note": "全量上云口径为每检查一帧一次视觉调用；门控口径为触发事件包数（uploads，可能打包多帧）；未配置 upload_url 时事件包只写板端 spool。",
    }


def format_summary(report: Dict[str, Any]) -> str:
    s = report["summary"]
    mode = "累计快照" if report.get("mode") == "cumulative" else "窗口 %.1fs" % s["window_wall_s"]
    lines = [
        "端侧门控 vs 全量上云（%s）：%s" % (mode, report.get("endpoint", "")),
        "检查帧数：%d（用 %.2fs，估计间隔 %s s/帧）"
        % (s["frames_checked"], s["gate_elapsed_s"],
           "%.2f" % s["est_interval_s"] if s["est_interval_s"] is not None else "-"),
        "通过 ready：%d（%.1f%%）；拦截：%d（%.1f%%）"
        % (s["passed"], s["pass_rate"] * 100.0, s["blocked"], s["block_rate"] * 100.0),
        "触发事件包：%d；误报：%d；分路命中：%s"
        % (s["uploads"], s["false_alarms"],
           "，".join("%s=%d" % (k, v) for k, v in s["route_hits"].items())),
    ]
    if s["frames_checked"] > 0:
        lines.append(
            "若每帧都上云：%d 次视觉调用；门控实际：%d 个事件包；帧→事件包节省 %.1f%%%s"
            % (s["full_cloud_calls"], s["gate_event_packages"],
               s["frame_saving_rate"] * 100.0,
               "（平均 %.1f 帧/事件包）" % s["frames_per_event"]
               if s["frames_per_event"] is not None else ""))
    if not s["upload_url_configured"]:
        lines.append("提示：upload_url 未配置，触发事件包当前只写板端 spool，不会 HTTP 上传。")
    if s["false_alarms"]:
        lines.append("提示：窗口内出现 %d 次误报计数，阈值当前为 %s。"
                     % (s["false_alarms"], s["threshold"]))
    return "\n".join(lines)


def main(argv=None) -> int:
    utf8_stdio()
    p = argparse.ArgumentParser(description="端侧门控 vs 全量上云调用量采样")
    p.add_argument("--endpoint", default=os.environ.get("XIAOMAN_DEVICE_ENDPOINT",
                                                       "http://127.0.0.1:8080"),
                   help="板端 harness 地址（默认取 XIAOMAN_DEVICE_ENDPOINT 或 127.0.0.1:8080）")
    p.add_argument("--seconds", type=float, default=30.0,
                   help="采样窗口秒数；0 表示读取累计快照（默认 30）")
    p.add_argument("--interval", type=float, default=1.0, help="窗口内轮询间隔秒数（默认 1）")
    p.add_argument("--timeout", type=float, default=5.0, help="单次 HTTP 超时秒数（默认 5）")
    p.add_argument("--report", default="", help="可选：报告 JSON 落盘路径")
    args = p.parse_args(argv)

    try:
        report = collect(args.endpoint, seconds=args.seconds, interval=args.interval,
                         timeout=args.timeout)
    except GateStatsError as e:
        print("门控采样失败：%s" % e, file=sys.stderr)
        return 2
    print(format_summary(report))
    if args.report:
        out_path = Path(args.report)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print("报告：%s" % out_path)
    s = report["summary"]
    print(json.dumps({
        "frames_checked": s["frames_checked"],
        "passed": s["passed"],
        "blocked": s["blocked"],
        "uploads": s["uploads"],
        "full_cloud_calls": s["full_cloud_calls"],
        "gate_event_packages": s["gate_event_packages"],
        "frame_saving_rate": s["frame_saving_rate"],
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
