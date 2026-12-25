"""内置工具集：看、转、走、说、显示、听、IO + 云端理解 + 通知 + 灯光。

动作白名单：**看**（camera/vision/ocr）、**转**（ptz）、**走**（chassis.move）、
**说**（speaker/notify）、**显示与听**（screen/mic/gpio）、**灯**（lamp.set）。
「走」只能小步移动：方向/速度/单次时长都有硬上限，倒车限 1 秒，前方双红外触发立即急停；
灯光放行是因为官方方向要求「联动已有设备」，且它可逆、无伤害风险——
只接受预设灯位与开/关/闪三种状态，不接受亮度、颜色与任意场景。
开锁、关阀这类强操作根本不注册，因此不存在被诱导调用的路径。
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any, Dict, List

from ..notify import push_remote
from ..replay import build_replay
from ..safety import in_quiet_hours
from .registry import ToolContext, ToolError, ToolRegistry, ToolSpec, ToolValidationError

PRESETS = ["home", "door", "table", "kitchen", "living"]
PRESET_LABELS = {
    "home": "归位",
    "door": "门口",
    "table": "茶几",
    "kitchen": "厨房",
    "living": "客厅",
}

LAMPS = ["ceiling", "desk", "floor", "all"]
LAMP_LABELS = {"ceiling": "吸顶灯", "desk": "台灯", "floor": "落地灯", "all": "全屋灯"}
LAMP_STATES = ["on", "off", "blink"]

CHASSIS_DIRECTIONS = ["forward", "backward", "left", "right", "stop"]
CHASSIS_LABELS = {"forward": "前进", "backward": "后退", "left": "原地左转",
                  "right": "原地右转", "stop": "停车"}
CHASSIS_MAX_SPEED = 0.6
CHASSIS_MAX_DURATION_S = 2.0
CHASSIS_MAX_BACKWARD_S = 1.0


def _now(ctx: ToolContext) -> datetime:
    return ctx.now() if ctx.now else datetime.now()


def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat()


# ---------------- 身体 ----------------
def _ptz_goto(args: Dict[str, Any], ctx: ToolContext) -> Dict[str, Any]:
    result = ctx.backend.ptz_goto(args["preset"])
    return {
        "preset": args["preset"],
        "label": PRESET_LABELS.get(args["preset"], args["preset"]),
        "yaw": result.get("yaw"),
        "pitch": result.get("pitch"),
        "elapsed_s": result.get("elapsed_s"),
    }


def _ptz_move(args: Dict[str, Any], ctx: ToolContext) -> Dict[str, Any]:
    result = ctx.backend.ptz_move(args["yaw"], args["pitch"], args.get("speed", 1.0))
    return {"yaw": result.get("yaw"), "pitch": result.get("pitch"), "elapsed_s": result.get("elapsed_s")}


def _chassis_move(args: Dict[str, Any], ctx: ToolContext) -> Dict[str, Any]:
    direction = args["direction"]
    speed = args.get("speed", 0.5)
    duration = args.get("duration", 0.5)
    if direction == "backward" and duration > CHASSIS_MAX_BACKWARD_S:
        raise ToolValidationError("chassis.move 倒车没有后向传感器，单次最多 %.1f 秒"
                                  % CHASSIS_MAX_BACKWARD_S)
    try:
        result = ctx.backend.chassis_move(direction, speed, duration)
    except ValueError as e:
        raise ToolValidationError(str(e)) from e
    return {
        "direction": direction,
        "label": CHASSIS_LABELS.get(direction, direction),
        "speed": result.get("speed", speed),
        "duration": result.get("duration", duration),
        "elapsed_s": result.get("elapsed_s", 0.0),
        "moved": bool(result.get("moved", False)),
        "blocked": bool(result.get("blocked", False)),
        "blocked_by": list(result.get("blocked_by") or []),
        "obstacles": dict(result.get("obstacles") or {}),
        "stopped": bool(result.get("stopped", True)),
        "pose": result.get("pose"),
        "distance_m": result.get("distance_m", 0.0),
        "turn_deg": result.get("turn_deg", 0.0),
    }


def _camera_capture(args: Dict[str, Any], ctx: ToolContext) -> Dict[str, Any]:
    burst = args.get("burst", 1)
    raw = ctx.backend.camera_capture(args.get("preset"), burst)
    frames = []
    for f in raw.get("frames", []):
        fid = ctx.remember_frame(f)
        frames.append({"id": fid, "path": f.get("path"), "preset": f.get("preset"),
                       "ts": f.get("ts"), "w": f.get("w"), "h": f.get("h")})
    if not frames:
        return {"frames": [], "note": "未取到帧"}
    ctx.last_frames = [f["id"] for f in frames]
    return {"frames": frames, "preset": raw.get("preset"), "burst": len(frames)}


def _last_evidence(ctx: ToolContext) -> Dict[str, Any]:
    """最近一次 vision.judge 里第一条带 bbox 的证据，供结果卡画红框。"""
    for call in reversed(ctx.calls):
        if call.get("tool") != "vision.judge":
            continue
        for ev in (call.get("result") or {}).get("evidence") or []:
            if isinstance(ev, dict) and len(ev.get("bbox") or []) == 4:
                return ev
    return {}


def _screen_show(args: Dict[str, Any], ctx: ToolContext) -> Dict[str, Any]:
    image = args.get("image", "")
    bbox = args.get("bbox")
    label = args.get("label", "")
    image_path = None
    if image:
        frame = ctx.frame(image)
        # 真机用帧 URL，模拟器用本地帧路径；板端 harness 会落到 frames_dir
        image_path = frame.get("remote_path") or frame.get("path", "")
    if bbox is None and image_path:
        ev = _last_evidence(ctx)
        bbox = ev.get("bbox")
        if not label:
            label = ev.get("label", "")
    result = ctx.backend.screen_show(args["title"], args["body"], args.get("buttons", []),
                                     image=image_path, bbox=bbox, label=label,
                                     theme=args.get("theme", "dark"))
    return {"shown": True, "title": args["title"], "buttons": args.get("buttons", []),
            "image_frame": image, "bbox": list(bbox) if bbox else [], "label": label,
            "theme": args.get("theme", "dark"),
            "rendered": result.get("rendered", False)}


def _ui_wait_confirm(args: Dict[str, Any], ctx: ToolContext) -> Dict[str, Any]:
    result = ctx.backend.ui_wait_confirm(timeout=args.get("timeout", 15.0),
                                         buttons=args.get("buttons", []),
                                         allow_imu=args.get("allow_imu", True))
    return {"confirmed": bool(result.get("confirmed", False)),
            "source": result.get("source", "timeout"),
            "button": result.get("button", ""),
            "x": int(result.get("x", 0)),
            "y": int(result.get("y", 0)),
            "elapsed_s": float(result.get("elapsed_s", 0.0)),
            "timed_out": bool(result.get("timed_out", result.get("source") == "timeout"))}


def _memory_replay(args: Dict[str, Any], ctx: ToolContext) -> Dict[str, Any]:
    """回放最后一次检出：只读记忆库，把旧帧与红框重新显示在屏幕上。"""
    if ctx.memory is None:
        raise ToolError("记忆库不可用，无法回放")
    entity = args.get("entity", "")
    event_id = args.get("event_id")
    if not entity and event_id is None:
        raise ToolValidationError("memory.replay 需要 entity 或 event_id")
    replay = build_replay(ctx.memory, entity=entity or None, event_id=event_id, now=_now(ctx))
    if replay is None:
        raise ToolValidationError("记忆库里没有找到可回放的记录")
    replay["shown"] = False
    if args.get("show", True):
        image = replay["frame_path"] if replay.get("frame_exists") else ""
        bbox = replay.get("bbox") or None
        label = (replay.get("label") or "")[:16]
        title = ("回放：%s" % replay["label"])[:24]
        body = ("%s · %s · %s" % (replay["age_text"], replay["room_label"],
                                  replay["summary"]))[:120]
        result = ctx.backend.screen_show(title, body, [], image=image or None,
                                         bbox=bbox, label=label)
        replay["shown"] = True
        replay["rendered"] = result.get("rendered", False)
        replay["screen"] = {"title": title, "body": body, "image": image,
                            "bbox": bbox or [], "label": label}
    return replay


def _speaker_speak(args: Dict[str, Any], ctx: ToolContext) -> Dict[str, Any]:
    level = args.get("level", "info")
    if level != "urgent" and in_quiet_hours(_now(ctx), ctx.config.safety.quiet_hours):
        return {"spoken": False, "reason": "quiet_hours", "text": args["text"]}
    text = args["text"]
    result: Dict[str, Any] = {}
    if (hasattr(ctx.backend, "speaker_play_wav") and ctx.cloud is not None
            and hasattr(ctx.cloud, "tts_synthesize")):
        try:
            wav = ctx.cloud.tts_synthesize(text)
        except ToolError:
            wav = b""
        if wav:
            try:
                result = ctx.backend.speaker_play_wav(wav) or {}
            except ToolError:
                result = {}
    if not result:
        result = ctx.backend.speaker_speak(text) or {}
    obs = {"spoken": True, "text": text, "level": level}
    if result.get("mode"):
        obs["mode"] = result["mode"]
    if "muted" in result:
        obs["muted"] = bool(result.get("muted"))
    return obs


def _mic_listen(args: Dict[str, Any], ctx: ToolContext) -> Dict[str, Any]:
    result = ctx.backend.mic_listen(args["seconds"])
    return {"text": result.get("text", ""), "seconds": args["seconds"],
            "confidence": result.get("confidence", 0.0)}


def _gpio_write(args: Dict[str, Any], ctx: ToolContext) -> Dict[str, Any]:
    result = ctx.backend.gpio_write(args["pin"], args["value"])
    return {"pin": args["pin"], "value": args["value"], "ok": result.get("ok", True)}


def _lamp_set(args: Dict[str, Any], ctx: ToolContext) -> Dict[str, Any]:
    result = ctx.backend.lamp_set(args["lamp"], args["state"])
    return {"lamp": args["lamp"], "label": LAMP_LABELS.get(args["lamp"], args["lamp"]),
            "state": args["state"], "applied": result.get("applied", True),
            "reason": result.get("reason", "")}


# ---------------- 云端理解 ----------------
def _vision_judge(args: Dict[str, Any], ctx: ToolContext) -> Dict[str, Any]:
    frame_ids = args.get("frame_ids") or ctx.last_frames
    if frame_ids:
        frames = [ctx.frame(fid) for fid in frame_ids]
    elif ctx.frames:
        frames = [list(ctx.frames.values())[-1]]
    else:
        raise ToolValidationError("vision.judge 需要先 camera.capture 取帧")
    result = ctx.cloud.vision_judge(args["question"], frames, args.get("evidence", True))
    result.setdefault("frame_ids", [f["id"] for f in frames])
    return result


def _ocr_extract(args: Dict[str, Any], ctx: ToolContext) -> Dict[str, Any]:
    frame_id = args.get("frame_id") or (ctx.last_frames[0] if ctx.last_frames else "")
    if not frame_id:
        raise ToolValidationError("ocr.extract 需要先 camera.capture 取帧")
    frame = ctx.frame(frame_id)
    doc_type = args.get("doc_type", "")
    if doc_type:
        result = ctx.cloud.ocr_extract(frame, args["fields"], doc_type=doc_type)
    else:
        result = ctx.cloud.ocr_extract(frame, args["fields"])
    result.setdefault("frame_id", frame_id)
    return result


# ---------------- 通知 ----------------
def _notify_push(args: Dict[str, Any], ctx: ToolContext) -> Dict[str, Any]:
    record = {
        "id": uuid.uuid4().hex[:8],
        "ts": _iso(_now(ctx)),
        "level": args["level"],
        "title": args["title"],
        "body": args["body"],
        "evidence": args.get("evidence", []),
    }
    notify_cfg = getattr(ctx.config, "notify", None)
    remote = None
    if notify_cfg is not None and getattr(notify_cfg, "webhook_url", ""):
        remote = push_remote(notify_cfg, record)
        record["remote"] = {k: remote.get(k) for k in
                            ("channel", "ok", "http_status", "latency_ms")}
        if remote.get("error"):
            record["remote"]["error"] = remote["error"]
    path = ctx.config.notify_log
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    result = {"pushed": True, "id": record["id"], "level": record["level"], "ts": record["ts"]}
    if remote is not None:
        result["remote"] = remote
    return result


def build_registry() -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(ToolSpec(
        name="ptz.goto",
        description="把云台转到预设机位（门口/茶几/厨房/客厅/归位），转到后即可拍照。",
        parameters={
            "type": "object",
            "properties": {"preset": {"type": "string", "enum": PRESETS,
                                      "description": "预设机位名"}},
            "required": ["preset"],
            "additionalProperties": False,
        },
        handler=_ptz_goto,
    ))
    reg.register(ToolSpec(
        name="ptz.move",
        description="按角度微调云台（度）。yaw 正向为右转，pitch 正向为抬头；受软限位约束。",
        parameters={
            "type": "object",
            "properties": {
                "yaw": {"type": "number", "minimum": -90, "maximum": 90},
                "pitch": {"type": "number", "minimum": -45, "maximum": 45},
                "speed": {"type": "number", "minimum": 0.1, "maximum": 1.0},
            },
            "required": ["yaw", "pitch"],
            "additionalProperties": False,
        },
        handler=_ptz_move,
    ))
    reg.register(ToolSpec(
        name="chassis.move",
        description=("让二轮底盘小步移动：forward / backward / left(原地左转) / right(原地右转) / stop。"
                     "带前方双红外避障，检测到障碍会立即断电停下并返回 blocked=true；"
                     "倒车无后向传感器，单次最多 1 秒。先在安全空地短时间试探。"),
        parameters={
            "type": "object",
            "properties": {
                "direction": {"type": "string", "enum": CHASSIS_DIRECTIONS,
                              "description": "移动方向；stop 立即停车"},
                "speed": {"type": "number", "minimum": 0.1, "maximum": CHASSIS_MAX_SPEED,
                          "description": "速度比例 0.1–0.6，默认 0.5"},
                "duration": {"type": "number", "minimum": 0.05, "maximum": CHASSIS_MAX_DURATION_S,
                             "description": "本次运动秒数，默认 0.5；倒车最多 1.0"},
            },
            "required": ["direction"],
            "additionalProperties": False,
        },
        handler=_chassis_move,
    ))
    reg.register(ToolSpec(
        name="camera.capture",
        description="在当前或指定机位拍 1–5 张关键帧，返回 frame_id 供 vision.judge / ocr.extract 使用。",
        parameters={
            "type": "object",
            "properties": {
                "preset": {"type": "string", "enum": PRESETS,
                           "description": "缺省为当前机位；填写则先转过去再拍"},
                "burst": {"type": "integer", "minimum": 1, "maximum": 5},
            },
            "additionalProperties": False,
        },
        handler=_camera_capture,
    ))
    reg.register(ToolSpec(
        name="screen.show",
        description=("在 2.4 寸屏上显示状态卡，可带确认/取消按钮；传入 image=frame_id 时"
                     "全屏展示该帧，并用红框圈出最近一次 vision.judge 的证据区域（可用 bbox 覆盖）。"),
        parameters={
            "type": "object",
            "properties": {
                "title": {"type": "string", "minLength": 1, "maxLength": 24},
                "body": {"type": "string", "maxLength": 120},
                "buttons": {"type": "array", "items": {"type": "string", "maxLength": 8},
                            "maxItems": 3},
                "image": {"type": "string", "description": "可选，camera.capture 返回的 frame_id"},
                "bbox": {"type": "array", "items": {"type": "number", "minimum": 0, "maximum": 1},
                         "minItems": 4, "maxItems": 4,
                         "description": "可选，归一化 [x,y,w,h]；缺省取最近一次视觉证据"},
                "label": {"type": "string", "maxLength": 16, "description": "可选，红框标签"},
                "theme": {"type": "string", "enum": ["dark", "ok", "warn", "danger"],
                          "description": "可选，结果卡主题色：danger 红屏拦阻、ok 绿屏通过"},
            },
            "required": ["title", "body"],
            "additionalProperties": False,
        },
        handler=_screen_show,
    ))
    reg.register(ToolSpec(
        name="ui.wait_confirm",
        description=("等待用户在屏幕上点按大按钮（左半屏=主按钮，右半屏=次按钮）"
                     "或轻敲板子（IMU）确认；超时返回 confirmed=false。"),
        parameters={
            "type": "object",
            "properties": {
                "timeout": {"type": "number", "minimum": 0, "maximum": 60},
                "buttons": {"type": "array", "items": {"type": "string", "maxLength": 8},
                            "maxItems": 2},
                "allow_imu": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
        handler=_ui_wait_confirm,
    ))
    reg.register(ToolSpec(
        name="memory.replay",
        description=("从记忆库回放某实体或某条记录最后一次出现的现场帧与红框证据，并在屏幕上显示；"
                     "只读记忆、不改变环境。返回时间、房间、旧帧路径与历史位置。"),
        parameters={
            "type": "object",
            "properties": {
                "entity": {"type": "string", "minLength": 1, "maxLength": 24,
                           "description": "实体名，如「护照」；缺省用 event_id"},
                "event_id": {"type": "integer", "minimum": 1,
                             "description": "事件编号；与 entity 二选一"},
                "show": {"type": "boolean", "description": "是否在屏幕上显示旧帧证据卡，默认 true"},
            },
            "additionalProperties": False,
        },
        handler=_memory_replay,
    ))
    reg.register(ToolSpec(
        name="speaker.speak",
        description="用扬声器播报一句话。静默时段内除 urgent 外不播报。",
        parameters={
            "type": "object",
            "properties": {
                "text": {"type": "string", "minLength": 1, "maxLength": 200},
                "level": {"type": "string", "enum": ["info", "warn", "urgent"]},
            },
            "required": ["text"],
            "additionalProperties": False,
        },
        handler=_speaker_speak,
    ))
    reg.register(ToolSpec(
        name="mic.listen",
        description="听一段用户语音并转成文字，用于确认或补充指令。",
        parameters={
            "type": "object",
            "properties": {"seconds": {"type": "number", "minimum": 0.5, "maximum": 10}},
            "required": ["seconds"],
            "additionalProperties": False,
        },
        handler=_mic_listen,
    ))
    reg.register(ToolSpec(
        name="gpio.write",
        description="写 PMOD IO 引脚（仅用于指示灯、蜂鸣器等低风险外设）。",
        parameters={
            "type": "object",
            "properties": {
                "pin": {"type": "integer", "minimum": 0, "maximum": 19},
                "value": {"type": "integer", "enum": [0, 1]},
            },
            "required": ["pin", "value"],
            "additionalProperties": False,
        },
        handler=_gpio_write,
    ))
    reg.register(ToolSpec(
        name="lamp.set",
        description="把预设灯位设为开 / 关 / 闪烁，用于「看到异常后亮灯提醒」这类可逆的低风险物理动作。"
                    "只接受固定灯位与三种状态，不能调亮度与颜色。",
        parameters={
            "type": "object",
            "properties": {
                "lamp": {"type": "string", "enum": LAMPS, "description": "灯位"},
                "state": {"type": "string", "enum": LAMP_STATES,
                          "description": "on 常亮 / off 关闭 / blink 闪烁三下用于提醒"},
            },
            "required": ["lamp", "state"],
            "additionalProperties": False,
        },
        handler=_lamp_set,
    ))
    reg.register(ToolSpec(
        name="vision.judge",
        description="让视觉模型判断画面里的问题，必须给出证据区域；无证据不下结论。",
        parameters={
            "type": "object",
            "properties": {
                "question": {"type": "string", "minLength": 2, "maxLength": 200},
                "frame_ids": {"type": "array", "items": {"type": "string"}, "maxItems": 5},
                "evidence": {"type": "boolean"},
            },
            "required": ["question"],
            "additionalProperties": False,
        },
        handler=_vision_judge,
        category="cloud",
    ))
    reg.register(ToolSpec(
        name="ocr.extract",
        description="从关键帧里抽取票据/药盒/说明书字段，入库前脱敏。",
        parameters={
            "type": "object",
            "properties": {
                "frame_id": {"type": "string", "description": "缺省取最近一次拍摄的首帧"},
                "fields": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 8},
                "doc_type": {"type": "string", "enum": ["receipt", "medicine"],
                             "description": "可选，medicine 时按药盒标签抽取药名/规格/用法用量"},
            },
            "required": ["fields"],
            "additionalProperties": False,
        },
        handler=_ocr_extract,
        category="cloud",
    ))
    reg.register(ToolSpec(
        name="notify.push",
        description="向用户推送通知。human_confirm 表示需要人工确认。",
        parameters={
            "type": "object",
            "properties": {
                "level": {"type": "string", "enum": ["info", "warn", "urgent", "human_confirm"]},
                "title": {"type": "string", "minLength": 1, "maxLength": 40},
                "body": {"type": "string", "minLength": 1, "maxLength": 300},
                "evidence": {"type": "array", "items": {"type": "string"}, "maxItems": 5},
            },
            "required": ["level", "title", "body"],
            "additionalProperties": False,
        },
        handler=_notify_push,
        category="notify",
    ))
    return reg
