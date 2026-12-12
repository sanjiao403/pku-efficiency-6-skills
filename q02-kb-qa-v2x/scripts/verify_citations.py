#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_citations.py — 独立复核：按 locator 回原文，校验 quote 是否真在该位置。

用法：
  python3 scripts/verify_citations.py --input /input --out /app/output
  python3 scripts/verify_citations.py --input ./work/sample/input --answers ./work/selftest/output/answers.jsonl \
      --tamper-check            # 自证校验灵敏度：改 1 个字必须判 FAIL

退出码：全部命中 = 0；有任何 FAIL = 3；参数/文件缺失 = 2。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.dont_write_bytecode = True   # 不在技能目录里留 __pycache__

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from kblib import verify as verify_mod      # noqa: E402


def resolve_defaults() -> dict:
    pwd = os.getcwd()
    input_dir = "/input" if os.path.isdir("/input") else os.path.join(pwd, "input")
    out_dir = "/app/output" if os.path.isdir("/app/output") else os.path.join(pwd, "app", "output")
    return {"input": input_dir, "out": out_dir}


def main() -> int:
    d = resolve_defaults()
    ap = argparse.ArgumentParser(description="引用回链复核器")
    ap.add_argument("--input", default=d["input"], help="知识库输入目录（原始文件所在处）")
    ap.add_argument("--out", default=d["out"], help="产物目录（默认找 answers.jsonl / evidence-map.json）")
    ap.add_argument("--answers", help="answers.jsonl 路径（默认 <out>/answers.jsonl）")
    ap.add_argument("--evidence-map", help="evidence-map.json 路径（可选）")
    ap.add_argument("--tamper-check", action="store_true", help="改 1 个字符，验证校验器确实会失败")
    ap.add_argument("--report", help="把复核报告写到该路径（默认 <out>/verify-report.json）")
    a = ap.parse_args()

    answers_path = a.answers or os.path.join(a.out, "answers.jsonl")
    if not os.path.isfile(answers_path):
        print("[ERROR] 找不到 answers.jsonl：%s" % answers_path, file=sys.stderr)
        return 2
    answers = verify_mod.load_answers(answers_path)
    emap = None
    emap_path = a.evidence_map or os.path.join(a.out, "evidence-map.json")
    if os.path.isfile(emap_path):
        try:
            emap = verify_mod.load_json(emap_path)
        except (OSError, json.JSONDecodeError):
            emap = None

    rep = verify_mod.verify(a.input, answers, emap)
    tamper = verify_mod.tamper_check(a.input, answers) if a.tamper_check else {"ran": False}
    report = {
        "input_dir": a.input, "answers": answers_path,
        "self_verify": rep, "tamper_check": tamper,
        "verdict": "PASS" if (rep["failed"] == 0 and rep["total_citations"] > 0) else "FAIL",
    }
    out_path = a.report or os.path.join(a.out, "verify-report.json")
    try:
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
    except OSError as e:
        print("[WARN] 报告写入失败：%s" % e, file=sys.stderr)

    print("引用回链复核：%d/%d 命中，hit_rate=%.4f，失败 %d"
          % (rep["verified"], rep["total_citations"], rep["hit_rate"], rep["failed"]))
    if rep["failure_reasons"]:
        print("失败原因分布：%s" % json.dumps(rep["failure_reasons"], ensure_ascii=False))
    for it in rep["items"]:
        if it["status"] != "ok":
            print("  [FAIL] %s %s %s → %s" % (it.get("qid"), it.get("claim_id"),
                                              it.get("file"), it.get("detail")))
    if tamper.get("ran"):
        print("灵敏度自证：%s（%s）" % (tamper.get("verdict"), tamper.get("detail")))
    print("报告：%s" % out_path)
    return 0 if rep["failed"] == 0 else 3


if __name__ == "__main__":
    raise SystemExit(main())
