"""模拟器后端：与真实设备同一套签名的身体，以及带像素校验的云端替身。

SimCloud 不是「把答案写死」：它只读世界状态生成结论，并把每个证据区域拿回
合成帧上做颜色比对；被遮挡或对不上时如实给出低置信度与 inconclusive。
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from agent.privacy import redact_fields
from agent.tools.backends import BodyBackend, CloudBackend
from agent.tools.registry import ToolError, ToolValidationError
from firmware.ptz import PTZ

from . import camera
from .world import PRESET_ANGLES, STATUS_KINDS, World

# 问题关键词 → 关心的物体类别；absent 为「没看到」时的说法
_QUESTION_TARGETS = [
    (["手表充电器", "充电器", "充电线"], ["charger"], "未在画面中找到手表充电器"),
    (["门窗", "窗户", "门"], ["door_state"], "未看到门，无法确认门窗状态"),
    (["燃气", "煤气", "灶", "火"], ["gas"], "未看到燃气灶，无法确认"),
    (["水杯", "杯子", "水壶"], ["cup"], "未发现水杯"),
    (["快递", "包裹", "邮件"], ["parcel"], "门口没有快递"),
    (["烟雾", "水渍", "漏水", "积水"], ["smoke", "spill"], "未发现水渍或烟雾"),
    (["宠物", "猫", "狗"], ["pet"], "未发现宠物"),
    (["护照", "证件", "钥匙", "药"], ["document"], "未在画面中找到该物品"),
    (["陌生人", "戴帽", "人"], ["person"], "未发现陌生人"),
]


def _targets_for(question: str) -> Dict[str, Any]:
    """按命中的最长关键词选目标类别，避免「门口是否有快递」被「门」抢走。"""
    best = None
    best_len = 0
    for keywords, kinds, absent in _QUESTION_TARGETS:
        for k in keywords:
            if k in question and len(k) > best_len:
                best = {"kinds": kinds, "absent": absent, "keyword": k}
                best_len = len(k)
    return best or {"kinds": [], "absent": "未发现需要处理的异常", "keyword": ""}


class SimBackend(BodyBackend):
    def __init__(self, world: World, frames_dir: Path, now_fn=None, move_time_s: Optional[float] = None):
        self.world = world
        self.frames_dir = Path(frames_dir)
        self.now_fn = now_fn or datetime.now
        self.ptz = PTZ()
        self.move_time_s = move_time_s

    # ---- 前置检查 ----
    def check_precondition(self, name: str) -> bool:
        if name == "ptz_ready":
            return not self.world.has_fault("ptz_stuck")
        if name == "cloud_online":
            return not self.world.has_fault("cloud_offline")
        return True

    # ---- 身体 ----
    def ptz_goto(self, preset: str) -> Dict[str, Any]:
        if preset not in PRESET_ANGLES:
            raise ToolValidationError("未知机位 %r" % preset)
        if self.world.has_fault("ptz_stuck"):
            raise ToolError("云台堵转，舵机无响应")
        yaw, pitch = PRESET_ANGLES[preset]
        plan = self.ptz.plan_move(yaw, pitch)
        self.ptz.commit(plan)
        self.world.preset = preset
        self.world.moves.append({"preset": preset, "yaw": yaw, "pitch": pitch,
                                 "elapsed_s": plan["elapsed_s"]})
        elapsed = self.move_time_s if self.move_time_s is not None else plan["elapsed_s"]
        return {"yaw": yaw, "pitch": pitch, "elapsed_s": elapsed}

    def ptz_move(self, yaw: float, pitch: float, speed: float = 1.0) -> Dict[str, Any]:
        if self.world.has_fault("ptz_stuck"):
            raise ToolError("云台堵转，舵机无响应")
        plan = self.ptz.plan_move(yaw, pitch)
        self.ptz.commit(plan)
        return {"yaw": plan["to"]["yaw"], "pitch": plan["to"]["pitch"],
                "elapsed_s": plan["elapsed_s"]}

    def camera_capture(self, preset: Optional[str], burst: int = 1) -> Dict[str, Any]:
        if self.world.has_fault("camera_off"):
            raise ToolError("摄像头无响应")
        target = preset or self.world.preset
        if target != self.world.preset:
            self.ptz_goto(target)
        ts = self.now_fn()
        count = self.world.count_capture(target)
        # 同一机位第二次起换个角度：遮挡物不再入画
        frames = []
        for i in range(burst):
            image, _visible = camera.render(self.world, target, i, unocclude=count >= 2)
            path = camera.save(image, self.frames_dir, target, ts, i)
            frames.append({
                "id": "%s-%s-%d" % (ts.strftime("%H%M%S"), target, i),
                "path": str(path),
                "preset": target,
                "ts": ts.replace(microsecond=0).isoformat(),
                "w": camera.W,
                "h": camera.H,
            })
        return {"frames": frames, "preset": target}

    def screen_show(self, title: str, body: str, buttons: List[str],
                    image: Optional[str] = None, bbox: Optional[List[float]] = None,
                    label: str = "") -> Dict[str, Any]:
        self.world.screens.append({"title": title, "body": body, "buttons": list(buttons),
                                   "image": image, "bbox": list(bbox) if bbox else [],
                                   "label": label})
        return {"rendered": True, "image": bool(image)}

    def speaker_speak(self, text: str) -> Dict[str, Any]:
        self.world.speeches.append(text)
        return {"ok": True}

    def mic_listen(self, seconds: float) -> Dict[str, Any]:
        if self.world.has_fault("mic_dead"):
            raise ToolError("麦克风无响应")
        text = self.world.take_utterance()
        return {"text": text, "confidence": 0.9 if text else 0.0}

    def gpio_write(self, pin: int, value: int) -> Dict[str, Any]:
        self.world.gpio[pin] = value
        return {"ok": True}

    def lamp_set(self, lamp: str, state: str) -> Dict[str, Any]:
        if self.world.has_fault("lamp_offline"):
            raise ToolError("灯控网关离线")
        self.world.set_lamp(lamp, state)
        return {"applied": True}


class SimCloud(CloudBackend):
    def __init__(self, world: World):
        self.world = world

    def vision_judge(self, question: str, frames: List[Dict[str, Any]], evidence: bool = True) -> Dict[str, Any]:
        if not frames:
            raise ToolValidationError("vision.judge 需要至少一帧")
        preset = frames[0].get("preset", self.world.preset)
        targets = _targets_for(question)
        kinds = targets["kinds"]
        objs = [o for o in self.world.objects_at(preset) if not kinds or o.kind in kinds]

        evidence_list: List[Dict[str, Any]] = []
        for obj in objs:
            # 多帧 burst 里只要有一帧能看清，证据就成立；记下命中的那一帧
            hit_frame = None
            for frame in frames:
                if camera.verify_evidence(frame.get("path", ""), obj.bbox, obj.color):
                    hit_frame = frame
                    break
            evidence_list.append({
                "frame_id": (hit_frame or frames[0]).get("id", ""),
                "bbox": [round(v, 4) for v in obj.bbox],
                "label": obj.label,
                "kind": obj.kind,
                "verified": hit_frame is not None,
            })

        if objs:
            texts = list(dict.fromkeys(o.status_text for o in objs))
            conclusion = "；".join(texts)
            abnormal = any(o.abnormal for o in objs)
            entity = objs[0].entity
            kind = objs[0].kind
            all_verified = all(e["verified"] for e in evidence_list)
            confidence = 0.92 if all_verified else 0.45
            inconclusive = not all_verified
            description = "在 %s 机位取到 %d 个相关目标" % (preset, len(objs))
        else:
            conclusion = targets["absent"]
            abnormal = False
            entity = ""
            kind = "check"
            confidence = 0.5 if any(k in STATUS_KINDS for k in kinds) else 0.88
            inconclusive = any(k in STATUS_KINDS for k in kinds)
            description = "在 %s 机位未取到相关目标" % preset

        return {
            "question": question,
            "conclusion": conclusion,
            "description": description,
            "abnormal": abnormal,
            "confidence": confidence,
            "inconclusive": inconclusive,
            "evidence": evidence_list if evidence else [],
            "frame_ids": [f.get("id", "") for f in frames],
            "room": preset,
            "kind": kind,
            "entity": entity,
            "backend": "sim",
        }

    def ocr_extract(self, frame: Dict[str, Any], fields: List[str]) -> Dict[str, Any]:
        preset = frame.get("preset", self.world.preset)
        merged: Dict[str, str] = {}
        labels = []
        for obj in self.world.objects_at(preset):
            if obj.ocr:
                labels.append(obj.label)
                for key, value in obj.ocr.items():
                    # 同名字段（如多件快递的单号）合并保留，不让后一件覆盖前一件
                    values = merged.get(key, "").split("；") if merged.get(key) else []
                    if value not in values:
                        values.append(value)
                    merged[key] = "；".join(values)
        picked: Dict[str, str] = {}
        for want in fields:
            for key, value in merged.items():
                if want in key or key in want:
                    picked[key] = value
        return {
            "fields": redact_fields(picked),
            "redacted": True,
            "confidence": 0.9 if picked else 0.0,
            "source": labels,
            "backend": "sim",
        }
