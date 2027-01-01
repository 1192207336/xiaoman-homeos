"""药盒 OCR 防误服闭环：取帧 → MiniCPM-OCR → 规则核验 → 红/绿结果卡 → 动态播报 → 触摸/IMU 确认 → SQLite。

用法（实板）：
    python -m agent.med_demo --endpoint http://192.168.137.222:8080 --expected 布洛芬 --dose 0.3g

拿错药盒时显示红卡并语音拦阻，不进入确认；拿对药盒后绿卡提示，
点屏幕左半「已服药」或轻敲板子（IMU）才写入用药记录。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from .cli import Runtime
from .config import Config
from .console import utf8_stdio
from .med import (MED_OCR_FIELDS, VERDICT_MATCH, VERDICT_MISMATCH, build_alert,
                  build_card, normalize_rule, spoken_text, verify_medication)
from .privacy import redact_fields
from .tools.registry import ToolContext

CONFIRM_BUTTON = "已服药"
LATER_BUTTON = "稍后提醒"


def _rotated_ocr_candidates(frame: Dict[str, Any]):
    """倾斜药盒整图容易退化成占位符：顺/逆时针转 25°/35° 再试，返回 (候选列表, 临时目录)。"""
    path = str(frame.get("path") or "")
    if not path or not Path(path).exists():
        return [], None
    try:
        from PIL import Image
    except Exception:
        return [], None
    tmp = tempfile.mkdtemp(prefix="xiaoman_ocr_rot_")
    try:
        with Image.open(path) as src:
            base = src.convert("RGB")
        out = []
        for angle in (25, 35, -25):
            p = Path(tmp) / ("rot_%s.jpg" % angle)
            base.rotate(angle, expand=True, fillcolor=(255, 255, 255)).save(
                p, format="JPEG", quality=92)
            cand = dict(frame)
            cand["path"] = str(p)
            out.append((cand, angle))
        return out, tmp
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        return [], None


def _ocr_medicine(cloud: Any, frame: Dict[str, Any]) -> Dict[str, Any]:
    variants, tmp_dir = _rotated_ocr_candidates(frame)
    last_error = ""
    try:
        for cand, angle in [(frame, 0)] + variants:
            try:
                try:
                    raw = cloud.ocr_extract(cand, MED_OCR_FIELDS, doc_type="medicine")
                except TypeError:
                    raw = cloud.ocr_extract(cand, MED_OCR_FIELDS)
                if not isinstance(raw, dict):
                    raise RuntimeError("OCR 返回格式异常")
                fields = redact_fields({str(k): str(v) for k, v in (raw.get("fields") or {}).items()})
                if not any(str(v).strip() for v in fields.values()):
                    last_error = last_error or "OCR 未识别到药名"
                    continue
                out = {
                    "fields": fields,
                    "redacted": True,
                    "backend": str(raw.get("backend", "")),
                    "doc_type": str(raw.get("doc_type", "medicine")),
                    "confidence": float(raw.get("confidence", 0.0) or 0.0),
                    "error": "",
                }
                if angle:
                    out["rotated_deg"] = angle
                return out
            except Exception as e:
                last_error = "%s: %s" % (type(e).__name__, e)
        # OCR 失败按 fail-safe 走 uncertain，不挡住红屏与播报
        return {"fields": {}, "redacted": True, "backend": "", "doc_type": "medicine",
                "confidence": 0.0, "error": last_error or "OCR 未识别到药名"}
    finally:
        if tmp_dir:
            shutil.rmtree(tmp_dir, ignore_errors=True)


def _announce(backend: Any, cloud: Any, text: str) -> Dict[str, Any]:
    """先试 VoxCPM2 在线合成 + 板端播 WAV，失败退回板端预录/tts_url。"""
    out: Dict[str, Any] = {"spoken": False, "muted": False, "text": text, "mode": "", "error": ""}
    wav = b""
    if (cloud is not None and hasattr(cloud, "tts_synthesize")
            and hasattr(backend, "speaker_play_wav")):
        try:
            wav = cloud.tts_synthesize(text) or b""
        except Exception as e:
            out["error"] = "tts: %s: %s" % (type(e).__name__, e)
    if wav:
        try:
            result = backend.speaker_play_wav(wav) or {}
            out.update({"spoken": True, "mode": str(result.get("mode") or "voxcpm2_online"),
                        "muted": bool(result.get("muted", False))})
            return out
        except Exception as e:
            out["error"] = "play_wav: %s: %s" % (type(e).__name__, e)
    try:
        result = backend.speaker_speak(text) or {}
        out.update({"spoken": True, "mode": str(result.get("mode") or "prerecorded"),
                    "muted": bool(result.get("muted", False))})
    except Exception as e:
        detail = "speaker_speak: %s: %s" % (type(e).__name__, e)
        out["error"] = (out["error"] + "; " + detail) if out["error"] else detail
    return out


def _show_card(backend: Any, card: Dict[str, Any]) -> Dict[str, Any]:
    obs = {"shown": False, "theme": card["theme"], "title": card["title"],
           "body": card["body"], "buttons": list(card.get("buttons") or []),
           "rendered": False}
    try:
        result = backend.screen_show(card["title"], card["body"], card.get("buttons") or [],
                                     theme=card["theme"]) or {}
        obs.update({"shown": True, "rendered": bool(result.get("rendered", False))})
    except Exception as e:
        obs["error"] = "%s: %s" % (type(e).__name__, e)
    return obs


def _push_alert(registry: Any, config: Any, backend: Any, cloud: Any, memory: Any,
                clock: Callable[[], datetime], alert: Dict[str, Any],
                frame_id: str) -> Dict[str, Any]:
    out = dict(alert)
    out.update({"pushed": False, "id": "", "remote": None, "error": ""})
    if registry is None or config is None:
        return out
    try:
        ctx = ToolContext(backend=backend, cloud=cloud, config=config,
                          memory=memory, now=clock)
        result = registry.call("notify.push", {
            "level": alert["level"], "title": alert["title"][:40],
            "body": alert["body"][:300],
            "evidence": [frame_id] if frame_id else [],
        }, ctx)
        out["pushed"] = bool(result.get("pushed"))
        out["id"] = str(result.get("id", ""))
        remote = result.get("remote")
        if isinstance(remote, dict):
            out["remote"] = {k: remote.get(k) for k in
                             ("channel", "ok", "http_status", "latency_ms", "error")
                             if remote.get(k) is not None}
    except Exception as e:
        out["error"] = "%s: %s" % (type(e).__name__, e)
    return out


def run_med_check(backend: Any, cloud: Any, memory: Any, rule_spec: Any,
                  *, now_fn: Optional[Callable[[], datetime]] = None,
                  preset: str = "home", burst: int = 1,
                  confirm_timeout: float = 15.0, room: str = "",
                  skill_id: str = "med_box_verify",
                  registry: Any = None, config: Any = None) -> Dict[str, Any]:
    clock = now_fn or datetime.now
    rule = normalize_rule(rule_spec)
    if not rule["name"]:
        raise ValueError("必须给出期望药品名 expected")

    capture = backend.camera_capture(preset, burst) or {}
    frames = capture.get("frames") or []
    if not frames:
        raise RuntimeError("摄像头没有返回关键帧")
    frame = frames[0]
    frame_id = str(frame.get("id", ""))
    frame_path = str(frame.get("path", ""))

    ocr = _ocr_medicine(cloud, frame)
    verification = verify_medication(ocr["fields"], rule)
    verdict = verification["verdict"]
    card = build_card(verification)
    screen = _show_card(backend, card)
    speak = _announce(backend, cloud, spoken_text(verification))

    confirm: Dict[str, Any] = {
        "requested": False, "confirmed": False, "source": "not_required",
        "button": "", "x": 0, "y": 0, "elapsed_s": 0.0, "timed_out": False,
    }
    if verdict == VERDICT_MATCH:
        confirm["requested"] = True
        try:
            result = backend.ui_wait_confirm(timeout=confirm_timeout,
                                             buttons=list(card["buttons"]),
                                             allow_imu=True) or {}
            confirm.update({
                "confirmed": bool(result.get("confirmed", False)),
                "source": str(result.get("source", "timeout")),
                "button": str(result.get("button", "")),
                "x": int(result.get("x", 0)),
                "y": int(result.get("y", 0)),
                "elapsed_s": float(result.get("elapsed_s", 0.0)),
                "timed_out": bool(result.get("timed_out",
                                             result.get("source") == "timeout")),
            })
        except Exception as e:
            confirm.update({"source": "error", "error": "%s: %s" % (type(e).__name__, e)})
    confirmed = bool(confirm.get("confirmed")) and verdict == VERDICT_MATCH

    final_card = None
    if verdict == VERDICT_MATCH:
        if confirmed:
            final_card = {"theme": "ok", "title": "已记录服药",
                          "body": "%s\n已写入用药日志" % rule["name"], "buttons": []}
        else:
            final_card = {"theme": "warn", "title": "未确认服药",
                          "body": "未记录为已服药\n可稍后重新核对", "buttons": []}
        _show_card(backend, final_card)

    ts = clock()
    fields = verification["fields"]
    ocr_text = "；".join("%s=%s" % (k, v) for k, v in fields.items())
    expected = rule["name"]
    observed = verification["observed_name"]
    if verdict == VERDICT_MATCH and confirmed:
        kind = "med"
        summary = "已确认服药：%s" % expected
        if observed and observed != expected:
            summary += "（识别到 %s）" % observed
        confidence = 0.98
    elif verdict == VERDICT_MATCH:
        kind = "med_unconfirmed"
        summary = "药盒核对通过但未确认服药：%s" % expected
        confidence = 0.8
    elif verdict == VERDICT_MISMATCH:
        kind = "med_mismatch"
        summary = "拿错药盒：识别到 %s，应为 %s，已拦阻未服用" % (observed or "未知药名", expected)
        confidence = 0.95
    else:
        kind = "med_uncertain"
        summary = "药盒无法确认（%s），未服用" % ("；".join(verification["reasons"]) or "信息不足")
        confidence = 0.4

    event_id: Optional[int] = None
    med_log_id: Optional[int] = None
    if memory is not None:
        extra = [observed] if observed and observed != expected else None
        event_id = memory.add(
            ts=ts, room=room or preset, kind=kind, summary=summary[:200],
            entity=expected, confidence=confidence, skill_id=skill_id,
            result=("confirmed" if confirmed else ("blocked" if verdict != VERDICT_MATCH
                                                  else "unconfirmed")),
            frame_path=frame_path, ocr_text=ocr_text, extra_entities=extra)
        med_log_id = memory.add_med_log(
            ts=ts, verdict=verdict, expected=expected, observed_name=observed,
            dose=verification["observed_dose"], rule=rule, ocr_fields=fields,
            confirmed=confirmed, confirm_source=confirm.get("source", ""),
            confirm_button=confirm.get("button", ""), event_id=event_id,
            frame_path=frame_path, spoken_text=spoken_text(verification),
            skill_id=skill_id, room=room or preset)

    alert = build_alert(verification, confirmed, confirm)
    alert_result = None
    if alert is not None:
        alert_result = _push_alert(registry, config, backend, cloud, memory,
                                   clock, alert, frame_id)

    return {
        "ts": ts.replace(microsecond=0).isoformat(),
        "expected": expected,
        "rule": rule,
        "frame_id": frame_id,
        "frame_path": frame_path,
        "ocr": ocr,
        "verification": verification,
        "card": card,
        "screen": screen,
        "speak": speak,
        "confirm": confirm,
        "confirmed": confirmed,
        "final_card": final_card,
        "event_id": event_id,
        "med_log_id": med_log_id,
        "written": bool(event_id is not None and med_log_id is not None),
        "alert": alert_result,
    }


def _split_list(raw: str) -> list:
    return [x.strip() for x in (raw or "").replace("，", ",").replace("/", ",").split(",")
            if x.strip()]


def main(argv=None) -> int:
    utf8_stdio()
    p = argparse.ArgumentParser(description="药盒 OCR 防误服闭环（初审实板）")
    p.add_argument("--endpoint", default="", help="板端 harness 地址，如 http://192.168.137.222:8080")
    p.add_argument("--expected", default="布洛芬", help="期望服用的药品名")
    p.add_argument("--aliases", default="", help="可选，逗号分隔药名别名（如 芬必得,布洛芬缓释胶囊）")
    p.add_argument("--dose", default="", help="可选，期望剂量/规格（如 0.3g），给了就会核对")
    p.add_argument("--dose-aliases", default="", help="可选，逗号分隔剂量别名（如 0.3g,300mg）")
    p.add_argument("--preset", default="home")
    p.add_argument("--room", default="", help="写入记忆的房间名，缺省用 preset")
    p.add_argument("--burst", type=int, default=1)
    p.add_argument("--confirm-timeout", type=float, default=15.0,
                   help="等待点屏/轻敲确认的秒数（0–60）")
    p.add_argument("--now", default="", help="可选，固定时间 ISO，用于复现日志")
    p.add_argument("--data-dir", default="", help="可选，把本次运行的数据放到独立目录")
    p.add_argument("--config", default="", help="可选，Agent 配置文件路径")
    args = p.parse_args(argv)

    cfg = Config.load(Path(args.config) if args.config else None)
    if args.endpoint:
        cfg.device.backend = "device"
        cfg.device.endpoint = args.endpoint
    if args.data_dir:
        cfg.data_dir = Path(args.data_dir)
    if cfg.device.backend != "device":
        print("未启用设备后端：请加 --endpoint，或设置 XIAOMAN_DEVICE_BACKEND=device / "
              "XIAOMAN_DEVICE_ENDPOINT", file=sys.stderr)
        return 2
    if cfg.llm.backend != "openai_compat":
        print("未配置真实模型后端（config.json 的 llm.backend 应为 openai_compat），"
              "不能用来做初审实板彩排", file=sys.stderr)
        return 2

    fixed_now = datetime.fromisoformat(args.now) if args.now else None
    rule_spec = {
        "name": args.expected,
        "aliases": _split_list(args.aliases),
        "dose": args.dose,
        "dose_aliases": _split_list(args.dose_aliases),
    }
    rt = Runtime(cfg, now=fixed_now or datetime.now())
    try:
        result = run_med_check(
            rt.backend, rt.cloud, rt.memory, rule_spec,
            now_fn=lambda: fixed_now or datetime.now(),
            preset=args.preset, burst=args.burst,
            confirm_timeout=args.confirm_timeout,
            room=args.room or args.preset,
            registry=rt.registry, config=cfg)
        v = result["verification"]
        print("期望药品：%s" % v["expected"])
        print("识别结果：药名=%s / 规格用法=%s" % (v["observed_name"] or "（空）",
                                             v["observed_dose"] or "（空）"))
        print("核验结论：%s（%s）" % (v["verdict"], "；".join(v["reasons"])))
        if result["ocr"].get("error"):
            print("OCR 错误：%s" % result["ocr"]["error"])
        if result["ocr"].get("rotated_deg"):
            print("OCR 兜底：原角度未识别，旋转 %s° 后读出" % result["ocr"]["rotated_deg"])
        print("屏幕卡片：theme=%s title=%s buttons=%s rendered=%s"
              % (result["card"]["theme"], result["card"]["title"],
                 result["card"]["buttons"], result["screen"].get("rendered")))
        print("语音播报：%s [%s]%s%s" % (
            result["speak"]["text"], result["speak"]["mode"],
            " 已静音" if result["speak"].get("muted") else "",
            (" " + result["speak"]["error"]) if result["speak"].get("error") else ""))
        c = result["confirm"]
        if c.get("requested"):
            print("确认结果：confirmed=%s source=%s button=%s elapsed=%ss%s"
                  % (c.get("confirmed"), c.get("source"), c.get("button"),
                     c.get("elapsed_s"), (" " + c["error"]) if c.get("error") else ""))
        a = result.get("alert") or {}
        if a:
            remote = a.get("remote") or {}
            remote_desc = "仅本地"
            if remote:
                remote_desc = "远程 %s ok=%s HTTP %s %sms" % (
                    remote.get("channel"), remote.get("ok"),
                    remote.get("http_status"), remote.get("latency_ms"))
                if remote.get("error"):
                    remote_desc += " 错误=%s" % remote["error"]
            print("告警推送：color=%s level=%s pushed=%s id=%s %s%s"
                  % (a.get("color"), a.get("level"), a.get("pushed"),
                     a.get("id") or "-", remote_desc,
                     (" " + a["error"]) if a.get("error") else ""))
        else:
            print("告警推送：无需推送（绿卡已确认）")
        print("落库：event_id=%s med_log_id=%s frame=%s"
              % (result["event_id"], result["med_log_id"], result["frame_path"]))
        print(json.dumps({
            "verdict": v["verdict"], "expected": v["expected"],
            "observed_name": v["observed_name"], "dose": v["observed_dose"],
            "rotated_deg": result["ocr"].get("rotated_deg") or 0,
            "confirmed": result["confirmed"], "source": c.get("source"),
            "button": c.get("button"), "event_id": result["event_id"],
            "med_log_id": result["med_log_id"], "frame_path": result["frame_path"],
        }, ensure_ascii=False))
        return 0
    finally:
        rt.close()


if __name__ == "__main__":
    raise SystemExit(main())
