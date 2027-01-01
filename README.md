<div align="center">

![小满 · 会成长的具身家庭 OS](docs/assets/showcase-hero.png)

# 小满 · 会成长的具身家庭 OS（HomeOS）

**把一块松果 CAM 变成会看、会想、会动手、会记住的家庭具身管家。**

`端侧先看` · `云端再想` · `动作落地` · `技能越用越熟`

[![MiniCPM 火种计划](https://img.shields.io/badge/MiniCPM%20%E7%81%AB%E7%A7%8D%E8%AE%A1%E5%88%92-S2%20%E6%99%BA%E8%83%BD%E7%A1%AC%E4%BB%B6%E8%B5%9B%E9%81%93-ff9a52)](https://openbmb.cn/docs/community/minicpm-spark-program-hardware)
[![Tests](https://img.shields.io/badge/Tests-%E5%8D%95%E6%B5%8B%20358%20%E9%A1%B9%E9%80%9A%E8%BF%87-brightgreen)](#快速开始)
[![Scenarios](https://img.shields.io/badge/Scenarios-%E5%9C%BA%E6%99%AF%E9%AA%8C%E6%94%B6%2051%2F51-brightgreen)](#八个场景)
[![Verified](https://img.shields.io/badge/Verified-%E5%AE%9E%E6%9D%BF%E5%B7%B2%E9%AA%8C%E8%AF%81%20VoxCPM2%20%C2%B7%20OCR%20%C2%B7%20Server%E9%85%B1-5eead4)](#当前进度与已验证事实)
[![License](https://img.shields.io/badge/License-Apache-2.0-blue)](LICENSE)

[在线项目展示页](https://1192207336.github.io/xiaoman-homeos/) · [初审演示视频草稿（MP4）](https://1192207336.github.io/xiaoman-homeos/assets/initial-review-draft.mp4) · [展示页源码](docs/index.html) · [投稿作战包](docs/submission.md) · [演示视频分镜](docs/video-script.md) · [实板红/绿卡证据](demo/board-evidence-20261228/README.md) · [隔天提醒留证证据](demo/board-evidence-20270101/README.md) · [架构说明](docs/architecture.md) · [GitHub](https://github.com/1192207336/xiaoman-homeos) · [Release 初审版](https://github.com/1192207336/xiaoman-homeos/releases/tag/v1.0.0-initial)

</div>

## 30 秒看懂

OpenBMB「MiniCPM 火种计划 S2」智能硬件赛道参赛项目（[赛道规则](https://openbmb.cn/docs/community/minicpm-spark-program-hardware) · [松果 CAM 产品说明](https://openbmb.cn/docs/hardware/pineacam/introduction)）。把一块松果 CAM（三脚架固定机位，云台 PWM 接口已预留）变成能教、能记、能自己动手的家庭具身智能体：**端侧先看，云端再想，技能越用越熟。**

- **端侧先看**：帧差 + 预装 YOLO + 声音 / IMU 三路门控，实板静止桌面 5048 帧仅产生 4 个事件包（省 99.9% 视觉调用）。
- **云端再想**：MiniCPM5-15B 规划与工具调用、MiniCPM-V-4.7-1B 场景理解与证据框、MiniCPM-OCR-1.0 读药盒 / 票据、VoxCPM2 语音合成；走官方 MAP 平台 + 设备级 P-256 签名。
- **动作落地**：板载 640×480 屏原图红框 / 红绿黄结果卡 + 扬声器播报 + Server酱 手机推送；灯光、底盘、云台接口已预留。
- **越用越熟**：一句话教成 cron 技能，自评升版可回滚；纠错即改写事件记忆；旧帧可回放定位。
- **可复现**：不依赖开发板与 API key 可跑通八场景验收 **51/51** 与 **358 项单测**；初审走低硬件方案（[docs/initial-review-plan.md](docs/initial-review-plan.md)）。

> **初审演示视频预演草稿（2026-12-27，2 分 37 秒）**：[在线播放](https://1192207336.github.io/xiaoman-homeos/assets/initial-review-draft.mp4) · [仓库文件](docs/assets/initial-review-draft.mp4)。旁白由 VoxCPM2 合成；画面由实板原帧、本次真实模型返回与界面示意组成，每页右上角如实标注；现场实拍镜头（含手机拍屏）待补录替换（分镜见 [docs/video-script.md](docs/video-script.md)）。

## 当前进度与已验证事实

**当前状态（2027-01-01）**：2027-01-01 新增并实板验证「隔天吃药提醒 + 确认瞬间拍照留证」：`med.remind_confirm` 显示提醒卡 → VoxCPM2 在线播报 → 触摸 `已服药`（5.77s）→ 确认瞬间抓帧 58,236 字节存 `data/med_photos/` → 写入 `med_logs.confirm_frame_path`/`events.frame_path`，余量边界（超时/稍后提醒/拍照失败记 `med_unconfirmed`）已有 7 项单测与模拟器验证，完整证据见 [demo/board-evidence-20270101/README.md](demo/board-evidence-20270101/README.md)；全量单测 358 项通过。2026-12-27~28 实板完成药盒防误服最终两轮验证并归档证据：拿错药盒（藿香正气水，期望非布司他）→ 红卡拦阻 + VoxCPM2 播报 + Server酱 `urgent` 推送（HTTP 200，id `4f17a7c7`）；拿对药盒（非布司他）→ 绿卡 + VoxCPM2 播报 + IMU 轻敲确认（`confirmed=True`，`source=imu`，0.16s）并写入 SQLite，完整原始帧/日志/事件库导出/推送记录见 [demo/board-evidence-20261228/README.md](demo/board-evidence-20261228/README.md)（代码 `4a6462e`、`e0e081b`、`8345d6b`）；同期修复模型 API 的 IPv6 串行超时（`api.modelbest.cn` 多 AAAA 导致 MAP 签名过期 401）并加倾斜药盒 OCR 旋转兜底。开发板 **2026-12-21 已到货**（签收次日起 14 个自然日，借用期至 2027-01-04；通过初审即可免费留板），已完成第一轮上板自检（清单与实测记录见 [firmware/README.md](firmware/README.md)）：USB 网口 SSH 可连，`harness_server --with-gate` 在板上跑通，摄像头/屏幕中文/PWM 通道/触摸设备/IMU/预装 YOLO/音频通路已实测；镜头保护膜已取下、摄像头画面正常，现场确认无云台舵机，场景 1–4 改固定机位演示；板子已通过 PC 热点连上外网（`/boot/wifi.*` 持久化）；2026-12-25 当前经 USB 网络在线，板端 `upload_url`/`base_url` 已持久配置（`/gate/stats` 显示 `upload_url_configured=true`）；当晚线下验收已开声至 `audio_volume=20`，实板确认右键「稍后提醒」/ IMU 轻敲，真实门控触发上传并落 `ingest.jsonl` 6 条（含 3 条 urgent 告警）与 VoxCPM2 实播。**MAP 设备绑定已完成**，Agent 侧已接设备级 P-256 请求签名并实测官方模型列表、对话、工具调用、视觉复核与 OCR 脱敏（`MiniCPM5-15B-A2.5B` / `MiniCPM-V-4.7-1B` / `MiniCPM-OCR-1.0`）；板端语音端点与灯光网关还没填。已实板验证 **PC 代理 VoxCPM2 → 板端扬声器播报**（SSE 音频流修复 WAV 头后经 `speaker/play_wav` 播放，失败回退预录/板端 TTS；2026-12-25 晚已开声至 `audio_volume=20`，用户确认音量合适）和 **药盒 OCR 防误服闭环**（取帧 → MiniCPM-OCR 提取药名/规格/用法 → 规则核验 → 红/绿结果卡 + 动态播报 → 触摸左半「已服药」或 IMU 轻敲确认 → 写入 SQLite `med_logs`/`events`；拿错药盒红屏拦阻，超时或「稍后提醒」不记为已服药；2026-12-26 结果卡接入手机推送：拿错/无法确认推 `urgent` 红卡告警，核对通过但超时或「稍后提醒」推 `warn` 黄卡告警，绿卡确认不推送；药盒 OCR 改为整图 + 4 块裁切选优，坏 JSON 自动修复；找物四角复核改为四角全查并按目标关键词选最佳候选）。不依赖开发板、不依赖 API key 就能跑通八个演示场景（验收 51/51）和 358 项单测；新增**定时吃药提醒**（一句话教成 cron 技能，到点屏幕显示、播报并推送，不依赖相机、云台和云端；本地调度 `python -m agent.cli schedule` 到点自动触发，支持单次/常驻/预演，同分钟只触发一次；板端未配 TTS 时可用随仓库预录的提醒语音 `firmware/assets/med_reminder.wav` 兜底，上板拷到 `/root/audio/` 即可）、**可选手机推送通道**（`notify.push` 默认落 `data/notifications.jsonl`，配 `notify.webhook_url` 后可同步推送 generic / ntfy / Server酱 / 企业微信机器人，远程失败只记原因不阻塞主流程；本地 HTTP 替身单测 9 项；2026-12-26 已用 Server酱 完成真实手机推送验收（测试通知与药盒红/黄卡告警均 HTTP 200，用户确认微信「方糖」收到））、**自建数据集工具链**（`train/`：标注校验/统计/分层切分/SFT 导出、区域马赛克/模糊+去 EXIF 脱敏、视觉模型逐张预测与 recall/FPR/证据框 IoU 评测报告，33 项单测；仍无真实数据与权重，剩本人采集、许可确认与 GPU 训练）、**底盘小步移动与红外避障急停**（`chassis.move`，TB6612 + 双侧红外驱动已实现并有单测；配件已到货，初审不接线，作为软件/模拟器验证）、**纠错即学习**（一句纠正同步改写事件记忆、升版关联技能并留来源）和**空间记忆回放**（回放旧帧与红框、标出位置变化与过期提醒）。**初审走低硬件方案：不焊接、不接底盘/舵机/实体灯，只用板载摄像头/屏幕/扬声器 + PC，详见 [docs/initial-review-plan.md](docs/initial-review-plan.md)。** 投稿要交什么见 [docs/submission.md](docs/submission.md)，进度见 [docs/tasks.md](docs/tasks.md)。

### 隔天吃药提醒 + 确认拍照留证（2027-01-01 新增，实板已跑通）

- 一句话注册隔天提醒（`every_days: 2` + 起始日期 `anchor`，跨月也不会连触两天）：`python -m agent.cli teach "隔一天早上 8 点提醒我吃半片非布司他" --confirm --no-llm`，生成 `med_every_other_day`（也可直接改时间，如「晚上 9 点」）。
- 手动测试一次（实板，确认前把半颗药放在镜头前）：`python -m agent.med_reminder --endpoint http://10.102.168.1:8080 --expected 非布司他 --dose 半片 --confirm-timeout 45`；模拟器无人值守测试加 `--sim --sim-confirm`。
- 流程：提醒卡（「已服药」/「稍后提醒」）+ 语音 → 点按或轻敲确认 → 立刻抓一帧留证照片到 `data/med_photos/`，并写入 `med_logs.confirm_frame_path` 与 `events.frame_path`；超时、点「稍后提醒」或拍照失败只记 `med_unconfirmed`，不记为已服药（fail-safe）。定时调度到点自动执行同一闭环（`python -m agent.cli schedule --watch`）。

## 快速开始

环境：Python 3.9+（开发用 3.9.7）。Agent 本体只用标准库，Pillow 供模拟器渲染，PyYAML 供技能模板。

```bash
pip install -r requirements.txt
python -m agent.cli doctor              # 环境与配置自检
python -m sim.run_scenarios             # 八个场景端到端，验收 51 / 51
python -m unittest discover -s tests    # 358 项单测
```

`sim.run_scenarios` 会重置 `data/` 与 `demo/frames/`，并写出 `demo/report-<时间戳>.md`。

### 命令行走一遍

用 `XIAOMAN_DATA_DIR` 把试玩数据和演示数据隔开（Git Bash 写法；cmd 用 `set`，PowerShell 用 `$env:`）：

```bash
export XIAOMAN_DATA_DIR="$PWD/.tmp/cli"

python -m agent.cli teach "以后每晚 10 点检查门窗和燃气" --confirm --no-llm
python -m agent.cli teach "每天早上 8 点检查厨房燃气，有异常就闪吸顶灯" --confirm --no-llm
python -m agent.cli teach "每天早上 8 点提醒我吃药" --confirm --no-llm
python -m agent.cli skills
python -m agent.cli run night_check --now 2026-12-13T22:00:00
python -m agent.cli run daily_check_gas --now 2026-12-14T08:00:00   # 燃气正常时灯不动
python -m agent.cli run daily_med_reminder --now 2026-12-14T08:00:00 # 屏幕+播报+通知，不依赖相机
python -m agent.cli schedule --list                               # 定时技能与下次触发时间
python -m agent.cli schedule --now 2026-12-14T08:00:00            # 调度器到点自动触发（同分钟一次，重跑加 --force）
python -m agent.cli notify --level info --title "小满推送自检" --body "本地通知与远程通道测试"  # 本地必记，配了 webhook 时同步远程
python -m agent.cli events --limit 5
python -m agent.cli runs
python -m agent.cli ask "我护照放哪了"        # 空库会如实答「没有找到相关记录。」
python -m agent.cli rollback night_check 1
python -m agent.cli export night_check .tmp/cli/night_check.json
```

不加 `--confirm` 时 `teach` 只复述技能、不入库；`run` 之后会自动自评，需要时升版并保留旧版。灯和底盘是仅有的会改变物理环境的动作：`lamp.set` 除关灯外必须挂 `when` 条件，静态校验会拦下无条件开灯的技能；`chassis.move` 限速 0.6、单次最多 2 秒、倒车最多 1 秒，前进/转向必须双侧红外模块在位，遇障或命令结束立即断电停车。

纠错即学习与空间记忆回放（先有一条识别记录，例如上面的 `manual_charger` 执行日志）：

```bash
python -m agent.cli teach "帮我找我的手表充电器" --confirm --no-llm
python -m agent.cli run manual_charger --now 2026-12-13T08:30:00
python -m agent.cli correct "不是手表充电器，是剃须刀，在茶几上" --now 2026-12-13T08:35:00
python -m agent.cli ask "我的剃须刀放哪了"
python -m agent.cli replay 剃须刀 --no-show
```

`correct` 会改写命中事件的实体/房间、同步实体索引与向量，在 `corrections` 表留下原值/新值/用户原话/时间，并把关联技能（标签与机位）校验后升版，旧版仍可用 `rollback` 回滚。`replay` / `memory.replay` 只读回放最后一次看到的旧帧与红框，给出历史位置与是否移动；记录超过 24 小时会提醒「可能已被移动」。

### 端侧联调（假设备）

```bash
python -m firmware.main --stub --seconds 5          # 门控循环，触发才取帧写事件包
python -m firmware.harness_server --stub --port 8080 --with-gate # 工具服务 + 门控同进程（板上推荐，别另起 main.py）
curl http://127.0.0.1:8080/gate/stats               # 门控诚实统计：frames_checked/passed/triggered/route_hits/last
XIAOMAN_DEVICE_BACKEND=device XIAOMAN_DEVICE_ENDPOINT=http://127.0.0.1:8080 python -m agent.cli doctor
python -m agent.cli ingest --port 8090               # 端侧事件包接收端（POST /ingest）
```

`agent.gate_eval` 按时间窗采样 `GET /gate/stats`，折算「若每帧都上云」的视觉调用数与门控实际事件包数：

```bash
python -m agent.gate_eval --endpoint http://127.0.0.1:8080 --seconds 30 --report .tmp/gate_eval/report.json
python -m agent.gate_eval --endpoint http://127.0.0.1:8080 --seconds 0   # 只看累计快照
```

2026-12-25 实板静止桌面采样：30.2s 检查 139 帧、`ready=0`、触发 0 个事件包（`model` 单路命中 81 次被挡下）；累计快照 5048 帧 / 4 个事件包（节省 99.9%），报告见 `demo/gate-eval-20261225-window.json` 与 `demo/gate-eval-20261225-cumulative.json`。口径：全量上云按「每检查一帧一次视觉调用」计，门控按触发事件包数（`uploads`）计，事件包可能打包多帧；该采样时 `upload_url` 未配置，事件包只写板端 `spool`、并未 HTTP 上传到 Agent；2026-12-25 已将板端 `upload_url` 持久配置到 PC 接收端。

`agent.latency_eval` 实测实板与云端各段墙钟耗时（不调模型时加不加 `--vision` 均可；`--vision` 会用真实视觉模型调用一次/多次）：

```bash
python -m agent.latency_eval --endpoint http://127.0.0.1:8080 --config config.json --vision \
    --captures 3 --vision-repeats 3 --gate-seconds 10 --report .tmp/latency_eval/report.json
python -m agent.latency_eval --endpoint http://127.0.0.1:8080 --config config.json --ingest \
    --captures 1 --ingest-repeats 3 --gate-seconds 0 --report .tmp/latency_eval/report_ingest.json
```

`--ingest` 把已取到的帧复制到临时数据目录，构造事件包调用真实 `Ingest.handle`（包校验→帧落盘→真实复核→`notify.push`→`ingest.jsonl`），不污染主 `data_dir`，也不含板端 HTTP 上传、规划、屏幕与语音确认。

2026-12-25 实板+真实 `MiniCPM-V-4.7-1B` 实测：`/health` 均值 0.019s；`camera.capture`（含关键帧下载到 PC）均值 0.063s（0.041–0.083s）；端侧门控检查速率 4.62 帧/秒（10.1s / 47 帧，`interval_s=0.2`）；`vision.judge` 均值 1.128s（3 次：0.918/0.995/1.470s，3/3 带 bbox；另一次首测 2.855s 触发了四角裁剪复核并命中）；取帧+视觉复核合计 1.191s（**不含**规划/屏幕/播报，不等同完整告警端到端延迟）。报告见 `demo/latency-eval-20261225.json`。

`--ingest` 实测（取帧 1 次 0.059s，接收复核 3 次）：`Ingest.handle` 均值 2.127s（1.571 / 1.078 / 3.731s），3 次结论均为 `normal`/`info`、各落一条通知（`notify.push`），取帧+接收复核合计 2.186s（**不含**板端 HTTP 上传、规划、屏幕与播报）；报告见 `demo/latency-eval-20261225-ingest.json`。

设备后端下云端理解为空（除非配了真实模型端点），`vision.judge` 会失败并按降级处理——这是有意的，不拿假结果冒充。事件接收端也一样：取不到帧或云端不可用时不给结论，直接推人工确认。

### 实板药盒 OCR 防误服闭环

需要板子在线、`config.json` 配好真实模型后端（官方 MAP + 设备签名），摄像头前放药盒或大字标签：

```bash
python -m agent.med_demo --endpoint http://<板IP>:8080 --expected 布洛芬 --dose 0.3g --data-dir .tmp/board_med
```

拿错药盒（OCR 药名与期望不符）→ 红屏「拿错药盒 请勿服用」+ VoxCPM2 动态语音拦阻，不进入确认；核对通过 → 绿屏「核对通过」+ 左半「已服药」/右半「稍后提醒」两个大按钮，点左半或轻敲板子（IMU）确认才写入 `med` 与 `med_logs`；超时或点右半只记 `med_unconfirmed`，不记为已服药。OCR 失败或看不清药名按 `uncertain` 红屏拦阻（fail-safe）。

### 药盒 OCR 批量评测

需要本机 `config.json` 配好真实模型后端（不碰开发板、不出声）。清单 JSON 的 `cases` 支持 `id/image/expected/dose/expect_verdict/box/condition/repeat`（格式示例见 `agent/med_eval.py` 文件头）：

```bash
python -m agent.med_eval --manifest .tmp/med_eval/manifest.json --report .tmp/med_eval/report.json --min-accuracy 0.9
```

逐次调用 `MiniCPM-OCR-1.0` 并套用与 `med_demo` 相同的规则核验，按期望结论 / 条件 / 药盒分组输出准确率与失败样例；单次 OCR 异常记入 `ocr_errors` 且不计正确，识别字段脱敏后写入报告。2026-12-25 合成标签（2 盒 × 正常光/微暗光/轻微倾斜 × 2 次）真实调用 12/12 正确，平均 2.42s/次（单次最长 10.65s）；另一次 2 盒 × 2 次基线 4/4 正确，平均 3.81s/次。

## 八个场景

| 场景 | 输入 | 系统行为 | 可查证据 |
| --- | --- | --- | --- |
| 找我的手表充电器 | 「帮我找我的手表充电器」 | 固定机位拍关键帧 → 视觉判断并给证据区域 → 屏幕显示带红框的原图结果卡 → 播报、入库 | 事件库 1 条含关键帧与证据区域；屏幕原图红框框出充电器、播报含位置；重复执行一致 |
| 教一次技能 | 「以后每晚 10 点检查门窗和燃气」 | 固化成 cron 技能 → 首次执行被遮挡 → 自评升版 → 次日成功 | 技能 v1/v2、diff、两次执行日志 |
| 异常告警 | 端侧门控事件 | 门控触发上传 → 复核给已校验证据 → urgent 推送 → 语音确认 | 门控得分与命中原因、证据区域、通知记录 |
| 语音回溯 | 「我护照放哪了」 | 实体命中最后一次检出 → 附证据卡回答 → 固定机位抓拍确认 | 回答含时间、房间、置信度 |
| 联动灯光 | 「每天早上 8 点检查厨房燃气，有异常就闪吸顶灯」 | 闪灯固化成带 `when` 的条件动作 → 正常不动灯 → 异常闪灯并推送 → 网关离线降级为人工确认 | 技能步骤与 `when`、灯动作记录、通知级别 |
| 纠错即学习 + 空间记忆回放 | 「不是手表充电器，是剃须刀，在茶几上」 | 一句纠错改写事件与来源记录 → 关联技能按新标签/机位升版 → 回放旧帧红框并标出位置变化 | 事件前后值、`corrections` 来源、技能 diff 与回滚、旧帧/bbox、过期提醒 |
| 定时吃药提醒 | 「每天早上 8 点提醒我吃药」 | 固化成 cron 技能（仅屏幕/播报/通知）→ 08:00 到点提醒并推送 → 云台故障仍能完成 → 静默时段的定时提醒被静态校验拦下 | 技能步骤与 cron、屏幕/播报/`{{time}}` 替换、通知记录、故障注入结果、调度器同分钟去重与 `data/schedule_state.json` |
| 底盘小步移动 + 避障急停 | `chassis.move`（前进/转向/停车/后退） | 小步移动并更新位姿 → 前方有障碍时红外触发急停不撞上 → 倒车超 1 秒被工具层拦下 → 电机故障可见但停车仍可用 | 位姿与移动日志、`blocked_by`、`elapsed_s`、越界与限时拒绝、故障注入结果 |

逐项验收标准见 [docs/scenarios.md](docs/scenarios.md)。

## 目录

```
agent/      大脑：规划闭环、工具白名单、技能库、事件记忆、自评、问答、事件接收端、CLI
sim/        模拟器：合成帧 + 带像素校验的云端替身 + 八个场景
firmware/   端侧：门控、云台、底盘、硬件抽象层、工具服务、主循环（见 firmware/README.md）
skills/     技能模板（YAML）
memory/     事件记忆库说明（实现在 agent/memory.py，数据在 data/）
train/      数据集工具链（校验/统计/切分/SFT/脱敏/预测/评测，见 train/README.md）与采集规范（加分项，缺真实数据与权重）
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

## 手机推送通道

`notify.push` 默认把通知追加到 `data/notifications.jsonl`，离线可用。配了手机推送服务后，会再 POST 一条远程通知；远程失败只把原因写进通知记录的 `remote` 字段与工具返回值，不影响本地记录、主流程与退出码。

在 `config.json` 增加：

```json
"notify": {
  "webhook_url": "https://sctapi.ftqq.com/<SendKey>.send",
  "webhook_format": "serverchan",
  "webhook_token": "",
  "timeout": 5.0
}
```

| `webhook_format` | `webhook_url` 填什么 | 请求与鉴权 |
| --- | --- | --- |
| `generic`（默认） | 自己的中转 / 自动化 webhook | POST JSON `{id, ts, level, level_label, title, body, evidence}`；`webhook_token` 非空时带 `Authorization: Bearer` |
| `ntfy` | topic 地址，如 `https://ntfy.sh/<topic>` | 正文纯文本、标题放 `Title` 头（RFC 2047）、级别映射 `Priority`（info=2 / warn=4 / urgent=5 / human_confirm=4），token 走 Bearer |
| `serverchan` | Server酱 Turbo 的 `.send` 地址 | POST 表单 `title`/`desp` |
| `wecom` | 企业微信群机器人 webhook 地址 | POST `{"msgtype":"text","text":{"content":...}}`，正文截到 2048 字节内 |

环境变量对应 `XIAOMAN_NOTIFY_WEBHOOK_URL` / `XIAOMAN_NOTIFY_WEBHOOK_FORMAT` / `XIAOMAN_NOTIFY_WEBHOOK_TOKEN` / `XIAOMAN_NOTIFY_TIMEOUT`。`python -m agent.cli doctor` 只显示「本地 jsonl + 远程 <格式>」，不打印 URL 与 token；厂商返回码非 0（Server酱 `code`、企业微信 `errcode`）算远程失败，错误信息不回显 URL/key。发送测试通知（远程失败返回非 0）：

```bash
python -m agent.cli notify --level info --title "小满推送自检" --body "本地通知与远程通道测试"
```

## 文档

| 文档 | 内容 |
| --- | --- |
| [docs/index.html](docs/index.html) | 项目展示页：一页看懂亮点、四段高光链路、架构、实测数据与路线图（浏览器直接打开） |
| [docs/submission.md](docs/submission.md) | 投稿作战包：表单可粘贴文案、初审三条硬验收自检表、投稿前清单 |
| [docs/initial-review-plan.md](docs/initial-review-plan.md) | 初审低硬件方案：不焊接、不接底盘/舵机/灯，只用板载摄像头/屏幕/扬声器 + PC |
| [docs/video-script.md](docs/video-script.md) | 3–4 分钟初审演示视频分镜（画面、旁白、实拍/模拟标注与备份方案） |
| [docs/plan.md](docs/plan.md) | 参赛计划书（范围、里程碑、风险、表单草稿） |
| [docs/apply-form.md](docs/apply-form.md) | 松果 CAM 申请表的可粘贴文案与备答 |
| [docs/architecture.md](docs/architecture.md) | 分层、工具契约、规划闭环、技能自演化、记忆检索、端侧门控与事件接收 |
| [docs/scenarios.md](docs/scenarios.md) | 八个场景与 51 项验收、独立单测 |
| [docs/tasks.md](docs/tasks.md) | W1–W5 进度与已知工程债 |
| [docs/open-questions.md](docs/open-questions.md) | 待确认事项（比赛规则、板端 SDK、许可边界） |
| [docs/data-card.md](docs/data-card.md) | 采集什么、不采集什么、脱敏与删除 |
| [docs/model-card.md](docs/model-card.md) | 模型角色、接口约定、微调计划、指标现状 |
| [firmware/README.md](firmware/README.md) | 板到货自检清单与未验证项 |

## 许可

代码 Apache-2.0（见 `LICENSE`）。自建数据与模型权重的许可边界待确认，见 `docs/open-questions.md`。
