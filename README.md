# 小满 · 会成长的具身家庭 OS（HomeOS）

OpenBMB「MiniCPM 火种计划 S2」智能硬件赛道参赛项目（[赛道规则](https://openbmb.cn/docs/community/minicpm-spark-program-hardware) · [松果 CAM 产品说明](https://openbmb.cn/docs/hardware/pineacam/introduction)）。把一块松果 CAM 和一个百元二自由度云台，变成能教、能记、能自己动手的家庭具身智能体：**端侧先看，云端再想，技能越用越熟。**

**当前状态（2026-12-21）**：开发板 **2026-12-21 已到货**（签收次日起 14 个自然日，借用期至 2027-01-04；通过初审即可免费留板），已完成第一轮上板自检（清单与实测记录见 [firmware/README.md](firmware/README.md)）：USB 网口 SSH 可连，`harness_server --with-gate` 在板上跑通，摄像头/屏幕中文/PWM 通道/触摸设备/IMU/预装 YOLO/音频通路已实测；镜头保护膜、舵机方向与限位待现场确认，板子已通过 PC 热点连上外网（`/boot/wifi.*` 持久化）。**MAP 设备绑定已完成**，Agent 侧已接设备级 P-256 请求签名并实测官方模型列表、对话、工具调用、视觉复核与 OCR 脱敏（`MiniCPM5-15B-A2.5B` / `MiniCPM-V-4.7-1B` / `MiniCPM-OCR-1.0`）；板端语音端点与灯光网关还没填。不依赖开发板、不依赖 API key 就能跑通五个演示场景（验收 33/33）和 134 项单测。投稿要交什么见 [docs/submission.md](docs/submission.md)，进度见 [docs/tasks.md](docs/tasks.md)。

## 快速开始

环境：Python 3.9+（开发用 3.9.7）。Agent 本体只用标准库，Pillow 供模拟器渲染，PyYAML 供技能模板。

```bash
pip install -r requirements.txt
python -m agent.cli doctor              # 环境与配置自检
python -m sim.run_scenarios             # 五个场景端到端，验收 33 / 33
python -m unittest discover -s tests    # 134 项单测
```

`sim.run_scenarios` 会重置 `data/` 与 `demo/frames/`，并写出 `demo/report-<时间戳>.md`。

### 命令行走一遍

用 `XIAOMAN_DATA_DIR` 把试玩数据和演示数据隔开（Git Bash 写法；cmd 用 `set`，PowerShell 用 `$env:`）：

```bash
export XIAOMAN_DATA_DIR="$PWD/.tmp/cli"

python -m agent.cli teach "以后每晚 10 点检查门窗和燃气" --confirm --no-llm
python -m agent.cli teach "每天早上 8 点检查厨房燃气，有异常就闪吸顶灯" --confirm --no-llm
python -m agent.cli skills
python -m agent.cli run night_check --now 2026-12-13T22:00:00
python -m agent.cli run daily_check_gas --now 2026-12-14T08:00:00   # 燃气正常时灯不动
python -m agent.cli events --limit 5
python -m agent.cli runs
python -m agent.cli ask "我护照放哪了"        # 空库会如实答「没有找到相关记录。」
python -m agent.cli rollback night_check 1
python -m agent.cli export night_check .tmp/cli/night_check.json
```

不加 `--confirm` 时 `teach` 只复述技能、不入库；`run` 之后会自动自评，需要时升版并保留旧版。灯是唯一能改变环境的动作，`lamp.set` 除关灯外必须挂 `when` 条件，静态校验会拦下无条件开灯的技能。

### 端侧联调（假设备）

```bash
python -m firmware.main --stub --seconds 5          # 门控循环，触发才取帧写事件包
python -m firmware.harness_server --stub --port 8080 --with-gate # 工具服务 + 门控同进程（板上推荐，别另起 main.py）
XIAOMAN_DEVICE_BACKEND=device XIAOMAN_DEVICE_ENDPOINT=http://127.0.0.1:8080 python -m agent.cli doctor
python -m agent.cli ingest --port 8090               # 端侧事件包接收端（POST /ingest）
```

设备后端下云端理解为空（除非配了真实模型端点），`vision.judge` 会失败并按降级处理——这是有意的，不拿假结果冒充。事件接收端也一样：取不到帧或云端不可用时不给结论，直接推人工确认。

## 五个场景

| 场景 | 输入 | 系统行为 | 可查证据 |
| --- | --- | --- | --- |
| 出门巡检 | 「我出门了，帮我看一圈」 | 云台转门口→茶几→厨房，拍关键帧、判断、OCR、播报 | 事件库 3 条含关键帧与证据区域；OCR 已脱敏 |
| 教一次技能 | 「以后每晚 10 点检查门窗和燃气」 | 固化成 cron 技能 → 首次执行被遮挡 → 自评升版 → 次日成功 | 技能 v1/v2、diff、两次执行日志 |
| 异常告警 | 端侧门控事件 | 门控触发上传 → 复核给已校验证据 → urgent 推送 → 语音确认 | 门控得分与命中原因、证据区域、通知记录 |
| 语音回溯 | 「我护照放哪了」 | 实体命中最后一次检出 → 附证据卡回答 → 转向拍照确认 | 回答含时间、房间、置信度 |
| 联动灯光 | 「每天早上 8 点检查厨房燃气，有异常就闪吸顶灯」 | 闪灯固化成带 `when` 的条件动作 → 正常不动灯 → 异常闪灯并推送 → 网关离线降级为人工确认 | 技能步骤与 `when`、灯动作记录、通知级别 |

逐项验收标准见 [docs/scenarios.md](docs/scenarios.md)。

## 目录

```
agent/      大脑：规划闭环、工具白名单、技能库、事件记忆、自评、问答、事件接收端、CLI
sim/        模拟器：合成帧 + 带像素校验的云端替身 + 五个场景
firmware/   端侧：门控、云台、硬件抽象层、工具服务、主循环（见 firmware/README.md）
skills/     技能模板（YAML）
memory/     事件记忆库说明（实现在 agent/memory.py，数据在 data/）
train/      采集与标注规范（见 README）、微调 / 量化 / 评测（加分项，待采数据）
docs/       架构、场景、任务、待确认事项、数据卡、模型卡、原始计划书
tests/      单测与板端契约测试
demo/       演示报告与关键帧
```

## 接真实模型

两条路，任选其一。

**官方 MAP（设备绑定 key，推荐）**：板端绑定成功后，把板上的 `/root/.config/modelbest/binding.json` 与 `device_p256.pem` 拷到本机私有目录（例如 `.tmp/modelbest/`；`.tmp/` 与 `config.json` 都在 `.gitignore`，**不要入库**）。复制 `config.example.json` 为 `config.json`，把 `llm.map_state_dir` 指向该目录：

```json
"llm": {
  "backend": "openai_compat",
  "base_url": "https://api.modelbest.cn/v1",
  "model": "MiniCPM5-15B-A2.5B",
  "vision_model": "MiniCPM-V-4.7-1B",
  "ocr_model": "MiniCPM-OCR-1.0",
  "map_state_dir": ".tmp/modelbest"
}
```

等价环境变量：`XIAOMAN_LLM_BACKEND=openai_compat`、`XIAOMAN_LLM_BASE_URL=https://api.modelbest.cn/v1`、`XIAOMAN_LLM_MODEL=MiniCPM5-15B-A2.5B`、`XIAOMAN_VISION_MODEL=MiniCPM-V-4.7-1B`、`XIAOMAN_OCR_MODEL=MiniCPM-OCR-1.0`、`XIAOMAN_MAP_STATE_DIR=.tmp/modelbest`。

设备级 key 的每个请求都要带 RFC 9421 的 P-256 签名头（`Signature-Input` / `Signature`）；适配在 `agent/llm/map_sign.py`，已接进 `OpenAICompatClient`，每次 POST（含重试）现签 nonce 与时间戳。需要本机 `openssl` 命令行（可用 `XIAOMAN_OPENSSL` 指定路径）和准确的系统时间。

**普通 OpenAI 兼容端点**（本地 vLLM / 账号 key）：不设 `map_state_dir`，填 `base_url`、`api_key` 与模型名，沿用 `Authorization: Bearer`。

```bash
python -m agent.cli doctor
```

模型必须按 JSON 契约返回（`docs/model-card.md`）；解析失败会抛错并走重试与降级，不会静默编造。`MiniCPM-OCR-1.0` 实测返回纯文本键值行而不是 JSON，`agent/cloud.py` 在 JSON 解析失败时按 `字段：值` 行兜底并按字段脱敏。

## 文档

| 文档 | 内容 |
| --- | --- |
| [docs/submission.md](docs/submission.md) | 投稿作战包：表单可粘贴文案、初审三条硬验收自检表、投稿前清单 |
| [docs/video-script.md](docs/video-script.md) | 3–5 分钟演示视频分镜（画面、旁白、硬件入镜与备份方案） |
| [docs/plan.md](docs/plan.md) | 参赛计划书（范围、里程碑、风险、表单草稿） |
| [docs/apply-form.md](docs/apply-form.md) | 松果 CAM 申请表的可粘贴文案与备答 |
| [docs/architecture.md](docs/architecture.md) | 分层、工具契约、规划闭环、技能自演化、记忆检索、端侧门控与事件接收 |
| [docs/scenarios.md](docs/scenarios.md) | 五个场景与 33 项验收、独立单测 |
| [docs/tasks.md](docs/tasks.md) | W1–W5 进度与已知工程债 |
| [docs/open-questions.md](docs/open-questions.md) | 待确认事项（比赛规则、板端 SDK、许可边界） |
| [docs/data-card.md](docs/data-card.md) | 采集什么、不采集什么、脱敏与删除 |
| [docs/model-card.md](docs/model-card.md) | 模型角色、接口约定、微调计划、指标现状 |
| [firmware/README.md](firmware/README.md) | 板到货自检清单与未验证项 |

## 许可

代码 Apache-2.0（见 `LICENSE`）。自建数据与模型权重的许可边界待确认，见 `docs/open-questions.md`。
