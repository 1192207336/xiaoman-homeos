"""技能库：教一次，越用越熟。

技能 = 触发 + 前置检查 + 步骤 + 工具参数 + 成功判据 + 降级。每次修订版本号加一，
旧版保留可回滚；导出单文件 JSON 即可迁移到另一台设备。
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from .safety import in_quiet_hours, parse_quiet_hours
from .tools.registry import ToolRegistry, validate_args

FALLBACK_ACTIONS = {"retry_once", "retry_twice", "notify_human", "fixed_preset", "skip"}
TRIGGER_TYPES = {"schedule", "event", "manual", "voice"}


# ---------------- cron ----------------
def _parse_field(spec: str, lo: int, hi: int) -> Set[int]:
    values: Set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        step = 1
        if "/" in part:
            part, _, step_s = part.partition("/")
            step = int(step_s)
            if step <= 0:
                raise ValueError("步长必须为正: %r" % step_s)
        if part in ("*", "?"):
            start, end = lo, hi
        elif "-" in part:
            a, _, b = part.partition("-")
            start, end = int(a), int(b)
        else:
            start = end = int(part)
        if start < lo or end > hi or start > end:
            raise ValueError("取值越界: %r（允许 %d-%d）" % (part, lo, hi))
        values.update(range(start, end + 1, step))
    if not values:
        raise ValueError("字段为空")
    return values


class CronSpec:
    """5 段 cron（分 时 日 月 周），可选每隔 N 天（从 anchor 日期起算）。

    支持 * , - / 与列表；日/周同时非 * 时取并集。
    `every_days=2` 用于「隔一天」：不依赖 `*/2` 的日号，跨月也不会连触发两天。
    """

    def __init__(self, expr: str, every_days: int = 1, anchor: str = ""):
        parts = expr.split()
        if len(parts) != 5:
            raise ValueError("cron 需要 5 段（分 时 日 月 周），收到 %d 段: %r" % (len(parts), expr))
        self.expr = " ".join(parts)
        self.minutes = _parse_field(parts[0], 0, 59)
        self.hours = _parse_field(parts[1], 0, 23)
        self.doms = _parse_field(parts[2], 1, 31)
        self.months = _parse_field(parts[3], 1, 12)
        self.dows = {d % 7 for d in _parse_field(parts[4], 0, 7)}  # 7 视为周日
        self.dom_restricted = parts[2].strip() not in ("*", "?")
        self.dow_restricted = parts[4].strip() not in ("*", "?")
        try:
            self.every_days = int(every_days)
        except (TypeError, ValueError):
            raise ValueError("every_days 需要正整数，收到 %r" % (every_days,))
        if not 1 <= self.every_days <= 30:
            raise ValueError("every_days 取值范围 1-30，收到 %s" % self.every_days)
        self.anchor = None
        if self.every_days > 1:
            if not str(anchor or "").strip():
                raise ValueError("every_days=%d 需要 anchor 起始日期（YYYY-MM-DD）" % self.every_days)
            try:
                self.anchor = datetime.strptime(str(anchor).strip(), "%Y-%m-%d").date()
            except ValueError:
                raise ValueError("anchor 需要 YYYY-MM-DD 日期，收到 %r" % (anchor,))

    def _cadence_ok(self, d) -> bool:
        if self.every_days <= 1:
            return True
        delta = (d - self.anchor).days
        return delta >= 0 and delta % self.every_days == 0

    def _day_matches(self, d) -> bool:
        if d.month not in self.months or not self._cadence_ok(d):
            return False
        dow = (d.weekday() + 1) % 7  # 周一=1 … 周日=0
        dom_ok = d.day in self.doms
        dow_ok = dow in self.dows
        if self.dom_restricted and self.dow_restricted:
            return dom_ok or dow_ok
        if self.dom_restricted:
            return dom_ok
        if self.dow_restricted:
            return dow_ok
        return True

    def matches(self, dt: datetime) -> bool:
        return (dt.minute in self.minutes and dt.hour in self.hours
                and self._day_matches(dt.date()))

    def next_after(self, dt: datetime, horizon_days: int = 732) -> Optional[datetime]:
        cur = dt.replace(second=0, microsecond=0) + timedelta(minutes=1)
        for _ in range(horizon_days):
            if self._day_matches(cur.date()):
                for h in sorted(self.hours):
                    if h < cur.hour:
                        continue
                    for m in sorted(self.minutes):
                        cand = cur.replace(hour=h, minute=m)
                        if cand >= cur:
                            return cand
            cur = (cur + timedelta(days=1)).replace(hour=0, minute=0)
        return None

    def __repr__(self) -> str:
        if self.every_days > 1:
            return "CronSpec(%r, every_days=%d, anchor=%r)" % (
                self.expr, self.every_days, self.anchor.isoformat())
        return "CronSpec(%r)" % self.expr


def trigger_cron_spec(trigger: Dict[str, Any]) -> CronSpec:
    """技能 trigger → CronSpec；支持 trigger.every_days / trigger.anchor。"""
    trigger = trigger or {}
    return CronSpec(str(trigger.get("cron", "")),
                    every_days=int(trigger.get("every_days", 1) or 1),
                    anchor=str(trigger.get("anchor", "") or ""))


def validate_cron(expr: str) -> Optional[str]:
    try:
        CronSpec(expr)
        return None
    except (ValueError, IndexError) as e:
        return str(e)


# ---------------- 技能对象 ----------------
@dataclass
class Skill:
    skill_id: str
    version: int = 1
    description: str = ""
    trigger: Dict[str, Any] = field(default_factory=lambda: {"type": "manual"})
    preconditions: List[str] = field(default_factory=list)
    steps: List[Dict[str, Any]] = field(default_factory=list)
    success_criteria: List[str] = field(default_factory=list)
    fallback: List[str] = field(default_factory=lambda: ["retry_once", "notify_human"])
    stats: Dict[str, Any] = field(default_factory=lambda: {
        "runs": 0, "success": 0, "fail": 0, "consecutive_failures": 0,
        "needs_human_confirm": False, "last_eval": "",
    })
    source_text: str = ""
    created: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "Skill":
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in raw.items() if k in known})

    # ---- 运行统计 ----
    def record_run(self, ok: bool, ts: datetime, note: str = "") -> None:
        s = self.stats
        s["runs"] = int(s.get("runs", 0)) + 1
        if ok:
            s["success"] = int(s.get("success", 0)) + 1
            s["consecutive_failures"] = 0
            s["needs_human_confirm"] = False
        else:
            s["fail"] = int(s.get("fail", 0)) + 1
            s["consecutive_failures"] = int(s.get("consecutive_failures", 0)) + 1
            if s["consecutive_failures"] >= 2:
                s["needs_human_confirm"] = True  # 连续两次失败降级为需人工确认
        s["last_eval"] = ts.replace(microsecond=0).isoformat()
        if note:
            s["last_note"] = note

    def bumped(self) -> "Skill":
        """复制一份并把版本号加一（修订时用，旧版保留在库里）。"""
        clone = Skill.from_dict(json.loads(json.dumps(self.to_dict(), ensure_ascii=False)))
        clone.version = self.version + 1
        return clone

    def diff(self, older: "Skill") -> List[str]:
        lines = []
        if older.version != self.version:
            lines.append("版本 v%d → v%d" % (older.version, self.version))
        for key in ("trigger", "preconditions", "steps", "success_criteria", "fallback"):
            a, b = getattr(older, key), getattr(self, key)
            if a != b:
                lines.append("%s: %s → %s" % (key, json.dumps(a, ensure_ascii=False),
                                              json.dumps(b, ensure_ascii=False)))
        return lines


# ---------------- 静态校验 ----------------
_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")


def validate_skill(skill: Skill, registry: ToolRegistry, max_steps: int = 8,
                   quiet_hours: str = "") -> List[str]:
    """返回问题列表；空列表表示可注册。"""
    problems: List[str] = []
    if not _ID_RE.match(skill.skill_id or ""):
        problems.append("skill_id %r 不合法（小写字母开头，仅含 a-z0-9_，2-40 字符）" % skill.skill_id)
    ttype = (skill.trigger or {}).get("type")
    if ttype not in TRIGGER_TYPES:
        problems.append("trigger.type=%r 不支持（%s）" % (ttype, "/".join(sorted(TRIGGER_TYPES))))
    schedule_spec = None
    if ttype == "schedule":
        try:
            schedule_spec = trigger_cron_spec(skill.trigger or {})
        except (ValueError, IndexError, TypeError) as e:
            problems.append("trigger.cron 不合法: %s" % e)
    if not skill.steps:
        problems.append("steps 为空")
    if len(skill.steps) > max_steps:
        problems.append("步骤数 %d 超过上限 %d" % (len(skill.steps), max_steps))

    for i, step in enumerate(skill.steps):
        tool = step.get("tool")
        args = step.get("args") or {}
        try:
            spec = registry.spec(tool)
        except Exception as e:
            problems.append("steps[%d] %s" % (i, e))
            continue
        arg_problems = validate_args(spec.parameters, args)
        problems.extend("steps[%d] %s" % (i, p) for p in arg_problems)
        when = step.get("when")
        if when is not None:
            if not isinstance(when, dict) or "from" not in when or "field" not in when:
                problems.append("steps[%d] when 需要 from 与 field" % i)
            elif "equals" not in when and "not_equals" not in when:
                problems.append("steps[%d] when 需要 equals 或 not_equals" % i)
        # 灯是会改变物理环境的动作，只允许对刚看到的结果作反应，关灯除外（底盘移动另有自身限幅与避障急停）
        if tool == "lamp.set" and args.get("state") != "off" and not when:
            problems.append("steps[%d] lamp.set %s 必须带 when 条件（灯只对刚看到的画面作反应，"
                            "不接受无条件开灯或闪灯）" % (i, args.get("state", "")))

    for action in skill.fallback:
        if action not in FALLBACK_ACTIONS:
            problems.append("fallback 含未知动作 %r（允许 %s）" % (action, "/".join(sorted(FALLBACK_ACTIONS))))

    # 时段冲突：定时触发落在静默时段内且要主动播报
    if quiet_hours and ttype == "schedule" and schedule_spec is not None \
            and parse_quiet_hours(quiet_hours):
        probe = datetime(2026, 1, 5, 0, 0)  # 任意一周的周一
        nxt = schedule_spec.next_after(probe)
        if nxt and in_quiet_hours(nxt, quiet_hours):
            speaks = [s for s in skill.steps
                      if (s.get("tool") == "speaker.speak"
                          and (s.get("args") or {}).get("level", "info") != "urgent")
                      or s.get("tool") == "med.remind_confirm"]
            if speaks:
                problems.append("触发时刻 %s 落在静默时段 %s 内，且步骤含非 urgent 播报"
                                % (nxt.strftime("%H:%M"), quiet_hours))
    return problems


# ---------------- 存储 ----------------
class SkillStore:
    """版本化存储：data/skills/<skill_id>/v<N>.json + latest.json 指针。"""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _dir(self, skill_id: str) -> Path:
        return self.root / skill_id

    def ids(self) -> List[str]:
        return sorted(p.name for p in self.root.iterdir() if p.is_dir())

    def versions(self, skill_id: str) -> List[int]:
        d = self._dir(skill_id)
        if not d.exists():
            return []
        return sorted(int(p.stem[1:]) for p in d.glob("v*.json") if p.stem[1:].isdigit())

    def latest_version(self, skill_id: str) -> Optional[int]:
        pointer = self._dir(skill_id) / "latest.json"
        if pointer.exists():
            try:
                return int(json.loads(pointer.read_text(encoding="utf-8"))["version"])
            except (KeyError, ValueError, json.JSONDecodeError):
                pass
        versions = self.versions(skill_id)
        return versions[-1] if versions else None

    def load(self, skill_id: str, version: Optional[int] = None) -> Skill:
        v = version or self.latest_version(skill_id)
        if v is None:
            raise KeyError("技能 %r 不存在" % skill_id)
        path = self._dir(skill_id) / ("v%d.json" % v)
        if not path.exists():
            raise KeyError("技能 %r 没有 v%d" % (skill_id, v))
        return Skill.from_dict(json.loads(path.read_text(encoding="utf-8")))

    def save(self, skill: Skill) -> Path:
        d = self._dir(skill.skill_id)
        d.mkdir(parents=True, exist_ok=True)
        path = d / ("v%d.json" % skill.version)
        path.write_text(json.dumps(skill.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        (d / "latest.json").write_text(json.dumps({"version": skill.version}), encoding="utf-8")
        return path

    def rollback(self, skill_id: str, version: int) -> Skill:
        if version not in self.versions(skill_id):
            raise KeyError("技能 %r 没有 v%d，无法回滚" % (skill_id, version))
        (self._dir(skill_id) / "latest.json").write_text(
            json.dumps({"version": version}), encoding="utf-8")
        return self.load(skill_id, version)

    def export(self, skill_id: str, path: Path, version: Optional[int] = None) -> Path:
        skill = self.load(skill_id, version)
        payload = {"format": "xiaoman-skill/1", "skill": skill.to_dict()}
        Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return Path(path)

    def import_file(self, path: Path, registry: ToolRegistry, max_steps: int = 8,
                    quiet_hours: str = "") -> Skill:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        if payload.get("format") != "xiaoman-skill/1":
            raise ValueError("不是 xiaoman-skill/1 格式")
        skill = Skill.from_dict(payload["skill"])
        problems = validate_skill(skill, registry, max_steps, quiet_hours)
        if problems:
            raise ValueError("导入的技能未通过校验: " + "; ".join(problems))
        latest = self.latest_version(skill.skill_id)
        if latest is not None and latest >= skill.version:
            skill.version = latest + 1
        self.save(skill)
        return skill

    def list_skills(self) -> List[Skill]:
        out = []
        for sid in self.ids():
            try:
                out.append(self.load(sid))
            except (KeyError, json.JSONDecodeError):
                continue
        return out

    def load_templates(self, template_dir: Path) -> List[Skill]:
        """从仓库 skills/*.yaml 读技能模板（YAML 只在仓库里，运行时存 JSON）。"""
        import yaml  # 仅模板加载需要，运行时存储不依赖

        out = []
        for path in sorted(Path(template_dir).glob("*.yaml")):
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                continue
            out.append(Skill.from_dict(raw))
        return out
