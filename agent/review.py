"""执行后自评与技能修订。

每次执行后判定「成功 / 部分成功 / 失败」并写原因；失败样本进入修订队列，
Planner 提出补丁（改参数、加前置检查、换降级动作），版本号加一并保留旧版。
连续两次失败降级为「需人工确认」，不再自动改。
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from .planner import RunRecord
from .skills import Skill, SkillStore
from .tools.registry import ToolRegistry


@dataclass
class EvalResult:
    status: str  # success | partial | failed
    reason: str
    issues: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def evaluate(record: RunRecord, skill: Optional[Skill] = None) -> EvalResult:
    issues: List[str] = []
    if record.status in ("failed", "degraded"):
        return EvalResult("failed", record.failure_reason or "任务失败", ["任务未完成"])

    judges = [s for s in record.steps if s.tool == "vision.judge" and s.ok and s.observation]
    for step in record.steps:
        if not step.ok:
            issues.append("步骤 %s 失败：%s" % (step.tool, step.error))

    if judges:
        # 同一检查项复判过多次时，只看最终那一次
        final_by_question: Dict[str, Any] = {}
        for step in judges:
            question = step.observation.get("question") or step.args.get("question", "")
            final_by_question[question] = step
        for question, step in final_by_question.items():
            obs = step.observation or {}
            if obs.get("inconclusive"):
                issues.append("「%s」判断不确定" % question)
            if float(obs.get("confidence", 0.0)) < 0.5:
                issues.append("「%s」置信度 %.2f 偏低" % (question, float(obs.get("confidence", 0.0))))
            if obs.get("conclusion") and not obs.get("evidence"):
                issues.append("「%s」结论缺少证据区域" % question)
        if issues:
            return EvalResult("partial", "；".join(issues), issues)
        return EvalResult("success", "所有检查项均有明确结论且带证据")

    if skill and skill.success_criteria:
        unmet = [c for c in skill.success_criteria
                 if not any(c[:2] in (s.observation or {}).get("conclusion", "") for s in record.steps)]
        if unmet and not record.ok_steps:
            return EvalResult("failed", "成功判据未满足：%s" % "、".join(unmet), unmet)
    if record.status == "partial" or issues:
        return EvalResult("partial", record.failure_reason or "；".join(issues), issues)
    return EvalResult("success", "按步骤完成")


def propose_patch(skill: Skill, record: RunRecord, result: EvalResult,
                  registry: Optional[ToolRegistry] = None) -> Optional[Skill]:
    """按失败原因提补丁；连续两次失败或无可改之处返回 None。"""
    if skill.stats.get("needs_human_confirm"):
        return None
    if result.status == "success":
        return None

    patch = skill.bumped()
    changed: List[str] = []

    ptz_failed = any(s.tool.startswith("ptz") and not s.ok for s in record.steps)
    if ptz_failed:
        if "fixed_preset" not in patch.fallback:
            patch.fallback.append("fixed_preset")
            changed.append("云台失败 → 降级改用固定机位")
        if "ptz_ready" not in patch.preconditions:
            patch.preconditions.append("ptz_ready")
            changed.append("补前置检查 ptz_ready")

    low_conf = any("置信度" in i or "不确定" in i for i in result.issues)
    if low_conf:
        burst_notes = set()
        for step in patch.steps:
            if step.get("tool") == "camera.capture":
                burst = int((step.get("args") or {}).get("burst", 1))
                if burst < 5:
                    step.setdefault("args", {})["burst"] = min(5, burst + 2)
                    burst_notes.add("关键帧 burst 提到 %d" % step["args"]["burst"])
        changed.extend(sorted(burst_notes))

        questions = [s["args"].get("question") for s in patch.steps
                     if s.get("tool") == "vision.judge" and (s.get("args") or {}).get("question")]
        if questions and len(patch.steps) + 2 <= 8:
            # 复判沿用原检查项所在机位，避免二次确认拍到别处
            target_question = questions[-1]
            preset = None
            for idx, step in enumerate(patch.steps):
                if (step.get("tool") == "vision.judge"
                        and (step.get("args") or {}).get("question") == target_question):
                    for prev in reversed(patch.steps[:idx]):
                        if prev.get("tool") == "camera.capture":
                            preset = (prev.get("args") or {}).get("preset")
                            break
                    break
            insert_at = max((i for i, s in enumerate(patch.steps)
                             if s.get("tool") == "vision.judge"), default=len(patch.steps) - 1) + 1
            capture_args = {"burst": 3}
            if preset:
                capture_args["preset"] = preset
            patch.steps.insert(insert_at, {"tool": "camera.capture", "args": capture_args})
            patch.steps.insert(insert_at + 1, {"tool": "vision.judge",
                                               "args": {"question": target_question, "evidence": True}})
            changed.append("加一步二次确认（重拍 + 复判）")

    no_evidence = any("证据" in i for i in result.issues)
    if no_evidence:
        for step in patch.steps:
            if step.get("tool") == "vision.judge":
                step.setdefault("args", {})["evidence"] = True
        if "notify_human" not in patch.fallback:
            patch.fallback.append("notify_human")
        changed.append("强制要求证据区域，缺证据转人工确认")

    if not changed:
        return None
    patch.stats = dict(skill.stats)
    patch.stats["last_patch"] = "；".join(changed)
    patch.description = "%s（v%d 修订：%s）" % (skill.description, patch.version, "；".join(changed))
    return patch


def apply_run(skill: Skill, record: RunRecord, store: SkillStore,
              registry: Optional[ToolRegistry] = None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """自评 → 写统计 → 需要时升版。返回本次迭代摘要。"""
    now = now or datetime.now()
    result = evaluate(record, skill)
    record.eval_status = result.status
    record.eval_reason = result.reason
    skill.record_run(result.status == "success", now, result.reason)

    patch = propose_patch(skill, record, result, registry)
    if patch is None:
        store.save(skill)  # 只更新统计，版本不变
        _persist_eval(record)
        return {"eval": result.to_dict(), "upgraded": False, "version": skill.version,
                "needs_human_confirm": bool(skill.stats.get("needs_human_confirm"))}

    diff = patch.diff(skill)
    store.save(patch)
    _persist_eval(record)
    return {"eval": result.to_dict(), "upgraded": True, "version": patch.version,
            "diff": diff, "patch_notes": patch.stats.get("last_patch", "")}


def _persist_eval(record: RunRecord) -> None:
    """自评发生在运行日志落盘之后，这里把结论补写回去，复盘时才看得到。"""
    path = getattr(record, "log_path", "")
    if not path:
        return
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    raw["eval_status"] = record.eval_status
    raw["eval_reason"] = record.eval_reason
    Path(path).write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")


def summarize_runs(runs_dir) -> List[Dict[str, Any]]:
    """把 data/runs/*.json 汇总成一行行摘要，用于复盘与投稿材料。"""
    out = []
    for path in sorted(Path(runs_dir).glob("*.json")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        out.append({
            "run_id": raw.get("run_id", ""),
            "goal": raw.get("goal", ""),
            "trigger": raw.get("trigger", ""),
            "status": raw.get("status", ""),
            "eval": raw.get("eval_status", ""),
            "steps": len(raw.get("steps", [])),
            "events": len(raw.get("events", [])),
            "skill": raw.get("skill_id", ""),
        })
    return out
