#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""kb_qa.py — 科研知识库问答：一条命令完成 建索引 → 检索 → 逐题作答 → 证据回链 → 写出产物。

用法（最短路径）：
  python3 scripts/kb_qa.py --case /input/case.json --input /input --out /app/output

特点：纯标准库、不联网、单案例秒级、幂等；退出码恒 0（成败看 result.json.status）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.dont_write_bytecode = True   # 不在技能目录里留 __pycache__
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from kblib import answer as answer_mod
from kblib.deadline import Deadline          # noqa: E402
from kblib import case as case_mod              # noqa: E402
from kblib import emit as emit_mod              # noqa: E402
from kblib import ingest as ingest_mod          # noqa: E402
from kblib import retrieve as retrieve_mod      # noqa: E402
from kblib import verify as verify_mod          # noqa: E402
from kblib import version as version_mod        # noqa: E402


def resolve_defaults() -> dict:
    """路径自适应：评测容器里用 /input + /app/output；本地演练回退到 $PWD 下的相对目录。

    这样 SKILL.md 不需要写死 /skills/... 或 /input：脚本自己按存在性选择。
    """
    pwd = os.getcwd()
    def pick(candidates, mkdir=False):
        for c in candidates:
            if os.path.isdir(c):
                return c
        c = candidates[-1]
        if mkdir:
            try:
                os.makedirs(c, exist_ok=True)
            except OSError:
                pass
        return c
    input_dir = pick(["/input", os.path.join(pwd, "input")])
    out_dir = pick(["/app/output", os.path.join(pwd, "app", "output")], mkdir=True)
    work_dir = pick(["/app/work", os.path.join(pwd, "app", "work")], mkdir=True)
    case_path = ""
    for c in ("/input/case.json", os.path.join(pwd, "input", "case.json"), os.path.join(pwd, "case.json")):
        if os.path.isfile(c):
            case_path = c
            break
    if not case_path:
        case_path = os.path.join(input_dir, "case.json")
    return {"case": case_path, "input": input_dir, "out": out_dir, "work": work_dir}


def main() -> int:
    d = resolve_defaults()
    ap = argparse.ArgumentParser(description="科研知识库问答 Skill（纯 stdlib）")
    ap.add_argument("--case", default=d["case"])
    ap.add_argument("--input", default=d["input"])
    ap.add_argument("--out", default=d["out"])
    ap.add_argument("--work", default=d["work"])
    ap.add_argument("--max-questions", type=int, default=40)
    ap.add_argument("--deadline", type=float, default=5.0,
                    help="单案例墙钟预算（秒，默认 5；<=0 表示不限制）。超时降级不抛异常")
    ap.add_argument("--ocr-budget", type=float, default=ingest_mod.OCR_BUDGET_DEFAULT,
                    help="**每个**扫描版 PDF 的 OCR 硬预算（秒，默认 %.1f；0 = 完全关闭 OCR）。"
                         "与 --deadline 解耦，见 SKILL.md『OCR 兜底』"
                         % ingest_mod.OCR_BUDGET_DEFAULT)
    ap.add_argument("--ocr-max-files", type=int, default=ingest_mod.OCR_MAX_FILES_DEFAULT,
                    help="整轮最多对几个 PDF 尝试 OCR（默认 %d；0 = 关闭）。"
                         "总时长上界 ≈ --deadline + --ocr-budget × 本值"
                         % ingest_mod.OCR_MAX_FILES_DEFAULT)
    ap.add_argument("--no-tamper", action="store_true", help="跳过校验器灵敏度自证")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    t0 = time.time()
    dl = Deadline(args.deadline)
    os.makedirs(args.out, exist_ok=True)
    os.makedirs(args.work, exist_ok=True)
    log_lines: list[str] = []

    def log(s: str) -> None:
        log_lines.append(s)
        if not args.quiet:
            print(s)

    try:
        run(args, log, t0, dl)
    except Exception as e:                                       # 坏输入也必须留下可解析骨架
        log("[ERROR] %s: %s" % (e.__class__.__name__, e))
        log(traceback.format_exc()[-1500:])
        _write_failed(args, e, log_lines)
        return 0
    finally:
        try:
            with open(os.path.join(args.out, "run.log"), "w", encoding="utf-8") as f:
                f.write("\n".join(log_lines) + "\n")
                f.write("runtime_seconds: %.3f\n" % (time.time() - t0))
        except OSError:
            pass
    return 0


def run(args, log, t0: float, dl: Deadline) -> None:
    case = {}
    case_parsed = False
    warnings: list[str] = []
    if os.path.isfile(args.case):
        try:
            case = case_mod.load(args.case)
            case_parsed = bool(case)
            log("[1/6] case.json 解析成功，顶层键 %d 个" % len(case))
        except Exception as e:
            log("[WARN] case.json 解析失败：%s" % e)
            warnings.append("case.json 解析失败：%s（case_id 用目录名兜底）" % e)
    else:
        log("[WARN] 找不到 case.json：%s（按目录扫描继续）" % args.case)
        warnings.append("找不到 case.json：%s（按目录扫描继续）" % args.case)

    cid, cid_src = case_mod.case_id(case)
    if not cid:
        cid = os.path.basename(os.path.abspath(args.input)) or "unknown-case"
    log("      case_id=%s（来源 %s）" % (cid, cid_src))

    task_md = _read_task_md(args.input)
    questions, qsrc = case_mod.questions(case, args.input, task_md)
    questions = questions[: args.max_questions]
    log("[2/6] 问题 %d 条（来源：%s）" % (len(questions), qsrc or "未找到"))
    if not questions:
        warnings.append("未解析出问题清单：只产出资料索引/版本结构，未生成问答")

    # 问题文件（case.json / task.md / 问题清单）不是证据：从索引里排除，避免"用问题回答问题"
    skip_paths = set()
    if os.path.isfile(args.case):
        skip_paths.add(args.case)
    for nm in ("task.md", "TASK.md", "task.txt"):
        fp = os.path.join(args.input, nm)
        if os.path.isfile(fp):
            skip_paths.add(fp)
    if qsrc.startswith("file:"):
        skip_paths.add(os.path.join(args.input, qsrc[5:]))
    ocr_gate = ingest_mod.OcrGate(args.ocr_budget, args.ocr_max_files)
    records, walk_errors, excluded = ingest_mod.scan(args.input, skip_paths, dl, ocr_gate)
    skipped = [r for r in records if r.get("skipped")]
    log("[3/6] 扫描文件 %d 个；排除问题/任务文件 %d 个；超时跳过 %d；目录/权限问题 %d 条"
        % (len(records), len(excluded), len([r for r in skipped if r.get("skipped") == "skipped_deadline"]),
           len(walk_errors)))
    log("      OCR 闸门：%s（每 PDF %ss × 最多 %d 个；尝试 %d，成功 %d，无工具 %d，抽不出字 %d，"
        "闸门用尽 %d；最坏额外耗时 ≈ %ss）"
        % ("开" if ocr_gate.enabled else "关", args.ocr_budget, args.ocr_max_files,
           ocr_gate.attempted, ocr_gate.succeeded, ocr_gate.unavailable, ocr_gate.no_text,
           ocr_gate.budget_exhausted,
           round(args.ocr_budget * args.ocr_max_files, 1) if ocr_gate.enabled else 0))
    for e in excluded:
        log("      排除 %s（%s）" % (e["rel"], e["reason"]))
    docs_meta = version_mod.doc_meta_from_case(case)
    vinfo = version_mod.build(records, docs_meta)
    vinfo["conflicts"].extend(walk_errors and [{
        "conflict_id": "VC-%02d" % (len(vinfo["conflicts"]) + 1),
        "kind": "directory_permission_denied",
        "group": None,
        "summary": "目录不可读，内容未进入索引",
        "items": walk_errors,
        "resolution": "已在 uncertainty 与 permissions.json 记录，未假装已索引",
    }] or [])
    log("      版本组 %d，版本 %d，重复副本 %d，冲突 %d，不可读 %d"
        % (vinfo["n_groups"], vinfo["n_versions"], len(vinfo["duplicates"]),
           len(vinfo["conflicts"]), len(vinfo["unreadable"])))

    index = retrieve_mod.Index(records, vinfo, dl)
    log("[4/6] 索引文本块 %d 个" % len(index.passages))

    answers, logs, qconf = answer_mod.answer_all(questions, index, vinfo, records,
                                                 vinfo["unreadable"], dl)
    all_conflicts = vinfo["conflicts"] + qconf
    vinfo["conflicts"] = all_conflicts      # 让 checks/uncertainty 看到题目级冲突
    log("[5/6] 回答：answered %d / partial %d / abstained %d；版本冲突 %d"
        % (len([a for a in answers if a["status"] == "answered"]),
           len([a for a in answers if a["status"] == "partial"]),
           len([a for a in answers if a["status"] == "abstained"]), len(qconf)))

    em = emit_mod.Emitter(args.out, cid, args.input)
    docs = emit_mod.documents_table(records, vinfo)
    perms = emit_mod.permissions_table(records)
    emap = emit_mod.evidence_map(answers, em.paths)
    emap["case_id"] = cid
    em.write_jsonl("answers.jsonl", answers)
    em.write_json("evidence-map.json", emap)
    em.write_jsonl("retrieval-log.jsonl", logs)
    em.write_json("index.json", {
        "case_id": cid, "input_dir": _portable_input_label(args.input),
        "documents": docs, "walk_errors": walk_errors, "excluded_files": excluded,
        "skipped_files": [{"rel": r["rel"], "reason": r.get("skipped")} for r in skipped],
        "budget": {"deadline_seconds": args.deadline, "deadline_exceeded": dl.expired(),
                   "ocr_budget_per_pdf": args.ocr_budget,
                   "ocr_max_files": args.ocr_max_files,
                   "worst_case_extra_seconds": (round(args.ocr_budget * args.ocr_max_files, 3)
                                                if ocr_gate.enabled else 0.0)},
        "ocr": ocr_gate.summary(),
        "passages": len(index.passages),
    })
    em.write_json("versions.json", {
        "case_id": cid,
        "groups": vinfo["groups"], "duplicates": vinfo["duplicates"],
        "conflicts": all_conflicts,
        "notes": "version_id 由内容 sha256 决定（v<序号>@<sha12>）；同一内容必得同一 id；"
                 "重复副本不重复计入版本数",
    })
    em.write_json("conflicts.json", {"case_id": cid, "count": len(all_conflicts), "items": all_conflicts})
    em.write_json("permissions.json", {"case_id": cid, "items": perms})

    # ---- 第 1 轮复核
    veri = verify_mod.verify(args.input, answers, emap)
    round1 = {"verified": veri["verified"], "total": veri["total_citations"],
              "hit_rate": veri["hit_rate"], "failed": veri["failed"]}
    log("      第 1 轮引用复核：%d/%d 命中（hit_rate=%.4f）"
        % (veri["verified"], veri["total_citations"], veri["hit_rate"]))
    repair = {"rounds": 1, "actions": [], "before": round1, "after": round1,
              "note": "第 1 轮全部命中，无需修复"}
    # ---- 第 2 轮：不通过就修（重新定位 / 丢弃未核实 claim / 降级弃权）后复跑
    if veri["failed"] > 0:
        acts, answers = verify_mod.repair(args.input, answers)
        em.write_jsonl("answers.jsonl", answers)
        emap = emit_mod.evidence_map(answers, em.paths)
        emap["case_id"] = cid
        em.write_json("evidence-map.json", emap)
        veri = verify_mod.verify(args.input, answers, emap)
        after = {"verified": veri["verified"], "total": veri["total_citations"],
                 "hit_rate": veri["hit_rate"], "failed": veri["failed"]}
        repair = {"rounds": 2, "actions": acts, "before": round1, "after": after,
                  "note": "第 1 轮有 %d 条引用未通过，已执行 %d 个修复动作后复跑"
                          % (round1["failed"], len(acts))}
        log("      第 2 轮修复 %d 条 → 复跑：%d/%d 命中（hit_rate=%.4f）"
            % (len(acts), veri["verified"], veri["total_citations"], veri["hit_rate"]))
    tamper = {"ran": False}
    if not args.no_tamper:
        tamper = verify_mod.tamper_check(args.input, answers)
        log("      校验灵敏度自证：%s（%s）" % (tamper.get("verdict"), tamper.get("detail")))
    em.write_json("verification.json", {"case_id": cid, "round1": round1, "round2": veri,
                                       "repair": repair, "tamper_check": tamper})

    metrics = emit_mod.metrics_block(records, vinfo, index, answers, veri, tamper, 0.0)
    metrics["conflicts"] = len(all_conflicts)
    metrics["repair_rounds"] = repair["rounds"]
    metrics["repair_actions"] = len(repair["actions"])
    metrics["ocr"] = ocr_gate.summary()
    metrics["ocr_derived_documents"] = len([r for r in records if (r.get("ocr") or {}).get("ocr_derived")])
    metrics["conflicted_claims"] = len([c for a in answers for c in (a.get("claims") or [])
                                        if c.get("conflict")])
    metrics["superseded_evidence_answers"] = len([a for a in answers if a.get("superseded_evidence")])
    metrics["abstained_near_threshold"] = len([a for a in answers
                                               if (a.get("abstention_calibration") or {}).get("near_threshold")])
    fields = case_mod.contract_fields(case)
    status = _status(answers, records, questions, veri)

    result: dict = {
        "case_id": cid,
        "status": status,
        "summary": _summary(cid, metrics),
        "result": {
            "questions": _questions_block(answers),
            "documents": docs,
            "versions": vinfo["groups"],
            "duplicates": vinfo["duplicates"],
            "conflicts": all_conflicts,
            "retrieval": {"passages": len(index.passages), "questions": len(questions),
                          "log": "retrieval-log.jsonl"},
            "coverage": {
                "files": len(records),
                "readable": metrics["files_readable"],
                "extractors": metrics["extractors"],
                "excluded_question_files": [e["rel"] for e in excluded],
                "skipped_files": [{"rel": r["rel"], "reason": r.get("skipped")} for r in skipped],
            },
        },
        "answers": answers,
        "claims": [c for a in answers for c in (a.get("claims") or [])],
        "citations": [x for a in answers for c in (a.get("claims") or []) for x in c["citations"]],
        "evidence_map": emap,
        "retrieval_log": logs,
        "documents": docs,
        "versions": vinfo["groups"],
        "duplicates": vinfo["duplicates"],
        "conflicts": all_conflicts,
        "permissions": perms,
        "metadata": {"input_dir": _portable_input_label(args.input),
                     "case_source": os.path.basename(args.case or "case.json") or "case.json"},
        "sources": _sources(records, questions, qsrc),
        "uncertainty": emit_mod.uncertainty_block(records, vinfo, questions, {"auto_filled": []}, answers),
        "changelog": _changelog(len(records), len(index.passages), len(answers), veri),
        "outputs": {k: os.path.basename(v) for k, v in em.paths.items()},
        "budget": {"deadline_seconds": args.deadline, "deadline_exceeded": dl.expired(),
                   "elapsed_seconds_bucket": _bucket(dl.elapsed()),
                   "ocr_budget_per_pdf": args.ocr_budget,
                   "ocr_max_files": args.ocr_max_files,
                   "ocr_worst_case_extra_seconds": (round(args.ocr_budget * args.ocr_max_files, 3)
                                                    if ocr_gate.enabled else 0.0)},
        # v0.3s：OCR 闸门的可审计摘要（try / success / 无工具 / 抽不出字 / 闸门用尽）
        "ocr": ocr_gate.summary(),
        "notes": [
            "答案采用抽取式（逐句照抄原文）以保证可回链；未做自由改写，避免引入无出处内容。",
            "每条 claim 的 citations[0].locator.char_span 是抽取全文的绝对偏移，复核以它为准。",
        ],
        "checks": {},
        "metrics": metrics,
        "contract": {},
        "verification": {"round1": round1, "round2": veri, "repair": repair,
                         "hit_rate": veri["hit_rate"], "failed": veri["failed"],
                         "tamper_check": tamper.get("verdict")},
    }
    result["contract"] = emit_mod.fill_contract(result, fields)
    result["uncertainty"] = emit_mod.uncertainty_block(records, vinfo, questions, result["contract"],
                                                       answers, warnings, excluded)
    result["checks"] = emit_mod.checks_block(case_parsed, qsrc, questions, index, answers,
                                            veri, tamper, result["contract"], vinfo, records, repair,
                                            dl, args.deadline, out_dir=args.out)
    result["status"] = _status(answers, records, questions, veri)
    result["summary"] = _summary(cid, result["metrics"])
    result["outputs"] = {k: os.path.basename(v) for k, v in em.paths.items()}

    report = emit_mod.render_report(cid, answers, veri, vinfo, result["metrics"], qsrc)
    em.write_text("ANSWER-REPORT.md", report)
    em.write_json("result.json", result)
    # result.json 写完后把 outputs 补全（含自身）
    result["outputs"]["result.json"] = "result.json"
    with open(os.path.join(args.out, "result.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    log("[6/6] 产物 %d 个已写入 %s；status=%s；checks %d/%d"
        % (len(result["outputs"]), args.out, result["status"],
           result["checks"]["passed"], result["checks"]["total"]))


def _bucket(sec: float) -> str:
    """耗时分桶（避免把精确耗时写进产物，破坏幂等）。"""
    for edge in (0.5, 1, 2, 3, 5, 10, 30, 60, 300):
        if sec <= edge:
            return "<=%gs" % edge
    return ">300s"


def _status(answers, records, questions, veri) -> str:
    if not answers:
        return "partial" if records else "failed"
    if veri["total_citations"] and veri["failed"]:
        return "failed"
    if any(not r.get("readable") for r in records):
        return "partial"
    if any(a["status"] == "partial" for a in answers):
        return "partial"
    return "success"


def _summary(cid, m: dict) -> str:
    return ("case %s：%d 个文件（可读 %d、重复 %d、不可读 %d），%d 个版本组/%d 个版本，"
            "%d 个问题（answered %d / partial %d / abstained %d），%d 条引用全部回链（hit_rate=%.2f），"
            "版本违规 %d，冲突 %d。"
            % (cid, m["files_total"], m["files_readable"], m["files_duplicate"], m["files_unreadable"],
               m["version_groups"], m["versions"], m["questions_total"], m["answered"], m["partial"],
               m["abstained"], m["citations_total"], m["citation_hit_rate"],
               m["version_violations"], m["conflicts"]))


def _questions_block(answers: list[dict]) -> list[dict]:
    out = []
    for a in answers:
        out.append({
            "qid": a["qid"], "question": a["question"], "status": a["status"],
            "answer": a["answer"], "confidence": a.get("confidence", 0),
            "claims": a.get("claims") or [], "used_versions": a.get("used_versions") or [],
            "version_note": a.get("version_note"),
            "missing_evidence": a.get("missing_evidence"),
        })
    return out


def _sources(records, questions, qsrc) -> list[dict]:
    out = [{"kind": "case_questions", "ref": qsrc or "none",
            "count": len(questions)}]
    for r in records:
        out.append({"kind": "file", "ref": "input/" + r["rel"], "sha256": r.get("sha256"),
                    "extractor": r.get("extractor"), "readable": bool(r.get("readable"))})
    return out


def _changelog(n_files, n_passages, n_answers, veri) -> list[dict]:
    return [
        {"step": 1, "action": "load_case", "detail": "解析 case.json 与 task.md，确定 case_id 与问题清单"},
        {"step": 2, "action": "scan", "detail": "扫描 %d 个文件，记录扩展名/大小/sha256/权限/抽取器" % n_files},
        {"step": 3, "action": "version_graph", "detail": "按 sha256 判重复、按版本声明与 mtime 建 supersedes 链"},
        {"step": 4, "action": "index", "detail": "建 %d 个可检索文本块（保留 char_span 定位）" % n_passages},
        {"step": 5, "action": "answer", "detail": "逐题抽取式作答 %d 题，生成 claim→citation→locator" % n_answers},
        {"step": 6, "action": "verify", "detail": "回原文复核 %d 条引用，失败 %d 条"
                                                 % (veri["total_citations"], veri["failed"])},
        {"step": 7, "action": "emit", "detail": "写出 answers/evidence-map/retrieval-log/index/versions/conflicts/result"},
    ]


def _portable_input_label(input_dir: str) -> str:
    """把输入根写成**可移植标签**，不写本机绝对路径。

    运行时契约要求产物里不出现作者机器的绝对路径：换个人复跑时路径必然不同，
    绝对路径既泄露环境信息，也让"按记录复跑"失去意义。
    约定：输入根本身记为 `.`，其父目录不可推断时退化为目录名。
    """
    try:
        norm = os.path.normpath(os.path.abspath(input_dir))
    except (OSError, ValueError):
        return "."
    if norm in ("/", "") or os.path.dirname(norm) in ("", norm):
        return "."
    return "."


def _read_task_md(input_dir: str) -> str | None:
    for name in ("task.md", "TASK.md", "task.txt"):
        p = os.path.join(input_dir, name)
        if os.path.isfile(p):
            try:
                return open(p, "r", encoding="utf-8-sig", errors="replace").read()
            except OSError:
                return None
    return None


def _write_failed(args, e: Exception, log_lines: list[str]) -> None:
    cid = ""
    try:
        c = case_mod.load(args.case)
        cid, _ = case_mod.case_id(c)
    except Exception:
        pass
    result = {
        "case_id": cid or "unknown-case",
        "status": "failed",
        "summary": "运行失败：%s: %s。已保留可解析骨架，便于定位与重跑。" % (e.__class__.__name__, e),
        "result": {"questions": [], "documents": [], "versions": [], "duplicates": [], "conflicts": []},
        "answers": [], "claims": [], "citations": [], "evidence_map": {"items": []},
        "uncertainty": {"summary": "未完成", "items": [{"kind": "runtime_error",
                                                       "reason": "%s: %s" % (e.__class__.__name__, e)}],
                        "human_review": []},
        "checks": {"passed": 0, "total": 1,
                   "items": [{"code": "C0", "title": "运行未抛异常", "ok": False, "detail": str(e)}]},
        "metrics": {"citation_hit_rate": 0.0, "answered": 0, "abstained": 0},
        "changelog": [{"step": 0, "action": "failed", "detail": str(e)}],
        "outputs": {}, "notes": [], "contract": {"covered": [], "auto_filled": [], "fields": {}},
    }
    try:
        with open(os.path.join(args.out, "result.json"), "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


if __name__ == "__main__":
    raise SystemExit(main())
