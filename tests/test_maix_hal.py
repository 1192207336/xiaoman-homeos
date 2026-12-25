"""MaixHAL 接线测试：用假的 maix 包 + 本地 HTTP 服务验证 Board 侧逻辑，不需要实板。

覆盖：TTS/ASR 的 OpenAI 兼容请求与 maix.audio 调用、IMU 震动阈值、声音峰值事件、
预装 YOLO 检测、GPIO 映射、灯光网关；以及未配置时抛 HALNotReady / 失败关闭那一路。

运行：python -m unittest discover -s tests -v
"""
from __future__ import annotations

import array
import io
import json
import shutil
import sys
import tempfile
import threading
import types
import unittest
import wave
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from firmware.hal import HALNotReady, MaixHAL  # noqa: E402


class FakeBytes(bytes):
    def to_bytes(self):
        return bytes(self)


DRAW_CALLS = []
RECT_CALLS = []
LOADED_IMAGES = []
FONTS_LOADED = []


class FakeImage:
    def __init__(self, w=640, h=480, fmt=1, color=None):
        self.w = w
        self.h = h
        self.fmt = fmt
        self.color = color

    def width(self):
        return self.w

    def height(self):
        return self.h

    def format(self):
        return self.fmt

    def resize(self, w, h):
        return FakeImage(w, h, self.fmt)

    def to_format(self, fmt):
        if fmt == self.fmt:
            raise RuntimeError("already the format")
        return FakeImage(self.w, self.h, fmt)

    def to_bytes(self):
        return bytes([100] * (self.w * self.h))

    def draw_string(self, *args, **kwargs):
        DRAW_CALLS.append({"args": args, "kwargs": kwargs})
        return self

    def draw_rect(self, *args, **kwargs):
        RECT_CALLS.append({"args": args, "kwargs": kwargs})
        return self

    def save(self, path):
        with open(path, "wb") as fh:
            fh.write(b"FAKEJPG")


def _fake_load_font(name, path, size=16):
    FONTS_LOADED.append((name, path, size))
    return 0


def _fake_load_image(path, fmt=None):
    LOADED_IMAGES.append(path)
    if not Path(path).exists():
        return None
    return FakeImage(640, 480, 1)


class FakeCamera:
    def __init__(self, w, h):
        self.w, self.h = w, h

    def read(self):
        return FakeImage(self.w, self.h)


class FakeDisplay:
    error = None

    def __init__(self, *args, **kwargs):
        if FakeDisplay.error:
            raise FakeDisplay.error

    def width(self):
        return 640

    def height(self):
        return 480

    def show(self, img):
        self.last = img


class FakePWM:
    instances = []

    def __init__(self, id, freq=1000, duty=0, enable=True):
        self.id, self.freq, self.duty_value, self.enabled = id, freq, duty, enable
        self.history = []
        FakePWM.instances.append(self)

    def duty(self, value):
        self.duty_value = value
        self.history.append(value)
        return value


class FakeRecorder:
    instances = []

    def __init__(self, path="", sample_rate=48000, format=None, channel=1, block=True):
        self.path = path
        self.sample_rate = sample_rate
        self.format = format
        self.channel = channel
        self.block = block
        self.recorded_ms = []
        self.reset_calls = []
        self.finished = False
        self.next_pcm = b""
        FakeRecorder.instances.append(self)

    def record(self, ms=-1):
        self.recorded_ms.append(ms)
        if self.path:
            return FakeBytes(b"")
        return FakeBytes(self.next_pcm)

    def finish(self):
        self.finished = True
        if self.path:
            with wave.open(self.path, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(self.sample_rate)
                wf.writeframes(b"\x00\x00" * 160)
        return 0

    def reset(self, start=True):
        self.reset_calls.append(start)


class FakePlayer:
    instances = []

    def __init__(self, path="", sample_rate=48000, format=None, channel=1, block=True):
        self.path = path
        self.sample_rate = sample_rate
        self.block = block
        self.played = None
        self.volume_level = None
        FakePlayer.instances.append(self)

    def volume(self, value=0):
        self.volume_level = value
        return 0

    def play(self, data=b""):
        self.played = data
        return 0


class FakeGPIO:
    instances = {}

    def __init__(self, pin, mode=None, pull=None):
        self.pin = pin
        self.mode = mode
        self.level = None
        self.values = []
        FakeGPIO.instances[pin] = self

    def value(self, v=-1):
        if v == -1:
            return self.level
        self.level = v
        self.values.append(v)
        return v


class FakeIMU:
    instances = []
    next_read = [0.0, 0.0, 1.0]
    seq = []
    error = None

    def __init__(self, driver, *args, **kwargs):
        self.driver = driver
        FakeIMU.instances.append(self)

    def read(self):
        if FakeIMU.error:
            raise FakeIMU.error
        if FakeIMU.seq:
            return list(FakeIMU.seq.pop(0))
        return list(FakeIMU.next_read)


class FakeTouchScreen:
    instances = []
    reads = []
    errors = []

    def __init__(self, *args, **kwargs):
        FakeTouchScreen.instances.append(self)

    def read(self):
        if FakeTouchScreen.errors:
            raise FakeTouchScreen.errors.pop(0)
        if FakeTouchScreen.reads:
            return list(FakeTouchScreen.reads.pop(0))
        return [0, 0, 0]

    def read0(self):
        return self.read()

    def available(self, timeout=0):
        return bool(FakeTouchScreen.reads)

    def clear(self):
        FakeTouchScreen.reads.clear()

    def close(self):
        pass


class FakeObject:
    def __init__(self, score):
        self.score = score


class FakeYOLO:
    scores = [0.82, 0.31]
    fail = False
    instances = []

    def __init__(self, model="", dual_buff=True):
        if FakeYOLO.fail:
            raise RuntimeError("load failed")
        self.model = model
        FakeYOLO.instances.append(self)

    def detect(self, img, conf_th=0.5, iou_th=0.45, fit=None, sort=0):
        return [FakeObject(s) for s in FakeYOLO.scores if s >= conf_th]


def _install_fake_maix():
    for cls in (FakePWM, FakeRecorder, FakePlayer, FakeIMU, FakeYOLO, FakeTouchScreen):
        cls.instances = []
    FakeTouchScreen.reads = []
    FakeTouchScreen.errors = []
    FakeGPIO.instances = {}
    FakeYOLO.scores = [0.82, 0.31]
    FakeYOLO.fail = False
    FakeIMU.next_read = [0.0, 0.0, 1.0]
    FakeIMU.seq = []
    FakeIMU.error = None
    FakeDisplay.error = None
    DRAW_CALLS.clear()
    RECT_CALLS.clear()
    LOADED_IMAGES.clear()
    FONTS_LOADED.clear()

    def mod(name, **attrs):
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        return m

    fmt = types.SimpleNamespace(FMT_RGB888=1, FMT_GRAYSCALE=2)
    m_time = mod("maix.time", sleep_ms=lambda ms: None)
    m_image = mod("maix.image", Image=lambda w, h, f, color=None: FakeImage(w, h, f, color),
                  Format=fmt, Fit=types.SimpleNamespace(FIT_CONTAIN=0, FIT_FILL=1),
                  Color=types.SimpleNamespace(from_rgb=lambda r, g, b: (r, g, b)),
                  load=_fake_load_image,
                  load_font=_fake_load_font, set_default_font=lambda name: 0)
    m_camera = mod("maix.camera", Camera=FakeCamera)
    m_display = mod("maix.display", Display=FakeDisplay)
    m_err = mod("maix.err", check_raise=lambda e, msg="": e)
    m_pinmap = mod("maix.peripheral.pinmap", set_pin_function=lambda pin, func: 0)
    m_pwm = mod("maix.peripheral.pwm", PWM=FakePWM)
    m_gpio = mod("maix.peripheral.gpio", GPIO=FakeGPIO,
                 Mode=types.SimpleNamespace(OUT=2, IN=1))
    m_peripheral = mod("maix.peripheral", pinmap=m_pinmap, pwm=m_pwm, gpio=m_gpio)
    m_audio = mod("maix.audio", Recorder=FakeRecorder, Player=FakePlayer,
                  Format=types.SimpleNamespace(FMT_S16_LE=3))
    m_nn = mod("maix.nn", YOLOv5=FakeYOLO, YOLO11=FakeYOLO, YOLOv8=FakeYOLO)
    m_imu = mod("maix.ext_dev.imu", IMU=FakeIMU)
    m_ext = mod("maix.ext_dev", imu=m_imu)
    m_touchscreen = mod("maix.touchscreen", TouchScreen=FakeTouchScreen)

    m_maix = mod("maix", camera=m_camera, display=m_display, err=m_err, image=m_image,
                 pinmap=m_pinmap, pwm=m_pwm, gpio=m_gpio, peripheral=m_peripheral,
                 audio=m_audio, nn=m_nn, ext_dev=m_ext, touchscreen=m_touchscreen,
                 time=m_time)
    for m in (m_maix, m_camera, m_display, m_err, m_image, m_pinmap, m_pwm, m_gpio,
              m_peripheral, m_audio, m_nn, m_ext, m_imu, m_touchscreen, m_time):
        sys.modules[m.__name__] = m


def _remove_fake_maix(saved):
    for key in list(sys.modules):
        if key == "maix" or key.startswith("maix."):
            del sys.modules[key]
    sys.modules.update(saved)


def _wav_bytes(seconds=0.01, rate=16000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(b"\x00\x00" * int(rate * seconds))
    return buf.getvalue()


class FakeServer:
    def __init__(self, handler=None):
        self.requests = []
        self.status = 200
        self.content_type = "application/octet-stream"
        self.payload = b""
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or 0)
                body = self.rfile.read(length)
                outer.requests.append({"path": self.path,
                                       "headers": {k.lower(): v for k, v in self.headers.items()},
                                       "body": body})
                self.send_response(outer.status)
                self.send_header("Content-Type", outer.content_type)
                self.send_header("Content-Length", str(len(outer.payload)))
                self.end_headers()
                self.wfile.write(outer.payload)

            def log_message(self, *args):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), H)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class MaixHALTest(unittest.TestCase):
    def setUp(self):
        self.saved = {k: sys.modules[k] for k in list(sys.modules)
                      if k == "maix" or k.startswith("maix.")}
        for k in self.saved:
            del sys.modules[k]
        _install_fake_maix()
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.addCleanup(_remove_fake_maix, self.saved)

    def make_hal(self, **extra):
        cfg = {"frames_dir": str(self.tmp / "frames"), "audio_dir": str(self.tmp / "audio"),
               "base_url": "http://127.0.0.1:8080"}
        cfg.update(extra)
        return MaixHAL(cfg)

    @staticmethod
    def chassis_cfg(**overrides):
        cfg = {"ain1": "CH1", "ain2": "CH2", "bin1": "CH3", "bin2": "CH4",
               "stby": "CH5", "pwma_pin": "PWMA", "pwma_pwm": 6,
               "pwmb_pin": "PWMB", "pwmb_pwm": 7,
               "ir_left": "IR_L", "ir_right": "IR_R"}
        cfg.update(overrides)
        return cfg

    # ---- 语音 ----
    def test_speaker_tts_posts_and_plays_wav(self):
        server = FakeServer()
        self.addCleanup(server.close)
        wav = _wav_bytes()
        server.payload = wav
        hal = self.make_hal(tts_url=server.url + "/v1/audio/speech", tts_api_key="k-tts",
                            tts_model="VoxCPM2", tts_voice="female")
        result = hal.speaker_speak("巡检完成")

        self.assertTrue(result["ok"])
        req = server.requests[-1]
        self.assertEqual(req["path"], "/v1/audio/speech")
        self.assertEqual(req["headers"]["authorization"], "Bearer k-tts")
        self.assertEqual(json.loads(req["body"].decode("utf-8")),
                         {"model": "VoxCPM2", "input": "巡检完成",
                          "response_format": "wav", "voice": "female"})
        self.assertEqual(Path(result["path"]).read_bytes(), wav)
        self.assertEqual(FakePlayer.instances[-1].path, result["path"])

    def test_speaker_prerecorded_fallback_without_tts_url(self):
        assets = self.tmp / "assets"
        assets.mkdir()
        wav = _wav_bytes()
        (assets / "med_reminder.wav").write_bytes(wav)
        hal = self.make_hal(audio_assets_dir=str(assets))
        result = hal.speaker_speak("提醒你：该吃药了。")
        self.assertTrue(result["ok"])
        self.assertEqual(result["mode"], "prerecorded")
        self.assertEqual(Path(result["path"]).read_bytes(), wav)
        self.assertEqual(FakePlayer.instances[-1].path, result["path"])

    def test_shipped_reminder_wav_is_valid(self):
        wav_path = Path(__file__).resolve().parent.parent / "firmware" / "assets" / "med_reminder.wav"
        self.assertTrue(wav_path.is_file())
        with wave.open(str(wav_path), "rb") as wf:
            self.assertEqual((wf.getnchannels(), wf.getsampwidth(), wf.getframerate()),
                             (1, 2, 16000))
            self.assertGreater(wf.getnframes() / wf.getframerate(), 1.0)

    def test_speaker_without_tts_url_raises(self):
        hal = self.make_hal()
        with self.assertRaises(HALNotReady) as ctx:
            hal.speaker_speak("hello")
        self.assertIn("tts_url", str(ctx.exception))

    def test_speaker_plays_pc_proxy_wav(self):
        hal = self.make_hal()
        wav = _wav_bytes(seconds=0.05)
        result = hal.speaker_play_wav(wav)
        self.assertTrue(result["ok"])
        self.assertEqual(result["mode"], "voxcpm2_online")
        self.assertEqual(result["bytes"], len(wav))
        self.assertEqual(Path(result["path"]).read_bytes(), wav)
        self.assertEqual(FakePlayer.instances[-1].path, result["path"])
        self.assertEqual(FakePlayer.instances[-1].volume_level, 50)

    def test_speaker_muted_when_volume_zero(self):
        hal = self.make_hal(audio_volume=0)
        before = len(FakePlayer.instances)
        result = hal.speaker_play_wav(_wav_bytes(seconds=0.05))
        self.assertTrue(result["ok"])
        self.assertTrue(result["muted"])
        self.assertEqual(len(FakePlayer.instances), before)

    def test_speaker_play_wav_rejects_non_wav(self):
        hal = self.make_hal()
        with self.assertRaises(ValueError):
            hal.speaker_play_wav(b"not-a-wav")
        with self.assertRaises(ValueError):
            hal.speaker_play_wav(b"")

    def test_mic_records_wav_and_posts_to_asr(self):
        server = FakeServer()
        self.addCleanup(server.close)
        server.content_type = "application/json"
        server.payload = json.dumps({"text": "知道了"}).encode("utf-8")
        hal = self.make_hal(asr_url=server.url + "/v1/audio/transcriptions",
                            asr_api_key="k-asr", asr_model="MiniCPM-o")
        rec = hal._mic_recorder()
        rec.next_pcm = FakeBytes(b"\x00\x00" * 1600)  # 100ms @16k，16bit 单声道
        result = hal.mic_listen(0.3)

        self.assertEqual(result["text"], "知道了")
        self.assertEqual(result["confidence"], 0.0)  # ASR 不给置信度，不编造
        self.assertFalse(rec.block)
        self.assertEqual(rec.recorded_ms, [100, 100, 100])
        # 音频输入全进程只建一个录音器（MaixCAM2 重复初始化报 Busy）
        self.assertEqual([r.path for r in FakeRecorder.instances], [""])
        with wave.open(result["path"], "rb") as wf:
            self.assertEqual((wf.getnchannels(), wf.getsampwidth(), wf.getframerate()),
                             (1, 2, 16000))
            self.assertEqual(wf.getnframes(), 4800)
        req = server.requests[-1]
        self.assertEqual(req["headers"]["authorization"], "Bearer k-asr")
        self.assertTrue(req["headers"]["content-type"].startswith("multipart/form-data; boundary="))
        self.assertIn(b'name="file"; filename="mic.wav"', req["body"])
        self.assertIn(b'name="model"', req["body"])
        self.assertIn(b"MiniCPM-o", req["body"])
        self.assertIn(b"RIFF", req["body"])

    def test_mic_without_asr_url_raises(self):
        hal = self.make_hal()
        with self.assertRaises(HALNotReady) as ctx:
            hal.mic_listen(1)
        self.assertIn("asr_url", str(ctx.exception))

    # ---- 门控输入 ----
    def test_small_gray_handles_already_gray_image(self):
        hal = self.make_hal()
        hal.cam = types.SimpleNamespace(read=lambda: FakeImage(640, 480, 2))
        small, img = hal.small_gray(8, 6)
        self.assertEqual(len(small), 8 * 6)
        self.assertIsNotNone(img)

    def test_small_gray_converts_rgb(self):
        hal = self.make_hal()
        small, _img = hal.small_gray(8, 6)
        self.assertEqual(len(small), 8 * 6)

    # ---- 屏幕 ----
    def test_screen_show_uses_cjk_font_when_available(self):
        font = self.tmp / "SourceHanSansCN-Regular.otf"
        font.write_bytes(b"font")
        hal = self.make_hal(screen_font=str(font), screen_font_size=24)
        result = hal.screen_show("小满", "门口有快递", ["确认", "取消"])
        self.assertTrue(result["rendered"])
        self.assertEqual(FONTS_LOADED, [("cjk", str(font), 24)])
        self.assertTrue(DRAW_CALLS)
        for call in DRAW_CALLS:
            self.assertEqual(call["kwargs"].get("font"), "cjk")
            self.assertIsInstance(call["kwargs"].get("color"), tuple)
        self.assertEqual(hal.disp.last.color, (16, 24, 38))  # 必须先填背景
        self.assertEqual(DRAW_CALLS[0]["args"][1], 20)
        self.assertEqual(DRAW_CALLS[1]["args"][1], 84)  # 正文与标题分开，不重叠

    def test_screen_show_wraps_long_body(self):
        hal = self.make_hal(screen_font="/maixapp/share/font/SourceHanSansCN-Regular.otf")
        body = "画面中有一根白色充电线，位于前景底部，连接着物体。" * 2
        hal.screen_show("找到了：手表充电器", body, [])
        body_calls = DRAW_CALLS[1:]
        self.assertGreaterEqual(len(body_calls), 2)
        ys = [c["args"][1] for c in body_calls]
        self.assertEqual(ys, [84 + i * 38 for i in range(len(ys))])
        for call in body_calls:
            self.assertLessEqual(len(call["args"][2]), 25)

    def test_screen_show_falls_back_without_font_file(self):
        hal = self.make_hal(screen_font=str(self.tmp / "missing.otf"))
        hal.screen_show("小满", "body", [])
        self.assertEqual(FONTS_LOADED, [])
        self.assertTrue(DRAW_CALLS)
        for call in DRAW_CALLS:
            self.assertNotIn("font", call["kwargs"])

    def test_screen_show_reports_launcher_conflict(self):
        FakeDisplay.error = RuntimeError("VO init failed")
        hal = self.make_hal()
        with self.assertRaises(RuntimeError) as ctx:
            hal.screen_show("小满", "body", [])
        self.assertIn("launcher", str(ctx.exception))

    def test_screen_show_frame_draws_red_bbox_and_label(self):
        frame = self.tmp / "222144-home-0.jpg"
        frame.write_bytes(b"jpg")
        font = self.tmp / "SourceHanSansCN-Regular.otf"
        font.write_bytes(b"font")
        hal = self.make_hal(screen_font=str(font), screen_font_size=24)
        result = hal.screen_show("找到了：手表充电器", "画面中有一根白色充电线，位于前景底部",
                                 [], image=str(frame), bbox=[0.326, 0.684, 0.55, 0.314],
                                 label="白色充电线")

        self.assertTrue(result["rendered"])
        self.assertTrue(result["image"])
        self.assertEqual(result["bbox_px"], [209, 328, 352, 151])
        self.assertEqual(LOADED_IMAGES, [str(frame)])
        self.assertIsNotNone(hal.disp.last)
        self.assertEqual(DRAW_CALLS[0]["args"][1], 10)  # 标题在顶部信息条
        self.assertEqual(DRAW_CALLS[1]["args"][1], 64)  # 结论与标题分开，不重叠
        self.assertIn("白色充电线", [c["args"][2] for c in DRAW_CALLS])
        self.assertIn((0, 0, 640, 104), [c["args"] for c in RECT_CALLS])
        box_call = next(c for c in RECT_CALLS if c["args"] == (209, 328, 352, 151))
        self.assertEqual(box_call["kwargs"]["color"], (255, 32, 32))
        self.assertEqual(box_call["kwargs"]["thickness"], 5)

    def test_norm_bbox_accepts_1000_scale_and_xyxy(self):
        box = MaixHAL._norm_bbox([327, 684, 877, 998])
        for got, want in zip(box, (0.327, 0.684, 0.55, 0.314)):
            self.assertAlmostEqual(got, want, places=4)
        xyxy = MaixHAL._norm_bbox([0.3, 0.4, 0.8, 0.9])
        for got, want in zip(xyxy, (0.3, 0.4, 0.5, 0.5)):
            self.assertAlmostEqual(got, want, places=4)
        self.assertIsNone(MaixHAL._norm_bbox([0.1, 0.2]))

    def test_screen_show_missing_image_falls_back_to_text_card(self):
        hal = self.make_hal()
        result = hal.screen_show("小满", "body", [],
                                 image=str(self.tmp / "missing.jpg"),
                                 bbox=[0.1, 0.1, 0.2, 0.2], label="目标")
        self.assertTrue(result["rendered"])
        self.assertFalse(result["image"])
        self.assertEqual(DRAW_CALLS[0]["args"][1], 20)
        self.assertEqual(RECT_CALLS, [])

    def test_screen_show_ok_card_draws_green_background_and_big_buttons(self):
        hal = self.make_hal()
        result = hal.screen_show("核对通过：布洛芬", "识别到：布洛芬缓释胶囊",
                                 ["已服药", "稍后提醒"], theme="ok")
        self.assertTrue(result["rendered"])
        self.assertEqual(result["theme"], "ok")
        self.assertEqual(hal.disp.last.color, (12, 104, 58))
        rects = [c for c in RECT_CALLS if c["args"][1] == 372]
        self.assertEqual([r["args"] for r in rects],
                         [(12, 372, 302, 92), (326, 372, 302, 92)])
        self.assertEqual(rects[0]["kwargs"]["color"], (46, 170, 92))
        self.assertEqual(rects[1]["kwargs"]["color"], (95, 104, 115))
        labels = [c["args"][2] for c in DRAW_CALLS]
        self.assertIn("已服药", labels)
        self.assertIn("稍后提醒", labels)

    def test_screen_show_danger_card_uses_red_background(self):
        hal = self.make_hal()
        result = hal.screen_show("拿错药盒 请勿服用", "识别到：维生素C", [],
                                 theme="danger")
        self.assertTrue(result["rendered"])
        self.assertEqual(hal.disp.last.color, (158, 24, 30))
        self.assertEqual(RECT_CALLS, [])

    def test_ui_wait_confirm_touch_left_and_right_buttons(self):
        hal = self.make_hal(ui_settle_s=0)
        FakeTouchScreen.reads = [[0, 0, 0], [100, 420, 1]]
        left = hal.ui_wait_confirm(timeout=2, buttons=["已服药", "稍后提醒"])
        self.assertTrue(left["confirmed"])
        self.assertEqual(left["source"], "touch")
        self.assertEqual(left["button"], "已服药")
        self.assertEqual((left["x"], left["y"]), (100, 420))

        FakeTouchScreen.reads = [[0, 0, 0], [500, 420, 1]]
        right = hal.ui_wait_confirm(timeout=2, buttons=["已服药", "稍后提醒"])
        self.assertFalse(right["confirmed"])
        self.assertEqual(right["source"], "touch")
        self.assertEqual(right["button"], "稍后提醒")

    def test_ui_wait_confirm_recovers_from_transient_touch_error(self):
        hal = self.make_hal(ui_settle_s=0)
        FakeTouchScreen.errors = [RuntimeError("transient read failure")]
        FakeTouchScreen.reads = [[100, 420, 1]]
        result = hal.ui_wait_confirm(timeout=2, buttons=["已服药", "稍后提醒"],
                                     allow_imu=False)
        self.assertTrue(result["confirmed"])
        self.assertEqual(result["source"], "touch")
        self.assertEqual(result["button"], "已服药")
        self.assertTrue(hal._touch_ok)

    def test_ui_wait_confirm_imu_knock_accepts(self):
        hal = self.make_hal(ui_settle_s=0)
        FakeIMU.seq = [[0.0, 0.0, 9.80665], [0.0, 0.0, 14.0]]
        result = hal.ui_wait_confirm(timeout=2, buttons=["已服药", "稍后提醒"],
                                     allow_imu=True)
        self.assertTrue(result["confirmed"])
        self.assertEqual(result["source"], "imu")
        self.assertEqual(result["button"], "已服药")
        self.assertGreater(result["acc_delta"], 0.25)

    def test_ui_wait_confirm_timeout(self):
        hal = self.make_hal(ui_settle_s=0)
        result = hal.ui_wait_confirm(timeout=0.1, buttons=["已服药", "稍后提醒"],
                                     allow_imu=False)
        self.assertFalse(result["confirmed"])
        self.assertTrue(result["timed_out"])
        self.assertEqual(result["source"], "timeout")
        self.assertGreaterEqual(result["elapsed_s"], 0.09)

    def test_servo_starts_at_home_center_duty(self):
        self.make_hal()
        by_id = {p.id: p for p in FakePWM.instances}
        self.assertEqual(sorted(by_id), [4, 5])
        self.assertAlmostEqual(by_id[4].duty_value, 7.5)
        self.assertAlmostEqual(by_id[5].duty_value, 7.5)

    def test_imu_event_uses_acc_norm_threshold(self):
        hal = self.make_hal(imu_acc_threshold=0.35, imu_driver="default")
        FakeIMU.next_read = [0.0, 0.0, 9.80665]  # 静止 1g（MaixCAM2 返回 m/s²）
        self.assertFalse(hal.imu_event())
        FakeIMU.next_read = [0.8 * 9.80665, 0.0, 0.0]  # 偏差 0.2g，低于阈值
        self.assertFalse(hal.imu_event())
        FakeIMU.next_read = [0.0, 2.0 * 9.80665, 0.0]  # 偏差 1g，超阈值
        self.assertTrue(hal.imu_event())
        self.assertEqual(FakeIMU.instances[-1].driver, "default")

    def test_imu_failure_disables_channel(self):
        hal = self.make_hal()
        FakeIMU.error = RuntimeError("i2c no ack")
        self.assertFalse(hal.imu_event())
        self.assertFalse(hal._imu_ok)
        FakeIMU.error = None
        self.assertFalse(hal.imu_event())

    def test_sound_event_peak(self):
        hal = self.make_hal(sound_peak_threshold=1000)
        self.assertFalse(hal.sound_event())  # 首次调用建立非阻塞录音器，空数据
        rec = FakeRecorder.instances[-1]
        self.assertFalse(rec.block)
        self.assertEqual(rec.reset_calls, [True])

        rec.next_pcm = array.array("h", [500, -500]).tobytes()
        self.assertFalse(hal.sound_event())
        rec.next_pcm = array.array("h", [300, -5000]).tobytes()
        self.assertTrue(hal.sound_event())

    def test_detect_uses_preinstalled_yolo(self):
        img = FakeImage()
        hal = self.make_hal(detect_model="/root/models/yolov5s.mud", detect_conf_th=0.3)
        self.assertAlmostEqual(hal.detect(img), 0.82)
        self.assertEqual(FakeYOLO.instances[-1].model, "/root/models/yolov5s.mud")

    def test_detect_without_model_returns_zero(self):
        hal = self.make_hal()
        self.assertEqual(hal.detect(FakeImage()), 0.0)
        self.assertFalse(hal._detect_ok)

    def test_detect_load_failure_returns_zero(self):
        FakeYOLO.fail = True
        hal = self.make_hal(detect_model="/root/models/bad.mud")
        self.assertEqual(hal.detect(FakeImage()), 0.0)
        self.assertFalse(hal._detect_ok)

    # ---- IO 与灯 ----
    def test_gpio_write_maps_pin_and_sets_value(self):
        hal = self.make_hal(gpio_pins={"3": "A19"})
        self.assertTrue(hal.gpio_write(3, 1)["ok"])
        dev = FakeGPIO.instances["A19"]
        self.assertEqual((dev.level, dev.mode), (1, 2))
        hal.gpio_write(3, 0)
        self.assertEqual(dev.level, 0)

    def test_gpio_write_without_mapping_raises(self):
        hal = self.make_hal()
        with self.assertRaises(HALNotReady) as ctx:
            hal.gpio_write(3, 1)
        self.assertIn("gpio_pins", str(ctx.exception))

    def test_lamp_set_posts_to_gateway(self):
        server = FakeServer()
        self.addCleanup(server.close)
        hal = self.make_hal(lamp_gateway=server.url)
        result = hal.lamp_set("ceiling", "blink")
        self.assertTrue(result["applied"])
        req = server.requests[-1]
        self.assertEqual(req["path"], "/lamp/ceiling/blink")
        self.assertEqual(json.loads(req["body"].decode("utf-8")),
                         {"lamp": "ceiling", "state": "blink"})

    def test_lamp_set_without_gateway_raises(self):
        hal = self.make_hal()
        with self.assertRaises(HALNotReady) as ctx:
            hal.lamp_set("ceiling", "on")
        self.assertIn("lamp_gateway", str(ctx.exception))

    # ---- 底盘：TB6612 + 红外避障 ----
    def test_chassis_move_wires_tb6612_and_ir(self):
        hal = self.make_hal(chassis=self.chassis_cfg())
        result = hal.chassis_move("forward", speed=0.5, duration=0.1)

        self.assertTrue(result["moved"])
        self.assertFalse(result["blocked"])
        self.assertTrue(result["stopped"])
        self.assertEqual(FakeGPIO.instances["CH5"].level, 1)  # STBY 使能
        self.assertEqual(FakeGPIO.instances["CH1"].values, [0, 1, 0])  # AIN1 起转→停
        self.assertEqual(FakeGPIO.instances["CH2"].values, [0, 0, 0])  # AIN2 保持低
        self.assertEqual(FakeGPIO.instances["CH3"].values, [0, 1, 0])
        self.assertEqual(FakeGPIO.instances["IR_L"].mode, 1)  # IN
        self.assertEqual(FakeGPIO.instances["CH1"].mode, 2)   # OUT
        pwm_a = next(p for p in FakePWM.instances if p.id == 6)
        self.assertEqual(pwm_a.history, [50.0, 0.0])

    def test_chassis_obstacle_blocks_before_driving(self):
        hal = self.make_hal(chassis=self.chassis_cfg())
        hal._chassis_driver()
        FakeGPIO.instances["IR_L"].level = 0  # 默认低电平触发
        result = hal.chassis_move("forward", speed=0.5, duration=0.2)

        self.assertFalse(result["moved"])
        self.assertTrue(result["blocked"])
        self.assertEqual(result["blocked_by"], ["left"])
        self.assertNotIn(1, FakeGPIO.instances["CH1"].values)
        self.assertNotIn(1, FakeGPIO.instances["CH3"].values)
        for pwm_dev in FakePWM.instances:
            self.assertTrue(all(d == 0 for d in pwm_dev.history))

    def test_chassis_backward_ignores_front_ir(self):
        hal = self.make_hal(chassis=self.chassis_cfg())
        hal._chassis_driver()
        FakeGPIO.instances["IR_R"].level = 0
        result = hal.chassis_move("backward", speed=0.5, duration=0.1)
        self.assertTrue(result["moved"])
        self.assertFalse(result["blocked"])

    def test_chassis_requires_ir_unless_explicitly_overridden(self):
        hal = self.make_hal(chassis=self.chassis_cfg(ir_left="", ir_right=""))
        with self.assertRaises(HALNotReady) as ctx:
            hal.chassis_move("forward", speed=0.5, duration=0.1)
        self.assertIn("红外", str(ctx.exception))
        self.assertTrue(hal.chassis_move("stop")["stopped"])

        hal2 = self.make_hal(chassis=self.chassis_cfg(
            ir_left="", ir_right="", allow_no_obstacle_sensor=True))
        self.assertTrue(hal2.chassis_move("forward", speed=0.5, duration=0.1)["moved"])

    def test_chassis_without_config_raises_not_ready(self):
        hal = self.make_hal()
        with self.assertRaises(HALNotReady) as ctx:
            hal.chassis_move("stop")
        self.assertIn("chassis", str(ctx.exception))

    def test_chassis_incomplete_config_lists_missing_fields(self):
        hal = self.make_hal(chassis={"ain1": "CH1"})
        with self.assertRaises(HALNotReady) as ctx:
            hal.chassis_move("stop")
        self.assertIn("chassis", str(ctx.exception))
        self.assertIn("pwma_pin", str(ctx.exception))

    def test_chassis_pwm_cannot_reuse_servo_channel(self):
        hal = self.make_hal(chassis=self.chassis_cfg(pwma_pwm=4))
        with self.assertRaises(ValueError) as ctx:
            hal.chassis_move("stop")
        self.assertIn("云台舵机", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
