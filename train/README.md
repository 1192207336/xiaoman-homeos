# train/ · 数据、微调、量化、评测

**工具链已就绪，但目前没有真实数据、权重和训练好的模型。** 官方说明模型全部走官方 API、无需在设备上部署，所以这里从必需路径降为**加分项**；标注规范、校验/统计/切分/SFT 导出、脱敏去 EXIF、预测与评测脚本已实现并通过 33 项单测（`tests/test_train_dataset.py` 15 项 + `tests/test_train_eval.py` 18 项）。剩下必须人工的只有：本人环境采集（800+300）与许可确认、在 3090 上跑 LoRA、量化后上板评测。原始家庭视频不进仓库。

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
5. 原图存本地不删；入库前跑脱敏脚本 `python -m train.sanitize`：按标注 `redact` 框马赛克/模糊、可选 `--auto-face` 自动遮挡人脸、统一去除 EXIF 定位，且拒绝覆盖原图。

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
| `redact` | 可选，脱敏区域列表 `[x1, y1, x2, y2]`（像素，人脸/面单/药盒文字等）；脱敏后自动从标注中移除 |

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

### 工具链（2026-12-25 已实现）

全部只用标准库 + Pillow（`--auto-face` 另需 `opencv-python` 与 `numpy`），Windows / Linux 均可跑；命令均在仓库根执行，输出 UTF-8。

```bash
# 1) 脱敏：原图（train/data_raw/images/<preset>/...）→ 入库（train/data/images/...），去 EXIF
python -m train.sanitize --annotations train/data_raw/labels.jsonl \
  --src-root train/data_raw --dst-root train/data --method mosaic \
  [--auto-face] --out-annotations train/data/annotations/all.jsonl

# 2) 校验（字段/坐标/重复 file；--check-images 再查图片存在、可读、框不超尺寸）
python -m train.dataset validate --annotations train/data/annotations/all.jsonl \
  --data-root train/data --check-images
python -m train.dataset stats --annotations train/data/annotations/all.jsonl

# 3) 固定切分 800 训练 + 300 测试（按 preset×kind 分层、确定性种子，同一份输入结果一致）
python -m train.dataset split --annotations train/data/annotations/all.jsonl \
  --test-size 300 --seed 42 \
  --train-out train/data/annotations/train.jsonl \
  --test-out train/data/annotations/test.jsonl

# 4) 导出 SFT 中间格式（分析 evidence 像素框 → 归一化 xywh，供 LoRA 脚本改造）
python -m train.dataset sft --annotations train/data/annotations/train.jsonl \
  --data-root train/data --out train/lora/sft_train.jsonl

# 5) 预测：逐张调用视觉裁判（默认读 config.json / XIAOMAN_LLM_*），单张失败只记 error
python -m train.predict --annotations train/data/annotations/test.jsonl \
  --data-root train/data --output train/eval/preds-baseline.jsonl --dry-run
python -m train.predict --annotations train/data/annotations/test.jsonl \
  --data-root train/data --output train/eval/preds-baseline.jsonl [--resume] [--limit N]

# 6) 评测：recall / FPR / 证据框 IoU、按 kind 拆解、失败样例表
python -m train.evaluate --annotations train/data/annotations/test.jsonl \
  --predictions train/eval/preds-baseline.jsonl \
  --report train/eval/report.md --json train/eval/result.json \
  --name "基线 MiniCPM-V" [--strict]
```

- 脱敏：`mosaic`（默认）或 `blur`；`redact` 框与 `--auto-face` 检测框都做遮挡；输出统一重建像素后另存 JPEG，不携带 EXIF/元数据；源与目标同路径直接报错。
- 切分：每个 `(preset, kind)` 至少 1 张进测试集，其余按组内样本量比例分配，组内按 `file` 排序后用种子洗牌；`test_size=300` 时输出恰好 300 张且与训练集不重叠；题目/类别集变了就换种子并重新冻结测试集。
- 预测记录字段：`{file, preset, kind, conclusion, confidence, inconclusive, abnormal, evidence: [[x1,y1,x2,y2]...] 像素坐标, labels, latency_s, error}`；模型返回的归一化 xywh 证据框转像素 xyxy；`inconclusive=true` 不计异常；`--resume` 跳过已写 `file` 续跑。
- 评测：`recall = TP/(TP+FN)`、`FPR = FP/(FP+TN)`；证据框 IoU 只统计 GT 带框的异常样本，预测无框记 0；任一指标缺分母（如测试集没有正常样本）视为未达标；报告含混淆计数、分类别表、前 50 条失败样例（缩略图待接入）。
- 单测：`python -m unittest discover -s tests -p "test_train_*.py"`（33 项，不调用外网）。

### 评测指标（固定测试集 300 张）

| 指标 | 定义 | 目标（先定基线再看） |
| --- | --- | --- |
| 异常召回率 | `abnormal=true` 中被判为异常的占比 | ≥ 0.90 |
| 误报率 | `abnormal=false` 中被判为异常的占比 | ≤ 0.10 |
| 证据区域 IoU | 预测框与标注框最大 IoU（有 evidence 的样本） | ≥ 0.50 |
| 门控触发率 | 端侧触发上传帧数 / 总帧数（板上 bench） | 目标 ≤ 10% |

评测脚本产出 `eval/report.md`：按 kind 分列的召回/误报、混淆计数、失败样例（缩略图暂未生成）；固定随机种子，同一份测试集不换。`python -m train.evaluate --strict` 在任一指标未达标时返回退出码 1，可直接接 CI 或训练脚本。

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
