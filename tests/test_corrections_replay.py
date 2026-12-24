"""纠错即学习 + 空间记忆回放测试。

运行：python -m unittest discover -s tests -v
"""
from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.config import Config  # noqa: E402
from agent.corrections import learn_from_correction, parse_correction  # noqa: E402
from agent.llm.scripted import ScriptedClient  # noqa: E402
from agent.memory import EventStore  # noqa: E402
from agent.planner import Planner  # noqa: E402
from agent.qa import answer  # noqa: E402
from agent.replay import build_replay  # noqa: E402
from agent.skills import SkillStore  # noqa: E402
from agent.teach import propose_skill, register  # noqa: E402
from agent.tools.builtin import build_registry  # noqa: E402
from agent.tools.registry import ToolContext, ToolError, ToolValidationError  # noqa: E402
from sim.backends import SimBackend, SimCloud  # noqa: E402
from sim.run_scenarios import FIND_CHARGER_SCRIPT  # noqa: E402
from sim.world import World  # noqa: E402

NOW = datetime(2026, 12, 13, 8, 30)


class CorrectionParseTest(unittest.TestCase):
    def test_entity_after_negation(self):
        self.assertEqual(parse_correction("不是手表充电器，是剃须刀")["entity"], "剃须刀")
        self.assertEqual(parse_correction("不是手表充电器是剃须刀")["entity"], "剃须刀")
        self.assertEqual(parse_correction("是剃须刀不是手表充电器")["entity"], "剃须刀")

    def test_entity_with_wrong_prefix(self):
        parsed = parse_correction("不对，那是我的眼镜")
        self.assertEqual(parsed["entity"], "眼镜")
        self.assertIsNone(parsed["room"])

    def test_entity_with_location(self):
        parsed = parse_correction("不是手表充电器，是剃须刀，在茶几上")
        self.assertEqual(parsed["entity"], "剃须刀")
        self.assertEqual(parsed["room"], "table")

    def test_location_only(self):
        parsed = parse_correction("位置不对，在茶几上")
        self.assertIsNone(parsed["entity"])
        self.assertEqual(parsed["room"], "table")

    def test_should_be_called(self):
        self.assertEqual(parse_correction("应该叫充电宝")["entity"], "充电宝")
        self.assertIsNone(parse_correction("今天天气不错")["entity"])
        self.assertIsNone(parse_correction("今天天气不错")["room"])


class CorrectorBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = Config()
        self.cfg.data_dir = self.tmp
        self.cfg.ensure_dirs()
        self.registry = build_registry()
        self.memory = EventStore(self.cfg.db_path)
        self.store = SkillStore(self.cfg.skills_dir)
        self.world = World().default_home()
        self.backend = SimBackend(self.world, self.cfg.frames_dir, now_fn=lambda: NOW)
        self.cloud = SimCloud(self.world)

    def tearDown(self):
        self.memory.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def planner(self, script, now=NOW, final="任务完成。"):
        return Planner(ScriptedClient.from_script(script, final=final), self.registry, self.cfg,
                       memory=self.memory, skill_store=self.store, now_fn=lambda: now,
                       backend=self.backend, cloud=self.cloud)

    def run_charger_skill(self, now=NOW):
        skill = propose_skill("帮我找我的手表充电器", self.registry, self.store, now=now)
        skill = register(skill, self.store, self.registry, confirmed=True,
                         max_steps=self.cfg.safety.max_steps,
                         quiet_hours=self.cfg.safety.quiet_hours, now=now)
        record = self.planner(FIND_CHARGER_SCRIPT, now).run("帮我找我的手表充电器",
                                                             trigger="voice", skill=skill)
        self.assertEqual(len(record.events), 1)
        return skill, record.events[0]


class CorrectionLearningTest(CorrectorBase):
    def test_correction_updates_event_memory_and_index(self):
        skill, event_id = self.run_charger_skill()
        result = learn_from_correction(
            "不是手表充电器，是剃须刀，在茶几上", self.memory,
            skill_store=self.store, registry=self.registry, now=NOW + timedelta(minutes=1),
            max_steps=self.cfg.safety.max_steps, quiet_hours=self.cfg.safety.quiet_hours)
        self.assertTrue(result["applied"])
        self.assertEqual(result["event_id"], event_id)
        fields = {c["field"]: (c["before"], c["after"]) for c in result["changes"]}
        self.assertEqual(fields["entity"], ("手表充电器", "剃须刀"))
        self.assertEqual(fields["room"], ("home", "table"))

        card = self.memory.get_event(event_id)
        self.assertEqual(card.entity, "剃须刀")
        self.assertEqual(card.room, "table")
        self.assertIn("剃须刀", card.summary)
        self.assertNotIn("手表充电器", card.summary)
        # 实体索引与来源记录同步更新
        self.assertEqual(self.memory.find_entity("我剃须刀在哪"), "剃须刀")
        self.assertIsNone(self.memory.find_entity("手表充电器"))
        history = self.memory.corrections(event_id=event_id)
        self.assertEqual({c["field"] for c in history}, {"entity", "room"})
        self.assertTrue(all(c["source_text"] == "不是手表充电器，是剃须刀，在茶几上"
                            for c in history))
        self.assertTrue(all(c["skill_id"] == skill.skill_id for c in history))

        answered = answer("我的剃须刀放哪了", self.memory, llm=None,
                          now=NOW + timedelta(minutes=5))
        self.assertEqual(answered["entity"], "剃须刀")
        self.assertIn("茶几", answered["answer"])
        self.assertTrue(answered["cards"])

    def test_entity_correction_upgrades_skill_with_diff_and_rollback(self):
        skill, event_id = self.run_charger_skill()
        result = learn_from_correction(
            "不是手表充电器，是剃须刀", self.memory, event_id=event_id,
            skill_store=self.store, registry=self.registry, now=NOW + timedelta(minutes=1),
            max_steps=self.cfg.safety.max_steps, quiet_hours=self.cfg.safety.quiet_hours)
        info = result["skill"]
        self.assertTrue(info["upgraded"])
        self.assertEqual(info["version"], 2)
        self.assertEqual(self.store.versions(skill.skill_id), [1, 2])
        self.assertTrue(any(("steps:" in line or "description:" in line)
                            for line in info["diff"]))

        v2 = self.store.load(skill.skill_id)
        self.assertIn("剃须刀", v2.description)
        self.assertNotIn("手表充电器", v2.description)
        self.assertEqual(v2.stats.get("entity"), "剃须刀")
        judge = next(s for s in v2.steps if s["tool"] == "vision.judge")
        self.assertIn("剃须刀", judge["args"]["question"])
        self.assertNotIn("手表充电器", judge["args"]["question"])
        self.assertTrue(v2.stats.get("corrections"))
        # 机位没被误改
        capture = next(s for s in v2.steps if s["tool"] == "camera.capture")
        self.assertEqual(capture["args"]["preset"], "home")

        back = self.store.rollback(skill.skill_id, 1)
        self.assertEqual(back.version, 1)
        judge_v1 = next(s for s in back.steps if s["tool"] == "vision.judge")
        self.assertIn("手表充电器", judge_v1["args"]["question"])

    def test_location_correction_updates_room_and_skill_preset(self):
        skill, event_id = self.run_charger_skill()
        result = learn_from_correction(
            "位置不对，在茶几上", self.memory, event_id=event_id,
            skill_store=self.store, registry=self.registry, now=NOW + timedelta(minutes=1),
            max_steps=self.cfg.safety.max_steps, quiet_hours=self.cfg.safety.quiet_hours)
        self.assertTrue(result["applied"])
        self.assertEqual([c["field"] for c in result["changes"]], ["room"])
        self.assertEqual(self.memory.get_event(event_id).entity, "手表充电器")
        self.assertEqual(self.memory.get_event(event_id).room, "table")
        info = result["skill"]
        self.assertTrue(info["upgraded"])
        v2 = self.store.load(skill.skill_id)
        capture = next(s for s in v2.steps if s["tool"] == "camera.capture")
        self.assertEqual(capture["args"]["preset"], "table")
        judge = next(s for s in v2.steps if s["tool"] == "vision.judge")
        self.assertIn("手表充电器", judge["args"]["question"])

    def test_board_demo_resumes_latest_learned_skill(self):
        from agent.board_demo import build_skill, prepare_skill

        args = argparse.Namespace(
            goal="帮我找我的手表充电器", question="画面里有没有手表充电器？在什么位置？",
            title="找物结果：手表充电器", preset="home", burst=3, speak_text="")
        skill, created = prepare_skill(
            self.store, build_skill(args), self.registry,
            self.cfg.safety.max_steps, self.cfg.safety.quiet_hours, entity="手表充电器")
        self.assertTrue(created)
        self.assertEqual(skill.version, 1)
        self.assertEqual(skill.stats.get("entity"), "手表充电器")

        v2 = skill.bumped()
        v2.description = "帮我找我的剃须刀"
        v2.stats["entity"] = "剃须刀"
        self.store.save(v2)

        again, created_again = prepare_skill(
            self.store, build_skill(args), self.registry,
            self.cfg.safety.max_steps, self.cfg.safety.quiet_hours, entity="手表充电器")
        self.assertFalse(created_again)
        self.assertEqual(again.version, 2)
        self.assertEqual(again.description, "帮我找我的剃须刀")
        self.assertEqual(again.stats.get("entity"), "剃须刀")

    def test_same_value_is_not_applied_again(self):
        _, event_id = self.run_charger_skill()
        first = learn_from_correction("不是手表充电器，是剃须刀", self.memory,
                                      event_id=event_id, skill_store=self.store,
                                      registry=self.registry, now=NOW)
        self.assertTrue(first["applied"])
        again = learn_from_correction("不是手表充电器，是剃须刀", self.memory,
                                      event_id=event_id, skill_store=self.store,
                                      registry=self.registry, now=NOW)
        self.assertFalse(again["applied"])
        self.assertEqual(len(self.memory.corrections(event_id=event_id)), 1)

    def test_unparsable_or_empty_memory(self):
        with self.assertRaises(ValueError):
            learn_from_correction("不是手表充电器，是剃须刀", self.memory)
        self.memory.add(NOW, "home", "charger", "白色手表充电器", entity="手表充电器")
        with self.assertRaises(ValueError):
            learn_from_correction("今天天气不错", self.memory)

    def test_correction_shown_in_planner_prompt(self):
        _, event_id = self.run_charger_skill()
        learn_from_correction("不是手表充电器，是剃须刀", self.memory, event_id=event_id,
                              now=NOW, skill_store=self.store, registry=self.registry)
        planner = self.planner([])
        prompt = planner.build_system_prompt(
            "帮我找剃须刀", "voice", [], [], "home",
            corrections=self.memory.corrections(limit=5))
        self.assertIn("【用户纠正】", prompt)
        self.assertIn("手表充电器", prompt)
        self.assertIn("剃须刀", prompt)

    def test_privacy_delete_cascades_corrections(self):
        _, event_id = self.run_charger_skill()
        learn_from_correction("不是手表充电器，是剃须刀", self.memory, event_id=event_id,
                              now=NOW)
        self.assertEqual(self.memory.delete_room("home"), 1)
        self.assertEqual(self.memory.corrections(event_id=event_id), [])
        self.assertEqual(self.memory.stats()["corrections"], 0)


class SpatialReplayTest(CorrectorBase):
    def _seed_passport(self):
        frame = self.tmp / "passport.jpg"
        frame.write_bytes(b"fake-jpeg")
        first = self.memory.add(
            datetime(2026, 12, 11, 18, 0), "living", "document", "护照在客厅书架上",
            entity="护照", confidence=0.92, frame_path=str(frame), bbox=[0.48, 0.34, 0.12, 0.17])
        second = self.memory.add(
            datetime(2026, 12, 12, 18, 40), "table", "document", "护照在茶几上",
            entity="护照", confidence=0.9, frame_path=str(frame), bbox=[0.4, 0.5, 0.15, 0.2])
        return first, second, frame

    def test_replay_payload_history_moved_and_stale(self):
        _, second, frame = self._seed_passport()
        fresh = build_replay(self.memory, entity="护照", now=datetime(2026, 12, 13, 8, 0))
        self.assertEqual(fresh["event_id"], second)
        self.assertEqual(fresh["room"], "table")
        self.assertEqual(fresh["room_label"], "茶几")
        self.assertEqual(fresh["bbox"], [0.4, 0.5, 0.15, 0.2])
        self.assertEqual(fresh["frame_path"], str(frame))
        self.assertTrue(fresh["frame_exists"])
        self.assertTrue(fresh["moved"])
        self.assertFalse(fresh["stale"])
        self.assertEqual(len(fresh["history"]), 2)
        self.assertEqual(fresh["history"][1]["room"], "living")

        stale = build_replay(self.memory, entity="护照", now=datetime(2026, 12, 15, 8, 0))
        self.assertTrue(stale["stale"])
        self.assertIn("天前", stale["age_text"])

    def test_replay_tool_shows_old_frame_with_red_bbox(self):
        _, second, frame = self._seed_passport()
        late = datetime(2026, 12, 13, 20, 0)
        record = self.planner([{"name": "memory.replay", "arguments": {"entity": "护照"}}],
                              now=late).run("回放一下护照上次在哪")
        obs = record.observation("memory.replay")
        self.assertTrue(obs["shown"])
        self.assertEqual(obs["event_id"], second)
        self.assertTrue(obs["moved"])
        screen = self.world.screens[-1]
        self.assertEqual(screen["title"], "回放：护照")
        self.assertEqual(screen["image"], str(frame))
        self.assertEqual(screen["bbox"], [0.4, 0.5, 0.15, 0.2])
        self.assertEqual(screen["label"], "护照")
        self.assertFalse(record.events)  # 回放只读，不新增事件

    def test_replay_tool_validation(self):
        ctx = ToolContext(backend=self.backend, cloud=self.cloud, config=self.cfg,
                          memory=self.memory, now=lambda: NOW)
        with self.assertRaises(ToolValidationError):
            self.registry.call("memory.replay", {}, ctx)
        with self.assertRaises(ToolValidationError):
            self.registry.call("memory.replay", {"entity": "雨伞"}, ctx)
        offline = ToolContext(backend=self.backend, cloud=self.cloud, config=self.cfg,
                              now=lambda: NOW)
        with self.assertRaises(ToolError):
            self.registry.call("memory.replay", {"entity": "护照"}, offline)

    def test_answer_attaches_replay_and_stale_warning(self):
        _, second, frame = self._seed_passport()
        fresh = answer("护照放哪了", self.memory, llm=None, now=datetime(2026, 12, 12, 20, 0))
        self.assertEqual(fresh["replay"]["event_id"], second)
        self.assertEqual(fresh["replay"]["frame_path"], str(frame))
        self.assertNotIn("可回放旧帧", fresh["answer"])

        old = answer("护照还在吗", self.memory, llm=None, now=datetime(2026, 12, 15, 20, 0))
        self.assertTrue(old["replay"]["stale"])
        self.assertIn("可能已被移动", old["answer"])
        self.assertIn("可回放旧帧", old["answer"])
        self.assertEqual(old["replay"]["bbox"], [0.4, 0.5, 0.15, 0.2])


if __name__ == "__main__":
    unittest.main()
