"""初审实板找物彩排：固定机位取帧 → 真实视觉模型给证据区域 → 板载屏幕画红框并入库。

自评发现低置信/缺证据时会升版技能；若首次执行未达成功，自动加载新版重跑一次，
避免人工再敲一遍命令（--max-retries 0 可关闭）。

用法：
    python -m agent.board_demo --endpoint http://10.102.168.1:8080
    python -m agent.board_demo --question "画面里有没有白色手表充电器或白色充电线？在什么位置？"
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from .cli import Runtime
from .config import Config
from .console import utf8_stdio
from .review import apply_run
from .skills import Skill, validate_skill


def build_skill(args: argparse.Namespace) -> Skill:
    steps = [
        {"tool": "camera.capture", "args": {"preset": args.preset, "burst": args.burst}},
        {"tool": "vision.judge", "args": {"question": args.question, "evidence": True}},
        {"tool": "screen.show",
         "args": {"title": args.title, "body": "{{result}}", "image": "{{frame0}}"}},
    ]
    if args.speak_text:
        steps.append({"tool": "speaker.speak", "args": {"text": args.speak_text, "level": "info"}})
    return Skill(
        skill_id="board_find_object",
        version=1,
        description=args.goal,
        trigger={"type": "voice", "phrase": args.goal},
        preconditions=[],
        steps=steps,
        success_criteria=["视觉结论含目标与位置", "屏幕显示带红框的结果卡"],
        fallback=["retry_once", "notify_human"],
        source_text=args.goal,
    )


def prepare_skill(store, skill: Skill, registry, max_steps: int = 8,
                  quiet_hours: str = "", entity: str = ""):
    """已学会最新版就续用（纠错升版后不回退），否则校验并登记 v1。"""
    if store.versions(skill.skill_id):
        return store.load(skill.skill_id), False
    if entity:
        skill.stats["entity"] = entity
    problems = validate_skill(skill, registry, max_steps, quiet_hours)
    if problems:
        raise ValueError("技能校验未通过：%s" % "；".join(problems))
    store.save(skill)
    return skill, True


def run_skill_loop(rt, skill: Skill, max_retries: int = 1,
                   now_factory=None) -> dict:
    """执行技能；自评升版且未成功时加载新版自动重试，最多 max_retries 次。"""
    retries = max(0, int(max_retries))
    attempts = []
    used = 0
    current = skill
    while True:
        record = rt.planner.run_skill(current)
        now = (now_factory or datetime.now)()
        iteration = apply_run(current, record, rt.store, rt.registry, now=now)
        attempts.append({"skill": current, "record": record, "iteration": iteration})
        if record.status == "success" and iteration["eval"]["status"] == "success":
            break
        if not iteration.get("upgraded") or iteration.get("needs_human_confirm"):
            break
        if used >= retries:
            break
        used += 1
        current = rt.store.load(current.skill_id)
    return {"attempts": attempts, "final": attempts[-1], "max_retries": retries}


def _print_attempt(index: int, total: int, item: dict) -> None:
    skill = item["skill"]
    record = item["record"]
    iteration = item["iteration"]
    if total > 1:
        print("\n== 第 %d/%d 次执行（%s v%d）=="
              % (index, total, skill.skill_id, skill.version))
    print("状态：%s" % record.status)
    print("自评：%s（%s）" % (iteration["eval"]["status"], iteration["eval"]["reason"]))
    if iteration.get("upgraded"):
        print("技能升版：v%d → v%d（%s）"
              % (skill.version, iteration["version"],
                 iteration.get("patch_notes", "")))
    else:
        print("技能版本：v%d（未升版）" % iteration["version"])
    if record.final_text:
        print("结论：%s" % record.final_text)
    for step in record.steps:
        mark = "ok " if step.ok else "ERR"
        obs = step.observation or {}
        detail = obs.get("conclusion") or obs.get("title") or ""
        if step.tool == "camera.capture":
            detail = "%d 帧" % len(obs.get("frames") or [])
        elif step.tool == "screen.show":
            detail = "rendered=%s bbox=%s label=%s" % (
                obs.get("rendered"), obs.get("bbox"), obs.get("label"))
        print("  [%s] %-14s %s %s" % (mark, step.tool, detail, step.error))
    print("事件：%s" % (record.events or "无"))
    if record.failure_reason:
        print("失败原因：%s" % record.failure_reason)
    print("日志：%s" % record.log_path)


def main(argv=None) -> int:
    utf8_stdio()
    p = argparse.ArgumentParser(description="初审实板找物彩排")
    p.add_argument("--endpoint", default="", help="板端 harness 地址，如 http://10.102.168.1:8080")
    p.add_argument("--goal", default="帮我找我的手表充电器")
    p.add_argument("--question", default="画面里有没有手表充电器？在什么位置？")
    p.add_argument("--title", default="找物结果：手表充电器")
    p.add_argument("--entity", default="手表充电器", help="写入事件的目标实体名，供纠错关联技能升版")
    p.add_argument("--preset", default="home")
    p.add_argument("--burst", type=int, default=3)
    p.add_argument("--speak-text", default="", help="可选：与板端 prerecorded_tts 匹配的固定播报文本")
    p.add_argument("--data-dir", default="", help="可选：把本次运行的数据放到独立目录")
    p.add_argument("--config", default="", help="可选：Agent 配置文件路径")
    p.add_argument("--max-retries", type=int, default=1,
                   help="自评升版后自动用新版重试的次数（默认 1；0 关闭）")
    args = p.parse_args(argv)

    cfg = Config.load(Path(args.config) if args.config else None)
    if args.endpoint:
        cfg.device.backend = "device"
        cfg.device.endpoint = args.endpoint
    if args.data_dir:
        cfg.data_dir = Path(args.data_dir)
    if cfg.device.backend != "device":
        print("未启用设备后端：请加 --endpoint，或设置 XIAOMAN_DEVICE_BACKEND=device / XIAOMAN_DEVICE_ENDPOINT", file=sys.stderr)
        return 2
    if cfg.llm.backend != "openai_compat":
        print("未配置真实模型后端（config.json 的 llm.backend 应为 openai_compat），不能用来做初审实板彩排", file=sys.stderr)
        return 2

    rt = Runtime(cfg)
    try:
        built = build_skill(args)
        try:
            skill, created = prepare_skill(
                rt.store, built, rt.registry, cfg.safety.max_steps,
                cfg.safety.quiet_hours, entity=args.entity)
        except ValueError as e:
            print(str(e), file=sys.stderr)
            return 2
        if created:
            print("技能已入库：%s v%d" % (skill.skill_id, skill.version))
        else:
            print("续用已学技能：%s v%d（不回退到初始版本）"
                  % (skill.skill_id, skill.version))

        loop = run_skill_loop(rt, skill, max_retries=args.max_retries)
        attempts = loop["attempts"]
        for item in attempts:
            record = item["record"]
            entity = str(item["skill"].stats.get("entity")
                         or built.stats.get("entity") or args.entity)
            if entity and record.events:
                for eid in record.events:
                    ev = rt.memory.get_event(int(eid))
                    if ev is not None and not ev.entity:
                        rt.memory.update_event(int(eid), entity=entity)

        total = len(attempts)
        for idx, item in enumerate(attempts, 1):
            _print_attempt(idx, total, item)
        final = loop["final"]
        final_record = final["record"]
        final_iteration = final["iteration"]
        if total > 1:
            print("\n自动重试：共执行 %d 次（升版后重试 %d 次）" % (total, total - 1))
        print(json.dumps({
            "status": final_record.status,
            "events": final_record.events,
            "skill_version": final_iteration["version"],
            "upgraded": any(bool(it["iteration"].get("upgraded")) for it in attempts),
            "attempts": total,
            "final_eval": final_iteration["eval"]["status"],
            "needs_human_confirm": bool(final_iteration.get("needs_human_confirm")),
        }, ensure_ascii=False))
        return 0 if (final_record.status == "success"
                     and final_iteration["eval"]["status"] == "success") else 1
    finally:
        rt.close()


if __name__ == "__main__":
    raise SystemExit(main())
