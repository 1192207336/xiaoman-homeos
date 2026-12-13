from .base import ChatClient, ChatResult, LLMError, LLMUnavailable, ToolCall
from .openai_compat import OpenAICompatClient
from .scripted import ScriptedClient, ScriptStep


def build_client(cfg):
    """按配置返回后端；scripted 时返回空脚本客户端（由调用方填充脚本）。"""
    if cfg.backend == "openai_compat":
        return OpenAICompatClient(
            base_url=cfg.base_url,
            api_key=cfg.api_key,
            timeout=cfg.timeout,
            max_retries=cfg.max_retries,
            temperature=cfg.temperature,
            model=cfg.model,
        )
    return ScriptedClient()


__all__ = [
    "ChatClient", "ChatResult", "ToolCall", "LLMError", "LLMUnavailable",
    "OpenAICompatClient", "ScriptedClient", "ScriptStep", "build_client",
]
