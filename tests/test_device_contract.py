"""板端契约测试：Agent 的 device 后端 ↔ firmware/harness_server 的 HTTP 协议。

用 StubHAL 起一个真 HTTP 服务（不起真硬件），验证路由、鉴权、帧下载与端侧门控循环。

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
from pathlib import Path
from datetime import datetime

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.config import Config  # noqa: E402
from agent.tools.backends import DeviceBackend  # noqa: E402
from agent.tools.builtin import build_registry  # noqa: E402
from agent.tools.registry import ToolContext, ToolError  # noqa: E402
from firmware.hal import HALNotReady, StubHAL  # noqa: E402
from firmware.harness_server import Harness, start_gate  # noqa: E402
from firmware.main import run as edge_run  # noqa: E402


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _wait_ready(endpoint: str, timeout: float = 5.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(endpoint + "/health", timeout=1) as resp:
                if json.loads(resp.read().decode("utf-8")).get("ok"):
                    return
        except (urllib.error.URLError, OSError, ValueError):
            time.sleep(0.05)
    raise RuntimeError("harness 没有在 %s 秒内就绪" % timeout)


class DeviceContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.port = _free_port()
        cls.endpoint = "http://127.0.0.1:%d" % cls.port
        cls.hal = StubHAL(cls.tmp / "board-frames", cls.endpoint)
        cls.harness = Harness(cls.hal, host="127.0.0.1", port=cls.port)
        cls.thread = threading.Thread(target=cls.harness.serve_forever, daemon=True)
        cls.thread.start()
        _wait_ready(cls.endpoint)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.frames_dir = self.tmp / "agent-frames"
        self.backend = DeviceBackend(self.endpoint, frames_dir=self.frames_dir)
        self.cfg = Config()
        # 固定白天时钟：speaker.speak 在静默时段（默认 23:00-07:00）会被抑制
        self.ctx = ToolContext(backend=self.backend, cloud=None, config=self.cfg,
                               now=lambda: datetime(2026, 12, 14, 12, 0, 0))
        self.registry = build_registry()

    def test_body_tools_roundtrip(self):
        self.assertEqual(self.registry.call("ptz.goto", {"preset": "door"}, self.ctx)["preset"], "door")
        self.assertEqual(self.hal.preset, "door")

        self.hal.utterance = "知道了"
        heard = self.registry.call("mic.listen", {"seconds": 2}, self.ctx)
        self.assertEqual(heard["text"], "知道了")

        self.registry.call("speaker.speak", {"text": "巡检完成"}, self.ctx)
        self.assertEqual(self.hal.speeches[-1], "巡检完成")

        self.registry.call("screen.show", {"title": "小满", "body": "门口有快递"}, self.ctx)
        self.assertEqual(self.hal.screens[-1]["title"], "小满")

        self.registry.call("gpio.write", {"pin": 3, "value": 1}, self.ctx)
        self.assertEqual(self.hal.gpio[3], 1)

    def test_screen_show_frame_with_bbox_roundtrip(self):
        obs = self.registry.call("camera.capture", {"preset": "home", "burst": 1}, self.ctx)
        fid = obs["frames"][0]["id"]
        shown = self.registry.call("screen.show", {
            "title": "找到了：手表充电器", "body": "在画面前景下方", "image": fid,
            "bbox": [0.1, 0.2, 0.3, 0.4], "label": "手表充电器"}, self.ctx)
        self.assertTrue(shown["rendered"])
        self.assertEqual(shown["image_frame"], fid)
        self.assertEqual(shown["bbox"], [0.1, 0.2, 0.3, 0.4])
        screen = self.hal.screens[-1]
        self.assertEqual(screen["image"], str(self.hal.frames_dir / (fid + ".jpg")))
        self.assertEqual(screen["bbox"], [0.1, 0.2, 0.3, 0.4])
        self.assertEqual(screen["label"], "手表充电器")

    def test_screen_theme_and_ui_wait_confirm_roundtrip(self):
        shown = self.registry.call("screen.show", {
            "title": "核对通过：布洛芬", "body": "识别到：布洛芬缓释胶囊",
            "buttons": ["已服药", "稍后提醒"], "theme": "ok"}, self.ctx)
        self.assertEqual(shown["theme"], "ok")
        self.assertEqual(self.hal.screens[-1]["theme"], "ok")
        self.assertEqual(self.hal.screens[-1]["buttons"], ["已服药", "稍后提醒"])

        self.hal.ui_events.clear()
        self.hal.ui_events.append({"confirmed": True, "source": "touch",
                                   "button": "已服药", "x": 100, "y": 400})
        obs = self.registry.call("ui.wait_confirm", {
            "timeout": 2, "buttons": ["已服药", "稍后提醒"], "allow_imu": True}, self.ctx)
        self.assertTrue(obs["confirmed"])
        self.assertEqual(obs["source"], "touch")
        self.assertEqual(obs["button"], "已服药")
        self.assertFalse(obs["timed_out"])

        self.hal.ui_events.append({"confirmed": False, "source": "touch",
                                   "button": "稍后提醒", "x": 500, "y": 400})
        later = self.registry.call("ui.wait_confirm", {
            "timeout": 2, "buttons": ["已服药", "稍后提醒"]}, self.ctx)
        self.assertFalse(later["confirmed"])
        self.assertEqual(later["button"], "稍后提醒")

        timeout = self.registry.call("ui.wait_confirm", {
            "timeout": 0.1, "buttons": ["已服药", "稍后提醒"]}, self.ctx)
        self.assertFalse(timeout["confirmed"])
        self.assertTrue(timeout["timed_out"])
        self.assertEqual(timeout["source"], "timeout")

    def test_ui_wait_confirm_route_rejects_invalid_payload(self):
        status, payload = self.harness.dispatch("POST", "/tool/ui/wait_confirm", {},
                                                b'{"timeout": 99}')
        self.assertEqual(status, 400)
        self.assertFalse(payload["ok"])
        status, payload = self.harness.dispatch(
            "POST", "/tool/ui/wait_confirm", {},
            b'{"timeout": 1, "buttons": ["a", "b", "c"]}')
        self.assertEqual(status, 400)
        self.assertFalse(payload["ok"])

    def test_lamp_roundtrip(self):
        obs = self.registry.call("lamp.set", {"lamp": "ceiling", "state": "blink"}, self.ctx)
        self.assertEqual(obs["applied"], True)
        self.assertEqual(self.hal.lamps["ceiling"], "blink")
        all_obs = self.registry.call("lamp.set", {"lamp": "all", "state": "off"}, self.ctx)
        self.assertEqual(all_obs["applied"], True)
        self.assertEqual(set(self.hal.lamps.values()), {"off"})

    def test_chassis_roundtrip_and_obstacle_stop(self):
        try:
            moved = self.registry.call(
                "chassis.move", {"direction": "forward", "speed": 0.4, "duration": 0.2},
                self.ctx)
            self.assertTrue(moved["moved"])
            self.assertFalse(moved["blocked"])
            self.assertTrue(moved["stopped"])
            self.assertEqual(self.hal.chassis_log[-1]["direction"], "forward")

            stopped = self.registry.call("chassis.move", {"direction": "stop"}, self.ctx)
            self.assertTrue(stopped["stopped"])
            self.assertFalse(stopped["moved"])

            self.hal.chassis_sensors = {"left": True, "right": False}
            blocked = self.registry.call(
                "chassis.move", {"direction": "forward", "speed": 0.4, "duration": 0.5},
                self.ctx)
            self.assertTrue(blocked["blocked"])
            self.assertFalse(blocked["moved"])
            self.assertEqual(blocked["blocked_by"], ["left"])
        finally:
            self.hal.chassis_sensors = {"left": False, "right": False}

    def test_chassis_invalid_direction_returns_400(self):
        status, payload = self.harness.dispatch("POST", "/tool/chassis/move", {},
                                                b'{"direction": "up"}')
        self.assertEqual(status, 400)
        self.assertFalse(payload["ok"])

    def test_frames_downloaded_to_local_disk(self):
        obs = self.registry.call("camera.capture", {"preset": "kitchen", "burst": 2}, self.ctx)
        self.assertEqual(len(obs["frames"]), 2)
        for frame in obs["frames"]:
            self.assertFalse(frame["path"].startswith("http"), frame["path"])
            path = Path(frame["path"])
            self.assertTrue(path.exists(), path)
            self.assertGreater(path.stat().st_size, 0)
        try:
            from PIL import Image
        except ImportError:
            return
        with Image.open(obs["frames"][0]["path"]) as img:
            self.assertEqual(img.size, (640, 480))

    def test_precondition_uses_health(self):
        self.assertTrue(self.backend.check_precondition("ptz_ready"))
        self.assertTrue(self.backend.check_precondition("cloud_online"))

    def test_device_failure_surfaces_as_tool_error(self):
        self.hal.faults.add("ptz_stuck")
        try:
            with self.assertRaises(ToolError) as ctx:
                self.registry.call("ptz.goto", {"preset": "table"}, self.ctx)
            self.assertIn("云台", str(ctx.exception))
        finally:
            self.hal.faults.discard("ptz_stuck")

    def test_pc_proxy_tts_plays_wav_and_falls_back_to_prerecorded(self):
        from agent.tools.registry import ToolError

        class OnlineCloud:
            def tts_synthesize(self, text):
                return b"RIFF" + b"\x00" * 4 + b"WAVEfmt " + b"\x00" * 20

        ctx = ToolContext(backend=self.backend, cloud=OnlineCloud(), config=self.cfg,
                          now=lambda: datetime(2026, 12, 14, 12, 0, 0))
        before = len(self.hal.speeches)
        obs = self.registry.call("speaker.speak", {"text": "该吃药了"}, ctx)
        self.assertEqual(obs["mode"], "voxcpm2_online")
        self.assertTrue(self.hal.wavs[-1].startswith(b"RIFF"))
        self.assertEqual(len(self.hal.speeches), before)

        class OfflineCloud:
            def tts_synthesize(self, text):
                raise ToolError("语音合成失败: 网络不可达")

        ctx_offline = ToolContext(backend=self.backend, cloud=OfflineCloud(), config=self.cfg,
                                  now=lambda: datetime(2026, 12, 14, 12, 0, 0))
        obs = self.registry.call("speaker.speak", {"text": "离线兜底"}, ctx_offline)
        self.assertNotIn("mode", obs)
        self.assertEqual(self.hal.speeches[-1], "离线兜底")

    def test_speaker_speak_reports_muted_from_backend(self):
        class MutedBackend:
            def speaker_play_wav(self, wav):
                return {"ok": True, "mode": "voxcpm2_online", "muted": True}

            def speaker_speak(self, text):
                return {"ok": True, "muted": True}

        class Cloud:
            def tts_synthesize(self, text):
                return b"RIFF" + b"\x00" * 4 + b"WAVEfmt " + b"\x00" * 20

        ctx = ToolContext(backend=MutedBackend(), cloud=Cloud(), config=self.cfg,
                          now=lambda: datetime(2026, 12, 14, 12, 0, 0))
        obs = self.registry.call("speaker.speak", {"text": "静音测试"}, ctx)
        self.assertTrue(obs["spoken"])
        self.assertEqual(obs["mode"], "voxcpm2_online")
        self.assertTrue(obs["muted"])

    def test_speaker_play_wav_route_rejects_bad_base64(self):
        status, payload = self.harness.dispatch("POST", "/tool/speaker/play_wav", {},
                                                b'{"wav_base64": "not-base64!!"}')
        self.assertEqual(status, 400)
        self.assertFalse(payload["ok"])

    def test_unknown_route_and_bad_payload(self):
        status, payload = self.harness.dispatch("POST", "/tool/lock/open", {}, b"{}")
        self.assertEqual(status, 404)
        self.assertFalse(payload["ok"])
        status, payload = self.harness.dispatch("POST", "/tool/ptz/goto", {}, b"not json")
        self.assertEqual(status, 400)

    def test_token_is_enforced(self):
        guarded = Harness(self.hal, token="s3cret")
        status, _ = guarded.dispatch("POST", "/tool/ptz/goto", {}, b'{"preset": "door"}')
        self.assertEqual(status, 401)
        status, payload = guarded.dispatch("POST", "/tool/ptz/goto",
                                           {"authorization": "Bearer s3cret"},
                                           b'{"preset": "door"}')
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])

    def test_hal_not_ready_maps_to_501(self):
        class MuteHAL(StubHAL):
            def speaker_speak(self, text):
                raise HALNotReady("板端语音合成未接入")

        harness = Harness(MuteHAL(self.tmp / "mute", self.endpoint))
        status, payload = harness.dispatch("POST", "/tool/speaker/speak", {},
                                           '{"text": "hi"}'.encode("utf-8"))
        self.assertEqual(status, 501)
        self.assertIn("未接入", payload["error"])


    def test_lamp_gateway_not_configured_maps_to_501(self):
        """板上没填 lamp_gateway 时明确报未接入，Agent 侧按失败降级而不是静默。"""
        class NoLampHAL(StubHAL):
            def lamp_set(self, lamp, state):
                raise HALNotReady("灯光控制通道未接入（config.json 缺 lamp_gateway）")

        harness = Harness(NoLampHAL(self.tmp / "nolamp", self.endpoint))
        status, payload = harness.dispatch("POST", "/tool/lamp/set", {},
                                          b'{"lamp": "ceiling", "state": "blink"}')
        self.assertEqual(status, 501)
        self.assertIn("未接入", payload["error"])

    def test_chassis_not_configured_maps_to_501(self):
        class NoChassisHAL(StubHAL):
            def chassis_move(self, direction, speed=0.5, duration=0.5):
                raise HALNotReady("底盘未接入（config.json 缺 chassis）")

        harness = Harness(NoChassisHAL(self.tmp / "nochassis", self.endpoint))
        status, payload = harness.dispatch("POST", "/tool/chassis/move", {},
                                           b'{"direction": "forward"}')
        self.assertEqual(status, 501)
        self.assertIn("底盘未接入", payload["error"])


class EdgeLoopTest(unittest.TestCase):
    def test_gate_triggers_and_spools_event(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            class MotionHAL(StubHAL):
                def __init__(self, *args, **kwargs):
                    super().__init__(*args, **kwargs)
                    self.calls = 0
                    self.sound = True  # 运动 + 声音事件两路命中才允许触发

                def small_gray(self, w=32, h=24):
                    self.calls += 1
                    if self.calls <= 2:
                        level = 100  # 静默帧
                    else:
                        level = 220 if self.calls % 2 else 240  # 画面持续变化
                    return bytes([level] * (w * h)), None

            hal = MotionHAL(tmp / "frames", "http://127.0.0.1:9")
            stats = edge_run(hal, {"spool_dir": str(tmp / "spool"), "interval_s": 0.01,
                                   "burst": 2}, seconds=0.3, log=lambda _msg: None)
            self.assertGreaterEqual(stats["triggered"], 1)

            lines = (tmp / "spool" / "events.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertGreaterEqual(len(lines), 1)
            package = json.loads(lines[0])
            self.assertEqual(len(package["frames"]), 2)
            self.assertIn("motion", package["gate"]["reasons"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_start_gate_shares_hal_and_stops(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            hal = StubHAL(tmp / "frames", "http://127.0.0.1:9")
            state = {}
            thread, stop = start_gate(hal, {"spool_dir": str(tmp / "spool"),
                                            "interval_s": 0.01, "burst": 1}, state)
            time.sleep(0.1)
            self.assertTrue(thread.is_alive())
            self.assertTrue(state.get("running"))
            self.assertGreaterEqual(state.get("frames_checked", 0), 1)
            stop.set()
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())
            self.assertFalse(state.get("running"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_gate_stats_endpoint(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            hal = StubHAL(tmp / "frames", "http://127.0.0.1:9")
            plain = Harness(hal)
            status, payload = plain.dispatch("GET", "/gate/stats", {}, b"")
            self.assertEqual(status, 200)
            self.assertTrue(payload["ok"])
            self.assertFalse(payload["enabled"])
            self.assertFalse(payload["running"])

            state = {}
            thread, stop = start_gate(hal, {"spool_dir": str(tmp / "spool"),
                                            "interval_s": 0.01, "burst": 1}, state)
            harness = Harness(hal, gate_state=state)
            deadline = time.time() + 2
            payload = {}
            while time.time() < deadline:
                status, payload = harness.dispatch("GET", "/gate/stats", {}, b"")
                if payload.get("enabled") and payload.get("frames_checked", 0) >= 1:
                    break
                time.sleep(0.02)
            self.assertEqual(status, 200)
            self.assertTrue(payload["enabled"])
            self.assertTrue(payload["running"])
            self.assertGreaterEqual(payload["frames_checked"], 1)
            self.assertIn("route_hits", payload)
            self.assertIn("last", payload)
            stop.set()
            thread.join(timeout=2)
            status, payload = harness.dispatch("GET", "/gate/stats", {}, b"")
            self.assertEqual(status, 200)
            self.assertFalse(payload["running"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
