# 任务与进度

周期 2026-12-12 → 2027-01-15（板子最后寄出 2027-01-08）。今天是 2026-12-13，W1。
策略不变：**先做不依赖板子的部分，板到即集成。**

状态：✅ 已完成 ｜ 🟡 进行中 ｜ ⏳ 待板到货 ｜ ⬜ 未开始

## W1 · 12-12 ~ 12-18

| 任务 | 状态 | 落点 |
| --- | --- | --- |
| 报名与借板申请 | ⬜ | 官方入口见 `docs/plan.md` 附录 B |
| 仓库初始化、许可、目录结构 | ✅ | `LICENSE` `.gitignore` `requirements.txt` `config.example.json` |
| Agent 骨架（规划闭环、工具白名单、安全约束） | ✅ | `agent/planner.py` `agent/tools/` `agent/config.py` |
| 模拟器与四个场景端到端 | ✅ | `sim/` `python -m sim.run_scenarios`（验收 28/28） |
| 技能库 MVP（教学、校验、版本、回滚、导入导出） | ✅ | `agent/teach.py` `agent/skills.py` `skills/*.yaml` |
| 记忆库 MVP（时间+向量+实体检索、脱敏、可删） | ✅ | `agent/memory.py` `agent/qa.py` `agent/privacy.py` |
| 自评与技能自演化闭环 | ✅ | `agent/review.py`（模拟器内验证升版与回滚） |
| 端侧门控与云台逻辑 | ✅ | `firmware/gating.py` `firmware/ptz.py`（有单测） |
| 板端工具服务与契约 | ✅ | `firmware/hal.py` `firmware/harness_server.py` `tests/test_device_contract.py` |
| 独立单测套件 | ✅ | `python -m unittest discover -s tests`（80 项） |
| 采集 800 张并定标注规范 | ⬜ | `train/README.md` 待补 |
| API 打通（真实模型端点） | ⬜ | 接口已留：`config.json` 或 `XIAOMAN_LLM_*` |
| 初审材料初稿 | 🟡 | `docs/plan.md` 第 12 节表单草稿 |

## W2 · 12-19 ~ 12-25

| 任务 | 状态 | 备注 |
| --- | --- | --- |
| 板到货 3 天内联调（系统、Harness、屏幕、麦、扬声器、PWM 云台） | ⏳ | 逐步清单见 `firmware/README.md`；`MaixHAL` 未在板上验证 |
| 舵机限位与机位校准 | ⏳ | 校准后改 `firmware/config.json` 的 `presets` 与 `ptz.py` 限位 |
| 端侧模型部署 v1 | ⬜ | 部署后接 `MaixHAL.detect`，门控从两路投票升到三路 |
| 场景 1、4 上板跑通 | ⏳ | 切换：`XIAOMAN_DEVICE_BACKEND=device XIAOMAN_DEVICE_ENDPOINT=http://<板IP>:8080` |
| 端侧事件包 → Agent 的接收端 | ✅ | `agent/ingest.py`（`POST /ingest`）+ `tests/test_ingest.py`；板上把 `upload_url` 指到 `http://<PC>:8090/ingest` |
| 板端语音与 PMOD IO | ⬜ | `MaixHAL` 里抛 `HALNotReady`，Agent 侧已按失败降级处理 |
| 12-23 提交初审版 | ⬜ | 含硬件演示；26 日未过初审则转 1 月 6 日拍摄、8 日前寄回 |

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
| 按窗口寄回或确认留板 | ⬜ | 最后寄出日 2027-01-08 |

## W5 · 01-09 ~ 01-15

| 任务 | 状态 | 备注 |
| --- | --- | --- |
| 终版投稿、补充材料、按反馈修订 | ⬜ | 1 月 15 日前提交 |

## 本仓库已知的工程债

1. `MaixHAL` 全部按 MaixPy v4 文档写，未在实板跑过；PWM 引脚与通道需按丝印核对（MaixCAM 上 WiFi 占 SDIO1，官方提示 PWM4~9 不建议用）。
2. 端侧事件包没有 Agent 侧接收端，事件驱动链路目前只在模拟器里闭环。
3. 板端语音（`speaker.speak` / `mic.listen`）与 PMOD IO 未接 SDK。
4. 真实模型的证据区域不做像素校验（`verified: None`），只有模拟器的替身会逐帧比对；上板后如需强校验要另做。
5. 记忆检索用本地字符 n-gram 嵌入，够排先后但不是语义模型；换 bge-small 只需实现 `Embedder`。
6. 采集数据、LoRA、量化、评测脚本都还没有（`train/` 目前只有说明）。
