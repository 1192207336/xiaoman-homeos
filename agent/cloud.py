"""真实云端后端：把关键帧交给视觉模型判断、把票据交给 OCR 模型抽取。

这条路径需要可用的 OpenAI 兼容端点（MiniCPM-V / MiniCPM-OCR 或本地 vLLM）。
模型必须按约定返回 JSON；解析失败抛 ToolError，由 Planner 走重试与降级。
"""
from __future__ import annotations

import base64
import json
import mimetypes
import re
from pathlib import Path
from typing import Any, Dict, List

from .llm.base import LLMError
from .privacy import redact_fields
from .tools.backends import CloudBackend
from .tools.registry import ToolError

_JUDGE_SYSTEM = (
    "你是家庭巡检的视觉复核器。只根据画面回答，不确定就说不确定。"
    "必须输出 JSON，字段：conclusion(一句中文结论)、description(一句描述)、"
    "abnormal(布尔)、confidence(0-1)、inconclusive(布尔)、"
    "evidence(数组，每项含 label 与 bbox，bbox 为归一化 [x,y,w,h])。"
    "看不清或被遮挡时 inconclusive=true 且 evidence 可为空数组。"
)

_OCR_SYSTEM = (
    "你是票据字段抽取器。只输出 JSON：{\"fields\": {\"字段名\": \"值\"}}，"
    "画面里没有的字段不要编造。"
)


def _data_url(path: str) -> str:
    p = Path(path)
    if not p.exists():
        raise ToolError("关键帧不存在: %s" % path)
    mime = mimetypes.guess_type(p.name)[0] or "image/jpeg"
    return "data:%s;base64,%s" % (mime, base64.b64encode(p.read_bytes()).decode("ascii"))


def _extract_json(text: str) -> Dict[str, Any]:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise ToolError("模型未返回 JSON: %s" % (text or "")[:200])
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError as e:
        raise ToolError("模型返回的 JSON 不合法: %s" % e) from e


def _parse_ocr_fields(text: str) -> Dict[str, str]:
    try:
        raw = _extract_json(text)
    except ToolError as json_err:
        parsed: Dict[str, str] = {}
        for line in (text or "").splitlines():
            line = line.strip().lstrip("-*• ").strip()
            if not line:
                continue
            for sep in ("：", ":"):
                if sep in line:
                    key, _, value = line.partition(sep)
                    key, value = key.strip(), value.strip()
                    if key and value:
                        parsed[key] = value
                    break
        if parsed:
            return parsed
        raise json_err
    fields = raw.get("fields")
    if isinstance(fields, dict):
        return {str(k): str(v) for k, v in fields.items() if k}
    return {}


class LLMCloud(CloudBackend):
    def __init__(self, client: Any, vision_model: str = "", ocr_model: str = ""):
        self.client = client
        self.vision_model = vision_model or None
        self.ocr_model = ocr_model or self.vision_model

    def vision_judge(self, question: str, frames: List[Dict[str, Any]], evidence: bool = True) -> Dict[str, Any]:
        urls = [_data_url(f.get("path", "")) for f in frames]
        prompt = question if evidence else question + "（不需要给出证据区域）"
        try:
            res = self.client.chat_vision(prompt, urls, model=self.vision_model, system=_JUDGE_SYSTEM)
        except LLMError as e:
            raise ToolError("视觉模型调用失败: %s" % e) from e
        raw = _extract_json(res.content)
        ev = raw.get("evidence") or []
        normalized = []
        for item in ev:
            if not isinstance(item, dict):
                continue
            bbox = item.get("bbox") or []
            if isinstance(bbox, list) and len(bbox) == 4:
                try:
                    bbox = [round(float(v), 4) for v in bbox]
                except (TypeError, ValueError):
                    bbox = []
            else:
                bbox = []
            normalized.append({"frame_id": frames[0].get("id", "") if frames else "",
                              "bbox": bbox, "label": str(item.get("label", "")),
                              "verified": None})  # 真实模型的证据未经像素校验
        return {
            "question": question,
            "conclusion": str(raw.get("conclusion", "")),
            "description": str(raw.get("description", "")),
            "abnormal": bool(raw.get("abnormal", False)),
            "confidence": float(raw.get("confidence", 0.0) or 0.0),
            "inconclusive": bool(raw.get("inconclusive", False)),
            "evidence": normalized,
            "frame_ids": [f.get("id", "") for f in frames],
            "room": frames[0].get("preset", "") if frames else "",
            "kind": str(raw.get("kind", "check")),
            "entity": str(raw.get("entity", "")),
            "backend": "llm",
        }

    def ocr_extract(self, frame: Dict[str, Any], fields: List[str]) -> Dict[str, Any]:
        url = _data_url(frame.get("path", ""))
        prompt = "抽取这些字段：%s" % "、".join(fields)
        try:
            res = self.client.chat_vision(prompt, [url], model=self.ocr_model, system=_OCR_SYSTEM)
        except LLMError as e:
            raise ToolError("OCR 模型调用失败: %s" % e) from e
        picked = _parse_ocr_fields(res.content)
        return {"fields": redact_fields(picked), "redacted": True,
                "confidence": 0.8,
                "frame_id": frame.get("id", ""), "backend": "llm"}
