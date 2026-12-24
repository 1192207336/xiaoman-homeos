"""实板找物彩排自动重试测试：自评升版后用新版重跑，有上限且不掩盖失败。"""
from __future__ import annotations

import argparse
import io
import json
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent import board_demo  # noqa: E402
from agent.planner import RunRecord, StepRecord  # noqa: E402
from agent.skills import Skill, SkillStore  # noqa: E402
from agent.tools.builtin import build_registry  # noqa: E402

QUESTION = "画面里有没有手表充电器？在什么位置？"
NOW = datetime(2026, 12, 25, 10, 0)


def make_record(status="success", confidence=0.9, question=QUESTION, evidence=True,
                events=None, failure_reason="", steps=None):
    if steps is not None:
        return RunRecord(run_id="run-x", goal="帮我找我的手表充电器", trigger="manual",
                         status=status, final_text=failure_reason,
                         skill_id="board_find_object", steps=steps,
                         events=list(events or []), failure_reason=failure_reason)
    judge_obs = {
        "question": question,
        "confidence": confidence,
        "conclusion": "在桌面左上角" if confidence >= 0.5 else "看不清",
        "evidence": [{"frame_id": "f0", "bbox": [10, 10, 80, 60]}] if evidence else [],
    }
    default_steps = [
        StepRecord(index=0, tool="camera.capture",
                   args={"preset": "home", "burst": 3}, ok=True,
                   observation={"frames": [{"id": "f0"}]}),
        StepRecord(index=1, tool="vision.judge",
                   args={"question": question, "evidence": True}, ok=True,
                   observation=judge_obs),
        StepRecord(index=2, tool="screen.show", args={}, ok=True,
                   observation={"rendered": True}),
    ]
    return RunRecord(run_id="run-x", goal="帮我找我的手表充电器", trigger="manual",
                     status=status, final_text=judge_obs["conclusion"],
                     skill_id="board_find_object", steps=default_steps,
                     events=list(events or []), failure_reason=failure_reason)


class FakePlanner:
    def __init__(self, responder):
        self.responder = responder
        self.calls = []

    def run_skill(self, skill):
        self.calls.append((skill.version, len(skill.steps)))
        return self.responder(skill)


class FakeMemory:
    def __init__(self, ids=()):
        self.events = {int(i): SimpleNamespace(entity="") for i in ids}

    def get_event(self, eid):
        return self.events.get(int(eid))

    def update_event(self, eid, entity):
        self.events[int(eid)].entity = entity


class FakeRuntime:
    def __init__(self, store, registry, planner, memory=None):
        self.store = store
        self.registry = registry
        self.planner = planner
        self.memory = memory or FakeMemory()
        self.closed = False

    def close(self):
        self.closed = True


class BoardDemoRetryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.registry = build_registry()
        self.store = SkillStore(self.tmp / "skills")
        args = argparse.Namespace(
            goal="帮我找我的手表充电器", question=QUESTION,
            title="找物结果：手表充电器", preset="home", burst=3, speak_text="")
        self.skill, created = board_demo.prepare_skill(
            self.store, board_demo.build_skill(args), self.registry,
            max_steps=8, quiet_hours="23:00-07:00", entity="手表充电器")
        self.assertTrue(created)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_upgrade_then_auto_retry_succeeds(self):
        planner = FakePlanner(lambda skill: make_record(
            confidence=0.3 if skill.version == 1 else 0.9))
        rt = FakeRuntime(self.store, self.registry, planner)

        result = board_demo.run_skill_loop(rt, self.skill, max_retries=1,
                                           now_factory=lambda: NOW)
        attempts = result["attempts"]
        self.assertEqual(len(attempts), 2)
        self.assertEqual(planner.calls, [(1, 3), (2, 5)])

        first = attempts[0]
        self.assertEqual(first["skill"].version, 1)
        self.assertEqual(first["iteration"]["eval"]["status"], "partial")
        self.assertTrue(first["iteration"]["upgraded"])
        self.assertEqual(first["iteration"]["version"], 2)

        second = attempts[1]
        self.assertEqual(second["skill"].version, 2)
        self.assertEqual(second["iteration"]["eval"]["status"], "success")
        self.assertFalse(second["iteration"]["upgraded"])
        self.assertEqual(second["iteration"]["version"], 2)
        self.assertIs(result["final"], second)

        self.assertEqual(self.store.versions("board_find_object"), [1, 2])
        v2 = self.store.load("board_find_object")
        capture = next(s for s in v2.steps if s["tool"] == "camera.capture")
        self.assertEqual(capture["args"]["burst"], 5)
        self.assertEqual(sum(1 for s in v2.steps if s["tool"] == "vision.judge"), 2)
        self.assertEqual(v2.stats["runs"], 2)
        self.assertEqual(v2.stats["success"], 1)
        self.assertEqual(v2.stats["fail"], 1)
        self.assertEqual(v2.stats["consecutive_failures"], 0)
        self.assertFalse(v2.stats["needs_human_confirm"])

    def test_success_stops_without_retry(self):
        planner = FakePlanner(lambda skill: make_record(confidence=0.9))
        rt = FakeRuntime(self.store, self.registry, planner)
        result = board_demo.run_skill_loop(rt, self.skill, max_retries=1,
                                           now_factory=lambda: NOW)
        self.assertEqual(len(result["attempts"]), 1)
        self.assertEqual(planner.calls, [(1, 3)])
        self.assertFalse(result["final"]["iteration"]["upgraded"])
        self.assertEqual(self.store.load("board_find_object").version, 1)

    def test_max_retries_zero_disables_auto_retry(self):
        planner = FakePlanner(lambda skill: make_record(confidence=0.3))
        rt = FakeRuntime(self.store, self.registry, planner)
        result = board_demo.run_skill_loop(rt, self.skill, max_retries=0,
                                           now_factory=lambda: NOW)
        self.assertEqual(len(result["attempts"]), 1)
        self.assertEqual(planner.calls, [(1, 3)])
        self.assertTrue(result["final"]["iteration"]["upgraded"])
        self.assertEqual(self.store.load("board_find_object").version, 2)

    def test_second_failure_stops_and_flags_human_confirm(self):
        planner = FakePlanner(lambda skill: make_record(confidence=0.3))
        rt = FakeRuntime(self.store, self.registry, planner)
        result = board_demo.run_skill_loop(rt, self.skill, max_retries=3,
                                           now_factory=lambda: NOW)
        self.assertEqual(len(result["attempts"]), 2)
        self.assertEqual(planner.calls, [(1, 3), (2, 5)])
        final_it = result["final"]["iteration"]
        self.assertEqual(final_it["eval"]["status"], "partial")
        self.assertFalse(final_it["upgraded"])
        self.assertTrue(final_it["needs_human_confirm"])
        v2 = self.store.load("board_find_object")
        self.assertEqual(v2.version, 2)
        self.assertTrue(v2.stats["needs_human_confirm"])
        self.assertEqual(v2.stats["consecutive_failures"], 2)

    def test_no_upgrade_failure_stops_without_retry(self):
        failed_step = StepRecord(index=0, tool="camera.capture", args={}, ok=False,
                                 error="相机离线")
        planner = FakePlanner(lambda skill: make_record(
            status="failed", failure_reason="相机离线", steps=[failed_step]))
        rt = FakeRuntime(self.store, self.registry, planner)
        result = board_demo.run_skill_loop(rt, self.skill, max_retries=1,
                                           now_factory=lambda: NOW)
        self.assertEqual(len(result["attempts"]), 1)
        self.assertEqual(planner.calls, [(1, 3)])
        self.assertFalse(result["final"]["iteration"]["upgraded"])
        self.assertEqual(self.store.load("board_find_object").version, 1)

    def test_retry_cap_prevents_endless_loop(self):
        class AlwaysUpgradeStore:
            def load(self, skill_id):
                return Skill(skill_id=skill_id, version=99)

        planner = FakePlanner(lambda skill: make_record(confidence=0.3))
        rt = SimpleNamespace(store=AlwaysUpgradeStore(), registry=self.registry,
                             planner=planner)
        fake_apply = lambda skill, record, store, registry, now=None: {
            "eval": {"status": "partial", "reason": "测试"}, "upgraded": True,
            "version": skill.version + 1, "patch_notes": "测试"}
        with mock.patch.object(board_demo, "apply_run", side_effect=fake_apply):
            result = board_demo.run_skill_loop(rt, self.skill, max_retries=2,
                                               now_factory=lambda: NOW)
        self.assertEqual(len(result["attempts"]), 3)
        self.assertEqual(len(planner.calls), 3)

    def test_main_reports_attempts_and_exit_code(self):
        planner = FakePlanner(lambda skill: make_record(
            confidence=0.3 if skill.version == 1 else 0.9,
            events=[1] if skill.version == 1 else [2]))
        memory = FakeMemory([1, 2])
        rt = FakeRuntime(self.store, self.registry, planner, memory)
        fake_cfg = SimpleNamespace(
            device=SimpleNamespace(backend="sim", endpoint=""),
            llm=SimpleNamespace(backend="openai_compat"),
            data_dir=self.tmp,
            safety=SimpleNamespace(max_steps=8, quiet_hours="23:00-07:00"))
        with mock.patch.object(board_demo.Config, "load", return_value=fake_cfg), \
                mock.patch.object(board_demo, "Runtime", return_value=rt), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            code = board_demo.main(["--endpoint", "http://board:8080"])
        self.assertEqual(code, 0)
        self.assertTrue(rt.closed)
        text = out.getvalue()
        self.assertIn("== 第 1/2 次执行（board_find_object v1）==", text)
        self.assertIn("技能升版：v1 → v2", text)
        self.assertIn("== 第 2/2 次执行（board_find_object v2）==", text)
        self.assertIn("自动重试：共执行 2 次（升版后重试 1 次）", text)
        payload = json.loads(text.strip().splitlines()[-1])
        self.assertEqual(payload["attempts"], 2)
        self.assertTrue(payload["upgraded"])
        self.assertEqual(payload["final_eval"], "success")
        self.assertEqual(payload["status"], "success")
        self.assertEqual(payload["skill_version"], 2)
        self.assertEqual(memory.events[1].entity, "手表充电器")
        self.assertEqual(memory.events[2].entity, "手表充电器")

    def test_main_returns_nonzero_when_retry_disabled_and_eval_partial(self):
        planner = FakePlanner(lambda skill: make_record(confidence=0.3))
        rt = FakeRuntime(self.store, self.registry, planner)
        fake_cfg = SimpleNamespace(
            device=SimpleNamespace(backend="sim", endpoint=""),
            llm=SimpleNamespace(backend="openai_compat"),
            data_dir=self.tmp,
            safety=SimpleNamespace(max_steps=8, quiet_hours="23:00-07:00"))
        with mock.patch.object(board_demo.Config, "load", return_value=fake_cfg), \
                mock.patch.object(board_demo, "Runtime", return_value=rt), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            code = board_demo.main(["--endpoint", "http://board:8080",
                                    "--max-retries", "0"])
        self.assertEqual(code, 1)
        payload = json.loads(out.getvalue().strip().splitlines()[-1])
        self.assertEqual(payload["attempts"], 1)
        self.assertEqual(payload["final_eval"], "partial")
        self.assertTrue(payload["upgraded"])


if __name__ == "__main__":
    unittest.main()
