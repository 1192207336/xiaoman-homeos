# 小满 HomeOS · 实板药盒防误服红卡 / 绿卡证据（2026-12-27 ~ 12-28）

本目录收录松果 CAM（MaixCAM2）实板 + 真实云端模型与推送通道的最终两轮运行证据：
一轮**拿错药盒→红卡拦阻**，一轮**拿对药盒→绿卡确认并记账**。均为真实摄像头取帧、真实
`MiniCPM-OCR-1.0`、真实 `VoxCPM2` 合成播报、真实 `Server酱` 手机推送（红卡轮），并写入
独立 SQLite 数据库；未使用模拟器或脚本化假后端。

- 代码状态：红卡轮运行于 `4a6462e`（倾斜 OCR 重试 30°/-30°）；绿卡轮运行于 `e0e081b`（重试角度调整为 25°/35°/-25°），两者均已同步到 `main`；全量单测 351 项通过（该轮录制时；当前 358 项）
- 板端：松果 CAM MaixCAM2，`harness_server --with-gate`，`http://10.102.168.1:8080`，
  固定机位 `preset=home`，摄像头 640×480；刷写固件为仓库 `firmware/` 版本
- 模型与通道：`MiniCPM-OCR-1.0`（整图 + 4 块裁切选优；整图/裁切全失败时顺/逆时针旋转重试）、
  `VoxCPM2`（PC 代理合成 WAV 下发板端 `speaker/play_wav`，日志标 `voxcpm2_online`）、
  `Server酱`（真实手机推送，HTTP 200）
- 运行命令（数据目录用 `.tmp/` 隔离，未入库）：

```bash
# 红卡：期望非布司他，画面放藿香正气水
PYTHONUTF8=1 python -u -m agent.med_demo --endpoint http://10.102.168.1:8080 \
  --expected 非布司他 --data-dir .tmp/board_med_huoxiang4

# 绿卡：期望非布司他，画面放非布司他，确认窗口 45 秒
PYTHONUTF8=1 python -u -m agent.med_demo --endpoint http://10.102.168.1:8080 \
  --expected 非布司他 --confirm-timeout 45 --data-dir .tmp/board_med_green2
```

## 证据总览

| 项目 | 红卡（拿错药盒） | 绿卡（核对通过 + 确认服药） |
| --- | --- | --- |
| 运行时间 | 2026-12-27 23:34:43 | 2026-12-28 00:18:22 |
| 期望药品 | 非布司他 | 非布司他 |
| 画面实拍帧 | [red-frame.jpg](red-frame.jpg)（藿香正气水） | [green-frame.jpg](green-frame.jpg)（非布司他片） |
| OCR 结果 | 药名=「香正气水」 | 药名=「非布司他」 |
| 核验结论 | `mismatch`（药名不符） | `match`（药名命中「非布司他」） |
| 屏幕卡片 | `theme=danger`，标题「拿错药盒 请勿服用」，无按钮，`rendered=True` | `theme=ok`，标题「核对通过：非布司他」，按钮 `['已服药', '稍后提醒']`，`rendered=True` |
| 语音播报 | 「拿错了，这是香正气水，不是非布司他。请不要服用。」`[voxcpm2_online]` | 「核对通过，这是非布司他。请按医嘱服用，并在屏幕上确认。」`[voxcpm2_online]` |
| 确认交互 | 不进入确认（拦阻） | `confirmed=True`，`source=imu`（轻敲板子），按钮「已服药」，耗时 0.16s |
| 手机告警 | 红卡 `urgent`，`pushed=True`，id `4f17a7c7`，Server酱 `HTTP 200` 1421ms | 无需推送（绿卡已确认） |
| 落库 | `events`: `med_mismatch` / `blocked`；`med_logs`: `mismatch` / `confirmed=0` | `events`: `med` / `confirmed`；`med_logs`: `match` / `confirmed=1` / `confirm_source=imu` |
| 原始日志 | [red-mismatch.log](red-mismatch.log) | [green-match.log](green-match.log) |
| 数据库导出 | [red-db.json](red-db.json) | [green-db.json](green-db.json) |
| 通知记录 | [red-notification.jsonl](red-notification.jsonl) | — |

### 红卡运行日志（原样）

```text
期望药品：非布司他
识别结果：药名=香正气水 / 规格用法=（空）
核验结论：mismatch（药名不符）
屏幕卡片：theme=danger title=拿错药盒 请勿服用 buttons=[] rendered=True
语音播报：拿错了，这是香正气水，不是非布司他。请不要服用。 [voxcpm2_online]
告警推送：color=red level=urgent pushed=True id=4f17a7c7 远程 serverchan ok=True HTTP 200 1421ms
落库：event_id=1 med_log_id=1 frame=.tmp\board_med_huoxiang4\frames\233424-home-0.jpg
```

推送记录（`red-notification.jsonl`）：

```json
{"id": "4f17a7c7", "ts": "2026-12-27T23:34:43", "level": "urgent", "title": "小满药盒告警：拿错药盒", "body": "识别到：香正气水，应为：非布司他。已拦阻未服用，请核对药盒。", "evidence": ["233424-home-0"], "remote": {"channel": "serverchan", "ok": true, "http_status": 200, "latency_ms": 1421}}
```

### 绿卡运行日志（原样）

```text
期望药品：非布司他
识别结果：药名=非布司他 / 规格用法=（空）
核验结论：match（药名命中「非布司他」）
屏幕卡片：theme=ok title=核对通过：非布司他 buttons=['已服药', '稍后提醒'] rendered=True
语音播报：核对通过，这是非布司他。请按医嘱服用，并在屏幕上确认。 [voxcpm2_online]
确认结果：confirmed=True source=imu button=已服药 elapsed=0.16s
告警推送：无需推送（绿卡已确认）
落库：event_id=1 med_log_id=1 frame=.tmp\board_med_green2\frames\001758-home-0.jpg
```

## 证据链对应关系

1. **原始帧**：`red-frame.jpg` / `green-frame.jpg` 为板载摄像头通过 `camera/capture` 取回并落盘的 JPEG，未裁剪、未合成。
2. **OCR 与规则**：真实 `MiniCPM-OCR-1.0` 输出写入 `med_logs.ocr_json`：
   红卡 `{"药名": "香正气水"}`、绿卡 `{"药名": "非布司他"}`；规则核验结果写入
   `med_logs.verdict`（`mismatch` / `match`）与 `events.kind`（`med_mismatch` / `med`）。
3. **屏幕与播报**：屏幕卡片经板端 `screen/show` 返回 `rendered=True`；播报经
   `med_demo._announce` → `LLMCloud.tts_synthesize`（VoxCPM2）→ 板端 `speaker/play_wav`，
   日志模式为 `voxcpm2_online`，不是预录兜底。
4. **确认**：绿卡轮通过板载 IMU 轻敲触发 `ui/wait_confirm`，0.16s 返回 `confirmed=True`，
   按钮「已服药」，写入 `med_logs.confirm_source=imu`、`confirmed=1`、`events.result=confirmed`。
5. **手机告警**：红卡轮经 `notify.push` 推送 Server酱（HTTP 200，1421ms），本地
   `notifications.jsonl` 留存 id `4f17a7c7`；绿卡确认后按设计不推送。
6. **数据库导出**：`red-db.json` / `green-db.json` 直接由各自运行目录的 `events.db` 导出
   （`events` 与 `med_logs` 各 1 行；原始 `frame_path` 指向隔离的 `.tmp/` 数据目录，对应帧已复制为本目录的 `*-frame.jpg`）。

## 同轮校准与 fail-safe 记录（如实保留）

| 轮次 | 时间 | 结果 | 说明 |
| --- | --- | --- | --- |
| 红卡·校准 1 | 2026-12-27 23:32 | `uncertain` 红卡 | 倾斜藿香正气水帧原角度 OCR 返回占位符 `![image]()`；系统按 fail-safe 判「无法确认 请勿服用」并正常红卡 + VoxCPM2 + Server酱推送（HTTP 200，953ms，id `dca435bb`），未误判为通过 |
| 绿卡·校准 1 | 2026-12-28 00:12 | `mismatch` 红卡 | 非布司他药盒倾斜角度不当时 OCR 把非药名文字幻觉成「杨成/王刚译 著者」，规则判药名不符并拦阻（推送 id `f64edd5b`）；随后调正摆位并将倾斜重试角度设为 25°/35°/-25°（提交 `e0e081b`），最终绿卡轮旋转 35° 读出「非布司他」 |
| 网络故障与修复 | 2026-12-27 23:22 | 401 `invalid_device_proof` | `api.modelbest.cn` 多 AAAA 不可达，Python 3.9 `urllib` 串行等 IPv6 超时约 60s，请求到达时 MAP 签名时间戳过期；`openai_compat.py` 改为 IPv4 优先（提交 `4a6462e`），修复后 OCR/播报/推送全部恢复正常 |

## 诚实边界

- 本目录的屏幕卡片状态来自 `harness_server` 的 `screen/show` 返回值 `rendered=True`；**尚未附手机拍摄的屏幕实物照片**，手机实拍镜头计划在替换演示视频草稿第 3–5 段时补录。
- 画面偏斜且靠近边缘，OCR 读到的药名有裁切：红卡帧读成「香正气水」（首字「藿」出画），绿卡帧读成「非布司他」（末字「片」出画）；规则核对只核对药名，`dose` 为空，不影响 mismatch/match 结论。
- 药盒为常见公开药品包装，帧内仅有桌面药盒、水杯、瓶罐等杂物，不含个人身份信息；所有 API key、绑定凭据、webhook SendKey 均未进入本目录。
