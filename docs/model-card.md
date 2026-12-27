# 模型卡

## 模型承担的角色

| 角色 | 模型 | 当前实现 | 说明 |
| --- | --- | --- | --- |
| 规划与工具调用 | `MiniCPM5-15B-A2.5B` | `OpenAICompatClient`（+ MAP 设备签名）/ `ScriptedClient`（离线替身） | 2026-12-21 真实 API 对话与 `tool_calls` 解析已验证；离线替身只按脚本吐工具调用，**不模拟模型能力** |
| 场景理解与异常复核 | `MiniCPM-V-4.7-1B`（可选 `MiniCPM-V-4.7-35B-A3B`） | `LLMCloud` / `SimCloud`（带像素校验） | 2026-12-21 真实调用返回 JSON 复核与 evidence；全图无有效框或 inconclusive 时四角都裁开放大 2 倍重问，按证据标签命中原问题关键词、结论文本、置信度选最佳候选并映射回原图（实测找回贴左下角的剃须刀；2026-12-26 改为四角全查，避免首个误命中挡住其他边缘目标）；替身读世界状态并逐帧比对，真实模型的证据区域不做像素校验 |
| 票据字段抽取 | `MiniCPM-OCR-1.0` | `LLMCloud` | 2026-12-21 真实调用返回纯文本键值行；2026-12-25 药盒探针实测常返回 Markdown 标题 + `字段：值` 行，`agent/cloud.py` 兼容 JSON、键值行与药盒标题兜底（标题映射为药名），入库前经 `agent/privacy.py` 脱敏；2026-12-25 增加整图 + 多裁切（中间/中下/中带/中下带）全问并按剂型/长度/非空字段选优，2026-12-26 实拍近景稳定读出「非布司他片」；`_extract_json` 加固括号配平与缺逗号/冒号/串内换行/尾逗号等坏 JSON 修复 |
| 语音交互 / 播报 | `VoxCPM2` / `MiniCPM-o-4.5-Realtime` | `LLMCloud`（PC 代理）/ 板端预录兜底 | 2026-12-25 实板验证：`VoxCPM2` 经 PC 代理合成 WAV 并下发板端 `speaker/play_wav` 播放，失败退回预录/板端 TTS；板端原生 `tts_url` / `asr_url` 仍为 plain Bearer，`MiniCPM-o-4.5-Realtime` 与 ASR 未接 |
| 端侧关键事件预筛 | 板上预装 YOLO11n（`/root/models/yolo11n.mud`，可选 `yolov5s.mud`） | `MaixHAL.detect` | 2026-12-21 实板加载与 `detect()` 跑通（镜头被保护膜挡住时 0 检出）；不够再自训 |
| 记忆检索嵌入 | 待定（bge-small 之类） | `HashEmbedder`（本地字符 n-gram，384 维） | 够排先后，不是语义模型；换模型只需实现 `Embedder` |

## 接入方式（2026-12-21 已接通官方 API）

官方把 MiniCPM 全系列以 **OpenAI 兼容 API** 开放，松果 CAM **绑定设备、领取体验额度后即可调用，不需要在设备上部署模型**。MAP 平台：https://platform.modelbest.cn/ ；模型 API：`https://api.modelbest.cn/v1`。

2026-12-21 已完成设备绑定，平台 `/v1/models` 返回 10 个模型：`MiniCPM5-15B-A2.5B`、`MiniCPM5-2B`、`MiniCPM5-1B`、`MiniCPM-V-4.7-1B`、`MiniCPM-V-4.7-35B-A3B`、`MiniCPM-OCR-1.0`、`MiniCPM-OCR-Jev`、`VoxCPM2`、`MiniCPM-o-4.5-Realtime`、`minicpm-o5-realtime`。

设备级 key 每个请求都要带 RFC 9421 签名头（`Signature-Input` / `Signature`，P-256，覆盖 method/authority/path/query/authorization 与 POST 的 content-type/content-digest）。适配实现在 `agent/llm/map_sign.py`，已接进 `OpenAICompatClient`；`llm.map_state_dir` 指向本机私有的绑定目录（`binding.json` + `device_p256.pem`，不入库）。普通账号 key / 本地 vLLM 不设 `map_state_dir`，仍走 `Authorization: Bearer`。`llm.base_url` 既可填 MAP，也可填本地 vLLM。体验额度的配额、并发与限流仍待确认（`docs/open-questions.md` 第 1 项），所以 `daily_call_budget` 先按保守值 200 保留。

## 接口约定

- 大脑走 OpenAI 兼容端点：`llm.base_url` + `llm.model`，工具调用用 `tools` 字段；视觉用 `chat_vision`（图片以 data URL 传）。普通端点用 `llm.api_key`，MAP 设备绑定用 `llm.map_state_dir`（设备级签名）。
- 视觉复核必须返回 JSON：`conclusion` / `description` / `abnormal` / `confidence` / `inconclusive` / `evidence[{label, bbox}]`；解析失败抛 `ToolError`，由 Planner 重试或降级。
- **边缘/暗目标自动裁剪复核**：全图结果没有 4 元 bbox 证据（或 `inconclusive=true`）时，`LLMCloud` 依次裁出左下/右下/左上/右上四个角块（各占 55%×55%，放大 2 倍）重问，命中则把局部 bbox 映射回原图并替换结论/证据，结果带 `recheck` 字段（`triggered`/`hit`/`region`/`regions_tried`）；四次都没命中则保留原结论并记 `recheck.hit=false`。缺 Pillow 或帧不可读时跳过，不影响首轮结论。
- OCR 优先按 `{"fields": {...}}` 解析；`MiniCPM-OCR-1.0` 实测返回纯文本 `字段：值` 行或 Markdown 标题（如 `## 布洛芬缓释胶囊`）+ 键值行，`agent/cloud.py` 在后备解析中提取键值行，并在 `doc_type="medicine"` 时把首个标题/首行纯文本作为「药名」，同样经 `agent/privacy.py` 脱敏。画面里没有的字段不许编造。
- 真实模型的证据区域不做像素校验，标 `verified: None`；只有模拟器替身会逐帧比对颜色。**投稿时不能把替身的校验结果说成模型能力。**

## 微调计划（W3，未开始 · 已从必需降为加分项）

- 目标：MiniCPM-V 在家庭异常场景（遮挡、弱光、水渍、烟雾模拟、快递面单）上的判断与证据区域质量。
- 方法：LoRA / QLoRA，冻结视觉塔；数据自建并脱敏（见 `docs/data-card.md`）。
- 评测：固定 300 张测试集，报告异常召回率、误报率、证据区域 IoU 相对基座的变化；端侧另测 NPU 延迟与功耗。
- 定位变化：官方 API 免部署 + 板上预装 Pose/YOLO 之后，微调不再是链路成立的前提，而是「本地模型贡献」这一加分项。时间不够时优先保官方链路。

## 指标现状

**完整告警端到端延迟（触发→上传→复核→通知→播报）与云台到位时间目前没有实测。** 计划书里的数字都是目标值：上传帧占比 <1%、告警延迟 <5s、单次云台转动 1.5s 内到位、每日云端调用上限 200。演示里出现的耗时（如「告警延迟 0.0xx s」）是模拟环境的墙钟时间，不能当设备性能引用。

2026-12-25 实板分段实测（`agent.latency_eval.py --vision`，板端 harness + 真实 `MiniCPM-V-4.7-1B`，报告 `demo/latency-eval-20261225.json`）：

- `/health`（PC↔板 HTTP 往返）：均值 0.019s（3 次，0.005–0.026s）；
- `camera.capture`（板端取帧 + 关键帧下载到 PC）：均值 0.063s（3 次，0.041–0.083s）；
- 端侧门控检查速率：4.62 帧/秒（10.1s 窗口检查 47 帧、passed 0、触发 0，`interval_s=0.2`；静止桌面）；
- `vision.judge`：均值 1.128s（3 次：1.470 / 0.995 / 0.918s，3/3 带 bbox 证据、未触发裁剪复核）；同一窗口前一次单独测量 2.855s（触发四角裁剪复核并命中），说明是否裁剪复核会明显影响耗时；
- 取帧+视觉复核合计 1.191s（**不含**模型规划、屏幕显示与播报）；OCR 单次已在药盒评测中测得 0.92–10.65s（见下）；均不能直接当作完整告警端到端延迟。
- 事件包接收复核 `Ingest.handle`（`agent.latency_eval.py --ingest`，临时数据目录：包校验→帧落盘→真实 `MiniCPM-V-4.7-1B` 复核→`notify.push`→`ingest.jsonl`）：均值 2.127s（3 次：1.571 / 1.078 / 3.731s，3 次均 `normal`/`info` 并落通知），取帧+接收复核合计 2.186s（**不含**板端 HTTP 上传、规划、屏幕与语音确认；报告 `demo/latency-eval-20261225-ingest.json`）。

端侧门控目前只有短窗实板采样：静止桌面 30.2s 检查 139 帧、0 事件包；累计快照 5048 帧 / 4 事件包（`agent/gate_eval.py`，`demo/gate-eval-20261225-*.json`），只说明本机静止场景的拦截，不等于全场景上传帧占比。

2026-12-21 官方 API 真实调用记录（功能连通性，不是性能数字）：

- `GET /v1/models`（设备 P-256 签名）返回 10 个模型；
- `MiniCPM5-15B-A2.5B` 对话返回中文回复；带工具定义请求返回可解析的 `tool_calls`；
- `MiniCPM-V-4.7-1B` 对合成场景返回符合 JSON 契约的复核结果（含 4 项 evidence）；
- `MiniCPM-OCR-1.0` 对合成票据返回纯文本键值行，经兜底解析与脱敏得到 `收件人：张*`、`电话：138****1234`、`房间：厨房`；
- 2026-12-25 药盒标签探针（640×480 布洛芬/维生素C）：真实调用约 1.4–4.6s，解析出 `药名/规格/用法用量` 三字段；布洛芬命中规则 `match`，维生素C 判 `mismatch` 并被红屏 + 语音拦阻；
- 2026-12-25 药盒 OCR 批量评测（`python -m agent.med_eval --manifest .tmp/med_eval/manifest.json --report .tmp/med_eval/report.json`，合成标签布洛芬/维生素C 各 2 次）：真实 `MiniCPM-OCR-1.0` 4/4 正确（`match` 2/2、`mismatch` 2/2），平均 3.81s/次，OCR 异常 0；
- 2026-12-25 多条件批量评测（合成标签 2 盒 × 正常光/微暗光/轻微倾斜 × 2 次，共 12 次；清单 `manifest_conditions.json`）：12/12 正确（`match` 6/6、`mismatch` 6/6；三条件各 4/4），平均 2.42s/次，单次 0.92–10.65s，OCR 异常 0；真实药盒与真实拍摄条件待补测；
- 以上全部通过 `OpenAICompatClient` 的设备签名通道（`agent/llm/map_sign.py`）完成。

上板后要补的实测清单见 `docs/tasks.md` W2 与 `firmware/README.md`。
