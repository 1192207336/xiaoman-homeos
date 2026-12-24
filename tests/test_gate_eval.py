"""端侧门控 vs 全量上云采样工具测试。"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent import gate_eval  # noqa: E402


def make_stats(frames=0, passed=0, blocked=0, triggered=0, uploads=0,
               false_alarms=0, elapsed=0.0, motion=0, model=0, sound=0, imu=0,
               enabled=True, running=True, threshold=0.6, upload_url=False):
    return {
        "ok": True, "enabled": enabled, "running": running,
        "frames_checked": frames, "passed": passed, "blocked": blocked,
        "triggered": triggered, "uploads": uploads, "false_alarms": false_alarms,
        "threshold": threshold, "base_threshold": 0.6,
        "route_hits": {"motion": motion, "model": model, "sound": sound, "imu": imu},
        "last": {"trigger": False, "score": 0.1},
        "upload_url_configured": upload_url, "elapsed_s": elapsed,
    }


class GateSummarizeTest(unittest.TestCase):
    def test_window_blocks_all_frames_when_no_trigger(self):
        before = make_stats(frames=1000, passed=2, blocked=998, triggered=1, uploads=1,
                            elapsed=200.0, motion=2, model=800, sound=5)
        after = make_stats(frames=1150, passed=4, blocked=1146, triggered=1, uploads=1,
                           false_alarms=1, elapsed=230.0, motion=3, model=900, sound=6)
        s = gate_eval.summarize(before, after, wall_s=30.0)
        self.assertEqual(s["frames_checked"], 150)
        self.assertEqual(s["passed"], 2)
        self.assertEqual(s["blocked"], 148)
        self.assertEqual(s["triggered"], 0)
        self.assertEqual(s["uploads"], 0)
        self.assertEqual(s["false_alarms"], 1)
        self.assertEqual(s["route_hits"], {"motion": 1, "model": 100, "sound": 1, "imu": 0})
        self.assertEqual(s["pass_rate"], round(2 / 150, 4))
        self.assertEqual(s["block_rate"], round(148 / 150, 4))
        self.assertEqual(s["event_rate"], 0.0)
        self.assertIsNone(s["frames_per_event"])
        self.assertEqual(s["full_cloud_calls"], 150)
        self.assertEqual(s["gate_event_packages"], 0)
        self.assertEqual(s["frame_saving_rate"], 1.0)
        self.assertEqual(s["gate_elapsed_s"], 30.0)
        self.assertEqual(s["est_interval_s"], 0.2)
        self.assertFalse(s["upload_url_configured"])
        self.assertEqual(s["last"], {"trigger": False, "score": 0.1})

    def test_window_with_events_reports_frames_per_event_and_savings(self):
        before = make_stats(frames=0, passed=0, blocked=0, elapsed=0.0)
        after = make_stats(frames=50, passed=2, blocked=48, triggered=1, uploads=1,
                           elapsed=10.0, model=30, upload_url=True, threshold=0.65)
        s = gate_eval.summarize(before, after, wall_s=10.0)
        self.assertEqual(s["frames_per_event"], 50.0)
        self.assertEqual(s["event_rate"], 0.02)
        self.assertEqual(s["frame_saving_rate"], 0.98)
        self.assertEqual(s["threshold"], 0.65)
        self.assertTrue(s["upload_url_configured"])
        self.assertEqual(s["est_interval_s"], 0.2)

    def test_window_falls_back_to_wall_s_for_interval(self):
        before = make_stats(frames=10, passed=0, blocked=10, elapsed=5.0)
        after = make_stats(frames=20, passed=0, blocked=20, elapsed=5.0)
        s = gate_eval.summarize(before, after, wall_s=4.0)
        self.assertEqual(s["est_interval_s"], 0.4)

    def test_rejects_disabled_or_malformed_stats(self):
        good = make_stats(frames=5, passed=0, blocked=5, elapsed=1.0)
        bad = dict(good, enabled=False)
        with self.assertRaises(gate_eval.GateStatsError):
            gate_eval.summarize(bad, good)
        missing = dict(good)
        missing.pop("enabled")
        with self.assertRaises(gate_eval.GateStatsError):
            gate_eval.summarize(good, missing)
        with self.assertRaises(gate_eval.GateStatsError):
            gate_eval.summarize(good, dict(good, route_hits="oops"))
        with self.assertRaises(gate_eval.GateStatsError):
            gate_eval.summarize(good, dict(good, frames_checked="many"))

    def test_rejects_counter_reset(self):
        before = make_stats(frames=100, passed=2, blocked=98, elapsed=20.0)
        after = make_stats(frames=5, passed=0, blocked=5, elapsed=1.0)
        with self.assertRaises(gate_eval.GateStatsError):
            gate_eval.summarize(before, after, wall_s=5.0)
        after_route = make_stats(frames=120, passed=2, blocked=118, elapsed=24.0, model=1)
        with self.assertRaises(gate_eval.GateStatsError):
            gate_eval.summarize(
                make_stats(frames=100, passed=2, blocked=98, elapsed=20.0, model=5),
                after_route, wall_s=4.0)

    def test_format_summary_warns_when_not_uploading(self):
        report = {
            "endpoint": "http://board:8080", "mode": "window",
            "summary": gate_eval.summarize(
                make_stats(frames=0, passed=0, blocked=0, elapsed=0.0),
                make_stats(frames=150, passed=0, blocked=150, elapsed=30.0, model=100),
                wall_s=30.0),
        }
        text = gate_eval.format_summary(report)
        self.assertIn("窗口 30.0s", text)
        self.assertIn("检查帧数：150", text)
        self.assertIn("0.20 s/帧", text)
        self.assertIn("若每帧都上云：150 次视觉调用；门控实际：0 个事件包；帧→事件包节省 100.0%", text)
        self.assertIn("upload_url 未配置", text)
        self.assertNotIn("误报计数", text)

        report2 = {
            "endpoint": "http://board:8080", "mode": "cumulative",
            "summary": gate_eval.summarize(
                make_stats(frames=0, passed=0, blocked=0, elapsed=0.0),
                make_stats(frames=50, passed=2, blocked=48, triggered=1, uploads=1,
                           elapsed=10.0, false_alarms=2, upload_url=True, threshold=0.7),
                wall_s=0.0),
        }
        text2 = gate_eval.format_summary(report2)
        self.assertIn("累计快照", text2)
        self.assertIn("平均 50.0 帧/事件包", text2)
        self.assertIn("误报计数", text2)
        self.assertNotIn("upload_url 未配置", text2)


class GateCollectTest(unittest.TestCase):
    def test_window_collect_uses_two_snapshots_and_clock(self):
        before = make_stats(frames=100, passed=1, blocked=99, elapsed=20.0, model=50)
        after = make_stats(frames=140, passed=2, blocked=138, elapsed=28.0, model=70)
        responses = [before, after]
        calls = []

        def fetch(endpoint):
            calls.append(endpoint)
            return responses.pop(0)

        now = {"t": 0.0}

        def sleep(dt):
            now["t"] += dt

        report = gate_eval.collect("http://board:8080/", seconds=2.0, interval=0.75,
                                   fetch=fetch, sleep=sleep, clock=lambda: now["t"])
        self.assertEqual(calls, ["http://board:8080/", "http://board:8080/"])
        self.assertEqual(now["t"], 2.0)
        self.assertEqual(report["endpoint"], "http://board:8080")
        self.assertEqual(report["mode"], "window")
        self.assertEqual(report["summary"]["frames_checked"], 40)
        self.assertEqual(report["summary"]["passed"], 1)
        self.assertEqual(report["summary"]["window_wall_s"], 2.0)
        self.assertEqual(report["before"]["frames_checked"], 100)
        self.assertEqual(report["after"]["frames_checked"], 140)
        self.assertIn("全量上云口径", report["note"])

    def test_cumulative_collect_uses_zero_baseline(self):
        stats = make_stats(frames=400, passed=3, blocked=397, triggered=2, uploads=2,
                           elapsed=80.0, model=300, upload_url=True)
        calls = []

        def fetch(endpoint):
            calls.append(endpoint)
            return stats

        report = gate_eval.collect("http://board:8080", seconds=0, fetch=fetch)
        self.assertEqual(calls, ["http://board:8080"])
        self.assertEqual(report["mode"], "cumulative")
        self.assertEqual(report["summary"]["frames_checked"], 400)
        self.assertEqual(report["summary"]["uploads"], 2)
        self.assertEqual(report["summary"]["full_cloud_calls"], 400)
        self.assertEqual(report["summary"]["gate_event_packages"], 2)
        self.assertEqual(report["summary"]["frames_per_event"], 200.0)
        self.assertEqual(report["summary"]["window_wall_s"], 0.0)
        self.assertEqual(report["before"]["frames_checked"], 0)

    def test_collect_rejects_disabled_or_stopped_gate(self):
        disabled = make_stats(enabled=False)
        with self.assertRaises(gate_eval.GateStatsError):
            gate_eval.collect("http://x", seconds=0, fetch=lambda ep: disabled)
        stopped = make_stats(enabled=True, running=False, frames=10, blocked=10, elapsed=2.0)
        with self.assertRaises(gate_eval.GateStatsError):
            gate_eval.collect("http://x", seconds=1, fetch=lambda ep: stopped,
                              sleep=lambda dt: None)
        # 累计快照在 running=false 时仍可读
        report = gate_eval.collect("http://x", seconds=0, fetch=lambda ep: stopped)
        self.assertEqual(report["summary"]["frames_checked"], 10)

    def test_fetch_stats_url_and_error(self):
        called = {}

        def opener(url, timeout):
            called["url"] = url
            called["timeout"] = timeout
            return {"ok": True, "enabled": True}

        out = gate_eval.fetch_stats("http://board:8080/", timeout=2.5, opener=opener)
        self.assertEqual(out["ok"], True)
        self.assertEqual(called, {"url": "http://board:8080/gate/stats", "timeout": 2.5})

        def bad_opener(url, timeout):
            raise OSError("connection refused")

        with self.assertRaises(gate_eval.GateStatsError):
            gate_eval.fetch_stats("http://board:8080", opener=bad_opener)

        def fail_opener(url, timeout):
            return {"ok": False, "error": "boom"}

        with self.assertRaises(gate_eval.GateStatsError):
            gate_eval.fetch_stats("http://board:8080", opener=fail_opener)


class GateCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_cli_writes_report_and_returns_zero(self):
        report = {
            "endpoint": "http://board:8080", "mode": "window",
            "summary": gate_eval.summarize(
                make_stats(frames=0, passed=0, blocked=0, elapsed=0.0),
                make_stats(frames=100, passed=1, blocked=99, elapsed=20.0, model=40),
                wall_s=20.0),
        }
        out = self.tmp / "gate.json"
        with mock.patch.object(gate_eval, "collect", return_value=report), \
                mock.patch("sys.stdout", new=mock.MagicMock()):
            code = gate_eval.main(["--endpoint", "http://board:8080",
                                   "--report", str(out), "--seconds", "0"])
        self.assertEqual(code, 0)
        self.assertTrue(out.is_file())
        saved = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(saved["summary"]["frames_checked"], 100)
        self.assertEqual(saved["summary"]["frame_saving_rate"], 1.0)

    def test_cli_reports_error_as_exit_code_two(self):
        with mock.patch.object(gate_eval, "collect",
                               side_effect=gate_eval.GateStatsError("门控未启动")), \
                mock.patch("sys.stderr", new=mock.MagicMock()) as err:
            code = gate_eval.main(["--endpoint", "http://board:8080"])
        self.assertEqual(code, 2)
        self.assertTrue(any("门控采样失败" in str(call) for call in err.write.call_args_list))


if __name__ == "__main__":
    unittest.main()
