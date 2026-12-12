# -*- coding: utf-8 -*-
"""case.json 自适应解析：不写死字段名。

支持：
* case_id: case_id / id / caseId / case / task_id / name
* output_contract: {字段:说明} | [字段...] | {required_fields:[...]} | {fields:{...}}
* 问题列表: questions / qas / qa_pairs / queries / tasks / items / questions_file
  单项可为 str 或 {qid|id|question|query|q|prompt|text, ...}
* 文档元数据: documents / docs / library / materials / files / metadata
* 若 case 里没有问题，退回 questions.md / questions.json / qa.json / task.md 中的问句行。
"""
from __future__ import annotations

import json
import re


def load(path: str) -> dict:
    with open(path, "r", encoding="utf-8-sig") as f:
        txt = f.read()
    try:
        data = json.loads(txt)
    except json.JSONDecodeError:
        data = {}
        for line in txt.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                data.update(json.loads(line))
            except json.JSONDecodeError:
                continue
    if not isinstance(data, dict):
        data = {"_raw": data}
    return data


def case_id(case: dict) -> tuple[str, str]:
    for k in ("case_id", "caseId", "id", "case", "task_id", "name"):
        v = case.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip(), k
    return "", "missing"


CONTRACT_HINT = {
    "case_id": "案例标识", "status": "运行状态", "result": "主结果", "answers": "逐题回答",
    "answer": "答案", "claims": "证据链", "citations": "引用", "evidence": "证据",
    "evidence_map": "证据映射", "uncertainty": "不确定性", "uncertainties": "不确定性",
    "checks": "自检", "metrics": "指标", "summary": "摘要", "documents": "文件清单",
    "versions": "版本关系", "duplicates": "重复项", "conflicts": "冲突",
    "retrieval_log": "检索日志", "report": "报告", "notes": "备注", "outputs": "产物",
    "questions": "问题清单", "sources": "来源", "index": "索引", "permissions": "权限",
    "metadata": "元数据", "changelog": "变更记录", "contract": "契约适配",
}


def contract_fields(case: dict) -> list[str]:
    oc = case.get("output_contract") or case.get("outputContract") or case.get("output")
    names: list[str] = []
    if isinstance(oc, dict):
        if isinstance(oc.get("required_fields"), list):
            names = [str(x) for x in oc["required_fields"]]
        elif isinstance(oc.get("fields"), dict):
            names = [str(x) for x in oc["fields"].keys()]
        elif isinstance(oc.get("fields"), list):
            names = [str(x) for x in oc["fields"]]
        else:
            names = [str(k) for k in oc.keys()]
    elif isinstance(oc, list):
        names = [str(x) for x in oc]
    return [n for n in dict.fromkeys(names) if n]


def questions(case: dict, input_dir: str, task_md: str | None) -> tuple[list[dict], str]:
    """返回 ([{qid,question,raw}], 来源说明)。"""
    items: list = []
    src = ""
    for key in ("questions", "qas", "qa_pairs", "queries", "tasks", "items", "question_list", "probes"):
        v = case.get(key)
        if isinstance(v, list) and v:
            items = v
            src = "case.json:" + key
            break
        if isinstance(v, dict) and v:
            for k, x in v.items():
                if isinstance(x, dict):
                    item = dict(x)
                    item.setdefault("qid", k)
                    items.append(item)
                elif isinstance(x, str):
                    items.append({"qid": k, "question": x})
            if items:
                src = "case.json:" + key
                break
    if not items:
        for key in ("questions_file", "questions_path", "qa_file"):
            v = case.get(key)
            if isinstance(v, str):
                found = _from_file(input_dir, v)
                if found:
                    items, src = found, "file:" + v
                    break
    if not items:
        for fn in ("questions.md", "questions.txt", "questions.json", "qa.json", "qa.jsonl", "任务.md"):
            found = _from_file(input_dir, fn)
            if found:
                items, src = found, "file:" + fn
                break
    if not items and task_md:
        items = _from_task_md(task_md)
        if items:
            src = "task.md:question_lines"
    out = []
    for i, it in enumerate(items, 1):
        if isinstance(it, str):
            out.append({"qid": "Q%d" % i, "question": it.strip(), "raw": it})
            continue
        if not isinstance(it, dict):
            continue
        q = None
        for k in ("question", "query", "q", "prompt", "text", "title", "ask", "content"):
            v = it.get(k)
            if isinstance(v, str) and v.strip():
                q = v.strip()
                break
        if not q:
            continue
        qid = None
        for k in ("qid", "id", "question_id", "key", "name", "no"):
            v = it.get(k)
            if isinstance(v, (str, int)):
                qid = str(v)
                break
        out.append({"qid": qid or "Q%d" % i, "question": q, "raw": it})
    return out, src


def _from_file(input_dir: str, name: str) -> list[dict]:
    import os
    p = name if os.path.isabs(name) else os.path.join(input_dir, name)
    if not os.path.isfile(p):
        return []
    try:
        txt = open(p, "r", encoding="utf-8-sig", errors="replace").read()
    except OSError:
        return []
    if name.endswith((".json", ".jsonl")):
        try:
            d = json.loads(txt)
        except json.JSONDecodeError:
            d = txt
        if isinstance(d, dict):
            for k in ("questions", "qas", "items", "queries"):
                if isinstance(d.get(k), list):
                    return d[k]
            return []
        if isinstance(d, list):
            return d
        return []
    out = []
    for i, line in enumerate(txt.splitlines(), 1):
        s = line.strip()
        if not s:
            continue
        s = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s*", "", s)
        s = re.sub(r"^\s*Q\d+\s*[:：]\s*", "", s, flags=re.I)
        if s.endswith(("?", "？")) or re.match(r"^(?:Q\d+|\d+)[\.:：]", line.strip(), re.I):
            out.append({"qid": "Q%d" % len(out) + 1, "question": s})
    return out


def _from_task_md(task_md: str) -> list[dict]:
    out = []
    for line in task_md.splitlines():
        s = line.strip()
        if not s or s.startswith(("#", "|", ">", "```")):
            continue
        s = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s*", "", s)
        if s.endswith(("?", "？")) and 6 <= len(s) <= 400:
            out.append({"qid": "Q%d" % (len(out) + 1), "question": s})
        if len(out) >= 12:
            break
    return out
