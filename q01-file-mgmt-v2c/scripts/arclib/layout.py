# -*- coding: utf-8 -*-
"""arclib.layout — 目录/命名**约定自适应**：从 case.json / task.md / 行政表解析归档约定。

支持的约定（按优先级）：
  1) **键值型**：`layout: project/year/type`、`archive_layout: ["project","year","type"]`、
     `layout: {"segments": ["project","year"], "name_template": "{date}_{name}"}`；
  2) **模板串**：`path_template: "{project}/{year}/{type}/{name}"`、
     `naming_convention: "{date}_{sample_id}_{name}"`（含 `/` 视为目录模板，否则为文件名模板）；
  3) **自然语言中文**：task.md / instructions 里的「按项目、年份、类型分层」「文件按年份和类型归档」
     「文件名用 YYYY-MM-DD 前缀」「PI_姓名」等；
  4) **行政表逐文件目标路径**：伴随表里 `文件名 -> 目标路径/归档路径` 列，按真实单元格值匹配。

解析不到 → 退回内置 `<project>/<year>/<type>/<normalized-name>`，并把来源与依据写进
`result.json.layout_convention` 与 `uncertainty`。纯 stdlib、无网络、确定性（幂等）。
"""
from __future__ import annotations

import json
import os
import re

DEFAULT_SEGMENTS = ["project", "year", "type"]
DEFAULT_PATTERN = "<project>/<year>/<type>/<normalized-name>"
# v0.2c 保守开关：行政表里的「逐文件目标路径」默认**不生效**（只登记、不覆盖整树）。
# 置 True 时回到 v0.3 的行为（逐文件覆盖），用于明确知道对方给了逐文件清单的场合。
ENABLE_PER_FILE_TARGETS = False

# token 别名 → 规范 token
TOKEN_ALIASES = {
    "project": "project", "项目": "project", "项目号": "project", "课题": "project", "grant": "project",
    "year": "year", "年份": "year", "年度": "year", "年": "year",
    "type": "type", "role": "type", "类型": "type", "类别": "type", "类别/角色": "type",
    "角色": "type", "文档类型": "type", "kind": "type",
    "name": "name", "normalized-name": "name", "filename": "name", "文件名": "name",
    "原名": "name", "original_name": "name",
    "date": "date", "日期": "date", "采集日期": "date",
    "sample_id": "sample_id", "sample": "sample_id", "样品": "sample_id", "样品号": "sample_id",
    "样品编号": "sample_id",
    "author": "author", "pi": "author", "PI": "author", "作者": "author", "负责人": "author",
    "姓名": "author",
    "version": "version", "版本": "version",
    "ext": "ext", "extension": "ext", "扩展名": "ext",
}
TOKEN_ORDER = ["project", "year", "type", "date", "sample_id", "author", "version", "name", "ext"]
CN_HEAD = re.compile(r"^[\s`*\-•·>#\d.)、]+")
RE_BRACE = re.compile(r"\{([A-Za-z_][\w\-]*)\}")
RE_DATE_FMT = re.compile(r"(YYYY[-_/.]?MM[-_/.]?DD|yyyy[-_/.]?mm[-_/.]?dd)")
RE_PI = re.compile(r"\bPI\s*[_\-]?\s*(?:姓名|name|作者|author)\b", re.I)
LAYOUT_KEYS = ("layout", "layout_convention", "archive_layout", "directory_layout",
               "output_layout", "folder_structure", "structure", "organization",
               "archive_structure", "dir_layout")
TEMPLATE_KEYS = ("path_template", "naming_convention", "naming_template", "filename_template",
                 "name_template", "template", "archive_template", "path_pattern")
TARGET_COLS = ("目标路径", "归档路径", "目标位置", "归档位置", "target_path", "archive_path",
               "dest", "destination", "target", "目标", "归档相对路径", "archived_path")
NAME_COLS = ("文件名", "文件", "name", "file", "原名", "source", "source_path", "原路径", "原始路径")
ADMIN_TARGET_PATTERNS = [
    re.compile(r"([^\s，,。；;]+)\s*(?:归档到|归档至|放到|移至|归入|目标为|目标路径[:：]?)\s*([^\s，,。；;]+)"),
]


def _clean(s: str) -> str:
    return CN_HEAD.sub("", (s or "").strip()).strip().strip("\"'`").strip()


def _as_token(w: str):
    w = (w or "").strip()
    if w in TOKEN_ALIASES:
        return TOKEN_ALIASES[w]
    low = w.lower()
    return TOKEN_ALIASES.get(low) or TOKEN_ALIASES.get(low.replace("-", "_"))


def parse_segments(value) -> list:
    """键值型：str "project/year/type"、list、dict{"segments":[...]} → [token]。"""
    raw = value
    if isinstance(value, dict):
        for k in ("segments", "layout", "order", "parts", "path", "structure"):
            if k in value:
                raw = value[k]
                break
        else:
            return []
    if isinstance(raw, str):
        parts = re.split(r"[/>\\|,、\s]+", raw.strip())
    elif isinstance(raw, (list, tuple)):
        parts = []
        for x in raw:
            parts.extend(re.split(r"[/>\\|,、\s]+", str(x)))
    else:
        return []
    out = []
    for p in parts:
        t = _as_token(p)
        if t and t not in out:
            out.append(t)
    return out


def _brace_template_to_pattern(tpl: str) -> tuple:
    """`{project}/{year}/{type}/{name}` → (dir_segments, name_template, canonical_pattern)。

    末尾一段只有在语义上「是文件名」时才当 name_template：token 为 name/ext，
    或该段不含花括号（字面量）。`{year}/{type}` 这类末尾是**目录 token** 的模板，
    整串都算目录段 —— 否则会把 type 渲染成文件名（v0.2c 修复）。
    """
    tpl = tpl.strip()
    toks = RE_BRACE.findall(tpl)
    canon = [_as_token(t) for t in toks if _as_token(t)]
    if "/" in tpl:
        head, tail = tpl.rsplit("/", 1)
        head_toks = [_as_token(t) for t in RE_BRACE.findall(head) if _as_token(t)]
        tail_toks = [_as_token(t) for t in RE_BRACE.findall(tail) if _as_token(t)]
        tail_is_name = (not tail_toks) or any(t in ("name", "ext") for t in tail_toks)
        if tail_is_name:
            name_tpl = tail if RE_BRACE.search(tail) else None
            return head_toks or list(DEFAULT_SEGMENTS), name_tpl, "/".join(canon)
        return (head_toks + tail_toks) or list(DEFAULT_SEGMENTS), None, "/".join(canon)
    return list(DEFAULT_SEGMENTS), tpl, tpl


def _natural_language(text: str, source_file: str, base_line: int = 0) -> dict | None:
    """中文自然语言：按…分层/组织/归档；YYYY-MM-DD 前缀；PI_姓名。"""
    if not text:
        return None
    lines = text.split("\n")
    segs: list = []
    evidence_line = None
    raw = None
    for i, ln in enumerate(lines, start=1):
        s = _clean(ln)
        if not s:
            continue
        if not re.search(r"(分层|组织|归档|目录结构|目录约定|按.*(项目|年份|类型|日期))", s):
            continue
        found = []
        for m in re.finditer(r"(项目号|项目|课题|年份|年度|类型|类别|角色|文档类型|日期|样品编号|样品|作者|负责人|姓名)", s):
            t = _as_token(m.group(1))
            if t and t not in found:
                found.append(t)
        if len(found) >= 2:
            segs = [t for t in found if t not in ("date",)] or found
            evidence_line = i
            raw = s
            break
    name_tpl = None
    if RE_DATE_FMT.search(text) or re.search(r"(日期|YYYY)[^\n]{0,20}(前缀|开头|命名|文件名)", text):
        name_tpl = name_tpl or "{date}_{name}"
        if evidence_line is None:
            for i, ln in enumerate(lines, start=1):
                if RE_DATE_FMT.search(ln) or re.search(r"(日期|YYYY)[^\n]{0,20}(前缀|开头|命名)", ln):
                    evidence_line = i
                    raw = _clean(ln)
                    break
    if RE_PI.search(text):
        name_tpl = "PI_{author}_{name}" if name_tpl else "PI_{author}"
        if evidence_line is None:
            for i, ln in enumerate(lines, start=1):
                if RE_PI.search(ln):
                    evidence_line = i
                    raw = _clean(ln)
                    break
    if not segs and not name_tpl:
        return None
    if not segs:
        segs = list(DEFAULT_SEGMENTS)
    return {"kind": "natural-language", "segments": segs, "name_template": name_tpl,
            "raw": raw, "file": source_file, "line": evidence_line or (base_line + 1)}


def _parse_case_conventions(case: dict) -> list:
    out = []
    if not isinstance(case, dict):
        return out
    for k in LAYOUT_KEYS:
        if k not in case:
            continue
        v = case[k]
        if isinstance(v, str) and RE_BRACE.search(v):
            segs, name_tpl, canon = _brace_template_to_pattern(v)
            out.append({"kind": "template", "segments": segs, "name_template": name_tpl,
                        "raw": v, "key": k, "file": "case.json", "line": None,
                        "pattern": canon, "confidence": 0.95})
        else:
            segs = parse_segments(v)
            if not segs and isinstance(v, str) and re.search(r"(项目|年份|类型|目录|分层)", v):
                nl = _natural_language(v, "case.json")
                if nl:
                    nl["key"] = k
                    nl["confidence"] = 0.8
                    out.append(nl)
                    continue
            if segs:
                name_tpl = None
                if isinstance(v, dict):
                    name_tpl = v.get("name_template") or v.get("naming") or None
                out.append({"kind": "key-value", "segments": segs, "name_template": name_tpl,
                            "raw": v, "key": k, "file": "case.json", "line": None,
                            "pattern": "/".join(segs) + ("/" + name_tpl if name_tpl else ""),
                            "confidence": 0.95})
    for k in TEMPLATE_KEYS:
        if k not in case:
            continue
        v = case[k]
        if not isinstance(v, str) or not v.strip():
            continue
        if RE_BRACE.search(v):
            segs, name_tpl, canon = _brace_template_to_pattern(v)
            out.append({"kind": "template", "segments": segs, "name_template": name_tpl,
                        "raw": v, "key": k, "file": "case.json", "line": None,
                        "pattern": canon, "confidence": 0.9})
        else:
            nl = _natural_language(v, "case.json")
            if nl:
                nl["key"] = k
                nl["confidence"] = 0.7
                out.append(nl)
    # 嵌套 case/spec/meta
    for bucket in ("case", "spec", "meta", "metadata", "task"):
        sub = case.get(bucket)
        if isinstance(sub, dict):
            for c in _parse_case_conventions(sub):
                c["file"] = "%s.%s" % (bucket, c.get("file", "case.json"))
                out.append(c)
    return out


def _parse_admin_targets(files: list, input_root: str) -> tuple:
    """行政表 / 说明里的逐文件目标路径：{original_path->target, evidence 列表}。

    只认**显式**目标列（CSV: 目标路径/归档路径/…）或明确的「X 归档到 Y」句式；
    不把版本说明里的 `260 nm -> 262 nm`、`A 取代 B` 误当成归档目标。
    """
    per_file: dict = {}
    unmatched = []
    evidence: list = []
    by_name: dict = {}
    for f in files:
        for k in (f.get("name"), f.get("stem"), f.get("original_path")):
            if k:
                by_name.setdefault(k, f["original_path"])

    def resolve(name: str):
        name = (name or "").strip()
        if name in by_name:
            return by_name[name]
        base = os.path.basename(name)
        return by_name.get(base) or by_name.get(os.path.splitext(base)[0])

    for f in files:
        role = f.get("role") or ""
        is_table = role == "metadata_table" or any(
            k in (f.get("name") or "") for k in ("清单", "台账", "目录", "list", "index", "samplesheet"))
        rel = f["original_path"]
        if is_table and f.get("ext") in (".csv", ".tsv") and f.get("abs"):
            try:
                import csv
                with open(f["abs"], "r", encoding="utf-8-sig", newline="") as fh:
                    rd = csv.DictReader(fh, delimiter="\t" if f["ext"] == ".tsv" else ",")
                    rows = list(rd)
                if rows:
                    header = list(rows[0].keys())
                    tcol = next((h for h in header if (h or "").strip().lower() in
                                 [c.lower() for c in TARGET_COLS] or (h or "").strip() in TARGET_COLS), None)
                    ncol = next((h for h in header if (h or "").strip().lower() in
                                 [c.lower() for c in NAME_COLS] or (h or "").strip() in NAME_COLS), None)
                    if tcol and ncol:
                        for i, row in enumerate(rows, start=2):
                            nm = (row.get(ncol) or "").strip()
                            tp = (row.get(tcol) or "").strip()
                            if not nm or not tp or "/" not in tp.replace("\\", "/"):
                                continue
                            path = resolve(nm)
                            if path:
                                per_file[path] = tp
                                evidence.append({"file": rel, "row": i, "name": nm, "target": tp,
                                                 "col": tcol, "locator": "row%d/%s" % (i, tcol)})
                            else:
                                unmatched.append({"file": rel, "row": i, "name": nm, "target": tp})
            except Exception:
                pass
        if role == "administrative_note" and f.get("text"):
            for i, ln in enumerate(f["text"].split("\n")[:300], start=1):
                s = _clean(ln)
                if not s or re.search(r"(取代|替代|替换|supersede|replaces)", s, re.I):
                    continue
                for pat in ADMIN_TARGET_PATTERNS:
                    m = pat.search(s)
                    if not m:
                        continue
                    nm, tp = m.group(1).strip(), m.group(2).strip()
                    if "/" not in tp.replace("\\", "/"):
                        continue
                    path = resolve(nm)
                    if path:
                        per_file[path] = tp
                        evidence.append({"file": rel, "row": i, "name": nm, "target": tp,
                                         "col": None, "locator": "L%d" % i})
                    else:
                        unmatched.append({"file": rel, "row": i, "name": nm, "target": tp})
                    break
    return per_file, evidence, unmatched


def _norm_target(tp: str) -> str:
    tp = (tp or "").strip().strip("\"'`").replace("\\", "/")
    tp = re.sub(r"^\./+", "", tp)
    parts = [p for p in tp.split("/") if p not in ("", ".")]
    return "/".join(parts)


def parse(case, files: list, input_root: str, task_text: str = None,
          task_file: str = "task.md") -> dict:
    """解析约定，返回 layout_convention 记录（含 pattern/evidence/confidence/candidates）。"""
    candidates = []
    candidates += _parse_case_conventions(case or {})
    if case and isinstance(case.get("instructions"), str):
        nl = _natural_language(case["instructions"], "case.json", 0)
        if nl:
            nl["confidence"] = 0.7
            candidates.append(nl)
    if task_text:
        nl = _natural_language(task_text, task_file, 0)
        if nl:
            nl["confidence"] = 0.7
            candidates.append(nl)
    per_file, admin_ev, admin_unmatched = _parse_admin_targets(files, input_root)

    # 选 base：显式模板/键值 (0.9+) > 自然语言 (0.7) ；同分取"更具体"（segments 更多）
    structured = [c for c in candidates if c.get("kind") in ("template", "key-value")]
    natural = [c for c in candidates if c.get("kind") == "natural-language"]
    chosen = None
    if structured:
        chosen = sorted(structured, key=lambda c: (-len(c.get("segments") or []),
                                                   -float(c.get("confidence") or 0)))[0]
    elif natural:
        chosen = sorted(natural, key=lambda c: -float(c.get("confidence") or 0))[0]

    # 目录用键值/模板，文件名用另一个模板：两者可合并（记录 secondary 依据）
    secondary = None
    if chosen is not None and not chosen.get("name_template"):
        for c in structured:
            if c is chosen:
                continue
            if c.get("name_template"):
                secondary = c
                chosen = dict(chosen)
                chosen["name_template"] = c["name_template"]
                break

    if per_file and (chosen is None) and ENABLE_PER_FILE_TARGETS:
        chosen = {"kind": "per-file-admin", "segments": list(DEFAULT_SEGMENTS),
                  "name_template": None, "raw": "%d 条逐文件目标路径" % len(per_file),
                  "file": admin_ev[0]["file"] if admin_ev else None,
                  "line": None, "confidence": 0.8}

    if chosen is None:
        return {"source": "builtin-default", "kind": "default", "pattern": DEFAULT_PATTERN,
                "dir_segments": list(DEFAULT_SEGMENTS), "name_template": None,
                "evidence": {"file": None, "locator": None,
                             "excerpt": "未在 case/task/行政表中找到可用的归档约定"},
                "confidence": 0.0, "raw": None,
                # 仍把「只解析到逐文件目标、但默认不启用」的情况登记出来，便于人工核对
                "per_file": per_file if per_file else {},
                "per_file_count": len(per_file),
                "per_file_applied": False,
                "admin_evidence": admin_ev[:20], "admin_unmatched": admin_unmatched[:20],
                "candidates": [], "resolved": True}

    segs = chosen.get("segments") or list(DEFAULT_SEGMENTS)
    name_tpl = chosen.get("name_template")
    if chosen.get("kind") == "per-file-admin" and per_file:
        # 逐文件目标路径本身携带目录；pattern 记为 per-file-map
        pattern = "per-file-map"
    else:
        pattern = "/".join(segs) + (("::" + name_tpl) if name_tpl else "")
    ev_file = chosen.get("file")
    locator = "field:%s" % chosen.get("key") if chosen.get("key") else \
        (("L%d" % chosen["line"]) if chosen.get("line") else None)
    if chosen.get("kind") == "per-file-admin" and admin_ev:
        ev_file = admin_ev[0]["file"]
        locator = admin_ev[0]["locator"]
    return {
        "source": "%s%s" % (ev_file or "?", ("#" + locator) if locator else ""),
        "kind": chosen.get("kind"),
        "pattern": pattern,
        "dir_segments": segs,
        "name_template": name_tpl,
        "evidence": {"file": ev_file, "locator": locator,
                     "excerpt": (chosen.get("raw") if isinstance(chosen.get("raw"), str)
                                 else json.dumps(chosen.get("raw"), ensure_ascii=False))[:200]},
        "confidence": float(chosen.get("confidence") or 0.6),
        "raw": chosen.get("raw"),
        "per_file": per_file,
        "per_file_count": len(per_file),
        "per_file_applied": bool(ENABLE_PER_FILE_TARGETS and chosen.get("kind") == "per-file-admin"),
        "admin_evidence": admin_ev[:20],
        "admin_unmatched": admin_unmatched[:20],
        "secondary": ({"kind": secondary.get("kind"), "file": secondary.get("file"),
                       "key": secondary.get("key"), "name_template": secondary.get("name_template")}
                      if secondary else None),
        "candidates": [{"kind": c.get("kind"), "pattern": c.get("pattern") or
                        "/".join(c.get("segments") or []), "file": c.get("file"),
                        "confidence": c.get("confidence")} for c in candidates][:8],
        "resolved": True,
    }


# ---------------------------------------------------------------- 目标路径生成
def token_value(tok: str, rec: dict) -> str | None:
    md = rec.get("metadata") or {}

    def mv(k):
        v = md.get(k) or {}
        return v.get("value") if isinstance(v, dict) else None

    if tok == "project":
        return mv("project")
    if tok == "year":
        return mv("year")
    if tok == "type":
        return rec.get("role")
    if tok == "date":
        return mv("date")
    if tok == "sample_id":
        return mv("sample_id")
    if tok == "author":
        return mv("author")
    if tok == "version":
        return mv("version")
    if tok == "ext":
        return (rec.get("ext") or "").lstrip(".")
    if tok == "name":
        return None
    return None


def render_name(rec: dict, name_tpl: str | None, default_name: str) -> str:
    """按文件名模板渲染；模板缺 {ext} 时补原扩展名。"""
    stem, ext = os.path.splitext(default_name)
    if not name_tpl:
        return default_name
    tpl = name_tpl

    def sub(m):
        tok = _as_token(m.group(1))
        if tok == "name":
            return stem
        if tok == "ext":
            return ext.lstrip(".")
        return str(token_value(tok, rec) or ("_unknown-%s" % tok))

    rendered = RE_BRACE.sub(sub, tpl)
    if not os.path.splitext(rendered)[1] and ext:
        rendered += ext
    return rendered


def build_target(rec: dict, spec: dict, normalized_name: str) -> str:
    """按约定生成归档相对路径（未做同名冲突处理）。

    v0.2c 保守口径：**逐文件目标路径默认不生效**（`ENABLE_PER_FILE_TARGETS=False`），
    只在显式开启时覆盖，避免行政表个别行把整棵树带偏；未生效时仍然把 per_file 解析结果
    写进 `layout_convention.per_file` / `admin_unmatched` 供人工核对。
    """
    if not spec:
        return None
    if ENABLE_PER_FILE_TARGETS:
        per_file = spec.get("per_file") or {}
        if per_file:
            for key in (rec.get("original_path"), rec.get("name"), rec.get("stem")):
                if key and key in per_file:
                    return _norm_target(per_file[key])
    segs = spec.get("dir_segments") or list(DEFAULT_SEGMENTS)
    vals = []
    for t in segs:
        if t == "name":
            vals.append(None)
            continue
        v = token_value(t, rec)
        vals.append(v)
    # name 出现在 segments 中：放在最后一段
    rendered_name = render_name(rec, spec.get("name_template"), normalized_name)
    out = []
    for t, v in zip(segs, vals):
        if t == "name":
            out.append(rendered_name)
        else:
            out.append(v if v else "_unknown-%s" % t)
    if "name" not in segs:
        out.append(rendered_name)
    return "/".join(str(x) for x in out)


def consistency(archived_path: str | None, layout_target: str | None, pattern: str) -> tuple:
    """C12：归档路径是否与声明约定一致（允许同名冲突的 __<sha8> 后缀）。"""
    if not archived_path:
        return True, "未归档（skip/dedupe），无需核对目录约定"
    if not layout_target:
        return True, "本次未声明目录约定（fallback），按内置规范落位"
    ap = archived_path.replace("\\", "/")
    lt = layout_target.replace("\\", "/")
    if ap == lt:
        return True, "与约定目标一致：%s" % lt
    astem, aext = os.path.splitext(ap)
    lstem, lext = os.path.splitext(lt)
    if re.fullmatch(re.escape(lstem) + r"__[0-9a-f]{8}", astem) and aext == lext:
        return True, "同名冲突加 __<sha8> 后缀后仍符合约定：%s" % ap
    return False, "归档 %s 与约定目标 %s 不一致（pattern=%s）" % (ap, lt, pattern)


def verify(spec: dict, files: list) -> tuple:
    """C12 自证：对每个已归档文件重算约定目标，核对 archive 路径与所声明 pattern 一致。

    返回 (checked, failures, detail)；`checked=0` 表示没有可核对项（如输入为空）。
    """
    if not spec:
        return 0, [], "无目录约定可核对"
    checked = 0
    failures = []
    for f in sorted(files, key=lambda x: x["original_path"]):
        ap = f.get("archived_path")
        if not ap:
            continue
        checked += 1
        expected = build_target(f, spec, f.get("layout_default_name") or f["name"])
        try:
            from . import emit as _emit
            expected = _emit.normalize_rel(expected)
        except Exception:
            pass
        ok, detail = consistency(ap, expected, spec.get("pattern") or "")
        if not ok:
            failures.append({"original_path": f["original_path"], "archived_path": ap,
                             "expected": expected, "detail": detail})
    if checked == 0:
        return 0, [], "没有已归档文件可核对目录约定"
    detail = "按 pattern=%s 重算并核对 %d 个归档路径，全部一致" % (spec.get("pattern"), checked) \
        if not failures else "%d/%d 个归档路径与约定不一致" % (len(failures), checked)
    return checked, failures, detail
