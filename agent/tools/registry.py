"""工具注册表。

安全边界就落在这里：Planner 只能调用注册表里的工具，参数必须过 JSON Schema
子集校验。开锁、关阀这类强操作根本不注册，因此不存在被诱导调用的路径。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional


class ToolError(RuntimeError):
    """工具执行失败（可重试）。"""


class ToolValidationError(ToolError):
    """参数不合法或工具不存在（不可重试，重试只会重复同样的错）。"""


def validate_args(schema: Dict[str, Any], args: Dict[str, Any], path: str = "args") -> List[str]:
    """校验 JSON Schema 子集：type/required/enum/min/max/items/additionalProperties。"""
    problems: List[str] = []
    expected = schema.get("type")
    if expected == "object":
        if not isinstance(args, dict):
            return ["%s 应为 object，收到 %s" % (path, type(args).__name__)]
        for key in schema.get("required", []):
            if key not in args:
                problems.append("%s.%s 缺失" % (path, key))
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            for key in args:
                if key not in props:
                    problems.append("%s.%s 不在白名单参数内" % (path, key))
        for key, value in args.items():
            if key in props:
                problems.extend(validate_args(props[key], value, "%s.%s" % (path, key)))
        return problems

    if expected == "array":
        if not isinstance(args, list):
            return ["%s 应为 array，收到 %s" % (path, type(args).__name__)]
        item_schema = schema.get("items")
        if item_schema:
            for i, item in enumerate(args):
                problems.extend(validate_args(item_schema, item, "%s[%d]" % (path, i)))
        return problems

    type_map = {
        "string": str,
        "integer": int,
        "number": (int, float),
        "boolean": bool,
    }
    if expected in type_map:
        py_type = type_map[expected]
        if expected == "integer" and isinstance(args, bool):
            return ["%s 应为 integer，收到 boolean" % path]
        if expected == "number" and isinstance(args, bool):
            return ["%s 应为 number，收到 boolean" % path]
        if not isinstance(args, py_type):
            return ["%s 应为 %s，收到 %s" % (path, expected, type(args).__name__)]

    if "enum" in schema and args not in schema["enum"]:
        problems.append("%s=%r 不在允许值 %s 内" % (path, args, schema["enum"]))
    if isinstance(args, (int, float)) and not isinstance(args, bool):
        if "minimum" in schema and args < schema["minimum"]:
            problems.append("%s=%s 小于最小值 %s" % (path, args, schema["minimum"]))
        if "maximum" in schema and args > schema["maximum"]:
            problems.append("%s=%s 大于最大值 %s" % (path, args, schema["maximum"]))
    if isinstance(args, str):
        if "minLength" in schema and len(args) < schema["minLength"]:
            problems.append("%s 长度不足 %s" % (path, schema["minLength"]))
        if "maxLength" in schema and len(args) > schema["maxLength"]:
            problems.append("%s 超过最大长度 %s" % (path, schema["maxLength"]))
    return problems


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: Dict[str, Any]
    handler: Callable[[Dict[str, Any], "ToolContext"], Dict[str, Any]]
    category: str = "body"  # body | cloud | notify


@dataclass
class ToolContext:
    """一次任务运行期间共享的上下文。"""

    backend: Any  # BodyBackend：ptz/camera/screen/speaker/mic/gpio
    cloud: Any  # CloudBackend：vision.judge / ocr.extract
    config: Any
    memory: Any = None  # EventStore：给只读回放工具用
    frames: Dict[str, Dict[str, Any]] = field(default_factory=dict)  # frame_id -> frame 元数据
    last_frames: List[str] = field(default_factory=list)  # 最近一次 capture 的 frame_id
    current_preset: str = "home"
    notes: List[str] = field(default_factory=list)
    calls: List[Dict[str, Any]] = field(default_factory=list)
    now: Callable[[], Any] = None  # 便于测试注入时间
    skill_id: str = ""  # 当前执行的技能 id（写事件/用药日志用）

    def remember_frame(self, frame: Dict[str, Any]) -> str:
        fid = frame["id"]
        self.frames[fid] = frame
        return fid

    def frame(self, frame_id: str) -> Dict[str, Any]:
        if frame_id not in self.frames:
            raise ToolValidationError("未知 frame_id=%r（需先 camera.capture）" % frame_id)
        return self.frames[frame_id]


class ToolRegistry:
    def __init__(self) -> None:
        self._specs: Dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if "." not in spec.name:
            raise ValueError("工具名必须形如 domain.action，收到 %r" % spec.name)
        self._specs[spec.name] = spec

    def names(self) -> List[str]:
        return sorted(self._specs)

    def spec(self, name: str) -> ToolSpec:
        if name not in self._specs:
            raise ToolValidationError("工具 %r 不在白名单内（可用: %s）" % (name, ", ".join(self.names())))
        return self._specs[name]

    def openai_schemas(self) -> List[Dict[str, Any]]:
        return [{
            "type": "function",
            "function": {
                "name": s.name,
                "description": s.description,
                "parameters": s.parameters,
            },
        } for s in (self._specs[n] for n in self.names())]

    def call(self, name: str, args: Dict[str, Any], ctx: ToolContext) -> Dict[str, Any]:
        spec = self.spec(name)
        if not isinstance(args, dict):
            raise ToolValidationError("工具参数必须是 object")
        problems = validate_args(spec.parameters, args)
        if problems:
            raise ToolValidationError("%s 参数不合法: %s" % (name, "; ".join(problems)))
        result = spec.handler(args, ctx)
        ctx.calls.append({"tool": name, "args": args, "result": result})
        return result
