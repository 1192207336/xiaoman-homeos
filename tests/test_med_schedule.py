"""隔天吃药提醒测试：每 N 天触发（跨月不连触）、确认时拍照留证、超时/稍后/拍照失败不记已服药。"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent import scheduler  # noqa: E402
from agent.config import Config  # noqa: E402
from agent.llm.scripted import ScriptedClient  # noqa: E402
from agent.memory import EventStore  # noqa: E402
from agent.planner import Planner  # noqa: E402
from agent.review import apply_run  # noqa: E402
from agent.skills import CronSpec, SkillStore, trigger_cron_spec, validate_skill  # noqa: E402
from agent.teach import (describe, parse_med_plan, parse_trigger,  # noqa: E402
                         propose_skill, register)
from agent.tools.builtin import build_registry  # noqa: E402
from agent.tools.registry import ToolError  # noqa: E402
from sim.backends import SimBackend, SimCloud  # noqa: E402
from sim.world import World  # noqa: E402

ANCHOR_NOW = datetime(2027, 1, 1, 7, 50)
PHRASE = "隔一天早上 8 点提醒我吃半片非布司他"


class FakeRuntime:
    def __init__(self, planner, registry):
        self.planner = planner
        self.registry = registry
        self.closed = False

    def close(self):
        self.closed = True


class EveryOtherDayCronTest(unittest.TestCase):
    def test_parse_phrase_and_validate_skill(self):
        trigger = parse_trigger(PHRASE, now=ANCHOR_NOW)
        self.assertEqual(trigger, {"type": "schedule", "cron": "0 8 * * *",
                                   "every_days": 2, "anchor": "2027-01-01"})
        self.assertEqual(parse_med_plan(PHRASE), {"name": "非布司他", "dose": "半片"})
        reg = build_registry()
        skill = propose_skill(PHRASE, reg, now=ANCHOR_NOW)
        self.assertEqual(skill.skill_id, "med_every_other_day")
        self.assertEqual([s["tool"] for s in skill.steps], ["med.remind_confirm"])
        self.assertEqual(skill.steps[0]["args"]["expected"], "非布司他")
        self.assertEqual(skill.steps[0]["args"]["dose"], "半片")
        self.assertEqual(validate_skill(skill, reg, 8, "23:00-07:00"), [])
        self.assertIn("每2天（隔一天）", describe(skill))
        self.assertIn("拍照留证", describe(skill))

    def test_every_two_days_crosses_month_without_consecutive_days(self):
        spec = CronSpec("0 8 * * *", every_days=2, anchor="2027-01-01")
        self.assertTrue(spec.matches(datetime(2027, 1, 1, 8, 0)))
        self.assertFalse(spec.matches(datetime(2027, 1, 2, 8, 0)))
        self.assertTrue(spec.matches(datetime(2027, 1, 3, 8, 0)))
        # 1 月 31 日（偏移 30 天）触发，2 月 1 日（偏移 31 天）不触发，避免 */2 跨月连触
        self.assertTrue(spec.matches(datetime(2027, 1, 31, 8, 0)))
        self.assertFalse(spec.matches(datetime(2027, 2, 1, 8, 0)))
        self.assertTrue(spec.matches(datetime(2027, 2, 2, 8, 0)))
        self.assertFalse(spec.matches(datetime(2026, 12, 31, 8, 0)))
        self.assertEqual(spec.next_after(datetime(2027, 1, 1, 8, 0)),
                         datetime(2027, 1, 3, 8, 0))
        self.assertEqual(spec.next_after(datetime(2027, 1, 31, 8, 0)),
                         datetime(2027, 2, 2, 8, 0))
        with self.assertRaises(ValueError):
            CronSpec("0 8 * * *", every_days=2)
        with self.assertRaises(ValueError):
            CronSpec("0 8 * * *", every_days=0)

    def test_scheduler_fires_every_other_day_and_upcoming(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            cfg = Config()
            cfg.data_dir = tmp
            cfg.ensure_dirs()
            reg = build_registry()
            store = SkillStore(cfg.skills_dir)
            skill = propose_skill(PHRASE, reg, store, now=ANCHOR_NOW)
            register(skill, store, reg, confirmed=True, max_steps=8,
                     quiet_hours="23:00-07:00", now=ANCHOR_NOW)
            world = World().default_home()
            memory = EventStore(cfg.db_path)
            backend = SimBackend(world, cfg.frames_dir, now_fn=lambda: ANCHOR_NOW)
            cloud = SimCloud(world)

            def factory(now):
                planner = Planner(ScriptedClient.from_script([], final="完成"),
                                  reg, cfg, memory=memory, skill_store=store,
                                  now_fn=lambda: now, backend=backend, cloud=cloud)
                return FakeRuntime(planner, reg)

            backend.ui_events = [{"confirmed": True, "source": "touch",
                                  "button": "已服药"}]
            first = scheduler.tick(cfg, datetime(2027, 1, 1, 8, 0),
                                   runtime_factory=factory)
            self.assertEqual(len(first), 1)
            self.assertEqual(first[0]["every_days"], 2)
            self.assertEqual(first[0]["anchor"], "2027-01-01")
            self.assertEqual(len(memory.med_logs(5)), 1)
            self.assertTrue(memory.med_logs(5)[0]["confirmed"])

            # 第二天同一时间不触发（隔一天）
            second = scheduler.tick(cfg, datetime(2027, 1, 2, 8, 0),
                                    runtime_factory=factory)
            self.assertEqual(second, [])
            self.assertEqual(len(memory.med_logs(5)), 1)

            # 第三天再次触发；同分钟重跑不重复
            backend.ui_events = [{"confirmed": True, "source": "touch",
                                  "button": "已服药"}]
            third = scheduler.tick(cfg, datetime(2027, 1, 3, 8, 0),
                                   runtime_factory=factory)
            self.assertEqual(len(third), 1)
            self.assertEqual(len(memory.med_logs(5)), 2)
            again = scheduler.tick(cfg, datetime(2027, 1, 3, 8, 0),
                                   runtime_factory=factory)
            self.assertEqual(again, [])

            upcoming = scheduler.upcoming(SkillStore(cfg.skills_dir),
                                          datetime(2027, 1, 1, 8, 0))
            self.assertEqual(upcoming[0]["next_at"], "2027-01-03T08:00:00")
            self.assertEqual(upcoming[0]["every_days"], 2)
            memory.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class MedRemindConfirmTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = Config()
        self.cfg.data_dir = self.tmp
        self.cfg.ensure_dirs()
        self.reg = build_registry()
        self.memory = EventStore(self.cfg.db_path)
        self.store = SkillStore(self.cfg.skills_dir)
        self.world = World().default_home()
        self.backend = SimBackend(self.world, self.cfg.frames_dir,
                                  now_fn=lambda: datetime.now())
        self.cloud = SimCloud(self.world)

    def tearDown(self):
        self.memory.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _skill(self):
        skill = propose_skill(PHRASE, self.reg, self.store, now=ANCHOR_NOW)
        return register(skill, self.store, self.reg, confirmed=True, max_steps=8,
                        quiet_hours="23:00-07:00", now=ANCHOR_NOW)

    def _run(self, skill, now, backend=None, events=None):
        backend = backend or self.backend
        backend.ui_events = list(events or [])
        planner = Planner(ScriptedClient.from_script([], final="完成"), self.reg,
                          self.cfg, memory=self.memory, skill_store=self.store,
                          now_fn=lambda: now, backend=backend, cloud=self.cloud)
        record = planner.run_skill(skill)
        return planner, record

    def _last_event(self):
        row = self.memory.conn.execute(
            "SELECT * FROM events ORDER BY id DESC LIMIT 1").fetchone()
        return dict(row) if row else {}

    def _notifications(self):
        path = self.cfg.notify_log
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()]

    def test_confirm_captures_photo_and_writes_med_log(self):
        skill = self._skill()
        now = datetime(2027, 1, 1, 8, 0)
        planner, record = self._run(skill, now, events=[{
            "confirmed": True, "source": "imu", "button": "已服药",
            "x": 0, "y": 0, "elapsed_s": 0.16, "timed_out": False}])
        self.assertEqual(record.status, "success")
        self.assertEqual([s.tool for s in record.steps], ["med.remind_confirm"])
        obs = record.steps[0].observation
        self.assertTrue(obs["clicked"])
        self.assertTrue(obs["confirmed"])
        self.assertTrue(obs["recorded"])
        self.assertTrue(obs["photo"]["ok"])
        photo = Path(obs["photo"]["path"])
        self.assertTrue(photo.exists())
        self.assertGreater(photo.stat().st_size, 0)
        self.assertEqual(photo.parent, self.tmp / "med_photos")
        self.assertTrue(obs["photo"]["frame_id"].endswith("-home-0"))
        self.assertEqual(self.world.captures.get("home"), 1)

        self.assertEqual(len(self.world.screens), 2)
        reminder_card = self.world.screens[0]
        self.assertEqual(reminder_card["theme"], "warn")
        self.assertIn("非布司他", reminder_card["title"])
        self.assertEqual(reminder_card["buttons"], ["已服药", "稍后提醒"])
        self.assertIn("半颗药放在镜头前", reminder_card["body"])
        final_card = self.world.screens[1]
        self.assertEqual(final_card["title"], "已记录服药")
        self.assertEqual(final_card["theme"], "ok")
        self.assertEqual(final_card["image"], obs["photo"]["source_path"])
        self.assertIn("半片非布司他", self.world.speeches[0])

        logs = self.memory.med_logs(5)
        self.assertEqual(len(logs), 1)
        log = logs[0]
        self.assertEqual(log["verdict"], "reminder")
        self.assertEqual(log["expected"], "非布司他")
        self.assertEqual(log["dose"], "半片")
        self.assertTrue(log["confirmed"])
        self.assertEqual(log["confirm_source"], "imu")
        self.assertEqual(log["confirm_button"], "已服药")
        self.assertEqual(log["frame_path"], str(photo))
        self.assertEqual(log["confirm_frame_path"], str(photo))
        self.assertEqual(log["rule"]["cadence"], "every_other_day")
        events = self.memory.all(5)
        self.assertEqual(len(events), 1)
        raw_event = self._last_event()
        self.assertEqual(events[0].kind, "med")
        self.assertEqual(raw_event["result"], "confirmed")
        self.assertIn("拍照留证", events[0].summary)
        self.assertEqual(events[0].frame_path, str(photo))

        notes = self._notifications()
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["level"], "info")
        self.assertIn("半片非布司他", notes[0]["title"])

        it = apply_run(skill, record, self.store, self.reg, now)
        self.assertEqual(it["eval"]["status"], "success")
        self.assertFalse(it["upgraded"])
        self.assertEqual(self.store.load("med_every_other_day").version, 1)

    def test_timeout_records_unconfirmed_and_no_photo(self):
        skill = self._skill()
        now = datetime(2027, 1, 1, 8, 0)
        _, record = self._run(skill, now, events=[])
        obs = record.steps[0].observation
        self.assertFalse(obs["clicked"])
        self.assertFalse(obs["confirmed"])
        self.assertFalse(obs["recorded"])
        self.assertEqual(obs["reason"], "timeout")
        self.assertFalse(obs["photo"]["ok"])
        photo_dir = self.tmp / "med_photos"
        self.assertFalse(photo_dir.exists() and list(photo_dir.glob("*")))

        logs = self.memory.med_logs(5)
        self.assertEqual(len(logs), 1)
        self.assertFalse(logs[0]["confirmed"])
        self.assertEqual(logs[0]["confirm_source"], "timeout")
        self.assertEqual(logs[0]["frame_path"], "")
        events = self.memory.all(5)
        self.assertEqual(events[0].kind, "med_unconfirmed")
        self.assertEqual(self._last_event()["result"], "unconfirmed")
        self.assertEqual(events[0].frame_path, "")
        self.assertEqual(self.world.screens[-1]["title"], "未确认服药")
        notes = self._notifications()
        self.assertTrue(any(n["level"] == "warn" and "未确认服药" in n["title"]
                            for n in notes))

    def test_later_button_records_unconfirmed_and_no_photo(self):
        skill = self._skill()
        now = datetime(2027, 1, 1, 8, 0)
        _, record = self._run(skill, now, events=[{
            "button": "稍后提醒", "source": "touch", "x": 495, "y": 391,
            "elapsed_s": 2.9}])
        obs = record.steps[0].observation
        self.assertFalse(obs["clicked"])
        self.assertEqual(obs["reason"], "later")
        self.assertFalse(obs["recorded"])
        log = self.memory.med_logs(5)[0]
        self.assertFalse(log["confirmed"])
        self.assertEqual(log["confirm_button"], "稍后提醒")
        self.assertEqual(log["confirm_source"], "touch")
        notes = self._notifications()
        self.assertTrue(any(n["level"] == "warn" and "稍后提醒" in n["body"]
                            for n in notes))
        self.assertEqual(self.memory.all(5)[0].kind, "med_unconfirmed")
        self.assertEqual(self._last_event()["result"], "unconfirmed")

    def test_photo_failure_is_not_recorded_as_taken(self):
        skill = self._skill()

        class BrokenCameraBackend(SimBackend):
            def __init__(self, *a, **kw):
                super().__init__(*a, **kw)
                self.camera_calls = 0

            def camera_capture(self, preset, burst=1):
                self.camera_calls += 1
                raise ToolError("摄像头无响应")

        backend = BrokenCameraBackend(self.world, self.cfg.frames_dir,
                                      now_fn=lambda: datetime.now())
        now = datetime(2027, 1, 1, 8, 0)
        _, record = self._run(skill, now, backend=backend, events=[{
            "confirmed": True, "source": "touch", "button": "已服药",
            "x": 80, "y": 420, "elapsed_s": 0.4, "timed_out": False}])
        obs = record.steps[0].observation
        self.assertTrue(obs["clicked"])
        self.assertFalse(obs["recorded"])
        self.assertEqual(obs["reason"], "photo_failed")
        self.assertFalse(obs["photo"]["ok"])
        self.assertIn("摄像头无响应", obs["photo"]["error"])
        self.assertEqual(backend.camera_calls, 2)  # 确认后立即拍，失败自动重试 1 次
        self.assertEqual(self.world.screens[-1]["title"], "拍照失败 未记录")

        log = self.memory.med_logs(5)[0]
        self.assertFalse(log["confirmed"])
        self.assertEqual(log["confirm_source"], "touch")
        self.assertEqual(log["confirm_button"], "已服药")
        self.assertEqual(log["frame_path"], "")
        self.assertEqual(log["confirm_frame_path"], "")
        self.assertIn("photo_error", log["ocr_fields"])
        event = self.memory.all(5)[0]
        self.assertEqual(event.kind, "med_unconfirmed")
        self.assertEqual(self._last_event()["result"], "photo_failed")
        self.assertIn("拍照失败", event.summary)
        notes = self._notifications()
        self.assertTrue(any(n["level"] == "warn" and "拍照失败" in n["title"]
                            for n in notes))


if __name__ == "__main__":
    unittest.main()
