# 架构

一句话：**端侧先看，云端再想，技能越用越熟。** 端侧只判「这一帧值不值得看」，需要解释的判断必须带证据，失败必须降级为人工确认。

```
[端侧 firmware/]                     [Agent agent/]                     [模型]
 摄像头 → 门控(gating.py)            Planner(plan→act→observe)          MiniCPM5-15B  规划/工具调用
   触发才取帧 → 事件包                ├─ 工具白名单 registry             MiniCPM-V     场景理解/复核
 云台(ptz.py) ← PWM                   ├─ 技能库 skills（版本化）          MiniCPM-OCR   票据字段
 harness_server.py ←── HTTP ─────────┤  事件记忆库 memory（时间+向量+实体）
   /tool/*  /frames/*                 ├─ 事件接收 ingest（POST /ingest）
 事件包 ──── POST /ingest ────────────┴─ 自评 review → 补丁 → 升版/回滚
```

## 分层与目录

| 目录 | 职责 | 关键文件 |
| --- | --- | --- |
| `firmware/` | 端侧：门控、云台、硬件抽象、工具服务 | `gating.py` `ptz.py` `hal.py` `harness_server.py` `main.py` |
| `agent/` | 大脑：规划、工具、技能、记忆、自评、问答、事件接收 | `planner.py` `tools/` `skills.py` `memory.py` `review.py` `qa.py` `teach.py` `ingest.py` `cli.py` |
| `sim/` | 模拟器：合成帧 + 带像素校验的云端替身，五个场景端到端 | `world.py` `camera.py` `backends.py` `run_scenarios.py` |
| `skills/` | 技能模板（YAML，运行时转 JSON 版本化存储） | `night_check.yaml` `leave_patrol.yaml` |
| `tests/` | 单测 + 板端契约测试 + 事件接收测试 | `test_core.py` `test_agent_loop.py` `test_device_contract.py` `test_ingest.py` |

## 工具层：唯一的安全边界

`agent/tools/registry.py` 是白名单，不是提示词约定：

- 只有注册过的工具能被调用，模型编造的工具名直接记为失败步骤（`工具 'lock.open' 不在白名单内`）。
- 参数按 JSON Schema 子集校验：类型、必填、枚举、范围、数组长度、`additionalProperties: false`。
- 动作有五类：**看**（`camera.capture` / `vision.judge` / `ocr.extract`）、**转**（`ptz.goto` / `ptz.move`）、**说**（`speaker.speak` / `notify.push`）、**显示与听**（`screen.show` / `mic.listen` / `gpio.write`）、**灯**（`lamp.set`）。前四类只感知不改变环境。

灯光放行是 2026-12-14 的决定（官方创作方向①要求「联动灯、空调等已有设备」），但收了三道锁：参数只接受预设灯位与 `on/off/blink`（无亮度、无颜色，`additionalProperties: false`）；除关灯外必须挂 `when` 条件，`validate_skill` 拦下无条件开灯的技能；板端未配 `lamp_gateway` 时 `MaixHAL.lamp_set` 抛 `HALNotReady`，映射成 501，由 Agent 侧按失败降级处理。开锁、关阀这类动作根本不注册。

`ToolContext` 在一次运行里携带身体后端、云端后端、配置、已取帧与当前机位，所以 `vision.judge` 默认用最近一次拍摄、`camera.capture` 带 `preset` 时内部先转云台（省一次工具往返）。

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

## 事件记忆库

`agent/memory.py`：SQLite 三张表（`events` / `entities` / `embeddings`）。

- 检索顺序：时间解析（今天/昨天/最近 N 天/上周/本周/N月N日/时段）→ 语义 Top-K → 时间衰减 + 房间过滤重排。
- 嵌入用本地确定性字符 n-gram（`HashEmbedder`，384 维、L2 归一），不依赖外部服务；换 bge-small 只需实现 `Embedder`。
- 事件带关键帧路径与证据 bbox；OCR 文本入库前脱敏（手机、姓名、地址）。
- 隐私：按房间删、按时间段删、清空，级联清理实体与向量。

`agent/qa.py` 的回溯问答：先按实体命中「最后一次检出」，否则走语义检索；**没有时间词也没有实体命中时要求问句真的提到记录内容**，否则回答「没有找到相关记录」，避免把无关记录端上来。回答必须附证据卡。

## 端侧：门控与身体

- `firmware/gating.py`：帧差、端侧模型置信度、声音/IMU 三路投票，`min_votes=2` 或综合得分 ≥ 阈值才允许触发，还要连续命中 2 帧、避开冷却；连续误报自动上调阈值，复核确认后回落。文件刻意只用 MicroPython 兼容语法，板上与模拟器、测试共用同一份实现。
- `firmware/ptz.py`：软限位、50Hz 脉宽（500–2500µs）、梯形速度规划；`apply()` 需要的 PWM 写入由 HAL 提供。
- `firmware/hal.py`：硬件抽象层。`StubHAL` 用于 PC 联调；`MaixHAL` 按 MaixPy v4 文档写，**未在板上验证**。
- `firmware/harness_server.py`：把 HAL 暴露成 `POST /tool/*` 与 `GET /frames/*`，与 `agent/tools/backends.py` 的 `DeviceBackend._ROUTES` 一一对应；Bearer token 鉴权；`HALNotReady` 映射为 501。

`DeviceBackend` 拿到帧 URL 后会下载到本地 `data/frames/`，视觉模型只认本地文件。

## 事件接收：端侧 → Agent

`firmware/main.py` 触发后把事件包（时间、机位、门控得分与命中原因、帧 URL）写进 `spool/events.jsonl`，配了 `upload_url` 再 POST 一份。Agent 侧由 `agent/ingest.py` 接：

- `POST /ingest`：入站 Bearer token 校验（`ingest.token`），请求体上限 512KB、最多 5 帧，包结构不合法回 400。
- 拉帧用**板端** token（`device.token`），与入站 token 互不相干；本地路径必须落在数据目录内，远程帧下载后落到 `data/frames/`。
- 复核走同一套工具注册表（`vision.judge`），所以白名单、参数校验、通知落盘与规划闭环完全一致。
- 分级：异常 → `urgent` 推送并播报；看不清 → `human_confirm`；无异常 → `info`。取不到帧或云端不可用时**不给结论**，直接降级为人工确认。
- 每次接收追加一行到 `data/ingest.jsonl`（门控得分、帧 id、结论、通知 id、事件 id），复盘时能对上端侧触发与云端结论。

单线程顺序处理（`HTTPServer`），事件库与技能库不需要并发保护。

## 后端可插拔

| 位置 | 离线替身 | 真实实现 |
| --- | --- | --- |
| 大脑 | `ScriptedClient`（按脚本吐工具调用，`offline=True`） | `OpenAICompatClient`（urllib + 退避重试 + 视觉 data URL） |
| 身体 | `SimBackend`（合成帧、故障注入） | `DeviceBackend`（HTTP → harness） |
| 云端理解 | `SimCloud`（读世界状态 + 逐帧像素校验证据） | `LLMCloud`（JSON 契约提示词；真实模型证据标 `verified: None`） |

`SimCloud` 不是把答案写死：证据区域要拿回合成帧上做颜色比对，被遮挡就如实给低置信度与 `inconclusive`。

## 配置

优先级：显式 `--config` 文件 > `XIAOMAN_*` 环境变量 > 内置默认值。模板见 `config.example.json`；`config.json` 含 API key，不入库。
