"""端侧注意力门控：三路投票决定「这一帧值不值得上传」。

刻意只用 MicroPython 兼容语法（无 f-string / dataclass / typing），
这样板上的 main.py 与仓库里的模拟器、测试共用同一份实现。
输入是已经缩放到 small_w x small_h 的灰度帧（板上用摄像头硬件缩放）。
"""

DEFAULT_CFG = {
    "small_w": 32,
    "small_h": 24,
    "motion_threshold": 0.05,   # 帧差均值归一化后的阈值（板测后按噪声底调整）
    "model_threshold": 0.55,    # 端侧轻量模型置信度阈值
    "score_threshold": 0.60,    # 综合得分阈值，超过才触发上传
    "min_votes": 2,             # 三路投票：至少命中两路才允许触发（防单路误报）
    "weights": {"motion": 0.4, "model": 0.4, "event": 0.2},
    "consecutive": 2,           # 连续命中帧数，滤掉单帧抖动
    "cooldown_s": 15,           # 触发后的冷却时间
    "adapt_step": 0.05,         # 连续误报时阈值上调步长
    "adapt_max": 0.95,
}


def frame_diff(prev, cur):
    """两帧灰度小图的平均绝对差，归一化到 0-1。"""
    if not prev or not cur or len(prev) != len(cur):
        return 1.0
    total = 0
    for i in range(len(cur)):
        d = cur[i] - prev[i]
        total += d if d >= 0 else -d
    return total / (len(cur) * 255.0)


class Gate:
    def __init__(self, cfg=None):
        self.cfg = dict(DEFAULT_CFG)
        if cfg:
            self.cfg.update(cfg)
        self.base_threshold = self.cfg["score_threshold"]
        self.score_threshold = self.base_threshold
        self.prev = None
        self.hits = 0
        self.last_trigger_s = -1e9
        self.false_alarms = 0
        self.triggered = 0
        self.uploads = 0
        self.frames_checked = 0
        self.passed = 0
        self.motion_hits = 0
        self.model_hits = 0
        self.sound_hits = 0
        self.imu_hits = 0
        self.last = {}

    def set_threshold(self, value):
        self.score_threshold = max(0.0, min(1.0, float(value)))

    def on_false_alarm(self):
        """连续误报 → 自动提高阈值并记录。"""
        self.false_alarms += 1
        self.set_threshold(min(self.cfg["adapt_max"],
                               self.score_threshold + self.cfg["adapt_step"]))
        return self.score_threshold

    def on_confirmed(self):
        """复核确认是真实事件 → 阈值回到基线。"""
        self.false_alarms = 0
        self.score_threshold = self.base_threshold
        return self.score_threshold

    def update(self, small_gray, model_conf=0.0, sound_event=False, imu_event=False, now_s=0.0):
        self.frames_checked += 1
        motion = frame_diff(self.prev, small_gray)
        self.prev = small_gray

        w = self.cfg["weights"]
        motion_term = motion / self.cfg["motion_threshold"]
        if motion_term > 1.0:
            motion_term = 1.0
        model_term = model_conf if model_conf > self.cfg["model_threshold"] else model_conf * 0.5
        event_term = 1.0 if (sound_event or imu_event) else 0.0
        score = (w["motion"] * motion_term + w["model"] * model_term + w["event"] * event_term)

        reasons = []
        motion_hit = motion_term >= 1.0
        model_hit = model_conf > self.cfg["model_threshold"]
        event_hit = bool(sound_event or imu_event)
        if motion_hit:
            reasons.append("motion")
            self.motion_hits += 1
        if model_hit:
            reasons.append("model")
            self.model_hits += 1
        if sound_event:
            reasons.append("sound")
            self.sound_hits += 1
        if imu_event:
            reasons.append("imu")
            self.imu_hits += 1

        votes = int(motion_hit) + int(model_hit) + int(event_hit)
        ready = votes >= self.cfg["min_votes"] or score >= self.score_threshold
        if ready:
            self.hits += 1
            self.passed += 1
        else:
            self.hits = 0

        in_cooldown = (now_s - self.last_trigger_s) < self.cfg["cooldown_s"]
        trigger = self.hits >= self.cfg["consecutive"] and not in_cooldown
        if trigger:
            self.last_trigger_s = now_s
            self.hits = 0
            self.triggered += 1
            self.uploads += 1

        decision = {
            "trigger": trigger,
            "score": round(score, 4),
            "threshold": round(self.score_threshold, 4),
            "votes": votes,
            "motion": round(motion, 4),
            "model": round(model_conf, 4),
            "sound": bool(sound_event),
            "imu": bool(imu_event),
            "reasons": reasons,
            "in_cooldown": in_cooldown,
        }
        self.last = decision
        return decision

    def stats(self):
        return {
            "frames_checked": self.frames_checked,
            "passed": self.passed,
            "blocked": self.frames_checked - self.passed,
            "triggered": self.triggered,
            "uploads": self.uploads,
            "false_alarms": self.false_alarms,
            "threshold": round(self.score_threshold, 4),
            "base_threshold": round(self.base_threshold, 4),
            "route_hits": {
                "motion": self.motion_hits,
                "model": self.model_hits,
                "sound": self.sound_hits,
                "imu": self.imu_hits,
            },
            "last": self.last,
        }
