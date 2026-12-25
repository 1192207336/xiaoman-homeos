"""板端硬件抽象层（HAL）。

Agent 侧的 BodyBackend 只依赖这里的方法签名，换板子或换 SDK 只需换 HAL。

- StubHAL：PC 联调用，不碰硬件，按协议回数据；tests/test_device_contract.py 用它
  验证 Agent ↔ 板端的 HTTP 契约。
- MaixHAL：MaixPy v4（MaixCAM2 / AX630C）真实实现；2026-12-21 起在实板上逐项核对：
  摄像头、屏幕（中文思源黑体）、maix.audio 录音/播放、IMU、预装 YOLO、PWM 通道已实测；
  板上没有自带 TTS/ASR：播报优先用 config.json 的 OpenAI 兼容 tts_url；没配时按
  prerecorded_tts 映射播放随仓库附带的预录音频（如吃药提醒）；两者都没有时抛
  HALNotReady，Agent 侧按失败降级。

帧的 path 一律给可下载的 URL（http://<板>/frames/<文件名>），
Agent 侧 DeviceBackend 把帧下载到本地再交给视觉模型。
"""
import os
import threading
import time

try:
    from . import chassis as chassis_mod
    from . import ptz as ptz_mod
except ImportError:  # 板上把 firmware/ 里的文件平铺上传时没有包结构
    import chassis as chassis_mod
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

# 未配置 tts_url 时可用的本地预录音频（文件名相对 audio_assets_dir）
DEFAULT_PRERECORDED_TTS = {
    "提醒你：该吃药了。": "med_reminder.wav",
}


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
        self.wavs = []
        self.screens = []
        self.gpio = {}
        self.lamps = {lid: "off" for lid in LAMP_IDS}
        self.lamp_log = []
        self.utterance = ""
        self.faults = set()
        self.gray = bytes([100] * (32 * 24))  # 门控输入，测试里可改
        self.sound = False
        self.imu = False
        self.robot = {"x": 0.0, "y": 0.0, "heading": 0.0}
        self.chassis_sensors = {"left": False, "right": False}
        self.chassis_log = []
        self.ui_events = []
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

    def screen_show(self, title, body, buttons, image=None, bbox=None, label="",
                    theme="dark"):
        self.screens.append({"title": title, "body": body, "buttons": list(buttons),
                             "image": image, "bbox": list(bbox) if bbox else [],
                             "label": label, "theme": theme})
        return {"rendered": True, "image": bool(image), "theme": theme}

    def ui_wait_confirm(self, timeout=15.0, buttons=None, allow_imu=True):
        """假设备：测试前往 ui_events 塞按下事件，没塞就按超时返回。"""
        if self.ui_events:
            event = dict(self.ui_events.pop(0))
            labels = list(buttons or [])
            button = str(event.get("button", ""))
            source = str(event.get("source", "touch"))
            if "confirmed" in event:
                confirmed = bool(event["confirmed"])
            elif source == "imu":
                confirmed = True
            else:
                confirmed = not labels or button == labels[0]
            return {"confirmed": confirmed, "source": source, "button": button,
                    "x": int(event.get("x", 0)), "y": int(event.get("y", 0)),
                    "elapsed_s": float(event.get("elapsed_s", 0.0)), "timed_out": False}
        return {"confirmed": False, "source": "timeout", "button": "",
                "x": 0, "y": 0, "elapsed_s": 0.0, "timed_out": True}

    def speaker_speak(self, text):
        self.speeches.append(text)
        return {"ok": True}

    def speaker_play_wav(self, wav):
        if not wav:
            raise ValueError("空音频")
        self.wavs.append(bytes(wav))
        return {"ok": True, "bytes": len(wav), "mode": "voxcpm2_online"}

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

    def chassis_move(self, direction, speed=0.5, duration=0.5):
        if direction not in chassis_mod.DIRECTIONS:
            raise ValueError("未知底盘方向 %r" % direction)
        if direction == "stop":
            return {"direction": "stop", "speed": 0.0, "duration": 0.0, "elapsed_s": 0.0,
                    "moved": False, "blocked": False, "blocked_by": [],
                    "obstacles": dict(self.chassis_sensors), "stopped": True}
        if "chassis_stuck" in self.faults:
            raise RuntimeError("底盘电机无响应")
        speed = float(speed)
        duration = float(duration)
        if speed <= 0 or duration <= 0:
            raise ValueError("speed 与 duration 必须大于 0")
        if duration > chassis_mod.DEFAULT_MAX_DURATION_S:
            raise ValueError("单次运动最多 %.2f 秒" % chassis_mod.DEFAULT_MAX_DURATION_S)
        if direction == "backward" and duration > chassis_mod.DEFAULT_MAX_BACKWARD_S:
            raise ValueError("倒车单次最多 %.2f 秒" % chassis_mod.DEFAULT_MAX_BACKWARD_S)
        effective = min(speed, chassis_mod.DEFAULT_MAX_SPEED)
        guards_front = direction != "backward"
        sensors = dict(self.chassis_sensors) if guards_front else {"left": False, "right": False}
        blocked_by = [side for side in ("left", "right") if sensors.get(side)] if guards_front else []
        if blocked_by:
            return {"direction": direction, "speed": effective, "duration": duration,
                    "elapsed_s": 0.0, "moved": False, "blocked": True,
                    "blocked_by": blocked_by, "obstacles": sensors, "stopped": True}
        elapsed = duration
        self.chassis_log.append({"direction": direction, "speed": effective,
                                 "duration": duration, "elapsed_s": elapsed,
                                 "blocked": False, "pose": dict(self.robot)})
        return {"direction": direction, "speed": effective, "duration": duration,
                "elapsed_s": elapsed, "moved": True, "blocked": False, "blocked_by": [],
                "obstacles": sensors, "stopped": True}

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
        self.audio_assets_dir = (cfg.get("audio_assets_dir")
                                 or os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets"))
        self.prerecorded = dict(DEFAULT_PRERECORDED_TTS)
        self.prerecorded.update(cfg.get("prerecorded_tts") or {})
        self.base_url = (cfg.get("base_url") or "").rstrip("/")
        os.makedirs(self.frames_dir, exist_ok=True)
        os.makedirs(self.audio_dir, exist_ok=True)

        width, height = cfg.get("capture_size", [FRAME_W, FRAME_H])
        self.cam = camera.Camera(width, height)
        self.disp = None  # 懒打开：launcher 占用显示时 display.Display() 会抛 VO init failed
        self.ptz = ptz_mod.PTZ()
        self.preset = "home"
        self._gpios = {}
        self._sound = None
        self._sound_ok = True
        self._imu = None
        self._imu_ok = True
        self._touch = None
        self._touch_ok = True
        self._touch_failures = 0
        self._detector = None
        self._detect_ok = True
        self._font = None
        self._font_checked = False
        self._font_path = (cfg.get("screen_font")
                           or "/maixapp/share/font/SourceHanSansCN-Regular.otf")
        self._font_size = int(cfg.get("screen_font_size", 24))
        self._chassis = None
        self._chassis_inputs = {}
        self._chassis_pwm = {}
        # 门控线程与 HTTP 工具服务共用同一个 MaixHAL，摄像头/云台/音频/屏幕都要串行访问
        self._lock = threading.RLock()

        servo = cfg.get("servo") or {}
        self._pwm = {}
        self._servo_pwm_ids = set()
        defaults = {"yaw": ("B2", 4, ptz_mod.YAW_LIMIT, self.ptz.yaw),
                    "pitch": ("B3", 5, ptz_mod.PITCH_LIMIT, self.ptz.pitch)}
        for axis, (pin_default, pwm_default, limit, angle) in defaults.items():
            pin = servo.get("%s_pin" % axis, pin_default)
            pwm_id = int(servo.get("%s_pwm" % axis, pwm_default))
            self._servo_pwm_ids.add(pwm_id)
            err.check_raise(pinmap.set_pin_function(pin, "PWM%d" % pwm_id),
                            "set pinmap failed: %s" % pin)
            # 上电先停在当前角度（home=中位 1500µs），别直接打到 500µs 限位
            home_pulse = ptz_mod.angle_to_pulse_us(angle, limit)
            self._pwm[axis] = pwm.PWM(pwm_id, freq=self.SERVO_FREQ,
                                      duty=self._duty(home_pulse), enable=True)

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
        with self._lock:
            plan = self.ptz.plan_move(yaw, pitch)
            self.ptz.apply(plan, self._write_pulse, sleep=self._sleep)
            self.preset = preset
        return {"yaw": plan["to"]["yaw"], "pitch": plan["to"]["pitch"],
                "elapsed_s": plan["elapsed_s"]}

    def ptz_move(self, yaw, pitch, speed=1.0):
        with self._lock:
            plan = self.ptz.plan_move(yaw, pitch)
            self.ptz.apply(plan, self._write_pulse, sleep=self._sleep)
        return {"yaw": plan["to"]["yaw"], "pitch": plan["to"]["pitch"],
                "elapsed_s": plan["elapsed_s"]}

    def camera_capture(self, preset, burst=1):
        target = preset or self.preset
        with self._lock:
            if target != self.preset:
                self.ptz_goto(target)
            frames = []
            for i in range(burst):
                img = self.cam.read()
                name = "%s-%s-%d.jpg" % (_stamp(), target, i)
                img.save(os.path.join(self.frames_dir, name))
                frames.append(_frame_entry(name, target, self.base_url))
        return {"frames": frames, "preset": target}

    def _rgb(self, r, g, b):
        return self._image.Color.from_rgb(r, g, b)

    def _screen_font(self):
        """板上系统自带思源黑体，默认字体只有英文；加载失败则退回默认字体。"""
        if self._font_checked:
            return self._font
        self._font_checked = True
        if not os.path.exists(self._font_path):
            return None
        try:
            self._err.check_raise(
                self._image.load_font("cjk", self._font_path, size=self._font_size),
                "load_font failed: %s" % self._font_path)
            self._font = "cjk"
        except Exception:
            self._font = None
        return self._font

    def _display(self):
        """首帧显示时才初始化屏幕；系统 launcher 占着显示时给出可操作的报错。"""
        if self.disp is not None:
            return self.disp
        from maix import display

        try:
            self.disp = display.Display()
        except Exception as e:
            raise RuntimeError("屏幕不可用（launcher 占用显示时先 systemctl stop launcher）：%s" % e)
        return self.disp

    @staticmethod
    def _wrap_text(text, max_chars, max_lines=6):
        lines = []
        for para in str(text).splitlines() or [""]:
            para = para.strip()
            if not para:
                continue
            while para and len(lines) < max_lines:
                lines.append(para[:max_chars])
                para = para[max_chars:]
            if len(lines) >= max_lines:
                break
        return lines or [""]

    @staticmethod
    def _norm_bbox(bbox):
        """把归一化 bbox 转成 (x, y, w, h) 并夹到画面内；兼容 0–1000 与 xyxy。"""
        if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            return None
        try:
            vals = [float(v) for v in bbox]
        except (TypeError, ValueError):
            return None
        if max(vals) > 1.0:
            vals = [v / 1000.0 for v in vals]
        x, y, w, h = vals
        if x + w > 1.0001 or y + h > 1.0001:
            if w > x and h > y:
                w, h = w - x, h - y
        x = min(1.0, max(0.0, x))
        y = min(1.0, max(0.0, y))
        w = min(1.0 - x, max(0.0, w))
        h = min(1.0 - y, max(0.0, h))
        if w <= 0 or h <= 0:
            return None
        return x, y, w, h

    def _render_frame_screen(self, disp, title, body, image, bbox, label, font, extra,
                             theme="dark"):
        img = self._image.load(image)
        if img is None:
            return None
        width, height = disp.width(), disp.height()
        if img.width() != width or img.height() != height:
            img = img.resize(width, height, self._image.Fit.FIT_FILL)
        max_chars = max(8, (width - 32) // max(12, self._font_size))
        colors = self._theme_colors(theme)
        bar_h = 104 if body else 60
        # 顶部信息条不透明，保证标题/结论清晰且不压住下方红框
        img.draw_rect(0, 0, width, bar_h, color=self._rgb(*colors["bg"]), thickness=-1)
        img.draw_string(16, 10, str(title)[:max_chars], color=self._rgb(*colors["title"]),
                        scale=1, **extra)
        if body:
            img.draw_string(16, 64, self._wrap_text(body, max_chars, max_lines=1)[0],
                            color=self._rgb(*colors["body"]), scale=1, **extra)
        box_px = []
        box = self._norm_bbox(bbox)
        if box:
            bx, by, bw, bh = box
            x0 = max(0, min(width - 1, int(round(bx * width))))
            y0 = max(0, min(height - 1, int(round(by * height))))
            x1 = max(x0 + 1, min(width - 1, int(round((bx + bw) * width))))
            y1 = max(y0 + 1, min(height - 1, int(round((by + bh) * height))))
            box_px = [x0, y0, x1 - x0, y1 - y0]
            img.draw_rect(x0, y0, x1 - x0, y1 - y0, color=self._rgb(255, 32, 32),
                          thickness=5)
            if label:
                text = str(label)[:max_chars]
                pill_w = min(width - x0, 16 + len(text) * self._font_size)
                pill_h = 36
                ly = y0 - pill_h if y0 >= pill_h else min(height - pill_h, y0 + 4)
                img.draw_rect(x0, ly, pill_w, pill_h, color=self._rgb(190, 24, 24),
                              thickness=-1)
                img.draw_string(x0 + 8, ly + 2, text, color=self._rgb(255, 255, 255),
                                scale=1, **extra)
        disp.show(img)
        return {"rendered": True, "image": True, "bbox_px": box_px, "theme": theme}

    _THEMES = {
        "dark": {"bg": (16, 24, 38), "title": (255, 255, 255), "body": (205, 214, 225),
                 "primary": (32, 120, 64), "secondary": (95, 104, 115),
                 "button_fg": (255, 255, 255)},
        "ok": {"bg": (12, 104, 58), "title": (255, 255, 255), "body": (226, 255, 236),
               "primary": (46, 170, 92), "secondary": (95, 104, 115),
               "button_fg": (255, 255, 255)},
        "danger": {"bg": (158, 24, 30), "title": (255, 255, 255), "body": (255, 232, 232),
                   "primary": (110, 30, 34), "secondary": (95, 104, 115),
                   "button_fg": (255, 255, 255)},
        "warn": {"bg": (150, 100, 12), "title": (255, 255, 255), "body": (255, 246, 220),
                 "primary": (186, 128, 24), "secondary": (95, 104, 115),
                 "button_fg": (255, 255, 255)},
    }

    @classmethod
    def _theme_colors(cls, theme):
        return cls._THEMES.get(str(theme or "dark"), cls._THEMES["dark"])

    def _draw_buttons(self, img, width, height, buttons, colors, extra):
        """底部大按钮：两个按钮左右平分，左键主操作、右键次操作，方便手指点按。"""
        margin, gap, btn_h = 12, 12, 92
        n = len(buttons)
        usable = width - 2 * margin - (n - 1) * gap
        btn_w = max(60, usable // n)
        top = height - btn_h - 16
        cw = max(12, self._font_size)
        for i, label in enumerate(buttons):
            x = margin + i * (btn_w + gap)
            color = colors["primary"] if i == 0 else colors["secondary"]
            img.draw_rect(x, top, btn_w, btn_h, color=self._rgb(*color), thickness=-1)
            max_by_width = max(2, (btn_w - 16) // cw)
            text = str(label)[:min(8, max_by_width)]
            tx = x + max(8, (btn_w - len(text) * cw) // 2)
            ty = top + max(6, (btn_h - cw) // 2)
            img.draw_string(tx, ty, text, color=self._rgb(*colors["button_fg"]),
                            scale=1, **extra)

    def screen_show(self, title, body, buttons, image=None, bbox=None, label="",
                    theme="dark"):
        with self._lock:
            disp = self._display()
            font = self._screen_font()
            extra = {"font": font} if font else {}
            colors = self._theme_colors(theme)
            # 找到目标时展示固定机位原图，红框圈出模型证据区域
            if image and os.path.exists(image):
                try:
                    rendered = self._render_frame_screen(disp, title, body, image,
                                                         bbox, label, font, extra, theme=theme)
                except Exception:
                    rendered = None
                if rendered is not None:
                    return rendered
            # 显式填背景：不指定颜色时缓冲区可能残留上一帧画面，出现花屏或偏色
            bg = self._rgb(*colors["bg"])
            img = self._image.Image(disp.width(), disp.height(),
                                    self._image.Format.FMT_RGB888, bg)
            max_chars = max(8, (disp.width() - 32) // max(12, self._font_size))
            img.draw_string(16, 20, str(title)[:max_chars], color=self._rgb(*colors["title"]),
                            scale=1, **extra)
            labels = [str(b)[:8] for b in (buttons or [])][:3]
            line_h = 38
            button_top = disp.height() - 118 if labels else disp.height() - 44
            max_lines = max(2, (button_top - 84) // line_h) if labels else 6
            for i, line in enumerate(self._wrap_text(body, max_chars, max_lines=max_lines)):
                img.draw_string(16, 84 + i * line_h, line, color=self._rgb(*colors["body"]),
                                scale=1, **extra)
            if labels:
                self._draw_buttons(img, disp.width(), disp.height(), labels, colors, extra)
            disp.show(img)
        return {"rendered": True, "image": False, "theme": theme}

    def _touch_state(self):
        if not self._touch_ok:
            return None
        try:
            with self._lock:
                if self._touch is None:
                    from maix import touchscreen

                    self._touch = touchscreen.TouchScreen()
                values = list(self._touch.read() or [])
        except Exception as e:
            with self._lock:
                self._touch = None
                self._touch_failures += 1
                if self._touch_failures == 1:
                    print("[hal] touch read failed, retrying: %r" % (e,), flush=True)
                # 瞬时读失败不能把触摸永久判死；连续失败约 1 秒才关闭这一路
                if self._touch_failures >= 30:
                    self._touch_ok = False
            return None
        self._touch_failures = 0
        if len(values) < 3:
            return None
        try:
            return int(values[0]), int(values[1]), bool(int(values[2]))
        except (TypeError, ValueError):
            return None

    def _imu_magnitude_g(self):
        if not self._imu_ok:
            return None
        try:
            with self._lock:
                if self._imu is None:
                    from maix import ext_dev

                    self._imu = ext_dev.imu.IMU(self.cfg.get("imu_driver", "default"))
                acc = self._imu.read()[:3]
            return (sum(float(a) ** 2 for a in acc) ** 0.5) / 9.80665
        except Exception:
            self._imu_ok = False
            return None

    def ui_wait_confirm(self, timeout=15.0, buttons=None, allow_imu=True):
        """等用户点屏幕大按钮或轻敲板子；左半屏=主按钮（已服药），右半屏=次按钮。"""
        timeout = max(0.0, min(float(timeout), 60.0))
        labels = [str(b)[:8] for b in (buttons or [])][:2]
        start = time.time()
        settle = min(float(self.cfg.get("ui_settle_s", 0.15)), timeout)
        drain_until = start + settle
        while time.time() < drain_until:
            self._touch_state()
            time.sleep(0.01)
        threshold = float(self.cfg.get("imu_knock_threshold", 0.25))
        baseline = self._imu_magnitude_g() if allow_imu else None
        width = 640
        try:
            width = int(self._display().width())
        except Exception:
            pass
        while True:
            elapsed = time.time() - start
            state = self._touch_state()
            if state and state[2]:
                x, y, _pressed = state
                if len(labels) <= 1:
                    idx = 0
                else:
                    idx = 0 if x < width / 2.0 else 1
                button = labels[idx] if idx < len(labels) else ""
                confirmed = (idx == 0) if labels else True
                return {"confirmed": confirmed, "source": "touch", "button": button,
                        "x": x, "y": y, "elapsed_s": round(elapsed, 2),
                        "timed_out": False}
            if allow_imu and baseline is not None:
                mag = self._imu_magnitude_g()
                if mag is not None and abs(mag - baseline) >= threshold:
                    button = labels[0] if labels else "confirm"
                    return {"confirmed": True, "source": "imu", "button": button,
                            "x": 0, "y": 0, "elapsed_s": round(elapsed, 2),
                            "timed_out": False,
                            "acc_delta": round(abs(mag - baseline), 3)}
            if elapsed >= timeout:
                return {"confirmed": False, "source": "timeout", "button": "",
                        "x": 0, "y": 0, "elapsed_s": round(elapsed, 2),
                        "timed_out": True}
            time.sleep(0.03)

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

    def _audio_volume(self):
        try:
            return max(0, min(100, int(self.cfg.get("audio_volume", 50))))
        except (TypeError, ValueError):
            return 50

    def _play_file(self, path):
        volume = self._audio_volume()
        if volume <= 0:
            return False
        from maix import audio

        player = audio.Player(path=path)
        try:
            player.volume(volume)
        except Exception:
            pass
        self._err.check_raise(player.play(), "板端音频播放失败")
        seconds = self._wav_duration(path)
        if seconds > 0:
            time.sleep(min(seconds, 30.0))
        return True

    def _prerecorded_path(self, text):
        entry = self.prerecorded.get(text)
        if not entry:
            return None
        path = str(entry)
        candidates = [path] if os.path.isabs(path) else [
            os.path.join(self.audio_assets_dir, path),
            os.path.join(self.audio_dir, path),
        ]
        for candidate in candidates:
            if os.path.isfile(candidate):
                return candidate
        return None

    def speaker_speak(self, text):
        """配了 tts_url 走 OpenAI 兼容 TTS；没配时用预录音频兜底（如吃药提醒）。"""
        url = (self.cfg.get("tts_url") or "").strip()
        if not url:
            prerecorded = self._prerecorded_path(text)
            if not prerecorded:
                raise HALNotReady("板端语音播报未接入（config.json 缺 tts_url，且没有匹配的预录音频）")
            with self._lock:
                played = self._play_file(prerecorded)
            return {"ok": True, "path": prerecorded, "bytes": os.path.getsize(prerecorded),
                    "mode": "prerecorded", "muted": played is False}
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
        with self._lock:
            played = self._play_file(path)
        return {"ok": True, "path": path, "bytes": len(data), "mode": "tts",
                "muted": played is False}

    def speaker_play_wav(self, wav):
        """播放 PC 代理 TTS 合成的 WAV（VoxCPM2 经 PC 下发）。"""
        if not wav:
            raise ValueError("空音频")
        data = bytes(wav)
        if not data.startswith(b"RIFF") or data[8:12] != b"WAVE":
            raise ValueError("只支持 WAV 音频")
        path = self._audio_path("tts", ".wav")
        with self._lock:
            with open(path, "wb") as fh:
                fh.write(data)
            played = self._play_file(path)
        return {"ok": True, "path": path, "bytes": len(data), "mode": "voxcpm2_online",
                "muted": played is False}

    @staticmethod
    def _pcm_bytes(pcm):
        if not pcm:
            return b""
        if isinstance(pcm, (bytes, bytearray)):
            return bytes(pcm)
        if hasattr(pcm, "to_bytes"):
            return pcm.to_bytes()
        return bytes(pcm)

    def _mic_recorder(self):
        """MaixCAM2 的音频输入全进程只能初始化一次：门控听取与语音听写共用这一个非阻塞录音器。"""
        with self._lock:
            if self._sound is None:
                from maix import audio

                rate = int(self.cfg.get("audio_sample_rate", 16000))
                self._sound = audio.Recorder(sample_rate=rate,
                                             format=audio.Format.FMT_S16_LE,
                                             channel=1, block=False)
                self._sound.reset(True)
            return self._sound

    def mic_listen(self, seconds):
        """板上录音 → 官方 ASR（OpenAI 兼容 /audio/transcriptions）→ 文本。"""
        url = (self.cfg.get("asr_url") or "").strip()
        if not url:
            raise HALNotReady("板端语音识别未接入（config.json 缺 asr_url）")
        import wave

        sample_rate = int(self.cfg.get("audio_sample_rate", 16000))
        path = self._audio_path("mic", ".wav")
        target = int(float(seconds) * sample_rate * 2)  # 16bit 单声道
        chunks = []
        got = 0
        deadline = time.time() + float(seconds) + 3.0
        with self._lock:
            rec = self._mic_recorder()
            while got < target and time.time() < deadline:
                pcm = self._pcm_bytes(rec.record(100))
                if pcm:
                    chunks.append(pcm)
                    got += len(pcm)
                else:
                    time.sleep(0.02)
            with wave.open(path, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sample_rate)
                wf.writeframes(b"".join(chunks)[:target])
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

    def _gpio_output(self, name):
        if name not in self._gpios:
            from maix import gpio, pinmap

            self._err.check_raise(pinmap.set_pin_function(name, "GPIO" + name),
                                  "set pinmap failed: %s" % name)
            self._gpios[name] = gpio.GPIO(name, gpio.Mode.OUT)
        return self._gpios[name]

    def gpio_write(self, pin, value):
        """PMOD IO 输出：pin 是工具层编号，板上丝印引脚在 config.json 的 gpio_pins 里映射。"""
        mapping = self.cfg.get("gpio_pins") or {}
        name = mapping.get(str(pin)) or mapping.get(pin)
        if not name:
            raise HALNotReady("PMOD IO 引脚未配置（config.json 的 gpio_pins 缺 %s）" % pin)
        self._gpio_output(name).value(1 if int(value) else 0)
        return {"ok": True, "pin": name, "value": int(value)}

    def _chassis_driver(self):
        with self._lock:
            if self._chassis is not None:
                return self._chassis
            cfg = self.cfg.get("chassis") or {}
            if not cfg:
                raise HALNotReady("底盘未接入（config.json 缺 chassis）")
            required = ("ain1", "ain2", "bin1", "bin2",
                        "pwma_pin", "pwma_pwm", "pwmb_pin", "pwmb_pwm")
            missing = [k for k in required if cfg.get(k) in (None, "")]
            if missing:
                raise HALNotReady("底盘配置不完整（config.json 的 chassis 缺 %s）"
                                  % ", ".join(missing))
            from maix import gpio, pinmap, pwm

            pins = {k: cfg[k] for k in ("ain1", "ain2", "bin1", "bin2")}
            for name in pins.values():
                self._gpio_output(name).value(0)
            if cfg.get("stby"):
                self._gpio_output(cfg["stby"]).value(1)
            freq = int(cfg.get("pwm_freq", 1000))
            for axis, pin_key, id_key in (("a", "pwma_pin", "pwma_pwm"),
                                          ("b", "pwmb_pin", "pwmb_pwm")):
                pwm_id = int(cfg[id_key])
                if pwm_id in self._servo_pwm_ids:
                    raise ValueError("chassis PWM%d 已被云台舵机占用" % pwm_id)
                pin = cfg[pin_key]
                self._err.check_raise(pinmap.set_pin_function(pin, "PWM%d" % pwm_id),
                                      "set pinmap failed: %s" % pin)
                self._chassis_pwm[axis] = pwm.PWM(pwm_id, freq=freq, duty=0, enable=True)
            for key in ("ir_left", "ir_right"):
                name = cfg.get(key)
                if not name:
                    continue
                self._err.check_raise(pinmap.set_pin_function(name, "GPIO" + name),
                                      "set pinmap failed: %s" % name)
                self._chassis_inputs[name] = gpio.GPIO(name, gpio.Mode.IN)

            active_low = bool(cfg.get("ir_active_low", True))

            def write_pin(pin, value):
                self._gpio_output(pin).value(int(value))

            def write_duty(axis, duty):
                self._chassis_pwm[axis].duty(max(0.0, min(100.0, float(duty))))

            def read_obstacles():
                out = {}
                for side, key in (("left", "ir_left"), ("right", "ir_right")):
                    name = cfg.get(key)
                    if not name:
                        out[side] = False
                        continue
                    raw = self._chassis_inputs[name].value()
                    raw = 1 if raw is None else int(raw)
                    out[side] = (raw == 0) if active_low else (raw != 0)
                return out

            self._chassis = chassis_mod.TB6612Chassis(
                pins, write_pin, write_duty, read_obstacles, sleep_fn=self._sleep,
                max_speed=float(cfg.get("max_speed", chassis_mod.DEFAULT_MAX_SPEED)),
                max_duration_s=float(cfg.get("max_duration_s",
                                             chassis_mod.DEFAULT_MAX_DURATION_S)),
                max_backward_s=float(cfg.get("max_backward_s",
                                             chassis_mod.DEFAULT_MAX_BACKWARD_S)))
            return self._chassis

    def chassis_move(self, direction, speed=0.5, duration=0.5):
        """二轮底盘小步移动；急停/倒车限时/红外急停都写死在 TB6612Chassis 里。"""
        if direction not in chassis_mod.DIRECTIONS:
            raise ValueError("未知底盘方向 %r" % direction)
        with self._lock:
            cfg = self.cfg.get("chassis") or {}
            if not cfg:
                raise HALNotReady("底盘未接入（config.json 缺 chassis）")
            if direction != "stop":
                ir_ready = bool(cfg.get("ir_left")) and bool(cfg.get("ir_right"))
                if not ir_ready and not cfg.get("allow_no_obstacle_sensor"):
                    raise HALNotReady("底盘红外避障未接入（config.json 的 chassis 缺 "
                                      "ir_left/ir_right）")
            return self._chassis_driver().move(direction, speed, duration)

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
        with self._lock:
            img = self.cam.read()
            gray = img.resize(w, h)
            if gray.format() != self._image.Format.FMT_GRAYSCALE:
                # 已经是灰度图再 to_format 会抛异常（官方 API 文档明确说明）
                gray = gray.to_format(self._image.Format.FMT_GRAYSCALE)
            return bytes(gray.to_bytes()), img

    def detect(self, img):
        """门控第三路：板上预装/放到板上的 YOLO（MUD 模型），取最高置信度。

        未配 detect_model 或加载/推理失败时返回 0 并关闭这一路，不阻断门控主循环。
        """
        if img is None or not self._detect_ok:
            return 0.0
        try:
            with self._lock:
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
                objects = self._detector.detect(
                    img, conf_th=float(self.cfg.get("detect_conf_th", 0.3)))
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
            with self._lock:
                pcm = self._mic_recorder().record(100)
            raw = self._pcm_bytes(pcm)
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
        """门控事件路之一：加速度模长偏离 1g 超过阈值算震动；读不到就关掉这一路。

        MaixCAM2 的 IMU 读数单位是 m/s²（静止时 z 约 9.8），按 9.80665 归一到 g 再比较。
        """
        if not self._imu_ok:
            return False
        try:
            with self._lock:
                if self._imu is None:
                    from maix import ext_dev

                    self._imu = ext_dev.imu.IMU(self.cfg.get("imu_driver", "default"))
                acc = self._imu.read()[:3]
            norm_g = (acc[0] ** 2 + acc[1] ** 2 + acc[2] ** 2) ** 0.5 / 9.80665
            return abs(norm_g - 1.0) >= float(self.cfg.get("imu_acc_threshold", 0.35))
        except Exception:
            self._imu_ok = False
            return False
