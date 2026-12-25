"""通知远程通道：在本地 jsonl 之外按配置向手机推送服务发一条 webhook。

默认只落本地 `data/notifications.jsonl`（离线可用）；配置了 `notify.webhook_url` 后，
`notify.push` 会再 POST 一次远程通道。远程失败不影响本地记录与工具调用结果，
失败原因写进返回值与通知记录的 `remote` 字段；错误信息不包含 URL（里面可能有 key）。

支持的 `notify.webhook_format`：
- `generic`：POST JSON `{id, ts, level, level_label, title, body, evidence}`，可带 Bearer token
- `ntfy`：POST 纯文本正文到 topic URL，标题放 `Title` 头（RFC 2047），级别映射 `Priority`
- `serverchan`：POST 表单 `title`/`desp` 到 Server酱 Turbo 的 `.send` 地址
- `wecom`：POST 企业微信群机器人 JSON `{msgtype:text, text:{content}}`
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from email.header import Header
from typing import Any, Dict, Optional, Tuple

FORMATS = ("generic", "ntfy", "serverchan", "wecom")
LEVEL_LABELS = {"info": "提醒", "warn": "注意", "urgent": "紧急", "human_confirm": "待确认"}
NTFY_PRIORITY = {"info": 2, "warn": 4, "urgent": 5, "human_confirm": 4}
WECOM_MAX_BYTES = 2048
USER_AGENT = "xiaoman-homeos/1"


def configured(cfg: Any) -> bool:
    return bool(getattr(cfg, "webhook_url", ""))


def _truncate_bytes(text: str, limit: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    return raw[:max(0, limit - 3)].decode("utf-8", "ignore") + "…"


def _redact(text: str, url: str) -> str:
    if url:
        text = text.replace(url, "<webhook>")
    return text


def build_request(cfg: Any,
                  record: Dict[str, Any]) -> Tuple[str, str, bytes, Dict[str, str]]:
    fmt = (getattr(cfg, "webhook_format", "generic") or "generic").strip().lower()
    url = str(getattr(cfg, "webhook_url", "") or "")
    token = str(getattr(cfg, "webhook_token", "") or "")
    level = str(record.get("level", "info"))
    label = LEVEL_LABELS.get(level, level)
    title = str(record.get("title", ""))
    body = str(record.get("body", ""))
    headers: Dict[str, str] = {"User-Agent": USER_AGENT}

    if fmt == "generic":
        payload = {
            "id": record.get("id", ""), "ts": record.get("ts", ""),
            "level": level, "level_label": label,
            "title": title, "body": body,
            "evidence": record.get("evidence", []),
        }
        headers["Content-Type"] = "application/json; charset=utf-8"
        if token:
            headers["Authorization"] = "Bearer " + token
        return url, "POST", json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers

    if fmt == "ntfy":
        headers["Content-Type"] = "text/plain; charset=utf-8"
        headers["Title"] = Header(title, "utf-8").encode()
        headers["Priority"] = str(NTFY_PRIORITY.get(level, 3))
        if token:
            headers["Authorization"] = "Bearer " + token
        return url, "POST", body.encode("utf-8"), headers

    if fmt == "serverchan":
        form = {
            "title": title[:32],
            "desp": "**[%s] %s**\n\n%s" % (label, title, body),
        }
        headers["Content-Type"] = "application/x-www-form-urlencoded; charset=utf-8"
        data = urllib.parse.urlencode(form).encode("utf-8")
        return url, "POST", data, headers

    if fmt == "wecom":
        content = _truncate_bytes("[%s] %s\n%s" % (label, title, body), WECOM_MAX_BYTES)
        headers["Content-Type"] = "application/json; charset=utf-8"
        payload = {"msgtype": "text", "text": {"content": content}}
        return url, "POST", json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers

    raise ValueError("未知推送格式 %r（支持 %s）" % (fmt, " / ".join(FORMATS)))


def _check_response(fmt: str, raw: str) -> str:
    if fmt not in ("serverchan", "wecom"):
        return ""
    try:
        data = json.loads(raw)
    except ValueError:
        return "返回非 JSON"
    if not isinstance(data, dict):
        return "返回非 JSON 对象"
    key = "code" if "code" in data else ("errcode" if "errcode" in data else "")
    if not key:
        return "响应缺少 code/errcode"
    if str(data.get(key)) == "0":
        return ""
    detail = str(data.get("message") or data.get("errmsg") or data.get("msg") or "")
    return "%s=%s %s" % (key, data.get(key), detail[:80])


def push_remote(cfg: Any, record: Dict[str, Any],
                timeout: Optional[float] = None) -> Dict[str, Any]:
    fmt = (getattr(cfg, "webhook_format", "generic") or "generic").strip().lower()
    url = str(getattr(cfg, "webhook_url", "") or "")
    out: Dict[str, Any] = {"configured": True, "channel": fmt, "ok": False,
                           "http_status": None, "error": ""}
    if timeout is None:
        timeout = float(getattr(cfg, "timeout", 5.0) or 5.0)
    started = time.monotonic()
    try:
        target, method, data, headers = build_request(cfg, record)
        req = urllib.request.Request(target, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", None) or resp.getcode() or 0)
            raw = resp.read(4096).decode("utf-8", "replace")
        out["http_status"] = status
        if not (200 <= status < 300):
            out["error"] = "HTTP %d" % status
        else:
            problem = _check_response(fmt, raw)
            if problem:
                out["error"] = "通道返回错误：" + problem
            else:
                out["ok"] = True
    except urllib.error.HTTPError as e:
        out["http_status"] = int(e.code)
        out["error"] = "HTTP %d" % int(e.code)
    except urllib.error.URLError as e:
        out["error"] = _redact("连接失败：%s" % (e.reason,), url)
    except Exception as e:  # 远程推送任何异常都不能打断主流程
        out["error"] = _redact("%s: %s" % (type(e).__name__, e), url)
    out["latency_ms"] = int((time.monotonic() - started) * 1000)
    return out
