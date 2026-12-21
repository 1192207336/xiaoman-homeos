"""回溯问答：把「看见」变成有据可查的回答。

回答必须附证据卡。有大模型时由模型组织措辞，模型不可用时用模板直接引用
检索到的记录——两种情况答案都来自事件库，不是生成出来的。
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, List, Optional

from .memory import EventStore
from .replay import build_replay
from .tools.builtin import PRESET_LABELS

# 问句里的功能字/疑问字，不算「提到了这件事」
_QUESTION_CHARS = set("我你他她的了是在有没不也就都和与或及把被让给到去来回看找放说问请帮能会要可还"
                      "这那哪什怎谁几多少为因所如果但而更最很太真好坏大小上下里外前后左右吗呢吧啊哦嗯")


def _mentions(question: str, card: Any) -> bool:
    """问句是否真的提到了这张卡的内容；没提到就不该拿它作答。"""
    text = " ".join([card.summary, card.entity, card.kind, card.room,
                     PRESET_LABELS.get(card.room, "")])
    return any(ch in text for ch in set(question)
               if ch.strip() and ch not in _QUESTION_CHARS)


def answer(question: str, memory: EventStore, llm: Any = None, now: Optional[datetime] = None,
           top_k: int = 3) -> Dict[str, Any]:
    now = now or datetime.now()
    entity = memory.find_entity(question)
    card = memory.last_seen(entity, now) if entity else None

    if card is not None:
        cards = [card]
        time_label = "最近一次"
    else:
        hits = memory.retrieve(question, now, top_k=top_k)
        cards = hits["cards"]
        time_label = hits["time_label"]
        if not time_label:
            # 没有时间词也没有实体命中时，只靠语义相似度会把无关记录也端上来
            cards = [c for c in cards if _mentions(question, c)]

    if not cards:
        return {"question": question, "answer": "没有找到相关记录。", "cards": [],
                "entity": entity or "", "source": "empty", "replay": None}

    replay = build_replay(memory, event_id=cards[0].event_id, now=now)
    text = _template_answer(entity, cards, time_label, replay)
    source = "template"

    if llm is not None and not getattr(llm, "offline", False):
        prompt = (
            "根据下面的事件记录回答用户问题，只能使用记录里的信息，"
            "不要编造；回答末尾列出证据编号。\n\n问题：%s\n\n记录：\n%s"
            % (question, json.dumps([c.to_dict() for c in cards], ensure_ascii=False, indent=2))
        )
        try:
            res = llm.chat([{"role": "user", "content": prompt}])
            if res.content.strip():
                text = res.content.strip()
                source = "llm"
        except Exception:
            pass  # 模型不可用就用模板答案，不影响有据可查

    return {"question": question, "answer": text, "entity": entity or "",
            "cards": [c.to_dict() for c in cards], "source": source, "replay": replay}


def _template_answer(entity: Optional[str], cards: List[Any], time_label: str,
                     replay: Optional[Dict[str, Any]] = None) -> str:
    best = cards[0]
    try:
        when = datetime.fromisoformat(best.ts).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        when = best.ts
    subject = "「%s」" % entity if entity else "相关记录"
    room = PRESET_LABELS.get(best.room, best.room)
    head = "%s看到%s是在 %s，位置：%s（置信度 %.2f）。" % (
        time_label or "最近一次", subject, when, room, best.confidence)
    evidence = "；".join("#%d %s" % (c.event_id, c.summary) for c in cards)
    tail = ""
    if replay and replay.get("stale"):
        tail = "注意：该记录已是旧画面（%s），物体可能已被移动，可回放旧帧或重新拍照确认。" % replay["age_text"]
    return head + "依据：" + evidence + "。" + tail
