"""LLM 后端抽象。

Agent 只依赖 ChatClient 协议，MiniCPM 官方 API 与任意 OpenAI 兼容端点
（vLLM / 本地代理）共用同一套代码路径，切换只改配置。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Protocol


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: Dict[str, Any]


@dataclass
class ChatResult:
    content: str = ""
    tool_calls: List[ToolCall] = field(default_factory=list)
    model: str = ""
    usage: Dict[str, Any] = field(default_factory=dict)

    @property
    def wants_tools(self) -> bool:
        return bool(self.tool_calls)


class ChatClient(Protocol):
    def chat(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        model: Optional[str] = None,
    ) -> ChatResult:
        ...


class LLMError(RuntimeError):
    """后端调用失败（网络、鉴权、协议不兼容）。可重试。"""


class LLMUnavailable(LLMError):
    """后端不可用（未配置 key / 端点不可达），调用方应降级而不是重试。"""
