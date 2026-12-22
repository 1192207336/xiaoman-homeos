"""二轮底盘：TB6612FNG 方向/调速 + 左右红外避障急停。

硬件接线（到货后按丝印填 firmware/config.json 的 chassis）：
- TB6612 方向脚 AIN1/AIN2/BIN1/BIN2 → 4 个 GPIO 输出；
- PWMA/PWMB → 2 路 PWM（频率默认 1000Hz，占空比 0–100%）；
- STBY → 可选 GPIO 输出（接高电平使能；也可直接接 3.3V）；
- 左/右红外避障模块 OUT → 2 个 GPIO 输入（默认低电平触发，可在配置里改）；
- 电机电源 VM 接电池盒（4×AA ≈ 6V），与板子共地；舵机与电机分开供电。

安全约束写死在驱动里，Agent 的工具层就算传错参数也越不过去：
- 只接受 forward / backward / left / right / stop；
- 单次最长 2.0s、速度上限 0.6；
- 倒车没有后向传感器，单次最长 1.0s；
- 前进/原地转向开始前与每 0.05s 读一次红外，任意一路触发立即断电；
- 无论正常结束、遇障还是中途抛异常，finally 里都调用 stop()，不会把电机留在转动状态。
"""
from __future__ import annotations

import time

DIRECTIONS = ("forward", "backward", "left", "right", "stop")

# direction -> (left_in1, left_in2, right_in1, right_in2)
LEVELS = {
    "forward": (1, 0, 1, 0),
    "backward": (0, 1, 0, 1),
    "left": (0, 1, 1, 0),   # 原地左转：左轮后退、右轮前进
    "right": (1, 0, 0, 1),  # 原地右转：左轮前进、右轮后退
}

DEFAULT_MAX_SPEED = 0.6
DEFAULT_MAX_DURATION_S = 2.0
DEFAULT_MAX_BACKWARD_S = 1.0
STEP_S = 0.05


class TB6612Chassis:
    """TB6612FNG 驱动；回调注入便于用假 GPIO/PWM 单测，板上由 MaixHAL 接真引脚。"""

    def __init__(self, pins, write_pin, write_duty, read_obstacles, sleep_fn=time.sleep,
                 max_speed=DEFAULT_MAX_SPEED, max_duration_s=DEFAULT_MAX_DURATION_S,
                 max_backward_s=DEFAULT_MAX_BACKWARD_S, step_s=STEP_S):
        missing = [k for k in ("ain1", "ain2", "bin1", "bin2") if not pins.get(k)]
        if missing:
            raise ValueError("TB6612 引脚映射缺少 %s" % ", ".join(missing))
        self.pins = dict(pins)
        self.write_pin = write_pin
        self.write_duty = write_duty
        self.read_obstacles = read_obstacles
        self.sleep_fn = sleep_fn
        self.max_speed = float(max_speed)
        self.max_duration_s = float(max_duration_s)
        self.max_backward_s = float(max_backward_s)
        self.step_s = float(step_s)
        self.stopped = True

    def _set_outputs(self, levels, duty):
        l1, l2, r1, r2 = levels
        self.write_pin(self.pins["ain1"], l1)
        self.write_pin(self.pins["ain2"], l2)
        self.write_pin(self.pins["bin1"], r1)
        self.write_pin(self.pins["bin2"], r2)
        self.write_duty("a", duty)
        self.write_duty("b", duty)

    def stop(self):
        self._set_outputs((0, 0, 0, 0), 0.0)
        self.stopped = True

    def _sensors(self):
        raw = self.read_obstacles() or {}
        return {"left": bool(raw.get("left")), "right": bool(raw.get("right"))}

    @staticmethod
    def _blocked_by(sensors):
        return [side for side in ("left", "right") if sensors.get(side)]

    def move(self, direction, speed=0.5, duration=0.5):
        if direction not in DIRECTIONS:
            raise ValueError("未知底盘方向 %r" % direction)
        if direction == "stop":
            self.stop()
            return {"direction": "stop", "speed": 0.0, "duration": 0.0, "elapsed_s": 0.0,
                    "moved": False, "blocked": False, "blocked_by": [],
                    "obstacles": self._sensors(), "stopped": True}
        speed = float(speed)
        duration = float(duration)
        if speed <= 0:
            raise ValueError("speed 必须大于 0")
        if duration <= 0:
            raise ValueError("duration 必须大于 0")
        if duration > self.max_duration_s:
            raise ValueError("单次运动最多 %.2f 秒" % self.max_duration_s)
        if direction == "backward" and duration > self.max_backward_s:
            raise ValueError("倒车没有后向传感器，单次最多 %.2f 秒" % self.max_backward_s)
        effective = min(speed, self.max_speed)
        duty = effective * 100.0
        guards_front = direction != "backward"
        obstacles = self._sensors() if guards_front else {"left": False, "right": False}
        blocked_by = self._blocked_by(obstacles) if guards_front else []
        if blocked_by:
            self.stop()
            return {"direction": direction, "speed": effective, "duration": duration,
                    "elapsed_s": 0.0, "moved": False, "blocked": True,
                    "blocked_by": blocked_by, "obstacles": obstacles, "stopped": True}

        steps = max(1, int(round(duration / self.step_s)))
        elapsed = 0.0
        self.stopped = False
        try:
            self._set_outputs(LEVELS[direction], duty)
            for _ in range(steps):
                self.sleep_fn(self.step_s)
                elapsed = min(duration, elapsed + self.step_s)
                if not guards_front:
                    continue
                obstacles = self._sensors()
                blocked_by = self._blocked_by(obstacles)
                if blocked_by:
                    break
        finally:
            self.stop()
        blocked = bool(blocked_by)
        return {"direction": direction, "speed": effective, "duration": duration,
                "elapsed_s": round(elapsed, 3), "moved": elapsed > 0,
                "blocked": blocked, "blocked_by": blocked_by if blocked else [],
                "obstacles": obstacles, "stopped": True}
