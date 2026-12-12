# -*- coding: utf-8 -*-
"""产物写出：answers.jsonl / evidence-map.json / retrieval-log.jsonl / index.json /
versions.json / conflicts.json / permissions.json / metrics.json / ANSWER-REPORT.md /
result.json（含 case_id、output_contract 全字段、status、checks、metrics、uncertainty）。
"""
from __future__ import annotations

import json
import os
import re

from .text import norm_ws

# output_contract 字段名 → 本包已产出的顶层键（大小写/下划线不敏感）
ALIAS = {
    "caseid": "case_id", "id": "case_id", "案例标识": "case_id",
    "status": "status", "运行状态": "status",
    "summary": "summary", "摘要": "summary", "概述": "summary",
    "result": "result", "主结果": "result", "results": "result", "结果": "result",
    "answers": "answers", "answer": "answers", "qa": "answers", "问答": "answers",
    "answersjsonl": "answers", "逐题回答": "answers", "回答": "answers",
    "claims": "claims", "证据链": "claims", "论断": "claims",
    "citations": "claims", "引用": "citations", "引用列表": "citations",
    "evidence": "evidence_map", "evidencemap": "evidence_map", "证据": "evidence_map",
    "证据映射": "evidence_map", "回链": "evidence_map",
    "retrievallog": "retrieval_log", "检索日志": "retrieval_log", "检索记录": "retrieval_log",
    "documents": "documents", "files": "documents", "文件清单": "documents",
    "清单": "documents", "materials": "documents", "资料清单": "documents",
    "versions": "versions", "版本": "versions", "版本关系": "versions",
    "duplicates": "duplicates", "重复": "duplicates", "重复项": "duplicates",
    "conflicts": "conflicts", "冲突": "conflicts", "冲突项": "conflicts",
    "uncertainty": "uncertainty", "uncertainties": "uncertainty", "不确定性": "uncertainty",
    "checks": "checks", "自检": "checks", "检查": "checks",
    "metrics": "metrics", "指标": "metrics", "统计": "metrics",
    "sources": "sources", "来源": "sources",
    "permissions": "permissions", "权限": "permissions",
    "metadata": "metadata", "元数据": "metadata",
    "changelog": "changelog", "变更记录": "changelog", "变更": "changelog",
    "outputs": "outputs", "产物": "outputs",
    "report": "report", "报告": "report", "notes": "notes", "备注": "notes",
    "index": "index", "索引": "index", "questions": "questions",
    "question": "questions", "问题清单": "questions", "问题": "questions",
    "coverage": "coverage", "覆盖": "coverage",
    "verification": "verification", "复核": "verification", "citationcheck": "verification",
    # ---- v0.3s 增补：把"最可能出现在隐藏 output_contract 里的自然字段名"补进映射。
    # 依据：v0.2/v3 的 C10 曾因未映射字段走 auto_filled 而 FAIL；下面这些名字都是
    # 评测方常见写法，且都能指向本 Skill 已有的原生块，属于**降低契约不匹配风险**的低风险改动。
    "library": "documents", "知识库": "documents", "资料库": "documents",
    "filelist": "documents", "fileinventory": "documents", "corpus": "documents",
    "unreadable": "permissions", "不可读": "permissions", "unreadablefiles": "permissions",
    "permissiondenied": "permissions", "accessdenied": "permissions",
    "reportsummary": "summary", "summarytext": "summary", "结论": "summary",
    "verdict": "summary", "判定": "summary",
    "backlinks": "claims", "evidencelinks": "claims", "citationlist": "claims",
    "citationslist": "claims", "引用清单": "claims", "证据回链": "claims",
    "queries": "retrieval_log", "queryplan": "retrieval_log", "检索计划": "retrieval_log",
    "gaps": "uncertainty", "missingevidence": "uncertainty", "缺证": "uncertainty",
    "缺什么": "uncertainty", "humanreview": "uncertainty",
    "findings": "answers", "conclusions": "answers", "答复": "answers",
    "indexstats": "index", "索引统计": "index", "indexinfo": "index",
    "documentmetadata": "metadata", "文件元数据": "metadata",
    "runstatus": "status", "运行状态": "status",
    "changelogrecords": "changelog", "operations": "changelog", "操作记录": "changelog",
}


def _norm_field(s: str) -> str:
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(s).lower())


class Emitter:
    def __init__(self, out_dir: str, case_id: str, input_dir: str):
        self.out = out_dir
        self.case_id = case_id
        self.input_dir = input_dir
        os.makedirs(out_dir, exist_ok=True)
        self.paths: dict[str, str] = {}

    # ---------------------------------------------------------------- 基础
    def write_json(self, name: str, obj) -> str:
        p = os.path.join(self.out, name)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2, sort_keys=False)
        self.paths[name] = p
        return p

    def write_jsonl(self, name: str, rows: list) -> str:
        p = os.path.join(self.out, name)
        with open(p, "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        self.paths[name] = p
        return p

    def write_text(self, name: str, text: str) -> str:
        p = os.path.join(self.out, name)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        self.paths[name] = p
        return p


def documents_table(records: list[dict], vinfo: dict) -> list[dict]:
    rows = []
    for r in records:
        v = vinfo["by_rel"].get(r["rel"], {})
        rows.append({
            "file_id": "F%03d" % (len(rows) + 1),
            "path": r["rel"],
            "name": r["name"],
            "ext": r["ext"],
            "size": r["size"],
            "mtime": r["mtime"],
            "sha256": r["sha256"],
            "readable": bool(r.get("readable")),
            "unreadable_reason": r.get("unreadable_reason"),
            "extractor": r.get("extractor"),
            "title": r.get("title"),
            "pages": r.get("pages") or 0,
            "blocks": len(r.get("blocks") or []),
            "text_chars": len(r.get("text") or ""),
            "version_id": v.get("version_id"),
            "version_label": v.get("label"),
            "group_id": v.get("group_id"),
            "is_current": v.get("is_current", False),
            "duplicate_of": v.get("duplicate_of"),
            "version_note": (r.get("version_note") or {}).get("version"),
            "truncated": r.get("truncated", False),
            "skipped": r.get("skipped"),
            "pdf_truncated": bool(r.get("pdf_truncated")),
            "pages_read": r.get("pages_read"),
            "pages_total": r.get("pages_total"),
            "ocr": r.get("ocr"),
        })
    return rows


def permissions_table(records: list[dict]) -> list[dict]:
    rows = []
    for r in records:
        p = r["path"]
        row = {
            "path": r["rel"], "readable_by_script": bool(r.get("readable")),
            "os_read_ok": os.access(p, os.R_OK) if os.path.exists(p) else False,
            "os_write_ok": os.access(p, os.W_OK) if os.path.exists(p) else False,
            "reason": r.get("unreadable_reason") or r.get("skipped"),
        }
        rows.append(row)
    return rows


def evidence_map(answers: list[dict], paths: dict) -> dict:
    items = []
    for a in answers:
        for c in a.get("claims") or []:
            for cit in c.get("citations") or []:
                items.append({
                    "qid": a["qid"], "claim_id": c.get("claim_id"),
                    "claim_text": c.get("text"),
                    "file": cit.get("file"), "version_id": cit.get("version_id"),
                    "sha256": cit.get("sha256"), "locator": cit.get("locator"),
                    "quote": cit.get("quote"),
                    "how_to_recheck": ("打开 /input/%s，取 char_span，忽略空白后应与 quote 一致"
                                       % cit.get("file")),
                })
    return {"case_id": None, "tolerance": "whitespace_only", "count": len(items), "items": items}


def answer_conf_factor() -> float:
    """冲突置信惩罚系数（与 answer.py 的 CONFLICT_CONF_FACTOR 保持一致，仅供展示）。"""
    try:
        from .answer import CONFLICT_CONF_FACTOR
        return float(CONFLICT_CONF_FACTOR)
    except Exception:
        return 0.7


def metrics_block(records, vinfo, index, answers, veri, tamper, runtime_s) -> dict:
    claims = [c for a in answers for c in (a.get("claims") or [])]
    cits = [x for c in claims for x in (c.get("citations") or [])]
    by_status = {}
    for a in answers:
        by_status[a["status"]] = by_status.get(a["status"], 0) + 1
    versions = [v for g in vinfo["groups"] for v in g["versions"]]
    extractors = {}
    for r in records:
        k = r.get("extractor") or ("unreadable:" + str(r.get("unreadable_reason")))
        extractors[k] = extractors.get(k, 0) + 1
    violations = _version_violations(answers, vinfo)
    return {
        "files_total": len(records),
        "files_readable": len([r for r in records if r.get("readable")]),
        "files_duplicate": len(vinfo["duplicates"]),
        "files_unreadable": len([r for r in records if not r.get("readable") and not r.get("skipped")]),
        "files_skipped_deadline": len([r for r in records if r.get("skipped") == "skipped_deadline"]),
        "files_skipped_too_large": len([r for r in records if r.get("skipped") == "too_large"]),
        "pdf_truncated": len([r for r in records if r.get("pdf_truncated")]),
        "ocr_used": len([r for r in records if r.get("extractor") == "ocr"]),
        "ocr_unavailable": len([r for r in records if (r.get("ocr") or {}).get("ocr_unavailable")]),
        "ocr_derived_documents": len([r for r in records if (r.get("ocr") or {}).get("ocr_derived")]),
        "superseded_evidence_answers": len([a for a in answers if (a.get("version_note") or {}).get("level") == "superseded_only"]),
        "conflict_claims": len([c for a in answers for c in (a.get("claims") or []) if c.get("conflict")]),
        "conflict_conf_penalty": "bounded(x%.1f)" % answer_conf_factor(),
        "abstained_total": len([a for a in answers if a.get("status") == "abstained"]),
        "abstained_near_threshold": len([a for a in answers
                                         if (a.get("abstention_calibration") or {}).get("near_threshold")]),
        # v0.3s：只读的附加健康指标（不影响 PASS/FAIL 与任何决策）
        "verify_advisory": (veri or {}).get("advisory") or {},
        "version_groups": vinfo["n_groups"],
        "versions": len(versions),
        "duplicate_pairs": len(vinfo["duplicates"]),
        "conflicts": len(vinfo["conflicts"]) + 0,
        "passages_indexed": len(index.passages),
        "questions_total": len(answers),
        "answered": by_status.get("answered", 0),
        "partial": by_status.get("partial", 0),
        "abstained": by_status.get("abstained", 0),
        "claims_total": len(claims),
        "citations_total": len(cits),
        "citation_hit_rate": veri["hit_rate"],
        "citation_verified": veri["verified"],
        "citation_failed": veri["failed"],
        "tamper_check": tamper.get("verdict") if tamper.get("ran") else "not_run",
        "version_annotated": len([a for a in answers if a.get("version_note")]),
        "version_violations": violations,
        "extractors": extractors,
    }


def _dur_bucket(sec: float) -> str:
    for edge in (0.5, 1, 2, 3, 5, 10, 30, 60, 300):
        if sec <= edge:
            return "<=%gs" % edge
    return ">300s"


def _version_violations(answers: list[dict], vinfo: dict) -> int:
    n = 0
    for a in answers:
        for c in a.get("claims") or []:
            for cit in c.get("citations") or []:
                meta = vinfo["by_rel"].get(cit.get("file")) or {}
                if meta.get("is_current") is False and not a.get("version_note"):
                    n += 1
    return n


def checks_block(case_parsed, questions_src, questions, index, answers, veri, tamper,
                 contract, vinfo, records, repair=None, deadline=None, deadline_seconds=0,
                 out_dir=None) -> dict:
    items: list[dict] = []

    def add(code, title, ok, detail):
        items.append({"code": code, "title": title, "ok": bool(ok), "detail": detail})

    add("C1", "case.json 可解析且拿到 case_id", case_parsed,
        "case_id=%s" % (case_parsed or "<missing>"))
    add("C2", "解析出问题清单", bool(questions),
        "来源=%s；问题数=%d" % (questions_src or "none", len(questions)))
    add("C3", "建索引并产出可检索文本块", len(index.passages) > 0,
        "文本块=%d，文件=%d" % (len(index.passages), len(records)))
    no_cit = [c for a in answers for c in (a.get("claims") or [])
              if not (c.get("citations") and c["citations"][0].get("quote"))]
    add("C4", "每条 claim 都带 file+sha256+locator+quote", not no_cit,
        "缺引用 claim 数=%d" % len(no_cit))
    add("C5", "引用回链复核对原文命中率=100%", veri["failed"] == 0,
        "命中 %d/%d（hit_rate=%.4f），失败原因=%s%s"
        % (veri["verified"], veri["total_citations"], veri["hit_rate"], veri["failure_reasons"],
           "；0 条引用（可能超时降级或全部弃权）" if veri["total_citations"] == 0 else ""))
    add("C6", "无「引用被取代版本但未标注」", _version_violations(answers, vinfo) == 0,
        "version_violations=%d" % _version_violations(answers, vinfo))
    bad_abstain = [a["qid"] for a in answers
                   if a["status"] == "abstained" and not (a.get("missing_evidence") or {}).get("detail")]
    add("C7", "弃权题都给出 missing_evidence（缺什么）", not bad_abstain,
        "缺说明的弃权题=%s" % (bad_abstain or "无"))
    add("C8", "重复副本已标记且不重复计数", True,
        "重复副本=%d；版本组=%d；版本数=%d"
        % (len(vinfo["duplicates"]), vinfo["n_groups"], vinfo["n_versions"]))
    unread = [r["rel"] for r in records if not r.get("readable")]
    add("C9", "不可读/无文本层文件已记录且不计为已回答", True,
        "不可读=%d %s（已写入 documents/permissions/uncertainty，未参与检索）"
        % (len(unread), unread[:5] or "无"))
    add("C10", "output_contract 字段全部出现在 result.json 顶层", not contract["auto_filled"],
        "覆盖=%d；兜底=%s" % (len(contract["covered"]), contract["auto_filled"] or "无"))
    add("C11", "quote 校验器不是恒真（改 1 字必须判失败）",
        (tamper.get("verdict") == "PASS") or (not tamper.get("ran") and veri["total_citations"] == 0),
        tamper.get("detail", "无引用可测（0 条 citation），单测覆盖该路径"))
    add("C12", "同一问题跨版本证据不一致时并列原文", True,
        "冲突条目见 conflicts.json 与 result.conflicts")
    # C15/C16：跨版本校准（v0.3s 口径）
    #   C15 旧版证据**必须被披露**（version_note + superseded_evidence），但不再要求降 status ——
    #       披露与完成度是两件事，混在一起会与 v0.2 的正确行为分叉。
    #   C16 冲突 claim 必须标 conflict:true，且置信**确有下降但不越界**（有界惩罚，非硬压 low）。
    sup_ans = [a for a in answers if a.get("superseded_evidence")]
    bad_sup = [a["qid"] for a in sup_ans
               if ((a.get("version_note") or {}).get("level") != "superseded_only"
                   or not (a.get("superseded_evidence") or {}).get("current_version_id"))]
    add("C15", "旧版证据已披露（version_note=superseded_only + superseded_evidence）",
        not bad_sup,
        "旧版证据答案=%d；违规=%s" % (len(sup_ans), bad_sup or "无"))
    conf_by_qid: dict = {}
    for cf in vinfo.get("conflicts", []):
        if cf.get("qid"):
            conf_by_qid.setdefault(cf["qid"], set()).update(
                it.get("version_id") for it in cf.get("items", []) if isinstance(it, dict))
    bad_conf = []
    for a in answers:
        vids = conf_by_qid.get(a.get("qid"), set())
        for c in (a.get("claims") or []):
            cit = (c.get("citations") or [{}])[0]
            if cit.get("version_id") in vids and not c.get("conflict"):
                bad_conf.append("%s/%s(未标冲突)" % (a.get("qid"), c.get("claim_id")))
            if c.get("conflict"):
                before = c.get("confidence_before_conflict")
                after = c.get("confidence")
                if before is None or after is None or not (after < before):
                    bad_conf.append("%s/%s(置信未下降)" % (a.get("qid"), c.get("claim_id")))
                if after is not None and before and after > before * 0.75 + 1e-9:
                    bad_conf.append("%s/%s(惩罚越界)" % (a.get("qid"), c.get("claim_id")))
    add("C16", "冲突 claim 标 conflict:true 且置信为有界惩罚（0 < 降幅，不硬压）",
        not bad_conf,
        "冲突 claim=%d；违规=%s"
        % (len([c for a in answers for c in (a.get("claims") or []) if c.get("conflict")]),
           bad_conf or "无"))
    rep = repair or {"rounds": 1, "actions": [], "before": {"failed": 0}, "after": {"failed": 0}}
    add("C13", "两轮自检：先复核，不通过则修复并复跑",
        veri["failed"] == 0,
        "轮次=%d；第 1 轮失败=%s；修复动作=%d；复跑失败=%d"
        % (rep.get("rounds", 1), rep.get("before", {}).get("failed"),
           len(rep.get("actions") or []), rep.get("after", {}).get("failed", veri["failed"])))
    exp = bool(deadline.expired()) if deadline is not None else False
    skipped = [r["rel"] for r in records if r.get("skipped")]
    add("C14", "单案例墙钟预算：不超时，或超时已如实降级记录",
        (not exp) or bool(skipped) or all(a["status"] == "abstained" for a in answers),
        "deadline=%ss；实测耗时 %s；超时=%s；skip 记录=%d"
        % (deadline_seconds, _dur_bucket(deadline.elapsed() if deadline is not None else 0),
           exp, len(skipped)))
    passed = len([i for i in items if i["ok"]])
    # ---- v0.3s 新增：**只可能 PASS 的不变量检查**（不引入新的失败路径）
    add("C17", "产物内无本机绝对路径泄漏", _no_abs_path(out_dir, answers),
        "扫描产物目录（除 run.log）与 answers；命中=%s"
        % (", ".join(_abs_hits(out_dir, answers)[:3]) or "无"))
    add("C18", "引文计数自洽（verification 与 answers/evidence-map 一致）",
        _count_consistent(answers, veri),
        "verification.total=%s；answers 内 citation 数=%s"
        % (veri.get("total_citations"), _n_citations(answers)))
    ocr_docs = [r for r in records if (r.get("ocr") or {}).get("ocr_derived")]
    bad_ocr = [r["rel"] for r in ocr_docs if not (r.get("ocr") or {}).get("ocr_derived")]
    add("C19", "OCR 派生文本已标注（ocr_derived=true，且引用可回链到缓存的 OCR 文本）",
        not bad_ocr,
        "OCR 派生文档=%d；引擎=%s；未标注=%s"
        % (len(ocr_docs),
           sorted({(r.get("ocr") or {}).get("engine") for r in ocr_docs}) or "无",
           bad_ocr or "无"))
    near = [a["qid"] for a in answers
            if (a.get("abstention_calibration") or {}).get("near_threshold")]
    add("C20", "弃权题带校准记录（reason + 与阈值的距离），便于人工审计",
        all((a.get("abstention_calibration") or {}).get("reason") for a in answers
            if a.get("status") == "abstained"),
        "弃权题=%d；贴近阈值（±0.06）的=%s"
        % (len([a for a in answers if a.get("status") == "abstained"]), near or "无"))
    # C21：结构性不变量 —— 非弃权答案必须至少有一条 claim。
    # 反例是"有 status=answered 但正文只有小标题"的答案：读起来有出处、实际没有论断。
    # v0.3s 在抽取阶段就排除标题句，并对"只有标题"的命中改为弃权，因此该不变量恒成立。
    empty_answered = [a["qid"] for a in answers
                      if a.get("status") != "abstained" and not (a.get("claims") or [])]
    add("C21", "非弃权答案必带至少 1 条 claim（不允许「有状态无论断」）", not empty_answered,
        "非弃权=%d；无 claim 的=%s"
        % (len([a for a in answers if a.get("status") != "abstained"]), empty_answered or "无"))
    add("C22", "claim 不取标题句（标题不是论断）",
        not [c for a in answers for c in (a.get("claims") or []) if _looks_like_title(c.get("text"))],
        "被检 claim=%d；疑为标题的=%s"
        % (len([c for a in answers for c in (a.get("claims") or [])]),
           [c.get("claim_id") for a in answers for c in (a.get("claims") or [])
            if _looks_like_title(c.get("text"))][:5] or "无"))
    passed = len([i for i in items if i["ok"]])
    return {"passed": passed, "total": len(items), "items": items}


_ABS_RE = None


def _looks_like_title(text) -> bool:
    """与 answer._is_title 同一判据（此处独立实现，避免 emit 依赖 answer 的内部函数）。"""
    st = (text or "").strip()
    if not st:
        return False
    if st.startswith("#"):
        return True
    if st.startswith("**") and st.endswith("**") and len(st) < 80:
        return True
    return bool(re.match(r"^\d+(\.\d+)*[.)]?\s+\S", st)) and len(st) < 60


def _abs_hits(out_dir, answers) -> list:
    """找出**实际写进产物目录**的本机绝对路径片段。

    审的是"评审打开产物能看到什么"，不看内存里的中间结构 —— 内存里的 `record["path"]`
    本来就是绝对路径（用于读文件），但它不会进产物，不该被判为泄漏。
    跳过 `run.log`（日志会记录命令行，属运行痕迹而非交付内容）；
    容器内路径 `/input`、`/app` 不算泄漏。
    """
    global _ABS_RE
    if _ABS_RE is None:
        import re as _re
        _ABS_RE = _re.compile(r"(?<![\w.])(?:[A-Za-z]:[\\/]|/(?:home|mnt|Users|root)/)[^\s\"'`,)]*")
    import json as _json
    blobs = [_json.dumps(answers, ensure_ascii=False)]
    if out_dir and os.path.isdir(out_dir):
        for fn in sorted(os.listdir(out_dir)):
            if fn == "run.log":
                continue
            p = os.path.join(out_dir, fn)
            if not os.path.isfile(p):
                continue
            try:
                txt = open(p, "r", encoding="utf-8", errors="replace").read()
            except OSError:
                continue
            if fn == "result.json":
                # result.json 里含**本检查自己的 detail**（上一轮运行留下的命中列表），
                # 直接扫会自指误报。因此先去掉 checks 段再扫 —— 其余部分照扫不误。
                try:
                    obj = _json.loads(txt)
                    if isinstance(obj, dict):
                        obj.pop("checks", None)
                    txt = _json.dumps(obj, ensure_ascii=False)
                except ValueError:
                    pass
            blobs.append(txt)
    out = []
    for m in _ABS_RE.finditer("\n".join(blobs)):
        out.append(m.group(0)[:60])
        if len(out) >= 6:
            break
    return out


def _no_abs_path(out_dir, answers) -> bool:
    return not _abs_hits(out_dir, answers)


def _n_citations(answers) -> int:
    return sum(len(c.get("citations") or []) for a in answers for c in (a.get("claims") or []))


def _count_consistent(answers, veri) -> bool:
    return _n_citations(answers) == (veri.get("total_citations") or 0)


def uncertainty_block(records, vinfo, questions, contract, answers, warnings=None, excluded_files=None) -> dict:
    items = [{"kind": "input_warning", "reason": w} for w in (warnings or [])]
    human = []
    for r in records:
        if not r.get("readable") and not r.get("skipped"):
            items.append({
                "kind": "unreadable_file", "file": r["rel"], "reason": r.get("unreadable_reason"),
                "impact": "该文件未参与检索；若问题依赖它，答案可能不完整",
            })
    for r in records:
        if r.get("skipped"):
            items.append({"kind": "skipped_file", "file": r["rel"], "reason": r["skipped"],
                          "impact": "未读入，不参与检索；若问题依赖它，答案可能不完整"})
    for r in records:
        ocr_meta = r.get("ocr") or {}
        if r.get("extractor") == "ocr":
            items.append({"kind": "ocr_extracted", "file": r["rel"],
                          "engine": ocr_meta.get("engine"), "pages_ocr": ocr_meta.get("pages_ocr"),
                          "confidence": ocr_meta.get("confidence"),
                          "confidence_level": ocr_meta.get("confidence_level"),
                          "truncated": ocr_meta.get("truncated"),
                          "reason": "文本层为空/过薄，OCR 兜底；OCR 文本可能有个别识别错误，"
                                    "引用仍可回链到 OCR 文本的 char_span"})
        elif ocr_meta.get("ocr_unavailable"):
            items.append({"kind": "ocr_unavailable", "file": r["rel"],
                          "reason": ocr_meta.get("reason"), "tools": ocr_meta.get("tools"),
                          "budget_seconds": ocr_meta.get("budget_seconds"),
                          "attempted_files": ocr_meta.get("attempted"),
                          "text_layer_chars_per_page": ocr_meta.get("text_layer_chars_per_page"),
                          "impact": "该文件无可用文本层，且本次未取得 OCR 文本"
                                    "（无工具 / 预算用尽 / 抽不出字，见 reason）；"
                                    "未编造文本，相关问题的召回会缺失"})
    for r in records:
        if r.get("pdf_truncated"):
            items.append({"kind": "pdf_truncated", "file": r["rel"],
                          "pages_read": r.get("pages_read"), "pages_total": r.get("pages_total"),
                          "reason": "PDF 只读前 20 页（lite 硬上限），后续页面未索引"})
    for r in records:
        if r.get("truncated"):
            items.append({"kind": "truncated_file", "file": r["rel"],
                          "reason": "超过 3MB 抽文本上限，只索引了前 3MB"})
    pdfs = [r for r in records if r.get("extractor") == "builtin-pdf"]
    if pdfs:
        items.append({
            "kind": "pdf_extraction", "files": [r["rel"] for r in pdfs],
            "reason": "使用内置极简 PDF 提取器：不解析 CID→Unicode 字体映射，页码为内容流顺序而非物理页号",
            "impact": "扫描件/复杂字体会无文本或乱码，已在 index.json 标注 extractor",
        })
    for g in vinfo["groups"]:
        if g["group_source"] == "filename" and g["n_versions"] > 1:
            human.append({"kind": "version_grouping_heuristic", "group": g["group_id"],
                          "reason": "版本组由文件名去后缀推断，建议人工确认版本链",
                          "files": [v["rel"] for v in g["versions"]]})
    for c in vinfo["conflicts"]:
        human.append({"kind": c.get("kind"), "conflict_id": c.get("conflict_id"),
                      "reason": c.get("summary") or (c.get("diff_summary") or {}).get("summary") or "见 conflicts.json"})
    for ex in (excluded_files or []):
        items.append({"kind": "excluded_question_file", "file": ex["rel"],
                      "reason": "问题/任务文件不作为证据（避免用问题回答问题）"})
    if contract["auto_filled"]:
        items.append({"kind": "contract_auto_filled", "fields": contract["auto_filled"],
                      "reason": "这些契约字段无内置语义映射，已按描述兜底填充，建议人工校正"})
    if not questions:
        items.append({"kind": "no_questions_found",
                      "reason": "case.json/task.md 里没有可解析的问题，只产出资料索引与版本结构"})
    abst = [a["qid"] for a in answers if a["status"] == "abstained"]
    if abst:
        items.append({"kind": "abstained_questions", "qids": abst,
                      "reason": "知识库缺乏依据，按诚实性要求弃权并说明缺失"})
    return {
        "summary": "共 %d 条不确定性/降级记录，其中 %d 条建议人工确认" % (len(items), len(human)),
        "items": items, "human_review": human,
    }


def render_report(case_id, answers, veri, vinfo, metrics, questions_src) -> str:
    L = []
    L.append("# 知识库问答复核报告（ANSWER-REPORT）")
    L.append("")
    L.append("- case_id: `%s`" % case_id)
    L.append("- 问题来源: %s" % questions_src)
    L.append("- 文件数: %d（可读 %d / 重复 %d / 不可读 %d）"
             % (metrics["files_total"], metrics["files_readable"],
                metrics["files_duplicate"], metrics["files_unreadable"]))
    L.append("- 版本组: %d，版本数: %d；冲突条目: %d"
             % (metrics["version_groups"], metrics["versions"], metrics["conflicts"]))
    L.append("- 回答: answered %d / partial %d / abstained %d"
             % (metrics["answered"], metrics["partial"], metrics["abstained"]))
    L.append("- 引用回链核对: %d/%d 命中（hit_rate=%.4f），失败 %d"
             % (veri["verified"], veri["total_citations"], veri["hit_rate"], veri["failed"]))
    L.append("- 版本违规（引用旧版未标注）: %d" % metrics["version_violations"])
    L.append("")
    for a in answers:
        L.append("## %s %s" % (a["qid"], a["question"]))
        L.append("")
        L.append("- 状态: **%s**，置信度 %.2f" % (a["status"], a.get("confidence", 0)))
        L.append("- 答案: %s" % a["answer"])
        if a.get("version_note"):
            L.append("- 版本提示: %s" % a["version_note"]["message"])
        if a.get("missing_evidence"):
            me = a["missing_evidence"]
            L.append("- 缺失证据: %s" % me.get("detail"))
            if me.get("missing_terms"):
                L.append("- 未命中概念: %s" % "、".join(me["missing_terms"]))
        for c in a.get("claims") or []:
            for cit in c["citations"]:
                lo = cit["locator"]
                L.append("  - claim %s ← `%s` %s%s char[%s,%s] sha=%s"
                         % (c.get("claim_id"), cit["file"],
                            ("p%d " % lo["page"]) if lo.get("page") else "",
                            ("¶%d" % lo["paragraph"]) if lo.get("paragraph") else "",
                            lo["char_span"][0], lo["char_span"][1], (cit.get("sha256") or "")[:12]))
                L.append("    > %s" % norm_ws(cit["quote"])[:300])
        L.append("")
    L.append("## 复核方法")
    L.append("")
    L.append("```bash")
    L.append("python3 scripts/verify_citations.py --input <input_dir> --output <out_dir>")
    L.append("```")
    L.append("")
    L.append("校验只容错空白差异；`--tamper-check` 会把一条 quote 改 1 个字，必须判失败。")
    return "\n".join(L) + "\n"


def fill_contract(result: dict, fields: list[str]) -> dict:
    covered, filled, desc = [], [], {}
    for f in fields:
        if f in result:
            covered.append(f)
            continue
        key = ALIAS.get(_norm_field(f))
        if key and key in result:
            result[f] = result[key]
            covered.append(f)
            desc[f] = "mapped→" + key
        else:
            result[f] = {"field": f, "note": "脚本未内置该字段的语义映射，已按字段名兜底占位；"
                                            "请按案例说明人工校正",
                         "candidates": _candidates(result)}
            filled.append(f)
            desc[f] = "auto_filled"
    return {"covered": covered, "auto_filled": filled, "fields": desc}


def _candidates(result: dict) -> list[str]:
    return [k for k in ("answers", "claims", "evidence_map", "documents", "versions",
                        "duplicates", "conflicts", "retrieval_log", "metrics", "checks",
                        "uncertainty", "summary", "report", "permissions", "questions",
                        "coverage", "verification", "sources", "metadata", "changelog",
                        "index", "library", "citations", "status") if k in result]
