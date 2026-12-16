# 任务与进度

周期 2026-12-11 → 2027-01-15；**不设前置报名，提交作品即参赛**（官方规则页 2026-12-14 已核对）。板子滚动审核寄出，最后寄出日 2027-01-08，**借用期 = 签收次日起 14 个自然日**，通过初审即可免费留板。
策略不变：**先做不依赖板子的部分，板到即集成。** 2026-12-16 申请已通过；**借用期自签收次日起 14 个自然日**——签收当天记下日期，倒排「联调 + 拍摄 + 投稿」。

状态：✅ 已完成 ｜ 🟡 进行中 ｜ ⏳ 待板到货 ｜ ⬜ 未开始

## W1 · 12-12 ~ 12-18

| 任务 | 状态 | 落点 |
| --- | --- | --- |
| 松果 CAM 申请表 | ✅ | 2026-12-16 审核通过，等寄出/签收；文案见 `docs/apply-form.md` |
| 仓库初始化、许可、目录结构 | ✅ | `LICENSE` `.gitignore` `requirements.txt` `config.example.json` |
| Agent 骨架（规划闭环、工具白名单、安全约束） | ✅ | `agent/planner.py` `agent/tools/` `agent/config.py` |
| 模拟器与五个场景端到端 | ✅ | `sim/` `python -m sim.run_scenarios`（验收 33/33） |
| 技能库 MVP（教学、校验、版本、回滚、导入导出） | ✅ | `agent/teach.py` `agent/skills.py` `skills/*.yaml` |
| 记忆库 MVP（时间+向量+实体检索、脱敏、可删） | ✅ | `agent/memory.py` `agent/qa.py` `agent/privacy.py` |
| 自评与技能自演化闭环 | ✅ | `agent/review.py`（模拟器内验证升版与回滚） |
| 端侧门控与云台逻辑 | ✅ | `firmware/gating.py` `firmware/ptz.py`（有单测） |
| 板端工具服务与契约 | ✅ | `firmware/hal.py` `firmware/harness_server.py` `tests/test_device_contract.py`（含 `lamp/set` 路由） |
| 联动灯光（第五场景） | 🟡 | `lamp.set` 工具 + 条件校验 + 模拟器回路已通；**真实灯控网关待接**（米家 / Home Assistant / 红外） |
| 板端语音 / IMU / 预装检测 / GPIO 接线 | ✅ | `MaixHAL` 按 MaixPy v4 文档实现 TTS/ASR（OpenAI 兼容端点）、IMU 震动、YOLO 置信度、GPIO 映射、灯光网关；`tests/test_maix_hal.py` 14 项假 maix 接线测试；**板上待实测** |
| 独立单测套件 | ✅ | `python -m unittest discover -s tests`（107 项） |
| 采集 800 张并定标注规范 | 🟡 | 采集与标注规范 v1 已定（`train/README.md`：800+300、7 类标签、脱敏与指标）；数据待采（加分项） |
| 接官方模型 API（MAP 平台，绑定设备领取额度） | ⬜ | 接口已留：`config.json` 或 `XIAOMAN_LLM_*`；配额与限流待确认 |
| 初审材料与投稿作战包 | ✅ | `docs/submission.md`（可粘贴文案、三条硬验收自检表、投稿前清单）+ `docs/video-script.md`（4 分钟分镜） |

## W2 · 12-19 ~ 12-25

| 任务 | 状态 | 备注 |
| --- | --- | --- |
| 板到货 3 天内联调（系统、Harness、屏幕、麦、扬声器、PWM 云台） | ⏳ | 逐步清单见 `firmware/README.md`；`MaixHAL` 未在板上验证 |
| 舵机限位与机位校准 | ⏳ | 校准后改 `firmware/config.json` 的 `presets` 与 `ptz.py` 限位 |
| 双麦 / 扬声器 / 触摸屏 / 六轴 IMU 上板 | 🟡 | `MaixHAL` 已按文档实现 `maix.audio` 语音与 `ext_dev.imu`（IMU 已进门控投票）；填 `tts_url`/`asr_url`（官方端点）即可用；触摸屏真按钮与板上实测待做 |
| 接板上预装 Pose/YOLO 作门控第三路 | 🟡 | `MaixHAL.detect()` 已按 `maix.nn.YOLOv5/YOLO11/YOLOv8` 写好，填 `detect_model` 即接；板上预装模型路径待实测 |
| 灯光网关对接（`lamp_gateway`） | ⬜ | 通道待定（米家 / Home Assistant / 红外）；未配时板端报 501，Agent 侧降级为人工确认 |
| 把工具注册进官方 CPM Harness | ⏳ | 官方预装 Agent Runtime 支持扩展工具与 Skill；接口待查《松果 CAM 使用手册》 |
| 端侧模型部署 v1 | ⬜ | 加分项；部署后填 `detect_model`，门控从两路投票升到三路 |
| 场景 1、4 上板跑通 | ⏳ | 切换：`XIAOMAN_DEVICE_BACKEND=device XIAOMAN_DEVICE_ENDPOINT=http://<板IP>:8080` |
| 端侧事件包 → Agent 的接收端 | ✅ | `agent/ingest.py`（`POST /ingest`）+ `tests/test_ingest.py`；板上把 `upload_url` 指到 `http://<PC>:8090/ingest` |
| 板端语音与 PMOD IO | 🟡 | 语音与 GPIO 已按文档实现（`tts_url`/`asr_url`/`gpio_pins`）；未配时抛 `HALNotReady`（harness 回 501），Agent 侧已按失败降级处理；待填端点与丝印映射后实测 |
| 12-23 前提交含硬件演示的初审版 | 🟡 | 自设节点，非官方截止；未过初审就在借用期内补拍，1-15 前再投 |

## W3 · 12-26 ~ 01-01

| 任务 | 状态 | 备注 |
| --- | --- | --- |
| MiniCPM-V LoRA 训练与评测 | ⬜ | 3090；数据与脚本放 `train/` |
| 技能自演化闭环上板验证 | ⬜ | 模拟器里已验证（升版、回滚、连续失败转人工） |
| 异常告警链路（门控→复核→分级推送→语音确认） | ⬜ | 接收端与模拟器已验证（含端侧→Agent 的 HTTP 回路测试），上板补实测延迟与语音确认 |
| 场景 2 定时执行验证 | ⬜ | 模拟器已验证 cron 解析与次日复判 |

## W4 · 01-02 ~ 01-08

| 任务 | 状态 | 备注 |
| --- | --- | --- |
| 集成冻结 | ⬜ | |
| 视频拍摄剪辑（3–5 分钟） | ⬜ | 脚本见 `docs/plan.md` 第 8 节；模拟演示需字幕标注 |
| README、数据卡、模型卡、复现文档定稿 | 🟡 | 骨架已建：`README.md` `docs/data-card.md` `docs/model-card.md` |
| 确认留板或在借用期内寄回 | ⬜ | 借用期 = 签收次日 + 14 天；通过初审可留板 |

## W5 · 01-09 ~ 01-15

| 任务 | 状态 | 备注 |
| --- | --- | --- |
| 终版投稿、补充材料、按反馈修订 | ⬜ | 1 月 15 日前提交 |

## 本仓库已知的工程债

1. `MaixHAL` 全部按 MaixPy v4 官方 API 文档写，PC 上过假 maix 接线测试，**未在实板跑过**；PWM 引脚与通道需按丝印核对（MaixCAM 上 WiFi 占 SDIO1，官方提示 PWM4~9 不建议用）。
2. 端侧事件包上传失败时只留在 `spool/events.jsonl`，没有补传/重试（下次触发只带新包）；板到后如网络不稳要补。
3. 板端语音/ASR 依赖 `tts_url` / `asr_url` 的 OpenAI 兼容端点，官方端点的实际路径与模型名绑定设备后核对；触摸屏确认按钮、板测阈值（门控/声音/IMU）都还没实测。
4. 真实模型的证据区域不做像素校验（`verified: None`），只有模拟器的替身会逐帧比对；上板后如需强校验要另做。
5. 记忆检索用本地字符 n-gram 嵌入，够排先后但不是语义模型；换 bge-small 只需实现 `Embedder`。
6. 采集规范已定（`train/README.md`），脱敏/标注/训练/评测脚本还没写；官方 API 免部署后这些是加分项。
7. `lamp.set` 的板端实现依赖灯光网关选型，通道未定前只能在模拟器与假设备上验证。
