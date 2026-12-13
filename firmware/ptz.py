"""云台：软限位、脉冲换算、梯形速度规划。

前半部分（纯 Python 计算）与板端共用，MicroPython 也能跑；
PTZ.apply() 才需要板端提供的 PWM 写入回调。
"""

YAW_LIMIT = (-90.0, 90.0)
PITCH_LIMIT = (-45.0, 45.0)
PULSE_MIN_US = 500
PULSE_MAX_US = 2500
PERIOD_US = 20000  # 50Hz
MAX_SPEED_DPS = 90.0
ACCEL_DPS2 = 240.0


def clamp(value, lo, hi):
    if value < lo:
        return lo
    if value > hi:
        return hi
    return value


def angle_to_pulse_us(angle_deg, limit):
    """把角度映射成 50Hz 舵机脉宽（0.5–2.5ms 对应限位两端）。"""
    lo, hi = limit
    span = hi - lo
    if span == 0:
        return (PULSE_MIN_US + PULSE_MAX_US) // 2
    ratio = (clamp(angle_deg, lo, hi) - lo) / span
    return int(PULSE_MIN_US + ratio * (PULSE_MAX_US - PULSE_MIN_US))


def trapezoid_profile(distance_deg, max_speed=MAX_SPEED_DPS, accel=ACCEL_DPS2):
    """梯形速度规划：返回 (总时长秒, 加速段时长, 匀速段时长, 减速段时长)。"""
    d = abs(distance_deg)
    if d <= 1e-6:
        return 0.0, 0.0, 0.0, 0.0
    if d <= (max_speed * max_speed) / accel:
        t_acc = (d / accel) ** 0.5
        return 2 * t_acc, t_acc, 0.0, t_acc
    t_acc = max_speed / accel
    t_flat = (d - (max_speed * max_speed) / accel) / max_speed
    return t_acc * 2 + t_flat, t_acc, t_flat, t_acc


class PTZ:
    """两自由度云台的状态与运动规划。"""

    def __init__(self, yaw=0.0, pitch=0.0):
        self.yaw = float(yaw)
        self.pitch = float(pitch)
        self.busy = False

    def plan_move(self, yaw, pitch):
        """规划一次转动：限位、时长、每轴脉宽。"""
        target_yaw = clamp(float(yaw), *YAW_LIMIT)
        target_pitch = clamp(float(pitch), *PITCH_LIMIT)
        dy = target_yaw - self.yaw
        dp = target_pitch - self.pitch
        t_yaw = trapezoid_profile(dy)
        t_pitch = trapezoid_profile(dp)
        total = max(t_yaw[0], t_pitch[0])
        return {
            "from": {"yaw": self.yaw, "pitch": self.pitch},
            "to": {"yaw": target_yaw, "pitch": target_pitch},
            "clamped": abs(target_yaw - float(yaw)) > 1e-6 or abs(target_pitch - float(pitch)) > 1e-6,
            "elapsed_s": round(total, 3),
            "profile": {"yaw": [round(x, 3) for x in t_yaw[1:]],
                        "pitch": [round(x, 3) for x in t_pitch[1:]]},
            "pulse_us": {"yaw": angle_to_pulse_us(target_yaw, YAW_LIMIT),
                         "pitch": angle_to_pulse_us(target_pitch, PITCH_LIMIT)},
        }

    def commit(self, plan):
        self.yaw = plan["to"]["yaw"]
        self.pitch = plan["to"]["pitch"]

    def apply(self, plan, write_pulse, sleep=None):
        """按规划转动。write_pulse(channel, pulse_us) 由板端提供。"""
        self.busy = True
        try:
            write_pulse("yaw", plan["pulse_us"]["yaw"])
            write_pulse("pitch", plan["pulse_us"]["pitch"])
            if sleep:
                sleep(plan["elapsed_s"])
            self.commit(plan)
        finally:
            self.busy = False
        return plan
