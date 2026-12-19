"""In-memory meeting ledger, attributable notes and hybrid evidence retrieval."""
from collections import Counter
from dataclasses import dataclass
import math
import re
import time
import unicodedata

import numpy as np


def clean(s, limit):
    if not isinstance(s, str):
        return ""
    return " ".join(s.split())[:limit]


def normal(s):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", s).lower())


def terms(text):
    chunks = re.findall(r"[a-z0-9_.%-]+|[\u3400-\u9fff]+", text.lower())
    return {p[i:i+2] for p in chunks if not p.isascii() for i in range(max(1, len(p)-1))} | {
        p for p in chunks if p.isascii()}


def overlap(a, b):
    x, y = terms(a), terms(b)
    return len(x & y) / max(1, min(len(x), len(y)))


@dataclass
class Record:
    id: str
    speaker: str
    text: str
    at: float
    source: str
    title: str = ""
    label: str = ""


class Memory:
    def __init__(self):
        self.lines = []
        self.docs = []
        self.tools = []
        self.names = {"self": "我", "wz": "文昭", "typed": "我", "unknown": "说话人待确认"}
        self.items = {}
        self.vectors = {}
        self.cards = []
        self.topic = ""
        self.start = time.monotonic()
        self.seq = Counter()
        self._keywords = {}

    def _new(self, prefix, speaker, text, source, at=0, title=""):
        self.seq[prefix] += 1
        key = prefix+str(self.seq[prefix])
        item = Record(key, speaker, text, at, source, title)
        self.items[key] = item
        return item

    def line(self, speaker, text, source, at=None):
        if len(self.lines) >= 6500:
            raise ValueError("本场记录已达上限，请先导出。")
        if at is None:
            at = time.monotonic()-self.start
        item = self._new("L", speaker, clean(text, 1500), source, max(0, at))
        self.lines.append(item)
        return item

    def document(self, title, text):
        if not isinstance(text, str) or not text.strip() or len(text) > 120000:
            raise ValueError("资料为空或超出单份上限。")
        if sum(len(d.text) for d in self.docs)+len(text) > 300000 or len({d.title for d in self.docs}) >= 10:
            raise ValueError("每场最多预读 10 份资料、共 30 万字。")
        title = clean(title, 90)
        if not title or any(d.title == title for d in self.docs):
            raise ValueError("已有同名资料，请先移除旧版。")
        added = []
        pos = 0
        while pos < len(text):
            end = min(len(text), pos+680)
            if end < len(text):
                split = max(text.rfind(p, pos+390, end) for p in ("\n", "。", ". "))
                if split >= 0:
                    end = split+1
            part = text[pos:end].strip()
            if part:
                added.append(self._new("D", "", part, "doc", title=title))
            pos = end
        self.docs.extend(added)
        return added

    def remove(self, title):
        for d in self.docs:
            if d.title == title:
                self.items.pop(d.id, None)
                self._keywords.pop(d.id, None)
                self.vectors.pop(d.id, None)
        self.docs = [d for d in self.docs if d.title != title]
        self.cards = [c for c in self.cards if all(r in self.items for r in c["refs"])]

    def evidence(self, tool, query, text):
        row = self._new("K", "", text, tool, title=query)
        self.tools.append(row)
        return row

    def display(self, row):
        if isinstance(row, Record):
            return row.label or self.names.get(row.speaker, row.speaker)
        return self.names.get(row, row)

    def describe(self, row, limit=730):
        tag = row.title or self.display(row)
        return f"[{row.id} {tag}] {clean(row.text, limit)}"

    def note(self, kind, text, refs, *, replace=None):
        text = clean(text, 190)
        refs = [r for r in refs if isinstance(r, str) and r in self.items][:6]
        if not text or not refs or kind not in ("决策", "任务", "疑问", "观点", "资料", "提醒", "已解决"):
            return None
        if any(normal(x["text"]) == normal(text) and x["kind"] == kind for x in self.cards):
            return None
        if replace and kind == "已解决":
            for prior in self.cards:
                if prior["id"] == replace and prior["kind"] == "疑问":
                    prior["resolved"] = True
                    refs = list(dict.fromkeys(refs+prior["refs"]))[:6]
        self.seq["N"] += 1
        card = {"id": "N"+str(self.seq["N"]), "kind": kind, "text": text, "refs": refs}
        self.cards.append(card)
        return card

    def snapshot(self):
        return {"topic": self.topic, "cards": self.cards[-120:], "names": self.names}

    @staticmethod
    def _unit(v):
        a = np.asarray(v, dtype=np.float32)
        if a.ndim != 1 or not 1 <= a.size <= 4096 or not np.all(np.isfinite(a)):
            raise ValueError
        return a / max(1e-9, float(np.linalg.norm(a)))

    async def retrieve(self, query, bridge=None, count=5, recent=14):
        older = self.lines[:-recent] if recent else self.lines
        rows = self.docs + older + self.tools
        if not rows:
            return []
        q = terms(query)
        def relevance(row):
            if row.id not in self._keywords:
                self._keywords[row.id] = terms(row.text[:1200]+" "+row.title)
            words = self._keywords[row.id]
            return len(q & words)/math.sqrt((1+len(q))*(5+len(words)))
        ranked = sorted(rows, key=relevance, reverse=True)[:11]
        if not bridge or len(rows) <= count:
            return ranked[:count]
        missing = [r for r in ranked if r.id not in self.vectors]
        try:
            vectors = await bridge.call("embed", timeout=3.5,
                                        items=[query[:600]]+[r.text[:800] for r in missing])
            v = self._unit(vectors[0])
            for r, vec in zip(missing, vectors[1:]):
                if r.id in self.items:
                    self.vectors[r.id] = self._unit(vec)
            ranked.sort(key=lambda r: relevance(r)+.65*float(v @ self.vectors[r.id]), reverse=True)
        except Exception:
            # Keyword retrieval still works if the embedding service is saturated.
            pass
        return ranked[:count]

    async def context(self, query, bridge, focus=None):
        head = [f"当前议题 {self.topic}"] if self.topic else []
        head += [f"{n['id']} {n['kind']} {n['text']} 来源 {','.join(n['refs'])}"
                 for n in self.cards[-16:] if not n.get("resolved")]
        rows = await self.retrieve(query, bridge)
        if focus and focus not in rows and focus not in self.lines[-14:]:
            rows.insert(0, focus)
        recent = self.lines[-14:]
        return "\n".join(["会议工作记录（自动提取，需用原文核实）", *head,
                          "可核对的资料和旧记录", *(self.describe(r, 950) for r in rows),
                          "近期逐句记录", *(self.describe(r, 450) for r in recent)])[:19000]
