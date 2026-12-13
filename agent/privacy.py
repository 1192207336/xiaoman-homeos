"""入库前的脱敏：OCR 抽到的票据字段不原样落库。"""
from __future__ import annotations

import re
from typing import Dict

_PHONE_RE = re.compile(r"(\d{3})\d{4}(\d{4})")
_NAME_KEYS = ("收件人", "姓名", "寄件人", "联系人")
_ADDR_KEYS = ("地址", "收货地址", "寄件地址")
_PHONE_KEYS = ("手机", "电话", "联系方式")


def redact_phone(value: str) -> str:
    return _PHONE_RE.sub(r"\1****\2", value or "")


def redact_name(value: str) -> str:
    text = (value or "").strip()
    if len(text) <= 1:
        return text
    return text[0] + "*" * (len(text) - 1)


def redact_address(value: str) -> str:
    text = (value or "").strip()
    if len(text) <= 6:
        return text[:2] + "***"
    return text[:6] + "***"


def redact_fields(fields: Dict[str, str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for key, value in fields.items():
        text = str(value)
        if any(k in key for k in _PHONE_KEYS):
            text = redact_phone(text)
        elif any(k in key for k in _NAME_KEYS):
            text = redact_name(text)
        elif any(k in key for k in _ADDR_KEYS):
            text = redact_address(text)
        out[key] = text
    return out
