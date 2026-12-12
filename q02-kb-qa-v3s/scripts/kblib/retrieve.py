# -*- coding: utf-8 -*-
"""检索：块级 TF-IDF（中文 bigram + 英文词）+ 标题/文件名加权 + 当前版本优先。

检索是**可解释**的：每条命中都记录命中词、IDF 贡献、加权项与入选理由，
写进 retrieval-log.jsonl，供人复核「为什么这条被选中」。
"""
from __future__ import annotations

import math
import re

from .text import expand_query, norm_ws, split_sentences, tokenize

class Index:
    def __init__(self, records: list[dict], vinfo: dict, deadline=None):
        self.records = records
        self.vinfo = vinfo
        self.deadline = deadline
        self.skipped_rels: list[str] = []
        self.passages: list[dict] = []
        self.df: dict[str, int] = {}
        self._build()

    def _build(self) -> None:
        for r in self.records:
            if not r.get("readable") or r.get("duplicate_of") or r.get("skipped"):
                continue
            if self.deadline is not None and self.deadline.expired():
                self.skipped_rels.append(r["rel"])
                continue
            text = r.get("text") or ""
            if not text.strip():
                continue
            meta = self.vinfo["by_rel"].get(r["rel"], {})
            for b in r.get("blocks") or []:
                toks = tokenize(b["text"])
                if not toks:
                    continue
                p = {
                    "rel": r["rel"], "name": r["name"],
                    "version_id": meta.get("version_id"),
                    "label": meta.get("label"),
                    "group_id": meta.get("group_id"),
                    "is_current": bool(meta.get("is_current")),
                    "page": b.get("page"),
                    "paragraph": b.get("paragraph"),
                    "line_start": b.get("line_start"),
                    "line_end": b.get("line_end"),
                    "char_start": b.get("char_start"),
                    "char_end": b.get("char_end"),
                    "text": b["text"],
                    "heading": b.get("heading", False),
                    "title": r.get("title") or r["stem"],
                    "tokens": set(toks),
                    "tf": _tf(toks),
                    "len": len(toks),
                }
                self.passages.append(p)
                for t in p["tokens"]:
                    self.df[t] = self.df.get(t, 0) + 1
        self.n = max(1, len(self.passages))
        self.avg_len = (sum(p["len"] for p in self.passages) / self.n) if self.passages else 1.0

    # ---------------------------------------------------------------- 检索
    def search(self, query: str, k: int = 8) -> dict:
        terms = expand_query(query)
        df = self.df
        idf = {t: math.log(1.0 + self.n / (1.0 + df.get(t, 0))) for t in terms}
        # 覆盖率用 IDF 加权：缺失的稀有词（如「伦理审批编号」）会把覆盖率压得很低，
        # 这是弃权判据能对「知识库里没有」敏感的关键。
        denom = sum(w * idf[t] for t, w in terms.items() if w >= 1.0 or df.get(t, 0) > 0) or 1.0
        qnorm = re.sub(r"\s+", "", norm_ws(query)).lower()
        hits = []
        for p in self.passages:
            matched = [t for t in terms if t in p["tokens"]]
            if not matched:
                continue
            wsum = sum(terms[t] * idf[t] for t in matched)
            base = 0.0
            for t in matched:
                tf = p["tf"].get(t, 1)
                base += terms[t] * idf[t] * (tf / (tf + 1.2)) * 1.4
                if _in_meta(t, p["name"], p["title"]):
                    base += terms[t] * idf[t] * 0.35
                if p["heading"]:
                    base += terms[t] * idf[t] * 0.12
            if p["is_current"]:
                base *= 1.08
            if qnorm and len(qnorm) >= 4 and qnorm in re.sub(r"\s+", "", p["text"]).lower():
                base *= 1.25
            cov = wsum / denom
            # 长度归一（避免长段落靠词数堆积）
            score = base / (1.0 + 0.28 * math.log(1.0 + p["len"] / max(1.0, self.avg_len)))
            hits.append({
                "score": round(score, 6), "coverage": round(cov, 4),
                "matched_terms": sorted(set(matched), key=lambda t: (-terms[t] * idf.get(t, 0), t))[:12],
                "missed_terms": sorted(t for t, w in terms.items() if w >= 1.0 and t not in p["tokens"])[:12],
                "passage": p,
            })
        hits.sort(key=lambda h: (-h["coverage"], -h["score"], h["passage"]["rel"], h["passage"]["char_start"]))
        max_score = max((h["score"] for h in hits), default=1.0) or 1.0
        for h in hits:
            h["rank"] = round(0.7 * h["coverage"] + 0.3 * (h["score"] / max_score), 6)
        hits.sort(key=lambda h: (-h["rank"], -h["coverage"], h["passage"]["rel"], h["passage"]["char_start"]))
        top = hits[:k]
        for h in top:
            h["reason"] = _reason(h)
        return {"query": query, "terms": terms, "n_passages": len(self.passages), "hits": top,
                "missing_terms": [t for t, w in terms.items() if w >= 1.0 and df.get(t, 0) == 0]}

    def best_sentence(self, p: dict, terms: dict, idf: dict) -> tuple[int, int, float]:
        """在块内选与 query 最匹配的一句，返回 (start,end,weight)。start/end 为全文绝对偏移。"""
        text = p["text"]
        best = None
        for (a, b) in split_sentences(text):
            toks = set(tokenize(text[a:b]))
            if not toks:
                continue
            w = sum(terms[t] for t in terms if t in toks)
            if w <= 0 and " ".join(terms) not in norm_ws(text[a:b]).lower():
                continue
            if best is None or w > best[2]:
                best = (a, b, w)
        if best is None:
            a, b = 0, len(text)
            toks = set(tokenize(text))
            best = (a, b, sum(terms[t] for t in terms if t in toks))
        return (p["char_start"] + best[0], p["char_start"] + best[1], best[2])


def _tf(toks: list[str]) -> dict:
    out: dict[str, int] = {}
    for t in toks:
        out[t] = out.get(t, 0) + 1
    return out


def _in_meta(term: str, name: str, title: str) -> bool:
    hay = (name + " " + (title or "")).lower()
    return term.lower() in hay


def _reason(h: dict) -> str:
    p = h["passage"]
    parts = ["命中 %d 个查询词（%s）" % (len(h["matched_terms"]), ", ".join(h["matched_terms"][:5]))]
    parts.append("覆盖率 %.2f" % h["coverage"])
    if p["is_current"]:
        parts.append("当前版本")
    else:
        parts.append("历史版本 %s" % (p["label"] or "?"))
    if p["heading"]:
        parts.append("标题/小标题块")
    return "；".join(parts)
