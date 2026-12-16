# train/ · 数据、微调、量化、评测

**目前没有数据、脚本和权重。** 官方说明模型全部走官方 API、无需在设备上部署，所以这里从必需路径降为**加分项**；规范和目录先定好，采到数据就能直接开工。原始家庭视频不进仓库。

## 采集与标注规范 v1（2026-12-16 定）

目标：**训练 800 张 + 固定测试 300 张**（测试集只评测、不进训练），覆盖 `living / kitchen / door / table` 四个机位。

### 目录与命名

```
train/
  data/
    images/<preset>/<preset>_<4位序号>.jpg   # 640×480，已脱敏、已去 EXIF
    annotations/train.jsonl
    annotations/test.jsonl
    labels.txt
  lora/    miniCPMV-4.7 QLoRA 配置与脚本（3090）
  quant/   MaixHub 导出与打包脚本
  eval/    固定测试集评测：异常召回率、误报率、证据区域 IoU
  bench/   板上实测：NPU 帧率、功耗、门控触发率与上传占比
```

### 采集要求

1. **只用本人或已授权环境**；开拍前清场，避免他人入镜；不拍证件、钥匙、真实快递面单。
2. 每机位覆盖：正常（空房间/日常陈设）≥ 60%、异常/事件（下表）≥ 40%；包含早/中/晚三种光照、开灯/关灯、有人经过/无人。
3. 异常用安全方式摆拍或模拟：香薰/水汽模拟烟雾，水杯打翻用干布+水渍，门窗开闭，快递盒摆拍，物品移位/藏放。
4. 每个事件拍 3–5 张连拍（模拟门控 burst），方便评测证据区域稳定性。
5. 原图存本地不删；入库前跑脱敏脚本（W3 写）：人脸模糊、面单/药盒文字遮挡或马赛克、去除 EXIF 定位。

### 标注格式（JSONL，每行一张）

```json
{"file": "images/kitchen/kitchen_0007.jpg", "preset": "kitchen", "abnormal": true,
 "kind": "gas", "evidence": [[210, 160, 420, 380]], "note": "水汽模拟烟雾"}
```

| 字段 | 说明 |
| --- | --- |
| `file` | 相对 `train/data/` 的图片路径 |
| `preset` | 机位：`living / kitchen / door / table` |
| `abnormal` | 是否需要告警复核（布尔）；正常样本也要标，用于测误报 |
| `kind` | 标签类别，见下表；正常样本填 `normal` |
| `evidence` | 证据区域列表 `[x1, y1, x2, y2]`（像素，可多个）；无可框区域留空数组 |
| `note` | 可选，拍摄说明 |

### 标签类别

| kind | 含义 | 典型场景 |
| --- | --- | --- |
| `normal` | 无异常 | 日常陈设 |
| `gas` | 烟雾/燃气异常（模拟） | 场景 3、场景 5 的 `when` 条件 |
| `water` | 漏水/水杯未收 | 场景 1 |
| `package` | 快递包裹 | 场景 1 |
| `door` | 门窗未关/异常开闭 | 场景 2 |
| `person` | 有人/陌生人入镜（脱敏后） | 场景 3 |
| `item` | 被问及物品的位置（护照、药盒等，文字需遮挡） | 场景 4 回溯 |

### 评测指标（固定测试集 300 张）

| 指标 | 定义 | 目标（先定基线再看） |
| --- | --- | --- |
| 异常召回率 | `abnormal=true` 中被判为异常的占比 | ≥ 0.90 |
| 误报率 | `abnormal=false` 中被判为异常的占比 | ≤ 0.10 |
| 证据区域 IoU | 预测框与标注框最大 IoU（有 evidence 的样本） | ≥ 0.50 |
| 门控触发率 | 端侧触发上传帧数 / 总帧数（板上 bench） | 目标 ≤ 10% |

评测脚本产出 `eval/report.md`：按 kind 分列的召回/误报、混淆计数、失败样例缩略图；固定随机种子，同一份测试集不换。

## 采集前必须确认

1. 数据与权重的许可边界（`docs/open-questions.md` 第 4 项）：代码 Apache-2.0、数据拟 CC BY 4.0、权重遵循 MiniCPM 系列条款。
2. 量化工具链支持的算子、输入尺寸与模型格式（第 12 项）。
3. 人脸 / 地址 / 单号按 `docs/data-card.md` 的规则脱敏。

## 与 Agent 的接口

训练好的模型通过 OpenAI 兼容端点或本地 vLLM 接入，配置写在 `config.json`（或 `XIAOMAN_LLM_*` 环境变量）里，Agent 侧不需要改代码：

```json
{"llm": {"backend": "openai_compat", "base_url": "http://127.0.0.1:8000/v1",
         "model": "MiniCPM5-15B", "vision_model": "MiniCPM-V-4.7", "ocr_model": "MiniCPM-OCR"}}
```

端侧模型量化后放到板上，填 `firmware/config.json` 的 `detect_model`（`detect_backend` 选 `yolov5 / yolo11 / yolov8`），门控第三路即从「未配返回 0」升为真实置信度。
