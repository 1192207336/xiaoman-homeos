"""OpenAI 兼容后端（MiniCPM 官方 API / vLLM / 任意兼容端点）。

只用标准库 urllib，不引入 SDK 依赖；协议变化时只改这一个文件。
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from .base import ChatResult, LLMError, LLMUnavailable, ToolCall
from .map_sign import SignatureError

_RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}


class OpenAICompatClient:
    offline = False

    def __init__(self, base_url: str, api_key: str = "", timeout: float = 60.0,
                 max_retries: int = 2, temperature: float = 0.0, model: str = "",
                 signer: Any = None):
        if not base_url:
            raise LLMUnavailable("未配置 base_url")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.max_retries = max_retries
        self.temperature = temperature
        self.model = model
        self.signer = signer

    # ---- 公共入口 ----
    def chat(self, messages: List[Dict[str, Any]], tools: Optional[List[Dict[str, Any]]] = None,
             model: Optional[str] = None) -> ChatResult:
        body: Dict[str, Any] = {
            "model": model or self.model,
            "messages": messages,
            "temperature": self.temperature,
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        data = self._post("/chat/completions", body)
        return self._parse(data)

    def chat_vision(self, question: str, images: List[str], model: Optional[str] = None,
                    system: str = "") -> ChatResult:
        """images 为 data URL 或 http(s) URL 列表。"""
        content: List[Dict[str, Any]] = [{"type": "text", "text": question}]
        for url in images:
            content.append({"type": "image_url", "image_url": {"url": url}})
        messages: List[Dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": content})
        return self.chat(messages, model=model)

    # ---- 内部 ----
    def _post(self, path: str, body: Dict[str, Any]) -> Dict[str, Any]:
        url = self.base_url + path
        plain_payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        last_err: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            if self.signer is not None:
                try:
                    signed = self.signer.post(url, payload=body)
                except SignatureError as e:
                    raise LLMUnavailable("请求签名失败: %s" % e) from e
                payload = signed.body or b""
                headers = dict(signed.headers)
                headers.setdefault("Accept", "application/json")
            else:
                payload = plain_payload
                headers = {"Content-Type": "application/json", "Accept": "application/json"}
                if self.api_key:
                    headers["Authorization"] = "Bearer " + self.api_key
            req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    raw = resp.read().decode("utf-8", "replace")
                return json.loads(raw)
            except urllib.error.HTTPError as e:
                detail = ""
                try:
                    detail = e.read().decode("utf-8", "replace")[:400]
                except Exception:
                    pass
                if e.code in (401, 403):
                    raise LLMUnavailable("鉴权失败 %s: %s" % (e.code, detail)) from e
                last_err = LLMError("HTTP %s: %s" % (e.code, detail))
                if e.code not in _RETRYABLE_STATUS:
                    raise last_err from e
            except urllib.error.URLError as e:
                last_err = LLMError("网络不可达: %s" % e.reason)
            except json.JSONDecodeError as e:
                last_err = LLMError("响应不是合法 JSON: %s" % e)
            if attempt < self.max_retries:
                time.sleep(0.5 * (2 ** attempt))
        raise last_err if last_err else LLMError("未知失败")

    @staticmethod
    def _parse(data: Dict[str, Any]) -> ChatResult:
        choices = data.get("choices") or []
        if not choices:
            raise LLMError("响应缺少 choices: %s" % json.dumps(data, ensure_ascii=False)[:300])
        msg = choices[0].get("message") or {}
        calls: List[ToolCall] = []
        for i, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function") or {}
            raw_args = fn.get("arguments") or "{}"
            if isinstance(raw_args, str):
                try:
                    args = json.loads(raw_args)
                except json.JSONDecodeError:
                    args = {"__raw__": raw_args}
            else:
                args = dict(raw_args)
            calls.append(ToolCall(id=tc.get("id") or "call_%d" % i,
                                  name=fn.get("name") or "", arguments=args))
        return ChatResult(
            content=msg.get("content") or "",
            tool_calls=calls,
            model=data.get("model") or "",
            usage=data.get("usage") or {},
        )
