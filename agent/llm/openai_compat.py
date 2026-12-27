"""OpenAI 兼容后端（MiniCPM 官方 API / vLLM / 任意兼容端点）。

只用标准库 urllib，不引入 SDK 依赖；协议变化时只改这一个文件。
"""
from __future__ import annotations

import base64
import json
import socket
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from .base import ChatResult, LLMError, LLMUnavailable, ToolCall
from .map_sign import SignatureError

_RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}

# api.modelbest.cn 同时返回 A 记录和多个不可达的 AAAA；Python 3.9 的
# socket.create_connection 会按 getaddrinfo 顺序串行连接，先卡在 IPv6 超时上
# 一分钟，导致 MAP 签名时间戳过期（401 invalid_device_proof）。把 IPv4 排前面、
# IPv6 留作兜底，相当于标准库版的 Happy Eyeballs 排序。
if not getattr(socket.getaddrinfo, "_xiaoman_ipv4_first", False):
    _orig_getaddrinfo = socket.getaddrinfo

    def _ipv4_first_getaddrinfo(*args, **kwargs):
        infos = _orig_getaddrinfo(*args, **kwargs)
        v4 = [i for i in infos if i[0] == socket.AF_INET]
        rest = [i for i in infos if i[0] != socket.AF_INET]
        return v4 + rest

    _ipv4_first_getaddrinfo._xiaoman_ipv4_first = True  # type: ignore[attr-defined]
    socket.getaddrinfo = _ipv4_first_getaddrinfo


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

    def speech(self, text: str, model: Optional[str] = None, response_format: str = "wav",
               voice: Optional[str] = None) -> bytes:
        """OpenAI 兼容语音合成：VoxCPM2 返回 SSE 音频流，这里拼成完整音频字节。"""
        if not text:
            raise LLMError("语音合成文本为空")
        body: Dict[str, Any] = {"model": model or "VoxCPM2", "input": text,
                                "response_format": response_format}
        if voice:
            body["voice"] = voice
        raw = self._post_bytes("/audio/speech", body, accept="text/event-stream")
        audio = self._collect_speech_audio(raw)
        if not audio:
            raise LLMError("语音合成没有返回音频")
        if response_format == "wav":
            if not audio.startswith(b"RIFF") or audio[8:12] != b"WAVE":
                raise LLMError("语音合成返回的不是合法 WAV（%d 字节）" % len(audio))
            audio = self._finalize_wav(audio)
        return audio

    # ---- 内部 ----
    def _prepare(self, url: str, body: Dict[str, Any], accept: str):
        plain_payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        if self.signer is not None:
            try:
                signed = self.signer.post(url, payload=body)
            except SignatureError as e:
                raise LLMUnavailable("请求签名失败: %s" % e) from e
            payload = signed.body or b""
            headers = dict(signed.headers)
        else:
            payload = plain_payload
            headers = {"Content-Type": "application/json"}
            if self.api_key:
                headers["Authorization"] = "Bearer " + self.api_key
        headers.setdefault("Accept", accept)
        return payload, headers

    def _post_bytes(self, path: str, body: Dict[str, Any], accept: str = "application/json",
                    decode_json: bool = False) -> Any:
        url = self.base_url + path
        last_err: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            payload, headers = self._prepare(url, body, accept)
            req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    raw = resp.read()
                if not decode_json:
                    return raw
                return json.loads(raw.decode("utf-8", "replace"))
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

    def _post(self, path: str, body: Dict[str, Any]) -> Dict[str, Any]:
        return self._post_bytes(path, body, decode_json=True)

    @staticmethod
    def _finalize_wav(data: bytes) -> bytes:
        """流式 WAV 的 RIFF/data 长度常是 0xFFFFFFFF，这里按实际字节数补齐。"""
        if len(data) < 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
            return data
        buf = bytearray(data)
        buf[4:8] = (len(buf) - 8).to_bytes(4, "little")
        i = 12
        while i + 8 <= len(buf):
            cid = bytes(buf[i:i + 4])
            size = int.from_bytes(buf[i + 4:i + 8], "little")
            if cid == b"data":
                buf[i + 4:i + 8] = (len(buf) - (i + 8)).to_bytes(4, "little")
                break
            if size == 0xFFFFFFFF or i + 8 + size > len(buf):
                break
            i += 8 + size + (size & 1)
        return bytes(buf)

    @staticmethod
    def _collect_speech_audio(raw: bytes) -> bytes:
        text = raw.decode("utf-8", "replace")
        chunks: List[bytes] = []
        for block in text.replace("\r\n", "\n").split("\n\n"):
            data_lines = [line[5:].lstrip() for line in block.split("\n")
                          if line.startswith("data:")]
            if not data_lines:
                continue
            data = "\n".join(data_lines).strip()
            if not data or data == "[DONE]":
                continue
            try:
                obj = json.loads(data)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            if obj.get("error"):
                raise LLMError("语音合成失败: %s" % str(obj["error"])[:200])
            audio = obj.get("audio")
            if isinstance(audio, str) and audio:
                try:
                    chunks.append(base64.b64decode(audio))
                except Exception as e:
                    raise LLMError("语音块不是合法 Base64: %s" % e) from e
        if not chunks:
            try:
                obj = json.loads(text)
            except json.JSONDecodeError:
                obj = {}
            if isinstance(obj, dict):
                if obj.get("error"):
                    raise LLMError("语音合成失败: %s" % str(obj["error"])[:200])
                audio = obj.get("audio")
                if isinstance(audio, str) and audio:
                    try:
                        chunks.append(base64.b64decode(audio))
                    except Exception as e:
                        raise LLMError("语音块不是合法 Base64: %s" % e) from e
        return b"".join(chunks)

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
