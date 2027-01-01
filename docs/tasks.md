# 任务与进度

周期 2026-12-11 → 2027-01-15；**不设前置报名，提交作品即参赛**（官方规则页 2026-12-14 已核对）。板子滚动审核寄出，最后寄出日 2027-01-08，**借用期 = 签收次日起 14 个自然日**，通过初审即可免费留板。
策略不变：**先做不依赖板子的部分，板到即集成。** 2026-12-16 申请通过；**2026-12-21 签收开发板**，借用期至 **2027-01-04**（签收次日起 14 个自然日），按 `docs/submission.md` 倒排「联调 + 拍摄 + 投稿」。**2026-12-24 初审策略调整：不焊接、不接底盘/舵机/灯，初审主线改为固定机位实板（摄像头/屏幕/扬声器）+ PC/模拟器验证，见 [docs/initial-review-plan.md](initial-review-plan.md)；接线留到通过初审后。**

状态：✅ 已完成 ｜ 🟡 进行中 ｜ ⏳ 待板到货 ｜ ⬜ 未开始

## W1 · 12-12 ~ 12-18

| 任务 | 状态 | 落点 |
| --- | --- | --- |
| 松果 CAM 申请表 | ✅ | 2026-12-16 审核通过；**2026-12-21 开发板到货签收**；文案见 `docs/apply-form.md` |
| 仓库初始化、许可、目录结构 | ✅ | `LICENSE` `.gitignore` `requirements.txt` `config.example.json` |
| Agent 骨架（规划闭环、工具白名单、安全约束） | ✅ | `agent/planner.py` `agent/tools/` `agent/config.py` |
| 模拟器与八个场景端到端 | ✅ | `sim/` `python -m sim.run_scenarios`（验收 51/51） |
| 技能库 MVP（教学、校验、版本、回滚、导入导出） | ✅ | `agent/teach.py` `agent/skills.py` `skills/*.yaml` |
| 记忆库 MVP（时间+向量+实体检索、脱敏、可删） | ✅ | `agent/memory.py` `agent/qa.py` `agent/privacy.py` |
| 自评与技能自演化闭环 | ✅ | `agent/review.py`（模拟器内验证升版与回滚） |
| 端侧门控与云台逻辑 | ✅ | `firmware/gating.py` `firmware/ptz.py`（有单测） |
| 板端工具服务与契约 | ✅ | `firmware/hal.py` `firmware/harness_server.py` `tests/test_device_contract.py`（含 `lamp/set` 路由） |
| 联动灯光（第五场景） | 🟡 | `lamp.set` 工具 + 条件校验 + 模拟器回路已通；**真实灯控网关待接**（米家 / Home Assistant / 红外） |
| 板端语音 / IMU / 预装检测 / GPIO 接线 | ✅ | `MaixHAL` 2026-12-21 实板核对：IMU（LSM6DSOW，m/s² 已归一到 g）、音频共用单 Recorder、YOLO11/YOLOv5 可加载、PWM B2/B3、中文字体、屏幕（需先停 `launcher`）；`tests/test_maix_hal.py` 41 项；TTS/ASR 端点与 `gpio_pins` 待填 |
| 独立单测套件 | ✅ | `python -m unittest discover -s tests`（358 项） |
| 采集 800 张并定标注规范 | 🟡 | 采集与标注规范 v1 已定（`train/README.md`：800+300、7 类标签、脱敏与指标）；数据集工具链已实现（`train/dataset.py` 校验/统计/分层切分/SFT 导出、`train/sanitize.py` 区域马赛克/模糊+去 EXIF+可选人脸检测、`train/predict.py` 逐张基线预测+断点续跑、`train/evaluate.py` recall/FPR/证据框 IoU 报告，`tests/test_train_dataset.py` 15 项 + `tests/test_train_eval.py` 18 项）；真实数据待本人采集（加分项） |
| 接官方模型 API（MAP 平台，绑定设备领取额度） | ✅ | 2026-12-21 设备绑定完成（`/root/.config/modelbest/`），凭据拷到本机 `.tmp/modelbest/`（不入库）；Agent 新增 `agent/llm/map_sign.py` 设备 P-256 签名并接入 `OpenAICompatClient`；实测 `/v1/models` 10 个模型、`MiniCPM5-15B-A2.5B` 对话与 `tool_calls`、`MiniCPM-V-4.7-1B` 视觉复核、`MiniCPM-OCR-1.0` OCR 脱敏；配额与限流待确认 |
| 初审材料与投稿作战包 | ✅ | `docs/submission.md`（可粘贴文案、三条硬验收自检表、投稿前清单）+ `docs/video-script.md`（4 分钟分镜） |
| Release 与 tag（初审版） | ✅ | `v1.0.0-initial`（2026-12-27 预发布，含视频草稿附件）：https://github.com/1192207336/xiaoman-homeos/releases/tag/v1.0.0-initial |
| 项目展示页与在线托管 | ✅ | `docs/index.html` + `docs/assets/showcase-hero.png`（README 首屏主视觉）；GitHub Pages 已上线 https://1192207336.github.io/xiaoman-homeos/ （Settings→Pages：main `/docs`，`docs/.nojekyll` 关闭 Jekyll 处理） |

## W2 · 12-19 ~ 12-25

| 任务 | 状态 | 备注 |
| --- | --- | --- |
| 板到货 3 天内联调（系统、Harness、屏幕、麦、扬声器、PWM 云台） | 🟡 | 2026-12-21 首轮实板：SSH `root@10.102.168.1`、MaixPy 4.12.6、`harness_server --with-gate` 在板上跑通（`/health`、屏幕中文、抓帧、云台 goto 均 200）；摄像头能出帧但**镜头保护膜挡住**（请取下）；2026-12-21 下午已通过 PC 热点连上外网（`/boot/wifi.*` 持久化）；逐步清单见 `firmware/README.md` |
| 舵机限位与机位校准 | ⏳ | 官方 MaixCAM2 用 B2/PWM4（yaw）与 B3/PWM5（pitch），配置已改；实际方向、行程与机位校准要装云台后现场确认，再改 `presets` 与 `ptz.py` 限位 |
| 底盘控制 + 避障急停 | 🟡 | 代码、模拟器与假设备/单测验证已完成（`firmware/chassis.py`、`tests/test_chassis.py` 15 项 + 场景 7）；**配件已到货但初审不接线**，不作为初审实机演示，通过初审后再按 `firmware/README.md` 第 11 步装板实测 |
| 双麦 / 扬声器 / 触摸屏 / 六轴 IMU 上板 | ✅ | 2026-12-25 实板核对：扬声器经 `speaker/play_wav` 播放 VoxCPM2 WAV 正常；触摸屏左半按钮 `(126,442)`、`source=touch`、`button=已服药` 实测确认，空闲 1s 正常超时无残留；IMU 按 9.80665 归一；2026-12-25 晚实板确认：右键「稍后提醒」`source=touch` `button=稍后提醒` `(495,391)` 2.94s、IMU 轻敲 `source=imu` `confirmed=true` `acc_delta=0.336g` 13.35s、音量 20 下 `speaker.speak` 经 VoxCPM2 实播 `muted=false`；未配 `tts_url` 时吃药提醒仍可用预录语音兜底 |
| PC 代理 VoxCPM2 → 板端播报 | ✅ | 2026-12-25 实板验证：`/v1/audio/speech` SSE 音频块聚合、修流式 WAV `0xFFFFFFFF` 头、`speaker/play_wav` 播报；失败退回预录/板端 TTS；`agent/cli.py`、`agent/llm/openai_compat.py`、`tests/test_map_sign.py` |
| 药盒 OCR 防误服闭环 | ✅ | 2026-12-25 实板验证：真实 `MiniCPM-OCR-1.0`（兼容纯文本键值行与 Markdown 标题）→ 规则核验（fail-safe，药名/剂量；`![image]()` 等占位符按空字段走 `uncertain`）→ 板端红/绿主题卡 + 大字按钮 → VoxCPM2 动态语音 → 触摸左半「已服药」确认/超时未确认 → SQLite `med_logs`/`events`（OCR 字段脱敏）；拿错红屏拦阻、`confirm_source=touch` `(126,442)`、8s 超时 `med_unconfirmed` 均已实板核对；右键「稍后提醒」`(495,391)` 与 IMU 轻敲 `acc_delta=0.336g` 已于 2026-12-25 晚实板确认；2026-12-26 药盒红/黄卡告警接入 `notify.push`（红=拿错/无法确认→`urgent`，黄=核对通过但未确认服药→`warn`，绿卡确认不推）并经 Server酱 实板推送 HTTP 200；**2026-12-27~28 实板最终两轮**：拿错（藿香正气水 vs 非布司他）红卡 `mismatch` + VoxCPM2 `voxcpm2_online` + Server酱 HTTP 200 id `4f17a7c7`；拿对（非布司他）绿卡 `match` + VoxCPM2 + IMU 轻敲确认 `confirmed=True source=imu elapsed=0.16s` + 无推送 + `med_logs.confirmed=1`，完整证据 `demo/board-evidence-20261228/`（提交 `4a6462e`、`e0e081b`、`8345d6b`）；`agent/med.py`、`agent/med_demo.py`、`tests/test_med.py` 19 项；**当前板端 `audio_volume=20`（已开声且用户确认音量合适）** |
| 药盒 OCR 批量评测 | ✅ | `agent/med_eval.py`：清单 JSON 按 `repeat` 展开逐次试跑，按期望结论/条件/药盒分组统计，OCR 异常记 `ocr_errors` 且不计正确、字段脱敏；`tests/test_med_eval.py` 8 项；2026-12-25 合成标签真实 `MiniCPM-OCR-1.0` 评测：基线 2 盒 × 2 次 4/4、平均 3.81s/次；多条件 2 盒 × 正常光/微暗光/轻微倾斜 × 2 次共 12/12 正确、平均 2.42s/次（单次 0.92–10.65s），三条件各 4/4；真实药盒多光照/倾斜实拍清单待补 |
| 接板上预装 Pose/YOLO 作门控第三路 | 🟡 | `config.json` 已填 `/root/models/yolo11n.mud`（`detect_backend: yolo11`），实板加载与 `detect()` 已跑通（镜头挡住时 0 检出）；镜头取下后核对实际检出。**门控诚实统计**已加：`GET /gate/stats` 返回 `frames_checked/passed/blocked/triggered/uploads/route_hits/last` 与 `upload_url_configured`，未启动门控时 `enabled=false` 不伪造；2026-12-25 实板静止桌面 3.2s 检查 15 帧、`passed=0`、`triggered=0`，`route_hits.model=7` 仅单路命中被挡下；2026-12-25 晚真实门控触发日志出现 `reasons: ['model']`（score 0.6271）与 `model+sound`，`route_hits.model` 升至 110，端侧 YOLO 第三路实板命中（手持红瓶靠近单次峰值 0.4317 未过 0.55 门限） |
| 端侧门控 vs 全量上云采样 | ✅ | `agent/gate_eval.py` 采样 `GET /gate/stats` 前后快照，输出检查帧数、ready、触发事件包、分路命中、`frames_per_event` 与 `frame_saving_rate`；明确口径为「每帧一次视觉调用 vs 触发事件包数」，提示 `upload_url` 未配置时只写 spool；`tests/test_gate_eval.py` 12 项；2026-12-25 实板：静止桌面 30.2s 检查 139 帧、`passed=0`、0 事件包（`model` 单路命中 81 次被挡下），累计 5048 帧 / 4 事件包、节省 99.9%；报告 `demo/gate-eval-20261225-*.json` |
| 实板+云端分段耗时实测 | ✅ | `agent/latency_eval.py` 实测 `/health`、`camera.capture`（含帧下载）、门控检查速率与真实 `vision.judge`，输出样本与均值/区间，门控未启动仅记跳过原因；`--ingest` 在临时数据目录调用真实 `Ingest.handle`（包校验→帧落盘→真实复核→`notify.push`→`ingest.jsonl`），不污染主 `data_dir`；`tests/test_latency_eval.py` 15 项；2026-12-25 实板+真实 `MiniCPM-V-4.7-1B`：`/health` 0.019s、取帧 0.063s（0.041–0.083s）、门控 4.62 帧/秒（10.1s/47 帧）、`vision.judge` 1.128s（3 次 0.918–1.470s，3/3 带 bbox；另一次 2.855s 触发裁剪复核并命中），取帧+视觉复核 1.191s；接收复核 `Ingest.handle` 2.127s（3 次 1.078–3.731s，3 次 `normal/info` 并落通知），取帧+接收复核 2.186s；均不含规划/屏幕/播报（接收复核另不含板端 HTTP 上传）；报告 `demo/latency-eval-20261225.json`、`demo/latency-eval-20261225-ingest.json` |
| 找物彩排自评升版自动重试 | ✅ | `agent/board_demo.py` 首次未达成功且自评升版时自动加载新版技能重跑（默认最多 1 次，`--max-retries 0` 关闭；连续两次失败转 `needs_human_confirm` 后停止；最终执行与自评均为 `success` 才返回 0）；`tests/test_board_demo.py` 8 项；真实实板「首次失败→新版成功」待彩排补录 |
| 端侧事件包上传待传队列与补传 | ✅ | `firmware/main.py` POST 失败的事件包进 `spool/pending.jsonl`，主循环按 `upload_retry_s`（默认 5s）FIFO 补传；有积压时新包排队；原子重写、清空删除、坏行跳过；重启续传且不重复写 spool；`/gate/stats` 新增 `pending_uploads/upload_ok/upload_failed/upload_retried`；`tests/test_spool_retry.py` 5 项（上传失败→补传成功、持续失败保留队列、重启续传、无 `upload_url` 不生成队列、坏行跳过与部分送达）；2026-12-25 已同步板端并重启 harness，`GET /gate/stats` 返回新字段；同日板端 StubHAL 模拟门控触发 + PC 真实接收端实测：离线 POST 超时入队 `pending.jsonl`，接收端恢复后板端空闲循环自动补传成功、队列清空，Agent 侧落 2 条接收记录与 2 条通知（真实 HTTP 与真实模型）；2026-12-25 板端 `config.json` 已持久配置 `upload_url=http://10.102.168.100:18090/ingest`、`base_url=http://10.102.168.1:8080`（备份 `config.json.bak-20261225-upload`），重启 harness 后 `/gate/stats` 显示 `upload_url_configured=true`、`pending_uploads=0`，板端到 PC 18090 实测 POST 200；2026-12-25 晚真实门控触发 4 次，其中 2 包在接收端离线时进 `pending.jsonl`、接收端启动后自动补传成功（`upload_retried=2`、`pending_uploads=0`），`data/ingest.jsonl` 累计 6 条真实复核记录（3 normal/info + 3 alert/urgent）；音量 20 下 `speaker.speak` 实测 `mode=voxcpm2_online`、`muted=false` |
| 定时吃药提醒（本地闭环） | ✅ | 「每天早上 8 点提醒我吃药」→ `daily_med_reminder`（cron 08:00，屏幕+播报+通知，不依赖相机/云台/云端）；2026-12-25 实板播报已验证（PC 代理 VoxCPM2 与预录兜底）；本地定时调度 `schedule` 到点自动触发（同分钟去重、重启续传）；手机推送通道已实现可选 webhook（`agent/notify.py`：generic / ntfy / Server酱 / 企业微信机器人，`tests/test_notify.py` 9 项 + CLI `notify` 自检；远程失败不阻塞本地记录；本地 HTTP 替身验证；2026-12-26 Server酱真实手机推送已验收（测试通知与药盒红/黄卡告警均 HTTP 200，用户确认收到）） |
| 灯光网关对接（`lamp_gateway`） | ⬜ | 通道待定（米家 / Home Assistant / 红外）；未配时板端报 501，Agent 侧降级为人工确认 |
| 把工具注册进官方 CPM Harness | ⏳ | 官方预装 Agent Runtime 支持扩展工具与 Skill；接口待查《松果 CAM 使用手册》 |
| 端侧模型部署 v1 | ⬜ | 加分项；部署后填 `detect_model`，门控从两路投票升到三路 |
| 场景 1、4 上板跑通 | 🟡 | 初审实板主线改为固定机位找物 + 定时吃药提醒；切换：`XIAOMAN_DEVICE_BACKEND=device XIAOMAN_DEVICE_ENDPOINT=http://<板IP>:8080`；12-27 实板找物（目标：药盒）`board_find_object` v1 跑通：`camera.capture` 3 帧 → `vision.judge` → `screen.show rendered=True bbox=[0,0,0.55,0.55]` → 事件入库；定时提醒与现场实拍待补（分镜见 `docs/initial-review-plan.md`） |
| 端侧事件包 → Agent 的接收端 | ✅ | `agent/ingest.py`（`POST /ingest`）+ `tests/test_ingest.py` 17 项；拉帧地址改写到当前连通 endpoint（`--device-endpoint` 或 `config.device.endpoint`，解决板端 `base_url` 过期/热点切换）；2026-12-25 实板（StubHAL 模拟门控触发）→ PC 接收端真实 HTTP 回路：即时上传 1 次、离线入队 1 次、恢复补传 1 次，真实 `MiniCPM-V-4.7-1B` 复核并落通知（stub 帧判 `alert` 仅验证链路，不验证视觉结论）；告警播报结果在 `ingest.jsonl` 记 `speak_mode`/`speak_muted`（静音不记成已出声）；板上 `upload_url` 已持久指到 `http://10.102.168.100:18090/ingest`（8090 可能被占，18090 空闲；2026-12-25 重启后 `upload_url_configured=true`，板→PC 18090 POST 连通性 200）；2026-12-25 晚真实门控触发落 6 条 `ingest.jsonl`（含 22:07:12 `motion+sound` 告警 urgent、真实 `MiniCPM-V-4.7-1B` 复核与 notify）；发现接收端未设 `XIAOMAN_DEVICE_BACKEND=device` 时告警播报只走模拟后端、记录缺 `speak_mode/speak_muted`，接收端必须带该环境变量启动；加后 `speaker.speak` 实测 `mode=voxcpm2_online`、`muted=false`（板端音量 20） |
| 纠错即学习 + 空间记忆回放 | ✅ | `agent/corrections.py` `agent/replay.py` + `memory.replay` 工具 + CLI `correct`/`replay`；纠错改写事件并留 `corrections` 来源、关联技能校验升版可回滚；回放旧帧红框、位置变化与超 24h 过期提醒；2026-12-25 补：纠正后的实体记入 `stats.entity`，`board_demo` 续用已学最新版并写回自评（纠错后下一轮不回退 v1）；`tests/test_corrections_replay.py` 17 项 + 模拟器场景 6（7 项验收） |
| 板端语音与 PMOD IO | 🟡 | 音频录放通路已实板核对（单 Recorder 约束、Player 播 WAV 正常）；`tts_url`/`asr_url` 端点与 `gpio_pins` 丝印映射待填；未配时 harness 回 501，Agent 侧已按失败降级处理 |
| 12-23 前提交含硬件演示的初审版 | 🟡 | 自设节点，非官方截止；**12-24 改为低硬件初审版**（固定机位实板 + 本地提醒，不接线），目标尽快提交（借用期至 2027-01-04），见 [docs/initial-review-plan.md](initial-review-plan.md) |

## W3 · 12-26 ~ 01-01

| 任务 | 状态 | 备注 |
| --- | --- | --- |
| MiniCPM-V LoRA 训练与评测 | 🟡 | 3090；离线工具链已就绪并单测 33 项（`train/`：标注校验、脱敏去 EXIF、800/300 固定切分、SFT 导出、基线预测、评测报告，命令见 `train/README.md`）；剩人工：本人采集 800+300 张、许可确认、3090 上训练与量化后上板 |
| 手机推送与药盒告警推送 | ✅ | 2026-12-26：Server酱 SendKey 配入本地 `config.json`（gitignore，不入库），`notify` 测试推送 HTTP 200 且用户确认微信「方糖」收到；药盒红/黄卡告警实板推送：红卡拿错 `b743880b`、红卡无法确认 `79087b95`/`c5e34d24`、黄卡未确认服药 `2096303e` 均 HTTP 200；`agent/med.py` `build_alert` + `agent/med_demo.py` `_push_alert`，`tests/test_med.py` 19 项 |
| 模型输出容错与找物边缘复核 | ✅ | 2026-12-26：`_extract_json` 支持括号配平与缺逗号/冒号、串内换行、未闭合字符串等坏 JSON 修复；药盒 OCR 增第 4 块「中下带」裁切（整图 + 4 裁切选优）；找物四角复核改为四角全查并按证据标签命中原问题关键词、结论文本、置信度选最佳候选（避免白杯误命中挡住边缘红瓶）；全量单测 358 项 |
| 模型 API 网络稳定性与倾斜 OCR 兜底 | ✅ | 2026-12-27~28（提交 `4a6462e`、`e0e081b`）：`agent/llm/openai_compat.py` 加 `socket.getaddrinfo` IPv4 优先包装，修复 `api.modelbest.cn` 多 AAAA 不可达时 Python 3.9 `urllib` 串行等 IPv6 约 60s 导致 MAP 签名过期 401 `invalid_device_proof`；`agent/med_demo.py` 增 `_rotated_ocr_candidates`，原角度/裁切全空时旋转 25°/35°/-25° 重试 OCR（临时文件用后清理），实板绿卡旋转 35° 读出「非布司他」；全量单测 358 项与 `test_map_sign` 18 项通过 |
| 实板药盒红卡/绿卡证据归档 | ✅ | 2026-12-27~28（提交 `8345d6b`）：`demo/board-evidence-20261228/` 收录红卡（mismatch + 红卡 + VoxCPM2 + Server酱 `4f17a7c7` HTTP 200）与绿卡（match + 绿卡 + IMU 轻敲 0.16s 确认 + 无推送）的原始帧、完整日志、`events`/`med_logs` 导出、推送记录；含同轮校准与 fail-safe 记录及诚实边界（无手机拍屏照片、药名边缘裁切） |
| 隔天吃药提醒 + 确认拍照留证 | ✅ | 2027-01-01 实板跑通：`every_days: 2` + `anchor` 隔天调度（跨月不连触）、`med.remind_confirm` 提醒卡 → VoxCPM2 在线播报 → 触摸 `已服药` 5.77s → 确认瞬间抓帧 58,236 字节存 `data/med_photos/` → `med_logs.confirm_frame_path`/`events.frame_path` 落库；超时/稍后/拍照失败按 `med_unconfirmed` fail-safe；`agent/med_reminder.py`、`tests/test_med_schedule.py` 7 项，全量 358 项；证据 `demo/board-evidence-20270101/`；正式 `data/skills` 常驻调度待启用 |
| 技能自演化闭环上板验证 | 🟡 | 模拟器已验证升版、回滚、连续失败转人工；`board_demo` 已接自评升版后自动用新版重试一次（`tests/test_board_demo.py` 8 项）；真实实板「首次失败→新版成功」待彩排补录 |
| 异常告警链路（门控→复核→分级推送→语音确认） | 🟡 | 接收端与模拟器已验证（含端侧→Agent 的 HTTP 回路测试）；2026-12-25 已实测分段耗时（板端 `/health` 0.019s、取帧 0.063s、门控 4.62 帧/秒、真实 `MiniCPM-V-4.7-1B` 复核均值 1.128s，`demo/latency-eval-20261225.json`；接收复核 `Ingest.handle` 均值 2.127s、3 次 `normal/info` 并落通知，`demo/latency-eval-20261225-ingest.json`）；同日实板→PC 真实 HTTP 链路（StubHAL 模拟门控触发）跑通上传→拉帧→真实复核→通知，含离线入队与恢复补传；分级推送已支持可选手机 webhook（远程失败降级不阻塞本地通知）；2026-12-25 板端 `upload_url`/`base_url` 持久配置完成、板→PC 18090 连通；2026-12-25 晚真机门控触发、上线补传、真实复核、urgent 告警通知与右键/IMU 轻敲确认均已实板验证；真实手机推送通道 2026-12-26 已验收（Server酱）；语音确认按初审方案已砍；剩余：完整端到端计时待板在线补测 |
| 场景 2 定时执行验证 | ✅ | `agent/scheduler.py` + CLI `schedule`（`--list`/`--now`/`--dry-run`/`--force`/`--watch`/`--interval`/`--max-ticks`）：cron 到点自动执行、每技能每分钟槽最多一次、状态原子落 `data/schedule_state.json` 重启不重复、无到点不建 Runtime、单技能异常不阻塞同分钟其他技能；`tests/test_scheduler.py` 8 项；2026-12-25 临时数据目录端到端：`--now 2026-12-26T08:00` 执行成功 → 同分钟再查跳过 → `--force` 重跑 → `--list` 下次 12-27 08:00 → `--watch --max-ticks 2` 正常退出；模拟器场景内仍按固定时间手动执行 |
| 板端 TTS/ASR 接官方 API | ⬜ | 模型列表已确认 `VoxCPM2` 等；`firmware/hal.py` 目前只带 plain Bearer，设备级 key 需补 P-256 签名（Agent 侧实现可参考 `agent/llm/map_sign.py`，板上可用官方 `map_demos`），若官方另发普通 audio key 则直接填 `tts_api_key`/`asr_api_key` |

## W4 · 01-02 ~ 01-08

| 任务 | 状态 | 备注 |
| --- | --- | --- |
| 集成冻结 | ⬜ | |
| 视频拍摄剪辑（3–4 分钟） | 🟡 | 预演草稿已完成：`docs/assets/initial-review-draft.mp4`（2:37，VoxCPM2 合成旁白 + 9 页画面；实板原帧 / 真实模型返回 / 界面示意逐页标注）；2026-12-27~28 实板红/绿卡证据、2027-01-01 隔天提醒拍照留证证据已归档；B 站上传标题/简介/标签/封面（`docs/assets/video-cover-16x9.png`）已备好（`docs/video-script.md`「B站投稿包」）；剩现场实拍（含手机拍屏）替换草稿第 3–5 段并上传 |
| README、数据卡、模型卡、复现文档定稿 | 🟡 | 骨架已建：`README.md` `docs/data-card.md` `docs/model-card.md`；2027-01-01 已把隔天提醒拍照留证证据、358 项单测与最新文档状态同步进 README / `docs/submission.md` / 本清单；待实拍后把最终视频链接与本人表单信息补进 `docs/submission.md` |
| 确认留板或在借用期内寄回 | ⬜ | 借用期至 2027-01-04；通过初审可留板（12-31 前投初审版，通过即免寄回） |

## W5 · 01-09 ~ 01-15

| 任务 | 状态 | 备注 |
| --- | --- | --- |
| 终版投稿、补充材料、按反馈修订 | ⬜ | 1 月 15 日前提交 |

## 本仓库已知的工程债

1. `MaixHAL` 2026-12-21 首轮实板核对通过：摄像头、屏幕中文（需 `systemctl stop launcher`）、PWM B2/PWM4 与 B3/PWM5、触摸设备、IMU（LSM6DSOW，m/s²）、YOLO11/YOLOv5、音频录放、`harness_server --with-gate`；2026-12-25 补测：主题结果卡（`ok/warn/danger`）与底部大按钮、触摸左半确认 `(126,442)`、空闲超时、VoxCPM2 WAV 播放；2026-12-25 晚补验右键「稍后提醒」与 IMU 轻敲 `acc_delta=0.336g`；仍待现场确认：舵机方向/限位（初审不接）、GPIO 丝印。已修多处上板坑：中文字体、`to_format` 已是灰度就跳过、定时/门控与工具服务单进程共享 HAL、触摸残留（等待 settle 后再读）、VoxCPM2 SSE 聚合与流式 WAV 头修复；12-21 另修：屏幕懒打开（launcher 占用时报可操作错误）、IMU 按 9.80665 归一、音频共用单 Recorder + 手动写 WAV、舵机上电停中位、默认引脚改为 B2/B3。
2. 底盘硬件未装板：`firmware/chassis.py` 与 `MaixHAL._chassis_driver()` 只在假 maix 与模拟器上验证；到货后必须按 `firmware/README.md` 填 `chassis` 配置（方向脚、PWMA/PWMB、`ir_left`/`ir_right`、`pwm_freq`、`max_*`）并先架空车轮做转向与避障实测，确认丝印、TB6612 电机极性、红外 `ir_active_low` 极性和避障距离；未配红外时前进/转向默认拒绝。
3. ~~端侧事件包上传失败时只留在 `spool/events.jsonl`，没有补传/重试~~ 2026-12-25 已解决：失败事件包进入 `spool/pending.jsonl`，主循环按 `upload_retry_s`（默认 5s）FIFO 补传，重启续传且不重复写 spool，并把补传统计写入 `/gate/stats`（`pending_uploads/upload_ok/upload_failed/upload_retried`）；`tests/test_spool_retry.py` 5 项通过；2026-12-25 已同步板端并核对 `/gate/stats` 新字段，并在板端用 StubHAL 模拟触发 + PC 接收端复验了真实断开（POST 超时入队）/恢复（空闲循环补传成功、队列清空）流程。
4. 板端语音/ASR 依赖 `tts_url` / `asr_url` 的 OpenAI 兼容端点，官方模型列表已确认；板上 `firmware/hal.py` 目前是 plain Bearer，用设备绑定 key 需补 P-256 请求签名（Agent 侧 `agent/llm/map_sign.py` 已验证可用）；初审播报已改走 PC 代理 VoxCPM2 → `speaker/play_wav`（实板验证），板端原生签名端点留到后续；触摸左键/右键/超时与 IMU 轻敲均已实板实测；端侧 YOLO 门限 0.55 已实板验证（真实触发出现 `reasons: ['model']`）。
5. 真实模型的证据区域不做像素校验（`verified: None`），只有模拟器的替身会逐帧比对；上板后如需强校验要另做。
6. 记忆检索用本地字符 n-gram 嵌入，够排先后但不是语义模型；换 bge-small 只需实现 `Embedder`。
7. ~~采集规范已定（`train/README.md`），脱敏/标注/训练/评测脚本还没写~~ 2026-12-25 已解决离线工具链部分：`train/dataset.py`（校验/统计/分层切分/SFT 导出）、`train/sanitize.py`（`redact` 框马赛克/模糊、可选 OpenCV 人脸、去 EXIF、拒绝覆盖原图）、`train/predict.py`（视觉模型逐张预测、归一化 xywh→像素 xyxy、`inconclusive` 不算异常、单张失败记 `error`、`--resume` 续跑）、`train/evaluate.py`（recall/FPR/证据框 IoU、按 kind 拆解、失败样例、`--strict`），CLI 入口齐全，单测 33 项；仍待人工：真实数据采集、许可边界确认、3090 上实际 LoRA 训练与量化上板（官方 API 免部署后这些是加分项）。
8. `lamp.set` 的板端实现依赖灯光网关选型，通道未定前只能在模拟器与假设备上验证。
9. Agent 设备签名依赖本机 `openssl` 命令行与准确的系统时间（签名 60s 有效、允许 10s 未来偏差）；`MiniCPM-OCR-1.0` 实测返回 Markdown 标题/纯文本键值行而非 JSON，`agent/cloud.py` 已兼容键值行与药名标题兜底；`MiniCPM-OCR-Jev` 对合成测试卡返回 400 content_policy_violation，换用前需复核。
