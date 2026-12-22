"""二轮底盘单测：TB6612 驱动安全约束、模拟器位姿/红外避障、chassis.move 工具边界。

运行：python -m unittest discover -s tests -v
"""
from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.config import Config  # noqa: E402
from agent.tools.builtin import build_registry  # noqa: E402
from agent.tools.registry import ToolContext, ToolError, ToolValidationError  # noqa: E402
from firmware.chassis import TB6612Chassis  # noqa: E402
from sim.backends import SimBackend  # noqa: E402
from sim.world import World  # noqa: E402

PINS = {"ain1": "A1", "ain2": "A2", "bin1": "B1", "bin2": "B2"}


class TB6612ChassisTest(unittest.TestCase):
    def setUp(self):
        self.pin_log = []
        self.duty_log = []
        self.sensors = {"left": False, "right": False}
        self.reads = 0
        self.sensor_script = None

    def make_chassis(self, **kwargs):
        def read_obstacles():
            self.reads += 1
            if self.sensor_script is not None:
                script = self.sensor_script
                idx = min(self.reads - 1, len(script) - 1)
                return dict(script[idx])
            return dict(self.sensors)

        return TB6612Chassis(
            PINS,
            lambda pin, value: self.pin_log.append((pin, value)),
            lambda axis, duty: self.duty_log.append((axis, duty)),
            read_obstacles,
            sleep_fn=kwargs.pop("sleep_fn", lambda _s: None),
            **kwargs
        )

    def test_forward_sets_tb6612_levels_and_duty_then_stops(self):
        chassis = self.make_chassis()
        result = chassis.move("forward", speed=0.5, duration=0.2)

        self.assertTrue(result["moved"])
        self.assertFalse(result["blocked"])
        self.assertTrue(result["stopped"])
        self.assertEqual(result["elapsed_s"], 0.2)
        self.assertEqual(result["speed"], 0.5)
        # 起转：AIN1=1 AIN2=0 BIN1=1 BIN2=0；收尾：四路方向脚清零、占空比回 0
        self.assertEqual(self.pin_log[:4], [("A1", 1), ("A2", 0), ("B1", 1), ("B2", 0)])
        self.assertEqual(self.pin_log[-4:], [("A1", 0), ("A2", 0), ("B1", 0), ("B2", 0)])
        self.assertEqual(self.duty_log[:2], [("a", 50.0), ("b", 50.0)])
        self.assertEqual(self.duty_log[-2:], [("a", 0.0), ("b", 0.0)])
        self.assertTrue(chassis.stopped)

    def test_left_and_right_turn_polarity(self):
        chassis = self.make_chassis()
        chassis.move("left", speed=0.5, duration=0.1)
        self.assertEqual(self.pin_log[:4], [("A1", 0), ("A2", 1), ("B1", 1), ("B2", 0)])
        self.pin_log.clear()
        chassis.move("right", speed=0.5, duration=0.1)
        self.assertEqual(self.pin_log[:4], [("A1", 1), ("A2", 0), ("B1", 0), ("B2", 1)])

    def test_obstacle_before_start_never_energizes_motors(self):
        self.sensors = {"left": True, "right": False}
        chassis = self.make_chassis()
        result = chassis.move("forward", speed=0.5, duration=0.5)

        self.assertFalse(result["moved"])
        self.assertTrue(result["blocked"])
        self.assertEqual(result["blocked_by"], ["left"])
        self.assertEqual(result["elapsed_s"], 0.0)
        self.assertTrue(all(duty == 0.0 for _axis, duty in self.duty_log))
        self.assertTrue(all(value == 0 for _pin, value in self.pin_log))

    def test_obstacle_during_move_stops_within_one_step(self):
        self.sensor_script = [{"left": False, "right": False},
                              {"left": False, "right": True}]
        chassis = self.make_chassis()
        result = chassis.move("forward", speed=0.5, duration=1.0)

        self.assertTrue(result["moved"])
        self.assertTrue(result["blocked"])
        self.assertEqual(result["blocked_by"], ["right"])
        self.assertAlmostEqual(result["elapsed_s"], 0.05)
        self.assertEqual(self.duty_log[-2:], [("a", 0.0), ("b", 0.0)])

    def test_backward_does_not_use_front_sensor_but_is_time_limited(self):
        self.sensors = {"left": True, "right": True}
        chassis = self.make_chassis()
        result = chassis.move("backward", speed=0.5, duration=0.2)
        self.assertTrue(result["moved"])
        self.assertFalse(result["blocked"])
        with self.assertRaises(ValueError):
            chassis.move("backward", speed=0.5, duration=1.1)

    def test_rejects_unknown_direction_and_out_of_range_and_caps_speed(self):
        chassis = self.make_chassis()
        with self.assertRaises(ValueError):
            chassis.move("up", 0.5, 0.1)
        with self.assertRaises(ValueError):
            chassis.move("forward", 0.5, 2.1)
        with self.assertRaises(ValueError):
            chassis.move("forward", 0.0, 0.1)
        with self.assertRaises(ValueError):
            chassis.move("forward", 0.5, 0.0)
        result = chassis.move("forward", speed=9.0, duration=0.1)
        self.assertEqual(result["speed"], 0.6)
        self.assertIn(("a", 60.0), self.duty_log)

    def test_stop_command_and_exception_still_leave_motors_off(self):
        chassis = self.make_chassis()
        result = chassis.move("stop")
        self.assertEqual(result["direction"], "stop")
        self.assertTrue(result["stopped"])
        self.assertTrue(all(duty == 0.0 for _axis, duty in self.duty_log))

        def boom(_s):
            raise RuntimeError("sleep interrupted")

        chassis2 = self.make_chassis(sleep_fn=boom)
        with self.assertRaises(RuntimeError):
            chassis2.move("forward", speed=0.5, duration=0.5)
        self.assertEqual(self.duty_log[-2:], [("a", 0.0), ("b", 0.0)])
        self.assertTrue(all(value == 0 for _pin, value in self.pin_log[-4:]))
        self.assertTrue(chassis2.stopped)


class SimChassisTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.world = World().default_home()
        self.backend = SimBackend(self.world, self.tmp)

    def test_forward_and_pivot_turn_update_pose(self):
        forward = self.backend.chassis_move("forward", speed=0.5, duration=1.0)
        self.assertTrue(forward["moved"])
        self.assertAlmostEqual(self.world.robot["y"], 0.25, places=3)
        self.assertAlmostEqual(self.world.robot["x"], 0.0, places=3)
        self.assertAlmostEqual(forward["distance_m"], 0.25, places=3)

        turn = self.backend.chassis_move("left", speed=0.5, duration=0.5)
        self.assertAlmostEqual(turn["turn_deg"], 22.5, places=2)
        self.assertAlmostEqual(self.world.robot["heading"], -22.5, places=2)
        self.assertEqual(len(self.world.chassis_log), 2)

    def test_front_obstacle_stops_before_reaching_it(self):
        self.world.add_obstacle(0.0, 0.55, "箱子")
        result = self.backend.chassis_move("forward", speed=0.5, duration=1.0)

        self.assertTrue(result["moved"])
        self.assertTrue(result["blocked"])
        self.assertEqual(result["blocked_by"], ["left", "right"])
        self.assertLess(result["elapsed_s"], 1.0)
        self.assertGreaterEqual(self.world.robot["y"], 0.2)
        self.assertLessEqual(self.world.robot["y"], 0.25)

    def test_obstacle_immediately_ahead_blocks_without_moving(self):
        self.world.add_obstacle(0.0, 0.2, "箱子")
        result = self.backend.chassis_move("forward", speed=0.5, duration=0.5)
        self.assertFalse(result["moved"])
        self.assertTrue(result["blocked"])
        self.assertEqual(self.world.robot["y"], 0.0)

    def test_backward_ignores_front_obstacle_and_respects_limit(self):
        self.world.add_obstacle(0.0, 0.2, "箱子")
        result = self.backend.chassis_move("backward", speed=0.5, duration=0.4)
        self.assertTrue(result["moved"])
        self.assertFalse(result["blocked"])
        self.assertLess(self.world.robot["y"], 0.0)
        with self.assertRaises(ToolValidationError):
            self.backend.chassis_move("backward", speed=0.5, duration=1.2)

    def test_motor_fault_raises_but_stop_is_allowed(self):
        self.world.fault("chassis_stuck")
        with self.assertRaises(ToolError):
            self.backend.chassis_move("forward", speed=0.5, duration=0.2)
        stop = self.backend.chassis_move("stop")
        self.assertTrue(stop["stopped"])


class ChassisToolTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.world = World().default_home()
        self.backend = SimBackend(self.world, self.tmp)
        self.cfg = Config()
        self.ctx = ToolContext(backend=self.backend, cloud=None, config=self.cfg)
        self.registry = build_registry()

    def test_schema_bounds_and_required(self):
        spec = self.registry.spec("chassis.move")
        self.assertEqual(spec.category, "body")
        self.assertIn("chassis.move", self.registry.names())
        with self.assertRaises(ToolValidationError):
            self.registry.call("chassis.move", {}, self.ctx)
        with self.assertRaises(ToolValidationError):
            self.registry.call("chassis.move", {"direction": "up"}, self.ctx)
        with self.assertRaises(ToolValidationError):
            self.registry.call("chassis.move", {"direction": "forward", "speed": 0.9}, self.ctx)
        with self.assertRaises(ToolValidationError):
            self.registry.call("chassis.move", {"direction": "forward", "duration": 2.5},
                               self.ctx)

    def test_tool_blocks_long_backward(self):
        with self.assertRaises(ToolValidationError) as ctx:
            self.registry.call("chassis.move",
                               {"direction": "backward", "duration": 1.5}, self.ctx)
        self.assertIn("倒车", str(ctx.exception))
        self.assertEqual(self.world.chassis_log, [])

    def test_tool_returns_labels_and_pose(self):
        moved = self.registry.call("chassis.move",
                                   {"direction": "forward", "speed": 0.4, "duration": 0.5},
                                   self.ctx)
        self.assertEqual(moved["label"], "前进")
        self.assertTrue(moved["moved"])
        self.assertTrue(moved["stopped"])
        self.assertGreater(moved["pose"]["y"], 0.0)

        stopped = self.registry.call("chassis.move", {"direction": "stop"}, self.ctx)
        self.assertEqual(stopped["label"], "停车")
        self.assertTrue(stopped["stopped"])
        self.assertFalse(stopped["moved"])


if __name__ == "__main__":
    unittest.main()
