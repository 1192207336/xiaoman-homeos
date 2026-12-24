"""身体与云端后端协议 + 真实设备后端（板端工具服务 over HTTP）。

端侧固件与模拟器实现同一套方法签名，所以板到之前写的 Agent 代码不用改，
只把 device.backend 从 sim 切到 device。板端服务由 firmware/harness_server.py 提供，
与官方预装的 CPM Harness 是两回事：我们只是把自己的设备能力（云台、灯）注册成工具。
"""
from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from .registry import ToolError


class BodyBackend:
    """身体：看、转、走、说、显示、听、IO。"""

    def check_precondition(self, name: str) -> bool:
        """技能前置检查，如 cloud_online / ptz_ready。默认恒为真。"""
        return True

    def ptz_goto(self, preset: str) -> Dict[str, Any]:
        raise NotImplementedError

    def ptz_move(self, yaw: float, pitch: float, speed: float = 1.0) -> Dict[str, Any]:
        raise NotImplementedError

    def chassis_move(self, direction: str, speed: float = 0.5,
                     duration: float = 0.5) -> Dict[str, Any]:
        raise NotImplementedError

    def camera_capture(self, preset: Optional[str], burst: int = 1) -> Dict[str, Any]:
        raise NotImplementedError

    def screen_show(self, title: str, body: str, buttons: List[str],
                    image: Optional[str] = None, bbox: Optional[List[float]] = None,
                    label: str = "", theme: str = "dark") -> Dict[str, Any]:
        raise NotImplementedError

    def ui_wait_confirm(self, timeout: float = 15.0, buttons: Optional[List[str]] = None,
                        allow_imu: bool = True) -> Dict[str, Any]:
        raise NotImplementedError

    def speaker_speak(self, text: str) -> Dict[str, Any]:
        raise NotImplementedError

    def mic_listen(self, seconds: float) -> Dict[str, Any]:
        raise NotImplementedError

    def gpio_write(self, pin: int, value: int) -> Dict[str, Any]:
        raise NotImplementedError

    def lamp_set(self, lamp: str, state: str) -> Dict[str, Any]:
        raise NotImplementedError


class CloudBackend:
    """云端理解：场景判断与票据识别。"""

    def vision_judge(self, question: str, frames: List[Dict[str, Any]],
                     evidence: bool = True) -> Dict[str, Any]:
        raise NotImplementedError

    def ocr_extract(self, frame: Dict[str, Any], fields: List[str],
                    doc_type: str = "") -> Dict[str, Any]:
        raise NotImplementedError


class DeviceBackend(BodyBackend):
    """真实松果 CAM：调用板上 harness_server 的 /tool/<name>。"""

    _ROUTES = {
        "ptz_goto": "ptz/goto",
        "ptz_move": "ptz/move",
        "camera_capture": "camera/capture",
        "screen_show": "screen/show",
        "speaker_speak": "speaker/speak",
        "speaker_play_wav": "speaker/play_wav",
        "ui_wait_confirm": "ui/wait_confirm",
        "mic_listen": "mic/listen",
        "gpio_write": "gpio/write",
        "lamp_set": "lamp/set",
        "chassis_move": "chassis/move",
    }

    def __init__(self, endpoint: str, token: str = "", timeout: float = 10.0,
                 frames_dir: Optional[Path] = None):
        if not endpoint:
            raise ToolError("未配置设备 endpoint")
        self.endpoint = endpoint.rstrip("/")
        self.token = token
        self.timeout = timeout
        self.frames_dir = Path(frames_dir) if frames_dir else None

    def _endpoint_url(self, url: str) -> str:
        """把板端自报的帧地址改写成当前实际连通的 endpoint（USB/热点切换时仍可下载）。"""
        if not url.startswith(("http://", "https://")):
            return url
        parsed = urllib.parse.urlparse(url)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        return self.endpoint + path

    def _headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        return headers

    def _call(self, route: str, payload: Dict[str, Any],
              timeout: Optional[float] = None) -> Dict[str, Any]:
        url = "%s/tool/%s" % (self.endpoint, route)
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=self._headers(), method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", "replace")[:300]
            except Exception:
                pass
            raise ToolError("设备 HTTP %s: %s" % (e.code, detail)) from e
        except urllib.error.URLError as e:
            raise ToolError("设备不可达: %s" % e.reason) from e
        try:
            result = json.loads(raw)
        except json.JSONDecodeError as e:
            raise ToolError("设备响应不是合法 JSON: %s" % raw[:200]) from e
        if not isinstance(result, dict):
            raise ToolError("设备响应应为 object")
        if result.get("ok") is False:
            raise ToolError("设备执行失败: %s" % result.get("error", "未知原因"))
        return result

    def _get(self, path: str) -> Dict[str, Any]:
        req = urllib.request.Request(self.endpoint + path, headers=self._headers(), method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
        except (urllib.error.HTTPError, urllib.error.URLError) as e:
            raise ToolError("设备不可达: %s" % e) from e
        try:
            return json.loads(raw)
        except json.JSONDecodeError as e:
            raise ToolError("设备响应不是合法 JSON: %s" % raw[:200]) from e

    def _download(self, url: str, frame_id: str) -> Path:
        """把板上的关键帧拉到本地，视觉模型只认本地文件。"""
        name = re.sub(r"[^A-Za-z0-9_.-]", "_", frame_id or url.rsplit("/", 1)[-1]) or "frame"
        if not name.lower().endswith((".jpg", ".jpeg", ".png")):
            name += ".jpg"
        dest = self.frames_dir / name
        req = urllib.request.Request(url, headers=self._headers(), method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                dest.write_bytes(resp.read())
        except (urllib.error.HTTPError, urllib.error.URLError, OSError) as e:
            raise ToolError("关键帧下载失败 %s: %s" % (url, e)) from e
        return dest

    def check_precondition(self, name: str) -> bool:
        if name == "cloud_online":
            return True  # 云端可用性由 Agent 侧判断
        try:
            return bool(self._get("/health").get("ok"))
        except ToolError:
            return False

    def ptz_goto(self, preset: str) -> Dict[str, Any]:
        return self._call(self._ROUTES["ptz_goto"], {"preset": preset})

    def ptz_move(self, yaw: float, pitch: float, speed: float = 1.0) -> Dict[str, Any]:
        return self._call(self._ROUTES["ptz_move"], {"yaw": yaw, "pitch": pitch, "speed": speed})

    def chassis_move(self, direction: str, speed: float = 0.5,
                     duration: float = 0.5) -> Dict[str, Any]:
        return self._call(self._ROUTES["chassis_move"],
                          {"direction": direction, "speed": speed, "duration": duration})

    def camera_capture(self, preset: Optional[str], burst: int = 1) -> Dict[str, Any]:
        result = self._call(self._ROUTES["camera_capture"], {"preset": preset, "burst": burst})
        if self.frames_dir is not None:
            self.frames_dir.mkdir(parents=True, exist_ok=True)
            for frame in result.get("frames") or []:
                url = frame.get("path", "")
                if url.startswith("http://") or url.startswith("https://"):
                    url = self._endpoint_url(url)
                    frame["remote_path"] = url
                    frame["path"] = str(self._download(url, frame.get("id", "")))
        return result

    def screen_show(self, title: str, body: str, buttons: List[str],
                    image: Optional[str] = None, bbox: Optional[List[float]] = None,
                    label: str = "", theme: str = "dark") -> Dict[str, Any]:
        payload: Dict[str, Any] = {"title": title, "body": body, "buttons": buttons}
        if image:
            payload["image"] = image
        if bbox:
            payload["bbox"] = list(bbox)
        if label:
            payload["label"] = label
        if theme and theme != "dark":
            payload["theme"] = theme
        return self._call(self._ROUTES["screen_show"], payload)

    def ui_wait_confirm(self, timeout: float = 15.0, buttons: Optional[List[str]] = None,
                        allow_imu: bool = True) -> Dict[str, Any]:
        timeout = max(0.0, min(float(timeout), 60.0))
        payload = {"timeout": timeout, "buttons": list(buttons or []),
                   "allow_imu": bool(allow_imu)}
        return self._call(self._ROUTES["ui_wait_confirm"], payload,
                          timeout=max(self.timeout, timeout + 5.0))

    def speaker_speak(self, text: str) -> Dict[str, Any]:
        return self._call(self._ROUTES["speaker_speak"], {"text": text})

    def speaker_play_wav(self, wav: bytes, timeout: float = 45.0) -> Dict[str, Any]:
        audio = wav or b""
        return self._call(self._ROUTES["speaker_play_wav"],
                          {"wav_base64": base64.b64encode(audio).decode("ascii")},
                          timeout=max(self.timeout, timeout))

    def mic_listen(self, seconds: float) -> Dict[str, Any]:
        return self._call(self._ROUTES["mic_listen"], {"seconds": seconds})

    def gpio_write(self, pin: int, value: int) -> Dict[str, Any]:
        return self._call(self._ROUTES["gpio_write"], {"pin": pin, "value": value})

    def lamp_set(self, lamp: str, state: str) -> Dict[str, Any]:
        return self._call(self._ROUTES["lamp_set"], {"lamp": lamp, "state": state})
