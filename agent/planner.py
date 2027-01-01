"""Planner：plan → act → observe 闭环。

两条执行路径：
- run()：由大模型逐步选工具（一次性任务、语音指令、异常复核）
- run_skill()：按已固化技能逐步执行（定时任务），保证可复现

共同约束：工具白名单、单任务步数上限、单步重试上限、失败必须降级为
「播报进度 + 推送人工确认 + 记录原因」，不允许静默失败。
"""
from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from .memory import EventStore
from .safety import budget_exceeded
from .skills import Skill, SkillStore
from .tools.registry import ToolContext, ToolError, ToolRegistry, ToolValidationError

_STATUS_SUCCESS = "success"
_STATUS_PARTIAL = "partial"
_STATUS_FAILED = "failed"
_STATUS_DEGRADED = "degraded"


@dataclass
class StepRecord:
    index: int
    tool: str
    args: Dict[str, Any]
    ok: bool
    attempts: int = 1
    observation: Optional[Dict[str, Any]] = None
    error: str = ""
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class RunRecord:
    run_id: str
    goal: str
    trigger: str
    status: str = _STATUS_SUCCESS
    final_text: str = ""
    skill_id: str = ""
    skill_version: int = 0
    steps: List[StepRecord] = field(default_factory=list)
    events: List[int] = field(default_factory=list)
    failure_reason: str = ""
    started: str = ""
    ended: str = ""
    eval_status: str = ""
    eval_reason: str = ""
    log_path: str = ""

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["steps"] = [s.to_dict() for s in self.steps]
        return d

    @property
    def ok_steps(self) -> List[StepRecord]:
        return [s for s in self.steps if s.ok]

    def observation(self, tool: str) -> Optional[Dict[str, Any]]:
        for s in reversed(self.steps):
            if s.tool == tool and s.ok:
                return s.observation
        return None


class Planner:
    def __init__(self, llm: Any, registry: ToolRegistry, config: Any,
                 memory: Optional[EventStore] = None, skill_store: Optional[SkillStore] = None,
                 now_fn: Optional[Callable[[], datetime]] = None, backend: Any = None,
                 cloud: Any = None):
        self.llm = llm
        self.registry = registry
        self.config = config
        self.memory = memory
        self.skill_store = skill_store
        self.now_fn = now_fn or datetime.now
        self._backend = backend
        self._cloud = cloud
        self._calls_today = 0

    # ---------------- 提示 ----------------
    def build_system_prompt(self, goal: str, trigger: str, skills: List[Skill],
                            memory_hits: List[Dict[str, Any]], preset: str,
                            corrections: Optional[List[Dict[str, Any]]] = None) -> str:
        tools = "\n".join(
            "- %s：%s 参数 %s" % (s["function"]["name"], s["function"]["description"],
                                 json.dumps(s["function"]["parameters"].get("properties", {}),
                                            ensure_ascii=False))
            for s in self.registry.openai_schemas())
        skill_lines = "\n".join("- %s v%d：%s（触发 %s）" % (
            s.skill_id, s.version, s.description or "（无描述）",
            json.dumps(s.trigger, ensure_ascii=False)) for s in skills) or "（暂无已注册技能）"
        mem_lines = "\n".join(
            "- [%s %s 置信%.2f] %s" % (c["ts"], c["room"], c["confidence"], c["summary"])
            for c in memory_hits) or "（无相关记忆）"
        corr_lines = "\n".join(
            "- [%s] %s：「%s」→「%s」（用户原话：%s）" % (
                c.get("ts", ""), "标签" if c.get("field") == "entity" else "位置",
                c.get("before", ""), c.get("after", ""), c.get("source_text", ""))
            for c in (corrections or [])) or "（暂无）"
        safety = self.config.safety
        return (
            "你是「小满」，一台家庭具身智能体的规划器。你通过工具看、转、走、说、显示、听。\n\n"
            "【工具清单】\n%s\n\n"
            "【当前事件】\n触发方式：%s\n目标：%s\n当前机位：%s\n现在：%s\n\n"
            "【技能摘要】\n%s\n\n"
            "【记忆检索结果】\n%s\n\n"
            "【用户纠正】\n%s\n\n"
            "【安全约束】\n"
            "1. 只能调用工具清单里的工具，不得编造工具名或参数。\n"
            "2. 单任务最多 %d 步；单步失败重试不超过 %d 次。\n"
            "3. 动作仅限「看、转、走、说、显示、听、回放」；底盘只能小步移动、遇障自动停，"
            "不得尝试开锁、关阀等强操作，这类请求直接说明做不到。\n"
            "4. 静默时段 %s 内不主动播报（urgent 除外）。\n"
            "5. 无证据不下结论：判断画面必须调用 vision.judge 并保留证据区域。\n"
            "6. 无法完成时播报进度并推送人工确认，不允许静默失败。\n"
            % (tools, trigger, goal, preset, self.now_fn().replace(microsecond=0).isoformat(),
               skill_lines, mem_lines, corr_lines, safety.max_steps, safety.max_step_retries,
               safety.quiet_hours)
        )

    # ---------------- 执行 ----------------
    def run(self, goal: str, trigger: str = "voice", skill: Optional[Skill] = None,
            memory_query: Optional[str] = None) -> RunRecord:
        started = self.now_fn()
        record = RunRecord(run_id="%s-%s" % (started.strftime("%Y%m%d-%H%M%S"), uuid.uuid4().hex[:6]),
                           goal=goal, trigger=trigger, started=started.replace(microsecond=0).isoformat())
        if skill:
            record.skill_id = skill.skill_id
            record.skill_version = skill.version

        ctx = ToolContext(backend=self._backend, cloud=self._cloud, config=self.config,
                          memory=self.memory, now=self.now_fn,
                          skill_id=skill.skill_id if skill else "")
        if budget_exceeded(self._calls_today, self.config.safety.daily_call_budget):
            record.status = _STATUS_DEGRADED
            record.failure_reason = "今日云端调用已达上限 %d，切为仅本地告警" % self.config.safety.daily_call_budget
            self._degrade(record, ctx)
            return self._finish(record, ctx, started)

        skills = self.skill_store.list_skills() if self.skill_store else []
        hits: List[Dict[str, Any]] = []
        if self.memory:
            hits = [c.to_dict() for c in self.memory.retrieve(memory_query or goal, self.now_fn(),
                                                              top_k=4)["cards"]]
        corrections = self.memory.corrections(limit=5) if self.memory else []
        system = self.build_system_prompt(goal, trigger, skills, hits, ctx.current_preset,
                                          corrections=corrections)
        messages: List[Dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": goal},
        ]

        consecutive_failures = 0
        max_steps = self.config.safety.max_steps
        while True:
            try:
                res = self.llm.chat(messages, tools=self.registry.openai_schemas())
                self._calls_today += 1
            except Exception as e:
                record.failure_reason = "规划模型调用失败: %s" % e
                record.status = _STATUS_DEGRADED
                self._degrade(record, ctx)
                return self._finish(record, ctx, started)

            if not res.wants_tools:
                record.final_text = res.content or ""
                break

            # 步数上限约束的是动作：动作用尽后还想要工具才算没做完，只差一句收尾不算
            if len(record.steps) >= max_steps:
                record.failure_reason = "达到步数上限 %d，剩余动作未执行" % max_steps
                record.status = _STATUS_PARTIAL
                break

            messages.append({
                "role": "assistant",
                "content": res.content or "",
                "tool_calls": [{
                    "id": tc.id, "type": "function",
                    "function": {"name": tc.name,
                                 "arguments": json.dumps(tc.arguments, ensure_ascii=False)},
                } for tc in res.tool_calls],
            })

            for tc in res.tool_calls:
                if len(record.steps) >= max_steps:
                    record.failure_reason = "达到步数上限 %d，剩余动作未执行" % max_steps
                    record.status = _STATUS_PARTIAL
                    break
                args = self._render(dict(tc.arguments), record, ctx)
                step = self._exec_step(len(record.steps), tc.name, args, ctx)
                record.steps.append(step)
                if step.ok:
                    consecutive_failures = 0
                else:
                    consecutive_failures += 1
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": json.dumps(step.observation if step.ok else {"error": step.error},
                                          ensure_ascii=False),
                })
            if record.status == _STATUS_PARTIAL:
                break
            if consecutive_failures >= 3:
                record.failure_reason = "连续 %d 步失败" % consecutive_failures
                record.status = _STATUS_DEGRADED
                self._degrade(record, ctx)
                return self._finish(record, ctx, started)

        self._harvest_events(record, ctx)
        if record.status == _STATUS_SUCCESS and not record.ok_steps:
            record.status = _STATUS_FAILED
            record.failure_reason = record.failure_reason or "没有任何工具调用成功"
            self._degrade(record, ctx)
        return self._finish(record, ctx, started)

    def run_skill(self, skill: Skill) -> RunRecord:
        """按固化技能逐步执行；失败按 fallback 处理。"""
        started = self.now_fn()
        record = RunRecord(run_id="%s-%s" % (started.strftime("%Y%m%d-%H%M%S"), uuid.uuid4().hex[:6]),
                           goal=skill.description or skill.skill_id, trigger=skill.trigger.get("type", "manual"),
                           skill_id=skill.skill_id, skill_version=skill.version,
                           started=started.replace(microsecond=0).isoformat())
        ctx = ToolContext(backend=self._backend, cloud=self._cloud, config=self.config,
                          memory=self.memory, now=self.now_fn, skill_id=skill.skill_id)

        for name in skill.preconditions:
            if not self._backend.check_precondition(name):
                record.failure_reason = "前置检查未通过: %s" % name
                record.status = _STATUS_DEGRADED
                self._degrade(record, ctx)
                return self._finish(record, ctx, started)

        failed = 0
        for i, step_def in enumerate(skill.steps):
            cond = step_def.get("when")
            if cond and not self._cond_ok(cond, record):
                ctx.notes.append("步骤 %d (%s) 条件未满足，跳过" % (i, step_def["tool"]))
                continue
            args = self._render(dict(step_def.get("args") or {}), record, ctx)
            step = self._exec_step(i, step_def["tool"], args, ctx)
            record.steps.append(step)
            if step.ok:
                continue
            failed += 1
            if "retry_once" in skill.fallback and step.attempts < 2:
                retry = self._exec_step(i, step_def["tool"], args, ctx, force_attempts=step.attempts + 1)
                record.steps[-1] = retry
                if retry.ok:
                    failed -= 1
                    continue
                step = retry
            if "fixed_preset" in skill.fallback and step.tool.startswith("ptz"):
                ctx.notes.append("云台失败，后续步骤改用固定机位 %s" % ctx.current_preset)
            if "skip" not in skill.fallback:
                record.failure_reason = "步骤 %d (%s) 失败: %s" % (i, step.tool, step.error)
                record.status = _STATUS_DEGRADED if failed else _STATUS_PARTIAL
                break

        self._harvest_events(record, ctx)
        obs = record.observation("vision.judge") or {}
        record.final_text = obs.get("conclusion") or record.failure_reason or "技能执行完成"
        if record.status == _STATUS_SUCCESS and failed:
            record.status = _STATUS_PARTIAL
            record.failure_reason = "%d 步失败" % failed
        if record.status != _STATUS_SUCCESS:
            self._degrade(record, ctx)
        return self._finish(record, ctx, started)

    def _cond_ok(self, cond: Dict[str, Any], record: RunRecord) -> bool:
        """技能步骤条件：引用此前某工具的观察字段，例如异常时才推送。

        any=true 时只要有任一次观察满足即成立（多机位巡检时避免漏报）。
        """
        tool = cond.get("from", "")
        observations = [s.observation for s in record.steps
                        if s.tool == tool and s.ok and s.observation]
        if not observations:
            return False
        targets = observations if cond.get("any") else observations[-1:]

        def check(obs: Dict[str, Any]) -> bool:
            value = obs.get(cond.get("field", ""))
            if "equals" in cond:
                return value == cond["equals"]
            if "not_equals" in cond:
                return value != cond["not_equals"]
            return bool(value)

        return any(check(o) for o in targets)

    # ---------------- 内部 ----------------
    def bind(self, backend: Any, cloud: Any) -> "Planner":
        self._backend = backend
        self._cloud = cloud
        return self

    def _exec_step(self, index: int, tool: str, args: Dict[str, Any], ctx: ToolContext,
                   force_attempts: Optional[int] = None) -> StepRecord:
        max_attempts = 1 + self.config.safety.max_step_retries
        attempts = force_attempts or 1
        last_error = ""
        while attempts <= max_attempts:
            try:
                obs = self.registry.call(tool, args, ctx)
                if tool == "ptz.goto" and obs.get("preset"):
                    ctx.current_preset = obs["preset"]
                elif tool == "camera.capture" and obs.get("preset"):
                    ctx.current_preset = obs["preset"]
                return StepRecord(index=index, tool=tool, args=args, ok=True, attempts=attempts,
                                  observation=obs)
            except ToolValidationError as e:
                last_error = str(e)
                break  # 参数/工具不合法，重试没有意义
            except (ToolError, Exception) as e:  # 网络/设备类失败可重试
                last_error = "%s: %s" % (type(e).__name__, e)
            attempts += 1
        return StepRecord(index=index, tool=tool, args=args, ok=False, attempts=attempts - 1,
                          error=last_error)

    def _render(self, args: Dict[str, Any], record: RunRecord, ctx: ToolContext) -> Dict[str, Any]:
        """技能模板变量：{{result}} / {{room}} / {{preset}} / {{time}}。"""
        obs = record.observation("vision.judge") or {}
        conclusions = [s.observation.get("conclusion") or s.observation.get("description", "")
                       for s in record.steps
                       if s.tool == "vision.judge" and s.ok and s.observation]
        values = {
            "result": "；".join(c for c in conclusions if c) or "未取到结论",
            "room": obs.get("room") or ctx.current_preset,
            "preset": ctx.current_preset,
            "time": self.now_fn().strftime("%H:%M"),
        }
        for i, fid in enumerate(ctx.last_frames[:3]):
            values["frame%d" % i] = fid

        def substitute(text: str) -> str:
            for name, val in values.items():
                text = text.replace("{{%s}}" % name, str(val))
            return text

        out: Dict[str, Any] = {}
        for k, v in args.items():
            if isinstance(v, str):
                out[k] = substitute(v)
            elif isinstance(v, list):
                out[k] = [substitute(x) if isinstance(x, str) else x for x in v]
            else:
                out[k] = v
        return out

    def _harvest_events(self, record: RunRecord, ctx: ToolContext) -> None:
        if not self.memory:
            return
        ocr_by_room: Dict[str, str] = {}
        for step in record.steps:
            if step.tool == "ocr.extract" and step.ok and step.observation:
                fid = step.observation.get("frame_id", "")
                preset = ctx.frames.get(fid, {}).get("preset", "")
                fields = step.observation.get("fields") or {}
                if preset:
                    ocr_by_room[preset] = "；".join("%s=%s" % (k, v) for k, v in fields.items())

        # 同一检查项若复判过多次，只把最终结论写进记忆
        final_judges: Dict[str, StepRecord] = {}
        for step in record.steps:
            if step.tool == "vision.judge" and step.ok and step.observation:
                question = step.observation.get("question") or step.args.get("question", "")
                final_judges[question] = step

        for step in final_judges.values():
            obs = step.observation or {}
            evidence = obs.get("evidence") or []
            frame_ids = obs.get("frame_ids") or []
            fid = ""
            if evidence and isinstance(evidence[0], dict):
                fid = evidence[0].get("frame_id", "")
            if not fid and frame_ids:
                fid = frame_ids[0]
            frame = ctx.frames.get(fid, {})
            bbox = evidence[0].get("bbox") if evidence and isinstance(evidence[0], dict) else []
            room = obs.get("room") or frame.get("preset") or ctx.current_preset
            event_id = self.memory.add(
                ts=self.now_fn(),
                room=room,
                kind=obs.get("kind") or ("abnormal" if obs.get("abnormal") else "check"),
                summary=obs.get("conclusion") or obs.get("description") or "",
                entity=obs.get("entity", ""),
                confidence=float(obs.get("confidence", 0.0)),
                skill_id=record.skill_id,
                result=record.status,
                frame_path=frame.get("path", ""),
                bbox=bbox,
                ocr_text=ocr_by_room.get(room, ""),
            )
            record.events.append(event_id)

    def _degrade(self, record: RunRecord, ctx: ToolContext) -> None:
        """失败降级：播报进度 + 推送人工确认 + 记录原因。"""
        done = [s.tool for s in record.ok_steps]
        progress = "已完成 %d 步（%s）" % (len(done), "、".join(done)) if done else "尚未完成任何步骤"
        try:
            self.registry.call("speaker.speak", {
                "text": "任务未完成：%s。%s。" % (record.failure_reason or "未知原因", progress),
                "level": "warn",
            }, ctx)
        except Exception:
            pass  # 播报本身失败不能吞掉记录
        try:
            evidence: List[str] = []
            for s in record.steps:
                if s.tool == "camera.capture" and s.ok:
                    for f in (s.observation or {}).get("frames", []):
                        evidence.append(f.get("id", ""))
                    if len(evidence) >= 3:
                        break
            self.registry.call("notify.push", {
                "level": "human_confirm",
                "title": "小满需要你确认",
                "body": "目标「%s」未完成：%s。%s。" % (record.goal, record.failure_reason or "未知原因", progress),
                "evidence": [e for e in evidence if e][:3],
            }, ctx)
        except Exception:
            pass

    def _finish(self, record: RunRecord, ctx: ToolContext, started: datetime) -> RunRecord:
        record.ended = self.now_fn().replace(microsecond=0).isoformat()
        runs_dir = self.config.runs_dir
        runs_dir.mkdir(parents=True, exist_ok=True)
        payload = record.to_dict()
        payload["tool_calls"] = ctx.calls
        payload["notes"] = ctx.notes
        path = runs_dir / ("%s.json" % record.run_id)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        record.log_path = str(path)
        return record
