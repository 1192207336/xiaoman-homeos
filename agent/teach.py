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
from .tools.builtin import LAMP_LABELS, PRESET_LABELS
from .tools.registry import ToolRegistry

# (关键词, 机位, 检查问题, 实体, id 片段)
_OBJECTS: List[Tuple[List[str], str, str, str, str]] = [
    (["手表充电器", "充电器", "充电线"], "home", "画面里有没有白色手表充电器或白色充电线、在什么位置", "手表充电器", "charger"),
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

# (关键词, 灯位, 中文名)
_LIGHTS: List[Tuple[List[str], str, str]] = [
    (["吸顶灯", "顶灯", "客厅灯", "大灯"], "ceiling", "吸顶灯"),
    (["台灯", "书桌灯"], "desk", "台灯"),
    (["落地灯"], "floor", "落地灯"),
    (["全屋灯", "所有灯", "全部灯", "灯"], "all", "全屋灯"),
]
_LIGHT_STATES = [("blink", ("闪",)), ("off", ("关掉", "熄灭", "关了")), ("on", ("开", "亮", "点亮"))]


def parse_light(text: str) -> Optional[Tuple[str, str]]:
    """「有异常就闪吸顶灯」→ ("ceiling", "blink")；没提到灯的反应返回 None。

    只认「……就/则/后 + 灯」这种反应句式：灯这类会改变环境的动作必须挂在条件上，
    不接受「帮我把灯打开」这类无条件直接控制（底盘移动另有自身限幅与避障急停）。
    """
    if not re.search(r"(就|则|后|时)\D{0,4}(开|亮|闪|关|熄)", text):
        return None
    state = None
    for candidate, verbs in _LIGHT_STATES:
        if any(v in text for v in verbs):
            state = candidate
            break
    if state is None:
        return None
    for keywords, lamp, _label in _LIGHTS:
        if any(k in text for k in keywords):
            return lamp, state
    return "all", state


_DOSE_TOKEN = r"(半片|半颗|半粒|[0-9]+(?:\.[0-9]+)?片|[0-9]+颗|[一二两三四五六七八九十]+片|[一二两三四五六七八九十]+颗)"


def parse_med_plan(text: str) -> Optional[Dict[str, str]]:
    """「吃半片非布司他」「吃非布司他半片」→ {name, dose}；没有明确剂量则返回 None。"""
    if not text:
        return None
    patterns = [
        r"(?:吃|服用|服)\s*" + _DOSE_TOKEN + r"\s*([\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z0-9]{1,11})",
        r"(?:吃|服用|服)\s*([\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z0-9]{1,11})\s*" + _DOSE_TOKEN,
    ]
    for pat in patterns:
        m = re.search(pat, text)
        if not m:
            continue
        if pat == patterns[0]:
            dose_raw, name = m.group(1), m.group(2)
        else:
            name, dose_raw = m.group(1), m.group(2)
        name = re.split(r"然后|并且|而且|就|再|提醒|确认|以后|每天|隔天|隔一天", name)[0]
        name = name.strip("的")
        if len(name) < 2 or name in ("药", "吃药", "服药", "用药"):
            continue
        dose = "半片" if dose_raw in ("半颗", "半粒") else dose_raw
        return {"name": name, "dose": dose}
    return None


def parse_reminder(text: str) -> Optional[Dict[str, Any]]:
    """「每天 8 点提醒我吃药」→ 纯提醒模板；带药名+剂量（如吃半片非布司他）走拍照留证模板。"""
    plan = parse_med_plan(text)
    if not re.search(r"(吃药|服药|用药)", text) and plan is None:
        return None
    if not re.search(r"(提醒|叫我|闹钟|该|记得)", text):
        return None
    out = {
        "title": "该吃药了",
        "body": "到点了，记得按时吃药（{{time}}）",
        "speech": "提醒你：该吃药了。",
        "notify_title": "吃药提醒",
    }
    if plan:
        out["plan"] = plan
    return out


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


def parse_trigger(text: str, now: Optional[datetime] = None) -> Dict[str, Any]:
    """识别触发方式：定时 / 事件 / 语音 / 手动。"""
    if re.search(r"(如果|当|一旦|要是).{0,20}(时|的话|就)", text):
        cond = re.sub(r"^(如果|当|一旦|要是)", "", text)
        cond = re.split(r"(时|的话|就)", cond)[0].strip()
        return {"type": "event", "on": cond or text}

    if re.search(r"隔一天|隔天|每隔一天|每两天|每2天|每两日|每2日|两天一次", text):
        hour, minute = parse_clock(text) or (8, 0)
        anchor = (now or datetime.now()).strftime("%Y-%m-%d")
        return {"type": "schedule", "cron": "%d %d * * *" % (minute, hour),
                "every_days": 2, "anchor": anchor}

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
    trigger = parse_trigger(text, now=now)

    reminder = parse_reminder(text)
    if reminder:
        if reminder.get("plan"):
            plan = reminder["plan"]
            if trigger.get("type") == "schedule":
                skill_id = ("med_every_other_day"
                            if int(trigger.get("every_days", 1) or 1) == 2
                            else "med_photo_reminder")
            elif trigger.get("type") == "voice":
                skill_id = "voice_med_reminder_photo"
            else:
                skill_id = "manual_med_reminder_photo"
            if store is not None:
                existing = store.versions(skill_id)
                if existing:
                    skill_id = "%s_%d" % (skill_id, len(existing) + 1)
            steps = [{
                "tool": "med.remind_confirm",
                "args": {"expected": plan["name"], "dose": plan["dose"],
                         "preset": "home", "confirm_timeout": 45},
            }]
            return Skill(
                skill_id=skill_id,
                version=1,
                description=text.strip(),
                trigger=trigger,
                preconditions=[],
                steps=steps,
                success_criteria=["提醒已显示并播报"],
                fallback=["retry_once", "notify_human"],
                source_text=text.strip(),
                created=now.replace(microsecond=0).isoformat(),
            )
        if trigger.get("type") == "schedule":
            skill_id = "daily_med_reminder"
        elif trigger.get("type") == "voice":
            skill_id = "voice_med_reminder"
        else:
            skill_id = "manual_med_reminder"
        if store is not None:
            existing = store.versions(skill_id)
            if existing:
                skill_id = "%s_%d" % (skill_id, len(existing) + 1)
        steps = [
            {"tool": "screen.show",
             "args": {"title": reminder["title"], "body": reminder["body"]}},
            {"tool": "speaker.speak",
             "args": {"text": reminder["speech"], "level": "info"}},
            {"tool": "notify.push",
             "args": {"level": "info", "title": reminder["notify_title"],
                      "body": reminder["body"]}},
        ]
        return Skill(
            skill_id=skill_id,
            version=1,
            description=text.strip(),
            trigger=trigger,
            preconditions=[],
            steps=steps,
            success_criteria=["提醒已显示并播报"],
            fallback=["retry_once", "notify_human"],
            source_text=text.strip(),
            created=now.replace(microsecond=0).isoformat(),
        )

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

    light = parse_light(text)
    if light:
        # 灯挂在「看到异常」这个条件上，顺序是：先亮灯提醒，再播报，再推送
        steps.append({"tool": "lamp.set", "args": {"lamp": light[0], "state": light[1]},
                      "when": {"from": "vision.judge", "field": "abnormal", "equals": True, "any": True}})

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
            cadence = "每天" if parts[4] == "*" else "每周" + parts[4]
            every = int(trigger.get("every_days", 1) or 1)
            if every > 1:
                cadence = "每%d天（隔一天）" % every if every == 2 else "每%d天" % every
                anchor = trigger.get("anchor", "")
                when = "%s %02d:%02d（从 %s 起）" % (cadence, int(parts[1]),
                                                    int(parts[0]), anchor)
            else:
                when = "%s %02d:%02d" % (cadence, int(parts[1]), int(parts[0]))
        else:
            when = cron
    elif trigger.get("type") == "event":
        when = "当「%s」时" % trigger.get("on", "")
    elif trigger.get("type") == "voice":
        when = "听到「%s」时" % trigger.get("phrase", "")
    else:
        when = "你手动触发时"

    med_step = next((s for s in skill.steps if s.get("tool") == "med.remind_confirm"), None)
    if med_step:
        a = med_step.get("args") or {}
        return ("我学会了「%s」：%s 提醒你吃「%s%s」，确认时立即拍照留证并记入用药日志，"
                "超时或点稍后提醒只记未确认、不记已服药。确认吗？" % (
                    skill.skill_id, when, a.get("dose", ""), a.get("expected", "")))

    if not any(s.get("tool") in ("camera.capture", "vision.judge", "ptz.goto", "ptz.move")
               for s in skill.steps):
        title = next((s["args"].get("title", "") for s in skill.steps
                      if s.get("tool") == "screen.show" and "title" in (s.get("args") or {})), "")
        title = title or next((s["args"].get("text", "") for s in skill.steps
                               if s.get("tool") == "speaker.speak"), "到点了")
        tail = "，并推送提醒" if any(s.get("tool") == "notify.push" for s in skill.steps) else ""
        return "我学会了「%s」：%s 提醒你「%s」%s。确认吗？" % (
            skill.skill_id, when, title, tail)

    views = []
    for step in skill.steps:
        args = step.get("args") or {}
        if step.get("tool") in ("ptz.goto", "camera.capture") and args.get("preset"):
            views.append(PRESET_LABELS.get(args["preset"], args["preset"]))
    views = list(dict.fromkeys(views)) or ["当前机位"]
    questions = [s["args"]["question"] for s in skill.steps
                 if s.get("tool") == "vision.judge" and "question" in (s.get("args") or {})]
    lights = [s["args"] for s in skill.steps if s.get("tool") == "lamp.set"]
    reacts = []
    if lights:
        verb = {"on": "打开", "off": "关掉", "blink": "闪烁"}
        reacts.append("先%s" % "、".join("%s%s" % (LAMP_LABELS.get(a["lamp"], a["lamp"]),
                                                 verb[a["state"]]) for a in lights))
    if any(s.get("tool") == "notify.push" for s in skill.steps):
        reacts.append("再推送给你")
    tail = "；发现异常" + "、".join(reacts) if reacts else ""
    return "我学会了「%s」：%s 依次查看%s，检查%s，完成后播报%s。确认吗？" % (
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
