"""事件记忆库：事件流 + 时间索引 + 向量索引 + 实体索引。

检索顺序与计划书一致：先做时间解析，再取语义 Top-K，最后按时间衰减与房间
过滤重排，交给规划模型组织回答时必须附证据卡。
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import struct
import zlib
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple


# ---------------- 嵌入 ----------------
class Embedder:
    dim = 256

    def embed(self, text: str) -> List[float]:
        raise NotImplementedError


class HashEmbedder(Embedder):
    """本地确定性字符 n-gram 嵌入。

    计划书里「嵌入模型待定」，这里给出不依赖外部服务的 baseline：中文短文本
    上字符 uni/bi-gram 的余弦相似度足够把「护照在哪」和「护照放在书架」排到前面。
    换 bge-small 之类只需实现 Embedder 接口。
    """

    def __init__(self, dim: int = 384):
        self.dim = dim

    def embed(self, text: str) -> List[float]:
        vec = [0.0] * self.dim
        s = re.sub(r"\s+", "", (text or "").lower())
        if not s:
            return vec
        grams: List[Tuple[str, float]] = [(c, 1.0) for c in s]
        grams += [(s[i:i + 2], 1.5) for i in range(len(s) - 1)]
        for gram, weight in grams:
            idx = zlib.crc32(gram.encode("utf-8")) % self.dim
            vec[idx] += weight
        norm = math.sqrt(sum(v * v for v in vec))
        if norm == 0:
            return vec
        return [v / norm for v in vec]


def _pack(vec: List[float]) -> bytes:
    return struct.pack("<%df" % len(vec), *vec)


def _unpack(blob: bytes) -> List[float]:
    n = len(blob) // 4
    return list(struct.unpack("<%df" % n, blob))


def _cosine(a: List[float], b: List[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    return sum(x * y for x, y in zip(a, b))


# ---------------- 时间解析 ----------------
_DAY_WORDS = {"今天": 0, "今日": 0, "昨天": 1, "昨日": 1, "前天": 2, "大前天": 3}
_PERIODS = {
    "凌晨": (0, 6), "早上": (6, 9), "上午": (9, 12), "中午": (11, 14),
    "下午": (14, 18), "傍晚": (17, 19), "晚上": (18, 24), "夜里": (21, 24),
}
_CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7,
           "八": 8, "九": 9, "十": 10}


def _cn_int(token: str) -> Optional[int]:
    if token.isdigit():
        return int(token)
    if token in _CN_NUM:
        return _CN_NUM[token]
    if token.startswith("十") and len(token) == 2 and token[1] in _CN_NUM:
        return 10 + _CN_NUM[token[1]]
    if token.endswith("十") and len(token) == 2 and token[0] in _CN_NUM:
        return _CN_NUM[token[0]] * 10
    if len(token) == 3 and token[1] == "十" and token[0] in _CN_NUM and token[2] in _CN_NUM:
        return _CN_NUM[token[0]] * 10 + _CN_NUM[token[2]]
    return None


def parse_time_range(text: str, now: datetime) -> Optional[Tuple[datetime, datetime, str]]:
    """把「昨天晚上」「最近三天」这类说法解析成时间区间；无时间词返回 None。"""
    if not text:
        return None
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

    period = None
    for word, (h0, h1) in _PERIODS.items():
        if word in text:
            period = (h0, h1)
            break

    def with_period(start: datetime, end: datetime) -> Tuple[datetime, datetime]:
        if period is None:
            return start, end
        return (start.replace(hour=period[0]), start.replace(hour=period[1]) - timedelta(seconds=1)
                if period[1] < 24 else start.replace(hour=23, minute=59, second=59))

    m = re.search(r"(?:最近|近|过去)\s*([0-9]+|[一二两三四五六七八九十]+)\s*(天|日|小时)", text)
    if m:
        n = _cn_int(m.group(1)) or 1
        if m.group(2) == "小时":
            return now - timedelta(hours=n), now, "最近 %d 小时" % n
        return day_start - timedelta(days=n - 1), now, "最近 %d 天" % n

    for word, offset in _DAY_WORDS.items():
        if word in text:
            start = day_start - timedelta(days=offset)
            end = start + timedelta(days=1) - timedelta(seconds=1)
            s, e = with_period(start, end)
            return s, e, word + ("（时段）" if period else "")

    if "上周" in text or "上星期" in text:
        monday = day_start - timedelta(days=day_start.weekday() + 7)
        return monday, monday + timedelta(days=7) - timedelta(seconds=1), "上周"
    if "本周" in text or "这周" in text or "这个星期" in text:
        monday = day_start - timedelta(days=day_start.weekday())
        return monday, now, "本周"

    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if m:
        start = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        s, e = with_period(start, start + timedelta(days=1) - timedelta(seconds=1))
        return s, e, m.group(0)

    m = re.search(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]", text)
    if m:
        year = now.year
        try:
            start = datetime(year, int(m.group(1)), int(m.group(2)))
        except ValueError:
            return None
        if start > now:
            start = start.replace(year=year - 1)
        s, e = with_period(start, start + timedelta(days=1) - timedelta(seconds=1))
        return s, e, "%d月%d日" % (int(m.group(1)), int(m.group(2)))

    if period is not None:
        s, e = with_period(day_start, now)
        return s, e, "今天（时段）"
    return None


# ---------------- 证据卡 ----------------
@dataclass
class EvidenceCard:
    event_id: int
    ts: str
    room: str
    kind: str
    entity: str
    summary: str
    confidence: float
    frame_path: str = ""
    bbox: List[float] = field(default_factory=list)
    score: float = 0.0
    skill_id: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# ---------------- 事件库 ----------------
_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    day TEXT NOT NULL,
    room TEXT NOT NULL,
    kind TEXT NOT NULL,
    entity TEXT DEFAULT '',
    summary TEXT NOT NULL,
    confidence REAL DEFAULT 0.0,
    skill_id TEXT DEFAULT '',
    result TEXT DEFAULT '',
    frame_path TEXT DEFAULT '',
    bbox TEXT DEFAULT '[]',
    ocr_text TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_events_day ON events(day);
CREATE INDEX IF NOT EXISTS idx_events_room ON events(room);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
CREATE TABLE IF NOT EXISTS entities (
    event_id INTEGER NOT NULL,
    entity TEXT NOT NULL,
    FOREIGN KEY(event_id) REFERENCES events(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_entities_entity ON entities(entity);
CREATE TABLE IF NOT EXISTS embeddings (
    event_id INTEGER PRIMARY KEY,
    dim INTEGER NOT NULL,
    vec BLOB NOT NULL,
    FOREIGN KEY(event_id) REFERENCES events(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS corrections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    event_id INTEGER,
    field TEXT NOT NULL,
    before TEXT DEFAULT '',
    after TEXT NOT NULL,
    source_text TEXT DEFAULT '',
    skill_id TEXT DEFAULT '',
    FOREIGN KEY(event_id) REFERENCES events(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_corrections_event ON corrections(event_id);
CREATE TABLE IF NOT EXISTS med_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    day TEXT NOT NULL,
    room TEXT DEFAULT '',
    verdict TEXT NOT NULL,
    expected TEXT DEFAULT '',
    observed_name TEXT DEFAULT '',
    dose TEXT DEFAULT '',
    rule_json TEXT DEFAULT '{}',
    ocr_json TEXT DEFAULT '{}',
    confirmed INTEGER DEFAULT 0,
    confirm_source TEXT DEFAULT '',
    confirm_button TEXT DEFAULT '',
    spoken_text TEXT DEFAULT '',
    event_id INTEGER,
    frame_path TEXT DEFAULT '',
    confirm_frame_path TEXT DEFAULT '',
    skill_id TEXT DEFAULT '',
    FOREIGN KEY(event_id) REFERENCES events(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_med_logs_ts ON med_logs(ts);
CREATE INDEX IF NOT EXISTS idx_med_logs_event ON med_logs(event_id);
"""


class EventStore:
    def __init__(self, db_path, embedder: Optional[Embedder] = None):
        self.db_path = str(db_path)
        self.embedder = embedder or HashEmbedder()
        # 接收端可能在另一个线程里写事件（服务线程与建库线程不同），连接本身仍串行使用
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(_SCHEMA)
        self._migrate()
        self.conn.commit()

    def _migrate(self) -> None:
        """兼容旧库：给已存在的 med_logs 补拍照留证列。"""
        cols = {row["name"] for row in self.conn.execute("PRAGMA table_info(med_logs)")}
        if "confirm_frame_path" not in cols:
            self.conn.execute(
                "ALTER TABLE med_logs ADD COLUMN confirm_frame_path TEXT DEFAULT ''")

    def close(self) -> None:
        self.conn.close()

    # ---- 写入 ----
    def add(self, ts: datetime, room: str, kind: str, summary: str, entity: str = "",
            confidence: float = 0.0, skill_id: str = "", result: str = "",
            frame_path: str = "", bbox: Optional[List[float]] = None,
            ocr_text: str = "", extra_entities: Optional[List[str]] = None) -> int:
        cur = self.conn.execute(
            "INSERT INTO events (ts, day, room, kind, entity, summary, confidence, skill_id,"
            " result, frame_path, bbox, ocr_text) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (ts.replace(microsecond=0).isoformat(), ts.strftime("%Y-%m-%d"), room, kind, entity,
             summary, float(confidence), skill_id, result, frame_path,
             json.dumps(bbox or [], ensure_ascii=False), ocr_text),
        )
        event_id = cur.lastrowid
        for name in {e for e in ([entity] + list(extra_entities or [])) if e}:
            self.conn.execute("INSERT INTO entities (event_id, entity) VALUES (?,?)", (event_id, name))
        text_for_embedding = " ".join(x for x in [summary, entity, room, kind, ocr_text] if x)
        vec = self.embedder.embed(text_for_embedding)
        self.conn.execute("INSERT OR REPLACE INTO embeddings (event_id, dim, vec) VALUES (?,?,?)",
                          (event_id, len(vec), _pack(vec)))
        self.conn.commit()
        return event_id

    # ---- 读取 ----
    def _rows(self, sql: str, params: tuple = ()) -> List[sqlite3.Row]:
        return list(self.conn.execute(sql, params))

    def _card(self, row: sqlite3.Row, score: float = 0.0) -> EvidenceCard:
        try:
            bbox = json.loads(row["bbox"] or "[]")
        except json.JSONDecodeError:
            bbox = []
        return EvidenceCard(
            event_id=row["id"], ts=row["ts"], room=row["room"], kind=row["kind"],
            entity=row["entity"], summary=row["summary"], confidence=row["confidence"],
            frame_path=row["frame_path"], bbox=bbox, score=round(score, 4),
            skill_id=row["skill_id"] or "",
        )

    def get_event(self, event_id: int) -> Optional[EvidenceCard]:
        row = self.conn.execute("SELECT * FROM events WHERE id = ?", (int(event_id),)).fetchone()
        return self._card(row) if row else None

    def all(self, limit: int = 100) -> List[EvidenceCard]:
        rows = self._rows("SELECT * FROM events ORDER BY ts DESC LIMIT ?", (limit,))
        return [self._card(r) for r in rows]

    def sightings(self, entity: Optional[str] = None, limit: int = 10) -> List[EvidenceCard]:
        """同一实体的检出历史（按时间倒序），用于空间回放与位置变化判断。"""
        if entity:
            rows = self._rows(
                "SELECT e.* FROM events e JOIN entities x ON x.event_id = e.id"
                " WHERE x.entity = ? ORDER BY e.ts DESC LIMIT ?", (entity, int(limit)))
        else:
            rows = self._rows("SELECT * FROM events ORDER BY ts DESC LIMIT ?", (int(limit),))
        return [self._card(r) for r in rows]

    def by_time(self, start: datetime, end: datetime) -> List[EvidenceCard]:
        rows = self._rows("SELECT * FROM events WHERE ts >= ? AND ts <= ? ORDER BY ts DESC",
                          (start.replace(microsecond=0).isoformat(),
                           end.replace(microsecond=0).isoformat()))
        return [self._card(r) for r in rows]

    def retrieve(self, query: str, now: Optional[datetime] = None, top_k: int = 5,
                 room: Optional[str] = None, half_life_days: float = 7.0) -> Dict[str, Any]:
        """时间解析 → 语义 Top-K → 时间衰减与房间过滤重排。"""
        now = now or datetime.now()
        window = parse_time_range(query, now)
        sql = "SELECT * FROM events"
        params: List[Any] = []
        if window:
            start, end, label = window
            sql += " WHERE ts >= ? AND ts <= ?"
            params += [start.replace(microsecond=0).isoformat(), end.replace(microsecond=0).isoformat()]
            if room:
                sql += " AND room = ?"
                params.append(room)
        elif room:
            sql += " WHERE room = ?"
            params.append(room)
        rows = self._rows(sql, tuple(params))
        if not rows:
            return {"query": query, "time_label": window[2] if window else "", "cards": []}

        qvec = self.embedder.embed(query)
        scored = []
        for row in rows:
            emb = self.conn.execute("SELECT vec FROM embeddings WHERE event_id = ?", (row["id"],)).fetchone()
            vec = _unpack(emb["vec"]) if emb else []
            sim = _cosine(qvec, vec)
            try:
                age_days = (now - datetime.fromisoformat(row["ts"])).total_seconds() / 86400.0
            except ValueError:
                age_days = 0.0
            decay = math.exp(-max(age_days, 0.0) / half_life_days) if half_life_days > 0 else 1.0
            score = sim * (0.5 + 0.5 * decay)
            scored.append((score, row))
        scored.sort(key=lambda x: x[0], reverse=True)
        cards = [self._card(row, score) for score, row in scored[:top_k]]
        return {"query": query, "time_label": window[2] if window else "", "cards": cards}

    def last_seen(self, entity: str, now: Optional[datetime] = None) -> Optional[EvidenceCard]:
        """「找东西」：该实体最后一次检出的位置与时间。"""
        now = now or datetime.now()
        row = self.conn.execute(
            "SELECT e.* FROM events e JOIN entities x ON x.event_id = e.id"
            " WHERE x.entity = ? ORDER BY e.ts DESC LIMIT 1", (entity,)).fetchone()
        return self._card(row) if row else None

    def find_entity(self, query: str) -> Optional[str]:
        """把问句里的说法对到库里已有的实体名（子串匹配，最长优先）。"""
        rows = self._rows("SELECT DISTINCT entity FROM entities WHERE entity <> ''")
        names = sorted({r["entity"] for r in rows}, key=len, reverse=True)
        for name in names:
            if name in query:
                return name
        return None

    # ---- 纠错与学习 ----
    def update_event(self, event_id: int, **fields: Any) -> Optional[EvidenceCard]:
        """改写已有事件并同步实体表与向量；用于用户纠错。"""
        row = self.conn.execute("SELECT * FROM events WHERE id = ?", (int(event_id),)).fetchone()
        if row is None:
            return None
        allowed = {"entity", "room", "kind", "summary", "confidence"}
        updates = {k: v for k, v in fields.items() if k in allowed and v is not None}
        if not updates:
            return self._card(row)
        merged = {k: row[k] for k in ("entity", "room", "kind", "summary", "confidence", "ocr_text")}
        merged.update(updates)
        sets = ", ".join("%s = ?" % k for k in updates)
        self.conn.execute("UPDATE events SET %s WHERE id = ?" % sets,
                          tuple(updates[k] for k in updates) + (int(event_id),))
        if "entity" in updates:
            self.conn.execute("DELETE FROM entities WHERE event_id = ?", (int(event_id),))
            new_entity = str(updates["entity"] or "").strip()
            if new_entity:
                self.conn.execute("INSERT INTO entities (event_id, entity) VALUES (?,?)",
                                  (int(event_id), new_entity))
        text_for_embedding = " ".join(str(x) for x in [
            merged["summary"], merged["entity"], merged["room"], merged["kind"], merged["ocr_text"]
        ] if x)
        vec = self.embedder.embed(text_for_embedding)
        self.conn.execute("INSERT OR REPLACE INTO embeddings (event_id, dim, vec) VALUES (?,?,?)",
                          (int(event_id), len(vec), _pack(vec)))
        self.conn.commit()
        return self.get_event(event_id)

    def add_correction(self, ts: datetime, event_id: int, field: str, before: str,
                       after: str, source_text: str = "", skill_id: str = "") -> int:
        cur = self.conn.execute(
            "INSERT INTO corrections (ts, event_id, field, before, after, source_text, skill_id)"
            " VALUES (?,?,?,?,?,?,?)",
            (ts.replace(microsecond=0).isoformat(), int(event_id), field, before or "",
             after or "", source_text, skill_id),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    # ---- 用药核对日志 ----
    def add_med_log(self, ts: datetime, verdict: str, expected: str = "",
                    observed_name: str = "", dose: str = "",
                    rule: Optional[Dict[str, Any]] = None,
                    ocr_fields: Optional[Dict[str, Any]] = None,
                    confirmed: bool = False, confirm_source: str = "",
                    confirm_button: str = "", event_id: Optional[int] = None,
                    frame_path: str = "", confirm_frame_path: str = "",
                    spoken_text: str = "", skill_id: str = "",
                    room: str = "") -> int:
        cur = self.conn.execute(
            "INSERT INTO med_logs (ts, day, room, verdict, expected, observed_name, dose,"
            " rule_json, ocr_json, confirmed, confirm_source, confirm_button, spoken_text,"
            " event_id, frame_path, confirm_frame_path, skill_id)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ts.replace(microsecond=0).isoformat(), ts.strftime("%Y-%m-%d"), room, verdict,
             expected, observed_name, dose, json.dumps(rule or {}, ensure_ascii=False),
             json.dumps(ocr_fields or {}, ensure_ascii=False), 1 if confirmed else 0,
             confirm_source, confirm_button, spoken_text,
             int(event_id) if event_id is not None else None, frame_path,
             confirm_frame_path, skill_id),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    @staticmethod
    def _med_row(row: sqlite3.Row) -> Dict[str, Any]:
        try:
            rule = json.loads(row["rule_json"] or "{}")
        except json.JSONDecodeError:
            rule = {}
        try:
            ocr = json.loads(row["ocr_json"] or "{}")
        except json.JSONDecodeError:
            ocr = {}
        return {
            "id": row["id"], "ts": row["ts"], "day": row["day"], "room": row["room"] or "",
            "verdict": row["verdict"], "expected": row["expected"],
            "observed_name": row["observed_name"], "dose": row["dose"],
            "rule": rule, "ocr_fields": ocr, "confirmed": bool(row["confirmed"]),
            "confirm_source": row["confirm_source"], "confirm_button": row["confirm_button"],
            "spoken_text": row["spoken_text"], "event_id": row["event_id"],
            "frame_path": row["frame_path"],
            "confirm_frame_path": (row["confirm_frame_path"] or "")
            if "confirm_frame_path" in row.keys() else "",
            "skill_id": row["skill_id"] or "",
        }

    def get_med_log(self, log_id: int) -> Optional[Dict[str, Any]]:
        row = self.conn.execute("SELECT * FROM med_logs WHERE id = ?",
                                (int(log_id),)).fetchone()
        return self._med_row(row) if row else None

    def med_logs(self, limit: int = 50) -> List[Dict[str, Any]]:
        rows = self._rows("SELECT * FROM med_logs ORDER BY id DESC LIMIT ?", (int(limit),))
        return [self._med_row(r) for r in rows]

    def corrections(self, limit: int = 50, event_id: Optional[int] = None) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM corrections"
        params: List[Any] = []
        if event_id is not None:
            sql += " WHERE event_id = ?"
            params.append(int(event_id))
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(int(limit))
        rows = self._rows(sql, tuple(params))
        return [{
            "id": r["id"], "ts": r["ts"], "event_id": r["event_id"], "field": r["field"],
            "before": r["before"], "after": r["after"], "source_text": r["source_text"],
            "skill_id": r["skill_id"] or "",
        } for r in rows]

    # ---- 隐私 ----
    def delete_room(self, room: str) -> int:
        self.conn.execute("DELETE FROM med_logs WHERE room = ?", (room,))
        cur = self.conn.execute("DELETE FROM events WHERE room = ?", (room,))
        self.conn.commit()
        return cur.rowcount

    def delete_range(self, start: datetime, end: datetime) -> int:
        start_s = start.replace(microsecond=0).isoformat()
        end_s = end.replace(microsecond=0).isoformat()
        self.conn.execute("DELETE FROM med_logs WHERE ts >= ? AND ts <= ?", (start_s, end_s))
        cur = self.conn.execute("DELETE FROM events WHERE ts >= ? AND ts <= ?", (start_s, end_s))
        self.conn.commit()
        return cur.rowcount

    def clear(self) -> int:
        self.conn.execute("DELETE FROM med_logs")
        cur = self.conn.execute("DELETE FROM events")
        self.conn.commit()
        return cur.rowcount

    def stats(self) -> Dict[str, Any]:
        total = self.conn.execute("SELECT COUNT(*) c FROM events").fetchone()["c"]
        rooms = self._rows("SELECT room, COUNT(*) c FROM events GROUP BY room ORDER BY c DESC")
        days = self.conn.execute("SELECT MIN(day) a, MAX(day) b FROM events").fetchone()
        fixes = self.conn.execute("SELECT COUNT(*) c FROM corrections").fetchone()["c"]
        meds = self.conn.execute("SELECT COUNT(*) c FROM med_logs").fetchone()["c"]
        return {
            "events": total,
            "rooms": {r["room"]: r["c"] for r in rooms},
            "first_day": days["a"] or "",
            "last_day": days["b"] or "",
            "corrections": fixes,
            "med_logs": meds,
        }
