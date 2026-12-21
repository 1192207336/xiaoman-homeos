from .base import ChatClient, ChatResult, LLMError, LLMUnavailable, ToolCall
from .map_sign import MapDeviceSigner, SignatureError
from .openai_compat import OpenAICompatClient
from .scripted import ScriptedClient, ScriptStep


def build_client(cfg):
    """按配置返回后端；scripted 时返回空脚本客户端（由调用方填充脚本）。"""
    if cfg.backend == "openai_compat":
        signer = None
        if getattr(cfg, "map_state_dir", ""):
            state_dir = cfg.map_state_path() if hasattr(cfg, "map_state_path") else cfg.map_state_dir
            try:
                signer = MapDeviceSigner.from_state_dir(state_dir)
            except SignatureError as e:
                raise LLMUnavailable("MAP 设备签名初始化失败: %s" % e) from e
        return OpenAICompatClient(
            base_url=cfg.base_url,
            api_key=cfg.api_key,
            timeout=cfg.timeout,
            max_retries=cfg.max_retries,
            temperature=cfg.temperature,
            model=cfg.model,
            signer=signer,
        )
    return ScriptedClient()


__all__ = [
    "ChatClient", "ChatResult", "ToolCall", "LLMError", "LLMUnavailable",
    "MapDeviceSigner", "OpenAICompatClient", "ScriptedClient", "ScriptStep",
    "SignatureError", "build_client",
]
