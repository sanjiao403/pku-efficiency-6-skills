# -*- coding: utf-8 -*-
"""版本 / 重复 / 冲突判定。

规则（可复核，不猜）：
1. version_id 由**内容 sha256** 决定：`v<组内序号>@<sha前12位>`，同一内容必得同一 id。
2. 版本组：优先用 case.json 给出的文档元数据（doc_id/doc_group/title/version）；
   其次用「文件名去掉版本/副本后缀」的归一化基名；两者都不可用时按标题（仅当两侧
   都带显式版本声明）。
3. 组内顺序：正文版本声明 > 文件名版本号 > mtime > 相对路径；据此建 supersedes 链。
4. 同 sha256 = 重复副本，标 duplicate_of，不重复计入版本数与检索。
5. 冲突单列：行政版本声明顺序与 mtime 顺序矛盾；同名不同内容；组内正文声明互不相容。
"""
from __future__ import annotations

import re

from .text import is_copy_name, strip_version_suffix


def _vtuple(v: str | None) -> tuple | None:
    if not v:
        return None
    try:
        return tuple(int(x) for x in str(v).split("."))
    except ValueError:
        return None


def _base_key(stem: str) -> tuple[str, str | None]:
    base, ver = strip_version_suffix(stem)
    key = re.sub(r"[\s_\-]+", "", base).lower()
    return key, ver


def build(records: list[dict], case_docs: dict | None = None) -> dict:
    """records: ingest.scan 的输出（会被就地补字段）。case_docs: {rel|name: meta}。"""
    case_docs = case_docs or {}
    # 超时/超限跳过的文件不参与版本/重复判定（它们没有内容可判）
    records = [r for r in records if not r.get("skipped")]
    # ---------- 1. 分组键
    for r in records:
        meta = _meta_for(r, case_docs)
        r["_meta"] = meta
        key = None
        src = None
        if meta.get("doc_group") or meta.get("doc_id"):
            key = str(meta.get("doc_group") or meta.get("doc_id"))
            src = "case_metadata"
        elif meta.get("title") and _vtuple(meta.get("version")):
            key = "title:" + re.sub(r"\s+", "", str(meta["title"]))[:60].lower()
            src = "case_title"
        else:
            bkey, fver = _base_key(r["stem"])
            if len(bkey) >= 2:
                key = bkey
                src = "filename"
                r["_file_version"] = fver
        r["_group_key"] = key or ("file:" + r["rel"])
        r["_group_src"] = src or "singleton"

    # ---------- 2. 按内容 sha 找重复副本
    by_sha: dict[str, list[dict]] = {}
    for r in records:
        if r.get("sha256"):
            by_sha.setdefault(r["sha256"], []).append(r)
    duplicates: list[dict] = []
    for sha, group in by_sha.items():
        if len(group) < 2:
            continue
        group.sort(key=lambda r: (is_copy_name(r["stem"]), len(r["rel"]), r["rel"]))
        canon = group[0]
        for r in group[1:]:
            r["duplicate_of"] = canon["rel"]
            duplicates.append({
                "rel": r["rel"], "duplicate_of": canon["rel"], "sha256": sha,
                "reason": "identical_content_sha256",
                "note": "内容字节完全相同，判为重复副本；不计入版本数、不参与检索计分（仍保留在清单中）",
            })

    # ---------- 3. 组装版本组
    groups: dict[str, list[dict]] = {}
    for r in records:
        if r.get("duplicate_of"):
            continue
        groups.setdefault(r["_group_key"], []).append(r)

    out_groups: list[dict] = []
    conflicts: list[dict] = []
    for key, items in groups.items():
        if not items:
            continue
        for r in items:
            meta = r["_meta"]
            v = meta.get("version") or r.get("_file_version") or (r.get("version_note") or {}).get("version")
            r["_ver"] = v
        ordered = sorted(items, key=lambda r: (
            0 if _vtuple(r["_ver"]) else 1,
            _vtuple(r["_ver"]) or (0,),
            r.get("mtime") or 0.0,
            r["rel"],
        ))
        if not any(_vtuple(r["_ver"]) for r in ordered):
            ordered.sort(key=lambda r: (r.get("mtime") or 0.0, r["rel"]))
        versions = []
        for i, r in enumerate(ordered, 1):
            r["_ordinal"] = i
            r["version_id"] = "v%d@%s" % (i, (r["sha256"] or "0" * 64)[:12])
            r["is_current"] = (i == len(ordered))
        for i, r in enumerate(ordered, 1):
            versions.append({
                "version_id": r["version_id"], "label": "v%d" % i,
                "rel": r["rel"], "name": r["name"], "sha256": r["sha256"],
                "size": r["size"], "mtime": r["mtime"], "ordinal": i,
                "extractor": r["extractor"], "pages": r.get("pages") or 0,
                "version_note": r.get("version_note"),
                "is_current": r["is_current"],
                "supersedes": ordered[i - 2]["version_id"] if i >= 2 else None,
                "superseded_by": ordered[i]["version_id"] if i < len(ordered) else None,
            })
        # 组内：mtime 顺序 vs 版本声明顺序矛盾
        if len(ordered) >= 2 and any(_vtuple(r["_ver"]) for r in ordered):
            by_mtime = sorted(ordered, key=lambda r: (r.get("mtime") or 0.0, r["rel"]))
            if [r["rel"] for r in by_mtime] != [r["rel"] for r in ordered]:
                conflicts.append({
                    "conflict_id": "VC-%02d" % (len(conflicts) + 1),
                    "kind": "version_order_mismatch",
                    "group": key,
                    "summary": "行政版本声明的先后与文件 mtime 先后矛盾；以版本声明为准，mtime 仅作参考",
                    "items": [{
                        "rel": r["rel"], "version_id": r["version_id"],
                        "declared_version": r["_ver"], "mtime": r["mtime"],
                    } for r in ordered],
                    "resolution": "按正文/文件名版本声明排序；已在答案中标注依据，未改动原文件",
                })
        title = None
        for r in ordered:
            if r["_meta"].get("title"):
                title = r["_meta"]["title"]
                break
        title = title or ordered[-1].get("title") or ordered[-1]["stem"]
        out_groups.append({
            "group_id": key,
            "group_source": ordered[0]["_group_src"],
            "title": title,
            "n_versions": len(versions),
            "current_version_id": versions[-1]["version_id"],
            "versions": versions,
        })

    # ---------- 4. 同名不同内容（跨组）
    by_name: dict[str, list[dict]] = {}
    for r in records:
        if r.get("duplicate_of"):
            continue
        by_name.setdefault(r["name"].lower(), []).append(r)
    for name, items in by_name.items():
        if len(items) < 2:
            continue
        if len({r.get("sha256") for r in items}) < 2:
            continue
        conflicts.append({
            "conflict_id": "VC-%02d" % (len(conflicts) + 1),
            "kind": "same_name_different_content",
            "group": items[0]["_group_key"],
            "summary": "同名文件内容不同，且不构成同一版本链；分别保留，不自动合并",
            "items": [{
                "rel": r["rel"], "version_id": r.get("version_id"),
                "sha256": r.get("sha256"), "mtime": r.get("mtime"),
            } for r in items],
            "resolution": "两者都进入索引；回答时按内容相关性选择，并标注具体文件路径",
        })

    # ---------- 5. 正文版本声明互不相容
    for g in out_groups:
        declared = [(v["rel"], _vtuple((v.get("version_note") or {}).get("version")))
                    for v in g["versions"]]
        declared = [(rel, t) for (rel, t) in declared if t]
        distinct = {t for (_, t) in declared}
        if len(declared) >= 2 and len(distinct) < len(declared):
            conflicts.append({
                "conflict_id": "VC-%02d" % (len(conflicts) + 1),
                "kind": "duplicate_declared_version",
                "group": g["group_id"],
                "summary": "组内多个文件的正文版本声明相同但内容不同，无法仅凭声明判定先后",
                "items": [{"rel": rel, "declared_version": ".".join(map(str, t))} for (rel, t) in declared],
                "resolution": "按 mtime 兜底排序并在 evidence 里注明；建议人工确认版本说明",
            })

    # ---------- 6. 回填 by_rel 与可读性汇总
    by_rel: dict[str, dict] = {}
    for r in records:
        by_rel[r["rel"]] = {
            "group_id": r["_group_key"], "version_id": r.get("version_id"),
            "is_current": r.get("is_current", False),
            "duplicate_of": r.get("duplicate_of"),
            "label": ("v%d" % r["_ordinal"]) if r.get("_ordinal") else None,
        }
    unreadable = [{"rel": r["rel"], "reason": r["unreadable_reason"]}
                  for r in records if not r.get("readable")]
    return {
        "groups": out_groups,
        "duplicates": duplicates,
        "conflicts": conflicts,
        "by_rel": by_rel,
        "unreadable": unreadable,
        "n_groups": len(out_groups),
        "n_versions": sum(g["n_versions"] for g in out_groups),
    }


def _meta_for(r: dict, case_docs: dict) -> dict:
    for k in (r["rel"], r["name"], r["stem"]):
        if k in case_docs:
            return dict(case_docs[k] or {})
    return {}


def doc_meta_from_case(case: dict) -> dict:
    """从 case.json 里尽力抽文件级元数据（doc_id / version / title / group）。"""
    out: dict = {}
    if not isinstance(case, dict):
        return out
    cands: list = []
    for key in ("documents", "docs", "library", "materials", "files", "file_metadata", "metadata"):
        v = case.get(key)
        if isinstance(v, list):
            cands.extend([x for x in v if isinstance(x, dict)])
        elif isinstance(v, dict):
            for k, x in v.items():
                if isinstance(x, dict):
                    item = dict(x)
                    item.setdefault("path", k)
                    item.setdefault("name", k)
                    cands.append(item)
    for item in cands:
        rel = item.get("path") or item.get("file") or item.get("name") or item.get("filename")
        if not rel:
            continue
        rel = str(rel).replace("\\", "/").lstrip("./")
        meta = {
            "doc_id": item.get("doc_id") or item.get("document_id") or item.get("id"),
            "doc_group": item.get("doc_group") or item.get("group") or item.get("cluster"),
            "title": item.get("title"),
            "version": item.get("version") or item.get("revision"),
        }
        meta = {k: v for k, v in meta.items() if v not in (None, "")}
        if not meta:
            continue
        out[rel] = meta
        out[rel.split("/")[-1]] = meta
    return out
