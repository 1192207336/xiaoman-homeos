"""隔天吃药提醒：到点提醒 → 屏幕确认 → 确认瞬间拍照留证 → 写入用药日志。

用法（实板测试一次）：
    python -m agent.med_reminder --endpoint http://10.102.168.1:8080 \
        --expected 非布司他 --dose 半片 --confirm-timeout 45

确认前把半颗药放在镜头前；用户点「已服药」或轻敲板子时立刻抓一帧，拷到
data/med_photos/ 并在 SQLite med_logs / events 里留档。拍照失败按未确认处理，
不记为已服药（fail-safe）。
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from .config import Config
from .console import utf8_stdio
from .tools.registry import ToolContext

CONFIRM_BUTTON = "已服药"
LATER_BUTTON = "稍后提醒"
REMINDER_CADENCE = "every_other_day"


def photo_dir_for(config: Any, fallback: Optional[Path] = None) -> Path:
    base = getattr(config, "data_dir", None) if config is not None else None
    root = Path(base) if base else (fallback or Path("."))
    return root / "med_photos"


def capture_confirm_photo(backend: Any, preset: str, photo_dir: Any,
                          ts: datetime, *, attempts: int = 2) -> Dict[str, Any]:
    """确认后立即拍一张留证照片；成功才返回 ok=True，文件拷到 photo_dir。"""
    out: Dict[str, Any] = {
        "ok": False, "path": "", "source_path": "", "frame_id": "",
        "preset": preset, "remote_path": "", "size": 0, "attempts": 0,
        "error": "", "frame": {},
    }
    last_error = ""
    for attempt in range(1, max(1, int(attempts)) + 1):
        out["attempts"] = attempt
        try:
            raw = backend.camera_capture(preset, 1) or {}
            frames = raw.get("frames") or []
            if not frames:
                raise RuntimeError("摄像头未返回关键帧")
            frame = dict(frames[0] or {})
            src = str(frame.get("path") or "")
            if not src or not Path(src).exists():
                raise RuntimeError("关键帧文件不存在: %s" % (src or "（空）"))
            size = Path(src).stat().st_size
            if size <= 0:
                raise RuntimeError("关键帧为空文件")
            dest_dir = Path(photo_dir)
            dest_dir.mkdir(parents=True, exist_ok=True)
            fid = str(frame.get("id") or "frame")
            safe_id = re.sub(r"[^A-Za-z0-9_.-]", "_", fid)
            dest = dest_dir / ("med_confirm_%s_%s.jpg" % (
                ts.strftime("%Y%m%d-%H%M%S"), safe_id))
            shutil.copyfile(src, dest)
            out.update({
                "ok": True, "path": str(dest), "source_path": src,
                "frame_id": fid, "remote_path": str(frame.get("remote_path") or ""),
                "size": int(dest.stat().st_size), "error": "", "frame": frame,
            })
            return out
        except Exception as e:
            last_error = "%s: %s" % (type(e).__name__, e)
    out["error"] = last_error
    return out


def record_reminder_outcome(memory: Any, *, ts: datetime, room: str,
                            expected: str, dose: str, outcome: str,
                            confirm_source: str, confirm_button: str,
                            photo_path: str, photo_error: str,
                            skill_id: str, spoken_text: str,
                            cadence: str = REMINDER_CADENCE):
    """outcome: taken / timeout / later / unconfirmed / photo_failed。"""
    rule = {"name": expected, "dose": dose, "cadence": cadence}
    if outcome == "taken":
        kind = "med"
        summary = "已服药：%s%s（拍照留证）" % (dose, expected)
        result = "confirmed"
        confidence = 0.98
        confirmed = True
        frame = photo_path
        ocr_fields: Dict[str, Any] = {}
    else:
        kind = "med_unconfirmed"
        confirmed = False
        frame = ""
        ocr_fields = {"photo_error": photo_error} if photo_error else {}
        if outcome == "photo_failed":
            summary = "点击已服药但拍照失败，未记为已服药：%s%s" % (dose, expected)
            result = "photo_failed"
            confidence = 0.4
        else:
            how = {"timeout": "等待确认超时", "later": "点了「稍后提醒」"}.get(
                outcome, "未完成确认")
            summary = "未确认服药：%s%s（%s）" % (dose, expected, how)
            result = "unconfirmed"
            confidence = 0.8
    event_id = memory.add(
        ts=ts, room=room or "home", kind=kind, summary=summary[:200], entity=expected,
        confidence=confidence, skill_id=skill_id, result=result,
        frame_path=frame, ocr_text="")
    med_log_id = memory.add_med_log(
        ts=ts, verdict="reminder", expected=expected, dose=dose, rule=rule,
        ocr_fields=ocr_fields, confirmed=confirmed,
        confirm_source=confirm_source, confirm_button=confirm_button,
        event_id=event_id, frame_path=frame, confirm_frame_path=frame,
        spoken_text=spoken_text, skill_id=skill_id, room=room or "home")
    return event_id, med_log_id, summary


def print_result(res: Dict[str, Any]) -> None:
    print("期望药品：%s %s" % (res.get("dose", ""), res.get("expected", "")))
    card = res.get("card") or {}
    print("提醒卡片：theme=%s title=%s buttons=%s rendered=%s"
          % (card.get("theme"), card.get("title"), card.get("buttons"),
             card.get("rendered")))
    speak = res.get("speak") or {}
    if not speak.get("spoken", True):
        print("语音播报：跳过（%s）" % (speak.get("reason") or "静默时段"))
    else:
        print("语音播报：%s [%s]%s" % (
            speak.get("text", ""), speak.get("mode") or "speaker",
            " 已静音" if speak.get("muted") else ""))
    push = res.get("push") or {}
    if push.get("reminder"):
        remote = push.get("reminder_remote") or {}
        if remote:
            print("提醒推送：info level pushed=%s id=%s 远程 %s ok=%s HTTP %s %sms"
                  % (push.get("reminder_pushed"), push.get("reminder_id"),
                     remote.get("channel"), remote.get("ok"),
                     remote.get("http_status"), remote.get("latency_ms")))
        else:
            print("提醒推送：info level pushed=%s id=%s（仅本地）"
                  % (push.get("reminder_pushed"), push.get("reminder_id")))
    if push.get("alert"):
        remote = push.get("alert_remote") or {}
        if remote:
            print("未确认推送：warn level pushed=%s id=%s 远程 %s ok=%s HTTP %s %sms"
                  % (push.get("alert_pushed"), push.get("alert_id"),
                     remote.get("channel"), remote.get("ok"),
                     remote.get("http_status"), remote.get("latency_ms")))
        else:
            print("未确认推送：warn level pushed=%s id=%s（仅本地）"
                  % (push.get("alert_pushed"), push.get("alert_id")))
    confirm = res.get("confirm") or {}
    print("确认结果：clicked=%s confirmed=%s source=%s button=%s elapsed=%ss timed_out=%s"
          % (confirm.get("confirmed"), res.get("confirmed"), confirm.get("source"),
             confirm.get("button"), confirm.get("elapsed_s"),
             confirm.get("timed_out")))
    photo = res.get("photo") or {}
    if photo.get("ok") and res.get("recorded"):
        print("留证照片：%s（%s 字节，frame=%s）"
              % (photo.get("path"), photo.get("size"), photo.get("frame_id")))
    elif photo and not photo.get("ok"):
        print("留证照片：失败（%s）" % (photo.get("error") or "未知原因"))
    else:
        print("留证照片：未拍摄（%s）" % ("已点稍后提醒" if res.get("reason") == "later"
                                      else "未确认服药"))
    final_card = res.get("final_card") or {}
    print("最终卡片：theme=%s title=%s rendered=%s"
          % (final_card.get("theme"), final_card.get("title"),
             final_card.get("rendered")))
    print("落库：event_id=%s med_log_id=%s outcome=%s"
          % (res.get("event_id"), res.get("med_log_id"), res.get("reason")))
    summary = {
        "expected": res.get("expected"), "dose": res.get("dose"),
        "confirmed": res.get("confirmed"), "clicked": res.get("clicked"),
        "recorded": res.get("recorded"), "reason": res.get("reason"),
        "source": confirm.get("source"), "button": confirm.get("button"),
        "photo": photo.get("path") if res.get("recorded") else "",
        "photo_ok": bool(photo.get("ok")),
        "event_id": res.get("event_id"), "med_log_id": res.get("med_log_id"),
    }
    print(json.dumps(summary, ensure_ascii=False))


def main(argv=None) -> int:
    utf8_stdio()
    p = argparse.ArgumentParser(description="隔天吃药提醒：确认时拍照留证并写入用药日志")
    p.add_argument("--endpoint", default="", help="板端 harness 地址，如 http://10.102.168.1:8080")
    p.add_argument("--sim", action="store_true", help="用模拟器后端演示（非真板）")
    p.add_argument("--sim-confirm", action="store_true",
                   help="仅模拟器：自动模拟点「已服药」，用于无人值守测试")
    p.add_argument("--expected", default="非布司他", help="药名")
    p.add_argument("--dose", default="半片", help="本次剂量，如 半片")
    p.add_argument("--preset", default="home")
    p.add_argument("--room", default="", help="写入记忆的房间名，缺省用 preset")
    p.add_argument("--confirm-timeout", type=float, default=45.0)
    p.add_argument("--now", default="", help="可选，固定时间 ISO，用于复现日志")
    p.add_argument("--data-dir", default="", help="可选，把本次运行的数据放到独立目录")
    p.add_argument("--config", default="", help="可选，Agent 配置文件路径")
    p.add_argument("--no-push", action="store_true", help="不推送提醒/告警（仅屏幕与播报）")
    args = p.parse_args(argv)

    cfg = Config.load(Path(args.config) if args.config else None)
    if args.endpoint:
        cfg.device.backend = "device"
        cfg.device.endpoint = args.endpoint
    elif args.sim:
        cfg.device.backend = "sim"
    if args.data_dir:
        cfg.data_dir = Path(args.data_dir)
    if args.sim_confirm and cfg.device.backend != "sim":
        print("--sim-confirm 只能用于模拟器（--sim），真板请现场点屏幕或轻敲板子",
              file=sys.stderr)
        return 2

    fixed_now = datetime.fromisoformat(args.now) if args.now else None
    from .cli import Runtime

    rt = Runtime(cfg, now=fixed_now or datetime.now())
    try:
        if args.sim and args.sim_confirm and hasattr(rt.backend, "ui_events"):
            rt.backend.ui_events = [{
                "confirmed": True, "source": "touch", "button": CONFIRM_BUTTON,
                "x": 80, "y": 420, "elapsed_s": 0.0, "timed_out": False,
            }]
        ctx = ToolContext(backend=rt.backend, cloud=rt.cloud, config=cfg,
                          memory=rt.memory, now=lambda: fixed_now or datetime.now())
        res = rt.registry.call("med.remind_confirm", {
            "expected": args.expected, "dose": args.dose,
            "preset": args.preset, "confirm_timeout": args.confirm_timeout,
            "room": args.room or args.preset, "push": not args.no_push,
        }, ctx)
        print_result(res)
        return 0
    except Exception as e:
        print("吃药提醒执行失败：%s: %s" % (type(e).__name__, e), file=sys.stderr)
        return 1
    finally:
        rt.close()


if __name__ == "__main__":
    raise SystemExit(main())
