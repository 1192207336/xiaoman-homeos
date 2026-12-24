"""核心逻辑单元测试：cron、时间解析、记忆检索、参数校验、技能校验、脱敏、门控、云台。

运行：python -m unittest discover -s tests -v
"""
from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.memory import EventStore, HashEmbedder, parse_time_range  # noqa: E402
from agent.privacy import redact_fields  # noqa: E402
from agent.skills import CronSpec, Skill, validate_cron, validate_skill  # noqa: E402
from agent.teach import (describe, parse_clock, parse_light, parse_reminder,  # noqa: E402
                         parse_trigger, propose_skill)
from agent.tools.builtin import build_registry  # noqa: E402
from agent.tools.registry import ToolValidationError, validate_args  # noqa: E402
from firmware.gating import Gate, frame_diff  # noqa: E402
from firmware.ptz import (PITCH_LIMIT, YAW_LIMIT, PTZ, angle_to_pulse_us,  # noqa: E402
                          trapezoid_profile)


class CronTest(unittest.TestCase):
    def test_daily_next_after(self):
        spec = CronSpec("0 22 * * *")
        self.assertEqual(spec.next_after(datetime(2026, 12, 13, 21, 0)), datetime(2026, 12, 13, 22, 0))
        self.assertEqual(spec.next_after(datetime(2026, 12, 13, 22, 1)), datetime(2026, 12, 14, 22, 0))

    def test_weekday_only(self):
        spec = CronSpec("30 9 * * 1")  # 每周一 9:30
        nxt = spec.next_after(datetime(2026, 12, 13, 0, 0))  # 2026-12-13 是周日
        self.assertEqual(nxt, datetime(2026, 12, 14, 9, 30))
        self.assertEqual(nxt.weekday(), 0)

    def test_step_and_list(self):
        spec = CronSpec("*/15 8-10 * * *")
        self.assertEqual(spec.next_after(datetime(2026, 12, 13, 8, 7)), datetime(2026, 12, 13, 8, 15))
        # 10:46 之后当天已无 8-10 点的时刻，应落到次日 8:00
        self.assertEqual(spec.next_after(datetime(2026, 12, 13, 10, 46)), datetime(2026, 12, 14, 8, 0))

    def test_invalid(self):
        for bad in ("0 22 * *", "60 22 * * *", "0 25 * * *", "abc * * * *"):
            self.assertIsNotNone(validate_cron(bad), bad)


class TimeParseTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 13, 20, 10)

    def test_yesterday(self):
        start, end, label = parse_time_range("昨天厨房有没有异常", self.now)
        self.assertEqual(start, datetime(2026, 12, 12, 0, 0))
        self.assertEqual(end, datetime(2026, 12, 12, 23, 59, 59))
        self.assertIn("昨天", label)

    def test_yesterday_evening(self):
        start, end, _ = parse_time_range("昨天晚上", self.now)
        self.assertEqual(start, datetime(2026, 12, 12, 18, 0))
        self.assertEqual(end, datetime(2026, 12, 12, 23, 59, 59))

    def test_recent_days(self):
        start, end, _ = parse_time_range("最近三天", self.now)
        self.assertEqual(start, datetime(2026, 12, 11, 0, 0))
        self.assertEqual(end, self.now)

    def test_last_week(self):
        start, end, _ = parse_time_range("上周", self.now)
        self.assertEqual(start.weekday(), 0)
        self.assertEqual((end - start).days, 6)

    def test_month_day(self):
        start, _, _ = parse_time_range("12月10日", self.now)
        self.assertEqual(start, datetime(2026, 12, 10, 0, 0))

    def test_no_time_word(self):
        self.assertIsNone(parse_time_range("我护照放哪了", self.now))


class MemoryTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.mkdtemp()
        self.store = EventStore(Path(self.tmp) / "e.db")
        self.now = datetime(2026, 12, 13, 20, 0)
        self.store.add(datetime(2026, 12, 12, 18, 40), "living", "document",
                       "护照在客厅书架上", entity="护照", confidence=0.92)
        self.store.add(datetime(2026, 12, 13, 8, 30), "kitchen", "check",
                       "燃气旋钮已归位", entity="燃气", confidence=0.9)
        self.store.add(datetime(2026, 12, 13, 8, 31), "door", "parcel",
                       "门口有快递未取", entity="快递", confidence=0.88)

    def tearDown(self):
        self.store.close()

    def test_time_filter(self):
        hits = self.store.retrieve("昨天有什么", self.now)
        self.assertEqual(len(hits["cards"]), 1)
        self.assertEqual(hits["cards"][0].room, "living")

    def test_semantic_ranks_relevant_first(self):
        hits = self.store.retrieve("快递", self.now, top_k=3)
        self.assertEqual(hits["cards"][0].room, "door")

    def test_room_filter(self):
        hits = self.store.retrieve("有什么", self.now, room="kitchen")
        self.assertTrue(all(c.room == "kitchen" for c in hits["cards"]))

    def test_last_seen_and_find_entity(self):
        self.assertEqual(self.store.find_entity("我护照放哪了"), "护照")
        card = self.store.last_seen("护照", self.now)
        self.assertEqual(card.room, "living")
        self.assertEqual(card.ts, "2026-12-12T18:40:00")

    def test_privacy_delete(self):
        self.assertEqual(self.store.delete_room("door"), 1)
        self.assertEqual(self.store.stats()["events"], 2)
        self.assertEqual(self.store.clear(), 2)
        self.assertEqual(self.store.stats()["events"], 0)

    def test_hash_embedder_is_normalized(self):
        vec = HashEmbedder().embed("护照在客厅书架上")
        self.assertAlmostEqual(sum(v * v for v in vec), 1.0, places=5)
        self.assertEqual(HashEmbedder().embed("护照在客厅书架上"), vec)  # 确定性


class ArgValidationTest(unittest.TestCase):
    def setUp(self):
        self.reg = build_registry()

    def test_unknown_tool(self):
        with self.assertRaises(ToolValidationError):
            self.reg.spec("lock.open")

    def test_out_of_range(self):
        spec = self.reg.spec("camera.capture")
        self.assertTrue(validate_args(spec.parameters, {"burst": 99}))
        self.assertFalse(validate_args(spec.parameters, {"burst": 3}))

    def test_enum_and_required(self):
        spec = self.reg.spec("ptz.goto")
        self.assertTrue(validate_args(spec.parameters, {"preset": "roof"}))
        self.assertTrue(validate_args(spec.parameters, {}))
        self.assertFalse(validate_args(spec.parameters, {"preset": "door"}))

    def test_additional_property_rejected(self):
        spec = self.reg.spec("speaker.speak")
        self.assertTrue(validate_args(spec.parameters, {"text": "hi", "force": True}))

    def test_type_strictness(self):
        spec = self.reg.spec("gpio.write")
        self.assertTrue(validate_args(spec.parameters, {"pin": 1, "value": 2}))
        self.assertTrue(validate_args(spec.parameters, {"pin": 1, "value": True}))


class SkillValidationTest(unittest.TestCase):
    def setUp(self):
        self.reg = build_registry()

    def test_teach_produces_valid_skill(self):
        skill = propose_skill("以后每晚 10 点检查门窗和燃气", self.reg,
                              now=datetime(2026, 12, 13, 21, 50))
        self.assertEqual(skill.trigger["cron"], "0 22 * * *")
        self.assertEqual(skill.skill_id, "night_check")
        self.assertEqual(len(skill.steps), 6)
        self.assertEqual(validate_skill(skill, self.reg, 8, "23:00-07:00"), [])

    def test_skill_id_follows_schedule_hour(self):
        morning = propose_skill("每天早上 8 点检查门窗", self.reg)
        self.assertEqual(morning.skill_id, "daily_check_door")
        self.assertEqual(morning.trigger["cron"], "0 8 * * *")
        leave = propose_skill("每天早上 8 点出门前检查水杯", self.reg)
        self.assertTrue(leave.skill_id.startswith("leave_"))

    def test_find_charger_skill_uses_fixed_camera(self):
        skill = propose_skill("帮我找我的手表充电器", self.reg)
        self.assertEqual(skill.skill_id, "manual_charger")
        self.assertEqual(skill.trigger["type"], "manual")
        camera_steps = [s["args"] for s in skill.steps if s["tool"] == "camera.capture"]
        self.assertEqual(camera_steps[0]["preset"], "home")
        self.assertIn("手表充电器", describe(skill))

    def test_leaving_phrase_is_not_a_door_check(self):
        """「出门」里的「门」不该被当成要检查的门窗。"""
        skill = propose_skill("每天早上 8 点出门前检查水杯", self.reg)
        self.assertEqual([s["args"]["preset"] for s in skill.steps
                          if s["tool"] == "camera.capture"], ["table"])
        self.assertIn("每天 08:00", describe(skill))
        self.assertNotIn("门窗", describe(skill))

    def test_quiet_hours_conflict(self):
        skill = propose_skill("每天晚上 11 点半检查门窗", self.reg)
        problems = validate_skill(skill, self.reg, 8, "23:00-07:00")
        self.assertTrue(any("静默时段" in p for p in problems))

    def test_unknown_tool_and_step_limit(self):
        skill = Skill(skill_id="bad", steps=[{"tool": "lock.open", "args": {}}] * 9)
        problems = validate_skill(skill, self.reg, 8)
        self.assertTrue(any("不在白名单" in p for p in problems))
        self.assertTrue(any("超过上限" in p for p in problems))

    def test_bad_when_clause(self):
        skill = Skill(skill_id="bad2", steps=[
            {"tool": "speaker.speak", "args": {"text": "hi"}, "when": {"from": "vision.judge"}},
        ])
        problems = validate_skill(skill, self.reg, 8)
        self.assertTrue(any("when" in p for p in problems))

    def test_clock_parsing(self):
        self.assertEqual(parse_clock("每晚 10 点"), (22, 0))
        self.assertEqual(parse_clock("早上 7 点半"), (7, 30))
        self.assertEqual(parse_clock("22:30"), (22, 30))
        self.assertEqual(parse_clock("下午 3 点"), (15, 0))

    def test_trigger_types(self):
        self.assertEqual(parse_trigger("如果看到烟雾就告警")["type"], "event")
        self.assertEqual(parse_trigger("我出门了帮我看一圈")["type"], "voice")
        self.assertEqual(parse_trigger("帮我看看厨房")["type"], "manual")
        self.assertEqual(parse_trigger("每周一 9 点检查门窗")["cron"], "0 9 * * 1")


class PrivacyTest(unittest.TestCase):
    def test_redaction(self):
        out = redact_fields({"手机": "13812345678", "收件人": "张明远",
                             "地址": "成都市武侯区某某路 12 号 3 栋 502", "快递单号": "SF123"})
        self.assertEqual(out["手机"], "138****5678")
        self.assertEqual(out["收件人"], "张**")
        self.assertTrue(out["地址"].endswith("***"))
        self.assertEqual(out["快递单号"], "SF123")  # 单号不脱敏


class LampTest(unittest.TestCase):
    """灯的开关/闪烁会改变物理环境：参数收死，且开灯/闪灯必须挂在条件上。"""

    def setUp(self):
        self.reg = build_registry()

    def test_registered(self):
        self.assertIn("lamp.set", self.reg.names())

    def test_args_are_locked_down(self):
        spec = self.reg.spec("lamp.set")
        self.assertTrue(validate_args(spec.parameters, {"lamp": "ceiling", "state": "dim"}))
        self.assertTrue(validate_args(spec.parameters, {"lamp": "hvac", "state": "on"}))
        self.assertTrue(validate_args(spec.parameters, {"lamp": "ceiling", "state": "on",
                                                        "brightness": 50}))
        self.assertFalse(validate_args(spec.parameters, {"lamp": "all", "state": "blink"}))

    def test_lights_must_react_to_what_was_seen(self):
        for state in ("on", "blink"):
            skill = Skill(skill_id="lamp_direct", steps=[
                {"tool": "lamp.set", "args": {"lamp": "ceiling", "state": state}}])
            problems = validate_skill(skill, self.reg, 8)
            self.assertTrue(any("when 条件" in p for p in problems), state)

    def test_turning_off_needs_no_condition(self):
        skill = Skill(skill_id="lamp_off", steps=[
            {"tool": "lamp.set", "args": {"lamp": "all", "state": "off"}}])
        self.assertEqual(validate_skill(skill, self.reg, 8), [])

    def test_conditional_lamp_passes(self):
        skill = Skill(skill_id="lamp_ok", steps=[
            {"tool": "vision.judge", "args": {"question": "燃气是否有异常"}},
            {"tool": "lamp.set", "args": {"lamp": "ceiling", "state": "blink"},
             "when": {"from": "vision.judge", "field": "abnormal", "equals": True, "any": True}},
        ])
        self.assertEqual(validate_skill(skill, self.reg, 8), [])

    def test_parse_light(self):
        self.assertEqual(parse_light("有异常就闪吸顶灯"), ("ceiling", "blink"))
        self.assertEqual(parse_light("发现有人就开客厅灯"), ("ceiling", "on"))
        self.assertEqual(parse_light("查完就把台灯关掉"), ("desk", "off"))
        self.assertEqual(parse_light("有情况就开灯"), ("all", "on"))
        self.assertIsNone(parse_light("帮我把灯打开"))      # 直接控制不算反应式技能
        self.assertIsNone(parse_light("每天早上 8 点检查门窗"))

    def test_tech_attaches_conditional_lamp(self):
        skill = propose_skill("每天早上 8 点检查厨房燃气，有异常就闪吸顶灯", self.reg,
                              now=datetime(2026, 12, 15, 7, 50))
        lamps = [s for s in skill.steps if s["tool"] == "lamp.set"]
        self.assertEqual(len(lamps), 1)
        self.assertEqual(lamps[0]["args"], {"lamp": "ceiling", "state": "blink"})
        self.assertEqual(lamps[0]["when"]["field"], "abnormal")
        self.assertEqual(skill.steps.index(lamps[0]), 2)  # 看完再闪灯，闪灯在播报之前
        self.assertIn("吸顶灯闪烁", describe(skill))
        self.assertEqual(validate_skill(skill, self.reg, 8, "23:00-07:00"), [])

    def test_plain_teach_has_no_lamp(self):
        skill = propose_skill("以后每晚 10 点检查门窗和燃气", self.reg)
        self.assertFalse([s for s in skill.steps if s["tool"] == "lamp.set"])


class MedReminderTest(unittest.TestCase):
    """定时吃药提醒：只动屏幕/播报/通知，不依赖相机、云台和云端。"""

    def setUp(self):
        self.reg = build_registry()

    def test_reminder_phrase_and_non_match(self):
        self.assertIsNotNone(parse_reminder("每天早上 8 点提醒我吃药"))
        self.assertIsNotNone(parse_reminder("每晚 9 点该服药了"))
        self.assertIsNone(parse_reminder("每天 8 点提醒我买药"))
        self.assertIsNone(parse_reminder("帮我看看厨房"))

    def test_reminder_skill_is_local_and_short(self):
        skill = propose_skill("每天早上 8 点提醒我吃药", self.reg,
                              now=datetime(2026, 12, 13, 7, 50))
        self.assertEqual(skill.skill_id, "daily_med_reminder")
        self.assertEqual(skill.trigger, {"type": "schedule", "cron": "0 8 * * *"})
        self.assertEqual(skill.preconditions, [])
        self.assertEqual([s["tool"] for s in skill.steps],
                         ["screen.show", "speaker.speak", "notify.push"])
        self.assertEqual(validate_skill(skill, self.reg, 8, "23:00-07:00"), [])
        text = describe(skill)
        self.assertIn("daily_med_reminder", text)
        self.assertIn("每天 08:00", text)
        self.assertIn("该吃药了", text)
        self.assertIn("推送提醒", text)

    def test_late_reminder_hits_quiet_hours(self):
        skill = propose_skill("每天晚上 11 点半提醒我吃药", self.reg)
        problems = validate_skill(skill, self.reg, 8, "23:00-07:00")
        self.assertTrue(any("静默时段" in p for p in problems))

    def test_voice_trigger_reminder(self):
        skill = propose_skill("当我出门了提醒我吃药", self.reg)
        self.assertEqual(skill.trigger["type"], "voice")
        self.assertEqual(skill.skill_id, "voice_med_reminder")


class GateTest(unittest.TestCase):
    def test_idle_does_not_trigger(self):
        gate = Gate()
        quiet = bytes([100] * 768)
        gate.update(quiet, now_s=0.0)
        result = gate.update(quiet, now_s=1.0)
        self.assertFalse(result["trigger"])

    def test_consecutive_hits_trigger(self):
        gate = Gate()
        gate.update(bytes([10] * 768), now_s=0.0)
        first = gate.update(bytes([200] * 768), model_conf=0.8, now_s=1.0)
        second = gate.update(bytes([240] * 768), model_conf=0.8, now_s=2.0)
        self.assertFalse(first["trigger"])
        self.assertTrue(second["trigger"])
        self.assertIn("motion", second["reasons"])
        self.assertGreaterEqual(second["votes"], 2)

    def test_static_person_with_sound_still_triggers(self):
        """人站着不动：只有模型高置信 + 声音事件，两路命中也应触发。"""
        gate = Gate()
        gate.update(bytes([10] * 768), now_s=0.0)
        gate.update(bytes([200] * 768), model_conf=0.8, sound_event=True, now_s=1.0)
        result = gate.update(bytes([200] * 768), model_conf=0.8, sound_event=True, now_s=2.0)
        self.assertTrue(result["trigger"])
        self.assertEqual(result["votes"], 2)

    def test_single_channel_does_not_trigger(self):
        """只有光照变化（单路帧差）不应触发，避免误报。"""
        gate = Gate()
        gate.update(bytes([10] * 768), now_s=0.0)
        gate.update(bytes([200] * 768), now_s=1.0)
        result = gate.update(bytes([240] * 768), now_s=2.0)
        self.assertFalse(result["trigger"])
        self.assertEqual(result["votes"], 1)

    def test_cooldown(self):
        gate = Gate()
        gate.update(bytes([10] * 768), now_s=0.0)
        gate.update(bytes([200] * 768), model_conf=0.8, now_s=1.0)
        self.assertTrue(gate.update(bytes([240] * 768), model_conf=0.8, now_s=2.0)["trigger"])
        gate.update(bytes([10] * 768), now_s=3.0)
        gate.update(bytes([200] * 768), model_conf=0.8, now_s=4.0)
        blocked = gate.update(bytes([240] * 768), model_conf=0.8, now_s=5.0)
        self.assertFalse(blocked["trigger"])
        self.assertTrue(blocked["in_cooldown"])

    def test_false_alarm_raises_threshold(self):
        gate = Gate()
        base = gate.score_threshold
        gate.on_false_alarm()
        self.assertGreater(gate.score_threshold, base)
        gate.on_confirmed()
        self.assertEqual(gate.score_threshold, base)

    def test_stats_count_checked_passed_and_routes(self):
        gate = Gate()
        quiet = bytes([100] * 768)
        gate.update(quiet, now_s=0.0)
        second = gate.update(quiet, now_s=1.0)
        stats = gate.stats()
        self.assertFalse(second["trigger"])
        self.assertEqual(stats["frames_checked"], 2)
        self.assertEqual(stats["blocked"], 2)
        self.assertEqual(stats["passed"], 0)
        self.assertEqual(stats["triggered"], 0)
        self.assertEqual(stats["last"], second)
        self.assertEqual(stats["route_hits"]["motion"], 1)

        gate = Gate()
        gate.update(bytes([10] * 768), now_s=0.0)
        gate.update(bytes([200] * 768), model_conf=0.8, now_s=1.0)
        last = gate.update(bytes([240] * 768), model_conf=0.8, now_s=2.0)
        stats = gate.stats()
        self.assertTrue(last["trigger"])
        self.assertEqual(stats["frames_checked"], 3)
        self.assertEqual(stats["passed"], 2)
        self.assertEqual(stats["blocked"], 1)
        self.assertEqual(stats["triggered"], 1)
        self.assertEqual(stats["uploads"], 1)
        self.assertEqual(stats["route_hits"]["model"], 2)
        self.assertEqual(stats["route_hits"]["motion"], 3)

    def test_frame_diff(self):
        self.assertEqual(frame_diff(bytes([0] * 4), bytes([0] * 4)), 0.0)
        self.assertAlmostEqual(frame_diff(bytes([0] * 4), bytes([255] * 4)), 1.0)


class PTZTest(unittest.TestCase):
    def test_clamp(self):
        plan = PTZ().plan_move(200, -200)
        self.assertEqual(plan["to"]["yaw"], YAW_LIMIT[1])
        self.assertEqual(plan["to"]["pitch"], PITCH_LIMIT[0])
        self.assertTrue(plan["clamped"])

    def test_pulse_range(self):
        self.assertEqual(angle_to_pulse_us(YAW_LIMIT[0], YAW_LIMIT), 500)
        self.assertEqual(angle_to_pulse_us(YAW_LIMIT[1], YAW_LIMIT), 2500)
        mid = angle_to_pulse_us(0, YAW_LIMIT)
        self.assertTrue(500 < mid < 2500)

    def test_trapezoid(self):
        total, t_acc, t_flat, t_dec = trapezoid_profile(60)
        self.assertAlmostEqual(total, t_acc + t_flat + t_dec)
        self.assertGreater(t_flat, 0)  # 60° 足够长，应有匀速段
        small_total, _, small_flat, _ = trapezoid_profile(5)
        self.assertEqual(small_flat, 0.0)  # 短距离走三角形
        self.assertLess(small_total, total)

    def test_door_preset_within_target(self):
        plan = PTZ().plan_move(-60, 10)
        self.assertLessEqual(plan["elapsed_s"], 1.5)  # 计划书目标：单次转动 1.5s 内到位


if __name__ == "__main__":
    unittest.main()
