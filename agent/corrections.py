"""纠错即学习：把用户的一句纠正落成可追溯的修改。

纠错做两件事：
1. 改写命中的那条事件（实体 / 房间），同步实体索引与向量，之后问答直接生效；
2. 若这条事件来自某个技能，就替换技能里的旧标签与机位，校验后升版，旧版仍可回滚。

每次改写都在 corrections 表留一条来源记录（原值、新值、用户原话、时间），
不是悄悄改数据。
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from .memory import EventStore
from .skills import SkillStore, validate_skill

_ROOM_WORDS = [
    ("茶几", "table"), ("餐桌", "table"), ("书桌", "table"),
    ("厨房", "kitchen"), ("灶台", "kitchen"),
    ("门口", "door"), ("门厅", "door"), ("玄关", "door"), ("入户", "door"),
    ("客厅", "living"), ("沙发", "living"),
    ("归位", "home"), ("原位", "home"),
]

_ENTITY_PREFIXES = sorted([
    "那其实是", "其实是", "应该是", "那是一个", "那是个", "这个是", "那个是",
    "应该叫", "叫做", "这是", "那是", "我的", "我家的", "你的", "那个", "这个",
    "一个", "一只", "是", "叫",
], key=len, reverse=True)

_STOP_ENTITIES = {"", "那个", "这个", "它", "别的", "其他", "什么", "东西", "不对", "错的"}


def _clean_entity(raw: str) -> str:
    s = (raw or "").strip(" \t\r\n，,。.;；!！?？：:")
    s = re.split(r"[，,。；;]|(?:放在|位于|在)", s)[0].strip()
    changed = True
    while changed and s:
        changed = False
        for prefix in _ENTITY_PREFIXES:
            if s.startswith(prefix) and len(s) > len(prefix):
                s = s[len(prefix):].strip()
                changed = True
                break
    for suffix in ("啊", "哦", "呢", "吧", "呀"):
        if s.endswith(suffix) and len(s) > 1:
            s = s[:-1].strip()
    if s.endswith("的") and len(s) > 1:
        s = s[:-1].strip()
    if s in _STOP_ENTITIES:
        return ""
    return s


def parse_correction(text: str) -> Dict[str, Optional[str]]:
    """从自然语言纠正里解析出纠正后的实体名与房间；识别不到就留空。"""
    s = (text or "").strip()
    room: Optional[str] = None
    for word, preset in _ROOM_WORDS:
        if word in s:
            room = preset
            break

    entity: Optional[str] = None
    # 「是 B 不是 A」：先把否定放到后面说的口误也接住
    m = re.match(r"^(?:其实|应该)?是(.+?)[，,。；;\s]*不是", s)
    if m:
        entity = _clean_entity(m.group(1))

    if not entity and "不是" in s:
        tail = s.split("不是", 1)[1]
        m = re.search(r"(?:[，,。；;\s]*)(?:应该|其实)?(?:是|叫)(.+)$", tail)
        if m:
            entity = _clean_entity(m.group(1))

    if not entity:
        m = re.search(
            r"(?:不对|错了|认错了|看错了|认错)[，,。；;：:\s]*(?:那|这|它)?(?:个)?"
            r"(?:应该|其实)?(?:是|叫)(.+)$", s)
        if m:
            entity = _clean_entity(m.group(1))

    if not entity:
        m = re.search(r"(?:不对|错了|认错了|看错了)[，,。；;：:\s]+(?:那|这|它)?(?:个)?(.+)$", s)
        if m and not re.match(r"^(?:在|放|位于|位置|柜|桌|茶)", m.group(1).strip()):
            entity = _clean_entity(m.group(1))

    if not entity:
        m = re.match(r"^(?:应该|其实)?(?:叫|叫做|是)(.+)$", s)
        if m and not re.match(r"^(?:在|放|位于)", m.group(1).strip()):
            entity = _clean_entity(m.group(1))

    if entity and (len(entity) < 1 or len(entity) > 24):
        entity = None
    return {"entity": entity or None, "room": room}


def _replace_strings(value: Any, old: str, new: str) -> Any:
    if isinstance(value, str):
        return value.replace(old, new)
    if isinstance(value, list):
        return [_replace_strings(v, old, new) for v in value]
    if isinstance(value, dict):
        return {k: _replace_strings(v, old, new) for k, v in value.items()}
    return value


def _patch_skill(skill_store: SkillStore, skill_id: str, old_entity: str, new_entity: str,
                 old_room: str, new_room: str, text: str, now: datetime,
                 registry: Any = None, max_steps: int = 8, quiet_hours: str = "") -> Dict[str, Any]:
    try:
        base = skill_store.load(skill_id)
    except KeyError:
        return {"skill_id": skill_id, "upgraded": False, "reason": "技能不存在，未改技能"}

    candidate = base.bumped()
    changed: List[str] = []

    if old_entity and new_entity and old_entity != new_entity:
        candidate.description = _replace_strings(candidate.description, old_entity, new_entity)
        for step in candidate.steps:
            if "args" in step:
                step["args"] = _replace_strings(step["args"], old_entity, new_entity)
        if (candidate.description != base.description
                or candidate.steps != base.steps):
            changed.append("标签「%s」→「%s」" % (old_entity, new_entity))
            candidate.stats["entity"] = new_entity

    if old_room and new_room and old_room != new_room:
        room_changed = False
        for step in candidate.steps:
            if step.get("tool") in ("camera.capture", "ptz.goto"):
                args = step.get("args") or {}
                if args.get("preset") == old_room:
                    args["preset"] = new_room
                    step["args"] = args
                    room_changed = True
        if room_changed:
            changed.append("机位「%s」→「%s」" % (old_room, new_room))

    if not changed:
        return {"skill_id": skill_id, "upgraded": False,
                "reason": "技能步骤里没有可替换的旧标签或机位"}

    if registry is not None:
        problems = validate_skill(candidate, registry, max_steps, quiet_hours)
        if problems:
            return {"skill_id": skill_id, "upgraded": False,
                    "reason": "补丁未通过校验: %s" % "；".join(problems), "problems": problems}

    corr = list(candidate.stats.get("corrections") or [])
    corr.append({
        "ts": now.replace(microsecond=0).isoformat(),
        "source_text": text,
        "changes": changed,
    })
    candidate.stats["corrections"] = corr
    candidate.stats["last_patch"] = "用户纠错：" + "；".join(changed)
    skill_store.save(candidate)
    return {
        "skill_id": skill_id,
        "upgraded": True,
        "previous_version": base.version,
        "version": candidate.version,
        "diff": candidate.diff(base),
        "changes": changed,
    }


def learn_from_correction(text: str, memory: EventStore, event_id: Optional[int] = None,
                          skill_store: Optional[SkillStore] = None, registry: Any = None,
                          now: Optional[datetime] = None, max_steps: int = 8,
                          quiet_hours: str = "") -> Dict[str, Any]:
    """应用一句用户纠正，返回改了什么、技能是否升版。"""
    now = now or datetime.now()
    source = (text or "").strip()
    if not source:
        raise ValueError("纠正内容为空")

    if event_id is not None:
        card = memory.get_event(int(event_id))
    else:
        latest = memory.all(1)
        card = latest[0] if latest else None
    if card is None:
        raise ValueError("记忆库里没有可纠正的记录")

    parsed = parse_correction(source)
    if not parsed["entity"] and not parsed["room"]:
        raise ValueError("没有识别到纠正内容（示例：不是手表充电器，是剃须刀 / 位置不对，在茶几上）")

    changes: List[Dict[str, Any]] = []

    if parsed["entity"] and parsed["entity"] != card.entity:
        new_entity = parsed["entity"]
        old_entity = card.entity
        new_summary = card.summary
        if old_entity and old_entity in new_summary:
            new_summary = new_summary.replace(old_entity, new_entity)
        memory.update_event(card.event_id, entity=new_entity, summary=new_summary)
        cid = memory.add_correction(now, card.event_id, "entity", old_entity, new_entity,
                                    source, card.skill_id)
        changes.append({"field": "entity", "before": old_entity, "after": new_entity,
                        "correction_id": cid})

    if parsed["room"] and parsed["room"] != card.room:
        memory.update_event(card.event_id, room=parsed["room"])
        cid = memory.add_correction(now, card.event_id, "room", card.room, parsed["room"],
                                    source, card.skill_id)
        changes.append({"field": "room", "before": card.room, "after": parsed["room"],
                        "correction_id": cid})

    if not changes:
        return {"applied": False, "event_id": card.event_id, "changes": [],
                "parsed": parsed, "skill": None,
                "message": "这条记录已经是纠正后的内容"}

    entity_change = next((c for c in changes if c["field"] == "entity"), None)
    room_change = next((c for c in changes if c["field"] == "room"), None)
    skill_info = None
    if skill_store is not None and card.skill_id:
        skill_info = _patch_skill(
            skill_store, card.skill_id,
            entity_change["before"] if entity_change else "",
            entity_change["after"] if entity_change else "",
            room_change["before"] if room_change else "",
            room_change["after"] if room_change else "",
            source, now, registry=registry, max_steps=max_steps, quiet_hours=quiet_hours,
        )

    updated = memory.get_event(card.event_id)
    return {
        "applied": True,
        "event_id": card.event_id,
        "before": card.to_dict(),
        "after": updated.to_dict() if updated else None,
        "changes": changes,
        "parsed": parsed,
        "skill": skill_info,
    }
