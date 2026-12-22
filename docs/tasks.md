# 任务与进度

周期 2026-12-11 → 2027-01-15；**不设前置报名，提交作品即参赛**（官方规则页 2026-12-14 已核对）。板子滚动审核寄出，最后寄出日 2027-01-08，**借用期 = 签收次日起 14 个自然日**，通过初审即可免费留板。
策略不变：**先做不依赖板子的部分，板到即集成。** 2026-12-16 申请通过；**2026-12-21 签收开发板**，借用期至 **2027-01-04**（签收次日起 14 个自然日），按 `docs/submission.md` 倒排「联调 + 拍摄 + 投稿」。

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
| 板端语音 / IMU / 预装检测 / GPIO 接线 | ✅ | `MaixHAL` 2026-12-21 实板核对：IMU（LSM6DSOW，m/s² 已归一到 g）、音频共用单 Recorder、YOLO11/YOLOv5 可加载、PWM B2/B3、中文字体、屏幕（需先停 `launcher`）；`tests/test_maix_hal.py` 31 项；TTS/ASR 端点与 `gpio_pins` 待填 |
| 独立单测套件 | ✅ | `python -m unittest discover -s tests`（193 项） |
| 采集 800 张并定标注规范 | 🟡 | 采集与标注规范 v1 已定（`train/README.md`：800+300、7 类标签、脱敏与指标）；数据待采（加分项） |
| 接官方模型 API（MAP 平台，绑定设备领取额度） | ✅ | 2026-12-21 设备绑定完成（`/root/.config/modelbest/`），凭据拷到本机 `.tmp/modelbest/`（不入库）；Agent 新增 `agent/llm/map_sign.py` 设备 P-256 签名并接入 `OpenAICompatClient`；实测 `/v1/models` 10 个模型、`MiniCPM5-15B-A2.5B` 对话与 `tool_calls`、`MiniCPM-V-4.7-1B` 视觉复核、`MiniCPM-OCR-1.0` OCR 脱敏；配额与限流待确认 |
| 初审材料与投稿作战包 | ✅ | `docs/submission.md`（可粘贴文案、三条硬验收自检表、投稿前清单）+ `docs/video-script.md`（4 分钟分镜） |

## W2 · 12-19 ~ 12-25

| 任务 | 状态 | 备注 |
| --- | --- | --- |
| 板到货 3 天内联调（系统、Harness、屏幕、麦、扬声器、PWM 云台） | 🟡 | 2026-12-21 首轮实板：SSH `root@10.102.168.1`、MaixPy 4.12.6、`harness_server --with-gate` 在板上跑通（`/health`、屏幕中文、抓帧、云台 goto 均 200）；摄像头能出帧但**镜头保护膜挡住**（请取下）；2026-12-21 下午已通过 PC 热点连上外网（`/boot/wifi.*` 持久化）；逐步清单见 `firmware/README.md` |
| 舵机限位与机位校准 | ⏳ | 官方 MaixCAM2 用 B2/PWM4（yaw）与 B3/PWM5（pitch），配置已改；实际方向、行程与机位校准要装云台后现场确认，再改 `presets` 与 `ptz.py` 限位 |
| 底盘控制 + 避障急停 | 🟡 | 到货前软件已完成：`firmware/chassis.py`（TB6612 电平/占空比、红外轮询、finally 断电）、`chassis.move` 工具与 `harness_server` `/tool/chassis/move`、模拟器位姿与故障注入、`tests/test_chassis.py` 15 项 + 场景 7；配件已下单在途，到板后按 `firmware/README.md` 填 `chassis` 引脚并核对电机方向、红外极性、避障距离与停车 |
| 双麦 / 扬声器 / 触摸屏 / 六轴 IMU 上板 | 🟡 | IMU/音频通路/Player 播测试音已实板通过；触摸设备 `/dev/input/event1` 已找到（按下坐标待现场点按）；扬声器是否出声、触摸按钮、`tts_url`/`asr_url` 待确认 |
| 接板上预装 Pose/YOLO 作门控第三路 | 🟡 | `config.json` 已填 `/root/models/yolo11n.mud`（`detect_backend: yolo11`），实板加载与 `detect()` 已跑通（镜头挡住时 0 检出）；镜头取下后核对实际检出 |
| 定时吃药提醒（本地闭环） | ✅ | 「每天早上 8 点提醒我吃药」→ `daily_med_reminder`（cron 08:00，屏幕+播报+通知，不依赖相机/云台/云端）；实板播报与手机推送通道到货/配置后补测 |
| 灯光网关对接（`lamp_gateway`） | ⬜ | 通道待定（米家 / Home Assistant / 红外）；未配时板端报 501，Agent 侧降级为人工确认 |
| 把工具注册进官方 CPM Harness | ⏳ | 官方预装 Agent Runtime 支持扩展工具与 Skill；接口待查《松果 CAM 使用手册》 |
| 端侧模型部署 v1 | ⬜ | 加分项；部署后填 `detect_model`，门控从两路投票升到三路 |
| 场景 1、4 上板跑通 | ⏳ | 切换：`XIAOMAN_DEVICE_BACKEND=device XIAOMAN_DEVICE_ENDPOINT=http://<板IP>:8080` |
| 端侧事件包 → Agent 的接收端 | ✅ | `agent/ingest.py`（`POST /ingest`）+ `tests/test_ingest.py`；板上把 `upload_url` 指到 `http://<PC>:8090/ingest` |
| 纠错即学习 + 空间记忆回放 | ✅ | `agent/corrections.py` `agent/replay.py` + `memory.replay` 工具 + CLI `correct`/`replay`；纠错改写事件并留 `corrections` 来源、关联技能校验升版可回滚；回放旧帧红框、位置变化与超 24h 过期提醒；`tests/test_corrections_replay.py` 16 项 + 模拟器场景 6（7 项验收） |
| 板端语音与 PMOD IO | 🟡 | 音频录放通路已实板核对（单 Recorder 约束、Player 播 WAV 正常）；`tts_url`/`asr_url` 端点与 `gpio_pins` 丝印映射待填；未配时 harness 回 501，Agent 侧已按失败降级处理 |
| 12-23 前提交含硬件演示的初审版 | 🟡 | 自设节点，非官方截止；未过初审就在借用期内补拍，1-15 前再投 |

## W3 · 12-26 ~ 01-01

| 任务 | 状态 | 备注 |
| --- | --- | --- |
| MiniCPM-V LoRA 训练与评测 | ⬜ | 3090；数据与脚本放 `train/` |
| 技能自演化闭环上板验证 | ⬜ | 模拟器里已验证（升版、回滚、连续失败转人工） |
| 异常告警链路（门控→复核→分级推送→语音确认） | ⬜ | 接收端与模拟器已验证（含端侧→Agent 的 HTTP 回路测试），上板补实测延迟与语音确认 |
| 场景 2 定时执行验证 | ⬜ | 模拟器已验证 cron 解析与次日复判 |
| 板端 TTS/ASR 接官方 API | ⬜ | 模型列表已确认 `VoxCPM2` 等；`firmware/hal.py` 目前只带 plain Bearer，设备级 key 需补 P-256 签名（Agent 侧实现可参考 `agent/llm/map_sign.py`，板上可用官方 `map_demos`），若官方另发普通 audio key 则直接填 `tts_api_key`/`asr_api_key` |

## W4 · 01-02 ~ 01-08

| 任务 | 状态 | 备注 |
| --- | --- | --- |
| 集成冻结 | ⬜ | |
| 视频拍摄剪辑（3–5 分钟） | ⬜ | 脚本见 `docs/plan.md` 第 8 节；模拟演示需字幕标注 |
| README、数据卡、模型卡、复现文档定稿 | 🟡 | 骨架已建：`README.md` `docs/data-card.md` `docs/model-card.md` |
| 确认留板或在借用期内寄回 | ⬜ | 借用期至 2027-01-04；通过初审可留板（12-31 前投初审版，通过即免寄回） |

## W5 · 01-09 ~ 01-15

| 任务 | 状态 | 备注 |
| --- | --- | --- |
| 终版投稿、补充材料、按反馈修订 | ⬜ | 1 月 15 日前提交 |

## 本仓库已知的工程债

1. `MaixHAL` 2026-12-21 首轮实板核对通过：摄像头、屏幕中文（需 `systemctl stop launcher`）、PWM B2/PWM4 与 B3/PWM5、触摸设备、IMU（LSM6DSOW，m/s²）、YOLO11/YOLOv5、音频录放、`harness_server --with-gate`；仍待现场确认：镜头保护膜、舵机方向/限位、触摸按下、扬声器出声、GPIO 丝印。已修三处上板坑：中文字体、`to_format` 已是灰度就跳过、定时/门控与工具服务单进程共享 HAL；12-21 又修：屏幕懒打开（launcher 占用时报可操作错误）、IMU 按 9.80665 归一、音频共用单 Recorder + 手动写 WAV、舵机上电停中位、默认引脚改为 B2/B3。
2. 底盘硬件未装板：`firmware/chassis.py` 与 `MaixHAL._chassis_driver()` 只在假 maix 与模拟器上验证；到货后必须按 `firmware/README.md` 填 `chassis` 配置（方向脚、PWMA/PWMB、`ir_left`/`ir_right`、`pwm_freq`、`max_*`）并先架空车轮做转向与避障实测，确认丝印、TB6612 电机极性、红外 `ir_active_low` 极性和避障距离；未配红外时前进/转向默认拒绝。
3. 端侧事件包上传失败时只留在 `spool/events.jsonl`，没有补传/重试（下次触发只带新包）；板到后如网络不稳要补。
4. 板端语音/ASR 依赖 `tts_url` / `asr_url` 的 OpenAI 兼容端点，官方模型列表已确认；板上 `firmware/hal.py` 目前是 plain Bearer，用设备绑定 key 需补 P-256 请求签名（Agent 侧 `agent/llm/map_sign.py` 已验证可用）；触摸屏确认按钮、板测阈值（门控/声音/IMU）都还没实测。
5. 真实模型的证据区域不做像素校验（`verified: None`），只有模拟器的替身会逐帧比对；上板后如需强校验要另做。
6. 记忆检索用本地字符 n-gram 嵌入，够排先后但不是语义模型；换 bge-small 只需实现 `Embedder`。
7. 采集规范已定（`train/README.md`），脱敏/标注/训练/评测脚本还没写；官方 API 免部署后这些是加分项。
8. `lamp.set` 的板端实现依赖灯光网关选型，通道未定前只能在模拟器与假设备上验证。
9. Agent 设备签名依赖本机 `openssl` 命令行与准确的系统时间（签名 60s 有效、允许 10s 未来偏差）；`MiniCPM-OCR-1.0` 实测返回纯文本而非 JSON，`agent/cloud.py` 已加键值行兜底；`MiniCPM-OCR-Jev` 对合成测试卡返回 400 content_policy_violation，换用前需复核。
