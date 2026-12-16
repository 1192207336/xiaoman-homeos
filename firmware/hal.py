"""板端硬件抽象层（HAL）。

Agent 侧的 BodyBackend 只依赖这里的方法签名，换板子或换 SDK 只需换 HAL。

- StubHAL：PC 联调用，不碰硬件，按协议回数据；tests/test_device_contract.py 用它
  验证 Agent ↔ 板端的 HTTP 契约。
- MaixHAL：按 MaixPy v4（MaixCAM2 / AX630C）官方 API 文档写的真实实现，**未在板上验证**。
  摄像头、云台 PWM、屏幕、音频（maix.audio Recorder/Player）、IMU（maix.ext_dev.imu）、
  预装 YOLO 检测（maix.nn）、GPIO 都按文档签名写；板上没有 TTS/ASR，播报与听写走
  config.json 里配置的 OpenAI 兼容端点，未配置时抛 HALNotReady，Agent 侧按失败降级。
  板到后按 firmware/README.md 的清单逐条实测。

帧的 path 一律给可下载的 URL（http://<板>/frames/<文件名>），
Agent 侧 DeviceBackend 把帧下载到本地再交给视觉模型。
"""
import os
import time

try:
    from . import ptz as ptz_mod
except ImportError:  # 板上把 firmware/ 里的文件平铺上传时没有包结构
    import ptz as ptz_mod

DEFAULT_PRESETS = {
    "home": (0.0, 0.0),
    "door": (-60.0, 10.0),
    "table": (20.0, -15.0),
    "kitchen": (70.0, 5.0),
    "living": (-20.0, 10.0),
}

FRAME_W = 640
FRAME_H = 480

# 家里实际有的灯位；all 展开成这三路（板端接哪条通道见 firmware/README.md）
LAMP_IDS = ["ceiling", "desk", "floor"]


class HALNotReady(RuntimeError):
    """该能力还没接上板端 SDK。"""


def _now_iso():
    t = time.localtime()
    return "%04d-%02d-%02dT%02d:%02d:%02d" % (t[0], t[1], t[2], t[3], t[4], t[5])


def _stamp():
    t = time.localtime()
    return "%02d%02d%02d" % (t[3], t[4], t[5])


def _frame_entry(name, preset, base_url):
    return {
        "id": name[:-4],
        "path": "%s/frames/%s" % (base_url, name),
        "preset": preset,
        "ts": _now_iso(),
        "w": FRAME_W,
        "h": FRAME_H,
    }


class StubHAL:
    """假设备：按协议回数据，不动硬件。帧写成真 JPEG（PC 上有 Pillow 时）。"""

    def __init__(self, frames_dir, base_url, presets=None):
        self.frames_dir = frames_dir
        self.base_url = base_url.rstrip("/")
        self.presets = dict(presets or DEFAULT_PRESETS)
        self.ptz = ptz_mod.PTZ()
        self.preset = "home"
        self.speeches = []
        self.screens = []
        self.gpio = {}
        self.lamps = {lid: "off" for lid in LAMP_IDS}
        self.lamp_log = []
        self.utterance = ""
        self.faults = set()
        self.gray = bytes([100] * (32 * 24))  # 门控输入，测试里可改
        self.sound = False
        self.imu = False
        os.makedirs(self.frames_dir, exist_ok=True)

    # ---- 前置检查 ----
    def check_precondition(self, name):
        if name == "ptz_ready":
            return "ptz_stuck" not in self.faults
        if name == "cloud_online":
            return "cloud_offline" not in self.faults
        return True

    # ---- 身体 ----
    def ptz_goto(self, preset):
        if preset not in self.presets:
            raise ValueError("未知机位 %s" % preset)
        if "ptz_stuck" in self.faults:
            raise RuntimeError("云台堵转，舵机无响应")
        yaw, pitch = self.presets[preset]
        plan = self.ptz.plan_move(yaw, pitch)
        self.ptz.commit(plan)
        self.preset = preset
        return {"yaw": plan["to"]["yaw"], "pitch": plan["to"]["pitch"],
                "elapsed_s": plan["elapsed_s"]}

    def ptz_move(self, yaw, pitch, speed=1.0):
        if "ptz_stuck" in self.faults:
            raise RuntimeError("云台堵转，舵机无响应")
        plan = self.ptz.plan_move(yaw, pitch)
        self.ptz.commit(plan)
        return {"yaw": plan["to"]["yaw"], "pitch": plan["to"]["pitch"],
                "elapsed_s": plan["elapsed_s"]}

    def camera_capture(self, preset, burst=1):
        if "camera_off" in self.faults:
            raise RuntimeError("摄像头无响应")
        target = preset or self.preset
        if target != self.preset:
            self.ptz_goto(target)
        frames = []
        for i in range(burst):
            name = "%s-%s-%d.jpg" % (_stamp(), target, i)
            self._write_frame(os.path.join(self.frames_dir, name), target, i)
            frames.append(_frame_entry(name, target, self.base_url))
        return {"frames": frames, "preset": target}

    def _write_frame(self, path, preset, index):
        try:
            from PIL import Image, ImageDraw
        except ImportError:
            with open(path, "wb") as fh:
                fh.write(b"STUB-FRAME")
            return
        img = Image.new("RGB", (FRAME_W, FRAME_H), (40, 44, 52))
        ImageDraw.Draw(img).text((16, 16), "STUB %s #%d" % (preset, index), fill=(230, 230, 230))
        img.save(path, quality=85)

    def screen_show(self, title, body, buttons):
        self.screens.append({"title": title, "body": body, "buttons": list(buttons)})
        return {"rendered": True}

    def speaker_speak(self, text):
        self.speeches.append(text)
        return {"ok": True}

    def mic_listen(self, seconds):
        if "mic_dead" in self.faults:
            raise RuntimeError("麦克风无响应")
        text = self.utterance
        self.utterance = ""
        return {"text": text, "confidence": 0.9 if text else 0.0}

    def gpio_write(self, pin, value):
        self.gpio[pin] = value
        return {"ok": True}

    def lamp_set(self, lamp, state):
        if "lamp_offline" in self.faults:
            raise RuntimeError("灯控网关离线")
        targets = list(LAMP_IDS) if lamp == "all" else [lamp]
        for lid in targets:
            self.lamps[lid] = state
        self.lamp_log.append({"lamp": lamp, "state": state, "targets": targets})
        return {"applied": True, "targets": targets}

    # ---- 端侧门控输入 ----
    def small_gray(self, w=32, h=24):
        return self.gray, None

    def detect(self, img):
        return 0.0

    def sound_event(self):
        return self.sound

    def imu_event(self):
        return self.imu


class MaixHAL:
    """MaixPy v4 实现（按官方 API 文档写，未在板上验证）。

    摄像头取帧/缩放灰度、舵机 PWM、屏幕显示、音频（maix.audio）、IMU（maix.ext_dev.imu）、
    预装 YOLO 检测（maix.nn）、GPIO（maix.peripheral.gpio）、灯光网关（HTTP）都在这里。
    外部依赖靠 config.json 开关：tts_url / asr_url / lamp_gateway / detect_model /
    gpio_pins；没配或设备读不到时明确报错或关闭那一路门控投票，不假装成功。
    """

    SERVO_FREQ = 50

    def __init__(self, cfg):
        from maix import camera, display, err, image, pinmap, pwm

        self._image = image
        self._err = err
        self.cfg = cfg
        self.presets = dict(cfg.get("presets") or DEFAULT_PRESETS)
        self.frames_dir = cfg.get("frames_dir", "/root/frames")
        self.audio_dir = cfg.get("audio_dir", "/root/audio")
        self.base_url = (cfg.get("base_url") or "").rstrip("/")
        os.makedirs(self.frames_dir, exist_ok=True)
        os.makedirs(self.audio_dir, exist_ok=True)

        width, height = cfg.get("capture_size", [FRAME_W, FRAME_H])
        self.cam = camera.Camera(width, height)
        self.disp = display.Display()
        self.ptz = ptz_mod.PTZ()
        self.preset = "home"
        self._gpios = {}
        self._sound = None
        self._sound_ok = True
        self._imu = None
        self._imu_ok = True
        self._detector = None
        self._detect_ok = True

        servo = cfg.get("servo") or {}
        self._pwm = {}
        for axis in ("yaw", "pitch"):
            pin = servo.get("%s_pin" % axis, "A19")
            pwm_id = int(servo.get("%s_pwm" % axis, 7))
            err.check_raise(pinmap.set_pin_function(pin, "PWM%d" % pwm_id),
                            "set pinmap failed: %s" % pin)
            self._pwm[axis] = pwm.PWM(pwm_id, freq=self.SERVO_FREQ,
                                      duty=self._duty(ptz_mod.PULSE_MIN_US), enable=True)

    @staticmethod
    def _duty(pulse_us):
        """50Hz 下脉宽微秒 → 占空比百分比（500µs=2.5%，2500µs=12.5%）。"""
        return pulse_us / (ptz_mod.PERIOD_US / 100.0)

    def _write_pulse(self, channel, pulse_us):
        self._pwm[channel].duty(self._duty(pulse_us))

    def _sleep(self, seconds):
        from maix import time as maix_time

        maix_time.sleep_ms(int(seconds * 1000))

    # ---- 前置检查 ----
    def check_precondition(self, name):
        if name == "ptz_ready":
            return not self.ptz.busy
        return True

    # ---- 身体 ----
    def ptz_goto(self, preset):
        if preset not in self.presets:
            raise ValueError("未知机位 %s" % preset)
        yaw, pitch = self.presets[preset]
        plan = self.ptz.plan_move(yaw, pitch)
        self.ptz.apply(plan, self._write_pulse, sleep=self._sleep)
        self.preset = preset
        return {"yaw": plan["to"]["yaw"], "pitch": plan["to"]["pitch"],
                "elapsed_s": plan["elapsed_s"]}

    def ptz_move(self, yaw, pitch, speed=1.0):
        plan = self.ptz.plan_move(yaw, pitch)
        self.ptz.apply(plan, self._write_pulse, sleep=self._sleep)
        return {"yaw": plan["to"]["yaw"], "pitch": plan["to"]["pitch"],
                "elapsed_s": plan["elapsed_s"]}

    def camera_capture(self, preset, burst=1):
        target = preset or self.preset
        if target != self.preset:
            self.ptz_goto(target)
        frames = []
        for i in range(burst):
            img = self.cam.read()
            name = "%s-%s-%d.jpg" % (_stamp(), target, i)
            img.save(os.path.join(self.frames_dir, name))
            frames.append(_frame_entry(name, target, self.base_url))
        return {"frames": frames, "preset": target}

    def screen_show(self, title, body, buttons):
        img = self._image.Image(self.disp.width(), self.disp.height(),
                                self._image.Format.FMT_RGB888)
        img.draw_string(8, 8, title, color=(255, 255, 255), scale=2)
        img.draw_string(8, 48, body, color=(200, 200, 200), scale=1)
        if buttons:
            img.draw_string(8, self.disp.height() - 32, " / ".join(buttons),
                            color=(120, 220, 120), scale=2)
        self.disp.show(img)
        return {"rendered": True}

    @staticmethod
    def _http(url, data, headers, timeout=20):
        import urllib.request

        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()

    def _post_json(self, url, payload, api_key=""):
        import json

        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = "Bearer " + api_key
        return self._http(url, json.dumps(payload).encode("utf-8"), headers)

    def _audio_path(self, prefix, suffix):
        return os.path.join(self.audio_dir, "%s-%s-%d%s"
                            % (prefix, _stamp(), int(time.time() * 1000) % 1000, suffix))

    @staticmethod
    def _wav_duration(path):
        import wave

        try:
            with wave.open(path, "rb") as wf:
                rate = wf.getframerate() or 0
                return wf.getnframes() / float(rate) if rate else 0.0
        except Exception:
            return 0.0

    @classmethod
    def _play_file(cls, path):
        from maix import audio

        player = audio.Player(path=path)
        player.play()
        seconds = cls._wav_duration(path)
        if seconds > 0:
            time.sleep(min(seconds, 30.0))

    def speaker_speak(self, text):
        """文本 → 官方 TTS（OpenAI 兼容 /audio/speech）→ 板上 Player 播报。"""
        url = (self.cfg.get("tts_url") or "").strip()
        if not url:
            raise HALNotReady("板端语音播报未接入（config.json 缺 tts_url）")
        payload = {"model": self.cfg.get("tts_model", "VoxCPM2"), "input": text,
                   "response_format": self.cfg.get("tts_format", "wav")}
        voice = self.cfg.get("tts_voice")
        if voice:
            payload["voice"] = voice
        data = self._post_json(url, payload, self.cfg.get("tts_api_key", ""))
        if not data:
            raise RuntimeError("语音合成返回空音频")
        path = self._audio_path("tts", "." + payload["response_format"])
        with open(path, "wb") as fh:
            fh.write(data)
        self._play_file(path)
        return {"ok": True, "path": path, "bytes": len(data)}

    def mic_listen(self, seconds):
        """板上录音 → 官方 ASR（OpenAI 兼容 /audio/transcriptions）→ 文本。"""
        url = (self.cfg.get("asr_url") or "").strip()
        if not url:
            raise HALNotReady("板端语音识别未接入（config.json 缺 asr_url）")
        from maix import audio

        sample_rate = int(self.cfg.get("audio_sample_rate", 16000))
        path = self._audio_path("mic", ".wav")
        rec = audio.Recorder(path=path, sample_rate=sample_rate,
                             format=audio.Format.FMT_S16_LE, channel=1)
        rec.record(int(float(seconds) * 1000))
        rec.finish()
        text = self._transcribe(path, url)
        # ASR 端点不返回置信度，这里不给编造的数字；调用方只看 text
        return {"text": text, "confidence": 0.0, "path": path}

    def _transcribe(self, path, url):
        import json

        boundary = "----xiaoman%s" % os.urandom(8).hex()
        with open(path, "rb") as fh:
            audio_bytes = fh.read()
        chunks = []
        model = (self.cfg.get("asr_model") or "").strip()
        if model:
            chunks.append(("--%s\r\nContent-Disposition: form-data; name=\"model\"\r\n\r\n%s\r\n"
                           % (boundary, model)).encode("utf-8"))
        chunks.append(("--%s\r\nContent-Disposition: form-data; name=\"file\"; "
                       "filename=\"mic.wav\"\r\nContent-Type: audio/wav\r\n\r\n"
                       % boundary).encode("utf-8"))
        body = b"".join(chunks) + audio_bytes + ("\r\n--%s--\r\n" % boundary).encode("utf-8")
        headers = {"Content-Type": "multipart/form-data; boundary=%s" % boundary}
        key = self.cfg.get("asr_api_key", "")
        if key:
            headers["Authorization"] = "Bearer " + key
        raw = self._http(url, body, headers, timeout=30)
        try:
            data = json.loads(raw.decode("utf-8"))
        except ValueError:
            raise RuntimeError("语音识别返回的不是 JSON")
        return (data.get("text") or "").strip()

    def gpio_write(self, pin, value):
        """PMOD IO 输出：pin 是工具层编号，板上丝印引脚在 config.json 的 gpio_pins 里映射。"""
        mapping = self.cfg.get("gpio_pins") or {}
        name = mapping.get(str(pin)) or mapping.get(pin)
        if not name:
            raise HALNotReady("PMOD IO 引脚未配置（config.json 的 gpio_pins 缺 %s）" % pin)
        if name not in self._gpios:
            from maix import gpio, pinmap

            self._err.check_raise(pinmap.set_pin_function(name, "GPIO" + name),
                                  "set pinmap failed: %s" % name)
            self._gpios[name] = gpio.GPIO(name, gpio.Mode.OUT)
        self._gpios[name].value(1 if int(value) else 0)
        return {"ok": True, "pin": name, "value": int(value)}

    def lamp_set(self, lamp, state):
        """灯不是板子自己点的，走局域网网关：米家 / Home Assistant / 红外桥。

        板上跑 Ubuntu 22.04，这里用 HTTP 调网关；未配 lamp_gateway 时明确报
        未接入，由 Agent 侧按失败降级处理。
        """
        gateway = (self.cfg.get("lamp_gateway") or "").rstrip("/")
        if not gateway:
            raise HALNotReady("灯光控制通道未接入（config.json 缺 lamp_gateway）")
        import json
        import urllib.request

        url = "%s/lamp/%s/%s" % (gateway, lamp, state)
        req = urllib.request.Request(url, data=json.dumps({"lamp": lamp, "state": state})
                                     .encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            resp.read()
        return {"applied": True, "via": url}

    # ---- 端侧门控输入 ----
    def small_gray(self, w=32, h=24):
        img = self.cam.read()
        gray = img.resize(w, h).to_format(self._image.Format.FMT_GRAYSCALE)
        return bytes(gray.to_bytes()), img

    def detect(self, img):
        """门控第三路：板上预装/放到板上的 YOLO（MUD 模型），取最高置信度。

        未配 detect_model 或加载/推理失败时返回 0 并关闭这一路，不阻断门控主循环。
        """
        if img is None or not self._detect_ok:
            return 0.0
        try:
            if self._detector is None:
                model_path = (self.cfg.get("detect_model") or "").strip()
                if not model_path:
                    self._detect_ok = False
                    return 0.0
                from maix import nn

                backend = self.cfg.get("detect_backend", "yolov5")
                cls = {"yolov5": nn.YOLOv5, "yolo11": nn.YOLO11,
                       "yolov8": nn.YOLOv8}.get(backend, nn.YOLOv5)
                self._detector = cls(model_path)
            objects = self._detector.detect(img, conf_th=float(self.cfg.get("detect_conf_th", 0.3)))
            return max([float(o.score) for o in objects] or [0.0])
        except Exception:
            self._detect_ok = False
            self._detector = None
            return 0.0

    def sound_event(self):
        """门控事件路之一：非阻塞录一小段 PCM，峰值过阈值算突发响声；读不到就关掉这一路。"""
        if not self._sound_ok:
            return False
        try:
            if self._sound is None:
                from maix import audio

                self._sound = audio.Recorder(sample_rate=16000, format=audio.Format.FMT_S16_LE,
                                             channel=1, block=False)
                self._sound.reset(True)
            pcm = self._sound.record(100)
            raw = pcm.to_bytes() if hasattr(pcm, "to_bytes") else bytes(pcm or b"")
            if len(raw) < 2:
                return False
            import array

            samples = array.array("h")
            samples.frombytes(raw[: len(raw) - (len(raw) % 2)])
            peak = max(max(samples), -min(samples))
            return peak >= int(self.cfg.get("sound_peak_threshold", 6000))
        except Exception:
            self._sound_ok = False
            return False

    def imu_event(self):
        """门控事件路之一：加速度模长偏离 1g 超过阈值算震动；读不到就关掉这一路。"""
        if not self._imu_ok:
            return False
        try:
            if self._imu is None:
                from maix import ext_dev

                self._imu = ext_dev.imu.IMU(self.cfg.get("imu_driver", "default"))
            acc = self._imu.read()[:3]
            norm = (acc[0] ** 2 + acc[1] ** 2 + acc[2] ** 2) ** 0.5
            return abs(norm - 1.0) >= float(self.cfg.get("imu_acc_threshold", 0.35))
        except Exception:
            self._imu_ok = False
            return False
