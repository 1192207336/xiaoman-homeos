"""端侧事件包上传失败后的待传队列与自动补传测试。"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from firmware.hal import StubHAL  # noqa: E402
from firmware.main import _read_pending, _write_pending  # noqa: E402
from firmware.main import run as edge_run  # noqa: E402


class MotionHAL(StubHAL):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.calls = 0
        self.sound = True

    def small_gray(self, w=32, h=24):
        self.calls += 1
        if self.calls <= 2:
            level = 100
        else:
            level = 220 if self.calls % 2 else 240
        return bytes([level] * (w * h)), None


class SpoolRetryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.spool = self.tmp / "spool"
        self.events = self.spool / "events.jsonl"
        self.pending = self.spool / "pending.jsonl"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_failed_upload_queued_then_retried_successfully(self):
        calls = []
        logs = []

        def fake_post(url, package, token=""):
            calls.append((url, package))
            if len(calls) == 1:
                raise urllib.error.URLError("connection refused")
            return b'{"ok":true}'

        hal = MotionHAL(self.tmp / "frames", "http://127.0.0.1:9")
        cfg = {"spool_dir": str(self.spool), "interval_s": 0.01, "burst": 1,
               "upload_url": "http://agent.test/ingest", "upload_retry_s": 0.02}
        state = {}
        with mock.patch("firmware.main._post", side_effect=fake_post):
            stats = edge_run(hal, cfg, seconds=0.6, log=logs.append,
                             stats_sink=state)

        self.assertGreaterEqual(stats["triggered"], 1)
        self.assertEqual(len(self.events.read_text(encoding="utf-8").splitlines()), 1)
        self.assertFalse(self.pending.exists())
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][1], calls[1][1])
        self.assertEqual(calls[0][0], "http://agent.test/ingest")
        self.assertEqual(state["upload_failed"], 1)
        self.assertEqual(state["upload_ok"], 1)
        self.assertEqual(state["upload_retried"], 1)
        self.assertEqual(state["pending_uploads"], 0)
        self.assertTrue(state["upload_url_configured"])
        text = "\n".join(logs)
        self.assertIn("上传失败", text)
        self.assertIn("补传成功：1 个事件包已送达，剩余待传 0 个", text)

    def test_repeated_failure_keeps_pending(self):
        calls = []
        logs = []

        def always_fail(url, package, token=""):
            calls.append(package)
            raise urllib.error.URLError("network down")

        hal = MotionHAL(self.tmp / "frames", "http://127.0.0.1:9")
        cfg = {"spool_dir": str(self.spool), "interval_s": 0.01, "burst": 1,
               "upload_url": "http://agent.test/ingest", "upload_retry_s": 0.02}
        state = {}
        with mock.patch("firmware.main._post", side_effect=always_fail):
            stats = edge_run(hal, cfg, seconds=0.4, log=logs.append,
                             stats_sink=state)

        self.assertGreaterEqual(stats["triggered"], 1)
        self.assertGreaterEqual(len(calls), 2)
        self.assertTrue(all(pkg == calls[0] for pkg in calls))
        self.assertTrue(self.pending.exists())
        retained = self.pending.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(retained), 1)
        pkg = json.loads(retained[0])
        self.assertEqual(pkg, calls[0])
        self.assertEqual(state["upload_ok"], 0)
        self.assertEqual(state["upload_retried"], 0)
        self.assertEqual(state["pending_uploads"], 1)
        self.assertGreaterEqual(state["upload_failed"], 2)
        self.assertIn("补传失败（仍有 1 个事件包待传）", "\n".join(logs))

    def test_restart_replays_pending_without_respool(self):
        old = {"ts": "t-old", "preset": "home",
               "gate": {"trigger": True, "reasons": ["motion", "sound"]},
               "frames": []}
        self.spool.mkdir(parents=True, exist_ok=True)
        _write_pending(str(self.pending), [old])
        self.events.write_text(json.dumps(old, ensure_ascii=False) + "\n",
                               encoding="utf-8")

        posted = []
        logs = []

        def ok_post(url, package, token=""):
            posted.append(package)
            return b"ok"

        hal = StubHAL(self.tmp / "frames", "http://127.0.0.1:9")
        cfg = {"spool_dir": str(self.spool), "interval_s": 0.01, "burst": 2,
               "upload_url": "http://agent.test/ingest", "upload_retry_s": 0}
        state = {}
        with mock.patch("firmware.main._post", side_effect=ok_post):
            stats = edge_run(hal, cfg, seconds=0.05, log=logs.append,
                             stats_sink=state)

        self.assertEqual(stats["triggered"], 0)
        self.assertEqual(posted, [old])
        self.assertFalse(self.pending.exists())
        self.assertEqual(len(self.events.read_text(encoding="utf-8").splitlines()), 1)
        self.assertEqual(state["upload_ok"], 1)
        self.assertEqual(state["upload_retried"], 1)
        self.assertEqual(state["pending_uploads"], 0)
        self.assertIn("补传成功：1 个事件包已送达，剩余待传 0 个", "\n".join(logs))

    def test_no_upload_url_never_creates_pending(self):
        hal = MotionHAL(self.tmp / "frames", "http://127.0.0.1:9")
        cfg = {"spool_dir": str(self.spool), "interval_s": 0.01, "burst": 1,
               "upload_retry_s": 0}
        state = {}
        with mock.patch("firmware.main._post") as post:
            stats = edge_run(hal, cfg, seconds=0.3, log=lambda _m: None,
                             stats_sink=state)
        self.assertGreaterEqual(stats["triggered"], 1)
        post.assert_not_called()
        self.assertFalse(self.pending.exists())
        self.assertTrue(self.events.exists())
        self.assertEqual(state["pending_uploads"], 0)
        self.assertFalse(state["upload_url_configured"])
        self.assertEqual(state["upload_ok"], 0)
        self.assertEqual(state["upload_failed"], 0)

    def test_corrupt_pending_line_skipped_and_fifo_partial_delivery(self):
        self.spool.mkdir(parents=True, exist_ok=True)
        first = {"ts": "t1", "preset": "home", "gate": {}, "frames": []}
        second = {"ts": "t2", "preset": "home", "gate": {}, "frames": []}
        self.pending.write_text(
            "not-json-line\n"
            + json.dumps(first, ensure_ascii=False) + "\n"
            + "[1, 2, 3]\n"
            + json.dumps(second, ensure_ascii=False) + "\n",
            encoding="utf-8")
        logs = []
        parsed = _read_pending(str(self.pending), logs.append)
        self.assertEqual(parsed, [first, second])
        self.assertIn("跳过损坏的待传事件包", "\n".join(logs))
        # 坏行被跳过后，合法事件包仍按原顺序补传：首包成功、次包失败则只保留次包。
        _write_pending(str(self.pending), parsed)

        attempts = []

        def post_second_fails(url, package, token=""):
            attempts.append(package)
            if package["ts"] == "t2":
                raise urllib.error.URLError("still down")
            return b"ok"

        hal = StubHAL(self.tmp / "frames", "http://127.0.0.1:9")
        cfg = {"spool_dir": str(self.spool), "interval_s": 0.01, "burst": 1,
               "upload_url": "http://agent.test/ingest", "upload_retry_s": 0}
        state = {}
        with mock.patch("firmware.main._post", side_effect=post_second_fails):
            edge_run(hal, cfg, seconds=0.05, log=lambda _m: None,
                     stats_sink=state)

        self.assertEqual(attempts[0], first)
        delivered = [p for p in attempts if p["ts"] == "t1"]
        self.assertEqual(len(delivered), 1)
        self.assertTrue(all(p["ts"] == "t2" for p in attempts[1:]))
        remaining = self.pending.read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(line) for line in remaining], [second])
        self.assertEqual(state["pending_uploads"], 1)
        self.assertEqual(state["upload_ok"], 1)
        self.assertEqual(state["upload_retried"], 1)
        self.assertGreaterEqual(state["upload_failed"], 1)


if __name__ == "__main__":
    unittest.main()
