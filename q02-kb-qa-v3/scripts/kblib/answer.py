# -*- coding: utf-8 -*-
"""逐题回答：抽取式作答 + 逐条证据定位 + 版本感知 + 弃权。

作答策略是**抽取式**（extractive）：答案由原文句子拼成，不做自由改写，因此
「答案里出现的每句话」都能在原文按 char_span 逐字符复核。这是本题「可回链」的核心取舍：
宁可答案朴素，也不引入无出处的转述。
"""
from __future__ import annotations

import difflib
import re

from .text import norm_ws, split_sentences, tokenize

ABSTAIN_COV = 0.22     # 低于此覆盖率 → 弃权
PARTIAL_COV = 0.42     # 介于两者 → partial（部分覆盖）
MAX_CLAIMS = 3
MAX_QUOTE = 600


def answer_all(questions: list[dict], index, vinfo: dict, records: list[dict],
               unreadable: list[dict], deadline=None) -> tuple[list[dict], list[dict], list[dict]]:
    answers: list[dict] = []
    logs: list[dict] = []
    conflicts: list[dict] = []
    readable_files = [r for r in records if r.get("readable") and not r.get("duplicate_of")]
    unreadable_names = [u["rel"] for u in unreadable]

    for q in questions:
        qid, question = q["qid"], q["question"]
        if deadline is not None and deadline.expired():
            answers.append({
                "qid": qid, "question": question, "status": "abstained",
                "answer": "时间预算耗尽，未对该问题执行检索与作答（skipped_deadline）。",
                "answer_style": "skipped_deadline", "claims": [], "used_versions": [],
                "version_note": None,
                "missing_evidence": {"reason": "skipped_deadline",
                                     "detail": "单案例墙钟预算耗尽，未检索；不冒充已回答",
                                     "missing_terms": [], "what_would_help": "增大 --deadline 或缩小知识库"},
                "superseded_evidence": None,
                "notes": ["skipped_deadline"], "confidence": 0.0, "confidence_level": "low",
            })
            logs.append({"qid": qid, "question": question, "skipped": "skipped_deadline",
                         "query_terms": [], "hits": [], "missing_terms": []})
            continue
        res = index.search(question, k=8)
        log = {
            "qid": qid, "question": question, "query_terms": sorted(res["terms"].items(), key=lambda x: (-x[1], x[0]))[:16],
            "n_passages": res["n_passages"], "missing_terms": res["missing_terms"],
            "hits": [{
                "file": h["passage"]["rel"], "version_id": h["passage"]["version_id"],
                "label": h["passage"]["label"], "is_current": h["passage"]["is_current"],
                "page": h["passage"]["page"], "paragraph": h["passage"]["paragraph"],
                "line": h["passage"]["line_start"], "score": h["score"],
                "coverage": h["coverage"], "rank": h["rank"],
                "matched_terms": h["matched_terms"], "reason": h["reason"],
            } for h in res["hits"]],
        }
        logs.append(log)

        best = res["hits"][0] if res["hits"] else None
        status, reason, missing = _decide(best, res, unreadable_names)
        claims: list[dict] = []
        notes: list[str] = []
        used_versions: list[dict] = []
        version_note = None
        superseded_evidence = None
        q_conflicts: list[dict] = []

        if status != "abstained" and best is not None:
            claims = _pick_claims(res, index)
            # ---- 版本感知：优先当前版本
            cur = [c for c in claims if c["_is_current"]]
            old = [c for c in claims if not c["_is_current"]]
            if cur:
                for c in old:
                    notes.append("检索到被取代版本 %s 的相关段落（%s），已让位于当前版本，原文保留在 retrieval-log"
                                 % (c.get("_label"), c["citations"][0]["file"]))
                claims = cur
            elif old:
                kept = old[0]
                cit0 = kept["citations"][0]
                cur_vid = _current_vid(vinfo, kept.get("_group"))
                cur_label = _current_label(vinfo, kept.get("_group"))
                # 只有旧版有依据：必须标 superseded_evidence，且状态降为 partial（不是 answered）
                version_note = {
                    "level": "superseded_evidence",
                    "message": "该结论来自已被取代版本 %s，当前版本（%s）未覆盖此内容（superseded_evidence）"
                               % (kept.get("_label"), cur_label),
                    "file": cit0["file"], "version_id": cit0["version_id"],
                    "current_version_id": cur_vid,
                }
                superseded_evidence = {
                    "used_version_id": cit0["version_id"], "used_label": kept.get("_label"),
                    "used_file": cit0["file"],
                    "current_version_id": cur_vid, "current_label": cur_label,
                    "reason": "current 版本无相关依据，只有被取代版本覆盖该问题",
                    "policy": "标注后作答；status=partial，不当作 current 版本结论",
                }
                notes.append(version_note["message"])
                claims = [kept]
                status = "partial"
            # ---- 版本间证据不一致 → 冲突单列（claim 级 conflict:true + 置信降 low）
            q_conflicts = _version_conflicts(qid, question, res, index)
            if q_conflicts:
                notes.append("版本冲突：同一问题在不同版本上证据不一致，已在 conflicts.json 并列原文；"
                             "相关 claim 标 conflict:true 且置信降为 low，人工确认前不得当定论")
            conflict_vids = {it["version_id"] for cf in q_conflicts for it in cf.get("items", [])}
            for c in claims:
                vid = c["citations"][0].get("version_id")
                if vid in conflict_vids:
                    c["conflict"] = True
                    c["confidence"] = round(min(float(c.get("confidence") or 0.0), 0.3), 3)
                    c["confidence_level"] = "low"
                    c["conflict_note"] = "该版本与同组另一版本结论相反/不一致，见 conflicts.json"
                else:
                    c["confidence_level"] = _level(c.get("confidence")) 
                    c.setdefault("conflict", False)
                c.pop("_is_current", None)
                c.pop("_label", None)
                c.pop("_group", None)
            answers.append({
                "qid": qid, "question": question, "status": status,
                "answer": _render_answer(claims, status, version_note, notes),
                "answer_style": "extractive_verbatim",
                "claims": claims,
                "used_versions": _used_versions(claims),
                "version_note": version_note,
                "superseded_evidence": superseded_evidence if version_note and version_note["level"] == "superseded_evidence" else None,
                "missing_evidence": missing,
                "notes": notes,
                "confidence": round(max([c["confidence"] for c in claims], default=0.0), 3),
                "confidence_level": _level(max([c["confidence"] for c in claims], default=0.0)),
            })
        else:
            answers.append({
                "qid": qid, "question": question, "status": "abstained",
                "answer": _abstain_text(question, missing, readable_files, unreadable_names),
                "answer_style": "abstain_with_reason",
                "claims": [], "used_versions": [], "version_note": None,
                "superseded_evidence": None,
                "missing_evidence": missing, "notes": notes, "confidence": 0.0,
                "confidence_level": "low",
            })
        conflicts.extend(q_conflicts)

    return answers, logs, conflicts


# ---------------------------------------------------------------- 决策

def _decide(best, res, unreadable_names):
    if best is None:
        missing = {
            "reason": "no_passage_matched",
            "missing_terms": res["missing_terms"][:12],
            "missing_concepts": res["missing_terms"][:12],
            "missing_files": [],
            "permission_denied": unreadable_names[:10],
            "detail": "知识库中没有任何文本块包含问题的关键词",
            "unreadable_files": unreadable_names[:10],
            "searched_passages": res["n_passages"],
            "what_would_help": "补充包含这些概念的文件；若相关文件不可读/无文本层，需补权限或文本层",
        }
        return "abstained", "no_passage_matched", missing
    cov = best["coverage"]
    if cov < ABSTAIN_COV:
        missing = {
            "reason": "evidence_below_threshold",
            "missing_terms": [t for t in best["missed_terms"][:12]],
            "missing_concepts": [t for t in best["missed_terms"][:12]],
            "missing_files": [],
            "permission_denied": unreadable_names[:10],
            "detail": "最佳命中块仅覆盖 %.0f%% 的查询词权重，低于弃权阈值 %.0f%%" % (cov * 100, ABSTAIN_COV * 100),
            "best_hit": {"file": best["passage"]["rel"], "paragraph": best["passage"]["paragraph"],
                         "coverage": cov},
            "unreadable_files": unreadable_names[:10],
            "searched_passages": res["n_passages"],
            "what_would_help": "知识库缺少针对该问题的原文；补充材料或确认问题是否超出知识库范围",
        }
        return "abstained", "evidence_below_threshold", missing
    if cov < PARTIAL_COV:
        missing = {
            "reason": "partial_coverage",
            "missing_terms": best["missed_terms"][:12],
            "missing_concepts": best["missed_terms"][:12],
            "missing_files": [],
            "permission_denied": unreadable_names[:10],
            "detail": "只找到部分依据（覆盖率 %.0f%%），答案限定在已命中的原文上" % (cov * 100),
            "searched_passages": res["n_passages"],
        }
        return "partial", "partial_coverage", missing
    return "answered", "enough_evidence", None


# ---------------------------------------------------------------- claims

def _pick_claims(res, index) -> list[dict]:
    """句级排序选 claim：同一句比整段更贴近问题，也避免把「变更说明」当成答案。

    权重 = 句内命中词的 sum(weight * idf)；只保留不低于最佳句 55% 的句子，
    每个文件最多 1 条 claim，最多 3 条。
    """
    best = res["hits"][0] if res["hits"] else None
    if best is None:
        return []
    import math
    terms = res["terms"]
    n = max(1, len(index.passages))
    idf = {t: math.log(1.0 + n / (1.0 + index.df.get(t, 0))) for t in terms}
    q_has_quantity = bool(re.search(r"多少|几|比例|百分比|多大|多高|温度|时间|日期|编号|数值|百分", res["query"]))
    cands = []
    for h in res["hits"]:
        if h["coverage"] < max(ABSTAIN_COV, best["coverage"] * 0.5):
            continue
        p = h["passage"]
        for (a, b) in split_sentences(p["text"]):
            sent = p["text"][a:b]
            if len(norm_ws(sent)) < 4:
                continue
            toks = set(tokenize(sent))
            w = sum(terms[t] * idf[t] for t in terms if t in toks)
            if w <= 0:
                continue
            # 问「多少/温度/编号」时，含具体数值/单位的句子更可能是答案句
            if q_has_quantity and re.search(r"\d", sent):
                w *= 1.35
            cands.append({"w": w, "h": h, "s": p["char_start"] + a, "e": p["char_start"] + b,
                          "p": p, "sent": sent, "cov": h["coverage"]})
    if not cands:
        return []
    best_w = max(c["w"] for c in cands)
    cands.sort(key=lambda c: (-c["w"], -c["h"]["rank"], c["p"]["rel"], c["s"]))
    claims: list[dict] = []
    used_files = set()
    for c in cands:
        if len(claims) >= MAX_CLAIMS:
            break
        if c["w"] < best_w * 0.55:
            continue
        if c["p"]["rel"] in used_files:
            continue
        used_files.add(c["p"]["rel"])
        ls, le = _trim(c["p"]["text"], c["s"] - c["p"]["char_start"], c["e"] - c["p"]["char_start"])
        quote = c["p"]["text"][ls:le]
        if not norm_ws(quote):
            continue
        claims.append({
            "claim_id": "C%d" % (len(claims) + 1),
            "text": norm_ws(quote),
            "citations": [{
                "file": c["p"]["rel"], "version_id": c["p"]["version_id"],
                "sha256": _sha(index, c["p"]["rel"]),
                "locator": {
                    "page": c["p"]["page"], "paragraph": c["p"]["paragraph"],
                    "line": c["p"]["line_start"],
                    "char_span": [c["p"]["char_start"] + ls, c["p"]["char_start"] + le],
                },
                "quote": quote,
            }],
            "confidence": round(_conf(c["h"], c["w"], terms), 3),
            "_group": c["p"]["group_id"], "_label": c["p"]["label"] or "",
            "_is_current": c["p"]["is_current"],
        })
    return claims


def _trim(text: str, s: int, e: int) -> tuple[int, int]:
    while s < e and text[s].isspace():
        s += 1
    while e > s and text[e - 1].isspace():
        e -= 1
    if e - s > MAX_QUOTE:
        cut = s + MAX_QUOTE
        m = max(text.rfind(x, s, cut) for x in "。！？；.!?;")
        e = (m + 1) if m > s else cut
        while e > s and text[e - 1].isspace():
            e -= 1
    return s, e


_SHA_CACHE: dict[str, str] = {}


def _sha(index, rel: str) -> str | None:
    if rel in _SHA_CACHE:
        return _SHA_CACHE[rel]
    for r in index.records:
        if r["rel"] == rel:
            _SHA_CACHE[rel] = r.get("sha256")
            return r.get("sha256")
    return None


def _conf(h: dict, sent_weight: float, terms: dict) -> float:
    cov = h["coverage"]
    rank = h["rank"]
    return max(0.30, min(0.97, 0.32 + 0.45 * cov + 0.18 * rank))


# ---------------------------------------------------------------- 版本冲突

def _version_conflicts(qid: str, question: str, res: dict, index) -> list[dict]:
    """只在「同一版本组的两个版本回答同一属性且说法不同」时登记冲突。

    约束（防止把不同章节误判为冲突）：
      1. 只看最佳命中所在版本组；
      2. 取该组内覆盖率最高的两个版本；
      3. 两段必须都含 anchor（查询词里在语料中最稀有的那个），即回答的是同一属性；
      4. 命中词 Jaccard ≥ 0.5，且原文相似度 < 0.92 或数值不一致。
    """
    hits = res["hits"]
    if not hits:
        return []
    top = hits[0]["passage"]
    g = top["group_id"]
    if not g:
        return []
    in_group = [h for h in hits if h["passage"]["group_id"] == g and h["coverage"] >= 0.30]
    vids = {h["passage"]["version_id"] for h in in_group if h["passage"]["version_id"]}
    if len(vids) < 2:
        return []
    per: dict[str, dict] = {}
    for h in in_group:
        v = h["passage"]["version_id"]
        if v not in per or h["coverage"] > per[v]["coverage"]:
            per[v] = h
    ordered = sorted(per.values(), key=lambda h: -h["coverage"])
    if len(ordered) < 2:
        return []
    a, b = ordered[0], ordered[1]
    # anchor：最佳命中里在语料中最稀有的查询词（df 最小）
    cands = [t for t in a["matched_terms"] if index.df.get(t, 0) > 0]
    if not cands:
        return []
    anchor = min(cands, key=lambda t: (index.df.get(t, 0), -res["terms"].get(t, 0)))
    if anchor not in b["matched_terms"]:
        return []
    qa = norm_ws(a["passage"]["text"])
    qb = norm_ws(b["passage"]["text"])
    ratio = difflib.SequenceMatcher(None, qa, qb).ratio()
    na, nb = _numbers(qa), _numbers(qb)
    num_diff = na != nb and (na or nb)
    ta, tb = set(a["matched_terms"]), set(b["matched_terms"])
    jac = len(ta & tb) / max(1, len(ta | tb))
    if jac < 0.5:
        return []
    if ratio >= 0.92 and not num_diff:
        return []
    diff = {
        "similarity": round(ratio, 3),
        "matched_term_jaccard": round(jac, 3),
        "anchor_term": anchor,
        "numbers_only_in_first": sorted(na - nb),
        "numbers_only_in_second": sorted(nb - na),
        "summary": ("两个版本对同一属性（%s）的原文不同%s" % (anchor, "，且数值不一致" if num_diff else "")),
    }
    return [{
        "conflict_id": "%s-VC1" % qid,
        "kind": "version_evidence_disagreement",
        "qid": qid, "question": question, "group": g,
        "items": [{
            "file": h["passage"]["rel"], "version_id": h["passage"]["version_id"],
            "label": h["passage"]["label"], "is_current": h["passage"]["is_current"],
            "quote": _clip(h["passage"]["text"]),
            "locator": {"page": h["passage"]["page"], "paragraph": h["passage"]["paragraph"],
                        "line": h["passage"]["line_start"],
                        "char_span": [h["passage"]["char_start"], h["passage"]["char_end"]]},
        } for h in (a, b)],
        "diff_summary": diff,
        "resolution": "答案默认采用当前版本；被取代版本原文并列保留，供人工核对后再定稿",
    }]


def _numbers(s: str) -> set:
    return set(re.findall(r"\d+(?:\.\d+)?\s*(?:%|‰|mg|g|kg|ml|μl|ul|mm|cm|m|h|min|s|℃|°C)?", s))


def _clip(s: str, n: int = 400) -> str:
    s = norm_ws(s)
    return s if len(s) <= n else s[:n] + "…"


# ---------------------------------------------------------------- 渲染

def _render_answer(claims: list[dict], status: str, version_note, notes: list[str]) -> str:
    parts = []
    for c in claims:
        cit = c["citations"][0]
        parts.append("%s（出处：%s）" % (c["text"], _loc_text(cit)))
    head = ""
    if version_note:
        head = "【版本提示】" + version_note["message"] + "。"
    if status == "partial":
        head += "【部分覆盖】只找到部分依据，以下为原文可确认的内容。"
    if any("冲突" in n for n in notes):
        head += "【版本冲突】同一问题在不同版本上说法不同，见 conflicts.json。"
    return head + " ".join(parts)


def _loc_text(cit: dict) -> str:
    f = cit["file"]
    loc = cit["locator"]
    bits = [f]
    if loc.get("page"):
        bits.append("第%d页" % loc["page"])
    if loc.get("paragraph"):
        bits.append("第%d段" % loc["paragraph"])
    if loc.get("line"):
        bits.append("第%d行" % loc["line"])
    bits.append(str(cit.get("version_id") or ""))
    return "，".join(bits)


def _abstain_text(question: str, missing: dict, readable: list[dict], unreadable_names: list[str]) -> str:
    n_files = len(readable)
    n_pass = missing.get("searched_passages", 0)
    mt = "、".join(missing.get("missing_terms") or []) or "（无具体缺失词）"
    txt = ("知识库中未找到可支持该问题的原文依据，因此不作答（弃权）。"
           "已检索 %d 个可读文件、%d 个文本块，未命中或仅弱命中关键概念：%s。"
           % (n_files, n_pass, mt))
    if unreadable_names:
        txt += "另有 %d 个文件不可读/无文本层（%s），可能相关但无法核实。" % (
            len(unreadable_names), "、".join(unreadable_names[:5]))
    txt += "若需回答，请补充包含上述概念的文档，或提供可解析的文本层。"
    return txt


def _level(conf) -> str:
    try:
        c = float(conf or 0.0)
    except (TypeError, ValueError):
        return "low"
    if c >= 0.65:
        return "high"
    if c >= 0.4:
        return "medium"
    return "low"


def _used_versions(claims: list[dict]) -> list[dict]:
    out = {}
    for c in claims:
        cit = c["citations"][0]
        out[cit["version_id"]] = {"version_id": cit["version_id"], "file": cit["file"], "sha256": cit["sha256"]}
    return list(out.values())


def _current_vid(vinfo: dict, group: str):
    for g in vinfo.get("groups", []):
        if g["group_id"] == group:
            return g["current_version_id"]
    return None


def _current_label(vinfo: dict, group: str) -> str:
    for g in vinfo.get("groups", []):
        if g["group_id"] == group:
            return "v%d" % g["n_versions"]
    return "?"
