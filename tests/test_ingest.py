"""端侧事件包接收端测试：包校验、复核分级、降级，以及端侧 → Agent 的真实 HTTP 回路。

运行：python -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.config import Config  # noqa: E402
from agent.ingest import Ingest, IngestError, fetch_frames, serve, validate_package  # noqa: E402
from agent.memory import EventStore  # noqa: E402
from agent.tools.builtin import build_registry  # noqa: E402
from agent.tools.registry import ToolError  # noqa: E402
from firmware.hal import StubHAL  # noqa: E402
from firmware.harness_server import Harness  # noqa: E402
from firmware.main import run as edge_run  # noqa: E402


class FakeCloud:
    """云端理解替身：按预设结论返回，不读像素；error 用来模拟端点不可用。"""

    def __init__(self, obs=None, error=None):
        self.obs = obs or {}
        self.error = error
        self.calls = []

    def vision_judge(self, question, frames, evidence=True):
        self.calls.append({"question": question, "frames": [f["id"] for f in frames]})
        if self.error:
            raise self.error
        out = dict(self.obs)
        out.setdefault("question", question)
        out.setdefault("frame_ids", [f["id"] for f in frames])
        out.setdefault("room", frames[0].get("preset", "") if frames else "")
        return out

    def ocr_extract(self, frame, fields):
        raise ToolError("本测试不涉及 OCR")


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class _FrameServer:
    """本地板端帧服务替身：记录请求路径与 Authorization，返回最小 JPEG 字节。"""

    def __init__(self):
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                outer.requests.append((self.path, self.headers.get("Authorization")))
                if self.path.startswith("/frames/"):
                    body = b"\xff\xd8\xff\xd9JPEG"
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, *args):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_port
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def _package(frames, preset="door", gate=None):
    return {"ts": "2026-12-13T19:00:00", "preset": preset,
            "gate": gate or {"trigger": True, "score": 0.82, "votes": 2,
                             "reasons": ["motion", "model"]},
            "frames": frames}


class PackageValidationTest(unittest.TestCase):
    def test_rejects_malformed_packages(self):
        bad = [
            [],
            {"frames": []},
            {"frames": "x"},
            {"frames": [{"id": "a"}]},
            {"frames": [{"path": "http://x/a.jpg"}]},
            {"frames": [{"id": "a", "path": "http://x/a.jpg"}] * 6},
            {"frames": [{"id": "a", "path": "http://x/a.jpg"}], "gate": "hit"},
            {"frames": [{"id": "a", "path": "http://x/a.jpg"}], "preset": "p" * 30},
        ]
        for raw in bad:
            with self.assertRaises(IngestError, msg=repr(raw)):
                validate_package(raw)

    def test_keeps_gate_and_frames(self):
        pkg = validate_package(_package([{"id": "a", "path": "http://x/a.jpg", "preset": "door"}]))
        self.assertEqual(pkg["preset"], "door")
        self.assertEqual(pkg["gate"]["reasons"], ["motion", "model"])
        self.assertEqual(pkg["frames"][0]["id"], "a")


class IngestTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = Config()
        self.cfg.data_dir = self.tmp / "agent"
        self.cfg.ensure_dirs()
        self.memory = EventStore(self.cfg.db_path)
        self.registry = build_registry()
        self.frames = []
        for i in range(2):
            path = self.cfg.frames_dir / ("edge-%d.jpg" % i)
            path.write_bytes(b"\xff\xd8\xff\xd9" + bytes([i]) * 16)
            self.frames.append({"id": "edge-%d" % i, "path": str(path), "preset": "door"})

    def tearDown(self):
        self.memory.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _ingest(self, cloud, frames=None):
        return Ingest(self.cfg, self.registry, self.memory, backend=None, cloud=cloud,
                      now_fn=lambda: datetime(2026, 12, 13, 19, 0))

    def _notifications(self):
        path = self.cfg.notify_log
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def _records(self):
        path = self.cfg.data_dir / "ingest.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def test_abnormal_judgement_alerts_and_records_event(self):
        cloud = FakeCloud({"conclusion": "门口有一名陌生人", "abnormal": True, "confidence": 0.91,
                           "entity": "陌生人", "kind": "person",
                           "evidence": [{"frame_id": "edge-1", "bbox": [0.3, 0.2, 0.2, 0.6],
                                         "label": "PERSON", "verified": True}]})
        result = self._ingest(cloud).handle(_package(self.frames))

        self.assertEqual(result["status"], "alert")
        self.assertEqual(result["conclusion"], "门口有一名陌生人")
        self.assertEqual(cloud.calls[0]["frames"], ["edge-0", "edge-1"])
        self.assertIn("门口", cloud.calls[0]["question"])

        notes = self._notifications()
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["level"], "urgent")
        self.assertEqual(notes[0]["evidence"], ["edge-0", "edge-1"])

        cards = self.memory.all(10)
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0].room, "door")
        self.assertEqual(cards[0].entity, "陌生人")
        self.assertEqual(cards[0].bbox, [0.3, 0.2, 0.2, 0.6])
        self.assertTrue(Path(cards[0].frame_path).exists())

        record = self._records()[0]
        self.assertEqual(record["status"], "alert")
        self.assertEqual(record["gate"]["votes"], 2)
        self.assertEqual(record["frames"], ["edge-0", "edge-1"])

    def test_inconclusive_asks_human_instead_of_guessing(self):
        cloud = FakeCloud({"conclusion": "门口光线太暗，看不清", "abnormal": False,
                           "inconclusive": True, "confidence": 0.2, "evidence": []})
        result = self._ingest(cloud).handle(_package(self.frames))

        self.assertEqual(result["status"], "unverified")
        self.assertEqual(self._notifications()[0]["level"], "human_confirm")
        self.assertEqual(self.memory.all(10)[0].kind, "unverified")

    def test_normal_judgement_is_info_only(self):
        cloud = FakeCloud({"conclusion": "门口无异常", "abnormal": False, "inconclusive": False,
                           "confidence": 0.88, "evidence": []})
        result = self._ingest(cloud).handle(_package(self.frames))

        self.assertEqual(result["status"], "normal")
        self.assertEqual(self._notifications()[0]["level"], "info")

    def test_alert_records_speak_muted_when_board_is_silent(self):
        class SilentBackend:
            def speaker_speak(self, text):
                return {"ok": True, "muted": True}

        cloud = FakeCloud({"conclusion": "门口有一名陌生人", "abnormal": True, "confidence": 0.9,
                           "entity": "陌生人"})
        ingest = Ingest(self.cfg, self.registry, self.memory, backend=SilentBackend(),
                        cloud=cloud, now_fn=lambda: datetime(2026, 12, 13, 19, 0))
        result = ingest.handle(_package(self.frames))
        self.assertEqual(result["status"], "alert")
        rec = self._records()[-1]
        self.assertTrue(rec["speak_muted"])
        self.assertNotIn("speak_error", rec)

    def test_cloud_failure_degrades_to_human_confirm(self):
        cloud = FakeCloud(error=ToolError("视觉模型调用失败: 连接被拒绝"))
        result = self._ingest(cloud).handle(_package(self.frames))

        self.assertEqual(result["status"], "degraded")
        self.assertIn("视觉模型调用失败", result["reason"])
        self.assertEqual(self._notifications()[0]["level"], "human_confirm")
        self.assertEqual(self.memory.all(10), [])  # 没结论就不入库

    def test_missing_cloud_does_not_fabricate(self):
        """设备后端下云端理解为空（cloud=None）时不能冒充结论。"""
        result = self._ingest(None).handle(_package(self.frames))
        self.assertEqual(result["status"], "degraded")
        self.assertEqual(self._notifications()[0]["level"], "human_confirm")

    def test_frame_outside_data_dir_is_refused(self):
        outside = self.tmp / "secret.jpg"
        outside.write_bytes(b"\xff\xd8\xff\xd9")
        result = self._ingest(FakeCloud({"conclusion": "x"})).handle(
            _package([{"id": "s", "path": str(outside), "preset": "door"}]))
        self.assertEqual(result["status"], "degraded")
        self.assertIn("数据目录", result["reason"])

    def test_fetch_frames_rewrites_stale_url_with_token(self):
        srv = _FrameServer()
        self.addCleanup(srv.close)
        out = fetch_frames(
            [{"id": "stale.jpg", "path": "http://192.0.2.10:8080/frames/old.jpg?x=1"}],
            self.cfg.frames_dir, self.cfg.data_dir, token="board-token", endpoint=srv.url)
        self.assertEqual(srv.requests, [("/frames/old.jpg?x=1", "Bearer board-token")])
        self.assertTrue(Path(out[0]["path"]).exists())
        self.assertEqual(Path(out[0]["path"]).read_bytes(), b"\xff\xd8\xff\xd9JPEG")

    def test_ingest_rewrites_stale_frame_url_via_device_endpoint(self):
        srv = _FrameServer()
        self.addCleanup(srv.close)
        self.cfg.device.endpoint = srv.url
        result = self._ingest(FakeCloud({"conclusion": "画面无异常", "abnormal": False,
                                         "confidence": 0.9})).handle(
            _package([{"id": "stale", "path": "http://192.0.2.10:8080/frames/old.jpg",
                       "preset": "door"}]))
        self.assertEqual(result["status"], "normal")
        self.assertEqual(srv.requests, [("/frames/old.jpg", None)])
        self.assertTrue((self.cfg.frames_dir / "stale.jpg").exists())

    def test_unreachable_frame_url_degrades(self):
        result = self._ingest(FakeCloud({"conclusion": "x"})).handle(
            _package([{"id": "f", "path": "http://127.0.0.1:9/frames/f.jpg", "preset": "door"}]))
        self.assertEqual(result["status"], "degraded")
        self.assertIn("下载失败", result["reason"])


class IngestHttpTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = Config()
        self.cfg.data_dir = self.tmp / "agent"
        self.cfg.ensure_dirs()
        self.memory = EventStore(self.cfg.db_path)
        frame = self.cfg.frames_dir / "edge-0.jpg"
        frame.write_bytes(b"\xff\xd8\xff\xd9")
        self.frame = {"id": "edge-0", "path": str(frame), "preset": "door"}
        cloud = FakeCloud({"conclusion": "门口无异常", "abnormal": False, "confidence": 0.9})
        self.ingest = Ingest(self.cfg, build_registry(), self.memory, cloud=cloud)
        self.server = serve(self.ingest, "127.0.0.1", 0, token="agent-secret")
        self.url = "http://127.0.0.1:%d" % self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.memory.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _post(self, path, payload, token="agent-secret", raw=None):
        data = raw if raw is not None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        req = urllib.request.Request(self.url + path, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def test_health(self):
        with urllib.request.urlopen(self.url + "/health", timeout=5) as resp:
            self.assertTrue(json.loads(resp.read().decode("utf-8"))["ok"])

    def test_token_is_enforced(self):
        status, body = self._post("/ingest", _package([self.frame]), token="")
        self.assertEqual(status, 401)
        self.assertFalse(body["ok"])
        self.assertEqual(self.memory.all(10), [])

    def test_bad_json_and_unknown_route(self):
        self.assertEqual(self._post("/ingest", None, raw=b"not json")[0], 400)
        self.assertEqual(self._post("/ingest", {"frames": []})[0], 400)
        self.assertEqual(self._post("/tool/lock/open", {})[0], 404)

    def test_oversized_body_is_refused(self):
        status, _ = self._post("/ingest", None, raw=b"x" * (600 * 1024))
        self.assertEqual(status, 413)

    def test_accepted_package_is_logged(self):
        status, body = self._post("/ingest", _package([self.frame]))
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "normal")
        self.assertEqual(len(self.memory.all(10)), 1)
        self.assertTrue((self.cfg.data_dir / "ingest.jsonl").exists())


class EdgeToAgentTest(unittest.TestCase):
    """端侧门控触发 → POST 事件包 → Agent 拉帧复核 → 推送并入库。"""

    def test_full_loop_over_http(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            board_port = _free_port()
            board_url = "http://127.0.0.1:%d" % board_port

            class MotionHAL(StubHAL):
                def __init__(self, *args, **kwargs):
                    super().__init__(*args, **kwargs)
                    self.calls = 0
                    self.sound = True  # 运动 + 声音两路命中才触发

                def small_gray(self, w=32, h=24):
                    self.calls += 1
                    level = 100 if self.calls <= 2 else (220 if self.calls % 2 else 240)
                    return bytes([level] * (w * h)), None

            hal = MotionHAL(tmp / "board-frames", board_url)
            harness = Harness(hal, token="board-secret", host="127.0.0.1", port=board_port)
            threading.Thread(target=harness.serve_forever, daemon=True).start()

            cfg = Config()
            cfg.data_dir = tmp / "agent"
            cfg.ensure_dirs()
            memory = EventStore(cfg.db_path)
            cloud = FakeCloud({"conclusion": "门口有一名陌生人", "abnormal": True,
                               "confidence": 0.9, "entity": "陌生人",
                               "evidence": [{"frame_id": "", "bbox": [0.3, 0.2, 0.2, 0.6],
                                             "label": "PERSON", "verified": None}]})
            ingest = Ingest(cfg, build_registry(), memory, cloud=cloud,
                            now_fn=lambda: datetime(2026, 12, 13, 19, 0),
                            device_token="board-secret")
            server = serve(ingest, "127.0.0.1", 0, token="agent-secret")
            ingest_url = "http://127.0.0.1:%d/ingest" % server.server_port
            threading.Thread(target=server.serve_forever, daemon=True).start()

            try:
                stats = edge_run(hal, {"spool_dir": str(tmp / "spool"), "interval_s": 0.01,
                                       "burst": 2, "upload_url": ingest_url,
                                       "token": "agent-secret"},
                                 seconds=0.4, log=lambda _msg: None)
                self.assertGreaterEqual(stats["triggered"], 1)

                deadline = time.time() + 5
                while time.time() < deadline and not (cfg.data_dir / "ingest.jsonl").exists():
                    time.sleep(0.05)
                records = [json.loads(line) for line in
                           (cfg.data_dir / "ingest.jsonl").read_text(encoding="utf-8").splitlines()]
                self.assertGreaterEqual(len(records), 1)
                self.assertEqual(records[0]["status"], "alert")

                cards = memory.all(10)
                self.assertEqual(len(cards), 1)
                self.assertEqual(cards[0].entity, "陌生人")
                self.assertTrue(Path(cards[0].frame_path).exists())
                self.assertFalse(cards[0].frame_path.startswith("http"))

                notes = [json.loads(line) for line in
                         cfg.notify_log.read_text(encoding="utf-8").splitlines()]
                self.assertEqual(notes[0]["level"], "urgent")
                # 帧是 Agent 用板端 token 拉的，入站用的是另一个 token
                self.assertEqual(len(cloud.calls[0]["frames"]), 2)
            finally:
                server.shutdown()
                server.server_close()
                memory.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
