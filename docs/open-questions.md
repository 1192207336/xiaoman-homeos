# 待确认事项

来自 `docs/plan.md` 附录 A，加上本仓库实现时新冒出来的问题。确认一条就划掉一条并写上结论与来源。

## 比赛与官方规则

| # | 问题 | 状态 | 结论 / 来源 |
| --- | --- | --- | --- |
| 1 | 参赛入口到底是报名还是提交 | 已定 | **不设前置报名，提交作品即参赛**；官方发来的 `shrcnw07…` 是开发板申请表，作品提交是 `shrcnmHM…`。[规则页](https://openbmb.cn/docs/community/minicpm-spark-program-hardware) |
| 2 | 投稿截止前是否允许多次更新或重复提交 | 待确认 | 规则页只写了截稿后仍可提交并初审留板，但不参与本轮评奖 |
| 3 | 演示视频的时长、分辨率与格式要求 | 待确认 | 规则页未写；计划书按 3–5 分钟准备 |
| 4 | 自建数据集与 LoRA 权重的许可边界 | 待确认 | 代码 Apache-2.0；数据拟 CC BY 4.0；权重遵循 MiniCPM 条款 |
| 5 | 初审「硬件参与」的判定口径 | 部分已定 | 官方三条验收：硬件参与且模型贡献明确、结果可验证、材料可复现；**仅 API 连通或展示预装应用不算**。具体哪些动作须入镜仍待确认 |
| 18 | MiniCPM API 的额度、并发与限流（MAP 平台） | 待确认 | 官方说「绑定设备领取体验额度」，具体配额未见公开；门控省流量与 `daily_call_budget` 因此仍按保守值 |

## 硬件与板端

| # | 问题 | 状态 | 结论 / 来源 |
| --- | --- | --- | --- |
| 6 | 开发板审批与借用期 | 部分已定 | 滚动审核寄出，**最后寄出 2027-01-08**，借用期**自签收次日起 14 个自然日**，晚到仍享完整借用期，通过初审可留板。「可延一次最长 7 天」来自二手信息，待《松果CAM 借用说明》（需登录）核对 |
| 7 | 板子实际 SDK 与 MaixPy v4 API 是否一致 | 基本已定 | 官方：松果 CAM 基于 **Sipeed MaixCAM2**，兼容 MaixPy / MaixHub，系统 Ubuntu 22.04 (aarch64)。2026-12-16 核对 MaixPy v4 API 文档：`maix.audio`(Recorder/Player)、`maix.peripheral.pwm.PWM(id,freq,duty=0..100,enable)`、`pinmap`、`gpio`、`touchscreen`、`ext_dev.imu`、`nn` 均存在，与 `MaixHAL` 调用方式一致；板上实测仍待做 |
| 8 | 舵机可用 PWM 引脚与通道 | 待确认 | PMOD 20 IO 支持 I2C/SPI/UART/ADC/PWM，但**可用通道与丝印需按 MaixCAM2 实测**（此前引用的「PWM4~9 不建议」是 MaixCAM 一代的说法）；`firmware/config.json` 里是占位值 |
| 9 | 舵机型号与云台负载匹配（按实称重量选型） | 待确认 | 预算表按 SG90 / MG90S 估；板子自带 1/4 螺纹孔，支架可直接上三脚架 |
| 10 | 板端语音（双麦 + 1W 扬声器）与 PMOD IO 的 SDK | 基本已定 | 硬件确认存在；MaixPy 接口按文档核对：`maix.audio.Recorder` / `Player`、`maix.peripheral.pinmap` + `gpio.GPIO`。TTS/ASR 不板载，`MaixHAL` 已实现为：录音 → `asr_url`；`tts_url` 合成 → 写 wav → `Player` 播；GPIO 按 `gpio_pins` 映射。未配端点/映射时仍抛 `HALNotReady`；PC 上假 maix 接线测试通过（`tests/test_maix_hal.py`），板上实测待做 |
| 11 | 端侧模型在 AX630C NPU 上的实测帧率与功耗 | 待确认 | NPU 标称 12.8 TOPS@INT4 / 3.2 TOPS@INT8；计划书指标为目标值 |
| 12 | MaixHub 量化工具链支持的算子、输入尺寸与模型格式 | 待确认 | 官方明确「模型无需在设备上部署」，自训端侧模型降为加分项，见 `docs/model-card.md` |
| 19 | 板载 CPM Harness 的扩展工具 / Skill 接口 | 待确认 | 官方预装 Agent Runtime，支持扩展工具、编写 Skill、定制预装 Agent；接入方式在《松果 CAM 使用手册》，文档站目前只放了产品简介页 |
| 20 | 灯光控制走哪条通道（米家 / Home Assistant / 红外 / 局域网） | 待定 | 2026-12-14 决定新增 `lamp.set` 做第五场景；`MaixHAL.lamp_set` 已按 `lamp_gateway` 的 `POST /lamp/<lamp>/<state>` 写好（未配抛 `HALNotReady` → 501 → Agent 降级），通道定了填地址即可 |
| 21 | 官方 TTS/ASR 的 OpenAI 兼容端点路径、模型名与返回格式 | 待确认 | 现按 `/audio/speech` 与 `/audio/transcriptions` 实现，`tts_format` 默认 wav；绑定设备拿到 MAP 文档后核对并填 `tts_url` / `asr_url` |

## 系统设计

| # | 问题 | 状态 | 结论 / 来源 |
| --- | --- | --- | --- |
| 13 | 端侧事件包如何进 Agent（接收端协议） | 已定 | Agent 起 HTTP 接收端 `POST /ingest`（`agent/ingest.py`），入站 token 与拉帧用的板端 token 分开；契约与回路测试见 `tests/test_ingest.py` |
| 14 | 真实模型的证据区域是否需要像素级校验 | 待定 | 现在 `LLMCloud` 标 `verified: None`；模拟器替身会逐帧比对 |
| 15 | 记忆检索的嵌入模型 | 待定 | 现在用本地确定性字符 n-gram；换 bge-small 只需实现 `Embedder` |
| 16 | 静默时段与定时技能的冲突策略 | 已定 | 静态校验直接拦下「定时触发落在静默时段且含非 urgent 播报」的技能 |
| 17 | 步数上限约束的是动作还是模型轮次 | 已定 | 约束动作；动作用尽后只差一句收尾不算超限，仍要工具才算 `partial` |

## 已知不确定来源

- 小红书活动帖与 openbmb.cn 规则页在制作时无法抓取（需登录 / JS 渲染），规则以 `docs/plan.md` 记录为准，投稿前请以官方页面复核。
