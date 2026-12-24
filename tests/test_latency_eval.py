"""实板/云端分段耗时实测工具测试。"""
from __future__ import annotations

import io
import json
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent import latency_eval  # noqa: E402


class FakeCfg:
    def __init__(self, data_dir, backend="device", llm_backend="openai_compat"):
        self.device = SimpleNamespace(backend=backend, endpoint="http://board:8080",
                                      token="t", timeout=10.0)
        self.llm = SimpleNamespace(backend=llm_backend, vision_model="MiniCPM-V-4.7-1B",
                                   model="MiniCPM5-15B-A2.5B")
        self.safety = SimpleNamespace(quiet_hours="23:00-07:00", max_steps=8,
                                      daily_call_budget=200)
        self.data_dir = Path(data_dir)

    @property
    def frames_dir(self):
        return self.data_dir / "frames"

    @property
    def notify_log(self):
        return self.data_dir / "notifications.jsonl"


def make_cfg(backend="device", llm_backend="openai_compat", data_dir=None):
    return FakeCfg(data_dir or tempfile.gettempdir(), backend, llm_backend)


class FakeRegistry:
    def __init__(self, vision_result=None, frames=None):
        self.calls = []
        self.vision_result = vision_result
        self.frames = frames if frames is not None else [{"id": "f0", "path": "f0.jpg"}]

    def call(self, name, args, ctx):
        self.calls.append((name, args))
        if name == "camera.capture":
            frames = self.frames
            for f in frames:
                ctx.frames[f["id"]] = f
            ctx.last_frames = [f["id"] for f in frames]
            return {"frames": frames, "preset": args.get("preset"), "burst": len(frames)}
        if name == "notify.push":
            return {"pushed": True, "id": "n1", "level": args.get("level"), "ts": "t"}
        if name == "vision.judge":
            return self.vision_result or {
                "conclusion": "画面无异常",
                "abnormal": False,
                "inconclusive": False,
                "confidence": 0.9,
                "evidence": [{"frame_id": ctx.last_frames[0], "bbox": [0.1, 0.2, 0.3, 0.4]}],
                "backend": "llm",
            }
        raise AssertionError("unexpected tool: %s" % name)


class FakeRuntime:
    def __init__(self, registry):
        self.registry = registry
        self.backend = object()
        self.cloud = object()
        self.closed = False

    def close(self):
        self.closed = True


class FakeClock:
    def __init__(self, values):
        self.values = iter(values)

    def __call__(self):
        return next(self.values)


class LatencyEvalTest(unittest.TestCase):
    def test_summarize_samples(self):
        self.assertEqual(latency_eval.summarize([]),
                         {"n": 0, "mean_s": None, "min_s": None, "max_s": None,
                          "samples_s": []})
        s = latency_eval.summarize([0.2, 0.3, 0.4])
        self.assertEqual(s["n"], 3)
        self.assertEqual(s["mean_s"], 0.3)
        self.assertEqual(s["min_s"], 0.2)
        self.assertEqual(s["max_s"], 0.4)
        self.assertEqual(s["samples_s"], [0.2, 0.3, 0.4])

    def test_collect_measures_stages_and_vision_info(self):
        vision_result = {
            "conclusion": "桌面左下角疑似有充电线",
            "abnormal": False,
            "inconclusive": False,
            "confidence": 0.72,
            "evidence": [
                {"frame_id": "f0", "bbox": [0.1, 0.2, 0.3, 0.4]},
                {"frame_id": "f0", "bbox": [0.5, 0.6]},
                {"frame_id": "f0", "bbox": []},
            ],
            "recheck": {"triggered": True, "hit": True, "region": "左下"},
            "backend": "llm",
        }
        registry = FakeRegistry(vision_result=vision_result)
        rt = FakeRuntime(registry)
        gate_calls = []

        def fake_gate(endpoint, seconds, timeout):
            gate_calls.append((endpoint, seconds, timeout))
            return {"window_s": seconds, "gate_elapsed_s": 5.0, "frames_checked": 25,
                    "checks_per_s": 5.0, "passed": 1, "blocked": 24,
                    "triggered": 0, "uploads": 0, "route_hits": {},
                    "upload_url_configured": False, "last": {}}

        clock = FakeClock([0.0, 0.2, 0.5, 0.8, 1.0, 1.5, 2.0, 2.4, 3.0, 7.0])
        report = latency_eval.collect(
            make_cfg(), "http://board:8080/", capture_repeats=2, vision_repeats=1,
            enable_vision=True, gate_seconds=5.0, health_repeats=2, timeout=7.0,
            runtime_factory=lambda cfg: rt,
            health_fn=lambda ep, to: {"ok": True, "hal": "FakeHAL", "preset": "home"},
            gate_fn=fake_gate, clock=clock)

        self.assertTrue(rt.closed)
        self.assertEqual(report["endpoint"], "http://board:8080")
        self.assertEqual(report["health"]["hal"], "FakeHAL")
        self.assertEqual(report["health"]["latency"]["samples_s"], [0.2, 0.3])
        self.assertEqual(report["health"]["latency"]["mean_s"], 0.25)
        self.assertEqual(report["capture"]["latency"]["samples_s"], [0.5, 0.4])
        self.assertEqual(report["capture"]["latency"]["mean_s"], 0.45)
        self.assertEqual(report["capture"]["frames"], 1)
        self.assertEqual(gate_calls, [("http://board:8080", 5.0, 7.0)])
        self.assertEqual(report["gate"]["checks_per_s"], 5.0)
        vis = report["vision"]
        self.assertEqual(vis["latency"]["mean_s"], 4.0)
        self.assertEqual(vis["model"], "MiniCPM-V-4.7-1B")
        self.assertEqual(vis["bbox_hits"], 1)
        self.assertEqual(vis["recheck_hits"], 1)
        self.assertEqual(vis["recheck_triggered"], 1)
        run = vis["runs"][0]
        self.assertEqual(run["evidence_bbox_count"], 1)
        self.assertEqual(run["conclusion"], "桌面左下角疑似有充电线")
        self.assertEqual(run["recheck"]["region"], "左下")
        self.assertEqual(report["capture_plus_vision_s"], 4.45)
        names = [c[0] for c in registry.calls]
        self.assertEqual(names, ["camera.capture", "camera.capture", "vision.judge"])
        self.assertEqual(registry.calls[-1][1]["question"], latency_eval.QUESTION)

    def test_collect_without_vision_or_gate(self):
        registry = FakeRegistry()
        rt = FakeRuntime(registry)
        clock = FakeClock([0.0, 0.3])
        report = latency_eval.collect(
            make_cfg(llm_backend="scripted"), "http://board:8080",
            capture_repeats=1, enable_vision=False, gate_seconds=0,
            health_repeats=0, runtime_factory=lambda cfg: rt,
            health_fn=lambda ep, to: self.fail("不应请求健康检查"),
            gate_fn=lambda ep, s, to: self.fail("不应采样门控"),
            clock=clock)
        self.assertEqual(report["health"]["latency"]["n"], 0)
        self.assertEqual(report["capture"]["latency"]["mean_s"], 0.3)
        self.assertEqual(report["gate"], {"skipped": True})
        self.assertEqual(report["vision"], {"skipped": True})
        self.assertNotIn("capture_plus_vision_s", report)
        self.assertEqual([c[0] for c in registry.calls], ["camera.capture"])
        self.assertTrue(rt.closed)

    def test_vision_requires_capture_and_real_backend(self):
        rt = FakeRuntime(FakeRegistry())
        with self.assertRaises(latency_eval.LatencyError):
            latency_eval.collect(make_cfg(), "http://board:8080", capture_repeats=0,
                                 enable_vision=True, gate_seconds=0, health_repeats=0,
                                 runtime_factory=lambda cfg: rt)
        with self.assertRaises(latency_eval.LatencyError):
            latency_eval.collect(make_cfg(llm_backend="scripted"), "http://board:8080",
                                 capture_repeats=1, enable_vision=True, gate_seconds=0,
                                 health_repeats=0, runtime_factory=lambda cfg: rt)
        self.assertFalse(rt.closed)

    def test_ingest_stage_runs_receiver_in_temp_dir(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        frame_file = tmp / "capture.jpg"
        frame_file.write_bytes(b"fake-jpeg-bytes")
        registry = FakeRegistry(frames=[{"id": "f0", "path": str(frame_file)}])
        rt = FakeRuntime(registry)
        report = latency_eval.collect(
            make_cfg(data_dir=tmp), "http://board:8080", capture_repeats=1,
            enable_ingest=True, ingest_repeats=1, gate_seconds=0, health_repeats=0,
            runtime_factory=lambda cfg: rt, clock=FakeClock([0.0, 0.3, 1.0, 3.5]))

        self.assertTrue(rt.closed)
        ing = report["ingest"]
        self.assertEqual(ing["latency"]["mean_s"], 2.5)
        self.assertEqual(ing["statuses"], ["normal"])
        run = ing["runs"][0]
        self.assertTrue(run["ok"])
        self.assertEqual(run["status"], "normal")
        self.assertEqual(run["level"], "info")
        self.assertEqual(run["notify_id"], "n1")
        self.assertEqual(run["conclusion"], "画面无异常")
        self.assertEqual(report["capture_plus_ingest_s"], 2.8)
        self.assertNotIn("capture_plus_vision_s", report)
        self.assertEqual(report["vision"], {"skipped": True})
        self.assertFalse((tmp / "ingest.jsonl").exists())
        text = latency_eval.format_summary(report)
        self.assertIn("事件包接收复核 ingest.handle（临时数据目录，不含板端 HTTP 上传）：均值 2.500s（1 次）", text)
        self.assertIn("status=normal level=info notify=n1", text)
        self.assertIn("取帧+事件包接收复核合计（不含规划/屏幕/播报）：2.800s", text)

    def test_ingest_requires_capture_and_real_backend(self):
        rt = FakeRuntime(FakeRegistry())
        with self.assertRaises(latency_eval.LatencyError):
            latency_eval.collect(make_cfg(), "http://board:8080", capture_repeats=0,
                                 enable_ingest=True, gate_seconds=0, health_repeats=0,
                                 runtime_factory=lambda cfg: rt)
        with self.assertRaises(latency_eval.LatencyError):
            latency_eval.collect(make_cfg(llm_backend="scripted"), "http://board:8080",
                                 capture_repeats=1, enable_ingest=True, gate_seconds=0,
                                 health_repeats=0, runtime_factory=lambda cfg: rt)
        self.assertFalse(rt.closed)

    def test_main_rejects_ingest_with_scripted_backend(self):
        cfg = make_cfg(llm_backend="scripted")
        with mock.patch.object(latency_eval.Config, "load", return_value=cfg), \
                mock.patch.object(latency_eval, "collect") as collect, \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            code = latency_eval.main(["--endpoint", "http://board:8080", "--ingest"])
        self.assertEqual(code, 2)
        collect.assert_not_called()
        self.assertIn("llm.backend 应为 openai_compat", err.getvalue())

    def test_empty_capture_frames_raise(self):
        class EmptyRegistry(FakeRegistry):
            def call(self, name, args, ctx):
                return {"frames": []}

        rt = FakeRuntime(EmptyRegistry())
        with self.assertRaises(latency_eval.LatencyError):
            latency_eval.collect(make_cfg(), "http://board:8080", capture_repeats=1,
                                 enable_vision=False, gate_seconds=0, health_repeats=0,
                                 runtime_factory=lambda cfg: rt,
                                 clock=FakeClock([0.0, 0.1]))
        self.assertTrue(rt.closed)

    def test_gate_error_recorded_not_fatal(self):
        rt = FakeRuntime(FakeRegistry())
        report = latency_eval.collect(
            make_cfg(), "http://board:8080", capture_repeats=1, enable_vision=False,
            gate_seconds=5.0, health_repeats=1, runtime_factory=lambda cfg: rt,
            health_fn=lambda ep, to: {"ok": True, "hal": "FakeHAL"},
            gate_fn=lambda ep, s, to: {"error": "门控未启动（启动 harness 时加 --with-gate）"},
            clock=FakeClock([0.0, 0.1, 0.2, 0.3]))
        self.assertEqual(report["gate"]["error"], "门控未启动（启动 harness 时加 --with-gate）")
        text = latency_eval.format_summary(report)
        self.assertIn("端侧门控采样：跳过（门控未启动", text)

    def test_format_summary_full_report(self):
        registry = FakeRegistry()
        rt = FakeRuntime(registry)
        report = latency_eval.collect(
            make_cfg(), "http://board:8080", capture_repeats=1, vision_repeats=1,
            enable_vision=True, gate_seconds=0, health_repeats=1,
            runtime_factory=lambda cfg: rt,
            health_fn=lambda ep, to: {"ok": True, "hal": "MaixHAL"},
            clock=FakeClock([0.0, 0.05, 0.1, 0.4, 0.5, 3.5]))
        text = latency_eval.format_summary(report)
        self.assertIn("健康检查 /health：均值 0.050s（1 次，MaixHAL）", text)
        self.assertIn("取帧 camera.capture（含下载到 PC）：均值 0.300s", text)
        self.assertIn("视觉复核 vision.judge（MiniCPM-V-4.7-1B）：均值 3.000s", text)
        self.assertIn("带 bbox 1/1 次", text)
        self.assertIn("取帧+视觉复核合计（不含规划/屏幕/播报）：3.300s", text)

    def test_health_once_parses_json_and_rejects_failure(self):
        class Resp:
            def __init__(self, body):
                self.body = body

            def read(self):
                return self.body

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with mock.patch("urllib.request.urlopen",
                        return_value=Resp(b'{"ok": true, "hal": "MaixHAL"}')):
            info = latency_eval._health_once("http://board:8080/", 3.0)
        self.assertEqual(info["hal"], "MaixHAL")
        with mock.patch("urllib.request.urlopen", return_value=Resp(b'{"ok": false}')):
            with self.assertRaises(latency_eval.LatencyError):
                latency_eval._health_once("http://board:8080", 3.0)
        with mock.patch("urllib.request.urlopen", return_value=Resp(b"not json")):
            with self.assertRaises(latency_eval.LatencyError):
                latency_eval._health_once("http://board:8080", 3.0)

    def test_main_rejects_vision_with_scripted_backend(self):
        cfg = make_cfg(llm_backend="scripted")
        with mock.patch.object(latency_eval.Config, "load", return_value=cfg), \
                mock.patch.object(latency_eval, "collect") as collect, \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            code = latency_eval.main(["--endpoint", "http://board:8080", "--vision"])
        self.assertEqual(code, 2)
        collect.assert_not_called()
        self.assertIn("llm.backend 应为 openai_compat", err.getvalue())

    def test_main_reports_and_writes_file(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        cfg = make_cfg()
        report = {
            "endpoint": "http://board:8080",
            "health": {"latency": latency_eval.summarize([0.05]), "hal": "MaixHAL"},
            "capture": {"latency": latency_eval.summarize([0.3]), "frames": 1},
            "gate": {"skipped": True},
            "vision": {"skipped": True},
            "notes": latency_eval.NOTES,
        }
        out = tmp / "sub" / "report.json"
        with mock.patch.object(latency_eval.Config, "load", return_value=cfg), \
                mock.patch.object(latency_eval, "collect", return_value=report) as collect, \
                redirect_stdout(io.StringIO()) as stdout:
            code = latency_eval.main(["--endpoint", "http://board:8080",
                                      "--report", str(out)])
        self.assertEqual(code, 0)
        self.assertEqual(collect.call_args.args[1], "http://board:8080")
        self.assertTrue(out.exists())
        saved = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(saved["capture"]["latency"]["mean_s"], 0.3)
        text = stdout.getvalue()
        self.assertIn("取帧 camera.capture", text)
        payload = json.loads(text.strip().splitlines()[-1])
        self.assertEqual(payload["capture_mean_s"], 0.3)
        self.assertIsNone(payload["vision_mean_s"])

    def test_main_reports_collect_failure(self):
        cfg = make_cfg()
        with mock.patch.object(latency_eval.Config, "load", return_value=cfg), \
                mock.patch.object(latency_eval, "collect",
                                  side_effect=latency_eval.LatencyError("板端不可达")), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            code = latency_eval.main(["--endpoint", "http://board:8080"])
        self.assertEqual(code, 2)
        self.assertIn("耗时实测失败：板端不可达", err.getvalue())

    def test_main_rejects_sim_backend(self):
        cfg = make_cfg(backend="sim")
        with mock.patch.object(latency_eval.Config, "load", return_value=cfg), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            code = latency_eval.main([])
        self.assertEqual(code, 2)
        self.assertIn("未启用设备后端", err.getvalue())


if __name__ == "__main__":
    unittest.main()
