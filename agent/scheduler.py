"""本地定时调度：按 cron 到点自动执行已注册技能。

定时技能（`trigger.type=schedule`）以前只能手动 `run <skill> --now`，这里补上到点触发：
每个技能每个分钟槽最多执行一次，状态落在 `data/schedule_state.json`，重启不重复触发。
"""
from __future__ import annotations

import json
import os
import time as _time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .review import apply_run
from .skills import CronSpec, Skill, SkillStore, trigger_cron_spec


def slot_key(now: datetime) -> str:
    return now.strftime("%Y-%m-%dT%H:%M")


def _spec(skill: Skill) -> Optional[CronSpec]:
    trigger = skill.trigger or {}
    if trigger.get("type") != "schedule":
        return None
    try:
        return trigger_cron_spec(trigger)
    except (ValueError, IndexError, TypeError):
        return None


def scheduled_skills(store: SkillStore) -> List[Skill]:
    return [s for s in store.list_skills() if _spec(s) is not None]


def load_state(path: Any) -> Dict[str, Any]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"fired": {}}
    if not isinstance(raw, dict) or not isinstance(raw.get("fired"), dict):
        return {"fired": {}}
    return raw


def save_state(path: Any, state: Dict[str, Any]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(p))


def due_skills(store: SkillStore, now: datetime, state: Dict[str, Any],
               force: bool = False) -> List[Skill]:
    slot = slot_key(now)
    fired = state.get("fired") or {}
    out: List[Skill] = []
    for skill in scheduled_skills(store):
        spec = _spec(skill)
        if spec is None or not spec.matches(now):
            continue
        fired_entry = fired.get(skill.skill_id)
        if not force and isinstance(fired_entry, dict) and fired_entry.get("slot") == slot:
            continue
        out.append(skill)
    return out


def upcoming(store: SkillStore, now: datetime) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for skill in scheduled_skills(store):
        spec = _spec(skill)
        if spec is None:
            continue
        nxt = spec.next_after(now)
        item = {"skill_id": skill.skill_id, "version": skill.version,
                "cron": spec.expr,
                "next_at": nxt.replace(microsecond=0).isoformat() if nxt else ""}
        if spec.every_days > 1:
            item["every_days"] = spec.every_days
            item["anchor"] = spec.anchor.isoformat()
        out.append(item)
    out.sort(key=lambda x: (x["next_at"] or "9999", x["skill_id"]))
    return out


def tick(cfg: Any, now: datetime, *, runtime_factory: Callable[[datetime], Any],
         state_path: Optional[Path] = None, force: bool = False,
         dry_run: bool = False) -> List[Dict[str, Any]]:
    """检查一次到点技能；没有到点的不创建 Runtime。"""
    cfg.ensure_dirs()
    store = SkillStore(cfg.skills_dir)
    path = Path(state_path) if state_path else (cfg.data_dir / "schedule_state.json")
    state = load_state(path)
    due = due_skills(store, now, state, force=force)
    if not due:
        return []
    slot = slot_key(now)
    if dry_run:
        out = []
        for s in due:
            spec = _spec(s)
            item = {"skill_id": s.skill_id, "version": s.version,
                    "cron": spec.expr, "slot": slot, "executed": False}
            if spec.every_days > 1:
                item["every_days"] = spec.every_days
                item["anchor"] = spec.anchor.isoformat()
            out.append(item)
        return out

    results: List[Dict[str, Any]] = []
    rt = runtime_factory(now)
    try:
        for skill in due:
            spec = _spec(skill)
            entry: Dict[str, Any] = {
                "skill_id": skill.skill_id, "version": skill.version,
                "cron": spec.expr, "slot": slot, "executed": True,
                "status": "", "eval": "", "upgraded": False, "run_id": "",
                "version_after": skill.version, "error": "",
            }
            if spec.every_days > 1:
                entry["every_days"] = spec.every_days
                entry["anchor"] = spec.anchor.isoformat()
            try:
                record = rt.planner.run_skill(skill)
                iteration = apply_run(skill, record, store, rt.registry, now)
                entry.update({
                    "status": record.status,
                    "eval": iteration["eval"]["status"],
                    "upgraded": bool(iteration.get("upgraded")),
                    "run_id": record.run_id,
                    "version_after": iteration.get("version", skill.version),
                })
            except Exception as e:  # 单个技能异常不影响同一分钟其他技能
                entry["error"] = "%s: %s" % (type(e).__name__, e)
            # 无论成败都记下本时间槽，避免失败时每轮轮询反复重试刷通知
            state.setdefault("fired", {})[skill.skill_id] = {
                "slot": slot, "ts": now.replace(microsecond=0).isoformat(),
                "run_id": entry.get("run_id", ""), "status": entry.get("status", ""),
                "eval": entry.get("eval", ""), "error": entry.get("error", ""),
            }
            save_state(path, state)
            results.append(entry)
    finally:
        close = getattr(rt, "close", None)
        if callable(close):
            close()
    return results


def watch(cfg: Any, runtime_factory: Callable[[datetime], Any], *,
          interval_s: float = 5.0, max_ticks: Optional[int] = None,
          state_path: Optional[Path] = None,
          clock: Optional[Callable[[], datetime]] = None,
          sleep: Optional[Callable[[float], None]] = None,
          on_tick: Optional[Callable[[datetime, List[Dict[str, Any]]], None]] = None) -> int:
    clock = clock or datetime.now
    sleep = sleep or _time.sleep
    ticks = 0
    while max_ticks is None or ticks < max_ticks:
        now = clock()
        try:
            results = tick(cfg, now, runtime_factory=runtime_factory,
                           state_path=state_path)
        except Exception as e:  # 单轮异常不退出常驻，交给上层展示
            results = [{"skill_id": "", "executed": False,
                        "error": "%s: %s" % (type(e).__name__, e)}]
        if on_tick is not None:
            on_tick(now, results)
        ticks += 1
        if max_ticks is not None and ticks >= max_ticks:
            break
        sleep(max(0.05, float(interval_s)))
    return ticks
