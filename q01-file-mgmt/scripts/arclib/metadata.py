# -*- coding: utf-8 -*-
"""arclib.metadata — 从文件名 / 正文 / 伴随表 / 行政版本说明抽元数据，**每个字段带出处**。

铁律（题面点名）：没有出处的字段写 null + evidence=unknown，绝不按领域标签猜。
出处三选一（外加 unknown）：
  filename:<原名>@<正则/位置>
  content:<相对路径>#L<n>:<原行截断>
  companion:<相对路径>#row<n>/<col>
"""
from __future__ import annotations

import csv
import io
import json
import os
import re

CANON_FIELDS = [
    "title", "author", "project", "year", "date", "instrument",
    "sample_id", "version", "keywords", "notes", "source", "retention",
]

# 正文 key:value 白名单（中英）
KEY_MAP = {
    "标题": "title", "题目": "title", "title": "title", "name": "title",
    "作者": "author", "author": "author", "authors": "author", "负责人": "author", "pi": "author",
    "项目": "project", "项目号": "project", "project": "project", "grant": "project", "课题": "project",
    "年份": "year", "year": "year",
    "日期": "date", "date": "date", "采集日期": "date", "测量日期": "date",
    "仪器": "instrument", "instrument": "instrument", "设备": "instrument", "型号": "instrument",
    "样品": "sample_id", "样品编号": "sample_id", "sample": "sample_id", "sample_id": "sample_id",
    "版本": "version", "version": "version", "revision": "version", "rev": "version",
    "关键词": "keywords", "keywords": "keywords", "tags": "keywords",
    "备注": "notes", "notes": "notes", "comment": "notes",
    "来源": "source", "source": "source", "provenance": "source",
    "保存期限": "retention", "retention": "retention", "保存年限": "retention",
}

RE_YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
RE_DATE = re.compile(r"(?<!\d)((?:19|20)\d{2})[-_.]?(\d{2})[-_.]?(\d{2})(?!\d)")
RE_VER = re.compile(r"(?i)(?:^|[^A-Za-z0-9])v(?:er(?:sion)?)?\.?\s*(\d+)(?![0-9])"
                   r"|第\s*([一二三四五六七八九十\d]+)\s*版|\brev(?:ision)?\s*(\d+)(?![0-9])")
RE_SAMPLE = re.compile(r"(?i)(样品\s*[-_ ]?([A-Za-z0-9]{1,6})|sample[-_ ]?([A-Za-z0-9]{1,6}))")
RE_KV = re.compile(r"^\s{0,3}([A-Za-z\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff _\-]{0,14})\s*[:：]\s*(.+?)\s*$")
RE_MD_HEAD = re.compile(r"^\s{0,3}#{1,3}\s+(.+?)\s*$")
CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _field(value, evidence):
    return {"value": value, "evidence": evidence}


def _empty():
    return {k: _field(None, "unknown") for k in CANON_FIELDS}


def version_number(text: str) -> int | None:
    m = RE_VER.search(text or "")
    if not m:
        return None
    for g in m.groups():
        if not g:
            continue
        if g.isdigit():
            return int(g)
        if g in CN_NUM:
            return CN_NUM[g]
        if g.isdigit() is False and g in "一二三四五六七八九十":
            return CN_NUM.get(g)
    return None


def _rows_from_table(path: str, rel: str, ext: str):
    """读伴随表为行列表；返回 [(rownum, dict, evidence_prefix)]；失败返回 []。"""
    out = []
    try:
        if ext in (".csv", ".tsv"):
            with open(path, "r", encoding="utf-8-sig", newline="") as f:
                delim = "\t" if ext == ".tsv" else ","
                rd = csv.DictReader(f, delimiter=delim)
                for i, row in enumerate(rd, start=2):
                    clean = {(k or "").strip(): (v or "").strip() for k, v in row.items() if k}
                    if any(clean.values()):
                        out.append((i, clean, "companion:%s#row%d" % (rel, i)))
        elif ext == ".json":
            d = json.load(open(path, "r", encoding="utf-8"))
            items = d if isinstance(d, list) else (d.get("rows") or d.get("items") or d.get("records") or [])
            if isinstance(items, list):
                for i, row in enumerate(items, start=1):
                    if isinstance(row, dict):
                        out.append((i, {str(k): str(v) for k, v in row.items()}, "companion:%s#item%d" % (rel, i)))
    except Exception:
        return []
    return out


def build_companion_index(files: list[dict], input_root: str) -> dict:
    """伴随表索引：{任意单元格值: [(row, evidence)]} + {"sid:<样品号>": [...]}。

    说明：匹配键取自表内**真实单元格值**，不做相似度推断；命中后 evidence 指到 row/col。
    """
    index: dict[str, list] = {}
    for f in files:
        if f.get("kind") == "empty" or not f.get("readable"):
            continue
        low = f["name"].casefold()
        is_table = (f.get("role") == "metadata_table" or f["ext"] in (".json",)
                    or any(k in low for k in ("清单", "台账", "list", "metadata", "samplesheet",
                                              "样品表", "索引", "index")))
        if not is_table:
            continue
        rows = _rows_from_table(f["abs"], f["original_path"], f["ext"])
        if not rows:
            continue
        for rownum, row, ev in rows:
            for col, val in row.items():
                vv = str(val).strip().casefold()
                if not vv or len(vv) < 2:
                    continue
                index.setdefault(vv, []).append((row, ev))
                # 样品列：额外建 sid: 别名，供「文件名里带样品号」的文件命中
                head = col.casefold()
                if any(t in head for t in ("样品", "sample", "序号", "编号")):
                    index.setdefault("sid:" + vv, []).append((row, ev))
    return index


def extract_from_name(name: str) -> dict:
    """从文件名抽字段（只抽能定位到具体子串的，不做推断）。"""
    out = {}
    stem = os.path.splitext(name)[0]
    m = RE_DATE.search(stem)
    if m:
        y, mo, d = m.group(1), m.group(2), m.group(3)
        if 1 <= int(mo) <= 12 and 1 <= int(d) <= 31:
            out["date"] = _field("%s-%s-%s" % (y, mo, d), "filename:%s@date:%s" % (name, m.group(0)))
            out["year"] = _field(y, "filename:%s@date:%s" % (name, m.group(0)))
    if "year" not in out:
        m = RE_YEAR.search(stem)
        if m:
            out["year"] = _field(m.group(1), "filename:%s@year:%s" % (name, m.group(1)))
    v = version_number(stem)
    if v is not None:
        out["version"] = _field("v%d" % v, "filename:%s@version" % name)
    m = RE_SAMPLE.search(stem)
    if m:
        sid = (m.group(1) or m.group(2) or m.group(3) or "").strip()
        if sid:
            out["sample_id"] = _field(sid, "filename:%s@sample:%s" % (name, m.group(0)))
    return out


def extract_from_path(rel: str) -> dict:
    """目录段里的 4 位年份（如 报告/2023/...）是合法出处；只认独立的年份段。"""
    out = {}
    for seg in (rel or "").replace("\\", "/").split("/")[:-1]:
        m = re.fullmatch(r"((?:19|20)\d{2})", seg.strip())
        if m:
            out["year"] = _field(m.group(1), "path:%s@year-segment:%s" % (rel, seg))
    return out


def extract_from_content(rec: dict) -> dict:
    """从正文前 60 行抽 key:value 与首标题；只认白名单键。"""
    out = {}
    text = rec.get("text") or ""
    if not text:
        return out
    rel = rec["original_path"]
    lines = text.replace("\r\n", "\n").split("\n")[:60]
    title_set = False
    for i, ln in enumerate(lines, start=1):
        s = ln.strip()
        if not s:
            continue
        if not title_set:
            m = RE_MD_HEAD.match(ln)
            if m:
                out["title"] = _field(m.group(1).strip(), "content:%s#L%d" % (rel, i))
                title_set = True
                continue
            if rec["ext"] in (".md", ".txt") and i <= 3 and len(s) <= 120 and not RE_KV.match(s):
                out["title"] = _field(s.lstrip("# ").strip(), "content:%s#L%d" % (rel, i))
                title_set = True
        m = RE_KV.match(ln)
        if m:
            key = m.group(1).strip().casefold()
            val = m.group(2).strip()
            field = KEY_MAP.get(key) or KEY_MAP.get(key.replace(" ", ""))
            if field and field not in out and len(val) <= 200:
                out[field] = _field(val, "content:%s#L%d:%s" % (rel, i, s[:80]))
    return out


def merge_for_file(rec: dict, companion_index: dict, admin_notes: list[dict]) -> dict:
    """合并三级来源；文件名 < 正文 < 伴随表（后者覆盖前者，因为更结构化）。"""
    md = _empty()
    for k, v in extract_from_name(rec["name"]).items():
        md[k] = v
    for k, v in extract_from_content(rec).items():
        md[k] = v
    for k, v in extract_from_path(rec["original_path"]).items():
        if md.get(k, {}).get("value") is None:
            md[k] = v
    keys = [rec["name"].casefold(), rec["original_path"].casefold(), rec["stem"].casefold()]
    sid = md.get("sample_id", {}).get("value")
    if sid:
        keys.append("sid:" + str(sid).casefold())
    for key in keys:
        if key in companion_index:
            row, ev = companion_index[key][0]
            for col, val in row.items():
                field = KEY_MAP.get(col.casefold().strip())
                if field and val and str(val).strip():
                    md[field] = _field(str(val).strip(), "%s/%s" % (ev, col))
            break
    # 只有日期、没有年份：年份从日期派生，证据沿用日期的出处（不额外猜）
    if md["year"]["value"] is None and isinstance(md["date"].get("value"), str) \
            and len(md["date"]["value"]) >= 4:
        md["year"] = _field(md["date"]["value"][:4],
                            (md["date"].get("evidence") or "unknown") + ":year-derived")
    # 行政版本说明里的版本/日期也是合法出处
    for note in admin_notes:
        if rec["name"] in (note.get("new"), note.get("old")):
            if note.get("date") and md["date"]["value"] is None:
                md["date"] = _field(note["date"], "content:%s#L%d:admin-note" % (note["note_file"], note["line"]))
            if note.get("version") and md["version"]["value"] is None:
                md["version"] = _field(note["version"], "content:%s#L%d:admin-note" % (note["note_file"], note["line"]))
    return md


def parse_admin_notes(files: list[dict]) -> list[dict]:
    """解析行政版本说明：'X 取代 Y' / 'X supersedes Y' / 'Y -> X'。

    返回 [{old, new, date, summary, note_file, line, raw}]；无法确定新旧的一律不产出（宁缺不猜）。
    """
    pats = [
        re.compile(r"([^\s，,。；;]+)\s*(?:取代|替代|替换|顶替)\s*([^\s，,。；;]+)"),
        re.compile(r"([^\s，,。；;]+)\s+supersedes\s+([^\s，,。；;]+)", re.I),
        re.compile(r"([^\s，,。；;]+)\s+replaces\s+([^\s，,。；;]+)", re.I),
    ]
    arrow = re.compile(r"([^\s，,。；;]+)\s*(?:->|→|=>)\s*([^\s，,。；;]+)")
    notes = []
    for f in files:
        if f.get("role") != "administrative_note" or not f.get("text"):
            continue
        for i, ln in enumerate(f["text"].split("\n")[:200], start=1):
            s = ln.strip()
            if not s or s.startswith("#") and len(s) < 3:
                continue
            for p in pats:
                m = p.search(s)
                if m:
                    new, old = m.group(1), m.group(2)
                    notes.append(_mk_note(new, old, s, f["original_path"], i))
                    break
            else:
                m = arrow.search(s)
                if m:
                    notes.append(_mk_note(m.group(2), m.group(1), s, f["original_path"], i))
    return notes


def _mk_note(new: str, old: str, raw: str, note_file: str, line: int) -> dict:
    dm = RE_DATE.search(raw)
    date = "%s-%s-%s" % dm.groups() if dm else None
    v = version_number(raw)
    return {
        "old": old.strip(), "new": new.strip(), "date": date,
        "version": ("v%d" % v) if v is not None else None,
        "summary": raw[:240], "note_file": note_file, "line": line, "raw": raw[:400],
    }


def admin_edges(notes: list[dict], files: list[dict]) -> list[dict]:
    """把说明里的文件名解析到真实存在的文件（允许省略扩展名/路径）。"""
    by_name = {}
    for f in files:
        for k in (f["name"].casefold(), f["stem"].casefold(), f["original_path"].casefold()):
            by_name.setdefault(k, []).append(f)
    edges = []
    for n in notes:
        def resolve(x):
            for k in (x.casefold(), os.path.splitext(x)[0].casefold()):
                if k in by_name and len(by_name[k]) == 1:
                    return by_name[k][0]
            # 允许说明里只写主干
            cands = [f for f in files if os.path.splitext(x)[0].casefold() in f["stem"].casefold()]
            return cands[0] if len(cands) == 1 else None
        new, old = resolve(n["new"]), resolve(n["old"])
        if new and old and new is not old:
            edges.append({
                "new": new["original_path"], "old": old["original_path"],
                "date": n["date"], "version": n["version"], "summary": n["summary"],
                "evidence": "content:%s#L%d:%s" % (n["note_file"], n["line"], n["raw"][:160]),
            })
    return edges
