"""板端硬件抽象层（HAL）。

Agent 侧的 BodyBackend 只依赖这里的方法签名，换板子或换 SDK 只需换 HAL。

- StubHAL：PC 联调用，不碰硬件，按协议回数据；tests/test_device_contract.py 用它
  验证 Agent ↔ 板端的 HTTP 契约。
- MaixHAL：按 MaixPy v4（MaixCAM / AX630C）文档写的真实实现，**未在板上验证**。
  语音（mic.listen / speaker.speak）与 PMOD IO 的 SDK 还没确认，先抛 HALNotReady，
  Agent 侧会按「失败降级」处理；板到后按 firmware/README.md 的清单补齐。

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
    """MaixPy v4 实现（未在板上验证）。

    只实现文档里查得到的部分：摄像头取帧/缩放灰度、舵机 PWM、屏幕显示。
    官方说明松果 CAM 基于 Sipeed MaixCAM2、跑 Ubuntu 22.04，硬件有双麦 + 1W 扬声器、
    六轴 IMU、PMOD 20 IO，并出厂预装 Pose / YOLO；但这些在 MaixPy 里的具体接口
    还没实测，所以下面几路先抛 HALNotReady 或返回空值，见 firmware/README.md。
    """

    SERVO_FREQ = 50

    def __init__(self, cfg):
        from maix import camera, display, err, image, pinmap, pwm

        self._image = image
        self.cfg = cfg
        self.presets = dict(cfg.get("presets") or DEFAULT_PRESETS)
        self.frames_dir = cfg.get("frames_dir", "/root/frames")
        self.base_url = (cfg.get("base_url") or "").rstrip("/")
        os.makedirs(self.frames_dir, exist_ok=True)

        width, height = cfg.get("capture_size", [FRAME_W, FRAME_H])
        self.cam = camera.Camera(width, height)
        self.disp = display.Display()
        self.ptz = ptz_mod.PTZ()
        self.preset = "home"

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

    def speaker_speak(self, text):
        raise HALNotReady("板端语音合成未接入（待确认 MaixPy 音频 SDK）")

    def mic_listen(self, seconds):
        raise HALNotReady("板端麦克风未接入（待确认 MaixPy 音频 SDK）")

    def gpio_write(self, pin, value):
        raise HALNotReady("PMOD IO 未接入（待确认 MaixPy GPIO SDK）")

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
        """端侧轻量模型置信度；模型部署完成前恒为 0，门控退化为运动+事件投票。"""
        return 0.0

    def sound_event(self):
        return False

    def imu_event(self):
        return False
