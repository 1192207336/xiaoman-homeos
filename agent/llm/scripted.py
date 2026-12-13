"""离线脚本化后端。

用途：无 API key 时让 plan-act-observe 闭环、技能固化、自评全链路真跑通，
并作为回归测试的确定性替身。它**不模拟模型能力**，只按给定脚本吐出工具调用，
因此场景演示里「判断」全部来自模拟器或真实后端，不会出现写死的答案。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .base import ChatResult, ToolCall


@dataclass
class ScriptStep:
    name: str
    arguments: Dict[str, Any] = field(default_factory=dict)
    say: str = ""  # 伴随这一步的说明文本，会写进 assistant 消息


class ScriptedClient:
    """steps 用尽后返回 final 文本；replies 按关键词命中返回文本。"""

    offline = True  # 供调用方判断：这是离线替身，不该用它组织自然语言答案

    def __init__(self, steps: Optional[List[ScriptStep]] = None,
                 replies: Optional[Dict[str, str]] = None, final: str = ""):
        self.steps: List[ScriptStep] = list(steps or [])
        self.replies: Dict[str, str] = dict(replies or {})
        self.final = final
        self._cursor = 0
        self._seq = 0

    # ---- 便捷构造 ----
    @classmethod
    def from_script(cls, script: List[Dict[str, Any]], replies: Optional[Dict[str, str]] = None,
                    final: str = "") -> "ScriptedClient":
        steps = [ScriptStep(name=s["name"], arguments=s.get("arguments", {}), say=s.get("say", ""))
                 for s in script]
        return cls(steps, replies, final)

    @property
    def exhausted(self) -> bool:
        return self._cursor >= len(self.steps)

    def chat(self, messages: List[Dict[str, Any]], tools: Optional[List[Dict[str, Any]]] = None,
             model: Optional[str] = None) -> ChatResult:
        for key, text in self.replies.items():
            if self._hit(messages, key):
                return ChatResult(content=text, model="scripted")
        if not self.exhausted:
            step = self.steps[self._cursor]
            self._cursor += 1
            self._seq += 1
            return ChatResult(
                content=step.say,
                tool_calls=[ToolCall(id="call_%d" % self._seq, name=step.name,
                                     arguments=dict(step.arguments))],
                model="scripted",
            )
        return ChatResult(content=self.final or "任务结束。", model="scripted")

    @staticmethod
    def _hit(messages: List[Dict[str, Any]], key: str) -> bool:
        for m in messages:
            content = m.get("content")
            if isinstance(content, str) and key in content:
                return True
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and key in str(part.get("text", "")):
                        return True
        return False
