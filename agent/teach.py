"""教一次技能：自然语言 → 结构化技能 → 静态校验 → 复述确认 → 注册入库。

规则解析器是 baseline（离线可用、结果可复现）；配置了大模型后由模型精修，
模型输出仍要过同一套静态校验，校验不过就退回规则结果。
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from .skills import Skill, SkillStore, validate_skill
from .tools.builtin import PRESET_LABELS
from .tools.registry import ToolRegistry

# (关键词, 机位, 检查问题, 实体, id 片段)
_OBJECTS: List[Tuple[List[str], str, str, str, str]] = [
    (["门窗", "窗户", "窗", "门"], "door", "门窗是否关闭", "门窗", "door"),
    (["燃气", "煤气", "灶", "火"], "kitchen", "燃气旋钮是否归位、灶上是否有火", "燃气", "gas"),
    (["水杯", "杯子", "水壶"], "table", "水杯是否已收起", "水杯", "cup"),
    (["快递", "包裹", "邮件"], "door", "门口是否有快递", "快递", "parcel"),
    (["烟雾", "水渍", "漏水", "积水"], "kitchen", "地面是否有水渍或烟雾", "水渍", "spill"),
    (["宠物", "猫", "狗"], "living", "宠物是否在视野内、有无异常", "宠物", "pet"),
]

_CN_NUM = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6,
           "七": 7, "八": 8, "九": 9, "十": 10, "十一": 11, "十二": 12}
_WEEKDAYS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 0, "天": 0}


def _cn_to_int(token: str) -> Optional[int]:
    if token.isdigit():
        return int(token)
    return _CN_NUM.get(token)


def parse_clock(text: str) -> Optional[Tuple[int, int]]:
    """「晚上10点半」「22:30」「早上7点」→ (时, 分)。"""
    m = re.search(r"(\d{1,2})[:：](\d{1,2})", text)
    if m:
        hour, minute = int(m.group(1)), int(m.group(2))
    else:
        m = re.search(r"([0-9]{1,2}|[零一二两三四五六七八九十]{1,3})\s*点\s*(半|[0-9]{1,2}\s*分?)?", text)
        if not m:
            return None
        hour = _cn_to_int(m.group(1))
        if hour is None:
            return None
        tail = (m.group(2) or "").strip()
        if tail == "半":
            minute = 30
        elif tail:
            digits = re.sub(r"\D", "", tail)
            minute = int(digits) if digits else 0
        else:
            minute = 0
    if any(w in text for w in ("下午", "傍晚", "晚上", "夜里", "夜间", "每晚", "今晚", "明晚", "夜晚")) \
            and hour < 12:
        hour += 12
    elif "中午" in text and hour < 11:
        hour += 12
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour, minute


def parse_trigger(text: str) -> Dict[str, Any]:
    """识别触发方式：定时 / 事件 / 语音 / 手动。"""
    if re.search(r"(如果|当|一旦|要是).{0,20}(时|的话|就)", text):
        cond = re.sub(r"^(如果|当|一旦|要是)", "", text)
        cond = re.split(r"(时|的话|就)", cond)[0].strip()
        return {"type": "event", "on": cond or text}

    if "每小时" in text:
        return {"type": "schedule", "cron": "0 * * * *"}

    clock = parse_clock(text)
    recurring = any(w in text for w in ("每", "天天", "每天", "每日", "每晚", "每早", "每夜"))
    if recurring and clock:
        hour, minute = clock
        dow = "*"
        m = re.search(r"每(?:周|星期|礼拜)([一二三四五六日天])", text)
        if m:
            dow = str(_WEEKDAYS[m.group(1)])
        return {"type": "schedule", "cron": "%d %d * * %s" % (minute, hour, dow)}

    m = re.search(r"「([^」]{2,20})」|“([^”]{2,20})”", text)
    if m:
        return {"type": "voice", "phrase": m.group(1) or m.group(2)}
    if "出门" in text:
        return {"type": "voice", "phrase": "我出门了"}
    if "回来" in text or "回家" in text:
        return {"type": "voice", "phrase": "我回来了"}
    return {"type": "manual"}


def find_objects(text: str) -> List[Tuple[str, str, str, str]]:
    """返回 (机位, 检查问题, 实体, id 片段) 列表，按出现顺序去重。

    「出门」「回家」里的「门」不是要检查的门窗，先剔掉再匹配关键词。
    """
    cleaned = re.sub(r"出门|回家|回来", "", text)
    found: List[Tuple[str, str, str, str]] = []
    seen = set()
    for keywords, preset, question, entity, slug in _OBJECTS:
        if any(k in cleaned for k in keywords) and slug not in seen:
            seen.add(slug)
            found.append((preset, question, entity, slug))
    return found


def _make_skill_id(trigger: Dict[str, Any], slugs: List[str], text: str) -> str:
    base = "_".join(slugs) if slugs else "custom"
    if trigger.get("type") == "schedule":
        parts = trigger.get("cron", "0 0 * * *").split()
        hour = int(parts[1]) if len(parts) > 1 else 0
        prefix = "night" if hour >= 19 or hour < 5 else "daily"
        if "出门" in text:
            prefix = "leave"
        if prefix == "night" and set(slugs) == {"door", "gas"}:
            return "night_check"
        return "%s_check_%s" % (prefix, base) if base != "custom" else "%s_check" % prefix
    if trigger.get("type") == "voice":
        return "voice_%s" % base if base != "custom" else "voice_task"
    if trigger.get("type") == "event":
        return "on_%s" % base if base != "custom" else "on_event"
    return "manual_%s" % base if base != "custom" else "manual_task"


def propose_skill(text: str, registry: ToolRegistry, store: Optional[SkillStore] = None,
                  now: Optional[datetime] = None, burst: int = 3) -> Skill:
    """规则解析出候选技能（尚未入库）。"""
    now = now or datetime.now()
    trigger = parse_trigger(text)
    objects = find_objects(text)
    if not objects:
        objects = [("home", "画面中是否有需要处理的异常", "异常", "custom")]

    steps: List[Dict[str, Any]] = []
    criteria: List[str] = []
    for preset, question, entity, _slug in objects:
        # camera.capture 带 preset 时内部先转云台，省掉一次工具往返
        steps.append({"tool": "camera.capture", "args": {"preset": preset, "burst": burst}})
        steps.append({"tool": "vision.judge", "args": {"question": question, "evidence": True}})
        criteria.append("「%s」有明确结论" % entity)

    steps.append({"tool": "speaker.speak",
                  "args": {"text": "检查完成：{{result}}", "level": "info"}})
    steps.append({"tool": "notify.push",
                  "args": {"level": "warn", "title": "小满巡检发现异常", "body": "{{result}}"},
                  "when": {"from": "vision.judge", "field": "abnormal", "equals": True, "any": True}})

    skill_id = _make_skill_id(trigger, [o[3] for o in objects], text)
    if store is not None:
        existing = store.versions(skill_id)
        if existing:
            skill_id = "%s_%d" % (skill_id, len(existing) + 1)

    return Skill(
        skill_id=skill_id,
        version=1,
        description=text.strip(),
        trigger=trigger,
        preconditions=["cloud_online", "ptz_ready"],
        steps=steps,
        success_criteria=criteria or ["所有检查项均有明确结论"],
        fallback=["retry_once", "notify_human"],
        source_text=text.strip(),
        created=now.replace(microsecond=0).isoformat(),
    )


def propose_with_llm(text: str, llm: Any, registry: ToolRegistry,
                     baseline: Skill) -> Optional[Skill]:
    """让大模型把同一句话精修成技能 JSON；失败返回 None，由调用方退回 baseline。"""
    schema_hint = json.dumps(baseline.to_dict(), ensure_ascii=False, indent=2)
    prompt = (
        "把下面这句家庭需求改写成结构化技能 JSON，字段与示例完全一致，"
        "只输出 JSON，不要解释。\n\n示例：\n%s\n\n需求：%s" % (schema_hint, text)
    )
    try:
        res = llm.chat([{"role": "user", "content": prompt}])
    except Exception:
        return None
    content = (res.content or "").strip()
    m = re.search(r"\{.*\}", content, re.S)
    if not m:
        return None
    try:
        raw = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    raw.setdefault("skill_id", baseline.skill_id)
    raw.setdefault("version", baseline.version)
    raw.setdefault("source_text", text)
    skill = Skill.from_dict(raw)
    problems = validate_skill(skill, registry)
    return None if problems else skill


def describe(skill: Skill) -> str:
    """向用户复述一句，等确认。"""
    trigger = skill.trigger or {}
    if trigger.get("type") == "schedule":
        cron = trigger.get("cron", "")
        parts = cron.split()
        if len(parts) == 5:
            when = "%s %02d:%02d" % ("每天" if parts[4] == "*" else "每周" + parts[4],
                                     int(parts[1]), int(parts[0]))
        else:
            when = cron
    elif trigger.get("type") == "event":
        when = "当「%s」时" % trigger.get("on", "")
    elif trigger.get("type") == "voice":
        when = "听到「%s」时" % trigger.get("phrase", "")
    else:
        when = "你手动触发时"

    views = []
    for step in skill.steps:
        args = step.get("args") or {}
        if step.get("tool") in ("ptz.goto", "camera.capture") and args.get("preset"):
            views.append(PRESET_LABELS.get(args["preset"], args["preset"]))
    views = list(dict.fromkeys(views)) or ["当前机位"]
    questions = [s["args"]["question"] for s in skill.steps
                 if s.get("tool") == "vision.judge" and "question" in (s.get("args") or {})]
    tail = "；发现异常会推送给你" if any(s.get("tool") == "notify.push" for s in skill.steps) else ""
    return "我学会了「%s」：%s依次查看%s，检查%s，完成后播报%s。确认吗？" % (
        skill.skill_id, when, "、".join(views), "、".join(questions) or "有无异常", tail)


def register(skill: Skill, store: SkillStore, registry: ToolRegistry, confirmed: bool,
             max_steps: int = 8, quiet_hours: str = "", now: Optional[datetime] = None) -> Optional[Skill]:
    """校验并入库；confirmed=False 时只校验不入库。已存在同 id 则版本号接续。"""
    problems = validate_skill(skill, registry, max_steps, quiet_hours)
    if problems:
        raise ValueError("技能未通过静态校验: " + "; ".join(problems))
    if not confirmed:
        return None
    latest = store.latest_version(skill.skill_id)
    if latest is not None:
        skill.version = latest + 1
    skill.created = (now or datetime.now()).replace(microsecond=0).isoformat()
    store.save(skill)
    return skill
