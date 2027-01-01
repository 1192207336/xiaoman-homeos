# 初审低硬件方案（不焊接、不接底盘）

更新 2027-01-01。当前情况：松果 CAM 已到手并完成首轮板测；底盘亚克力、电机、轮子已装好，但 TB6612、红外、舵机、灯光网关都还没接，手上没有烙铁。**初审不把接线当前提。** 2026-12-25 新增实板已验证两项：**PC 代理 VoxCPM2 → 板端播报**、**药盒 OCR 防误服闭环**（红/绿结果卡 + 动态播报 + 触摸确认 + SQLite 落库）。2026-12-26 新增实板已验证：**Server酱手机推送与药盒红/黄卡告警**（测试通知与红/黄告警均 HTTP 200，用户确认微信收到）。2026-12-27~28 实板完成药盒防误服最终两轮验证并归档证据（`demo/board-evidence-20261228/`）：拿错（藿香正气水 vs 非布司他）红卡 + VoxCPM2 + Server酱 `urgent` HTTP 200（id `4f17a7c7`）；拿对（非布司他）绿卡 + VoxCPM2 + IMU 轻敲 0.16s 确认并落库；同时修复模型 API IPv6 超时（`4a6462e`）与倾斜药盒 OCR 旋转兜底（`e0e081b`）。 2027-01-01 实板跑通隔天吃药提醒 + 确认瞬间拍照留证（提醒卡 → VoxCPM2 在线播报 → 触摸 `已服药` 5.77s → 抓帧 58,236 字节 → `med_logs.confirm_frame_path`/`events.frame_path` 落库），证据 `demo/board-evidence-20270101/`；全量单测 358 项通过。

## 一句话结论

初审不是数配件，查的是三条硬验收：

1. **硬件真的参与，模型输出决定动作**；
2. **场景具体，结果有证据可查**；
3. **过程可复现，材料齐全**。

松果 CAM 本身就带摄像头、2.4 寸触摸屏、扬声器、麦克风、六轴 IMU、Wi-Fi 6 和板载存储。只用 **板子 + 三脚架 + PC + 桌面物件**，就能完成「模型输出 → 硬件动作」的完整闭环。不需要焊任何东西，不需要接电机驱动、红外、舵机或实体灯。

## 初审演示主线（3–4 分钟）

| 段落 | 画面 | 模型/硬件在做什么 | 可查证据 | 性质 |
| --- | --- | --- | --- | --- |
| A 找物闭环（核心） | 板子固定在三脚架上对准桌面；终端输入「帮我找我的手表充电器」；板载屏幕在原图上用红框圈出充电器并显示中文结果卡 | MiniCPM5-15B 规划并调用工具 → 板载摄像头取帧 → MiniCPM-V 4.7 返回位置与证据区域 → 板端屏幕画红框 + 结果卡 → 事件写入记忆库 | 实拍屏幕红框、`events` 记录（含帧和 bbox）、`runs` 日志、落盘关键帧 | **实板** |
| B 药盒 OCR 防误服（新增核心） | 先拿错药盒（藿香正气水，期望非布司他）：红屏「拿错药盒 请勿服用」+ 语音拦阻；再换对药盒（非布司他）：绿屏「核对通过」+ 左半「已服药」/右半「稍后提醒」，点左半或轻敲板子确认后写日志 | 板载摄像头取帧 → MiniCPM-OCR 1.0 识别药名/规格/用法（Markdown 标题兜底）→ 规则核验 → 板端红/绿主题卡 → VoxCPM2 动态播报 → 触摸/IMU 确认 → SQLite | 实拍红/绿屏、扬声器播报、`med_logs` 与 `events`（含关键帧与脱敏 OCR 字段 JSON）、拿错/确认/超时三种结果；已归档实板红/绿卡证据 `demo/board-evidence-20261228/` | **实板** |
| C 定时吃药提醒 | 先展示一句话教成的 `daily_med_reminder` 技能；到点触发，板载屏幕显示「该吃药了」，扬声器播放提醒语音 | 本地 cron 技能：`screen.show` → `speaker.speak` → `notify.push`；播报可走 PC 代理 VoxCPM2 下发 WAV，未配 TTS 时用随仓库附带的 `med_reminder.wav` 离线兜底 | 技能 JSON（cron 08:00）、`runs` 日志、`schedule_state.json`、屏幕实拍、扬声器出声、`mode: prerecorded/voxcpm2_online` | **实板** |
| D 纠错即学习 + 回放 | 对 A 的记录说一句纠正（例：「位置不对，在茶几上」）；展示事件前后值、技能 v1→v2 diff；回放旧帧红框 | 一句纠错改写记忆并留下 `corrections` 来源；关联技能校验后升版、旧版可回滚；回放上一次看到的帧与红框 | `events` 前后值、`corrections` 表、技能 diff、回放截图 | **PC 端展示，复用 A 的实板帧** |
| E 八场景总览（可选，30 秒） | 终端运行 `python -m sim.run_scenarios` 与 `python -m unittest discover -s tests`；展示报告与全绿结果 | Agent 规划、技能自演化、事件记忆、异常告警、纠错回放等完整流程的模拟器验收 | 验收 51/51、单测 358 项、`demo/report-*.md` | **模拟器，画面常驻「模拟演示」角标** |
| F 收尾（20 秒） | 架构图 + 仓库地址 + 快速开始命令 | 端侧先看、云端再想、技能越用越熟；如实说明当前已实板与未接部分 | 仓库 README、docs | 页面 |

> 原则：实拍就标「实板实拍」，没接的东西就标「软件/模拟器验证」，不把舵机、底盘、实体灯剪进实机画面冒充。

## 明确砍掉、不占初审精力的部分

| 项目 | 初审处理 | 仓库里的状态 |
| --- | --- | --- |
| 底盘 / TB6612 / 红外避障 | 不接线、不拍实机 | 代码、单测、模拟器场景 7 保留；表单如实写「未上板」 |
| 云台舵机 | 不装、不校准，固定机位 | PWM 接口与配置已预留 |
| 灯光网关 / 实体灯 | 不接实体灯，不在实拍里演示闪灯 | `lamp.set` 与模拟器回路已通；网关待定 |
| 板端云端 TTS / ASR | 初审不接板上原生签名端点 | 播报走 PC 代理 VoxCPM2 → 板端 `speaker/play_wav`（已实板验证）；离线预录 WAV 兜底保留 |
| LoRA 微调 / 数据采集 | 初审不做 | 属加分项，留到留板之后 |

这些不是放弃，而是**先过初审拿留板时间**。通过初审后板子可免费留下，再按 `docs/chassis-wiring.png` 慢慢接，不必赶在 2027-01-04 前寄回。

## 三条硬验收怎么对上

| 官方要求 | 初审证据 |
| --- | --- |
| 硬件参与且模型贡献明确 | 实板摄像头取帧 → 真实 MiniCPM-V 输出证据区域 → 板载屏幕画红框/结果卡；实板屏幕 + MiniCPM-OCR 1.0 识别药盒 → 规则核验 → 红/绿卡 + VoxCPM2 播报 + 触摸确认落库；实板屏幕 + 扬声器完成播报。每一步由模型/技能输出决定，不是展示预装 App |
| 场景具体且结果可验证 | 找物：事件记录、关键帧、红框位置、重复执行一致；药盒防误服：拿错红屏拦阻、拿对绿屏确认写日志、超时/稍后不记已服药；提醒：技能 cron、调度器到点触发、屏幕、播报与日志；学习/回放：纠错来源、技能 diff、回放帧；再加模拟器 51 项验收 + 358 项单测 |
| 过程可查、材料可复现 | README 快速开始真跑过；配置样例、数据卡、模型卡、场景文档、原始录像与运行日志留档；仓库公开、无密钥 |
| 红线：仅 API 连通不算 | 视频核心镜头是「模型判断 → 屏幕/扬声器实际动作 → 事件落库」，API 只是中间一环 |

## 你只需要做这几件事

1. 给板子通电，让板子连上电脑热点或 USB 网口（我来测连通和启动服务）。
2. 把板子放在三脚架上，镜头对着桌面，桌上放手表充电器/充电线和几样杂物；药盒段再准备「藿香正气水」「非布司他」两个药盒（与已归档证据一致；也可用「维生素C」「布洛芬」或哑光纸/屏幕大字标签，字要大）。
3. 现场听一下板子扬声器能否听到 `med_reminder.wav`；如果声音太小，我换一条音量更大的预录音频。
4. 用手机或相机拍屏幕和板子；终端录屏/日志我来准备。

**不需要焊接，不需要碰 TB6612、电机线、红外或舵机。**

## 上板彩排命令（板子在线后执行）

板端（SSH）：

```bash
systemctl stop launcher
mkdir -p /root/audio /root/frames
# 把 firmware/assets/med_reminder.wav 拷到 /root/audio/，并同步 hal.py / harness_server.py / 板端 config.json
cd /root/xiaoman && python3 harness_server.py --config config.json --with-gate
```

PC 端：

```bash
export XIAOMAN_DEVICE_BACKEND=device
export XIAOMAN_DEVICE_ENDPOINT=http://10.102.168.1:8080   # 热点时改成板子的 192.168.137.x
python -m agent.cli doctor
curl http://10.102.168.1:8080/health
curl http://10.102.168.1:8080/gate/stats   # 门控诚实统计（已检查/通过/触发/分路命中/最后判定）
python -m agent.gate_eval --endpoint http://10.102.168.1:8080 --seconds 30 --report .tmp/gate_eval/report.json  # 门控 vs 全量上云采样
python -m agent.latency_eval --endpoint http://<板IP>:8080 --config config.json --vision --captures 3 --vision-repeats 3 --gate-seconds 10 --report .tmp/latency_eval/report.json  # 实板+真实视觉分段耗时
python -m agent.latency_eval --endpoint http://<板IP>:8080 --config config.json --ingest --captures 1 --ingest-repeats 3 --gate-seconds 0 --report .tmp/latency_eval/report_ingest.json  # 真实 Ingest.handle 接收复核耗时

# 实板提醒彩排
python -m agent.cli teach "每天早上 8 点提醒我吃药" --confirm --no-llm
python -m agent.cli run daily_med_reminder --now 2026-12-25T08:00:00
python -m agent.cli schedule --now 2026-12-25T08:00:00                 # 本地调度到点自动触发（同分钟去重；重复彩排加 --force）

# 实板找物彩排（固定机位 + 真实 MiniCPM-V + 屏幕红框 + 写事件）
python -m agent.board_demo --endpoint http://10.102.168.1:8080 --data-dir .tmp/board_demo

# 实板药盒 OCR 防误服彩排（拿错红屏拦阻 / 拿对绿屏 + 语音 + 触摸确认 + SQLite）
python -m agent.med_demo --endpoint http://10.102.168.1:8080 --expected 布洛芬 --dose 0.3g --data-dir .tmp/board_med --confirm-timeout 15

# 可选：药盒 OCR 批量评测（PC 端真实 MiniCPM-OCR，按清单多次试跑并输出分组准确率）
python -m agent.med_eval --manifest .tmp/med_eval/manifest.json --report .tmp/med_eval/report.json --min-accuracy 0.9
```

> 批量评测工具 `agent/med_eval.py` 已用合成标签真实调用验证：基线 2 盒 × 2 次 4/4 正确；多条件 2 盒 × 正常光/微暗光/轻微倾斜 × 2 次 12/12 正确、平均 2.42s/次（单次 0.92–10.65s）；真实药盒多光照/倾斜的清单待现场实拍补测。
>
> 药盒段 2026-12-25 已用真实 MiniCPM-OCR 1.0、VoxCPM2、板端屏幕/触摸/IMU 闭环验证：拿错（维生素C）红屏 + 语音拦阻并写 `med_mismatch`；拿对（布洛芬）绿屏 + 语音，左半「已服药」触摸 `(126,442)` 确认并写 `med`；8 秒超时写 `med_unconfirmed` 且不记已服药；真实摄像头无药盒时 OCR 返回 `![image]()`，已按 fail-safe 判 `uncertain` 红屏拦阻。右键「稍后提醒」与 IMU 轻敲已于 2026-12-25 晚实板确认（`(495,391)`、`acc_delta=0.336g`）。**当前板端 `audio_volume=20`（已开声且用户确认音量合适）。** 2026-12-26 药盒红/黄卡告警已接入 `notify.push`：拿错/无法确认推 `urgent` 红卡告警，核对通过但超时或「稍后提醒」推 `warn` 黄卡告警，绿卡确认不推；实板经 Server酱 推送 HTTP 200 且用户确认微信收到。药盒 OCR 改为整图 + 4 块裁切（中下带适配近景），`_extract_json` 可修复缺逗号/冒号/换行等坏 JSON；找物四角复核改为四角全查并按目标关键词与置信度选最佳候选。 找物 `board_demo` 现在会续用已纠错的最新版技能（不回退到 v1），执行后写回自评；若首次执行自评未达成功且触发升版，会自动加载新版技能再重试一次（默认 `--max-retries 1`，`--max-retries 0` 关闭；最终执行与自评都为 `success` 才返回 0），纠错后重跑可看到技能版本与事件实体沿用新目标。 `GET http://<板IP>:8080/gate/stats` 可查端侧门控诚实统计（已检查/通过/触发/分路命中/最后判定），演示「端侧先看」时可直接投屏；`agent.gate_eval` 可把窗口内检查帧数与事件包折算成全量上云对比（实板静止 30.2s：139 帧 / 0 事件包；累计 5048 帧 / 4 事件包，报告 `demo/gate-eval-20261225-*.json`）。`agent.latency_eval` 实板分段实测：`/health` 0.019s、取帧含下载 0.063s、门控 4.62 帧/秒、真实 `MiniCPM-V-4.7-1B` 复核均值 1.128s（3 次 0.918–1.470s），取帧+复核 1.191s；接收复核 `Ingest.handle` 2.127s（3 次 1.078–3.731s，3 次 `normal/info` 并落通知），取帧+接收复核 2.186s（不含板端 HTTP 上传、规划/屏幕/播报；报告 `demo/latency-eval-20261225.json`、`demo/latency-eval-20261225-ingest.json`）。

> 找物彩排默认只做「取帧 → 视觉结论 → 屏幕红框结果卡 → 事件入库」，不把动态播报放进技能，避免板端未配 `tts_url` 时整条流程降级；播报由吃药提醒的离线语音承担。若之后配好了与 `prerecorded_tts` 匹配的固定短语，可再加 `--speak-text "……"`。

## 时间安排

| 日期 | 要做的事 |
| --- | --- |
| 12-24（今天） | 文档、分镜、表单口径改成低硬件初审版；检查测试仍全绿 |
| 12-25（今天） | 已验证 VoxCPM2 上板播报、药盒防误服闭环（红/绿卡、触摸确认、SQLite）；继续彩排：吃药提醒出声、固定机位找物红框、纠错/回放 |
| 12-26 | 已验收 Server酱手机推送与药盒红/黄卡告警；实拍 A/B/C + 录屏 D；每段拍两遍留备份 |
| 12-27 ~ 12-28 | ✅ 12-27 完成 2:37 预演草稿（`docs/assets/initial-review-draft.mp4`）；12-27~28 实板复测药盒红卡/绿卡并归档证据 `demo/board-evidence-20261228/`；剩现场实拍（手机拍屏/扬声器/终端）与最终字幕角标替换 |
| 12-29 ~ 12-31 | 现场实拍替换未完成；已备好 B 站投稿包与文档 |
| 2027-01-01（今天） | ✅ 实板跑通隔天提醒 + 确认拍照留证并归档证据 `demo/board-evidence-20270101/`；全量 358 项单测通过；**尽快填表投初审版（避免拖过 01-04 借用期）** |
| 投稿后 ~ 01-04 | 2 个工作日后查初审结果，通过即确认留板；补拍手机拍屏/扬声器实拍替换草稿第 3–5 段 |
| 01-04 后 | 留板成功再逐步接底盘/舵机/灯；01-15 前可交更完整终版 |

## 失败兜底

- 板子临时连不上：先用模拟器录屏 + 字幕「模拟器演示」占位，板子恢复后补拍 A/B。
- 扬声器现场听不见：B 段改为屏幕 + 字幕，并如实写「播报通路已测，现场音量待调」。
- 真实模型找物失败：换回之前板端实测过的目标与机位；实在不行用已落盘的实板帧做「识别结果展示」，并注明是复测。
- PC 端纠错/回放失败：降级为模拟器场景 6 展示，字幕标注「模拟器演示」。
