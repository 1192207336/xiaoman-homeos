"""命令行入口。

    python -m agent.cli doctor
    python -m agent.cli demo
    python -m agent.cli teach "以后每晚 10 点检查门窗和燃气" --confirm
    python -m agent.cli run night_check
    python -m agent.cli ask "我护照放哪了"
    python -m agent.cli move forward --speed 0.4 --duration 0.4
    python -m agent.cli ingest --port 8090
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from .cloud import LLMCloud
from .config import ROOT, Config
from .console import utf8_stdio
from .corrections import learn_from_correction
from .llm import ScriptedClient, build_client
from .memory import EventStore
from .planner import Planner
from .qa import answer
from .review import apply_run, summarize_runs
from .skills import SkillStore
from .teach import describe, propose_skill, propose_with_llm, register
from .tools.backends import DeviceBackend
from .tools.builtin import build_registry
from .tools.registry import ToolContext


class Runtime:
    def __init__(self, cfg: Config, now: Optional[datetime] = None):
        self.cfg = cfg
        self.now = now or datetime.now()
        cfg.ensure_dirs()
        self.registry = build_registry()
        self.memory = EventStore(cfg.db_path)
        self.store = SkillStore(cfg.skills_dir)
        self.world = None

        if cfg.device.backend == "device":
            self.backend = DeviceBackend(cfg.device.endpoint, cfg.device.token,
                                         cfg.device.timeout, frames_dir=cfg.frames_dir)
            self.cloud = None
        else:
            from sim.backends import SimBackend, SimCloud
            from sim.world import World

            self.world = World().default_home()
            self.backend = SimBackend(self.world, cfg.frames_dir, now_fn=lambda: self.now)
            self.cloud = SimCloud(self.world)

        if cfg.llm.backend == "openai_compat":
            self.llm = build_client(cfg.llm)
            self.cloud = LLMCloud(self.llm, cfg.llm.vision_model, cfg.llm.ocr_model, cfg.llm.tts_model)
        else:
            self.llm = ScriptedClient()

        self.planner = Planner(self.llm, self.registry, cfg, memory=self.memory,
                               skill_store=self.store, now_fn=lambda: self.now,
                               backend=self.backend, cloud=self.cloud)

    def close(self) -> None:
        self.memory.close()


# ---------------- 子命令 ----------------
def cmd_doctor(args: argparse.Namespace) -> int:
    cfg = Config.load(Path(args.config) if args.config else None)
    print("Python      : %s" % sys.version.split()[0])
    print("仓库根      : %s" % ROOT)
    print("数据目录    : %s" % cfg.data_dir)
    print("大脑后端    : %s (model=%s vision=%s)" % (cfg.llm.backend, cfg.llm.model or "-",
                                                 cfg.llm.vision_model or "-"))
    if cfg.llm.map_state_dir:
        print("请求签名    : MAP 设备 P-256 (%s)" % cfg.llm.map_state_path())
    print("身体后端    : %s (endpoint=%s)" % (cfg.device.backend, cfg.device.endpoint or "-"))
    notify_desc = "本地 jsonl"
    if cfg.notify.webhook_url:
        notify_desc += " + 远程 %s" % cfg.notify.webhook_format
    print("通知推送    : %s" % notify_desc)
    problems = cfg.validate()
    print("配置问题    : %s" % ("无" if not problems else "；".join(problems)))

    registry = build_registry()
    print("工具白名单  : %s" % ", ".join(registry.names()))

    from firmware.gating import Gate
    from firmware.ptz import PTZ, trapezoid_profile

    gate = Gate()
    quiet = bytes([100] * 768)
    gate.update(quiet, now_s=0.0)
    idle = gate.update(quiet, now_s=1.0)
    gate.update(bytes([200] * 768), model_conf=0.8, now_s=2.0)
    hit = gate.update(bytes([240] * 768), model_conf=0.8, now_s=3.0)
    print("门控自检    : 空闲 score=%.2f trigger=%s → 命中 score=%.2f votes=%d trigger=%s"
          % (idle["score"], idle["trigger"], hit["score"], hit["votes"], hit["trigger"]))
    plan = PTZ().plan_move(-60, 10)
    print("云台自检    : 转到门口 %.2fs，脉宽 yaw=%dus pitch=%dus"
          % (plan["elapsed_s"], plan["pulse_us"]["yaw"], plan["pulse_us"]["pitch"]))
    print("梯形规划    : 30° 用时 %.2fs" % trapezoid_profile(30)[0])
    return 1 if problems else 0


def cmd_demo(args: argparse.Namespace) -> int:
    from sim.run_scenarios import main as demo_main

    return demo_main()


def cmd_teach(args: argparse.Namespace) -> int:
    cfg = Config.load(Path(args.config) if args.config else None)
    rt = Runtime(cfg)
    skill = propose_skill(args.text, rt.registry, rt.store, now=rt.now)
    if cfg.llm.backend == "openai_compat" and not args.no_llm:
        refined = propose_with_llm(args.text, rt.llm, rt.registry, skill)
        if refined is not None:
            print("（已由大模型精修）")
            skill = refined
    print(describe(skill))
    print(json.dumps(skill.to_dict(), ensure_ascii=False, indent=2))
    if not args.confirm:
        print("\n未入库：加 --confirm 确认注册。")
        rt.close()
        return 0
    registered = register(skill, rt.store, rt.registry, confirmed=True,
                          max_steps=cfg.safety.max_steps, quiet_hours=cfg.safety.quiet_hours,
                          now=rt.now)
    print("\n已注册：%s v%d" % (registered.skill_id, registered.version))
    rt.close()
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    cfg = Config.load(Path(args.config) if args.config else None)
    now = datetime.fromisoformat(args.now) if args.now else datetime.now()
    rt = Runtime(cfg, now=now)
    skill = rt.store.load(args.skill_id)
    record = rt.planner.run_skill(skill)
    iteration = apply_run(skill, record, rt.store, rt.registry, now)
    print("状态 %s｜自评 %s｜%s" % (record.status, iteration["eval"]["status"],
                                iteration["eval"]["reason"]))
    for step in record.steps:
        mark = "ok " if step.ok else "ERR"
        summary = (step.observation or {}).get("conclusion") or (step.observation or {}).get("text") or ""
        print("  [%s] %-16s %s %s" % (mark, step.tool, summary, step.error))
    if iteration.get("upgraded"):
        print("技能升到 v%d：%s" % (iteration["version"], iteration.get("patch_notes", "")))
        for line in iteration.get("diff", []):
            print("  " + line)
    print("日志：%s" % (cfg.runs_dir / ("%s.json" % record.run_id)))
    rt.close()
    return 0 if record.status == "success" else 1


def cmd_ask(args: argparse.Namespace) -> int:
    cfg = Config.load(Path(args.config) if args.config else None)
    rt = Runtime(cfg)
    result = answer(args.question, rt.memory, llm=rt.llm, now=rt.now, top_k=args.top_k)
    print(result["answer"])
    for card in result["cards"]:
        print("  证据 #%d %s %s 置信%.2f %s" % (card["event_id"], card["ts"], card["room"],
                                            card["confidence"], card["summary"]))
    replay = result.get("replay")
    if replay:
        print("  回放 #%d 旧帧=%s bbox=%s 位置变化=%s" % (
            replay["event_id"], replay["frame_path"] or "-", replay["bbox"], replay.get("moved")))
    rt.close()
    return 0


def cmd_correct(args: argparse.Namespace) -> int:
    cfg = Config.load(Path(args.config) if args.config else None)
    now = datetime.fromisoformat(args.now) if args.now else datetime.now()
    rt = Runtime(cfg, now=now)
    try:
        result = learn_from_correction(
            args.text, rt.memory, event_id=args.event,
            skill_store=None if args.no_skill else rt.store, registry=rt.registry,
            now=now, max_steps=cfg.safety.max_steps, quiet_hours=cfg.safety.quiet_hours)
    except ValueError as e:
        print("未应用：%s" % e)
        rt.close()
        return 1
    if not result["applied"]:
        print("未改动：%s（事件 #%d）" % (result.get("message", ""), result["event_id"]))
        rt.close()
        return 1
    print("已纠正事件 #%d：" % result["event_id"])
    field_labels = {"entity": "标签", "room": "位置"}
    for c in result["changes"]:
        print("  %s：「%s」→「%s」（来源 #%d，用户原话：%s）" % (
            field_labels.get(c["field"], c["field"]), c["before"] or "（空）", c["after"],
            c["correction_id"], args.text))
    skill = result.get("skill")
    if skill:
        if skill.get("upgraded"):
            print("技能 %s 升到 v%d（v%d → v%d）：%s" % (
                skill["skill_id"], skill["version"], skill["previous_version"],
                skill["version"], "；".join(skill.get("changes", []))))
            for line in skill.get("diff", []):
                print("  " + line)
            print("  旧版保留，可回滚：python -m agent.cli rollback %s %d"
                  % (skill["skill_id"], skill["previous_version"]))
        else:
            print("技能 %s 未改：%s" % (skill.get("skill_id", "-"), skill.get("reason", "")))
    else:
        print("未关联技能，仅更新记忆。")
    rt.close()
    return 0


def cmd_replay(args: argparse.Namespace) -> int:
    if not args.entity and args.event is None:
        print("请给出实体名，或用 --event 指定事件编号。")
        return 2
    cfg = Config.load(Path(args.config) if args.config else None)
    rt = Runtime(cfg)
    ctx = ToolContext(backend=rt.backend, cloud=rt.cloud, config=cfg, memory=rt.memory,
                      now=lambda: rt.now)
    payload: Dict[str, Any] = {"show": not args.no_show}
    if args.entity:
        payload["entity"] = args.entity
    if args.event is not None:
        payload["event_id"] = args.event
    try:
        res = rt.registry.call("memory.replay", payload, ctx)
    except Exception as e:
        print("回放失败：%s" % e)
        rt.close()
        return 1
    print("回放 #%d · %s · %s · %s" % (res["event_id"], res["ts"], res["room_label"],
                                     res["age_text"]))
    print("  %s" % res["summary"])
    print("  旧帧：%s（%s） bbox=%s" % (
        res["frame_path"] or "-", "存在" if res["frame_exists"] else "缺失", res["bbox"]))
    if res.get("moved"):
        trail = " → ".join("%s@%s" % (h["room_label"], h["ts"]) for h in res["history"])
        print("  历史位置：%s" % trail)
    print("  屏幕回放：%s" % ("已显示" if res.get("shown") else "跳过"))
    rt.close()
    return 0


def cmd_move(args: argparse.Namespace) -> int:
    cfg = Config.load(Path(args.config) if args.config else None)
    rt = Runtime(cfg)
    ctx = ToolContext(backend=rt.backend, cloud=rt.cloud, config=cfg, memory=rt.memory,
                      now=lambda: rt.now)
    payload: Dict[str, Any] = {"direction": args.direction,
                               "speed": args.speed, "duration": args.duration}
    try:
        res = rt.registry.call("chassis.move", payload, ctx)
    except Exception as e:
        print("底盘动作失败：%s" % e)
        rt.close()
        return 1
    blocked = ""
    if res.get("blocked"):
        blocked = " 遇障急停(%s)" % "/".join(res.get("blocked_by") or [])
    print("%s｜speed=%.2f｜duration=%.2fs｜已动 %.2fs%s" % (
        res["label"], res["speed"], res["duration"], res["elapsed_s"], blocked))
    if res.get("pose"):
        pose = res["pose"]
        print("  位姿：x=%.2f y=%.2f heading=%.1f°" % (
            pose.get("x", 0.0), pose.get("y", 0.0), pose.get("heading", 0.0)))
    rt.close()
    return 0


def cmd_skills(args: argparse.Namespace) -> int:
    cfg = Config.load(Path(args.config) if args.config else None)
    store = SkillStore(cfg.skills_dir)
    for skill in store.list_skills():
        stats = skill.stats
        print("%-22s v%-3d runs=%-3d ok=%-3d fail=%-3d %s" % (
            skill.skill_id, skill.version, stats.get("runs", 0), stats.get("success", 0),
            stats.get("fail", 0), json.dumps(skill.trigger, ensure_ascii=False)))
        print("    版本：%s" % store.versions(skill.skill_id))
    return 0


def cmd_events(args: argparse.Namespace) -> int:
    cfg = Config.load(Path(args.config) if args.config else None)
    memory = EventStore(cfg.db_path)
    print(json.dumps(memory.stats(), ensure_ascii=False))
    for card in memory.all(args.limit):
        print("#%-4d %s %-8s %-6s %.2f %s" % (card.event_id, card.ts, card.room, card.entity or "-",
                                            card.confidence, card.summary))
    memory.close()
    return 0


def cmd_runs(args: argparse.Namespace) -> int:
    cfg = Config.load(Path(args.config) if args.config else None)
    for row in summarize_runs(cfg.runs_dir):
        print("%-22s %-10s eval=%-8s steps=%-3d events=%-3d %s" % (
            row["run_id"], row["status"], row["eval"] or "-", row["steps"], row["events"],
            row["goal"][:40]))
    return 0


def cmd_rollback(args: argparse.Namespace) -> int:
    cfg = Config.load(Path(args.config) if args.config else None)
    store = SkillStore(cfg.skills_dir)
    skill = store.rollback(args.skill_id, args.version)
    print("已回滚 %s → v%d" % (skill.skill_id, skill.version))
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    cfg = Config.load(Path(args.config) if args.config else None)
    store = SkillStore(cfg.skills_dir)
    path = store.export(args.skill_id, Path(args.path), args.version)
    print("已导出：%s" % path)
    return 0


def cmd_ingest(args: argparse.Namespace) -> int:
    from .ingest import Ingest, serve

    cfg = Config.load(Path(args.config) if args.config else None)
    rt = Runtime(cfg)
    host = args.host or cfg.ingest.host
    port = args.port or cfg.ingest.port
    token = cfg.ingest.token
    device_endpoint = args.device_endpoint or cfg.device.endpoint
    ingest = Ingest(cfg, rt.registry, rt.memory, rt.backend, rt.cloud,
                    device_token=cfg.device.token, device_endpoint=device_endpoint)
    server = serve(ingest, host, port, token)
    print("事件接收端：http://%s:%d/ingest（入站 token：%s）"
          % (host, server.server_port, "已启用" if token else "未设置"))
    print("拉帧地址：%s" % (ingest.device_endpoint or "按事件包原样"))
    print("接收记录：%s" % ingest.log_path)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        server.server_close()
        rt.close()
    return 0


def _schedule_cadence(item: Dict[str, Any]) -> str:
    every = int(item.get("every_days", 1) or 1)
    if every <= 1:
        return str(item.get("cron", ""))
    return "%s 每%d天(起 %s)" % (item.get("cron", ""), every, item.get("anchor", ""))


def _format_schedule_item(item: Dict[str, Any]) -> str:
    if item.get("error") and not item.get("skill_id"):
        return "调度失败：%s" % item["error"]
    head = "[%s] %s v%s（cron %s）" % (str(item.get("slot", ""))[-5:],
                                      item.get("skill_id", ""),
                                      item.get("version", "?"),
                                      _schedule_cadence(item))
    if not item.get("executed"):
        return head + " → 到点（未执行）"
    if item.get("error"):
        return head + " → 执行异常：%s" % item["error"]
    tail = "status=%s 自评=%s" % (item.get("status") or "-", item.get("eval") or "-")
    if item.get("upgraded"):
        tail += " 升到 v%s" % item.get("version_after")
    return head + " → " + tail


def cmd_schedule(args: argparse.Namespace) -> int:
    from . import scheduler

    cfg = Config.load(Path(args.config) if args.config else None)
    if args.list:
        now = datetime.fromisoformat(args.now) if args.now else datetime.now()
        items = scheduler.upcoming(SkillStore(cfg.skills_dir), now)
        if not items:
            print("没有已注册的定时技能（trigger.type=schedule）")
            return 0
        print("已注册定时技能（当前 %s）：" % now.replace(microsecond=0).isoformat())
        for it in items:
            print("  %-22s v%d  cron %-28s 下次 %s"
                  % (it["skill_id"], it["version"], _schedule_cadence(it),
                     it["next_at"] or "-"))
        return 0

    state_path = Path(args.state) if args.state else None
    factory = lambda now: Runtime(cfg, now=now)
    if args.watch:
        print("定时调度已启动：每 %.1fs 检查一次（Ctrl+C 退出）" % args.interval)

        def on_tick(now, results):
            for item in results:
                print("%s %s" % (now.replace(microsecond=0).isoformat(),
                                 _format_schedule_item(item)), flush=True)

        try:
            scheduler.watch(cfg, factory, interval_s=args.interval,
                            max_ticks=args.max_ticks, state_path=state_path,
                            on_tick=on_tick)
        except KeyboardInterrupt:
            print("\n已退出定时调度")
        return 0

    now = datetime.fromisoformat(args.now) if args.now else datetime.now()
    results = scheduler.tick(cfg, now, runtime_factory=factory, state_path=state_path,
                             force=args.force, dry_run=args.dry_run)
    if not results:
        print("当前 %s 没有到点的定时技能" % now.replace(microsecond=0).isoformat())
        return 0
    ok = True
    for item in results:
        print(_format_schedule_item(item))
        if item.get("executed") and (item.get("error")
                                     or item.get("status") != "success"):
            ok = False
    return 0 if ok else 1


def cmd_notify(args: argparse.Namespace) -> int:
    cfg = Config.load(Path(args.config) if args.config else None)
    ctx = ToolContext(backend=None, cloud=None, config=cfg, now=datetime.now)
    result = build_registry().call("notify.push", {
        "level": args.level, "title": args.title, "body": args.body,
    }, ctx)
    print("本地通知：id=%s level=%s ts=%s → %s"
          % (result["id"], result["level"], result["ts"], cfg.notify_log))
    remote = result.get("remote")
    if not remote:
        print("远程推送：未配置（仅本地）")
        return 0
    if remote.get("ok"):
        print("远程推送：成功（%s，HTTP %s，%dms）"
              % (remote.get("channel"), remote.get("http_status"),
                 remote.get("latency_ms", 0)))
        return 0
    print("远程推送：失败（%s，HTTP %s，%s）"
          % (remote.get("channel"), remote.get("http_status"), remote.get("error") or "未知原因"))
    return 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="xiaoman", description="小满 · 会成长的具身家庭 OS")
    p.add_argument("--config", help="配置文件路径，默认仓库根 config.json")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", help="环境与配置自检").set_defaults(func=cmd_doctor)
    sub.add_parser("demo", help="跑八个演示场景并生成报告").set_defaults(func=cmd_demo)

    t = sub.add_parser("teach", help="把一句话教成技能")
    t.add_argument("text")
    t.add_argument("--confirm", action="store_true", help="确认并注册入库")
    t.add_argument("--no-llm", action="store_true", help="只用规则解析，不用大模型精修")
    t.set_defaults(func=cmd_teach)

    r = sub.add_parser("run", help="执行已注册技能")
    r.add_argument("skill_id")
    r.add_argument("--now", help="指定执行时间（ISO），用于复现定时任务")
    r.set_defaults(func=cmd_run)

    sc = sub.add_parser("schedule", help="定时调度：cron 到点自动执行已注册技能")
    sc.add_argument("--now", help="指定检查时间（ISO），用于复现")
    sc.add_argument("--list", action="store_true", help="列出定时技能与下次触发时间")
    sc.add_argument("--watch", action="store_true", help="常驻循环，按 --interval 秒轮询")
    sc.add_argument("--interval", type=float, default=5.0, help="常驻轮询间隔秒（默认 5）")
    sc.add_argument("--max-ticks", type=int, help="常驻最多检查几轮（演示/测试用）")
    sc.add_argument("--dry-run", action="store_true", help="只列出到点技能，不执行")
    sc.add_argument("--force", action="store_true", help="忽略本时间槽已触发记录再执行一次")
    sc.add_argument("--state", help="调度状态文件路径（缺省 data/schedule_state.json）")
    sc.set_defaults(func=cmd_schedule)

    nt = sub.add_parser("notify", help="推送一条测试通知（本地 jsonl，配了 webhook 时同步远程）")
    nt.add_argument("--level", default="info", choices=["info", "warn", "urgent", "human_confirm"])
    nt.add_argument("--title", required=True)
    nt.add_argument("--body", required=True)
    nt.set_defaults(func=cmd_notify)

    a = sub.add_parser("ask", help="回溯问答")
    a.add_argument("question")
    a.add_argument("--top-k", type=int, default=3)
    a.set_defaults(func=cmd_ask)

    c = sub.add_parser("correct", help="用一句话纠正最近一条记忆，关联技能会升版")
    c.add_argument("text")
    c.add_argument("--event", type=int, help="要纠正的事件编号，缺省最近一条")
    c.add_argument("--now", help="指定时间（ISO），用于复现")
    c.add_argument("--no-skill", action="store_true", help="只改记忆，不升版技能")
    c.set_defaults(func=cmd_correct)

    rp = sub.add_parser("replay", help="回放某实体/事件最后一次出现的旧帧与红框")
    rp.add_argument("entity", nargs="?")
    rp.add_argument("--event", type=int)
    rp.add_argument("--no-show", action="store_true", help="不调用屏幕，只返回回放信息")
    rp.set_defaults(func=cmd_replay)

    mv = sub.add_parser("move", help="底盘小步移动（带红外避障急停）")
    mv.add_argument("direction", choices=["forward", "backward", "left", "right", "stop"])
    mv.add_argument("--speed", type=float, default=0.5, help="0.1–0.6，默认 0.5")
    mv.add_argument("--duration", type=float, default=0.5, help="秒；倒车最多 1.0")
    mv.set_defaults(func=cmd_move)

    sub.add_parser("skills", help="列出技能与版本").set_defaults(func=cmd_skills)
    sub.add_parser("runs", help="汇总执行日志").set_defaults(func=cmd_runs)

    ing = sub.add_parser("ingest", help="起端侧事件包接收端（POST /ingest）")
    ing.add_argument("--host", help="缺省取配置 ingest.host")
    ing.add_argument("--port", type=int, help="缺省取配置 ingest.port")
    ing.add_argument("--device-endpoint", help="拉帧用的板端地址，缺省取配置 device.endpoint")
    ing.set_defaults(func=cmd_ingest)

    e = sub.add_parser("events", help="列出事件记忆")
    e.add_argument("--limit", type=int, default=20)
    e.set_defaults(func=cmd_events)

    rb = sub.add_parser("rollback", help="回滚技能版本")
    rb.add_argument("skill_id")
    rb.add_argument("version", type=int)
    rb.set_defaults(func=cmd_rollback)

    ex = sub.add_parser("export", help="导出技能 JSON")
    ex.add_argument("skill_id")
    ex.add_argument("path")
    ex.add_argument("--version", type=int)
    ex.set_defaults(func=cmd_export)
    return p


def main(argv: Optional[list] = None) -> int:
    utf8_stdio()
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
