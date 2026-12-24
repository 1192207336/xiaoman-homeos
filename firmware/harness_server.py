"""板端工具服务（device harness）：把身体能力暴露成 HTTP，供 Agent 的 DeviceBackend 调用。

注意与官方预装的 CPM Harness 区分：那是板上的端侧 Agent Runtime，这里只是我们
把自己接的外设（云台、灯）注册成工具的小服务，板到货后可以并进去。

路由与 agent/tools/backends.py 里 DeviceBackend._ROUTES 一一对应：
  POST /tool/ptz/goto        {"preset": "door"}
  POST /tool/ptz/move        {"yaw": -60, "pitch": 10, "speed": 1.0}
  POST /tool/camera/capture  {"preset": "door", "burst": 3}
  POST /tool/screen/show     {"title": ..., "body": ..., "buttons": [...],
                              "image": "帧URL或文件名(可选)", "bbox": [x,y,w,h], "label": "...",
                              "theme": "dark|ok|warn|danger"}
  POST /tool/speaker/speak   {"text": ...}
  POST /tool/speaker/play_wav {"wav_base64": ...}   # PC 代理 TTS 下发的 WAV
  POST /tool/ui/wait_confirm {"timeout": 15, "buttons": ["已服药", "稍后提醒"],
                              "allow_imu": true}      # 等触摸大按钮或 IMU 轻敲
  POST /tool/mic/listen      {"seconds": 2}
  POST /tool/gpio/write      {"pin": 3, "value": 1}
  POST /tool/lamp/set        {"lamp": "ceiling", "state": "blink"}
  POST /tool/chassis/move    {"direction": "forward", "speed": 0.5, "duration": 0.5}
另有：
  GET  /frames/<文件名>      取关键帧（Agent 下载到本地再交给视觉模型）
  GET  /health               设备自检
  GET  /gate/stats           端侧门控统计（检查帧数/通过/触发/分路命中/最后判定）

鉴权：Authorization: Bearer <token>，token 为空则不校验。
响应：{"ok": true, ...} 或 {"ok": false, "error": "..."}。

PC 联调（假设备）：
    python -m firmware.harness_server --stub --port 8080
板上（门控循环 + 工具服务同进程，推荐）：
    python harness_server.py --config config.json --with-gate
板上（只开工具服务，门控不跑）：
    python harness_server.py --config config.json
同一块板不要同时另起 main.py：两个进程各开一次摄像头/屏幕/PWM 会抢设备。
"""
import argparse
import base64
import json
import os
import socket
import threading

try:
    from .hal import HALNotReady, MaixHAL, StubHAL
except ImportError:  # 板上平铺上传时没有包结构
    from hal import HALNotReady, MaixHAL, StubHAL

_REASONS = {200: "OK", 400: "Bad Request", 401: "Unauthorized", 404: "Not Found",
            500: "Server Error", 501: "Not Implemented"}


def _ptz_goto(hal, payload):
    return hal.ptz_goto(payload["preset"])


def _ptz_move(hal, payload):
    return hal.ptz_move(float(payload["yaw"]), float(payload["pitch"]),
                        float(payload.get("speed", 1.0)))


def _camera_capture(hal, payload):
    return hal.camera_capture(payload.get("preset"), int(payload.get("burst", 1)))


def _resolve_frame_ref(hal, image):
    """screen/show 的 image 可以是帧 URL、frames/ 相对名或帧文件名，统一落到 frames_dir。"""
    if not image:
        return None
    from urllib.parse import urlparse

    raw = str(image)
    if raw.startswith("http://") or raw.startswith("https://"):
        raw = urlparse(raw).path
    raw = raw.replace("\\", "/")
    if "/frames/" in raw:
        raw = raw.rsplit("/frames/", 1)[-1]
    name = os.path.basename(raw)
    if not name or name in (".", ".."):
        raise ValueError("非法帧引用: %r" % image)
    return os.path.join(hal.frames_dir, name)


def _screen_show(hal, payload):
    return hal.screen_show(payload["title"], payload.get("body", ""),
                           payload.get("buttons") or [],
                           image=_resolve_frame_ref(hal, payload.get("image")),
                           bbox=payload.get("bbox"), label=payload.get("label", ""),
                           theme=payload.get("theme", "dark"))


def _speaker_speak(hal, payload):
    return hal.speaker_speak(payload["text"])


def _speaker_play_wav(hal, payload):
    raw = payload["wav_base64"]
    if not isinstance(raw, str) or not raw:
        raise ValueError("wav_base64 必须是非空字符串")
    try:
        data = base64.b64decode(raw, validate=True)
    except ValueError as e:
        raise ValueError("wav_base64 不是合法 Base64") from e
    return hal.speaker_play_wav(data)


def _ui_wait_confirm(hal, payload):
    timeout = float(payload.get("timeout", 15.0))
    if timeout < 0 or timeout > 60:
        raise ValueError("timeout 需在 0–60 秒内")
    buttons = payload.get("buttons") or []
    if not isinstance(buttons, list) or len(buttons) > 2:
        raise ValueError("buttons 最多 2 个")
    return hal.ui_wait_confirm(timeout=timeout,
                               buttons=[str(b)[:8] for b in buttons],
                               allow_imu=bool(payload.get("allow_imu", True)))


def _mic_listen(hal, payload):
    return hal.mic_listen(float(payload["seconds"]))


def _gpio_write(hal, payload):
    return hal.gpio_write(int(payload["pin"]), int(payload["value"]))


def _lamp_set(hal, payload):
    return hal.lamp_set(payload["lamp"], payload["state"])


def _chassis_move(hal, payload):
    return hal.chassis_move(payload["direction"], float(payload.get("speed", 0.5)),
                            float(payload.get("duration", 0.5)))


ROUTES = {
    "ptz/goto": _ptz_goto,
    "ptz/move": _ptz_move,
    "camera/capture": _camera_capture,
    "screen/show": _screen_show,
    "speaker/speak": _speaker_speak,
    "speaker/play_wav": _speaker_play_wav,
    "ui/wait_confirm": _ui_wait_confirm,
    "mic/listen": _mic_listen,
    "gpio/write": _gpio_write,
    "lamp/set": _lamp_set,
    "chassis/move": _chassis_move,
}


class Harness:
    def __init__(self, hal, token="", host="0.0.0.0", port=8080, gate_state=None):
        self.hal = hal
        self.token = token
        self.host = host
        self.port = port
        self.gate_state = gate_state if gate_state is not None else getattr(hal, "gate_state", None)

    def _gate_stats(self):
        state = self.gate_state
        if state is None:
            state = getattr(self.hal, "gate_state", None)
        if not state:
            return {"ok": True, "enabled": False, "running": False,
                    "frames_checked": 0, "passed": 0, "blocked": 0,
                    "triggered": 0, "uploads": 0, "false_alarms": 0,
                    "note": "门控未启动（启动 harness 时加 --with-gate）"}
        out = {"ok": True, "enabled": True}
        out.update(dict(state))
        return out

    # ---- 路由 ----
    def dispatch(self, method, path, headers, body):
        if method == "GET" and path == "/health":
            return 200, {"ok": True, "hal": type(self.hal).__name__,
                         "preset": getattr(self.hal, "preset", "")}
        if method == "GET" and path == "/gate/stats":
            return 200, self._gate_stats()
        if method == "GET" and path.startswith("/frames/"):
            return self._serve_frame(path[len("/frames/"):])
        if method != "POST" or not path.startswith("/tool/"):
            return 404, {"ok": False, "error": "未知路由 %s %s" % (method, path)}
        if self.token and headers.get("authorization", "") != "Bearer " + self.token:
            return 401, {"ok": False, "error": "未授权"}

        route = path[len("/tool/"):]
        handler = ROUTES.get(route)
        if handler is None:
            return 404, {"ok": False, "error": "未知工具 %s" % route}
        try:
            payload = json.loads(body.decode("utf-8")) if body else {}
        except ValueError:
            return 400, {"ok": False, "error": "请求体不是合法 JSON"}
        if not isinstance(payload, dict):
            return 400, {"ok": False, "error": "请求体应为 object"}

        try:
            result = handler(self.hal, payload)
        except HALNotReady as e:
            return 501, {"ok": False, "error": str(e)}
        except (KeyError, TypeError, ValueError) as e:
            return 400, {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
        except Exception as e:  # 硬件类故障
            return 500, {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}

        out = {"ok": True}
        if isinstance(result, dict):
            out.update(result)
        return 200, out

    def _serve_frame(self, name):
        if not name or "/" in name or "\\" in name or ".." in name:
            return 400, {"ok": False, "error": "非法文件名"}
        path = os.path.join(self.hal.frames_dir, name)
        if not os.path.exists(path):
            return 404, {"ok": False, "error": "帧不存在"}
        with open(path, "rb") as fh:
            return 200, ("image/jpeg", fh.read())

    # ---- HTTP ----
    def serve_forever(self):
        srv = socket.socket()
        try:
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        except Exception:
            pass
        srv.bind((self.host, self.port))
        srv.listen(4)
        self.port = srv.getsockname()[1]
        while True:
            conn, _addr = srv.accept()
            try:
                self._serve_conn(conn)
            except Exception:
                pass  # 单个连接出错不影响服务
            finally:
                try:
                    conn.close()
                except Exception:
                    pass

    def _serve_conn(self, conn):
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = conn.recv(4096)
            if not chunk:
                return
            data += chunk
        head, _, rest = data.partition(b"\r\n\r\n")
        lines = head.decode("utf-8", "replace").split("\r\n")
        parts = lines[0].split(" ")
        method = parts[0] if parts else ""
        path = parts[1] if len(parts) > 1 else "/"
        headers = {}
        for line in lines[1:]:
            if ":" in line:
                key, _, value = line.partition(":")
                headers[key.strip().lower()] = value.strip()
        length = int(headers.get("content-length", "0") or 0)
        while len(rest) < length:
            chunk = conn.recv(4096)
            if not chunk:
                break
            rest += chunk
        status, payload = self.dispatch(method, path.split("?")[0], headers, rest[:length])
        self._send(conn, status, payload)

    def _send(self, conn, status, payload):
        if isinstance(payload, tuple):
            ctype, body = payload
        else:
            ctype = "application/json; charset=utf-8"
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        head = ("HTTP/1.1 %d %s\r\nContent-Type: %s\r\nContent-Length: %d\r\n"
                "Connection: close\r\n\r\n" % (status, _REASONS.get(status, "OK"), ctype, len(body)))
        raw = head.encode("utf-8") + body
        try:
            conn.sendall(raw)
        except AttributeError:
            conn.send(raw)


def build_hal(cfg, stub, port):
    if stub:
        return StubHAL(cfg.get("frames_dir", "frames"), "http://127.0.0.1:%d" % port,
                       cfg.get("presets"))
    return MaixHAL(cfg)


def start_gate(hal, cfg, gate_state=None):
    """在后台线程里跑端侧门控循环，与 HTTP 工具服务共用同一个 HAL。"""
    try:
        from .main import run as gate_run
    except ImportError:  # 板上平铺上传时没有包结构
        from main import run as gate_run

    state = gate_state if gate_state is not None else {}
    hal.gate_state = state
    stop_event = threading.Event()

    def log(msg):
        print("[gate] %s" % msg, flush=True)

    thread = threading.Thread(target=gate_run, args=(hal, cfg),
                              kwargs={"log": log, "stop_event": stop_event,
                                      "stats_sink": state},
                              name="edge-gate", daemon=True)
    thread.start()
    return thread, stop_event


def main(argv=None):
    parser = argparse.ArgumentParser(description="小满板端工具服务（device harness）")
    parser.add_argument("--config", default="config.json")
    parser.add_argument("--stub", action="store_true", help="用假设备起服务（PC 联调）")
    parser.add_argument("--with-gate", action="store_true",
                        help="同进程后台跑端侧门控循环（板上推荐；不要再另起 main.py）")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args(argv)

    cfg = {}
    if os.path.exists(args.config):
        with open(args.config, encoding="utf-8") as fh:
            cfg = json.load(fh)
    hal = build_hal(cfg, args.stub, args.port)
    gate_state = None
    if args.with_gate:
        gate_state = {}
        start_gate(hal, cfg, gate_state)
        print("gate: 门控循环已在后台线程启动")
    print("harness: %s on %s:%d" % (type(hal).__name__, args.host, args.port), flush=True)
    Harness(hal, token=cfg.get("token", ""), host=args.host, port=args.port,
            gate_state=gate_state).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
