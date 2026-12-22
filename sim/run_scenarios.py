"""演示场景端到端跑通。

不依赖开发板，也不依赖 API key：身体用模拟器，云端理解用带像素校验的替身，
规划用脚本化后端。场景里的结论都来自合成帧与事件库，不是写死的文本。
"""
from __future__ import annotations

import json
import shutil
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from agent.config import ROOT, Config
from agent.console import utf8_stdio
from agent.corrections import learn_from_correction
from agent.llm.scripted import ScriptedClient
from agent.memory import EventStore
from agent.planner import Planner, RunRecord
from agent.qa import answer
from agent.review import apply_run
from agent.skills import SkillStore
from agent.teach import describe, propose_skill, register
from agent.tools.builtin import build_registry
from firmware.gating import Gate

from . import camera
from .backends import SimBackend, SimCloud
from .world import SimObject, World

DEMO_DIR = ROOT / "demo"
FRAMES_DIR = DEMO_DIR / "frames"

# ---------------- 场景脚本（替代大模型逐步决策） ----------------
FIND_CHARGER_SCRIPT = [
    {"name": "camera.capture", "arguments": {"preset": "home", "burst": 3}, "say": "固定机位拍一张"},
    {"name": "vision.judge", "arguments": {
        "question": "画面里有没有白色手表充电器或白色充电线？在什么位置？", "evidence": True}},
    {"name": "screen.show", "arguments": {"title": "找到了：手表充电器", "body": "{{result}}",
                                          "image": "{{frame0}}"}},
    {"name": "speaker.speak", "arguments": {"text": "帮你找到了：{{result}}", "level": "info"}},
]

ALARM_SCRIPT = [
    {"name": "camera.capture", "arguments": {"preset": "door", "burst": 3}},
    {"name": "vision.judge", "arguments": {"question": "门口是否有陌生人", "evidence": True}},
    {"name": "speaker.speak", "arguments": {"text": "注意：{{result}}", "level": "warn"}},
    {"name": "notify.push", "arguments": {"level": "urgent", "title": "陌生人进门",
                                          "body": "{{result}}", "evidence": ["{{frame0}}"]}},
    {"name": "mic.listen", "arguments": {"seconds": 2}},
    {"name": "speaker.speak", "arguments": {"text": "收到，已记录。", "level": "info"}},
]

RECALL_CONFIRM_SCRIPT = [
    {"name": "camera.capture", "arguments": {"preset": "living", "burst": 3}},
    {"name": "vision.judge", "arguments": {"question": "护照是否在画面中", "evidence": True}},
    {"name": "speaker.speak", "arguments": {"text": "刚确认：{{result}}", "level": "info"}},
]

PASSPORT_SCRIPT = [
    {"name": "camera.capture", "arguments": {"preset": "living", "burst": 3}},
    {"name": "vision.judge", "arguments": {"question": "护照是否在画面中", "evidence": True}},
]


class Ctx:
    """一次演示共享的运行上下文。"""

    def __init__(self) -> None:
        self.config = Config()
        self.config.data_dir = ROOT / "data"
        self.config.ensure_dirs()
        self.registry = build_registry()
        self.memory = EventStore(self.config.db_path)
        self.store = SkillStore(self.config.skills_dir)
        self.world = World().default_home()
        self.backend = SimBackend(self.world, FRAMES_DIR)
        self.cloud = SimCloud(self.world)
        self.checks: List[Dict[str, Any]] = []
        self.sections: List[Dict[str, Any]] = []

    def planner(self, script: List[Dict[str, Any]], now: datetime,
                final: str = "任务完成，结论已入库。") -> Planner:
        llm = ScriptedClient.from_script(script, final=final)
        return Planner(llm, self.registry, self.config, memory=self.memory,
                       skill_store=self.store, now_fn=lambda: now,
                       backend=self.backend, cloud=self.cloud)

    def check(self, name: str, ok: bool, detail: str = "") -> None:
        self.checks.append({"name": name, "ok": bool(ok), "detail": detail})

    def section(self, title: str, body: Dict[str, Any]) -> None:
        self.sections.append({"title": title, "body": body})


def _to_small_gray(image) -> bytes:
    small = image.convert("L").resize((32, 24))
    return bytes(small.getdata())


def _lines(record: RunRecord) -> List[str]:
    out = []
    for s in record.steps:
        if s.ok:
            obs = s.observation or {}
            summary = obs.get("conclusion") or obs.get("text") or obs.get("preset") or ""
            out.append("  %-16s %s" % (s.tool, summary))
        else:
            out.append("  %-16s 失败：%s" % (s.tool, s.error))
    return out


# ---------------- 场景 1：帮忙找我的手表充电器 ----------------
def scenario_find_charger(ctx: Ctx) -> Dict[str, Any]:
    now = datetime(2026, 12, 13, 8, 30)
    ctx.world.default_home()
    ctx.world.screens = []
    ctx.world.speeches = []
    before = len(ctx.memory.all(500))
    record = ctx.planner(FIND_CHARGER_SCRIPT, now).run("帮我找我的手表充电器", trigger="voice")
    after = ctx.memory.all(500)
    new_events = after[:len(after) - before]

    spoken = ctx.world.speeches[-1] if ctx.world.speeches else ""
    screen = ctx.world.screens[-1] if ctx.world.screens else {}

    # 重复执行稳定性：同一世界再问一遍，结论应一致
    record2 = ctx.planner(FIND_CHARGER_SCRIPT, now + timedelta(minutes=1)).run("帮我找我的手表充电器")
    conclusions_1 = [s.observation.get("conclusion") for s in record.steps
                     if s.tool == "vision.judge" and s.ok]
    conclusions_2 = [s.observation.get("conclusion") for s in record2.steps
                     if s.tool == "vision.judge" and s.ok]

    ctx.check("事件库新增 1 条含关键帧与时间戳的事件", len(new_events) == 1,
              "实际 %d 条" % len(new_events))
    ctx.check("关键帧与证据区域落盘", all(e.frame_path and e.bbox for e in new_events),
              "; ".join("%s bbox=%s" % (e.room, e.bbox) for e in new_events))
    ctx.check("结论指出手表充电器的位置", bool(conclusions_1) and "手表充电器" in conclusions_1[0]
              and "下方" in conclusions_1[0], "；".join(conclusions_1))
    ctx.check("屏幕上显示证据卡", "充电器" in (screen.get("title") or "")
              and "手表充电器" in (screen.get("body") or ""),
              json.dumps(screen, ensure_ascii=False))
    screen_image = Path(screen.get("image") or "")
    ctx.check("结果卡展示原图并用红框标出目标",
              bool(screen.get("image")) and screen_image.exists()
              and screen.get("bbox") == [0.48, 0.62, 0.3, 0.24] and bool(screen.get("label")),
              "image=%s bbox=%s label=%s" % (screen.get("image"), screen.get("bbox"),
                                             screen.get("label")))
    ctx.check("播报包含手表充电器", "手表充电器" in spoken, spoken)
    ctx.check("重复执行结论一致", conclusions_1 == conclusions_2 and len(conclusions_1) == 1,
              "；".join(conclusions_1))

    body = {
        "输入": "「帮我找我的手表充电器」",
        "步骤": _lines(record),
        "屏幕": screen,
        "播报": spoken,
        "新增事件": [{"ts": e.ts, "room": e.room, "summary": e.summary, "confidence": e.confidence}
                 for e in new_events],
        "status": record.status,
    }
    ctx.section("场景 1 · 帮忙找我的手表充电器", body)
    return body


# ---------------- 场景 2：教一次技能 ----------------
def scenario_teach(ctx: Ctx) -> Dict[str, Any]:
    ctx.world.default_home()
    teach_now = datetime(2026, 12, 13, 21, 50)
    text = "以后每晚 10 点检查门窗和燃气"
    skill = propose_skill(text, ctx.registry, ctx.store, now=teach_now)
    recap = describe(skill)
    registered = register(skill, ctx.store, ctx.registry, confirmed=True,
                          max_steps=ctx.config.safety.max_steps,
                          quiet_hours=ctx.config.safety.quiet_hours, now=teach_now)

    # 第一次到点执行：燃气旋钮被箱子挡住，单次拍摄看不清
    ctx.world.occlude("gas", "kitchen", True)
    run1_now = datetime(2026, 12, 13, 22, 0)
    rec1 = ctx.planner([], run1_now).run_skill(registered)
    it1 = apply_run(registered, rec1, ctx.store, ctx.registry, run1_now)

    v2 = ctx.store.load(registered.skill_id)
    diff = v2.diff(registered)

    # 次日同一时刻执行修订后的版本：二次确认时遮挡已挪开
    run2_now = datetime(2026, 12, 14, 22, 0)
    rec2 = ctx.planner([], run2_now).run_skill(v2)
    it2 = apply_run(v2, rec2, ctx.store, ctx.registry, run2_now)

    ctx.check("一句话固化为结构化技能", registered is not None and len(registered.steps) == 6,
              "skill_id=%s v%d steps=%d" % (registered.skill_id, registered.version, len(registered.steps)))
    ctx.check("触发解析为每晚 22:00", registered.trigger.get("cron") == "0 22 * * *",
              json.dumps(registered.trigger, ensure_ascii=False))
    ctx.check("首次执行后自评并升版", it1["upgraded"] and it1["version"] == 2,
              "eval=%s diff=%s" % (it1["eval"]["status"], " | ".join(it1.get("diff", []))))
    ctx.check("旧版保留可回滚", set(ctx.store.versions(registered.skill_id)) >= {1, 2},
              "版本 %s" % ctx.store.versions(registered.skill_id))
    ctx.check("修订后第二次执行成功", it2["eval"]["status"] == "success",
              "eval=%s reason=%s" % (it2["eval"]["status"], it2["eval"]["reason"]))
    ctx.check("两次执行日志可查", (ctx.config.runs_dir / ("%s.json" % rec1.run_id)).exists()
              and (ctx.config.runs_dir / ("%s.json" % rec2.run_id)).exists(),
              "%s, %s" % (rec1.run_id, rec2.run_id))

    body = {
        "输入": "「%s」" % text,
        "复述确认": recap,
        "技能 v1": registered.to_dict(),
        "首次执行": {"now": run1_now.isoformat(), "status": rec1.status, "步骤": _lines(rec1),
                 "自评": it1["eval"], "补丁": it1.get("patch_notes", "")},
        "v1 → v2 diff": diff,
        "次日执行": {"now": run2_now.isoformat(), "status": rec2.status, "步骤": _lines(rec2),
                 "自评": it2["eval"]},
    }
    ctx.section("场景 2 · 教一次技能", body)
    return body


# ---------------- 场景 3：异常告警 ----------------
def scenario_alarm(ctx: Ctx) -> Dict[str, Any]:
    now = datetime(2026, 12, 13, 19, 0)
    ctx.world.default_home()
    ctx.world.speeches = []
    ctx.world.moves = []
    ctx.world.say("知道了")

    # 端侧门控：先给两帧无人的画面，再给两帧有人的画面
    gate = Gate()
    empty_a, _ = camera.render(ctx.world, "door", 0)
    empty_b, _ = camera.render(ctx.world, "door", 1)
    gate.update(_to_small_gray(empty_a), now_s=0.0)
    idle = gate.update(_to_small_gray(empty_b), now_s=1.0)

    person = ctx.world.add(SimObject(
        kind="person", label="PERSON", preset="door",
        bbox=(0.36, 0.18, 0.20, 0.60), color=(150, 70, 70),
        status_text="有陌生人进门", entity="陌生人", abnormal=True,
    ))
    hit_a, _ = camera.render(ctx.world, "door", 2)
    person.bbox = (0.56, 0.18, 0.20, 0.60)  # 人往屋里走了几步，帧差应持续存在
    hit_b, _ = camera.render(ctx.world, "door", 3)
    g1 = gate.update(_to_small_gray(hit_a), model_conf=0.72, sound_event=True, now_s=2.0)
    g2 = gate.update(_to_small_gray(hit_b), model_conf=0.72, now_s=3.0)

    t0 = time.perf_counter()
    record = ctx.planner(ALARM_SCRIPT, now).run("门口疑似有人闯入，请复核并告警", trigger="event")
    latency = time.perf_counter() - t0

    notify = next((s for s in record.steps if s.tool == "notify.push" and s.ok), None)
    listened = next((s for s in record.steps if s.tool == "mic.listen" and s.ok), None)
    judge = next((s for s in record.steps if s.tool == "vision.judge" and s.ok), None)
    evidence = (judge.observation or {}).get("evidence", []) if judge else []

    ctx.check("无人时门控不触发", not idle["trigger"], "score=%.3f" % idle["score"])
    ctx.check("有人时门控触发上传", g2["trigger"], "score=%.3f reasons=%s" % (g2["score"], g2["reasons"]))
    ctx.check("复核结论带已校验的证据区域", bool(evidence) and all(e["verified"] for e in evidence),
              json.dumps(evidence, ensure_ascii=False))
    ctx.check("按 urgent 分级推送", notify is not None and (notify.observation or {}).get("level") == "urgent",
              json.dumps((notify.observation or {}) if notify else {}, ensure_ascii=False))
    ctx.check("语音「知道了」闭环", listened is not None
              and (listened.observation or {}).get("text") == "知道了",
              json.dumps((listened.observation or {}) if listened else {}, ensure_ascii=False))

    body = {
        "输入": "端侧门控事件（门口出现人形 + 声音事件）",
        "门控": {"空闲帧": idle, "命中帧": [g1, g2], "统计": gate.stats()},
        "步骤": _lines(record),
        "证据": evidence,
        "告警延迟": "%.3f s（模拟环境墙钟耗时，真实设备需板测）" % latency,
        "通知": (notify.observation or {}) if notify else {},
        "语音": (listened.observation or {}) if listened else {},
    }
    ctx.section("场景 3 · 异常告警", body)
    return body


# ---------------- 场景 4：语音回溯 ----------------
def scenario_recall(ctx: Ctx) -> Dict[str, Any]:
    ctx.world.default_home()
    ctx.world.add(SimObject(
        kind="document", label="PASSPORT", preset="living",
        bbox=(0.48, 0.34, 0.12, 0.17), color=(160, 60, 60),
        status_text="护照在客厅书架上", entity="护照",
    ))
    # 昨天傍晚见过护照
    seen_now = datetime(2026, 12, 12, 18, 40)
    ctx.planner(PASSPORT_SCRIPT, seen_now).run("记录一下客厅", trigger="schedule")

    now = datetime(2026, 12, 13, 20, 10)
    question = "我护照放哪了"
    result = answer(question, ctx.memory, llm=None, now=now, top_k=3)
    card = result["cards"][0] if result["cards"] else {}

    ctx.world.say("好啊")
    record = ctx.planner(RECALL_CONFIRM_SCRIPT, now).run("用户同意后转到客厅确认护照位置",
                                                        trigger="voice")

    ctx.check("实体命中并定位到最后一次检出", result["entity"] == "护照"
              and card.get("room") == "living", "entity=%s room=%s" % (result["entity"], card.get("room")))
    ctx.check("回答含时间、房间、置信度", all(k in result["answer"] for k in ("2026-12-12", "客厅", "0.9")),
              result["answer"])
    ctx.check("附证据卡", len(result["cards"]) >= 1,
              json.dumps(result["cards"], ensure_ascii=False))
    judges = [s for s in record.steps if s.tool == "vision.judge" and s.ok]
    confirmed = (judges[-1].observation or {}).get("conclusion", "") if judges else ""
    ctx.check("云台转向拍照确认", bool(judges) and "护照" in confirmed, confirmed)

    body = {
        "输入": "「%s」" % question,
        "检索": {"实体": result["entity"], "时间解析": "无时间词 → 取最近一次检出"},
        "回答": result["answer"],
        "证据卡": result["cards"],
        "确认动作": _lines(record),
    }
    ctx.section("场景 4 · 语音回溯", body)
    return body


# ---------------- 场景 6：纠错即学习 + 空间记忆回放 ----------------
def scenario_correct_replay(ctx: Ctx) -> Dict[str, Any]:
    """用户纠正一次识别结果：记忆与技能一起改；再回放旧帧，标出位置变化。"""
    now = datetime(2026, 12, 13, 9, 0)
    ctx.world.default_home()
    ctx.world.screens = []
    ctx.world.speeches = []
    ctx.world.add(SimObject(
        kind="razor", label="RAZOR", preset="living",
        bbox=(0.30, 0.40, 0.16, 0.15), color=(90, 90, 120),
        status_text="剃须刀在客厅书架上", entity="剃须刀",
    ))
    # 更早一次在客厅见过剃须刀，作为空间历史
    seen = datetime(2026, 12, 12, 18, 0)
    ctx.planner([
        {"name": "camera.capture", "arguments": {"preset": "living", "burst": 2}},
        {"name": "vision.judge", "arguments": {"question": "画面里有没有剃须刀", "evidence": True}},
    ], seen).run("记录客厅", trigger="schedule")

    skill = propose_skill("帮我找我的手表充电器", ctx.registry, ctx.store, now=now)
    registered = register(skill, ctx.store, ctx.registry, confirmed=True,
                          max_steps=ctx.config.safety.max_steps,
                          quiet_hours=ctx.config.safety.quiet_hours, now=now)
    rec = ctx.planner(FIND_CHARGER_SCRIPT, now).run("帮我找我的手表充电器",
                                                    trigger="voice", skill=registered)
    event_id = rec.events[0]
    before = ctx.memory.get_event(event_id)

    fixed = learn_from_correction(
        "不是手表充电器，是剃须刀，在茶几上", ctx.memory, event_id=event_id,
        skill_store=ctx.store, registry=ctx.registry, now=now + timedelta(minutes=2),
        max_steps=ctx.config.safety.max_steps, quiet_hours=ctx.config.safety.quiet_hours)
    after = ctx.memory.get_event(event_id)
    answered = answer("我的剃须刀放哪了", ctx.memory, llm=None, now=now + timedelta(minutes=5))

    skill_info = fixed.get("skill") or {}
    v2 = ctx.store.load(registered.skill_id)
    v2_judge = next(s for s in v2.steps if s["tool"] == "vision.judge")
    v2_capture = next(s for s in v2.steps if s["tool"] == "camera.capture")
    back = ctx.store.rollback(registered.skill_id, 1)
    v1_restored = ctx.store.load(registered.skill_id, 1)
    v1_capture = next(s for s in v1_restored.steps if s["tool"] == "camera.capture")

    replay_now = now + timedelta(days=2)
    ctx.world.screens = []
    replay_rec = ctx.planner([
        {"name": "memory.replay", "arguments": {"entity": "剃须刀"}},
    ], replay_now).run("回放一下上次看到剃须刀的位置")
    replay_obs = replay_rec.observation("memory.replay") or {}
    screen = ctx.world.screens[-1] if ctx.world.screens else {}
    stale_answer = answer("我的剃须刀还在吗", ctx.memory, llm=None, now=replay_now)

    ctx.check("用户纠错改写记忆并留下来源记录",
              fixed.get("applied") and after.entity == "剃须刀" and after.room == "table"
              and len(ctx.memory.corrections(event_id=event_id)) == 2,
              "before=%s/%s after=%s/%s corrections=%d" % (
                  before.entity, before.room, after.entity, after.room,
                  len(ctx.memory.corrections(event_id=event_id))))
    ctx.check("纠错后问答命中新实体与新位置",
              answered.get("entity") == "剃须刀" and "茶几" in answered.get("answer", ""),
              answered.get("answer", ""))
    ctx.check("关联技能按纠错升版并给出 diff",
              bool(skill_info.get("upgraded")) and skill_info.get("version") == 2
              and any("steps:" in line or "description:" in line for line in skill_info.get("diff", [])),
              "；".join(skill_info.get("changes", [])) or json.dumps(skill_info, ensure_ascii=False)[:120])
    ctx.check("纠错后的技能改标签与机位",
              "剃须刀" in v2_judge["args"]["question"] and "手表充电器" not in v2_judge["args"]["question"]
              and v2_capture["args"]["preset"] == "table",
              "question=%s preset=%s" % (v2_judge["args"]["question"], v2_capture["args"]["preset"]))
    ctx.check("旧版技能保留可回滚", back.version == 1 and v1_capture["args"]["preset"] == "home",
              "v%d preset=%s" % (back.version, v1_capture["args"]["preset"]))
    ctx.check("回放旧帧并带原红框、标出位置变化",
              replay_obs.get("event_id") == event_id
              and replay_obs.get("bbox") == before.bbox
              and screen.get("image") == before.frame_path
              and screen.get("bbox") == before.bbox
              and bool(replay_obs.get("moved")),
              "event=%s bbox=%s screen_image=%s moved=%s" % (
                  replay_obs.get("event_id"), replay_obs.get("bbox"),
                  bool(screen.get("image")), replay_obs.get("moved")))
    ctx.check("超过一天的旧记录提醒可能已移动",
              bool(replay_obs.get("stale")) and "可能已被移动" in stale_answer.get("answer", ""),
              stale_answer.get("answer", ""))

    body = {
        "输入": "「不是手表充电器，是剃须刀，在茶几上」",
        "纠错前": {"entity": before.entity, "room": before.room, "summary": before.summary},
        "纠错后": {"entity": after.entity, "room": after.room, "summary": after.summary},
        "来源记录": ctx.memory.corrections(event_id=event_id),
        "问答": answered.get("answer", ""),
        "技能升版": skill_info,
        "回放": {k: replay_obs.get(k) for k in
               ("event_id", "ts", "room", "age_text", "stale", "moved", "frame_path",
                "frame_exists", "bbox", "history")},
        "屏幕": screen,
        "旧记录提醒": stale_answer.get("answer", ""),
    }
    ctx.section("场景 6 · 纠错即学习 + 空间记忆回放", body)
    return body


# ---------------- 场景 5：联动灯光 ----------------
LAMP_TEXT = "每天早上 8 点检查厨房燃气，有异常就闪吸顶灯"


def _notifications(ctx: Ctx) -> List[Dict[str, Any]]:
    path = ctx.config.notify_log
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def scenario_lamp(ctx: Ctx) -> Dict[str, Any]:
    """灯是点亮/闪烁必须挂在「刚看到异常」条件上的动作。"""
    now = datetime(2026, 12, 15, 8, 0)
    ctx.world.default_home()
    skill = propose_skill(LAMP_TEXT, ctx.registry, ctx.store, now=now)
    registered = register(skill, ctx.store, ctx.registry, confirmed=True,
                          max_steps=ctx.config.safety.max_steps,
                          quiet_hours=ctx.config.safety.quiet_hours, now=now)
    recap = describe(registered)
    lamp_steps = [s for s in registered.steps if s.get("tool") == "lamp.set"]

    # 正常情况：灯不该被点亮
    ctx.world.lamp_log = []
    rec_normal = ctx.planner([], now).run_skill(registered)
    lamps_normal = dict(ctx.world.lamps)
    log_normal = list(ctx.world.lamp_log)

    # 燃气异常：闪灯提醒
    for obj in ctx.world.find("gas", "kitchen"):
        obj.abnormal = True
        obj.status_text = "燃气旋钮未归位，灶上有火"
    ctx.world.lamp_log = []
    notes_before_alert = len(_notifications(ctx))
    rec_alert = ctx.planner([], now + timedelta(hours=1)).run_skill(registered)
    lamps_alert = dict(ctx.world.lamps)
    pushed = [n for n in _notifications(ctx)[notes_before_alert:] if n["level"] in ("warn", "urgent")]

    # 网关离线：失败要可见，不能静默跳过
    ctx.world.fault("lamp_offline")
    ctx.world.lamp_log = []
    notes_before_offline = len(_notifications(ctx))
    rec_offline = ctx.planner([], now + timedelta(hours=2)).run_skill(registered)
    ctx.world.clear_fault("lamp_offline")
    offline_notes = _notifications(ctx)[notes_before_offline:]

    # 直接控制灯（不带条件）应被静态校验拦下
    from agent.skills import Skill, validate_skill

    bare = Skill(skill_id="lamp_direct", steps=[
        {"tool": "lamp.set", "args": {"lamp": "all", "state": "on"}}])
    bare_problems = validate_skill(bare, ctx.registry, ctx.config.safety.max_steps)

    ctx.check("一句话把闪灯固化成带条件的技能动作", len(lamp_steps) == 1
              and bool(lamp_steps[0].get("when")),
              json.dumps(lamp_steps[0] if lamp_steps else {}, ensure_ascii=False)[:160])
    ctx.check("无异常时灯不动", all(v == "off" for v in lamps_normal.values())
              and rec_normal.status == "success" and not log_normal,
              "status=%s lamps=%s" % (rec_normal.status, lamps_normal))
    ctx.check("异常时闪灯并推送告警", lamps_alert.get("ceiling") == "blink" and bool(pushed),
              "lamps=%s，本次新增告警通知 %d 条" % (lamps_alert, len(pushed)))
    ctx.check("灯控离线时降级而非静默", rec_offline.status == "degraded"
              and any(n["level"] == "human_confirm" for n in offline_notes),
              "status=%s reason=%s" % (rec_offline.status, rec_offline.failure_reason))
    ctx.check("无条件开灯被静态校验拦下", bool(bare_problems),
              "；".join(bare_problems)[:120])

    body = {
        "输入": "「%s」" % LAMP_TEXT,
        "复述确认": recap,
        "技能步骤": [s["tool"] for s in registered.steps],
        "灯动作": lamp_steps,
        "正常巡检": {"status": rec_normal.status, "lamps": lamps_normal,
                  "灯动作记录": log_normal},
        "异常巡检": {"status": rec_alert.status, "lamps": lamps_alert,
                  "播报": (ctx.world.speeches[-1] if ctx.world.speeches else ""),
                  "步骤": _lines(rec_alert)},
        "网关离线": {"status": rec_offline.status, "reason": rec_offline.failure_reason,
                  "通知": [n["level"] for n in offline_notes]},
        "无条件开灯": bare_problems,
    }
    ctx.section("场景 5 · 联动灯光", body)
    return body


# ---------------- 场景 7：底盘小步移动 + 避障急停 ----------------
def scenario_chassis(ctx: Ctx) -> Dict[str, Any]:
    """配件到货前先在模拟器里验证底盘工具：小步移动、红外急停、倒车限时、故障可见。"""
    from agent.tools.registry import ToolContext, ToolError, ToolValidationError

    now = datetime(2026, 12, 13, 10, 0)
    ctx.world.default_home()
    ctx.world.robot = {"x": 0.0, "y": 0.0, "heading": 0.0}
    ctx.world.obstacles = []
    ctx.world.chassis_log = []

    move_script = [
        {"name": "chassis.move", "arguments": {"direction": "forward", "speed": 0.5,
                                               "duration": 0.5}},
        {"name": "chassis.move", "arguments": {"direction": "left", "speed": 0.5,
                                               "duration": 0.5}},
        {"name": "chassis.move", "arguments": {"direction": "stop"}},
    ]
    record = ctx.planner(move_script, now).run("小步前进、原地左转，然后停车")
    forward_obs = (record.steps[0].observation or {}) if len(record.steps) > 0 else {}
    turn_obs = (record.steps[1].observation or {}) if len(record.steps) > 1 else {}
    stop_obs = (record.steps[2].observation or {}) if len(record.steps) > 2 else {}

    ctx.world.robot = {"x": 0.0, "y": 0.0, "heading": 0.0}
    ctx.world.obstacles = []
    ctx.world.add_obstacle(0.0, 0.55, "纸箱")
    ctx.world.chassis_log = []
    blocked_record = ctx.planner([
        {"name": "chassis.move", "arguments": {"direction": "forward", "speed": 0.5,
                                               "duration": 1.0}},
    ], now).run("前方放着纸箱，向前试探一步，遇障应自动停")
    blocked_obs = blocked_record.observation("chassis.move") or {}
    stopped_y = ctx.world.robot["y"]

    tctx = ToolContext(backend=ctx.backend, cloud=ctx.cloud, config=ctx.config, now=lambda: now)
    try:
        ctx.registry.call("chassis.move",
                          {"direction": "backward", "speed": 0.5, "duration": 1.5}, tctx)
        back_rejected, back_detail = False, "竟然通过了"
    except ToolValidationError as e:
        back_rejected, back_detail = True, str(e)[:100]

    ctx.world.fault("chassis_stuck")
    try:
        ctx.registry.call("chassis.move",
                          {"direction": "forward", "speed": 0.5, "duration": 0.2}, tctx)
        stuck_ok, stuck_detail = False, "竟然调用成功了"
    except ToolError as e:
        stuck_ok, stuck_detail = True, str(e)[:80]
    stop_while_stuck = ctx.registry.call("chassis.move", {"direction": "stop"}, tctx)
    ctx.world.clear_fault("chassis_stuck")

    ctx.check("前进与原地左转改变位姿",
              forward_obs.get("moved") and (forward_obs.get("pose") or {}).get("y", 0) > 0.1
              and turn_obs.get("moved") and abs(turn_obs.get("turn_deg", 0) - 22.5) < 0.2
              and (turn_obs.get("pose") or {}).get("heading", 0) < 0,
              "前进后 y=%.3f，左转 %.1f° 后 heading=%.1f°" % (
                  (forward_obs.get("pose") or {}).get("y", 0.0),
                  turn_obs.get("turn_deg", 0.0),
                  (turn_obs.get("pose") or {}).get("heading", 0.0)))
    ctx.check("stop 命令立即停车", stop_obs.get("stopped") and not stop_obs.get("moved"),
              json.dumps(stop_obs, ensure_ascii=False)[:120])
    ctx.check("前方障碍触发红外急停，不撞上去",
              blocked_obs.get("blocked") and blocked_obs.get("moved")
              and blocked_obs.get("blocked_by") == ["left", "right"]
              and blocked_obs.get("elapsed_s", 1.0) < 1.0 and 0.2 <= stopped_y <= 0.25,
              "elapsed=%.2fs y=%.3f blocked_by=%s" % (
                  blocked_obs.get("elapsed_s", 0.0), stopped_y,
                  blocked_obs.get("blocked_by")))
    ctx.check("倒车超过 1 秒被工具层拦下", back_rejected, back_detail)
    ctx.check("底盘故障可见，急停命令仍可用",
              stuck_ok and stop_while_stuck.get("stopped"), stuck_detail)

    body = {
        "输入": "「小步前进、原地左转、停车」；前方 0.55m 放纸箱再向前试探 1 秒",
        "前进": forward_obs,
        "左转": turn_obs,
        "停车": stop_obs,
        "避障急停": blocked_obs,
        "倒车限时": back_detail,
        "电机故障": {"动作": stuck_detail, "停车": stop_while_stuck},
        "底盘动作日志": list(ctx.world.chassis_log),
    }
    ctx.section("场景 7 · 底盘小步移动 + 避障急停", body)
    return body


# ---------------- 场景 8：定时吃药提醒 ----------------
def scenario_med_reminder(ctx: Ctx) -> Dict[str, Any]:
    """纯本地提醒闭环：定时技能只动屏幕/播报/通知，云台坏了也不受影响。"""
    from agent.skills import validate_skill

    now = datetime(2026, 12, 13, 7, 50)
    ctx.world.default_home()
    text = "每天早上 8 点提醒我吃药"
    skill = propose_skill(text, ctx.registry, ctx.store, now=now)
    recap = describe(skill)
    registered = register(skill, ctx.store, ctx.registry, confirmed=True,
                          max_steps=ctx.config.safety.max_steps,
                          quiet_hours=ctx.config.safety.quiet_hours, now=now)

    run_now = datetime(2026, 12, 13, 8, 0)
    notes_before = len(_notifications(ctx))
    rec = ctx.planner([], run_now).run_skill(registered)
    screen = ctx.world.screens[-1] if ctx.world.screens else {}
    speech = ctx.world.speeches[-1] if ctx.world.speeches else ""
    new_notes = _notifications(ctx)[notes_before:]

    # 云台故障、无任何视觉步骤：提醒仍应按时完成，且不写记忆事件
    events_before = len(ctx.memory.all(500))
    ctx.world.fault("ptz_stuck")
    rec_down = ctx.planner([], run_now + timedelta(days=1)).run_skill(registered)
    speech_down = ctx.world.speeches[-1] if ctx.world.speeches else ""
    ctx.world.clear_fault("ptz_stuck")
    events_after = len(ctx.memory.all(500))

    late = propose_skill("每天晚上 11 点半提醒我吃药", ctx.registry, ctx.store, now=now)
    problems = validate_skill(late, ctx.registry, ctx.config.safety.max_steps,
                              ctx.config.safety.quiet_hours)

    tools = [s["tool"] for s in registered.steps]
    ctx.check("一句话固化为提醒技能",
              registered.skill_id == "daily_med_reminder"
              and registered.trigger == {"type": "schedule", "cron": "0 8 * * *"}
              and tools == ["screen.show", "speaker.speak", "notify.push"]
              and not registered.preconditions,
              "id=%s cron=%s 步骤=%s" % (registered.skill_id,
                                         registered.trigger.get("cron"), tools))
    ctx.check("到点屏幕显示并播报",
              rec.status == "success"
              and screen.get("title") == "该吃药了"
              and "08:00" in screen.get("body", "")
              and "{{" not in screen.get("body", "")
              and "该吃药了" in speech,
              "status=%s title=%s body=%s 播报=%s" % (
                  rec.status, screen.get("title"), screen.get("body"), speech))
    ctx.check("到点推送一条吃药提醒通知",
              len(new_notes) == 1 and new_notes[0].get("level") == "info"
              and new_notes[0].get("title") == "吃药提醒"
              and "08:00" in new_notes[0].get("body", ""),
              json.dumps(new_notes, ensure_ascii=False)[:140])
    ctx.check("云台故障时提醒仍能完成且不写记忆",
              rec_down.status == "success" and "该吃药了" in speech_down
              and events_after == events_before,
              "status=%s 播报=%s 新增事件=%d" % (
                  rec_down.status, speech_down, events_after - events_before))
    ctx.check("静默时段内的定时提醒被静态校验拦下",
              any("静默时段" in p for p in problems),
              "；".join(problems)[:120])

    body = {
        "输入": "「%s」" % text,
        "复述确认": recap,
        "技能": {"id": registered.skill_id, "触发": registered.trigger, "步骤": tools},
        "08:00 执行": {"status": rec.status, "屏幕": screen, "播报": speech,
                     "通知": new_notes},
        "云台故障下再次执行": {"status": rec_down.status, "播报": speech_down},
        "静默时段校验": problems,
    }
    ctx.section("场景 8 · 定时吃药提醒", body)
    return body


# ---------------- 边界与降级自检 ----------------
def scenario_guardrails(ctx: Ctx) -> Dict[str, Any]:
    """安全约束与失败降级的证据：白名单、参数、步数、静默时段、故障降级、连续失败。"""
    from agent.skills import validate_skill
    from agent.teach import propose_skill, register
    from agent.tools.registry import ToolContext, ToolValidationError

    now = datetime(2026, 12, 13, 23, 30)
    ctx.world.default_home()
    ctx.world.speeches = []
    tctx = ToolContext(backend=ctx.backend, cloud=ctx.cloud, config=ctx.config, now=lambda: now)

    # 1) 白名单外的工具
    try:
        ctx.registry.call("lock.open", {"door": "front"}, tctx)
        whitelist_ok, whitelist_detail = False, "竟然调用成功了"
    except ToolValidationError as e:
        whitelist_ok, whitelist_detail = True, str(e)[:80]

    # 2) 参数越界
    try:
        ctx.registry.call("camera.capture", {"burst": 99}, tctx)
        args_ok, args_detail = False, "竟然通过了"
    except ToolValidationError as e:
        args_ok, args_detail = True, str(e)[:80]

    # 3) 静默时段不主动播报
    quiet = ctx.registry.call("speaker.speak", {"text": "夜间例行播报", "level": "info"}, tctx)
    urgent = ctx.registry.call("speaker.speak", {"text": "紧急告警", "level": "urgent"}, tctx)
    quiet_ok = (quiet.get("spoken") is False and quiet.get("reason") == "quiet_hours"
                and urgent.get("spoken") is True)

    # 4) 步数上限：给 9 步脚本
    long_script = [{"name": "camera.capture", "arguments": {"preset": "door", "burst": 1}}] * 9
    over = ctx.planner(long_script, now).run("测试步数上限")
    steps_ok = over.status == "partial" and "步数上限" in over.failure_reason

    # 5) 云台故障 → 降级为人工确认（用独立技能，不污染 night_check 的统计）
    probe = propose_skill("每天早上 8 点检查门窗", ctx.registry, ctx.store, now=now)
    probe = register(probe, ctx.store, ctx.registry, confirmed=True,
                     max_steps=ctx.config.safety.max_steps,
                     quiet_hours=ctx.config.safety.quiet_hours, now=now)
    ctx.world.fault("ptz_stuck")
    broken = ctx.planner([], now).run_skill(probe)
    notify_log = ctx.config.notify_log
    human_confirm = 0
    if notify_log.exists():
        human_confirm = sum(1 for line in notify_log.read_text(encoding="utf-8").splitlines()
                            if '"human_confirm"' in line)
    degrade_ok = broken.status == "degraded" and human_confirm > 0

    # 6) 连续两次失败 → 技能标记需人工确认
    it1 = apply_run(probe, broken, ctx.store, ctx.registry, now)
    broken2 = ctx.planner([], now + timedelta(minutes=1)).run_skill(ctx.store.load(probe.skill_id))
    it2 = apply_run(ctx.store.load(probe.skill_id), broken2, ctx.store, ctx.registry, now)
    needs_human = bool(ctx.store.load(probe.skill_id).stats.get("needs_human_confirm"))

    ctx.world.clear_fault("ptz_stuck")

    # 7) 静态校验拦下落在静默时段的定时播报技能
    late = propose_skill("每天晚上 11 点半检查门窗", ctx.registry, ctx.store, now=now)
    problems = validate_skill(late, ctx.registry, ctx.config.safety.max_steps,
                              ctx.config.safety.quiet_hours)
    static_ok = any("静默时段" in p for p in problems)

    ctx.check("白名单外的工具被拒绝", whitelist_ok, whitelist_detail)
    ctx.check("越界参数被拒绝", args_ok, args_detail)
    ctx.check("静默时段不播报（urgent 除外）", quiet_ok,
              "info=%s urgent=%s" % (quiet.get("reason"), urgent.get("spoken")))
    ctx.check("步数超过 8 步被截断并记原因", steps_ok, "%s / %s" % (over.status, over.failure_reason))
    ctx.check("云台故障时降级为人工确认", degrade_ok,
              "status=%s human_confirm 通知 %d 条" % (broken.status, human_confirm))
    ctx.check("连续两次失败标记需人工确认", needs_human,
              "%s v%d needs_human_confirm=%s" % (probe.skill_id,
                                              ctx.store.load(probe.skill_id).version, needs_human))
    ctx.check("静态校验拦下静默时段冲突的技能", static_ok, "；".join(problems)[:120])

    body = {
        "白名单": whitelist_detail,
        "参数校验": args_detail,
        "静默时段": {"info": quiet, "urgent": urgent},
        "步数上限": {"status": over.status, "reason": over.failure_reason},
        "故障降级": {"status": broken.status, "reason": broken.failure_reason,
                 "人工确认通知数": human_confirm},
        "连续失败": {"第一次": it1["eval"], "第二次": it2["eval"], "需人工确认": needs_human},
        "静态校验": problems,
    }
    ctx.section("边界与降级自检", body)
    return body


# ---------------- 报告 ----------------
def _write_report(ctx: Ctx, started: datetime, elapsed: float) -> Path:
    DEMO_DIR.mkdir(parents=True, exist_ok=True)
    passed = sum(1 for c in ctx.checks if c["ok"])
    lines = [
        "# 小满 · 场景演示报告",
        "",
        "- 生成时间：%s" % started.replace(microsecond=0).isoformat(),
        "- 耗时：%.2f s" % elapsed,
        "- 验收：%d / %d 通过" % (passed, len(ctx.checks)),
        "- 身体：模拟器（合成帧，带像素校验）；大脑：脚本化后端；**未接开发板与真实 API**",
        "",
        "## 验收清单",
        "",
        "| 结果 | 检查项 | 实测 |",
        "| --- | --- | --- |",
    ]
    for c in ctx.checks:
        lines.append("| %s | %s | %s |" % ("PASS" if c["ok"] else "FAIL", c["name"],
                                          c["detail"].replace("|", "/")))
    for sec in ctx.sections:
        lines += ["", "## %s" % sec["title"], "", "```json",
                  json.dumps(sec["body"], ensure_ascii=False, indent=2), "```"]
    path = DEMO_DIR / ("report-%s.md" % started.strftime("%Y%m%d-%H%M%S"))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def main(argv: Optional[List[str]] = None) -> int:
    utf8_stdio()
    started = datetime.now()
    t0 = time.perf_counter()
    if FRAMES_DIR.exists():
        shutil.rmtree(FRAMES_DIR)
    if (ROOT / "data").exists():
        shutil.rmtree(ROOT / "data")
    FRAMES_DIR.mkdir(parents=True, exist_ok=True)

    ctx = Ctx()
    scenario_find_charger(ctx)
    scenario_teach(ctx)
    scenario_alarm(ctx)
    scenario_recall(ctx)
    scenario_correct_replay(ctx)
    scenario_lamp(ctx)
    scenario_chassis(ctx)
    scenario_med_reminder(ctx)
    scenario_guardrails(ctx)
    elapsed = time.perf_counter() - t0

    report = _write_report(ctx, started, elapsed)
    passed = sum(1 for c in ctx.checks if c["ok"])
    print("验收 %d / %d 通过，耗时 %.2f s" % (passed, len(ctx.checks), elapsed))
    for c in ctx.checks:
        print("  [%s] %s —— %s" % ("PASS" if c["ok"] else "FAIL", c["name"], c["detail"][:120]))
    print("报告：%s" % report)
    print("关键帧：%s" % FRAMES_DIR)
    print("运行日志：%s" % ctx.config.runs_dir)
    ctx.memory.close()
    return 0 if passed == len(ctx.checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
