"""端侧主循环：门控 → 只有触发才取帧上传。

    板上单独跑门控：python main.py --config config.json
    板上同时要工具服务（推荐）：python harness_server.py --config config.json --with-gate
    （同一块板只起一个进程，两个进程各开一次摄像头/屏幕/PWM 会抢设备）
    PC 联调：python -m firmware.main --stub --seconds 5

触发后把事件包追加到 spool/events.jsonl（帧留在板上，由 harness 的 /frames 提供下载）；
配置了 upload_url 时同时 POST 一份给 Agent 侧接收端（agent/ingest.py，POST /ingest）。
上传失败的事件包进入 spool/pending.jsonl，在后续循环按 upload_retry_s 间隔补传（FIFO，至少一次）。
"""
import argparse
import json
import os
import time
import urllib.error
import urllib.request

try:
    from .gating import Gate
    from .hal import MaixHAL, StubHAL
except ImportError:  # 板上平铺上传时没有包结构
    from gating import Gate
    from hal import MaixHAL, StubHAL


def _post(url, package, token=""):
    data = json.dumps(package, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.read()


def _read_pending(path, log=print):
    """读待传队列；损坏行跳过，避免一行坏数据卡住后续补传。"""
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.readlines()
    except FileNotFoundError:
        return []
    out = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            pkg = json.loads(line)
        except ValueError:
            log("跳过损坏的待传事件包：%r" % line[:80])
            continue
        if isinstance(pkg, dict):
            out.append(pkg)
    return out


def _write_pending(path, packages):
    """原子重写待传队列；为空时删除文件。"""
    if not packages:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        return
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        for pkg in packages:
            fh.write(json.dumps(pkg, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def run(hal, cfg, seconds=None, log=print, stop_event=None, stats_sink=None):
    """跑门控循环；seconds=None 表示一直跑（stop_event 置位也可停）。返回门控统计。"""
    gate = Gate(cfg.get("gate"))
    spool_dir = cfg.get("spool_dir", "spool")
    os.makedirs(spool_dir, exist_ok=True)
    spool = os.path.join(spool_dir, "events.jsonl")
    pending_path = os.path.join(spool_dir, "pending.jsonl")
    interval = float(cfg.get("interval_s", 0.2))
    burst = int(cfg.get("burst", 3))
    upload_url = cfg.get("upload_url", "")
    token = cfg.get("token", "")
    retry_s = max(0.0, float(cfg.get("upload_retry_s", 5.0)))
    pending_items = _read_pending(pending_path, log)
    upload_ok = 0
    upload_failed = 0
    upload_retried = 0

    started = time.time()
    last_retry = started - retry_s if pending_items else started

    def publish(running):
        if stats_sink is None:
            return
        stats_sink.update(gate.stats())
        stats_sink.update({
            "running": running,
            "upload_url_configured": bool(upload_url),
            "spool": spool,
            "pending_uploads": len(pending_items),
            "upload_ok": upload_ok,
            "upload_failed": upload_failed,
            "upload_retried": upload_retried,
            "interval_s": interval,
            "elapsed_s": round(time.time() - started, 3),
        })

    def flush_pending():
        nonlocal pending_items, upload_ok, upload_failed, upload_retried, last_retry
        last_retry = time.time()
        if not upload_url or not pending_items:
            return
        remaining = []
        delivered = 0
        for idx, pkg in enumerate(pending_items):
            try:
                _post(upload_url, pkg, token)
            except (urllib.error.URLError, OSError) as e:
                remaining = pending_items[idx:]
                upload_failed += 1
                log("补传失败（仍有 %d 个事件包待传）：%s" % (len(remaining), e))
                break
            delivered += 1
            upload_ok += 1
            upload_retried += 1
        pending_items = remaining
        _write_pending(pending_path, pending_items)
        if delivered:
            log("补传成功：%d 个事件包已送达，剩余待传 %d 个"
                % (delivered, len(pending_items)))

    publish(True)
    try:
        while seconds is None or time.time() - started < seconds:
            if stop_event is not None and stop_event.is_set():
                break
            if upload_url and pending_items and time.time() - last_retry >= retry_s:
                flush_pending()
            small, img = hal.small_gray()
            result = gate.update(small, model_conf=hal.detect(img),
                                 sound_event=hal.sound_event(), imu_event=hal.imu_event(),
                                 now_s=time.time() - started)
            if result["trigger"]:
                capture = hal.camera_capture(None, burst)
                frames = capture.get("frames") or []
                package = {
                    "ts": frames[0]["ts"] if frames else "",
                    "preset": capture.get("preset", ""),
                    "gate": result,
                    "frames": frames,
                }
                with open(spool, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(package, ensure_ascii=False) + "\n")
                log("触发上传：%s %d 帧 score=%.2f reasons=%s"
                    % (package["preset"], len(frames), result["score"], result["reasons"]))
                if upload_url and not pending_items:
                    try:
                        _post(upload_url, package, token)
                        upload_ok += 1
                    except (urllib.error.URLError, OSError) as e:
                        upload_failed += 1
                        pending_items.append(package)
                        _write_pending(pending_path, pending_items)
                        last_retry = time.time()
                        log("上传失败（事件包已加入待传队列 %s，当前 %d 个）：%s"
                            % (pending_path, len(pending_items), e))
                elif upload_url:
                    pending_items.append(package)
                    _write_pending(pending_path, pending_items)
                    log("待传队列未清空，新事件包排队（%d 个）" % len(pending_items))
            publish(True)
            time.sleep(interval)
    finally:
        publish(False)
    return gate.stats()


def main(argv=None):
    parser = argparse.ArgumentParser(description="小满端侧门控循环")
    parser.add_argument("--config", default="config.json")
    parser.add_argument("--stub", action="store_true", help="用假设备跑（PC 联调）")
    parser.add_argument("--seconds", type=float, help="只跑这么多秒，缺省一直跑")
    args = parser.parse_args(argv)

    cfg = {}
    if os.path.exists(args.config):
        with open(args.config, encoding="utf-8") as fh:
            cfg = json.load(fh)
    if args.stub:
        cfg.setdefault("frames_dir", "frames")
        cfg.setdefault("spool_dir", "spool")
        hal = StubHAL(cfg["frames_dir"], cfg.get("base_url", "http://127.0.0.1:8080"),
                      cfg.get("presets"))
    else:
        hal = MaixHAL(cfg)

    stats = run(hal, cfg, seconds=args.seconds)
    print("门控统计：%s" % json.dumps(stats, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
