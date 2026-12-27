# 架构

一句话：**端侧先看，云端再想，技能越用越熟。** 端侧只判「这一帧值不值得看」，需要解释的判断必须带证据，失败必须降级为人工确认。

```
[端侧 firmware/]                     [Agent agent/]                     [模型]
 摄像头 → 门控(gating.py)            Planner(plan→act→observe)          MiniCPM5-15B  规划/工具调用
   触发才取帧 → 事件包                ├─ 工具白名单 registry             MiniCPM-V     场景理解/复核
 云台(ptz.py) ← PWM                   ├─ 技能库 skills（版本化）          MiniCPM-OCR   票据字段
 底盘(chassis.py) ← TB6612+PWM        ├─ 事件记忆库 memory（时间+向量+实体）
 harness_server.py ←── HTTP ─────────┤  事件记忆库 memory（时间+向量+实体）
   /tool/*  /frames/*                 ├─ 事件接收 ingest（POST /ingest）· 纠错 / 回放
 事件包 ──── POST /ingest ────────────┴─ 自评 review → 补丁 → 升版/回滚
```

## 分层与目录

| 目录 | 职责 | 关键文件 |
| --- | --- | --- |
| `firmware/` | 端侧：门控、云台、底盘、硬件抽象、工具服务 | `gating.py` `ptz.py` `chassis.py` `hal.py` `harness_server.py` `main.py` |
| `agent/` | 大脑：规划、工具、技能、记忆、纠错、回放、自评、问答、事件接收 | `planner.py` `tools/` `skills.py` `memory.py` `corrections.py` `replay.py` `review.py` `qa.py` `teach.py` `ingest.py` `cli.py` `scheduler.py` `notify.py` |
| `sim/` | 模拟器：合成帧 + 带像素校验的云端替身，八个场景端到端 | `world.py` `camera.py` `backends.py` `run_scenarios.py` |
| `skills/` | 技能模板（YAML，运行时转 JSON 版本化存储） | `night_check.yaml` `find_charger.yaml` |
| `tests/` | 单测 + 板端契约测试 + 事件接收 + 纠错回放 + 底盘测试 + 数据集工具链 | `test_core.py` `test_agent_loop.py` `test_device_contract.py` `test_ingest.py` `test_corrections_replay.py` `test_chassis.py` `test_maix_hal.py` `test_scheduler.py` `test_notify.py` `test_train_dataset.py` `test_train_eval.py` |
| `train/` | 自建数据集工具链与规范（加分项）：标注校验/统计/分层切分/SFT 导出、脱敏去 EXIF、基线预测、评测报告 | `dataset.py` `sanitize.py` `predict.py` `evaluate.py` `README.md` |

## 工具层：唯一的安全边界

`agent/tools/registry.py` 是白名单，不是提示词约定：

- 只有注册过的工具能被调用，模型编造的工具名直接记为失败步骤（`工具 'lock.open' 不在白名单内`）。
- 参数按 JSON Schema 子集校验：类型、必填、枚举、范围、数组长度、`additionalProperties: false`。
- 动作有六类：**看**（`camera.capture` / `vision.judge` / `ocr.extract`）、**转**（`ptz.goto` / `ptz.move`）、**走**（`chassis.move`）、**说**（`speaker.speak` / `notify.push`）、**显示与听**（`screen.show` / `mic.listen` / `gpio.write`）、**灯**（`lamp.set`）；另有只读的 `memory.replay` 回放旧帧与红框，不写入新事件。看、转、说、显示与听只感知或表达；走和灯会改变物理环境，各有硬约束。

底盘放行的安全锁（2026-12-22）：`chassis.move` 只接受 `forward/backward/left/right/stop`，速度上限 0.6、单次最多 2 秒、倒车最多 1 秒；前进与转向在动作开始前和每 0.05 秒轮询双侧红外，遇障立即断电停车且不重复触发；`finally` 保证任何异常下方向脚与 PWM 占空比归零；板端 `chassis` 或红外引脚没配时 `HALNotReady`（501），前进/转向默认拒绝执行，除非显式设 `allow_no_obstacle_sensor`。开锁、关阀这类动作根本不注册。

灯光放行是 2026-12-14 的决定（官方创作方向①要求「联动灯、空调等已有设备」），但收了三道锁：参数只接受预设灯位与 `on/off/blink`（无亮度、无颜色，`additionalProperties: false`）；除关灯外必须挂 `when` 条件，`validate_skill` 拦下无条件开灯的技能；板端未配 `lamp_gateway` 时 `MaixHAL.lamp_set` 抛 `HALNotReady`，映射成 501，由 Agent 侧按失败降级处理。开锁、关阀这类动作根本不注册。

`ToolContext` 在一次运行里携带身体后端、云端后端、配置、事件记忆库、已取帧与当前机位，所以 `vision.judge` 默认用最近一次拍摄、`camera.capture` 带 `preset` 时内部先转云台（省一次工具往返）。

## 规划闭环

`agent/planner.py` 两条路径，共用同一套约束：

- `run()`：模型逐步选工具（一次性任务、语音指令、异常复核）。
- `run_skill()`：按固化技能逐步执行（定时任务），可复现。

约束（`agent/config.py` 的 `SafetyConfig`）：

| 约束 | 默认值 | 行为 |
| --- | --- | --- |
| 单任务步数上限 | 8 | 动作用尽后模型还要工具 → `partial` + 记原因；只差一句收尾不算超限 |
| 单步重试 | 2 | 参数/工具不合法不重试（重试没意义），设备/网络类失败才重试 |
| 静默时段 | 23:00-07:00 | 非 urgent 播报被拦下，返回 `spoken=false, reason=quiet_hours` |
| 每日云端调用上限 | 200 | 超限直接降级为仅本地告警 |
| 失败处理 | — | 播报进度 + 推送 `human_confirm` + 记录原因，不允许静默失败 |

模板变量在两条路径都会渲染：`{{result}}`（所有判断结论）、`{{room}}`、`{{preset}}`、`{{time}}`、`{{frame0..2}}`。

## 技能库：教一次，越用越熟

`agent/teach.py` 把一句话解析成结构化技能（触发 / 前置检查 / 步骤 / 成功判据 / 降级），先复述给用户确认，再入库：

- 触发解析：定时（cron）、事件、语音、手动；时间词支持「每晚 10 点」「早上 7 点半」「22:30」「每周一 9 点」。
- 静态校验（`validate_skill`）：工具存在、参数合法、步数不超限、`when` 条件完整、fallback 动作已知、**定时触发落在静默时段且含非 urgent 播报**直接拦下。
- 存储：`data/skills/<id>/v<N>.json` + `latest.json` 指针，旧版保留，`rollback` / `export` / `import_file` 齐全。

`agent/review.py` 每次执行后自评：

1. `evaluate`：按检查项的**最终**一次判断算，缺证据、置信度低、判断不确定都记问题。
2. `propose_patch`：低置信 → 关键帧 burst +2 并加一步「重拍 + 复判」（复判沿用原检查项所在机位）；云台失败 → 补 `ptz_ready` 前置检查并加 `fixed_preset` 降级；缺证据 → 强制 `evidence: true` 并加 `notify_human`。
3. 补丁通过校验后版本号 +1；**连续两次失败**则标记 `needs_human_confirm`，不再自动改。

`agent/board_demo.py` 把一次实板找物彩排串成：执行 → 自评写入/升版 → 若未达成功且已升版，自动加载新版技能重试（默认最多 1 次，`--max-retries 0` 关闭；连续两次失败标记 `needs_human_confirm` 后停止）。每次尝试都保留运行日志与事件实体，命令结束按最终执行与自评是否都为 `success` 返回退出码；`tests/test_board_demo.py` 8 项覆盖升版重试、重试上限、失败停止与 CLI 输出。

`agent/scheduler.py` 是本地定时调度：发现 `trigger.type=schedule` 且 cron 合法的技能，按分钟槽（`YYYY-MM-DDTHH:MM`）判断是否到点；每个技能每个槽最多执行一次（`--force` 可忽略记录重跑），已触发状态原子写入 `data/schedule_state.json`，重启不重复触发。无到点技能时不创建 `Runtime`；同一分钟内多个技能各自执行，单个异常只记在该技能条目里并照样占槽，不影响其他技能。`tick()` 单次检查，`watch()` 常驻轮询并容忍单轮异常；CLI 为 `python -m agent.cli schedule`（`--list` / `--now` / `--dry-run` / `--force` / `--watch` / `--interval` / `--max-ticks` / `--state`）。`tests/test_scheduler.py` 8 项。

`agent/notify.py` 是可选手机推送通道：`notify.push` 始终向 `data/notifications.jsonl` 追加记录；配置 `notify.webhook_url` 时按 `notify.webhook_format`（`generic` / `ntfy` / `serverchan` / `wecom`）POST 远程通知，`notify.webhook_token` 用于 Bearer 鉴权。远程超时、连接失败、HTTP 非 2xx 或厂商返回码非 0 只记入返回值的 `remote` 与本地记录的 `remote` 字段（错误信息脱敏，不回显 URL/key），工具仍返回 `pushed: true` 且不抛错，避免重试导致本地重复通知。CLI 为 `python -m agent.cli notify --title ... --body ...`（远程配置且失败时退出码 1）。`tests/test_notify.py` 9 项（四格式 + 失败降级 + 配置/环境变量 + CLI）。

`train/` 是自建数据集工具链（加分项，当前无真实数据与权重）：`train/dataset.py` 校验标注 JSONL（字段白名单、`images/<preset>/<file>` 相对路径、`abnormal` 与 `kind` 一致性、像素 xyxy 框、重复 file，可选 `--check-images` 查图与边界）、统计机位/类别、按 `(preset, kind)` 分层确定性切分 800/300（每组至少 1 张进测试）、导出 `{image, prompt, answer}` SFT 中间格式（证据框转归一化 xywh）；`train/sanitize.py` 按 `redact` 框马赛克或模糊、可选 OpenCV Haar `--auto-face`、统一重建像素去 EXIF、拒绝覆盖原图；`train/predict.py` 逐张调用 `LLMCloud.vision_judge(evidence=True)`，把归一化 xywh 转像素 xyxy，`inconclusive=true` 不计异常，单张失败记 `error` 不中断，`--resume` 按 `file` 续跑，`--dry-run` 只校验标注与图片；`train/evaluate.py` 校验预测覆盖测试集且无多余文件，计算 recall（≥0.90）、FPR（≤0.10）、GT 带框异常样本的证据框最大 IoU 均值（≥0.50，缺分母判未达标），输出按 kind 拆解、混淆计数、失败样例表与 Markdown/JSON 报告，`--strict` 未达标返回 1。`tests/test_train_dataset.py` 15 项 + `tests/test_train_eval.py` 18 项。

### 纠错即学习

`agent/corrections.py` 把用户的一句纠正（「不是手表充电器，是剃须刀，在茶几上」「位置不对，在茶几上」）落成可追溯修改：

- 解析纠正后的实体与房间（支持「是 B 不是 A」「不对，那是我的 X」「应该叫 X」等口语），改写命中的事件并同步实体索引、向量与摘要；之后 `qa.py` 问答直接命中新标签/新房间。
- 每次改写写入 `corrections` 表：事件编号、字段、原值、新值、用户原话、时间、关联技能编号；按房间删除记忆时随外键级联清理。
- 若该事件来自某个技能，替换技能描述与步骤参数里的旧标签、把拍摄机位改到新房间，经 `validate_skill` 校验后版本 +1，保留 diff 与 `stats.corrections`，并把纠正后的实体记入 `stats.entity`；旧版仍可 `rollback`。`board_demo` 等实板脚本会续用最新版技能，纠错后下一轮不回退旧目标。
- 最近 5 条纠正会注入规划器系统提示的 `【用户纠正】` 段，后续任务不会重犯同类误认。

## 事件记忆库

`agent/memory.py`：SQLite 四张表（`events` / `entities` / `embeddings` / `corrections`）。

- 检索顺序：时间解析（今天/昨天/最近 N 天/上周/本周/N月N日/时段）→ 语义 Top-K → 时间衰减 + 房间过滤重排。
- 嵌入用本地确定性字符 n-gram（`HashEmbedder`，384 维、L2 归一），不依赖外部服务；换 bge-small 只需实现 `Embedder`。
- 事件带关键帧路径与证据 bbox；OCR 文本入库前脱敏（手机、姓名、地址）。
- 隐私：按房间删、按时间段删、清空，级联清理实体、向量与纠正记录。

`agent/qa.py` 的回溯问答：先按实体命中「最后一次检出」，否则走语义检索；**没有时间词也没有实体命中时要求问句真的提到记录内容**，否则回答「没有找到相关记录」，避免把无关记录端上来。回答必须附证据卡。

### 空间记忆回放

`agent/replay.py` 与 `memory.replay` 工具把「只查文字」升级为「回放旧画面」：

- 按实体名或事件编号取最后一次记录，返回旧帧路径（及是否存在）、原证据 bbox、房间与年龄；超过 24 小时标 `stale`，实体位置有变化时标 `moved` 并附最近 5 次历史位置。
- `memory.replay` 只读：把归档旧帧与原红框重新显示到屏幕（「回放：实体名」结果卡），不新增事件记录。
- 问答结果附带同一份回放载荷；旧记录（>24h）会在回答末尾提醒「可能已被移动，可回放旧帧或重新拍照确认」。

## 端侧：门控与身体

- `firmware/gating.py`：帧差、端侧模型置信度、声音/IMU 三路投票，`min_votes=2` 或综合得分 ≥ 阈值才允许触发，还要连续命中 2 帧、避开冷却；连续误报自动上调阈值，复核确认后回落。文件刻意只用 MicroPython 兼容语法，板上与模拟器、测试共用同一份实现。
- `firmware/ptz.py`：软限位、50Hz 脉宽（500–2500µs）、梯形速度规划；`apply()` 需要的 PWM 写入由 HAL 提供。
- `firmware/chassis.py`：TB6612FNG 差速底盘驱动，方向/速度/时长硬限幅，红外避障轮询，任何退出路径都断电停车；`firmware/hal.py` 的 `MaixHAL._chassis_driver()` 负责按 `config.json` 的 `chassis` 段懒初始化 GPIO/PWM/红外，并在 PWM 通道与云台舵机冲突时报错。
- `firmware/hal.py`：硬件抽象层。`StubHAL` 用于 PC 联调；`MaixHAL` 按 MaixPy v4 文档写，2026-12-21 首轮实板核对通过（摄像头、屏幕、PWM、音频通路、IMU、预装 YOLO），云台舵机与底盘电机尚未装板实测。
- `firmware/harness_server.py`：把 HAL 暴露成 `POST /tool/*`（含 `/tool/chassis/move`）与 `GET /frames/*`，与 `agent/tools/backends.py` 的 `DeviceBackend._ROUTES` 一一对应；Bearer token 鉴权；`HALNotReady` 映射为 501。`--with-gate` 启动同进程门控循环后，`GET /gate/stats` 返回诚实计数：`frames_checked` / `passed` / `blocked` / `triggered` / `uploads`（触发事件包数，不等同上传帧数）/ `route_hits` / `last` / `upload_url_configured` / `running` / `elapsed_s`；未启动门控时 `enabled=false` 且计数为 0。

- `agent/gate_eval.py`：采样 `GET /gate/stats` 前后快照，输出窗口内的检查帧数、`passed`/`blocked`、触发事件包、分路命中、`frames_per_event`、`frame_saving_rate` 与 `full_cloud_calls`；口径明确为「每检查一帧一次视觉调用 vs 触发事件包数（可能打包多帧）」，`upload_url` 未配置时提示事件包只写板端 spool。
- `agent/latency_eval.py`：实测 `/health`、`camera.capture`（含下载到 PC）、端侧门控窗口检查速率、真实 `vision.judge`（加 `--vision`）各段墙钟耗时，落盘原始样本与均值/区间；门控未启动记录为跳过原因不阻断其他段；加 `--ingest` 把已取到的帧复制到临时数据目录，构造事件包调用真实 `Ingest.handle`（包校验→帧落盘→真实复核→`notify.push`→`ingest.jsonl`），读回最后一条记录并测墙钟耗时，结束后清理临时目录、不污染主 `data_dir`、不发 HTTP；额外给出「取帧+视觉复核」「取帧+事件包接收复核」合计并明确不含规划/屏幕/播报（及 `--ingest` 的板端 HTTP 上传），不等同完整告警端到端延迟；`tests/test_latency_eval.py` 15 项。
`DeviceBackend` 拿到帧 URL 后会下载到本地 `data/frames/`，视觉模型只认本地文件。

## 事件接收：端侧 → Agent

`firmware/main.py` 触发后把事件包（时间、机位、门控得分与命中原因、帧 URL）写进 `spool/events.jsonl`，配了 `upload_url` 再 POST 一份。POST 失败的事件包进入 `spool/pending.jsonl` 待传队列，主循环每 `upload_retry_s`（默认 5 秒）按 FIFO 补传；有积压时新事件包排在队尾，不越过旧包；队列原子重写（`.tmp` + `os.replace`），清空即删除文件，坏行跳过；重启后从 `pending.jsonl` 继续补传且不重复写 `spool/events.jsonl`。`/gate/stats` 同步输出 `pending_uploads`、`upload_ok`、`upload_failed`、`upload_retried`。Agent 侧由 `agent/ingest.py` 接：

- `POST /ingest`：入站 Bearer token 校验（`ingest.token`），请求体上限 512KB、最多 5 帧，包结构不合法回 400。
- 拉帧用**板端** token（`device.token`），与入站 token 互不相干；远程帧地址会改写到当前连通的板端 endpoint（`--device-endpoint` 或 `config.device.endpoint`，保留路径与查询串），USB/热点切换或板端 `base_url` 过期时仍可下载；本地路径必须落在数据目录内，远程帧下载后落到 `data/frames/`。
- 复核走同一套工具注册表（`vision.judge`），所以白名单、参数校验、通知落盘与规划闭环完全一致。
- 分级：异常 → `urgent` 推送并播报；看不清 → `human_confirm`；无异常 → `info`。取不到帧或云端不可用时**不给结论**，直接降级为人工确认。
- 每次接收追加一行到 `data/ingest.jsonl`（门控得分、帧 id、结论、通知 id、事件 id）；告警时的播报结果记录 `speak_mode`/`speak_muted`（板端 `audio_volume=0` 时 `speak_muted: true`，不把静音记成已出声），失败记 `speak_error`；复盘时能对上端侧触发与云端结论。

单线程顺序处理（`HTTPServer`），事件库与技能库不需要并发保护。

## 药盒防误服与批量评测

- `agent/med.py`：OCR 字段归一、药名/剂量比对与 fail-safe 判定（药名缺失、过短或剂量未命中 → `uncertain`），并生成结果卡与播报话术。
- `agent/med_demo.py`：实板闭环编排——取帧 → `MiniCPM-OCR-1.0` → 规则核验 → 板端红/绿主题卡 + VoxCPM2 播报 → 触摸/IMU/超时确认 → SQLite `med_logs`/`events`（字段脱敏）。2026-12-26 起 `build_alert` 把红卡（拿错/无法确认）映射为 `urgent`、黄卡（核对通过但未确认服药）映射为 `warn`，经 `notify.push` 同步落本地 jsonl 与远程通道（Server酱实板验证），绿卡确认不推送。药盒 OCR 为整图 + 4 块裁切（中间/中下/中带/中下带）全问选优；`_extract_json` 括号配平并修复常见坏 JSON。
- `agent/med_eval.py`：读评测清单 JSON（`cases` 支持 `repeat` 展开），逐次调用 OCR 与同一套规则核验，输出 `summary`（`total/ok/failed/accuracy/ocr_errors/mean_latency_s/by_expect_verdict/by_condition/by_box`）及逐次 `results`；`correct = verdict == expect_verdict and not ocr_error`，OCR 异常不冒充正确，识别字段经 `redact_fields` 脱敏后落盘。

## 后端可插拔

| 位置 | 离线替身 | 真实实现 |
| --- | --- | --- |
| 大脑 | `ScriptedClient`（按脚本吐工具调用，`offline=True`） | `OpenAICompatClient`（urllib + 退避重试 + 视觉 data URL） |
| 身体 | `SimBackend`（合成帧、故障注入） | `DeviceBackend`（HTTP → harness） |
| 云端理解 | `SimCloud`（读世界状态 + 逐帧像素校验证据） | `LLMCloud`（JSON 契约提示词；真实模型证据标 `verified: None`；无有效框时四角都放大复核，按目标关键词与置信度选最佳并映射回原图；药盒 OCR 整图 + 4 裁切选优；坏 JSON 自动修复） |

`SimCloud` 不是把答案写死：证据区域要拿回合成帧上做颜色比对，被遮挡就如实给低置信度与 `inconclusive`。

## 配置

优先级：显式 `--config` 文件 > `XIAOMAN_*` 环境变量 > 内置默认值。模板见 `config.example.json`；`config.json` 含 API key，不入库。`notify` 段字段：`webhook_url`（空 = 仅本地）、`webhook_format`（`generic|ntfy|serverchan|wecom`）、`webhook_token`、`timeout`（秒）；环境变量 `XIAOMAN_NOTIFY_WEBHOOK_URL` / `XIAOMAN_NOTIFY_WEBHOOK_FORMAT` / `XIAOMAN_NOTIFY_WEBHOOK_TOKEN` / `XIAOMAN_NOTIFY_TIMEOUT`。
