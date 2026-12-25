"""通知推送通道测试：本地 jsonl 必写，远程 webhook 四种格式与失败降级。

运行：python -m unittest discover -s tests -p "test_notify.py" -v
"""
from __future__ import annotations

import io
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import unittest
import urllib.parse
from contextlib import redirect_stdout
from datetime import datetime
from email.header import decode_header, make_header
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.cli import main  # noqa: E402
from agent.config import Config  # noqa: E402
from agent.tools.builtin import build_registry  # noqa: E402
from agent.tools.registry import ToolContext  # noqa: E402

NOW = datetime(2026, 12, 25, 18, 30)
ARGS = {"level": "urgent", "title": "小满告警：门口有异常", "body": "门口有一名陌生人",
        "evidence": ["edge-1"]}


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class _WebhookServer:
    def __init__(self, status: int = 200, body: bytes = b'{"code":0,"errcode":0}'):
        self.requests = []
        self.status = status
        self.body = body
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                outer.requests.append({
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": raw,
                })
                self.send_response(outer.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(outer.body)))
                self.end_headers()
                self.wfile.write(outer.body)

            def log_message(self, *args):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d/hook" % self.httpd.server_port
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class NotifyTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = Config()
        self.cfg.data_dir = self.tmp
        self.cfg.ensure_dirs()
        self.registry = build_registry()
        self.servers = []

    def tearDown(self):
        for s in self.servers:
            s.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def server(self, status=200, body=b'{"code":0,"errcode":0}'):
        s = _WebhookServer(status, body)
        self.servers.append(s)
        return s

    def push(self, url="", fmt="generic", token="", args=None, timeout=3.0):
        self.cfg.notify.webhook_url = url
        self.cfg.notify.webhook_format = fmt
        self.cfg.notify.webhook_token = token
        self.cfg.notify.timeout = timeout
        ctx = ToolContext(backend=None, cloud=None, config=self.cfg, now=lambda: NOW)
        return self.registry.call("notify.push", dict(args or ARGS), ctx)

    def notifications(self):
        path = self.cfg.notify_log
        if not path.exists():
            return []
        return [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line]

    def raw_log(self):
        return self.cfg.notify_log.read_text(encoding="utf-8")


class NotifyChannelTest(NotifyTestBase):
    def test_local_only_when_no_webhook(self):
        result = self.push()
        self.assertEqual(set(result), {"pushed", "id", "level", "ts"})
        self.assertTrue(result["pushed"])
        self.assertEqual(result["level"], "urgent")
        notes = self.notifications()
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["title"], ARGS["title"])
        self.assertNotIn("remote", notes[0])

    def test_generic_webhook_posts_json_with_bearer(self):
        srv = self.server()
        result = self.push(srv.url + "/alert", "generic", "secret-token")
        self.assertTrue(result["pushed"])
        remote = result["remote"]
        self.assertTrue(remote["ok"])
        self.assertEqual(remote["channel"], "generic")
        self.assertEqual(remote["http_status"], 200)
        self.assertEqual(remote["error"], "")
        self.assertGreaterEqual(remote["latency_ms"], 0)

        self.assertEqual(len(srv.requests), 1)
        req = srv.requests[0]
        self.assertEqual(req["path"], "/hook/alert")
        self.assertEqual(req["headers"]["authorization"], "Bearer secret-token")
        self.assertIn("application/json", req["headers"]["content-type"])
        payload = json.loads(req["body"].decode("utf-8"))
        self.assertEqual(payload["id"], result["id"])
        self.assertEqual(payload["level"], "urgent")
        self.assertEqual(payload["level_label"], "紧急")
        self.assertEqual(payload["title"], ARGS["title"])
        self.assertEqual(payload["body"], ARGS["body"])
        self.assertEqual(payload["evidence"], ["edge-1"])
        self.assertEqual(payload["ts"], NOW.isoformat())

        notes = self.notifications()
        self.assertEqual(len(notes), 1)
        self.assertTrue(notes[0]["remote"]["ok"])
        self.assertEqual(notes[0]["remote"]["channel"], "generic")
        self.assertNotIn("secret-token", self.raw_log())
        self.assertNotIn(srv.url, self.raw_log())

    def test_ntfy_sets_priority_and_encoded_title(self):
        srv = self.server(body=b"")
        result = self.push(srv.url, "ntfy", "tk_123")
        self.assertTrue(result["remote"]["ok"])
        req = srv.requests[0]
        headers = req["headers"]
        self.assertEqual(headers["priority"], "5")
        self.assertEqual(str(make_header(decode_header(headers["title"]))), ARGS["title"])
        self.assertTrue(headers["title"].isascii())
        self.assertEqual(headers["authorization"], "Bearer tk_123")
        self.assertEqual(req["body"].decode("utf-8"), ARGS["body"])

        warn = dict(ARGS, level="warn")
        self.push(srv.url, "ntfy", args=warn)
        self.assertEqual(srv.requests[1]["headers"]["priority"], "4")
        info = dict(ARGS, level="info")
        self.push(srv.url, "ntfy", args=info)
        self.assertEqual(srv.requests[2]["headers"]["priority"], "2")

    def test_serverchan_form_and_app_error(self):
        srv = self.server(body=b'{"code":0,"message":"","data":{}}')
        result = self.push(srv.url, "serverchan")
        self.assertTrue(result["remote"]["ok"])
        form = urllib.parse.parse_qs(srv.requests[0]["body"].decode("utf-8"))
        self.assertEqual(form["title"][0], ARGS["title"])
        self.assertIn("**[紧急] 小满告警：门口有异常**", form["desp"][0])
        self.assertIn(ARGS["body"], form["desp"][0])

        srv.body = b'{"code":40001,"message":"bad sendkey"}'
        failed = self.push(srv.url, "serverchan")
        self.assertTrue(failed["pushed"])
        self.assertFalse(failed["remote"]["ok"])
        self.assertIn("code=40001", failed["remote"]["error"])
        self.assertIn("bad sendkey", failed["remote"]["error"])
        notes = self.notifications()
        self.assertEqual(len(notes), 2)
        self.assertTrue(notes[0]["remote"]["ok"])
        self.assertFalse(notes[1]["remote"]["ok"])
        self.assertIn("code=40001", notes[1]["remote"]["error"])

    def test_wecom_payload_and_errcode_failure(self):
        srv = self.server(body=b'{"errcode":0,"errmsg":"ok"}')
        result = self.push(srv.url, "wecom")
        self.assertTrue(result["remote"]["ok"])
        payload = json.loads(srv.requests[0]["body"].decode("utf-8"))
        self.assertEqual(payload["msgtype"], "text")
        content = payload["text"]["content"]
        self.assertTrue(content.startswith("[紧急] 小满告警：门口有异常\n"))
        self.assertIn(ARGS["body"], content)

        srv.body = b'{"errcode":93000,"errmsg":"invalid webhook url"}'
        failed = self.push(srv.url, "wecom")
        self.assertTrue(failed["pushed"])
        self.assertFalse(failed["remote"]["ok"])
        self.assertIn("errcode=93000", failed["remote"]["error"])

        srv.body = b"<html>gateway error</html>"
        html = self.push(srv.url, "wecom")
        self.assertTrue(html["pushed"])
        self.assertFalse(html["remote"]["ok"])
        self.assertIn("返回非 JSON", html["remote"]["error"])
        self.assertEqual(len(self.notifications()), 3)

    def test_http_error_and_unreachable_do_not_block_local_record(self):
        srv = self.server(status=500, body=b"boom")
        failed = self.push(srv.url, "generic")
        self.assertTrue(failed["pushed"])
        self.assertFalse(failed["remote"]["ok"])
        self.assertEqual(failed["remote"]["http_status"], 500)
        self.assertEqual(failed["remote"]["error"], "HTTP 500")
        self.assertEqual(len(self.notifications()), 1)
        self.assertFalse(self.notifications()[0]["remote"]["ok"])

        port = _free_port()
        dead_url = "http://127.0.0.1:%d/secret-key-123456" % port
        down = self.push(dead_url, "generic", timeout=1.0)
        self.assertTrue(down["pushed"])
        self.assertFalse(down["remote"]["ok"])
        self.assertIsNone(down["remote"]["http_status"])
        self.assertTrue(down["remote"]["error"])
        self.assertNotIn("secret-key-123456", down["remote"]["error"])
        self.assertNotIn("secret-key-123456", self.raw_log())
        self.assertEqual(len(self.notifications()), 2)

    def test_invalid_format_and_url_flagged_and_degrade(self):
        self.cfg.notify.webhook_url = "ftp://example.com/hook"
        self.cfg.notify.webhook_format = "email"
        self.cfg.notify.timeout = 0
        problems = self.cfg.validate()
        joined = "；".join(problems)
        self.assertIn("notify.webhook_url", joined)
        self.assertIn("notify.webhook_format", joined)
        self.assertIn("notify.timeout", joined)

        result = self.push("http://127.0.0.1:9/hook", "email")
        self.assertTrue(result["pushed"])
        self.assertFalse(result["remote"]["ok"])
        self.assertIn("未知推送格式", result["remote"]["error"])
        self.assertEqual(len(self.notifications()), 1)

    def test_config_load_and_env_override(self):
        path = self.tmp / "cfg.json"
        path.write_text(json.dumps({
            "data_dir": str(self.tmp),
            "notify": {"webhook_url": "https://push.example/hook",
                       "webhook_format": "ntfy", "webhook_token": "t1", "timeout": 2.5},
        }, ensure_ascii=False), encoding="utf-8")
        cfg = Config.load(path)
        self.assertEqual(cfg.notify.webhook_url, "https://push.example/hook")
        self.assertEqual(cfg.notify.webhook_format, "ntfy")
        self.assertEqual(cfg.notify.webhook_token, "t1")
        self.assertEqual(cfg.notify.timeout, 2.5)
        self.assertEqual(cfg.validate(), [])

        env = {
            "XIAOMAN_NOTIFY_WEBHOOK_URL": "https://env.example/hook",
            "XIAOMAN_NOTIFY_WEBHOOK_FORMAT": "wecom",
            "XIAOMAN_NOTIFY_WEBHOOK_TOKEN": "t2",
            "XIAOMAN_NOTIFY_TIMEOUT": "7",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            cfg2 = Config()
            cfg2._apply_env()
        self.assertEqual(cfg2.notify.webhook_url, "https://env.example/hook")
        self.assertEqual(cfg2.notify.webhook_format, "wecom")
        self.assertEqual(cfg2.notify.webhook_token, "t2")
        self.assertEqual(cfg2.notify.timeout, 7.0)


class NotifyCLITest(NotifyTestBase):
    def run_cli(self, cfg_path, extra):
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["--config", str(cfg_path), "notify",
                         "--level", "info", "--title", "推送自检", "--body", "小满推送通道测试"] + extra)
        return code, out.getvalue()

    def test_cli_local_only_and_remote_failure_exit_codes(self):
        cfg_path = self.tmp / "cfg.json"
        cfg_path.write_text(json.dumps({"data_dir": str(self.tmp)}), encoding="utf-8")
        code, out = self.run_cli(cfg_path, [])
        self.assertEqual(code, 0)
        self.assertIn("本地通知：", out)
        self.assertIn("远程推送：未配置", out)
        self.assertEqual(len(self.notifications()), 1)

        srv = self.server()
        cfg_path.write_text(json.dumps({"data_dir": str(self.tmp), "notify": {
            "webhook_url": srv.url, "webhook_format": "generic", "timeout": 2.0,
        }}), encoding="utf-8")
        code, out = self.run_cli(cfg_path, [])
        self.assertEqual(code, 0)
        self.assertIn("远程推送：成功（generic，HTTP 200", out)
        self.assertEqual(len(srv.requests), 1)
        self.assertEqual(len(self.notifications()), 2)

        srv.status = 503
        code, out = self.run_cli(cfg_path, [])
        self.assertEqual(code, 1)
        self.assertIn("远程推送：失败（generic，HTTP 503，HTTP 503）", out)
        self.assertEqual(len(self.notifications()), 3)


if __name__ == "__main__":
    unittest.main()
