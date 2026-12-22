"""Agent 闭环测试：规划循环、模板渲染、事件入库、自评升版、失败降级。

运行：python -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.config import Config  # noqa: E402
from agent.llm.scripted import ScriptedClient  # noqa: E402
from agent.memory import EventStore  # noqa: E402
from agent.planner import Planner  # noqa: E402
from agent.qa import answer  # noqa: E402
from agent.review import apply_run, evaluate  # noqa: E402
from agent.skills import SkillStore  # noqa: E402
from agent.teach import describe, propose_skill, register  # noqa: E402
from agent.tools.builtin import build_registry  # noqa: E402
from sim.backends import SimBackend, SimCloud  # noqa: E402
from sim.run_scenarios import FIND_CHARGER_SCRIPT  # noqa: E402
from sim.world import SimObject, World  # noqa: E402

NOW = datetime(2026, 12, 13, 8, 30)


class LoopTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = Config()
        self.cfg.data_dir = self.tmp
        self.cfg.ensure_dirs()
        self.registry = build_registry()
        self.memory = EventStore(self.cfg.db_path)
        self.store = SkillStore(self.cfg.skills_dir)
        self.world = World().default_home()
        self.backend = SimBackend(self.world, self.tmp / "frames", now_fn=lambda: NOW)
        self.cloud = SimCloud(self.world)

    def tearDown(self):
        self.memory.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def planner(self, script, now=NOW, final="任务完成。"):
        return Planner(ScriptedClient.from_script(script, final=final), self.registry, self.cfg,
                       memory=self.memory, skill_store=self.store, now_fn=lambda: now,
                       backend=self.backend, cloud=self.cloud)

    def notifications(self):
        path = self.cfg.notify_log
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


class FindChargerLoopTest(LoopTestBase):
    def test_find_charger_writes_event_and_shows_result(self):
        record = self.planner(FIND_CHARGER_SCRIPT).run("帮我找我的手表充电器", trigger="voice")
        self.assertEqual(record.status, "success")
        self.assertEqual(len(record.events), 1)
        self.assertEqual(len(record.steps), 4)
        spoken = self.world.speeches[-1]
        self.assertIn("手表充电器", spoken)
        self.assertNotIn("{{", spoken)  # 模板变量必须被真实观察替换
        screen = self.world.screens[-1]
        self.assertIn("手表充电器", screen["title"])
        self.assertIn("手表充电器", screen["body"])
        # 结果卡展示拍到的原图，并自动带上最近一次视觉证据的红框
        self.assertTrue(screen["image"] and Path(screen["image"]).exists())
        self.assertEqual(screen["bbox"], [0.48, 0.62, 0.3, 0.24])
        self.assertTrue(screen["label"])

    def test_event_carries_evidence(self):
        record = self.planner(FIND_CHARGER_SCRIPT).run("帮我找我的手表充电器")
        cards = self.memory.all(10)
        self.assertEqual(len(cards), 1)
        card = cards[0]
        self.assertEqual(card.room, "home")
        self.assertIn("手表充电器", card.summary)
        self.assertTrue(card.frame_path and card.bbox)

    def test_ocr_keeps_both_parcels(self):
        script = [
            {"name": "camera.capture", "arguments": {"preset": "door", "burst": 3}},
            {"name": "vision.judge", "arguments": {"question": "门口是否有快递", "evidence": True}},
            {"name": "ocr.extract", "arguments": {"fields": ["快递单号", "收件人", "手机", "地址"]}},
        ]
        record = self.planner(script).run("看看门口的快递")
        ocr = next(s for s in record.steps if s.tool == "ocr.extract").observation
        self.assertIn("SF1234567890", ocr["fields"]["快递单号"])
        self.assertIn("SF9876543210", ocr["fields"]["快递单号"])
        self.assertEqual(ocr["fields"]["手机"], "138****5678")

    def test_evidence_verified_against_pixels(self):
        """遮挡时证据校验不过 → 低置信度 + inconclusive，而不是照常给结论。"""
        self.world.occlude("gas", "kitchen", True)
        script = [
            {"name": "camera.capture", "arguments": {"preset": "kitchen", "burst": 1}},
            {"name": "vision.judge", "arguments": {"question": "燃气旋钮是否归位"}},
        ]
        record = self.planner(script).run("看看燃气")
        obs = record.observation("vision.judge")
        self.assertTrue(obs["inconclusive"])
        self.assertLess(obs["confidence"], 0.5)
        self.assertFalse(obs["evidence"][0]["verified"])

    def test_unknown_tool_from_model_is_recorded_not_crashed(self):
        script = [{"name": "lock.open", "arguments": {"door": "front"}}]
        record = self.planner(script).run("把门打开")
        self.assertEqual(record.steps[0].ok, False)
        self.assertIn("不在白名单", record.steps[0].error)


class SkillLoopTest(LoopTestBase):
    def _register_night_check(self):
        skill = propose_skill("以后每晚 10 点检查门窗和燃气", self.registry, self.store, now=NOW)
        return register(skill, self.store, self.registry, confirmed=True, max_steps=8,
                        quiet_hours="23:00-07:00", now=NOW)

    def test_teach_recap_and_registration(self):
        skill = self._register_night_check()
        self.assertEqual(skill.skill_id, "night_check")
        self.assertEqual(skill.version, 1)
        self.assertIn("22:00", describe(skill))
        self.assertIn("门口", describe(skill))

    def test_self_eval_upgrades_then_succeeds(self):
        skill = self._register_night_check()
        self.world.occlude("gas", "kitchen", True)

        rec1 = self.planner([], now=datetime(2026, 12, 13, 22, 0)).run_skill(skill)
        it1 = apply_run(skill, rec1, self.store, self.registry, datetime(2026, 12, 13, 22, 0))
        self.assertEqual(it1["eval"]["status"], "partial")
        self.assertTrue(it1["upgraded"])
        self.assertEqual(it1["version"], 2)

        v2 = self.store.load("night_check")
        self.assertLessEqual(len(v2.steps), 8)
        # 复判步骤必须沿用原机位
        recaptures = [s for s in v2.steps if s["tool"] == "camera.capture"]
        self.assertEqual(recaptures[-1]["args"].get("preset"), "kitchen")
        # 旧版保留
        self.assertEqual(self.store.versions("night_check"), [1, 2])

        rec2 = self.planner([], now=datetime(2026, 12, 14, 22, 0)).run_skill(v2)
        it2 = apply_run(v2, rec2, self.store, self.registry, datetime(2026, 12, 14, 22, 0))
        self.assertEqual(it2["eval"]["status"], "success")
        self.assertFalse(it2["upgraded"])

    def test_rollback(self):
        skill = self._register_night_check()
        self.world.occlude("gas", "kitchen", True)
        rec = self.planner([], now=datetime(2026, 12, 13, 22, 0)).run_skill(skill)
        apply_run(skill, rec, self.store, self.registry, datetime(2026, 12, 13, 22, 0))
        self.assertEqual(self.store.load("night_check").version, 2)
        back = self.store.rollback("night_check", 1)
        self.assertEqual(back.version, 1)
        self.assertEqual(len(back.steps), 6)

    def test_failure_degrades_to_human_confirm(self):
        skill = self._register_night_check()
        self.world.fault("ptz_stuck")
        record = self.planner([], now=datetime(2026, 12, 13, 22, 0)).run_skill(skill)
        self.assertEqual(record.status, "degraded")
        self.assertIn("ptz_ready", record.failure_reason)
        levels = [n["level"] for n in self.notifications()]
        self.assertIn("human_confirm", levels)

    def test_two_failures_flag_needs_human(self):
        skill = self._register_night_check()
        self.world.fault("ptz_stuck")
        now = datetime(2026, 12, 13, 22, 0)
        for i in range(2):
            current = self.store.load("night_check")
            rec = self.planner([], now=now + timedelta(minutes=i)).run_skill(current)
            apply_run(current, rec, self.store, self.registry, now)
        self.assertTrue(self.store.load("night_check").stats["needs_human_confirm"])

    def test_export_import_roundtrip(self):
        skill = self._register_night_check()
        out = self.tmp / "night_check.json"
        self.store.export("night_check", out)
        payload = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(payload["format"], "xiaoman-skill/1")
        fresh = SkillStore(self.tmp / "skills2")
        imported = fresh.import_file(out, self.registry, 8, "23:00-07:00")
        self.assertEqual(imported.skill_id, skill.skill_id)
        self.assertEqual(len(imported.steps), len(skill.steps))


class MedicineReminderLoopTest(LoopTestBase):
    def _reminder_skill(self):
        now = datetime(2026, 12, 13, 7, 50)
        skill = propose_skill("每天早上 8 点提醒我吃药", self.registry, self.store, now=now)
        return register(skill, self.store, self.registry, confirmed=True,
                        max_steps=self.cfg.safety.max_steps,
                        quiet_hours=self.cfg.safety.quiet_hours, now=now)

    def test_reminds_at_eight_without_camera_or_cloud(self):
        skill = self._reminder_skill()
        now = datetime(2026, 12, 13, 8, 0)
        record = self.planner([], now=now).run_skill(skill)
        self.assertEqual(record.status, "success")
        self.assertEqual([s.tool for s in record.steps],
                         ["screen.show", "speaker.speak", "notify.push"])
        screen = self.world.screens[-1]
        self.assertEqual(screen["title"], "该吃药了")
        self.assertIn("08:00", screen["body"])
        self.assertNotIn("{{", screen["body"])
        self.assertIn("该吃药了", self.world.speeches[-1])
        notes = self.notifications()
        self.assertEqual(len(notes), 1)
        self.assertEqual((notes[0]["level"], notes[0]["title"]), ("info", "吃药提醒"))
        self.assertIn("08:00", notes[0]["body"])
        self.assertEqual(self.memory.all(10), [])
        it = apply_run(skill, record, self.store, self.registry, now)
        self.assertEqual(it["eval"]["status"], "success")
        self.assertFalse(it["upgraded"])
        self.assertEqual(self.store.load("daily_med_reminder").version, 1)

    def test_ptz_fault_does_not_block_reminder(self):
        skill = self._reminder_skill()
        self.world.fault("ptz_stuck")
        record = self.planner([], now=datetime(2026, 12, 13, 8, 0)).run_skill(skill)
        self.assertEqual(record.status, "success")
        self.assertIn("该吃药了", self.world.speeches[-1])
        self.assertTrue(self.notifications())


class LampLoopTest(LoopTestBase):
    """技能里的灯：条件成立才动，条件不成立连步骤都不执行。"""

    LAMP_TEXT = "每天早上 8 点检查厨房燃气，有异常就闪吸顶灯"

    def _lamp_skill(self):
        now = datetime(2026, 12, 15, 7, 50)
        skill = propose_skill(self.LAMP_TEXT, self.registry, self.store, now=now)
        return register(skill, self.store, self.registry, confirmed=True,
                        max_steps=self.cfg.safety.max_steps,
                        quiet_hours=self.cfg.safety.quiet_hours, now=now)

    def test_lamp_skipped_when_normal(self):
        skill = self._lamp_skill()
        record = self.planner([], now=datetime(2026, 12, 15, 8, 0)).run_skill(skill)
        self.assertEqual(record.status, "success")
        self.assertNotIn("lamp.set", [s.tool for s in record.steps])
        self.assertEqual(self.world.lamps["ceiling"], "off")
        self.assertEqual(self.world.lamp_log, [])
        log = json.loads(Path(record.log_path).read_text(encoding="utf-8"))
        self.assertTrue(any("lamp.set" in n and "条件未满足" in n for n in log["notes"]),
                        log["notes"])

    def test_lamp_fires_on_abnormal(self):
        skill = self._lamp_skill()
        for obj in self.world.find("gas", "kitchen"):
            obj.abnormal = True
            obj.status_text = "燃气旋钮未归位，灶上有火"
        record = self.planner([], now=datetime(2026, 12, 15, 8, 0)).run_skill(skill)
        self.assertEqual(self.world.lamps["ceiling"], "blink")
        self.assertEqual(len(self.world.lamp_log), 1)
        pushed = [n for n in self.notifications() if n["level"] in ("warn", "urgent")]
        self.assertTrue(pushed)
        self.assertIn("燃气", pushed[-1]["body"])
        self.assertEqual(self.memory.all(10)[0].kind, "gas")

    def test_lamp_gateway_offline_degrades(self):
        skill = self._lamp_skill()
        for obj in self.world.find("gas", "kitchen"):
            obj.abnormal = True
        self.world.fault("lamp_offline")
        record = self.planner([], now=datetime(2026, 12, 15, 8, 0)).run_skill(skill)
        self.assertEqual(record.status, "degraded")
        self.assertIn("lamp.set", record.failure_reason)
        self.assertIn("human_confirm", [n["level"] for n in self.notifications()])
        self.assertEqual(self.world.lamp_log, [])


class RecallTest(LoopTestBase):
    def setUp(self):
        super().setUp()
        self.world.add(SimObject(
            kind="document", label="PASSPORT", preset="living",
            bbox=(0.48, 0.34, 0.12, 0.17), color=(160, 60, 60),
            status_text="护照在客厅书架上", entity="护照",
        ))
        script = [
            {"name": "camera.capture", "arguments": {"preset": "living", "burst": 2}},
            {"name": "vision.judge", "arguments": {"question": "护照是否在画面中"}},
        ]
        seen = datetime(2026, 12, 12, 18, 40)
        self.planner(script, now=seen).run("记录客厅", trigger="schedule")

    def test_answer_cites_evidence(self):
        result = answer("我护照放哪了", self.memory, llm=None, now=datetime(2026, 12, 13, 20, 10))
        self.assertEqual(result["entity"], "护照")
        self.assertIn("2026-12-12 18:40", result["answer"])
        self.assertIn("客厅", result["answer"])
        self.assertTrue(result["cards"])
        self.assertEqual(result["source"], "template")

    def test_unknown_question_returns_empty(self):
        result = answer("我的雨伞在哪", self.memory, llm=None, now=NOW)
        self.assertEqual(result["cards"], [])


class SafetyTest(LoopTestBase):
    def test_quiet_hours_blocks_speech(self):
        late = datetime(2026, 12, 13, 23, 30)
        script = [{"name": "speaker.speak", "arguments": {"text": "夜间播报", "level": "info"}}]
        record = self.planner(script, now=late).run("播报")
        obs = record.observation("speaker.speak")
        self.assertFalse(obs["spoken"])
        self.assertEqual(obs["reason"], "quiet_hours")
        self.assertEqual(self.world.speeches, [])

    def test_step_limit_truncates(self):
        script = [{"name": "camera.capture", "arguments": {"preset": "door", "burst": 1}}] * 9
        record = self.planner(script).run("测试")
        self.assertEqual(record.status, "partial")
        self.assertIn("步数上限", record.failure_reason)
        self.assertEqual(len(record.steps), 8)

    def test_evaluate_flags_missing_evidence(self):
        class FakeStep:
            def __init__(self, obs):
                self.tool = "vision.judge"
                self.ok = True
                self.observation = obs
                self.args = {"question": "门口是否有快递"}
                self.error = ""

        class FakeRecord:
            status = "success"
            failure_reason = ""
            steps = [FakeStep({"question": "门口是否有快递", "conclusion": "有快递",
                               "confidence": 0.9, "evidence": []})]

        result = evaluate(FakeRecord())
        self.assertEqual(result.status, "partial")
        self.assertTrue(any("证据" in i for i in result.issues))


if __name__ == "__main__":
    unittest.main()
