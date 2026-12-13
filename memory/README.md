# memory/ · 事件记忆库

计划书把「事件库与检索」单列成一个目录。实现放在 `agent/memory.py`（与 Planner、问答在同一个包里，避免跨包循环依赖），运行时数据落在 `data/`：

| 内容 | 位置 |
| --- | --- |
| 事件库（SQLite） | `data/events.db` |
| 关键帧 | `data/frames/` |
| 执行日志 | `data/runs/` |

## 表结构

- `events`：时间、日期、房间、类别、实体、结论、置信度、技能 id、运行结果、关键帧路径、证据 bbox、脱敏后的 OCR 文本
- `entities`：事件 ↔ 实体多对多，用于「我护照放哪了」这类实体定位
- `embeddings`：事件向量（`HashEmbedder`，384 维 float32）

## 检索

`EventStore.retrieve(query, now, top_k, room)`：时间解析 → 语义 Top-K → 时间衰减（半衰期 7 天）与房间过滤重排。

`agent/qa.py` 的问答在此之上加两条约束：实体命中直接取最后一次检出；没有时间词也没有实体命中时，问句必须真的提到记录内容，否则回答「没有找到相关记录」。

## 查看与删除

```bash
python -m agent.cli events --limit 20     # 看事件与统计
```

删除接口在库里（`delete_room` / `delete_range` / `clear`），实体与向量随事件级联清理；数据与脱敏规则见 `docs/data-card.md`。
