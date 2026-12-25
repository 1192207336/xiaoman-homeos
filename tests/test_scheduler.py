"""定时调度测试：cron 到点执行、同分钟去重、重启续接、常驻轮询。"""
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
from agent.skills import Skill, SkillStore  # noqa: E402
from agent.teach import propose_skill, register  # noqa: E402
from agent.tools.builtin import build_registry  # noqa: E402
from sim.backends import SimBackend, SimCloud  # noqa: E402
from sim.world import World  # noqa: E402

NOW = datetime(2026, 12, 26, 7, 50)


class FakeRuntime:
    def __init__(self, planner, registry):
        self.planner = planner
        self.registry = registry
        self.closed = False

    def close(self):
        self.closed = True


class SchedulerTest(unittest.TestCase):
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
        self.created = []

    def tearDown(self):
        self.memory.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def planner_for(self, now):
        return Planner(ScriptedClient.from_script([], final="任务完成。"), self.registry,
                       self.cfg, memory=self.memory, skill_store=self.store,
                       now_fn=lambda: now, backend=self.backend, cloud=self.cloud)

    def factory(self, now):
        rt = FakeRuntime(self.planner_for(now), self.registry)
        self.created.append((now, rt))
        return rt

    def remember_skill(self):
        skill = propose_skill("每天早上 8 点提醒我吃药", self.registry, self.store, now=NOW)
        return register(skill, self.store, self.registry, confirmed=True,
                        max_steps=self.cfg.safety.max_steps,
                        quiet_hours=self.cfg.safety.quiet_hours, now=NOW)

    def notifications(self):
        path = self.cfg.notify_log
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]

    def test_tick_runs_at_cron_minute_once_and_is_idempotent(self):
        skill = self.remember_skill()
        self.assertEqual(skill.trigger, {"type": "schedule", "cron": "0 8 * * *"})

        early = scheduler.tick(self.cfg, datetime(2026, 12, 26, 7, 59),
                               runtime_factory=self.factory)
        self.assertEqual(early, [])
        self.assertEqual(self.created, [])

        results = scheduler.tick(self.cfg, datetime(2026, 12, 26, 8, 0),
                                 runtime_factory=self.factory)
        self.assertEqual(len(results), 1)
        item = results[0]
        self.assertEqual(item["skill_id"], "daily_med_reminder")
        self.assertEqual(item["slot"], "2026-12-26T08:00")
        self.assertTrue(item["executed"])
        self.assertEqual(item["status"], "success")
        self.assertEqual(item["eval"], "success")
        self.assertFalse(item["upgraded"])
        self.assertEqual(item["error"], "")
        self.assertEqual(self.world.screens[-1]["title"], "该吃药了")
        self.assertEqual(len(self.notifications()), 1)
        self.assertTrue(self.created[0][1].closed)
        state = json.loads((self.tmp / "schedule_state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["fired"]["daily_med_reminder"]["slot"], "2026-12-26T08:00")
        self.assertEqual(state["fired"]["daily_med_reminder"]["status"], "success")

        again = scheduler.tick(self.cfg, datetime(2026, 12, 26, 8, 0),
                               runtime_factory=self.factory)
        self.assertEqual(again, [])
        self.assertEqual(len(self.created), 1)
        self.assertEqual(len(self.notifications()), 1)

        forced = scheduler.tick(self.cfg, datetime(2026, 12, 26, 8, 0), force=True,
                                runtime_factory=self.factory)
        self.assertEqual(len(forced), 1)
        self.assertEqual(len(self.notifications()), 2)

        next_day = scheduler.tick(self.cfg, datetime(2026, 12, 27, 8, 0),
                                  runtime_factory=self.factory)
        self.assertEqual(len(next_day), 1)
        self.assertEqual(len(self.notifications()), 3)

        off_minute = scheduler.tick(self.cfg, datetime(2026, 12, 27, 8, 1),
                                    runtime_factory=self.factory)
        self.assertEqual(off_minute, [])

    def test_dry_run_does_not_execute_or_write_state(self):
        self.remember_skill()
        results = scheduler.tick(self.cfg, datetime(2026, 12, 26, 8, 0),
                                 runtime_factory=self.factory, dry_run=True)
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0]["executed"])
        self.assertEqual(results[0]["slot"], "2026-12-26T08:00")
        self.assertEqual(self.created, [])
        self.assertFalse((self.tmp / "schedule_state.json").exists())
        self.assertEqual(self.notifications(), [])

        real = scheduler.tick(self.cfg, datetime(2026, 12, 26, 8, 0),
                              runtime_factory=self.factory)
        self.assertEqual(len(real), 1)
        self.assertEqual(len(self.notifications()), 1)

    def test_restart_keeps_same_slot_dedupe(self):
        self.remember_skill()
        first = scheduler.tick(self.cfg, datetime(2026, 12, 26, 8, 0),
                               runtime_factory=self.factory)
        self.assertEqual(len(first), 1)

        reopened_store = SkillStore(self.cfg.skills_dir)
        state = scheduler.load_state(self.tmp / "schedule_state.json")
        self.assertEqual(scheduler.due_skills(reopened_store,
                                              datetime(2026, 12, 26, 8, 0, 40),
                                              state), [])
        second = scheduler.tick(self.cfg, datetime(2026, 12, 26, 8, 0, 40),
                                runtime_factory=self.factory)
        self.assertEqual(second, [])
        self.assertEqual(len(self.notifications()), 1)

    def test_non_schedule_and_invalid_cron_are_ignored(self):
        self.store.save(Skill(skill_id="manual_only", description="手动",
                              trigger={"type": "manual"}, steps=[]))
        self.store.save(Skill(skill_id="bad_cron", description="坏 cron",
                              trigger={"type": "schedule", "cron": "not a cron"},
                              steps=[]))
        self.assertEqual(scheduler.scheduled_skills(self.store), [])
        self.assertEqual(scheduler.upcoming(self.store, NOW), [])
        self.assertEqual(scheduler.tick(self.cfg, datetime(2026, 12, 26, 8, 0),
                                        runtime_factory=self.factory), [])

    def test_skill_exception_recorded_and_slot_marked(self):
        self.remember_skill()
        self.store.save(Skill(
            skill_id="morning_water", description="早上喝水提醒",
            trigger={"type": "schedule", "cron": "0 8 * * *"},
            steps=[{"tool": "notify.push",
                    "args": {"level": "info", "title": "喝水", "body": "到点喝水"}}],
            success_criteria=[], fallback=["retry_once", "notify_human"]))

        class FlakyPlanner:
            def __init__(self, real, bad_id):
                self.real = real
                self.bad_id = bad_id

            def run_skill(self, skill):
                if skill.skill_id == self.bad_id:
                    raise RuntimeError("模拟执行异常")
                return self.real.run_skill(skill)

        def flaky_factory(now):
            rt = FakeRuntime(FlakyPlanner(self.planner_for(now), "daily_med_reminder"),
                             self.registry)
            self.created.append((now, rt))
            return rt

        results = scheduler.tick(self.cfg, datetime(2026, 12, 26, 8, 0),
                                 runtime_factory=flaky_factory)
        by_id = {r["skill_id"]: r for r in results}
        self.assertIn("模拟执行异常", by_id["daily_med_reminder"]["error"])
        self.assertTrue(by_id["daily_med_reminder"]["executed"])
        self.assertEqual(by_id["morning_water"]["status"], "success")
        self.assertEqual([n["title"] for n in self.notifications()], ["喝水"])
        state = json.loads((self.tmp / "schedule_state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["fired"]["daily_med_reminder"]["slot"], "2026-12-26T08:00")
        self.assertEqual(state["fired"]["morning_water"]["slot"], "2026-12-26T08:00")
        again = scheduler.tick(self.cfg, datetime(2026, 12, 26, 8, 0),
                               runtime_factory=flaky_factory)
        self.assertEqual(again, [])
        self.assertEqual(len(self.notifications()), 1)

    def test_upcoming_lists_next_fire_time(self):
        self.remember_skill()
        morning = scheduler.upcoming(self.store, datetime(2026, 12, 26, 7, 0))
        self.assertEqual(morning, [{
            "skill_id": "daily_med_reminder", "version": 1, "cron": "0 8 * * *",
            "next_at": "2026-12-26T08:00:00"}])
        after = scheduler.upcoming(self.store, datetime(2026, 12, 26, 8, 0))
        self.assertEqual(after[0]["next_at"], "2026-12-27T08:00:00")

    def test_watch_ticks_and_reports_due_once(self):
        self.remember_skill()
        times = [datetime(2026, 12, 26, 7, 59), datetime(2026, 12, 26, 8, 0),
                 datetime(2026, 12, 26, 8, 0), datetime(2026, 12, 26, 8, 1)]
        it = iter(times)
        sleeps = []
        seen = []
        ticks = scheduler.watch(
            self.cfg, self.factory, interval_s=5.0, max_ticks=4,
            clock=lambda: next(it), sleep=sleeps.append,
            on_tick=lambda now, results: seen.append((now, results)))
        self.assertEqual(ticks, 4)
        self.assertEqual(sleeps, [5.0, 5.0, 5.0])
        fired = [(now, results) for now, results in seen if results]
        self.assertEqual(len(fired), 1)
        self.assertEqual(fired[0][0], datetime(2026, 12, 26, 8, 0))
        self.assertEqual(fired[0][1][0]["skill_id"], "daily_med_reminder")
        self.assertEqual(len(self.notifications()), 1)

    def test_watch_survives_runtime_factory_error(self):
        self.remember_skill()

        def broken_factory(now):
            raise RuntimeError("运行时不可用")

        times = [datetime(2026, 12, 26, 8, 0), datetime(2026, 12, 26, 8, 1)]
        it = iter(times)
        seen = []
        ticks = scheduler.watch(
            self.cfg, broken_factory, interval_s=1.0, max_ticks=2,
            clock=lambda: next(it), sleep=lambda s: None,
            on_tick=lambda now, results: seen.append(results))
        self.assertEqual(ticks, 2)
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0][0]["error"], "RuntimeError: 运行时不可用")
        self.assertEqual(seen[0][0]["skill_id"], "")
        self.assertEqual(seen[1], [])
        self.assertFalse((self.tmp / "schedule_state.json").exists())


if __name__ == "__main__":
    unittest.main()
