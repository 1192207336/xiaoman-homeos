"""端侧事件包接收端（Agent 侧）。

    python -m agent.cli ingest --port 8090
    # 板端 firmware/config.json: "upload_url": "http://<PC>:8090/ingest"

流程：Bearer 鉴权 → 包结构与体积校验 → 把帧从板端拉到本地 → 用同一套工具注册表
复核（vision.judge）→ 按结论分级推送并入库。看不清、取不到帧或云端不可用时不编造
结论，降级为人工确认。每次接收追加一行到 data/ingest.jsonl。

两个 token 互不相干：入站鉴权用 Agent 侧的 token，拉帧用板端 harness 的 token。
"""
from __future__ import annotations

import hmac
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .tools.builtin import PRESET_LABELS, build_registry
from .tools.registry import ToolContext, ToolError

MAX_BODY = 512 * 1024
MAX_FRAMES = 5
MAX_FRAME_BYTES = 8 * 1024 * 1024


class IngestError(ValueError):
    """事件包不合法（回 400）。"""


def validate_package(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise IngestError("事件包应为 object")
    frames = raw.get("frames")
    if not isinstance(frames, list) or not frames:
        raise IngestError("frames 不能为空")
    if len(frames) > MAX_FRAMES:
        raise IngestError("frames 最多 %d 张，收到 %d 张" % (MAX_FRAMES, len(frames)))
    out: List[Dict[str, Any]] = []
    for i, frame in enumerate(frames):
        if not isinstance(frame, dict):
            raise IngestError("frames[%d] 应为 object" % i)
        fid = str(frame.get("id") or "")
        path = str(frame.get("path") or "")
        if not fid or not path:
            raise IngestError("frames[%d] 缺 id 或 path" % i)
        if len(fid) > 64 or len(path) > 300:
            raise IngestError("frames[%d] 的 id 或 path 过长" % i)
        out.append({"id": fid, "path": path, "preset": str(frame.get("preset") or ""),
                    "ts": str(frame.get("ts") or ""), "w": frame.get("w"), "h": frame.get("h")})
    gate = raw.get("gate")
    if gate is not None and not isinstance(gate, dict):
        raise IngestError("gate 应为 object")
    preset = str(raw.get("preset") or "")
    if len(preset) > 24:
        raise IngestError("preset 过长")
    return {"ts": str(raw.get("ts") or ""), "preset": preset, "gate": gate or {}, "frames": out}


def _rewrite_frame_url(url: str, endpoint: str) -> str:
    """把板端自报的帧地址改写到当前连通的 endpoint（USB/热点切换时仍可下载）。"""
    if not endpoint or not url.startswith(("http://", "https://")):
        return url
    parsed = urllib.parse.urlsplit(url)
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    return endpoint.rstrip("/") + path


def fetch_frames(frames: List[Dict[str, Any]], frames_dir: Path, data_dir: Path,
                 token: str = "", timeout: float = 10.0,
                 endpoint: str = "") -> List[Dict[str, Any]]:
    """把帧落到本地：远程 URL 下载，本地路径必须落在数据目录内。"""
    frames_dir.mkdir(parents=True, exist_ok=True)
    root = Path(data_dir).resolve()
    out: List[Dict[str, Any]] = []
    for frame in frames:
        path = frame["path"]
        if path.startswith("http://") or path.startswith("https://"):
            name = re.sub(r"[^A-Za-z0-9_.-]", "_", frame["id"]) or "frame"
            if not name.lower().endswith((".jpg", ".jpeg", ".png")):
                name += ".jpg"
            dest = frames_dir / name
            headers = {"Authorization": "Bearer " + token} if token else {}
            fetch_url = _rewrite_frame_url(path, endpoint)
            req = urllib.request.Request(fetch_url, headers=headers, method="GET")
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = resp.read(MAX_FRAME_BYTES + 1)
            except (urllib.error.URLError, OSError) as e:
                raise ToolError("关键帧下载失败 %s: %s" % (fetch_url, e)) from e
            if len(data) > MAX_FRAME_BYTES:
                raise ToolError("关键帧超过 %d 字节上限: %s" % (MAX_FRAME_BYTES, path))
            dest.write_bytes(data)
            path = str(dest)
        else:
            local = Path(path).resolve()
            if root != local and root not in local.parents:
                raise ToolError("本地关键帧必须位于数据目录内: %s" % path)
            if not local.exists():
                raise ToolError("关键帧不存在: %s" % path)
            path = str(local)
        out.append(dict(frame, path=path))
    return out


def recheck_question(preset: str) -> str:
    return "%s是否有人或需要处理的异常" % PRESET_LABELS.get(preset, preset or "画面中")


class Ingest:
    """一次接收：事件包 → 复核结论、通知与记忆。"""

    def __init__(self, config: Any, registry: Any = None, memory: Any = None,
                 backend: Any = None, cloud: Any = None,
                 now_fn: Optional[Callable[[], datetime]] = None,
                 device_token: str = "", timeout: float = 10.0,
                 device_endpoint: str = ""):
        self.config = config
        self.registry = registry or build_registry()
        self.memory = memory
        self.backend = backend
        self.cloud = cloud
        self.now_fn = now_fn or datetime.now
        self.device_token = device_token
        self.timeout = timeout
        if not device_endpoint:
            device_endpoint = getattr(getattr(config, "device", None), "endpoint", "") or ""
        self.device_endpoint = device_endpoint
        self.log_path = Path(config.data_dir) / "ingest.jsonl"

    def handle(self, raw: Any) -> Dict[str, Any]:
        pkg = validate_package(raw)
        now = self.now_fn()
        gate = pkg["gate"]
        record: Dict[str, Any] = {
            "ts": now.replace(microsecond=0).isoformat(),
            "preset": pkg["preset"],
            "gate": {k: gate.get(k) for k in ("score", "votes", "reasons", "trigger")},
            "frames": [f["id"] for f in pkg["frames"]],
            "status": "",
            "detail": "",
        }
        try:
            frames = fetch_frames(pkg["frames"], self.config.frames_dir, self.config.data_dir,
                                  self.device_token, self.timeout, self.device_endpoint)
        except ToolError as e:
            return self._degrade(record, pkg, now, "关键帧取不到，无法复核：%s" % e)

        ctx = ToolContext(backend=self.backend, cloud=self.cloud, config=self.config,
                          now=lambda: now)
        for frame in frames:
            ctx.remember_frame(frame)
        ctx.last_frames = [f["id"] for f in frames]
        ctx.current_preset = pkg["preset"] or "home"

        try:
            obs = self.registry.call("vision.judge",
                                     {"question": recheck_question(pkg["preset"]), "evidence": True},
                                     ctx)
        except Exception as e:  # 云端不可用或设备后端没有云端理解：不编造结论
            return self._degrade(record, pkg, now, "复核失败：%s" % e)

        evidence = obs.get("evidence") or []
        first = evidence[0] if evidence and isinstance(evidence[0], dict) else {}
        abnormal = bool(obs.get("abnormal"))
        inconclusive = bool(obs.get("inconclusive"))
        conclusion = str(obs.get("conclusion") or obs.get("description") or "")
        label = PRESET_LABELS.get(pkg["preset"], pkg["preset"] or "画面")

        if inconclusive:
            status, level = "unverified", "human_confirm"
            title = "小满需要你确认：%s看不清" % label
            body = conclusion or "画面无法判断，需要你看一眼关键帧。"
        elif abnormal:
            status, level = "alert", "urgent"
            title = "小满告警：%s有异常" % label
            body = conclusion or "复核发现异常，请查看关键帧。"
        else:
            status, level = "normal", "info"
            title = "小满复核：%s无异常" % label
            body = conclusion or "复核未发现异常。"

        notify = self._push(ctx, level, title, body, [f["id"] for f in frames])
        if status == "alert":
            try:
                sp = self.registry.call("speaker.speak", {"text": ("注意：%s" % body)[:200],
                                                          "level": "urgent"}, ctx)
                if isinstance(sp, dict):
                    if sp.get("mode"):
                        record["speak_mode"] = sp["mode"]
                    if "muted" in sp:
                        record["speak_muted"] = bool(sp["muted"])
            except Exception as e:
                record["speak_error"] = str(e)

        event_id = None
        if self.memory is not None:
            fid = str(first.get("frame_id") or frames[0]["id"])
            frame = ctx.frames.get(fid, frames[0])
            event_id = self.memory.add(
                ts=now,
                room=str(obs.get("room") or pkg["preset"] or "home"),
                kind=str(obs.get("kind") or ("unverified" if inconclusive
                                             else ("abnormal" if abnormal else "check"))),
                summary=conclusion,
                entity=str(obs.get("entity", "")),
                confidence=float(obs.get("confidence", 0.0) or 0.0),
                result=status,
                frame_path=str(frame.get("path", "")),
                bbox=first.get("bbox") or [],
            )

        record.update(status=status, detail=conclusion, level=level,
                      notify_id=notify.get("id", ""), event_id=event_id, evidence=evidence)
        self._append(record)
        return {"ok": True, "status": status, "conclusion": conclusion,
                "notify_id": notify.get("id", ""), "event_id": event_id}

    def _degrade(self, record: Dict[str, Any], pkg: Dict[str, Any], now: datetime,
                 reason: str) -> Dict[str, Any]:
        ctx = ToolContext(backend=self.backend, cloud=self.cloud, config=self.config,
                          now=lambda: now)
        label = PRESET_LABELS.get(pkg["preset"], pkg["preset"] or "画面")
        notify = self._push(ctx, "human_confirm", "小满需要你确认：%s" % label, reason, [])
        record.update(status="degraded", detail=reason, level="human_confirm",
                      notify_id=notify.get("id", ""))
        self._append(record)
        return {"ok": True, "status": "degraded", "reason": reason,
                "notify_id": notify.get("id", "")}

    def _push(self, ctx: ToolContext, level: str, title: str, body: str,
              evidence: List[str]) -> Dict[str, Any]:
        return self.registry.call("notify.push", {
            "level": level, "title": title[:40], "body": body[:300],
            "evidence": [e for e in evidence if e][:5],
        }, ctx)

    def _append(self, record: Dict[str, Any]) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")


class _Handler(BaseHTTPRequestHandler):
    server_version = "xiaoman-ingest/1"
    ingest: Ingest = None  # 由 serve() 注入
    token: str = ""

    def log_message(self, fmt: str, *args: Any) -> None:
        pass

    def _send(self, code: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path.split("?")[0] == "/health":
            self._send(200, {"ok": True, "service": "ingest"})
        else:
            self._send(404, {"ok": False, "error": "未知路由"})

    def _drain(self, length: int) -> bytes:
        """按 Content-Length 读干请求体（有上限）。不读干就回包，客户端会收到连接重置。"""
        remaining = min(length, 4 * MAX_BODY)
        buf = b""
        while remaining > 0:
            chunk = self.rfile.read(min(65536, remaining))
            if not chunk:
                break
            buf += chunk
            remaining -= len(chunk)
        return buf

    def do_POST(self) -> None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._send(400, {"ok": False, "error": "Content-Length 不合法"})
            return
        body = self._drain(length) if length > 0 else b""
        if self.path.split("?")[0] != "/ingest":
            self._send(404, {"ok": False, "error": "未知路由"})
            return
        if length <= 0:
            self._send(400, {"ok": False, "error": "请求体为空"})
            return
        if length > MAX_BODY:
            self._send(413, {"ok": False, "error": "请求体超过 %d 字节" % MAX_BODY})
            return
        if self.token and not hmac.compare_digest(self.headers.get("Authorization", ""),
                                                  "Bearer " + self.token):
            self._send(401, {"ok": False, "error": "未授权"})
            return
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            self._send(400, {"ok": False, "error": "请求体不是合法 JSON: %s" % e})
            return
        try:
            result = self.ingest.handle(payload)
        except IngestError as e:
            self._send(400, {"ok": False, "error": str(e)})
            return
        except Exception as e:
            self._send(500, {"ok": False, "error": "接收失败: %s" % e})
            return
        self._send(200, result)


def serve(ingest: Ingest, host: str = "127.0.0.1", port: int = 8090,
          token: str = "") -> HTTPServer:
    """起接收端；单线程顺序处理，事件库与技能库不需要并发保护。"""
    handler = type("IngestHandler", (_Handler,), {"ingest": ingest, "token": token})
    return HTTPServer((host, port), handler)
