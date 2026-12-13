"""安全约束的可执行部分：静默时段、调用配额。

策略文本（白名单、步数、超时）由 Planner 写进系统提示；这里是把其中
能机械判定的部分落成代码，避免只靠提示词约束。
"""
from __future__ import annotations

from datetime import datetime, time
from typing import Optional, Tuple


def parse_quiet_hours(spec: str) -> Optional[Tuple[time, time]]:
    """解析 "23:00-07:00"；跨零点也可。格式不对返回 None（视为不静默）。"""
    if not spec or "-" not in spec:
        return None
    left, _, right = spec.partition("-")
    try:
        start = time.fromisoformat(left.strip())
        end = time.fromisoformat(right.strip())
    except ValueError:
        return None
    return start, end


def in_quiet_hours(now: datetime, spec: str) -> bool:
    window = parse_quiet_hours(spec)
    if window is None:
        return False
    start, end = window
    cur = now.time()
    if start <= end:
        return start <= cur < end
    return cur >= start or cur < end  # 跨零点


def budget_exceeded(calls_today: int, budget: int) -> bool:
    return budget > 0 and calls_today >= budget
