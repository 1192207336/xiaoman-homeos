"""MAP 设备请求签名与 OpenAI 兼容客户端签名接入测试。

运行：python -m unittest discover -s tests -p "test_map_sign.py" -v
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.config import Config, LLMConfig  # noqa: E402
from agent.llm import build_client  # noqa: E402
from agent.llm.base import LLMUnavailable  # noqa: E402
from agent.llm.map_sign import (MapDeviceSigner, SignedRequest, SignatureError,  # noqa: E402
                                build, canonical_body, der_to_raw, load_binding,
                                raw_to_der)
from agent.llm.openai_compat import OpenAICompatClient  # noqa: E402

NOW = 1766300000
NONCE = "fixed-nonce"


class FakeKey:
    def __init__(self):
        self.messages = []

    def sign(self, message):
        self.messages.append(message)
        return bytes(range(64))


class DerTest(unittest.TestCase):
    def test_raw_to_der_roundtrip(self):
        raw = (1).to_bytes(32, "big") + ((1 << 255) + 123).to_bytes(32, "big")
        self.assertEqual(der_to_raw(raw_to_der(raw)), raw)

    def test_bad_inputs(self):
        with self.assertRaises(SignatureError):
            der_to_raw(b"\x31\x00")
        with self.assertRaises(SignatureError):
            raw_to_der(b"short")


class WireFormatTest(unittest.TestCase):
    def test_get_signature_base_and_headers(self):
        key = FakeKey()
        req = build(key, "GET", "https://api.modelbest.cn/v1/models",
                    api_key="sk-test", now=NOW, nonce=NONCE)
        self.assertEqual(req.method, "GET")
        self.assertIsNone(req.body)
        self.assertNotIn("Content-Digest", req.headers)
        self.assertEqual(req.headers["Authorization"], "Bearer sk-test")
        params = ('("@method" "@authority" "@path" "@query" "authorization")'
                  ';created=%d;nonce="%s";alg="ecdsa-p256-sha256"' % (NOW, NONCE))
        self.assertEqual(req.headers["Signature-Input"], "maix=" + params)
        self.assertEqual(req.headers["Signature"],
                         "maix=:" + base64.b64encode(bytes(range(64))).decode("ascii") + ":")
        expected_base = "\n".join([
            '"@method": GET',
            '"@authority": api.modelbest.cn',
            '"@path": /v1/models',
            '"@query": ?',
            '"authorization": Bearer sk-test',
            '"@signature-params": ' + params,
        ])
        self.assertEqual(key.messages, [expected_base.encode("utf-8")])

    def test_post_canonical_body_and_digest(self):
        key = FakeKey()
        payload = {"model": "MiniCPM5-15B-A2.5B", "messages": [{"role": "user", "content": "你好"}]}
        req = build(key, "POST", "https://api.modelbest.cn/v1/chat/completions",
                    payload=payload, now=NOW, nonce=NONCE)
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.assertEqual(req.body, raw)
        self.assertIn("你好".encode("utf-8"), req.body)
        self.assertNotIn(b"\\u", req.body)
        digest = base64.b64encode(hashlib.sha256(raw).digest()).decode("ascii")
        self.assertEqual(req.headers["Content-Type"], "application/json")
        self.assertEqual(req.headers["Content-Digest"], "sha-256=:%s:" % digest)
        self.assertNotIn("Authorization", req.headers)
        params = ('("@method" "@authority" "@path" "@query" '
                  '"content-type" "content-digest")'
                  ';created=%d;nonce="%s";alg="ecdsa-p256-sha256"' % (NOW, NONCE))
        self.assertEqual(req.headers["Signature-Input"], "maix=" + params)
        base = key.messages[0].decode("utf-8")
        self.assertIn('"content-type": application/json\n', base)
        self.assertIn('"content-digest": sha-256=:%s:\n' % digest, base)
        self.assertIn('"@query": ?\n', base)

    def test_exact_body_is_preserved(self):
        key = FakeKey()
        exact = b'{"b":1,"a":2}'
        req = build(key, "POST", "https://api.modelbest.cn/v1/chat/completions",
                    body=exact, now=NOW, nonce=NONCE)
        self.assertEqual(req.body, exact)
        digest = base64.b64encode(hashlib.sha256(exact).digest()).decode("ascii")
        self.assertEqual(req.headers["Content-Digest"], "sha-256=:%s:" % digest)

    def test_rejects_unsafe_requests(self):
        key = FakeKey()
        with self.assertRaises(SignatureError):
            build(key, "GET", "http://api.modelbest.cn/v1/models")
        with self.assertRaises(SignatureError):
            build(key, "GET", "https://api.modelbest.cn/v1/models?x=1")
        with self.assertRaises(SignatureError):
            build(key, "GET", "https://api.modelbest.cn/v1/models", payload={"x": 1})
        with self.assertRaises(SignatureError):
            build(key, "GET", "https://api.modelbest.cn/v1/models#frag")
        with self.assertRaises(SignatureError):
            build(key, "POST", "https://u:p@api.modelbest.cn/v1/chat/completions", payload={})


class BindingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_binding(self, binding):
        (self.tmp / "binding.json").write_text(json.dumps(binding), encoding="utf-8")

    def test_load_binding_nested_and_flat(self):
        self.write_binding({"v": 1, "binding": {"state": "bound", "api_key": "sk-x",
                                                "base_url": "https://api.modelbest.cn",
                                                "account": "u", "binding_id": "b"}})
        info = load_binding(self.tmp)
        self.assertEqual(info.api_key, "sk-x")
        self.assertEqual(info.base_url, "https://api.modelbest.cn")
        self.assertNotIn("sk-x", repr(info))
        self.write_binding({"state": "bound", "api_key": "sk-y"})
        self.assertEqual(load_binding(self.tmp).api_key, "sk-y")

    def test_load_binding_rejects_unfinished(self):
        self.write_binding({"binding": {"state": "pending", "api_key": "sk-x"}})
        with self.assertRaises(SignatureError):
            load_binding(self.tmp)
        self.write_binding({"binding": {"state": "bound", "api_key": ""}})
        with self.assertRaises(SignatureError):
            load_binding(self.tmp)
        with self.assertRaises(SignatureError):
            load_binding(self.tmp / "missing")

    def test_config_validate_checks_state_dir(self):
        cfg = Config()
        cfg.llm = LLMConfig(backend="openai_compat", base_url="https://api.modelbest.cn/v1",
                            model="MiniCPM5-15B-A2.5B", map_state_dir=str(self.tmp))
        problems = cfg.validate()
        self.assertTrue(any("binding.json" in p for p in problems))
        self.assertTrue(any("device_p256.pem" in p for p in problems))
        self.write_binding({"binding": {"state": "bound", "api_key": "sk-x"}})
        (self.tmp / "device_p256.pem").write_text("not-a-key", encoding="utf-8")
        self.assertEqual(cfg.validate(), [])

    def test_env_maps_state_dir(self):
        cfg = Config()
        with mock.patch.dict(os.environ, {"XIAOMAN_MAP_STATE_DIR": ".tmp/modelbest"}):
            cfg._apply_env()
        self.assertEqual(cfg.llm.map_state_dir, ".tmp/modelbest")
        self.assertEqual(cfg.llm.map_state_path().name, "modelbest")

    def test_build_client_missing_credentials_fails_clearly(self):
        cfg = LLMConfig(backend="openai_compat", base_url="https://api.modelbest.cn/v1",
                        model="MiniCPM5-15B-A2.5B", map_state_dir=str(self.tmp / "missing"))
        with self.assertRaises(LLMUnavailable):
            build_client(cfg)

    @unittest.skipUnless(shutil.which("openssl"), "需要 openssl 命令行")
    def test_signer_with_real_p256_key_verifies(self):
        key_pem = subprocess.run(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout"],
                                 capture_output=True, check=True).stdout
        (self.tmp / "device_p256.pem").write_bytes(key_pem)
        self.write_binding({"binding": {"state": "bound", "api_key": "sk-device",
                                        "base_url": "https://api.modelbest.cn"}})
        signer = MapDeviceSigner.from_state_dir(self.tmp)
        self.assertNotIn("sk-device", repr(signer))
        signed = signer.post("https://api.modelbest.cn/v1/chat/completions",
                             payload={"model": "m", "messages": []}, now=NOW, nonce=NONCE)
        self.assertEqual(signed.headers["Authorization"], "Bearer sk-device")
        b64 = signed.headers["Signature"].split(":", 1)[1][:-1]
        raw = base64.b64decode(b64)
        self.assertEqual(len(raw), 64)
        sig_path = self.tmp / "sig.der"
        sig_path.write_bytes(raw_to_der(raw))
        pub_path = self.tmp / "pub.pem"
        subprocess.run(["openssl", "ec", "-in", str(self.tmp / "device_p256.pem"),
                        "-pubout", "-out", str(pub_path)], capture_output=True, check=True)
        # Recompute the signed base from the request (key.sign runs inside build).
        base = "\n".join([
            '"@method": POST',
            '"@authority": api.modelbest.cn',
            '"@path": /v1/chat/completions',
            '"@query": ?',
            '"authorization": Bearer sk-device',
            '"content-type": application/json',
            '"content-digest": %s' % signed.headers["Content-Digest"],
            '"@signature-params": %s' % signed.headers["Signature-Input"].split("=", 1)[1],
        ]).encode("utf-8")
        verify = subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(pub_path),
                                 "-signature", str(sig_path)], input=base, capture_output=True)
        self.assertEqual(verify.returncode, 0, verify.stderr.decode("utf-8", "replace"))
        self.assertIn(b"Verified OK", verify.stdout)

    @unittest.skipUnless(shutil.which("openssl"), "需要 openssl 命令行")
    def test_build_client_enables_signer(self):
        key_pem = subprocess.run(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout"],
                                 capture_output=True, check=True).stdout
        (self.tmp / "device_p256.pem").write_bytes(key_pem)
        self.write_binding({"binding": {"state": "bound", "api_key": "sk-device"}})
        cfg = LLMConfig(backend="openai_compat", base_url="https://api.modelbest.cn/v1",
                        model="MiniCPM5-15B-A2.5B", map_state_dir=str(self.tmp))
        client = build_client(cfg)
        self.assertIsInstance(client, OpenAICompatClient)
        self.assertIsInstance(client.signer, MapDeviceSigner)


class FakeResponse:
    def __init__(self, payload):
        self._raw = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self._raw


class FakeSigner:
    def __init__(self):
        self.calls = []

    def post(self, url, payload=None, body=None, **kwargs):
        self.calls.append((url, payload, body))
        raw = canonical_body(payload) if body is None else body
        n = len(self.calls)
        return SignedRequest("POST", url, {
            "Authorization": "Bearer sk-device",
            "Content-Type": "application/json",
            "Content-Digest": "sha-256=:" + base64.b64encode(hashlib.sha256(raw).digest()).decode() + ":",
            "Signature-Input": 'maix=(...);created=%d;nonce="n%d";alg="ecdsa-p256-sha256"' % (NOW + n, n),
            "Signature": "maix=:sig%d:" % n,
        }, raw)


class BytesResponse:
    def __init__(self, raw):
        self._raw = raw

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self._raw


class ClientSigningTest(unittest.TestCase):
    def response(self):
        return {"choices": [{"message": {"role": "assistant", "content": "收到"}}],
                "model": "MiniCPM5-15B-A2.5B", "usage": {"total_tokens": 3}}

    def test_signed_post_sends_signed_bytes_and_headers(self):
        signer = FakeSigner()
        client = OpenAICompatClient("https://api.modelbest.cn/v1", model="MiniCPM5-15B-A2.5B",
                                    signer=signer)
        with mock.patch.object(urllib.request, "urlopen", return_value=FakeResponse(self.response())) as m:
            res = client.chat([{"role": "user", "content": "你好"}])
        self.assertEqual(res.content, "收到")
        self.assertEqual(len(signer.calls), 1)
        req = m.call_args[0][0]
        self.assertEqual(req.full_url, "https://api.modelbest.cn/v1/chat/completions")
        sent = json.loads(req.data.decode("utf-8"))
        self.assertEqual(sent["model"], "MiniCPM5-15B-A2.5B")
        self.assertEqual(sent["messages"], [{"role": "user", "content": "你好"}])
        self.assertEqual(req.data, canonical_body(sent))
        headers = {k.lower(): v for k, v in req.header_items()}
        self.assertEqual(headers["authorization"], "Bearer sk-device")
        self.assertEqual(headers["signature"], "maix=:sig1:")
        self.assertIn("content-digest", headers)
        self.assertIn("signature-input", headers)

    def test_retry_resigns_each_attempt(self):
        signer = FakeSigner()
        client = OpenAICompatClient("https://api.modelbest.cn/v1", model="m",
                                    max_retries=1, signer=signer)
        err = urllib.error.HTTPError("https://api.modelbest.cn/v1/chat/completions", 500,
                                     "boom", None, io.BytesIO(b"boom"))
        seen = []

        def flaky(req, timeout=60):
            seen.append(req.get_header("Signature"))
            if len(seen) == 1:
                raise err
            return FakeResponse(self.response())

        with mock.patch.object(urllib.request, "urlopen", side_effect=flaky), \
                mock.patch("agent.llm.openai_compat.time.sleep"):
            res = client.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(res.content, "收到")
        self.assertEqual(len(signer.calls), 2)
        self.assertEqual(len(set(seen)), 2)

    def test_speech_collects_sse_audio_chunks(self):
        import struct

        signer = FakeSigner()
        client = OpenAICompatClient("https://api.modelbest.cn/v1", model="m", signer=signer)
        payload = b"\x00\x00" * 160
        fmt = b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, 16000, 32000, 2, 16)
        data = b"data" + struct.pack("<I", len(payload)) + payload
        wav = b"RIFF" + struct.pack("<I", 4 + len(fmt) + len(data)) + b"WAVE" + fmt + data
        part1, part2 = wav[:20], wav[20:]
        sse = (
            "event: speech.audio.delta\n"
            'data: {"type":"speech.audio.delta","audio":"%s"}\n\n'
            "event: speech.audio.delta\n"
            'data: {"type":"speech.audio.delta","audio":"%s"}\n\n'
            "event: speech.audio.done\n"
            'data: {"type":"speech.audio.done"}\n\n'
            % (base64.b64encode(part1).decode("ascii"), base64.b64encode(part2).decode("ascii"))
        ).encode("utf-8")
        with mock.patch.object(urllib.request, "urlopen",
                               return_value=BytesResponse(sse)) as m:
            audio = client.speech("该吃药了", model="VoxCPM2")
        self.assertEqual(audio, wav)
        req = m.call_args[0][0]
        self.assertEqual(req.full_url, "https://api.modelbest.cn/v1/audio/speech")
        sent = json.loads(req.data.decode("utf-8"))
        self.assertEqual(sent, {"model": "VoxCPM2", "input": "该吃药了", "response_format": "wav"})
        headers = {k.lower(): v for k, v in req.header_items()}
        self.assertEqual(headers["accept"], "text/event-stream")
        self.assertEqual(headers["authorization"], "Bearer sk-device")
        self.assertIn("signature", headers)

    def test_speech_finalizes_streaming_wav_header(self):
        signer = FakeSigner()
        client = OpenAICompatClient("https://api.modelbest.cn/v1", model="m",
                                    max_retries=0, signer=signer)
        import struct

        fmt = b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, 16000, 32000, 2, 16)
        raw = (b"RIFF" + b"\xff\xff\xff\xff" + b"WAVE" + fmt
               + b"data" + b"\xff\xff\xff\xff" + b"\x00\x00" * 8)
        sse = ('data: {"audio":"%s"}\n\n' % base64.b64encode(raw).decode("ascii")).encode("utf-8")
        with mock.patch.object(urllib.request, "urlopen", return_value=BytesResponse(sse)):
            audio = client.speech("hi")
        self.assertEqual(int.from_bytes(audio[4:8], "little"), len(audio) - 8)
        data_size_at = 12 + len(fmt) + 4
        self.assertEqual(int.from_bytes(audio[data_size_at:data_size_at + 4], "little"),
                         len(audio) - (data_size_at + 4))

    def test_plain_bearer_path_unchanged(self):
        client = OpenAICompatClient("https://api.example.com/v1", api_key="sk-plain",
                                    model="m", max_retries=0)
        with mock.patch.object(urllib.request, "urlopen", return_value=FakeResponse(self.response())) as m:
            res = client.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(res.content, "收到")
        req = m.call_args[0][0]
        headers = {k.lower(): v for k, v in req.header_items()}
        self.assertEqual(headers["authorization"], "Bearer sk-plain")
        self.assertNotIn("signature", headers)
        self.assertNotIn("content-digest", headers)
        self.assertEqual(json.loads(req.data.decode("utf-8"))["messages"][0]["content"], "hi")


if __name__ == "__main__":
    unittest.main()
