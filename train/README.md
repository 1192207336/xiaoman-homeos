# train/ · 微调、量化、评测（W3）

**目前是空的：没有数据、没有脚本、没有权重。** 这里是 W3 的落点，不要在这里放占位脚本。

## 计划内容

| 内容 | 说明 |
| --- | --- |
| `data/` | 自建家庭异常场景数据（脱敏后）与标注；原始家庭视频不进仓库 |
| `lora/` | MiniCPM-V LoRA / QLoRA 训练配置与脚本（3090） |
| `quant/` | 端侧模型量化与部署脚本（MaixHub 工具链，算子支持待确认） |
| `eval/` | 固定 300 张测试集上的评测：异常召回率、误报率、证据区域 IoU |
| `bench/` | 板上 benchmark：NPU 帧率、功耗、门控触发率与上传占比 |

## 采集前必须确认

1. 数据与权重的许可边界（`docs/open-questions.md` 第 4 项）。
2. 量化工具链支持的算子、输入尺寸与模型格式（第 12 项）。
3. 采集规范：只用本人或已授权环境，清场避免他人入镜，人脸 / 地址 / 单号按 `docs/data-card.md` 的规则脱敏。

## 与 Agent 的接口

训练好的模型通过 OpenAI 兼容端点或本地 vLLM 接入，配置写在 `config.json`（或 `XIAOMAN_LLM_*` 环境变量）里，Agent 侧不需要改代码：

```json
{"llm": {"backend": "openai_compat", "base_url": "http://127.0.0.1:8000/v1",
         "model": "MiniCPM5-15B", "vision_model": "MiniCPM-V-4.7", "ocr_model": "MiniCPM-OCR"}}
```

端侧模型部署后接 `firmware/hal.py` 的 `MaixHAL.detect`，门控从两路投票升到三路。
