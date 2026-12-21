"""空间记忆回放：把「上次在哪看到」变成能重新看的现场帧。

只读记忆库：按实体或事件号取最后一次检出，带上时间、房间、旧帧与红框；
同时给出同一实体的历史位置，位置变过就标 moved，记录超过一天标 stale，
提醒用户这是旧画面、可能已经不在原处。重新确认仍走 camera.capture + vision.judge。
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from .memory import EventStore

STALE_HOURS = 24.0


def _room_label(room: str) -> str:
    from .tools.builtin import PRESET_LABELS

    return PRESET_LABELS.get(room, room)


def _age_fields(ts: str, now: datetime) -> Dict[str, Any]:
    try:
        seen = datetime.fromisoformat(ts)
        age_hours = max(0.0, (now - seen).total_seconds() / 3600.0)
    except (TypeError, ValueError):
        age_hours = 0.0
    if age_hours < 1.0:
        age_text = "刚刚"
    elif age_hours < STALE_HOURS:
        age_text = "%d 小时前" % int(age_hours)
    else:
        age_text = "%d 天前" % int(age_hours // 24)
    return {
        "age_hours": round(age_hours, 2),
        "age_text": age_text,
        "stale": age_hours > STALE_HOURS,
    }


def build_replay(memory: EventStore, entity: Optional[str] = None,
                 event_id: Optional[int] = None, now: Optional[datetime] = None,
                 history_limit: int = 5) -> Optional[Dict[str, Any]]:
    now = now or datetime.now()
    card = None
    if event_id is not None:
        card = memory.get_event(int(event_id))
    elif entity:
        resolved = memory.find_entity(entity) or entity
        card = memory.last_seen(resolved, now)
    if card is None:
        return None

    if card.entity:
        history = memory.sightings(card.entity, limit=history_limit)
    else:
        history = memory.all(history_limit)
    if not any(h.event_id == card.event_id for h in history):
        history = [card] + history[:max(0, history_limit - 1)]

    room_label = _room_label(card.room)
    label = card.entity or card.kind or "目标"
    frame_path = card.frame_path or ""
    payload: Dict[str, Any] = {
        "event_id": card.event_id,
        "ts": card.ts,
        "room": card.room,
        "room_label": room_label,
        "entity": card.entity,
        "label": label,
        "kind": card.kind,
        "summary": card.summary,
        "confidence": card.confidence,
        "frame_path": frame_path,
        "frame_exists": bool(frame_path) and Path(frame_path).is_file(),
        "bbox": list(card.bbox or []),
        "moved": any(h.room != card.room for h in history[1:]),
        "history": [{
            "event_id": h.event_id, "ts": h.ts, "room": h.room,
            "room_label": _room_label(h.room),
            "summary": h.summary, "confidence": h.confidence,
        } for h in history],
    }
    payload.update(_age_fields(card.ts, now))
    return payload
