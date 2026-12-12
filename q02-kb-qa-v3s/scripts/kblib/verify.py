# -*- coding: utf-8 -*-
"""独立复核：拿 answers.jsonl 里的每条 citation 回到**磁盘原文**验证。

四道检查（任一不过即 FAIL，不静默降级）：
  F1 文件存在且可读；
  F2 记录的文件 sha256 与磁盘重算值一致（防止引用「另一个版本」）；
  F3 locator.char_span 在原文里可解析，且 span 内文本与 quote **空白归一化后**一致；
  F4 纯文本类文件额外做一次硬校验：quote 归一化后必须出现在解码后的原始字节里
     （不依赖抽取器，排除「抽取器记错」）。

容错仅限空白（空格/换行/全角空格）差异，不改字、不做同义匹配。
"""
from __future__ import annotations

import json
import os

from .ingest import _decode_text, _one_file
from .text import norm_key


def find_normalized_span(text: str, quote: str) -> tuple[int, int] | None:
    """在原文里按「空白归一化」查找 quote，返回**原始文本**的 [start,end)。

    不能用归一化串里的下标直接当原始下标：空白折叠会让两者错位（本包自测抓到的 repair bug）。
    这里建 归一化字符 → 原始下标 的映射，再回填。
    """
    q = norm_key(quote)
    if not q:
        return None
    chars: list[str] = []
    idx: list[int] = []
    for i, ch in enumerate(text):
        if ch.isspace() or ch == "\u3000":
            if chars and chars[-1] == " ":
                continue
            chars.append(" ")
            idx.append(i)
        else:
            for c in ch.lower():
                chars.append(c)
                idx.append(i)
    hay = "".join(chars)
    p = hay.find(q)
    if p < 0:
        return None
    return idx[p], idx[p + len(q) - 1] + 1


def verify(input_dir: str, answers: list[dict], evidence_map: dict | None = None) -> dict:
    ev_index = {}
    if evidence_map:
        for item in evidence_map.get("items", []):
            ev_index[(item.get("qid"), item.get("claim_id"))] = item
    cache: dict[str, dict] = {}
    items: list[dict] = []
    for a in answers:
        qid = a.get("qid")
        for c in a.get("claims") or []:
            for cit in c.get("citations") or []:
                items.append(_check_one(input_dir, qid, c, cit, cache))
    total = len(items)
    ok = [i for i in items if i["status"] == "ok"]
    hit_rate = round(len(ok) / total, 4) if total else 1.0
    reasons: dict[str, int] = {}
    for i in items:
        if i["status"] != "ok":
            reasons[i["status"]] = reasons.get(i["status"], 0) + 1
    # ---- v0.3s 新增：**只读的附加健康指标**，不改变任何 status / hit_rate ----
    line_checked = [i for i in items if i.get("line_anchor_ok") is not None]
    line_bad = [i for i in line_checked if i.get("line_anchor_ok") is False]
    return {
        "total_citations": total,
        "verified": len(ok),
        "failed": total - len(ok),
        "hit_rate": hit_rate,
        "failure_reasons": reasons,
        "tolerance": "whitespace_only",
        "items": items,
        "advisory": {
            "note": "以下指标只供审计，**不影响** verified / hit_rate / 任何 check 的 PASS",
            "line_anchor_checked": len(line_checked),
            "line_anchor_inconsistent": len(line_bad),
            "line_anchor_inconsistent_items": [
                {"qid": i.get("qid"), "claim_id": i.get("claim_id"), "file": i.get("file"),
                 "locator_line": (i.get("locator") or {}).get("line"),
                 "actual_line": i.get("actual_line")} for i in line_bad[:5]],
            "ocr_derived_citations": len([i for i in items if i.get("verify_basis") == "ocr_text_cache"]),
            "wrong_locator_with_unique_quote": len(
                [i for i in items if i.get("status") == "wrong_locator"
                 and (i.get("quote_occurrences") or 0) == 1]),
            "max_quote_occurrences": max([i.get("quote_occurrences") or 0 for i in items] or [0]),
        },
    }


def _check_one(input_dir: str, qid, claim: dict, cit: dict, cache: dict) -> dict:
    rel = cit.get("file")
    base = {"qid": qid, "claim_id": claim.get("claim_id"), "file": rel,
            "version_id": cit.get("version_id"), "locator": cit.get("locator")}
    path = os.path.join(input_dir, rel or "")
    if not rel or not os.path.isfile(path):
        return dict(base, status="file_missing", detail="文件不存在：%s" % rel)
    rec = cache.get(rel)
    if rec is None:
        rec = _one_file(path, input_dir)
        # v0.3s：OCR 派生文本的引用要能被复核。
        # 复核器**不重新跑 OCR**（那会慢且不可重复）；它只复用 ingest 阶段按文件 sha256
        # 落盘的 OCR 缓存 —— 于是"识别出的文本"是可重复的，引文仍然可以被逐字符核对，
        # 只是复核依据是缓存的 OCR 文本（标 verify_basis=ocr_text_cache），不是 PDF 字节。
        # 没有缓存就如实判 unreadable，绝不假装复核通过。
        if not rec.get("readable") and rel.lower().endswith(".pdf"):
            cached = _ocr_cache_text(rec.get("sha256"))
            if cached:
                rec = dict(rec)
                rec.update({"readable": True, "text": cached, "extractor": "ocr",
                            "_verify_basis": "ocr_text_cache"})
        cache[rel] = rec
    if cit.get("sha256") and rec.get("sha256") != cit["sha256"]:
        return dict(base, status="sha_mismatch",
                    detail="记录 sha256 与磁盘不一致（引用版本可能已变）")
    if not rec.get("readable"):
        return dict(base, status="unreadable", detail="文件不可读：%s" % rec.get("unreadable_reason"))
    text = rec.get("text") or ""
    quote = cit.get("quote") or ""
    # v0.3s 附加信息：OCR 派生文本的引用只能在缓存的 OCR 文本上复核（不是 PDF 字节里）
    extra = {"quote_occurrences": (norm_key(text).count(norm_key(quote)) if quote else 0),
             "verify_basis": rec.get("_verify_basis") or
                             ("ocr_text_cache" if rec.get("extractor") == "ocr"
                              else "extracted_text")}
    if not norm_key(quote):
        return dict(base, status="empty_quote", detail="quote 为空", **extra)
    span = (cit.get("locator") or {}).get("char_span")
    if not (isinstance(span, list) and len(span) == 2):
        return dict(base, status="locator_invalid", detail="char_span 缺失或形状非法", **extra)
    try:
        s, e = int(span[0]), int(span[1])
    except (TypeError, ValueError):
        return dict(base, status="locator_invalid", detail="char_span 非整数", **extra)
    if not (0 <= s < e <= len(text)):
        return dict(base, status="locator_out_of_range",
                    detail="char_span %s 超出抽取文本长度 %d" % (span, len(text)), **extra)
    actual_line = text.count("\n", 0, s) + 1
    extra["actual_line"] = actual_line
    extra["line_anchor_ok"] = _line_anchor_ok(cit, actual_line)
    at_span = text[s:e]
    if norm_key(at_span) == norm_key(quote):
        status, detail = "ok", "span 内文本与 quote 完全一致（空白归一化）"
    elif norm_key(quote) in norm_key(text):
        span2 = find_normalized_span(text, quote)
        pos = span2[0] if span2 else -1
        extra["offset_drift"] = (pos - s) if pos >= 0 else None
        return dict(base, status="wrong_locator",
                    detail="quote 能在全文找到，但不在给定 char_span（原文偏移 %d）" % pos, **extra)
    else:
        return dict(base, status="quote_not_found",
                    detail="quote 在抽取文本中不存在（疑似改写或伪造）", **extra)
    hard = _hard_check(rec, path, quote)
    if hard == "quote_not_in_bytes":
        return dict(base, status="quote_not_in_raw_bytes",
                    detail="结构化检查通过，但 quote 不在原始文本字节里（抽取器可能错位）", **extra)
    return dict(base, status=status, detail=detail, hard_check=hard, **extra)


def _line_anchor_ok(cit: dict, actual_line: int):
    """附加校验（**不影响 PASS/FAIL**）：locator.line 与 char_span 推出的行号是否一致。

    两者是同一坐标的"给人看的凭据"和"给机器用的凭据"，互相矛盾时应当被发现；
    但历史产物可能只写了其中一个，因此缺失时返回 None（不判错）。
    """
    line = (cit.get("locator") or {}).get("line")
    if line is None:
        return None
    try:
        return int(line) == int(actual_line)
    except (TypeError, ValueError):
        return None


def _ocr_cache_text(sha256: str | None) -> str:
    """复用 ingest 落盘的 OCR 缓存文本（按文件 sha256 索引）。没有缓存返回 ""。"""
    if not sha256:
        return ""
    try:
        from . import ocr as _ocr
        cached = _ocr._read_cache(sha256, _ocr.MAX_OCR_PAGES)
    except Exception:
        return ""
    if not cached:
        return ""
    texts = cached.get("page_texts") or []
    if not any((t or "").strip() for t in texts):
        return ""
    text, _pages = _ocr.pack_pages(texts)
    return text


def _hard_check(rec: dict, path: str, quote: str) -> str:
    if rec.get("extractor") != "plain-text":
        return "skipped_non_text"
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return "skipped_read_error"
    txt, _ = _decode_text(data)
    if txt is None:
        return "skipped_decode_error"
    return "ok" if norm_key(quote) in norm_key(txt) else "quote_not_in_bytes"


def tamper_check(input_dir: str, answers: list[dict], n: int = 1) -> dict:
    """自证校验灵敏度：把第 n 条 quote 改一个字，复核必须失败。"""
    import copy
    tampered = copy.deepcopy(answers)
    done = 0
    targets = []
    for a in tampered:
        for c in a.get("claims") or []:
            for cit in c.get("citations") or []:
                q = cit.get("quote") or ""
                if len(q) < 4:
                    continue
                i = len(q) // 3
                repl = "X" if q[i] != "X" else "Y"
                cit["quote"] = q[:i] + repl + q[i + 1:]
                targets.append({"qid": a.get("qid"), "claim_id": c.get("claim_id"), "file": cit.get("file")})
                done += 1
                if done >= n:
                    break
            if done >= n:
                break
        if done >= n:
            break
    if done == 0:
        return {"ran": False, "reason": "no_citation_to_tamper"}
    rep = verify(input_dir, tampered)
    caught = len([i for i in rep["items"] if i["status"] != "ok"])
    return {
        "ran": True, "tampered": done, "targets": targets,
        "caught": caught,
        "hit_rate_after_tamper": rep["hit_rate"],
        "verdict": "PASS" if caught >= done else "FAIL",
        "detail": "把 %d 条 quote 各改 1 个字符后复核，%d 条被判失败（>0 说明校验不是恒真）"
                  % (done, caught),
    }


def load_answers(path: str) -> list[dict]:
    out = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def load_json(path: str) -> dict:
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def repair(input_dir: str, answers: list[dict]) -> tuple[list[dict], list[dict]]:
    """第 2 轮：按复核结果修引用（重新定位 / 丢掉无法核实的 claim / 降级为弃权）。

    返回 (actions, answers)。改动只发生在产物里，绝不改原文件。
    """
    actions: list[dict] = []
    rep = verify(input_dir, answers)
    failed = [i for i in rep["items"] if i["status"] != "ok"]
    if not failed:
        return actions, answers
    cache: dict[str, dict] = {}
    idx = {(a.get("qid"), c.get("claim_id"), (c.get("citations") or [{}])[0].get("file")): (a, c)
           for a in answers for c in (a.get("claims") or [])}
    drop = set()
    for f in failed:
        key = (f["qid"], f["claim_id"], f["file"])
        pair = idx.get(key)
        if not pair:
            continue
        a, c = pair
        cit = c["citations"][0]
        if f["status"] == "wrong_locator":
            rec = cache.get(f["file"])
            if rec is None:
                rec = _one_file(os.path.join(input_dir, f["file"]), input_dir)
                cache[f["file"]] = rec
            text = rec.get("text") or ""
            quote = cit.get("quote") or ""
            span = find_normalized_span(text, quote)
            if span:
                cit["locator"]["char_span"] = [span[0], span[1]]
                cit["locator"]["line"] = text.count("\n", 0, span[0]) + 1
                actions.append({"action": "relocate", "qid": f["qid"], "claim_id": f["claim_id"],
                                "file": f["file"], "status_before": f["status"],
                                "detail": "quote 在原文可找到，char_span 改为实际偏移 [%d,%d]"
                                          % (span[0], span[1])})
                continue
        drop.add(key)
        actions.append({"action": "drop_claim", "qid": f["qid"], "claim_id": f["claim_id"],
                        "file": f["file"], "status_before": f["status"],
                        "detail": "无法在原文核实该引用，按诚实性要求移除该 claim（不保留未核实的引文）"})
    for key in drop:
        pair = idx.get(key)
        if not pair:
            continue
        a, c = pair
        a["claims"] = [x for x in (a.get("claims") or []) if x is not c]
    for a in answers:
        if a.get("claims"):
            continue
        if a.get("status") != "abstained":
            a["status"] = "abstained"
            a["answer"] = ("引用复核未通过：原引用无法在原文按 locator 核实，已降级为弃权（不输出未核实的答案）。"
                           "请检查文件是否被替换或权限变化。")
            a["missing_evidence"] = {"reason": "citation_unverifiable",
                                     "detail": "提取的引文无法在给定文件/偏移上复核，故弃权",
                                     "missing_terms": [], "what_would_help": "重新运行或确认文件未被替换"}
            # 与 answer.answer_all 的弃权口径保持一致：每条弃权都要有可审计的校准记录
            a["abstention_calibration"] = {
                "reason": "citation_unverifiable",
                "policy": "复核不通过的引文被移除后该题已无 claim，按诚实性降级为弃权；"
                          "这不是覆盖率不足，而是引用无法核实",
                "threshold_abstain": None,
                "near_threshold": False,
            }
            a["confidence"] = 0.0
            actions.append({"action": "downgrade_to_abstain", "qid": a.get("qid"),
                            "detail": "该题已无通过复核的 claim，状态改为 abstained"})
    return actions, answers
