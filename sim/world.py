"""虚拟家庭：机位、可见物体、可注入事件与故障。

模拟器只负责「世界是什么样」，判断逻辑在 SimCloud 里做像素校验，
所以演示里的结论不是写死的字符串。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

PRESET_ANGLES = {
    "home": (0.0, 0.0),
    "door": (-60.0, 10.0),
    "table": (20.0, -15.0),
    "kitchen": (70.0, 5.0),
    "living": (-20.0, 10.0),
}

# 状态型检查项：没有对象就说明无法确认；存在型：没有对象就是「未发现」
STATUS_KINDS = {"door_state", "gas"}

# 家里的灯位（all 展开成这三路）
LAMP_IDS = ["ceiling", "desk", "floor"]


@dataclass
class SimObject:
    kind: str
    label: str
    preset: str
    bbox: Tuple[float, float, float, float]  # 归一化 x, y, w, h
    color: Tuple[int, int, int]
    status_text: str
    entity: str = ""
    abnormal: bool = False
    occluded: bool = False
    ocr: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind, "label": self.label, "preset": self.preset,
            "bbox": list(self.bbox), "status_text": self.status_text,
            "entity": self.entity, "abnormal": self.abnormal,
            "occluded": self.occluded, "ocr": dict(self.ocr),
        }


class World:
    def __init__(self) -> None:
        self.objects: List[SimObject] = []
        self.preset = "home"
        self.utterances: List[str] = []
        self.faults: set = set()
        self.captures: Dict[str, int] = {}
        self.moves: List[Dict[str, Any]] = []
        self.screens: List[Dict[str, Any]] = []
        self.speeches: List[str] = []
        self.gpio: Dict[int, int] = {}
        self.lamps: Dict[str, str] = {}
        self.lamp_log: List[Dict[str, Any]] = []
        self.robot: Dict[str, float] = {"x": 0.0, "y": 0.0, "heading": 0.0}
        self.obstacles: List[Dict[str, Any]] = []
        self.chassis_log: List[Dict[str, Any]] = []

    # ---- 场景搭建 ----
    def reset(self) -> None:
        self.objects = []
        self.utterances = []
        self.faults = set()
        self.captures = {}
        self.moves = []
        self.screens = []
        self.speeches = []
        self.gpio = {}
        self.lamps = {lid: "off" for lid in LAMP_IDS}
        self.lamp_log = []
        self.robot = {"x": 0.0, "y": 0.0, "heading": 0.0}
        self.obstacles = []
        self.chassis_log = []

    def set_lamp(self, lamp: str, state: str) -> List[str]:
        """返回实际被改动的灯位；all 展开成全部。"""
        targets = list(LAMP_IDS) if lamp == "all" else [lamp]
        for lid in targets:
            self.lamps[lid] = state
        self.lamp_log.append({"lamp": lamp, "state": state, "targets": targets})
        return targets

    def default_home(self) -> "World":
        """演示用的家：固定机位拍得到手表充电器，其余机位留着门窗、快递、水杯与燃气。"""
        self.reset()
        self.add(SimObject(
            kind="charger", label="CHARGER", preset="home",
            bbox=(0.48, 0.62, 0.30, 0.24), color=(250, 250, 250),
            status_text="白色手表充电器在画面前景下方", entity="手表充电器", abnormal=False,
        ))
        self.add(SimObject(
            kind="door_state", label="DOOR", preset="door",
            bbox=(0.05, 0.20, 0.28, 0.62), color=(60, 140, 80),
            status_text="门已关闭", entity="门窗",
        ))
        self.add(SimObject(
            kind="parcel", label="PARCEL-1", preset="door",
            bbox=(0.55, 0.62, 0.16, 0.20), color=(190, 140, 80),
            status_text="门口有快递未取", entity="快递", abnormal=False,
            ocr={"快递单号": "SF1234567890", "收件人": "张明远", "手机": "13812345678",
                 "地址": "成都市武侯区某某路 12 号 3 栋 502"},
        ))
        self.add(SimObject(
            kind="parcel", label="PARCEL-2", preset="door",
            bbox=(0.74, 0.66, 0.14, 0.16), color=(170, 120, 70),
            status_text="门口有快递未取", entity="快递", abnormal=False,
            ocr={"快递单号": "SF9876543210", "收件人": "张明远", "手机": "13812345678",
                 "地址": "成都市武侯区某某路 12 号 3 栋 502"},
        ))
        self.add(SimObject(
            kind="cup", label="CUP", preset="table",
            bbox=(0.42, 0.45, 0.10, 0.18), color=(70, 120, 200),
            status_text="茶几上水杯未收起", entity="水杯", abnormal=False,
        ))
        self.add(SimObject(
            kind="gas", label="GAS", preset="kitchen",
            bbox=(0.30, 0.50, 0.14, 0.12), color=(90, 90, 90),
            status_text="燃气旋钮已归位", entity="燃气",
        ))
        return self

    def add(self, obj: SimObject) -> SimObject:
        self.objects.append(obj)
        return obj

    def add_obstacle(self, x: float, y: float, label: str = "障碍物") -> Dict[str, Any]:
        obstacle = {"x": float(x), "y": float(y), "label": label}
        self.obstacles.append(obstacle)
        return obstacle

    def remove_kind(self, kind: str) -> None:
        self.objects = [o for o in self.objects if o.kind != kind]

    def objects_at(self, preset: str) -> List[SimObject]:
        return [o for o in self.objects if o.preset == preset]

    def find(self, kind: str, preset: Optional[str] = None) -> List[SimObject]:
        return [o for o in self.objects if o.kind == kind and (preset is None or o.preset == preset)]

    # ---- 交互与故障 ----
    def say(self, text: str) -> None:
        self.utterances.append(text)

    def take_utterance(self) -> str:
        return self.utterances.pop(0) if self.utterances else ""

    def fault(self, name: str) -> None:
        self.faults.add(name)

    def clear_fault(self, name: str) -> None:
        self.faults.discard(name)

    def has_fault(self, name: str) -> bool:
        return name in self.faults

    def occlude(self, kind: str, preset: str, occluded: bool = True) -> None:
        for o in self.objects:
            if o.kind == kind and o.preset == preset:
                o.occluded = occluded

    def count_capture(self, preset: str) -> int:
        self.captures[preset] = self.captures.get(preset, 0) + 1
        return self.captures[preset]
