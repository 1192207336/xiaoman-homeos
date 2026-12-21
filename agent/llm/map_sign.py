"""MAP 设备绑定请求签名（RFC 9421 · ecdsa-p256-sha256 · label `maix`）。

线格式与板上官方 `map_demos/devsig.py` 保持一致：只签名 https GET/POST，
覆盖 `@method` `@authority` `@path` `@query`，带 key 时加 `authorization`，
POST 再加 `content-type` `content-digest`；签名体是 32 字节 r || 32 字节 s。
实现只用标准库 + `openssl` 命令行，私钥不出本机、不进日志。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

ALG = "ecdsa-p256-sha256"
LABEL = "maix"
SPKI_P256_LENGTH = 91
SPKI_PREFIX = bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d030107034200")


class SignatureError(RuntimeError):
    """无法生成合法签名。消息里不含私钥、nonce、API key 或签名值。"""


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _read_length(data: bytes, i: int):
    if i >= len(data):
        raise SignatureError("truncated DER")
    first = data[i]
    if first < 0x80:
        return first, i + 1
    n = first & 0x7F
    if n == 0 or n > 2 or i + 1 + n > len(data):
        raise SignatureError("unsupported DER length")
    return int.from_bytes(data[i + 1:i + 1 + n], "big"), i + 1 + n


def _read_integer(data: bytes, i: int):
    if i >= len(data) or data[i] != 0x02:
        raise SignatureError("expected a DER INTEGER")
    length, i = _read_length(data, i + 1)
    value = data[i:i + length]
    if len(value) != length or length == 0:
        raise SignatureError("truncated DER INTEGER")
    return int.from_bytes(value, "big"), i + length


def der_to_raw(der: bytes) -> bytes:
    """ECDSA-Sig-Value (DER SEQUENCE of two INTEGERs) -> 32 字节 r || 32 字节 s。"""
    if not der or der[0] != 0x30:
        raise SignatureError("not a DER SEQUENCE")
    length, i = _read_length(der, 1)
    if i + length != len(der):
        raise SignatureError("DER length does not match")
    r, i = _read_integer(der, i)
    s, i = _read_integer(der, i)
    if i != len(der):
        raise SignatureError("trailing bytes after the signature")
    if not (0 < r < 1 << 256 and 0 < s < 1 << 256):
        raise SignatureError("r or s out of range for P-256")
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def raw_to_der(raw: bytes) -> bytes:
    """der_to_raw 的逆运算。"""
    if len(raw) != 64:
        raise SignatureError("a raw ECDSA P-256 signature is 64 bytes")

    def integer(value: int) -> bytes:
        body = value.to_bytes(32, "big").lstrip(b"\x00") or b"\x00"
        if body[0] & 0x80:
            body = b"\x00" + body
        return b"\x02" + bytes([len(body)]) + body

    body = integer(int.from_bytes(raw[:32], "big")) + integer(int.from_bytes(raw[32:], "big"))
    return b"\x30" + (bytes([len(body)]) if len(body) < 0x80 else b"\x81" + bytes([len(body)])) + body


def _openssl_bin() -> str:
    return os.environ.get("XIAOMAN_OPENSSL") or "openssl"


def _run(args, input_bytes: Optional[bytes] = None) -> bytes:
    try:
        r = subprocess.run([_openssl_bin(), *args], input=input_bytes,
                           capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise SignatureError("openssl is not usable: %s" % type(e).__name__)
    if r.returncode:
        tail = r.stderr.decode(errors="replace").strip().splitlines()
        raise SignatureError("openssl failed: " + (tail[-1][:120] if tail else str(r.returncode)))
    return r.stdout


@dataclass
class DeviceKey:
    """已存在的 P-256 私钥文件；Agent 只读取，不生成也不打印。"""

    path: Path

    @classmethod
    def load(cls, path) -> "DeviceKey":
        p = Path(path)
        if not p.is_file():
            raise SignatureError("设备私钥不存在: %s" % p)
        key = cls(p)
        key.public_spki()
        return key

    def public_spki(self) -> bytes:
        der = _run(["ec", "-in", str(self.path), "-pubout", "-outform", "DER"])
        if len(der) != SPKI_P256_LENGTH or not der.startswith(SPKI_PREFIX):
            raise SignatureError("the device key is not a P-256 key")
        return der

    def sign(self, message: bytes) -> bytes:
        """对 message 做 SHA-256 后输出 64 字节 raw r||s；message 走 stdin，不落盘。"""
        return der_to_raw(_run(["dgst", "-sha256", "-sign", str(self.path)], input_bytes=message))


@dataclass
class SignedRequest:
    method: str
    url: str
    headers: Dict[str, str]
    body: Optional[bytes]


def canonical_body(payload: Any) -> bytes:
    """摘要和发送用同一份序列化：紧凑、UTF-8、不转义中文、无空格。"""
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def build(key: Any, method: str, url: str, payload: Any = None, api_key: Optional[str] = None,
          now: Optional[float] = None, nonce: Optional[str] = None,
          body: Optional[bytes] = None, sign_query: Optional[str] = None) -> SignedRequest:
    method = method.upper()
    parts = urlsplit(url)
    if method not in ("GET", "POST") or parts.scheme != "https" or not parts.hostname:
        raise SignatureError("only https GET and POST requests are signed")
    if parts.fragment or parts.username or parts.password or "#" in url:
        raise SignatureError("the signed URL must have no fragment or credentials")
    if sign_query is None:
        if parts.query or "?" in url:
            raise SignatureError("the signed URL must have no query; pass sign_query='?' plus the query to sign one")
        query = "?"
    else:
        if parts.query and sign_query != "?" + parts.query:
            raise SignatureError("sign_query must be '?' plus exactly the URL's own query string")
        if not parts.query and sign_query != "?":
            raise SignatureError("a URL without a query is signed with sign_query='?'")
        query = sign_query
    components = [("@method", method), ("@authority", parts.netloc.lower()),
                  ("@path", parts.path), ("@query", query)]
    headers: Dict[str, str] = {}
    if api_key is not None:
        headers["Authorization"] = "Bearer " + api_key
        components.append(("authorization", headers["Authorization"]))
    raw: Optional[bytes] = None
    if method == "POST":
        raw = body if body is not None else canonical_body(payload if payload is not None else {})
        digest = base64.b64encode(hashlib.sha256(raw).digest()).decode("ascii")
        headers["Content-Type"] = "application/json"
        headers["Content-Digest"] = "sha-256=:%s:" % digest
        components += [("content-type", headers["Content-Type"]),
                       ("content-digest", headers["Content-Digest"])]
    elif payload is not None or body is not None:
        raise SignatureError("a GET request has no body")
    fields = " ".join('"%s"' % name for name, _ in components)
    nonce = nonce or b64url(secrets.token_bytes(16))
    created = int(time.time() if now is None else now)
    params = '(%s);created=%d;nonce="%s";alg="%s"' % (fields, created, nonce, ALG)
    base = "\n".join(['"%s": %s' % (name, value) for name, value in components]
                     + ['"@signature-params": %s' % params])
    headers["Signature-Input"] = "%s=%s" % (LABEL, params)
    headers["Signature"] = "%s=:%s:" % (
        LABEL, base64.b64encode(key.sign(base.encode("utf-8"))).decode("ascii"))
    return SignedRequest(method, url, headers, raw)


@dataclass
class BindingInfo:
    api_key: str = field(repr=False)
    base_url: str = ""
    account: str = ""
    binding_id: str = ""
    expires_at: str = ""


def load_binding(state_dir) -> BindingInfo:
    path = Path(state_dir) / "binding.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SignatureError("无法读取绑定文件: %s" % path) from e
    if not isinstance(raw, dict):
        raise SignatureError("绑定文件格式不对: %s" % path)
    b = raw.get("binding") if isinstance(raw.get("binding"), dict) else raw
    if b.get("state") != "bound":
        raise SignatureError("设备绑定尚未完成（state=%r）" % b.get("state"))
    api_key = b.get("api_key")
    if not isinstance(api_key, str) or not api_key.strip():
        raise SignatureError("绑定文件里没有 api_key")
    return BindingInfo(api_key=api_key, base_url=str(b.get("base_url") or ""),
                       account=str(b.get("account") or ""),
                       binding_id=str(b.get("binding_id") or ""),
                       expires_at=str(b.get("expires_at") or ""))


class MapDeviceSigner:
    """读取 MAP 绑定目录，为每个请求现生成 nonce/时间戳并签名。"""

    def __init__(self, key: DeviceKey, api_key: str):
        if not api_key:
            raise SignatureError("缺少设备 API key")
        self._key = key
        self._api_key = api_key

    @classmethod
    def from_state_dir(cls, state_dir) -> "MapDeviceSigner":
        state = Path(state_dir).expanduser()
        binding = load_binding(state)
        key = DeviceKey.load(state / "device_p256.pem")
        return cls(key, binding.api_key)

    def __repr__(self) -> str:
        return "MapDeviceSigner(key=%s)" % self._key.path.name

    def sign(self, method: str, url: str, payload: Any = None, body: Optional[bytes] = None,
             now: Optional[float] = None, nonce: Optional[str] = None,
             sign_query: Optional[str] = None) -> SignedRequest:
        return build(self._key, method, url, payload=payload, api_key=self._api_key,
                     now=now, nonce=nonce, body=body, sign_query=sign_query)

    def get(self, url: str, **kwargs) -> SignedRequest:
        return self.sign("GET", url, **kwargs)

    def post(self, url: str, payload: Any = None, body: Optional[bytes] = None, **kwargs) -> SignedRequest:
        return self.sign("POST", url, payload=payload, body=body, **kwargs)
