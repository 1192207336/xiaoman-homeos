# 小满 HomeOS · 实板隔天吃药提醒 + 确认拍照留证（2027-01-01）

本目录收录松果 CAM（MaixCAM2）实板 + 真实 `VoxCPM2` 播报的一轮「隔天吃药提醒 → 触摸确认 → 确认瞬间拍照留证 → SQLite 落库」运行证据：真实板载摄像头、真实屏幕触摸确认、真实在线语音合成，未使用模拟器或脚本化假后端。

- 代码状态：`main` 当前提交（新增 `agent/med_reminder.py`、`med.remind_confirm` 工具、隔天调度 `every_days` + `anchor` 与 `tests/test_med_schedule.py` 7 项；全量单测 358 项通过）
- 板端：松果 CAM MaixCAM2，`harness_server --with-gate`，`http://10.102.168.1:8080`，固定机位 `preset=home`，摄像头 640×480，`audio_volume=20`
- 运行命令（隔离数据目录 `.tmp/board_med_every_other_1`，`--no-push` 未推微信；`--now 2027-01-01T08:00:00` 用于在当晚静默时段 23:00–07:00 之外验证语音）：

```bash
python -m agent.med_reminder --endpoint http://10.102.168.1:8080 \
  --expected 非布司他 --dose 半片 --confirm-timeout 60 \
  --now 2027-01-01T08:00:00 --data-dir .tmp/board_med_every_other_1 --no-push
```

## 运行结果

| 项目 | 结果 |
| --- | --- |
| 提醒卡片 | `theme=warn`，`title=该吃药了：非布司他`，`buttons=['已服药', '稍后提醒']`，`rendered=True` |
| 语音播报 | 「提醒你：今天该吃半片非布司他了。请把半颗药放在镜头前，然后点已服药确认。」`[voxcpm2_online]` |
| 确认交互 | `clicked=True confirmed=True source=touch button=已服药 elapsed=5.77s` |
| 留证照片 | [confirm-frame.jpg](confirm-frame.jpg)，58,236 字节，`frame=234152-home-0`（确认瞬间板载摄像头抓拍：手持药盒/半片药） |
| 最终卡片 | `theme=ok`，`title=已记录服药`，`rendered=True`（带留证帧原图） |
| 落库 | `event_id=1`、`med_log_id=1`；`events.kind=med`、`result=confirmed`；`med_logs.verdict=reminder`、`confirmed=1`、`confirm_source=touch`、`confirm_button=已服药`、`dose=半片`、`frame_path`/`confirm_frame_path` 均指向留证照片 |
| 原始输出 | [run.log](run.log) |
| 数据库导出 | [db.json](db.json) |

## 证据链对应关系

1. **原始留证照片**：`confirm-frame.jpg` 为确认瞬间由板载摄像头当前帧复制留存（`data/med_photos/med_confirm_20270101-080000_234152-home-0.jpg` 的归档副本），未裁剪、未合成。
2. **拍照时机**：`med.remind_confirm` 先显示提醒卡并等待 `ui_wait_confirm`；仅在用户点「已服药」（`source=touch`）后才调用 `camera_capture` 拍 1 帧，因此照片对应「确认已经服用」那一刻；超时、点「稍后提醒」不拍照。
3. **语音**：经 `LLMCloud.tts_synthesize`（VoxCPM2）合成 WAV 下发板端 `speaker/play_wav`，日志模式 `voxcpm2_online`，不是预录兜底。
4. **落库**：`db.json` 直接由 `.tmp/board_med_every_other_1/events.db` 的 `events` 与 `med_logs` 导出；`frame_path` 为运行时相对路径，对应帧已复制为本目录 `confirm-frame.jpg`。

## 诚实边界

- 本次为隔离数据目录的手动实板测试；正式 `data/skills` 的常驻 `schedule --watch` 调度尚未启用，需要在正式数据目录用 `teach` 注册（默认口径：从 2027-01-01 起每 2 天 08:00）。
- 本次使用固定测试时间 `--now 2027-01-01T08:00:00` 与 `--no-push`：时间戳为测试复现值，未触发 Server酱 手机推送（推送通道已在 2026-12-26 药盒告警轮实板验收）。
- 照片记录的是确认瞬间画面，不自动识别画面内是否为半片非布司他；「超时 / 稍后提醒 / 拍照失败不记为已服药」由 `tests/test_med_schedule.py` 与本地模拟器验证，未在实板逐条重跑。
- 照片中出现的是常见药盒/桌面杂物，不含人脸、证件、密钥或绑定凭据。
