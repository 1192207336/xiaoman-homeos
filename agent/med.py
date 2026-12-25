"""药盒核对规则：药名归一化比对、可选剂量核验与播报话术。

原则是 fail-safe：看不见药名、或要求核对剂量却没在药盒上读到剂量时，
一律给 uncertain（不确认、不记为已服药），只有药名命中且剂量（若要求）也命中才给 match。
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, List, Optional

MED_OCR_FIELDS = ["药名", "规格", "用法用量"]

VERDICT_MATCH = "match"
VERDICT_MISMATCH = "mismatch"
VERDICT_UNCERTAIN = "uncertain"

COMMON_ALIASES: Dict[str, List[str]] = {
    "布洛芬": ["布洛芬", "芬必得", "布洛芬缓释胶囊", "布洛芬片"],
    "维生素C": ["维生素C", "维生素 C", "维C", "VC", "维生素C片"],
    "阿莫西林": ["阿莫西林", "阿莫仙", "阿莫西林胶囊"],
    "对乙酰氨基酚": ["对乙酰氨基酚", "泰诺林", "扑热息痛"],
    "氯雷他定": ["氯雷他定", "开瑞坦"],
}

_NAME_KEY_HINTS = ("药名", "药品名称", "药品名", "通用名", "商品名", "品名", "名称")
_DOSE_KEY_HINTS = ("规格", "剂量", "含量", "用法用量", "用法", "用量", "strength", "dose")


def normalize_text(text: Any) -> str:
    """全角转半角、转小写，只保留中文与字母数字，便于药名/剂量比对。"""
    s = unicodedata.normalize("NFKC", str(text or "")).lower()
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", s)


def _field_values(fields: Dict[str, Any], hints: tuple) -> List[str]:
    out: List[str] = []
    for key, value in (fields or {}).items():
        k = str(key)
        if any(h in k.lower() if h.isascii() else h in k for h in hints):
            text = str(value or "").strip()
            if text and text not in out:
                out.append(text)
    return out


def normalize_rule(spec: Any) -> Dict[str, Any]:
    """把 CLI/dict 规则归一成 {name, aliases, dose, dose_aliases}。"""
    if isinstance(spec, str):
        spec = {"name": spec}
    spec = spec or {}
    name = str(spec.get("name") or spec.get("expected") or spec.get("药名") or "").strip()
    raw_aliases = spec.get("aliases") or []
    if isinstance(raw_aliases, str):
        raw_aliases = re.split(r"[,，/]", raw_aliases)
    aliases: List[str] = []
    for item in [name] + list(raw_aliases) + list(COMMON_ALIASES.get(name, [])):
        alias = str(item or "").strip()
        if alias and alias not in aliases:
            aliases.append(alias)
    dose = str(spec.get("dose") or spec.get("dose_expected") or "").strip()
    raw_dose_aliases = spec.get("dose_aliases") or spec.get("dose_keywords") or []
    if isinstance(raw_dose_aliases, str):
        raw_dose_aliases = re.split(r"[,，/]", raw_dose_aliases)
    dose_aliases: List[str] = []
    for item in ([dose] if dose else []) + list(raw_dose_aliases):
        alias = str(item or "").strip()
        if alias and alias not in dose_aliases:
            dose_aliases.append(alias)
    return {"name": name, "aliases": aliases, "dose": dose, "dose_aliases": dose_aliases}


def verify_medication(fields: Dict[str, Any], rule: Any) -> Dict[str, Any]:
    """核对 OCR 字段与期望药品规则，返回 verdict 与证据字段。"""
    norm = normalize_rule(rule)
    expected = norm["name"]
    fields = {str(k): str(v) for k, v in (fields or {}).items()}
    name_values = _field_values(fields, _NAME_KEY_HINTS)
    dose_values = _field_values(fields, _DOSE_KEY_HINTS)
    observed_name = " / ".join(name_values)
    observed_dose = " / ".join(dose_values)

    reasons: List[str] = []
    matched_alias = ""
    if not expected:
        return {
            "verdict": VERDICT_UNCERTAIN, "expected": expected,
            "observed_name": observed_name, "observed_dose": observed_dose,
            "matched_alias": "", "reasons": ["未配置期望药品"],
            "dose_expected": norm["dose"], "dose_ok": None, "fields": fields,
        }

    obs_norm = normalize_text(observed_name)
    if not obs_norm:
        reasons.append("没有识别到药名")
        verdict = VERDICT_UNCERTAIN
    elif len(obs_norm) < 2:
        reasons.append("药名识别过短，无法确认")
        verdict = VERDICT_UNCERTAIN
    else:
        for alias in norm["aliases"]:
            alias_norm = normalize_text(alias)
            if len(alias_norm) < 2:
                continue
            if alias_norm in obs_norm or (len(obs_norm) >= 2 and obs_norm in alias_norm):
                matched_alias = alias
                break
        if matched_alias:
            verdict = VERDICT_MATCH
            reasons.append("药名命中「%s」" % matched_alias)
        else:
            verdict = VERDICT_MISMATCH
            reasons.append("药名不符")

    dose_ok = None
    if norm["dose_aliases"]:
        hay = normalize_text(" ".join([observed_name, observed_dose] + list(fields.values())))
        dose_ok = any(normalize_text(a) and normalize_text(a) in hay
                      for a in norm["dose_aliases"])
        if verdict == VERDICT_MATCH and not dose_ok:
            verdict = VERDICT_UNCERTAIN
            reasons.append("药名相符但未核对到剂量/规格")
        elif dose_ok:
            reasons.append("剂量/规格命中")

    return {
        "verdict": verdict,
        "expected": expected,
        "observed_name": observed_name,
        "observed_dose": observed_dose,
        "matched_alias": matched_alias,
        "reasons": reasons,
        "dose_expected": norm["dose"],
        "dose_ok": dose_ok,
        "fields": fields,
    }


def spoken_text(verification: Dict[str, Any]) -> str:
    expected = verification.get("expected") or "该药品"
    observed = (verification.get("observed_name") or "").strip()
    verdict = verification.get("verdict")
    if verdict == VERDICT_MATCH:
        return "核对通过，这是%s。请按医嘱服用，并在屏幕上确认。" % expected
    if verdict == VERDICT_MISMATCH:
        if observed:
            return "拿错了，这是%s，不是%s。请不要服用。" % (observed[:16], expected)
        return "没认出药名，这不是%s。请不要服用。" % expected
    return "没看清药名，无法确认是%s。请不要服用，请重新对准药盒。" % expected


def build_card(verification: Dict[str, Any]) -> Dict[str, Any]:
    """生成屏幕结果卡：绿卡可确认，红卡拦阻，黄卡仅用于未确认提示。"""
    expected = verification.get("expected") or "该药品"
    observed = (verification.get("observed_name") or "").strip()
    dose = (verification.get("observed_dose") or "").strip()
    verdict = verification.get("verdict")
    if verdict == VERDICT_MATCH:
        lines = ["识别到：%s" % (observed or expected)]
        if dose:
            lines.append("规格/用法：%s" % dose[:28])
        lines.append("请核对后点「已服药」或轻敲板子")
        return {"theme": "ok", "title": ("核对通过：%s" % expected)[:24],
                "body": "\n".join(lines)[:120], "buttons": ["已服药", "稍后提醒"]}
    if verdict == VERDICT_MISMATCH:
        body = "识别到：%s\n应为：%s\n请放回并拿%s" % (observed or "未知药名", expected, expected)
        return {"theme": "danger", "title": "拿错药盒 请勿服用",
                "body": body[:120], "buttons": []}
    detail = observed or "没看清药名"
    body = "%s\n应为：%s\n请对准药盒后重试，不要服用" % (detail, expected)
    return {"theme": "danger", "title": "无法确认 请勿服用",
            "body": body[:120], "buttons": []}


def build_alert(verification: Dict[str, Any], confirmed: bool,
                confirm: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """红卡/黄卡对应的手机告警：红=urgent（拿错/无法确认），黄=warn（核对通过但未确认服药）。"""
    verdict = verification.get("verdict")
    expected = verification.get("expected") or "该药品"
    observed = (verification.get("observed_name") or "").strip()
    if verdict == VERDICT_MISMATCH:
        return {"color": "red", "level": "urgent", "theme": "danger",
                "title": "小满药盒告警：拿错药盒",
                "body": "识别到：%s，应为：%s。已拦阻未服用，请核对药盒。"
                        % (observed or "未知药名", expected)}
    if verdict == VERDICT_UNCERTAIN:
        reasons = "；".join(str(r) for r in (verification.get("reasons") or [])) or "信息不足"
        return {"color": "red", "level": "urgent", "theme": "danger",
                "title": "小满药盒告警：无法确认",
                "body": "无法确认药盒（%s），应为：%s。已拦阻未服用，请重新对准药盒。"
                        % (reasons[:60], expected)}
    if verdict == VERDICT_MATCH and not confirmed:
        confirm = confirm or {}
        if confirm.get("timed_out") or confirm.get("source") == "timeout":
            how = "等待确认超时"
        elif confirm.get("button"):
            how = "点了「%s」" % str(confirm["button"])[:8]
        else:
            how = "未完成确认"
        return {"color": "yellow", "level": "warn", "theme": "warn",
                "title": "小满药盒提醒：未确认服药",
                "body": "核对通过：%s，但%s，未记入用药日志。" % (expected, how)}
    return None
