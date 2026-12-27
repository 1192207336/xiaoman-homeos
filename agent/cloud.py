"""真实云端后端：把关键帧交给视觉模型判断、把票据交给 OCR 模型抽取。

这条路径需要可用的 OpenAI 兼容端点（MiniCPM-V / MiniCPM-OCR 或本地 vLLM）。
模型必须按约定返回 JSON；解析失败抛 ToolError，由 Planner 走重试与降级。
"""
from __future__ import annotations

import base64
import io
import json
import mimetypes
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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

_MED_OCR_SYSTEM = (
    "你是药盒标签识别器。只根据画面读取药盒正面清晰可见的信息，只输出 JSON："
    "{\"fields\": {\"药名\": \"值\", \"规格\": \"值\", \"用法用量\": \"值\"}}，"
    "不要 Markdown、不要标题；画面里看不清或没有的字段填空字符串，不要猜测，不要编造。"
)


def _data_url(path: str) -> str:
    p = Path(path)
    if not p.exists():
        raise ToolError("关键帧不存在: %s" % path)
    mime = mimetypes.guess_type(p.name)[0] or "image/jpeg"
    return "data:%s;base64,%s" % (mime, base64.b64encode(p.read_bytes()).decode("ascii"))


def _balanced_json_object(text: str) -> str:
    """从混杂文本里取出第一个括号配平的 JSON 对象，避免贪婪匹配把后面无关的 } 吞进来。"""
    text = text or ""
    start = text.find("{")
    while start != -1:
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return text[start:i + 1]
        tail = text[start:].rstrip()
        if depth > 0 and depth <= 8:
            return tail + "}" * depth
        start = text.find("{", start + 1)
    return ""


def _fix_json_at(s: str, err: json.JSONDecodeError) -> Optional[str]:
    """按 JSONDecodeError 报的位置做一步保守修复，修不了返回 None。"""
    pos = err.pos
    msg = err.msg or ""
    if msg.startswith("Expecting ',' delimiter"):
        prev = s[:pos].rstrip()
        nxt = s[pos:].lstrip()
        if prev and nxt and prev[-1] not in ",:[{" and nxt[0] not in ",:]}":
            return s[:pos] + ", " + s[pos:]
        return None
    if msg.startswith("Invalid control character"):
        ch = s[pos:pos + 1]
        if ch == "\n":
            return s[:pos] + "\\n" + s[pos + 1:]
        if ch == "\r":
            return s[:pos] + "\\r" + s[pos + 1:]
        if ch == "\t":
            return s[:pos] + "\\t" + s[pos + 1:]
        return None
    if msg.startswith("Unterminated string"):
        i = pos + 1
        while i < len(s):
            if s[i] == "\\":
                i += 2
                continue
            if s[i] == '"':
                break
            if s[i] in "\r\n":
                return s[:i] + "\\n" + s[i + 1:]
            i += 1
        return None
    if msg.startswith("Expecting ':' delimiter"):
        prev = s[:pos].rstrip()
        if prev and prev[-1] == '"':
            return s[:pos] + ": " + s[pos:]
        return None
    if msg.startswith("Extra data"):
        return s[:pos].rstrip()
    return None


def _extract_json(text: str) -> Dict[str, Any]:
    chunk = _balanced_json_object(text)
    if not chunk:
        raise ToolError("模型未返回 JSON: %s" % (text or "")[:200])
    candidate = re.sub(r"^```(?:json)?\s*|\s*```$", "", chunk.strip(), flags=re.I)
    candidate = re.sub(r",\s*([}\]])", r"\1", candidate)
    last_err: Optional[json.JSONDecodeError] = None
    for _ in range(12):
        try:
            obj = json.loads(candidate)
        except json.JSONDecodeError as e:
            last_err = e
            fixed = _fix_json_at(candidate, e)
            if not fixed or fixed == candidate:
                break
            candidate = fixed
            continue
        if isinstance(obj, dict):
            return obj
        raise ToolError("模型返回的 JSON 顶层不是对象: %s" % candidate[:200])
    raise ToolError("模型返回的 JSON 不合法: %s" % last_err) from last_err


def _normalize_bbox(bbox: Any) -> List[float]:
    """模型常把 bbox 写成 0–1000 的 [x1,y1,x2,y2]；统一成 0–1 的 [x,y,w,h]。"""
    if not isinstance(bbox, list) or len(bbox) != 4:
        return []
    try:
        vals = [float(v) for v in bbox]
    except (TypeError, ValueError):
        return []
    if max(vals) > 1.0:
        vals = [v / 1000.0 for v in vals]
    x1, y1, x2, y2 = vals
    if x2 > x1 and y2 > y1 and (x1 + x2 > 1.0 or y1 + y2 > 1.0):
        vals = [x1, y1, x2 - x1, y2 - y1]
    return [round(min(1.0, max(0.0, v)), 4) for v in vals]


_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_OCR_PLACEHOLDERS = {"image", "img", "无", "未知", "看不清", "无法识别", "未识别",
                     "未识别到", "未找到", "没有", "none", "null", "n/a", "na"}
_DOSAGE_FORMS = ("缓释片", "分散片", "肠溶片", "咀嚼片", "泡腾片", "口崩片", "含片",
                 "胶囊", "颗粒", "口服液", "混悬液", "混悬剂", "注射液", "软膏", "乳膏",
                 "滴眼液", "喷雾剂", "糖浆", "凝胶", "洗剂", "搽剂", "贴", "栓", "丸",
                 "散", "酊", "片")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _strip_md(text: str) -> str:
    s = _MD_IMAGE_RE.sub(" ", text or "")
    s = _MD_LINK_RE.sub(r"\1", s)
    s = s.replace("**", "").replace("__", "").replace("`", "")
    s = s.strip().strip("*_# ").strip()
    if s.lower() in _OCR_PLACEHOLDERS:
        return ""
    return s


def _drug_name_score(name: str) -> Tuple[int, int]:
    """给候选药名打分：带剂型后缀优先，其次更长的中文名；明显像乱码的记 0 分。"""
    s = _strip_md(name)
    if not s or len(s) > 20:
        return (0, 0)
    if not _CJK_RE.search(s):
        return (0, 0)
    if any(ch in s for ch in "!！?？。，,.；;\t\n"):
        return (0, 0)
    has_form = any(tok in s for tok in _DOSAGE_FORMS)
    return (2 if has_form else 1, min(len(s), 12))


def _pick_drug_name(candidates: List[str]) -> str:
    best = ""
    best_score = (0, 0)
    for cand in candidates:
        score = _drug_name_score(cand)
        if score > best_score:
            best, best_score = cand, score
    return _strip_md(best) if best_score[0] > 0 else ""


def _parse_ocr_fields(text: str, doc_type: str = "") -> Dict[str, str]:
    try:
        raw = _extract_json(text)
    except ToolError as json_err:
        parsed: Dict[str, str] = {}
        headings: List[str] = []
        plain: List[str] = []
        for raw_line in (text or "").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith("#"):
                heading = _strip_md(line.lstrip("#").strip())
                if heading:
                    headings.append(heading)
                continue
            line = line.lstrip("-*• ").strip()
            matched_sep = False
            for sep in ("：", ":"):
                if sep in line:
                    key, _, value = line.partition(sep)
                    key, value = _strip_md(key), _strip_md(value)
                    if key and value:
                        parsed[key] = value
                    matched_sep = True
                    break
            if not matched_sep and _strip_md(line):
                plain.append(_strip_md(line))
        # 实测 MiniCPM-OCR 常把药名输出成 Markdown 标题或纯文本，且会夹带别的标题
        if doc_type == "medicine" and not any(
                any(h in key for h in ("药名", "药品", "名称", "通用名", "商品名", "品名"))
                for key in parsed):
            candidate = _pick_drug_name(headings + plain)
            if candidate:
                parsed = {"药名": candidate, **parsed}
        if parsed:
            return parsed
        raise json_err
    fields = raw.get("fields")
    if isinstance(fields, dict):
        return {str(k): str(v) for k, v in fields.items() if k}
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items()
                if k and isinstance(v, (str, int, float))}
    return {}


# 全图漏检边缘/偏暗小目标时，按四角裁出局部放大图复核（归一化 x,y,w,h，角块重叠 0.1）
_RECHECK_REGIONS: List[Tuple[str, float, float, float, float]] = [
    ("左下角", 0.0, 0.45, 0.55, 0.55),
    ("右下角", 0.45, 0.45, 0.55, 0.55),
    ("左上角", 0.0, 0.0, 0.55, 0.55),
    ("右上角", 0.45, 0.0, 0.55, 0.55),
]


def _crop_tiles(path: str) -> List[Tuple[str, Tuple[float, float, float, float], str]]:
    """把原图四个角裁出并放大 2 倍，返回 (区域名, 归一化区域, data url)。缺 Pillow/读图失败返回 []。"""
    try:
        from PIL import Image
    except Exception:
        return []
    p = Path(path or "")
    if not p.exists():
        return []
    try:
        with Image.open(p) as src:
            img = src.convert("RGB")
            w, h = img.size
            out = []
            for name, rx, ry, rw, rh in _RECHECK_REGIONS:
                box = (int(round(rx * w)), int(round(ry * h)),
                       int(round((rx + rw) * w)), int(round((ry + rh) * h)))
                tile = img.crop(box)
                tile = tile.resize((tile.width * 2, tile.height * 2), Image.LANCZOS)
                buf = io.BytesIO()
                tile.save(buf, format="JPEG", quality=90)
                url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
                out.append((name, (rx, ry, rw, rh), url))
            return out
    except Exception:
        return []


def _ocr_crop_tiles(path: str) -> List[Tuple[str, str]]:
    """实拍药盒整图容易退化成占位符或乱猜：裁出中间/中下/中带区域再试，返回 (区域名, data url)。"""
    try:
        from PIL import Image
    except Exception:
        return []
    p = Path(path or "")
    if not p.exists():
        return []
    regions = [
        ("中间", 0.25, 0.25, 0.5, 0.5),
        ("中下", 0.22, 0.36, 0.56, 0.44),
        ("中带", 0.28, 0.32, 0.67, 0.30),
        ("中下带", 0.28, 0.46, 0.72, 0.34),
    ]
    try:
        with Image.open(p) as src:
            img = src.convert("RGB")
            w, h = img.size
            out = []
            for name, rx, ry, rw, rh in regions:
                box = (int(round(rx * w)), int(round(ry * h)),
                       int(round((rx + rw) * w)), int(round((ry + rh) * h)))
                tile = img.crop(box)
                buf = io.BytesIO()
                tile.save(buf, format="JPEG", quality=90)
                url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
                out.append((name, url))
            return out
    except Exception:
        return []


def _ocr_quality(fields: Dict[str, Any]) -> Tuple[int, int, int]:
    """比较两次药盒 OCR 结果谁更可信：药名带剂型后缀 > 药名更长 > 非空字段更多。"""
    name = ""
    for key, val in (fields or {}).items():
        if any(h in key for h in ("药名", "药品", "名称", "通用名", "商品名", "品名")):
            name = str(val or "")
    form_score, name_len = _drug_name_score(name)
    nonempty = sum(1 for v in (fields or {}).values() if str(v or "").strip())
    return (form_score, name_len, nonempty)


def _has_text_fields(fields: Dict[str, Any]) -> bool:
    return any(str(v or "").strip() for v in (fields or {}).values())


def _has_bbox_evidence(result: Dict[str, Any]) -> bool:
    return any(isinstance(ev, dict) and len(ev.get("bbox") or []) == 4
               for ev in result.get("evidence") or [])


_QUESTION_STOP_PHRASES = (
    "在什么位置", "什么位置", "在哪里", "在哪儿", "哪里", "哪儿", "在哪",
    "画面里", "画面", "有没有", "有没", "帮我", "看看", "找一下", "找找",
    "请问", "一下", "我的", "位置", "吗", "呢", "的", "里",
    "？", "?", "。", "，", ",", "！", "!", "：", ":",
)
_EN_QUESTION_WORDS = frozenset(("the", "is", "are", "where", "there", "what", "any", "in", "on", "at"))


def _question_tokens(question: str) -> List[str]:
    text = str(question or "")
    for stop in sorted(_QUESTION_STOP_PHRASES, key=len, reverse=True):
        text = text.replace(stop, " ")
    tokens: List[str] = []
    for word in re.findall(r"[A-Za-z0-9]{2,}", text):
        low = word.lower()
        if low not in _EN_QUESTION_WORDS:
            tokens.append(low)
    tokens.extend(re.findall(r"[\u4e00-\u9fff]", text))
    return tokens


def _recheck_score(question: str, labels: List[str], rest: str,
                   confidence: Any) -> Tuple[int, int, float]:
    """优先证据标签命中原问题关键词，其次结论文本，最后置信度。"""
    tokens = set(_question_tokens(question))
    label_text = " ".join(labels).lower()
    rest_text = str(rest or "").lower()
    label_overlap = sum(1 for t in tokens if t in label_text)
    rest_overlap = sum(1 for t in tokens if t in rest_text)
    return (label_overlap, rest_overlap, float(confidence or 0.0))


class LLMCloud(CloudBackend):
    def __init__(self, client: Any, vision_model: str = "", ocr_model: str = "",
                 tts_model: str = "VoxCPM2"):
        self.client = client
        self.vision_model = vision_model or None
        self.ocr_model = ocr_model or self.vision_model
        self.tts_model = tts_model or "VoxCPM2"

    def _ask_judge(self, prompt: str, urls: List[str]) -> Dict[str, Any]:
        try:
            res = self.client.chat_vision(prompt, urls, model=self.vision_model, system=_JUDGE_SYSTEM)
        except LLMError as e:
            raise ToolError("视觉模型调用失败: %s" % e) from e
        return _extract_json(res.content)

    def _recheck_crop(self, frame: Dict[str, Any], result: Dict[str, Any]) -> Dict[str, Any]:
        """全图没给出有效框时，四个角都裁开放大重问，按目标关键词与置信度挑最佳候选。"""
        tiles = _crop_tiles(frame.get("path", ""))
        if not tiles:
            return result
        tried: List[str] = []
        best = None
        for name, (rx, ry, rw, rh), url in tiles:
            tried.append(name)
            prompt = (
                "这是从原图%s附近裁出的局部放大图。原问题：%s。"
                "画面角落、边缘或暗处的物体可能是答案：只要它像目标或同类设备，就把它当成候选，"
                "在 conclusion 里写明它是什么（如「疑似XX」），并在 evidence 给出它在当前局部图中的"
                "归一化 [x,y,w,h] 与标签；完全不像才给空数组。"
                % (name, result.get("question", ""))
            )
            try:
                raw = self._ask_judge(prompt, [url])
            except ToolError:
                continue
            mapped: List[Dict[str, Any]] = []
            for item in raw.get("evidence") or []:
                if not isinstance(item, dict):
                    continue
                bbox = _normalize_bbox(item.get("bbox") or [])
                if len(bbox) != 4:
                    continue
                bx, by, bw, bh = bbox
                mapped.append({
                    "frame_id": frame.get("id", ""),
                    "bbox": [round(min(1.0, max(0.0, rx + bx * rw)), 4),
                             round(min(1.0, max(0.0, ry + by * rh)), 4),
                             round(min(1.0, max(0.0, bw * rw)), 4),
                             round(min(1.0, max(0.0, bh * rh)), 4)],
                    "label": str(item.get("label", "")),
                    "verified": None,
                    "recheck_region": name,
                })
            if not mapped:
                continue
            rest = "%s %s" % (raw.get("conclusion", ""), raw.get("description", ""))
            score = _recheck_score(result.get("question", ""),
                                   [m["label"] for m in mapped], rest,
                                   raw.get("confidence", 0.0))
            if best is None or score > best["score"]:
                best = {"score": score, "region": name, "mapped": mapped, "raw": raw}
        if best is not None:
            name = best["region"]
            mapped = best["mapped"]
            raw = best["raw"]
            out = dict(result)
            out.update({
                "conclusion": str(raw.get("conclusion", "")),
                "description": str(raw.get("description", "")) + "（经%s局部放大复核）" % name,
                "abnormal": bool(raw.get("abnormal", False)),
                "confidence": float(raw.get("confidence", 0.0) or 0.0),
                "inconclusive": False,
                "evidence": mapped,
                "kind": str(raw.get("kind", result.get("kind", "check"))),
                "entity": str(raw.get("entity", result.get("entity", ""))),
                "recheck": {"triggered": True, "hit": True, "region": name, "regions_tried": tried},
            })
            return out
        result["recheck"] = {"triggered": True, "hit": False, "regions_tried": tried}
        return result

    def vision_judge(self, question: str, frames: List[Dict[str, Any]], evidence: bool = True) -> Dict[str, Any]:
        urls = [_data_url(f.get("path", "")) for f in frames]
        prompt = question if evidence else question + "（不需要给出证据区域）"
        raw = self._ask_judge(prompt, urls)
        ev = raw.get("evidence") or []
        normalized = []
        for item in ev:
            if not isinstance(item, dict):
                continue
            bbox = item.get("bbox") or []
            bbox = _normalize_bbox(bbox)
            normalized.append({"frame_id": frames[0].get("id", "") if frames else "",
                              "bbox": bbox, "label": str(item.get("label", "")),
                              "verified": None})  # 真实模型的证据未经像素校验
        result = {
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
        if evidence and frames and (result["inconclusive"] or not _has_bbox_evidence(result)):
            result = self._recheck_crop(frames[0], result)
        return result

    def ocr_extract(self, frame: Dict[str, Any], fields: List[str],
                    doc_type: str = "") -> Dict[str, Any]:
        url = _data_url(frame.get("path", ""))
        if doc_type == "medicine":
            prompt = ("识别这个药盒上的药名、规格、用法用量。按这些字段返回：%s；"
                      "看不清的字段留空，不要猜。" % "、".join(fields))
            system = _MED_OCR_SYSTEM
        else:
            prompt = "抽取这些字段：%s" % "、".join(fields)
            system = _OCR_SYSTEM
        try:
            res = self.client.chat_vision(prompt, [url], model=self.ocr_model, system=system)
        except LLMError as e:
            raise ToolError("OCR 模型调用失败: %s" % e) from e
        crop_used = ""
        full_err: Optional[ToolError] = None
        picked: Optional[Dict[str, str]] = None
        best_quality: Tuple[int, int, int] = (0, 0, 0)
        try:
            picked = _parse_ocr_fields(res.content, doc_type=doc_type)
        except ToolError as e:
            if doc_type != "medicine":
                raise
            full_err = e
        if picked is not None:
            best_quality = _ocr_quality(picked)
            if doc_type == "medicine" and not _has_text_fields(picked):
                picked = None
        # 整图 OCR 对实拍药盒要么退化占位符、要么把文字幻觉成别的词；裁切放大后更稳，全部问一遍挑最可信
        if doc_type == "medicine":
            for crop_name, crop_url in _ocr_crop_tiles(frame.get("path", "")):
                try:
                    res = self.client.chat_vision(prompt, [crop_url], model=self.ocr_model,
                                                  system=system)
                    candidate = _parse_ocr_fields(res.content, doc_type=doc_type)
                except ToolError:
                    continue
                if not _has_text_fields(candidate):
                    continue
                quality = _ocr_quality(candidate)
                if picked is None or quality > best_quality:
                    picked, best_quality = candidate, quality
                    crop_used = crop_name
        if picked is None:
            raise full_err or ToolError("模型未返回 JSON")
        out: Dict[str, Any] = {"fields": redact_fields(picked), "redacted": True,
                               "confidence": 0.8,
                               "frame_id": frame.get("id", ""), "backend": "llm"}
        if crop_used:
            out["crop"] = crop_used
        if doc_type:
            out["doc_type"] = doc_type
        return out

    def tts_synthesize(self, text: str, voice: Optional[str] = None) -> bytes:
        if not hasattr(self.client, "speech"):
            raise ToolError("当前模型客户端不支持语音合成")
        try:
            return self.client.speech(text, model=self.tts_model, voice=voice)
        except LLMError as e:
            raise ToolError("语音合成失败: %s" % e) from e
