# 模型卡

## 模型承担的角色

| 角色 | 计划模型 | 当前实现 | 说明 |
| --- | --- | --- | --- |
| 规划与工具调用 | MiniCPM5-15B | `ScriptedClient`（离线替身）/ `OpenAICompatClient` | 替身只按脚本吐工具调用，**不模拟模型能力**；接上真实端点后走同一条闭环 |
| 场景理解与异常复核 | MiniCPM-V 4.7 | `SimCloud`（带像素校验）/ `LLMCloud` | 替身读世界状态并把证据区域拿回合成帧比对；真实模型按 JSON 契约返回 |
| 票据字段抽取 | MiniCPM-OCR | 同上 | 入库前经 `agent/privacy.py` 脱敏 |
| 语音交互 / 播报 | MiniCPM-o / VoxCPM2 | 无 | 板上硬件确认有双麦 + 板载功放 + 1W 扬声器，MaixPy 侧接口未实测；Agent 侧按失败降级 |
| 端侧关键事件预筛 | 板上**出厂预装**的 Pose / YOLO（AX630C NPU）→ 不够再自训 | 无（`MaixHAL.detect` 恒 0） | 官方说明预装了传统算法，第三路投票大概率不必自训模型；接口实测前门控退化为「运动 + 声音/IMU」两路投票 |
| 记忆检索嵌入 | 待定（bge-small 之类） | `HashEmbedder`（本地字符 n-gram，384 维） | 够排先后，不是语义模型；换模型只需实现 `Embedder` |

## 接入方式（2026-12-14 按官方说明修正）

官方把 MiniCPM 全系列（MiniCPM5-15B-A2.5B、MiniCPM-V 4.7、MiniCPM-OCR、MiniCPM-o 内测、VoxCPM2）以**OpenAI 兼容 API** 开放，松果 CAM **绑定设备、领取体验额度后即可调用，不需要在设备上部署模型**。MAP 平台：https://platform.modelbest.cn/

因此本项目的主链路是「板上采集与门控 → 官方 API 理解与规划」，自建推理服务只是备选：`llm.base_url` 既可以填 MAP，也可以填本地 vLLM。体验额度的配额、并发与限流仍待确认（`docs/open-questions.md` 第 1 项），所以 `daily_call_budget` 先按保守值 200 保留。

## 接口约定

- 大脑走 OpenAI 兼容端点：`llm.base_url` + `llm.api_key` + `llm.model`，工具调用用 `tools` 字段；视觉用 `chat_vision`（图片以 data URL 传）。
- 视觉复核必须返回 JSON：`conclusion` / `description` / `abnormal` / `confidence` / `inconclusive` / `evidence[{label, bbox}]`；解析失败抛 `ToolError`，由 Planner 重试或降级。
- OCR 必须返回 `{"fields": {...}}`；画面里没有的字段不许编造。
- 真实模型的证据区域不做像素校验，标 `verified: None`；只有模拟器替身会逐帧比对颜色。**投稿时不能把替身的校验结果说成模型能力。**

## 微调计划（W3，未开始 · 已从必需降为加分项）

- 目标：MiniCPM-V 在家庭异常场景（遮挡、弱光、水渍、烟雾模拟、快递面单）上的判断与证据区域质量。
- 方法：LoRA / QLoRA，冻结视觉塔；数据自建并脱敏（见 `docs/data-card.md`）。
- 评测：固定 300 张测试集，报告异常召回率、误报率、证据区域 IoU 相对基座的变化；端侧另测 NPU 延迟与功耗。
- 定位变化：官方 API 免部署 + 板上预装 Pose/YOLO 之后，微调不再是链路成立的前提，而是「本地模型贡献」这一加分项。时间不够时优先保官方链路。

## 指标现状

**目前没有任何实测指标。** 计划书里的数字都是目标值：上传帧占比 <1%、告警延迟 <5s、单次云台转动 1.5s 内到位、每日云端调用上限 200。演示里出现的耗时（如「告警延迟 0.0xx s」）是模拟环境的墙钟时间，不能当设备性能引用。

上板后要补的实测清单见 `docs/tasks.md` W2 与 `firmware/README.md`。
