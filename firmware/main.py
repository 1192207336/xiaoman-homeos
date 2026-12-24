"""端侧主循环：门控 → 只有触发才取帧上传。

    板上单独跑门控：python main.py --config config.json
    板上同时要工具服务（推荐）：python harness_server.py --config config.json --with-gate
    （同一块板只起一个进程，两个进程各开一次摄像头/屏幕/PWM 会抢设备）
    PC 联调：python -m firmware.main --stub --seconds 5

触发后把事件包追加到 spool/events.jsonl（帧留在板上，由 harness 的 /frames 提供下载）；
配置了 upload_url 时同时 POST 一份给 Agent 侧接收端（agent/ingest.py，POST /ingest）。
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


def run(hal, cfg, seconds=None, log=print, stop_event=None, stats_sink=None):
    """跑门控循环；seconds=None 表示一直跑（stop_event 置位也可停）。返回门控统计。"""
    gate = Gate(cfg.get("gate"))
    spool_dir = cfg.get("spool_dir", "spool")
    os.makedirs(spool_dir, exist_ok=True)
    spool = os.path.join(spool_dir, "events.jsonl")
    interval = float(cfg.get("interval_s", 0.2))
    burst = int(cfg.get("burst", 3))
    upload_url = cfg.get("upload_url", "")
    token = cfg.get("token", "")

    started = time.time()

    def publish(running):
        if stats_sink is None:
            return
        stats_sink.update(gate.stats())
        stats_sink.update({
            "running": running,
            "upload_url_configured": bool(upload_url),
            "spool": spool,
            "interval_s": interval,
            "elapsed_s": round(time.time() - started, 3),
        })

    publish(True)
    try:
        while seconds is None or time.time() - started < seconds:
            if stop_event is not None and stop_event.is_set():
                break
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
                if upload_url:
                    try:
                        _post(upload_url, package, token)
                    except (urllib.error.URLError, OSError) as e:
                        log("上传失败（事件包已留在 %s）：%s" % (spool, e))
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
