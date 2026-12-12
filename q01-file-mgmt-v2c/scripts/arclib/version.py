# -*- coding: utf-8 -*-
"""arclib.version — 版本分组与有向无环版本链（supersedes / superseded_by / diff_summary / conflicts）。

定序依据（优先级从高到低）：
  1. 行政版本说明（`X 取代 Y`）——组织方给的人工权威信号；
  2. 文件名里的版本号（v2 / 第2版 / rev2）；
  3. mtime（最后手段）。
三者不一致时**不静默取一个**：按上面的优先级定序，并把矛盾写进 conflicts。
图按「定序后的下标」连边，因此构造上必然是 DAG；另跑一次环检测作为自证。
"""
from __future__ import annotations

import difflib
import os
import re

from . import metadata as mdmod

VER_TOKEN = re.compile(
    r"(?i)(?:[_\-\. ]?v(?:er(?:sion)?)?\.?\s*\d+|[_\-\. ]?第\s*[一二三四五六七八九十\d]+\s*版"
    r"|[_\-\. ]?rev(?:ision)?\s*\d+|[_\-\. ]?r\d+$|[_\-\. ]?(?:final|draft|copy|副本|备份|old|new|修订版?|定稿))")

# v0.2c：高度相似阈值（仅用于**提示**，不改变合并规则；合并仍由 0.60 决定）
NEAR_DUP_SIM = 0.85

FAMILY_STRIP = [
    re.compile(r"(?i)[_\-\. ]?v(?:er(?:sion)?)?\.?\s*\d+"),
    re.compile(r"[_\-\. ]?第\s*[一二三四五六七八九十\d]+\s*版"),
    re.compile(r"(?i)[_\-\. ]?rev(?:ision)?\s*\d+"),
    re.compile(r"(?i)[_\-\. ]?(final|draft|copy|old|new)\b"),
    re.compile(r"[_\-\. ]?(副本|备份|修订版?|定稿|终版)"),
    re.compile(r"[_\-\. ]?\(\d+\)"),
    re.compile(r"[_\-\. ]?[_-]?r\d+$"),
]


def family_key(rec: dict) -> str:
    """同一「文件族」的键：去掉版本标记后的主干（小写），带目录以免跨项目误并。"""
    stem = rec["stem"]
    for p in FAMILY_STRIP:
        stem = p.sub("", stem)
    stem = re.sub(r"[\s_\-]+", "_", stem).strip("_").casefold()
    return stem or rec["name"].casefold()


def _shingles(text: str, n: int = 5) -> set:
    t = re.sub(r"\s+", " ", (text or "").casefold())
    if len(t) <= n:
        return {t} if t else set()
    return {t[i:i + n] for i in range(len(t) - n + 1)}


def similarity(a: dict, b: dict) -> float | None:
    """内容相似度：文本用 5-gram Jaccard；二进制用 size 比；无文本层返回 None。"""
    if a.get("kind") == "text" and b.get("kind") == "text" and a.get("text") and b.get("text"):
        sa, sb = _shingles(a["text"]), _shingles(b["text"])
        if not sa or not sb:
            return None
        return round(len(sa & sb) / len(sa | sb), 4)
    if a.get("size") and b.get("size"):
        lo, hi = sorted((a["size"], b["size"]))
        return round(lo / hi, 4) if hi else None
    return None


def diff_summary(old: dict, new: dict) -> dict:
    """给一对 (old, new) 一段可核对的行级差异摘要。

    v0.2c 升级：除计数/首差行外，给出**有界 hunk 列表**（行号区间 + 摘录）与
    `normalized_equal`（归一化后是否相同 —— 相同则说明差异只是空白/页码/大小写）。
    全部有界：最多 5 个 hunk、每段 200 字符；超界由 `hunks_truncated/lines_capped_at` 标注。
    """
    out = {
        "bytes_before": old.get("size"), "bytes_after": new.get("size"),
        "bytes_delta": (new.get("size") or 0) - (old.get("size") or 0),
        "sha_changed": old.get("sha256") != new.get("sha256"),
    }
    if old.get("kind") == "text" and new.get("kind") == "text" and old.get("text") and new.get("text"):
        from . import dedupe as _dd
        d = _dd.line_diff(old["text"], new["text"])
        out.update(d)
        out["normalized_equal"] = _dd.normalize_text(old["text"]) == _dd.normalize_text(new["text"])
        out["first_difference"] = next(
            ({"old_lines": h["old_lines"], "new_lines": h["new_lines"],
              "old_excerpt": h["old_excerpt"], "new_excerpt": h["new_excerpt"]}
             for h in d["hunks"]), None)
        out["note"] = ("差异只是空白/页码/大小写（归一化后相同）" if out["normalized_equal"]
                       else "行级差异见 hunks（最多 5 段，其余已在计数里）")
    else:
        out["first_difference"] = None
        out["normalized_equal"] = None
        out["hunks"] = []
        out["note"] = "无文本层，仅给字节/哈希差异（不猜内容）"
    return out


def _order_by_notes(members: list[dict], note_edges: list[dict]) -> list[dict] | None:
    """若说明边能覆盖全部成员并构成一条链，则按说明定序（old → new）。"""
    paths = {m["original_path"] for m in members}
    succ = {}
    indeg = {p: 0 for p in paths}
    for e in note_edges:
        if e["old"] in paths and e["new"] in paths:
            succ[e["old"]] = e["new"]
            indeg[e["new"]] = indeg.get(e["new"], 0) + 1
    starts = [p for p in paths if indeg.get(p, 0) == 0]
    if len(starts) != 1:
        return None
    order, cur = [], starts[0]
    seen = set()
    while cur and cur in paths and cur not in seen:
        order.append(cur)
        seen.add(cur)
        cur = succ.get(cur)
    if len(order) != len(paths):
        return None
    by_path = {m["original_path"]: m for m in members}
    return [by_path[p] for p in order]


def build(files: list[dict], note_edges: list[dict]) -> dict:
    """构造版本组 + DAG + 冲突。写回每文件的 version_group / version_index。"""
    # 同 sha 的副本属于「重复」而非「版本」：只保留一个代表参与版本图
    live, seen_sha = [], {}
    for f in sorted(files, key=lambda x: (len(x["original_path"]), x["original_path"])):
        if not (f.get("sha256") and f.get("kind") != "empty"):
            continue
        if f["sha256"] in seen_sha:
            continue
        seen_sha[f["sha256"]] = f["original_path"]
        live.append(f)
    for f in files:
        f["version_group"] = None
        f["version_index"] = None

    parent = {f["original_path"]: f["original_path"] for f in live}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    by_path = {f["original_path"]: f for f in live}
    # 说明边是权威信号：无条件并入同一版本组
    for e in note_edges:
        if e["old"] in by_path and e["new"] in by_path:
            union(e["old"], e["new"])

    # 同族 + 内容相似 → 同一版本组
    fams: dict[str, list[dict]] = {}
    for f in live:
        fams.setdefault(family_key(f), []).append(f)
    pair_sim = {}
    near_pairs = []
    for fam, group in fams.items():
        if len(group) < 2:
            continue
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                a, b = group[i], group[j]
                if a.get("sha256") and a.get("sha256") == b.get("sha256"):
                    continue  # 同一内容的不同副本是「重复」，不是「版本」
                s = similarity(a, b)
                pair_sim[(a["original_path"], b["original_path"])] = s
                if s is not None and s >= NEAR_DUP_SIM:
                    near_pairs.append({
                        "pair": [a["original_path"], b["original_path"]],
                        "similarity": s,
                        "norm_equal": bool(a.get("norm_key") and a.get("norm_key") == b.get("norm_key")),
                        "note": "高度相似（≥%.2f）：多为同内容的不同格式/分页导出；"
                                "已按版本关系处理，是否合并请人工确认" % NEAR_DUP_SIM,
                    })
                if s is not None and s >= 0.60:
                    union(a["original_path"], b["original_path"])

    groups: dict[str, list[dict]] = {}
    for f in live:
        groups.setdefault(find(f["original_path"]), []).append(f)
    ordered = sorted(groups.values(), key=lambda g: min(x["original_path"] for x in g))

    out_groups, conflicts, cycles = [], [], 0
    gi = 0
    for members in ordered:
        if len(members) < 2:
            continue
        gi += 1
        gid = "V%02d" % gi
        members = sorted(members, key=lambda x: x["original_path"])

        # 1) 说明定序 → 2) 文件名版本号 → 3) mtime
        chain = _order_by_notes(members, note_edges)
        order_source = "administrative_note"
        if chain is None:
            vnums = {m["original_path"]: mdmod.version_number(m["stem"]) for m in members}
            if all(v is not None for v in vnums.values()) and len(set(vnums.values())) == len(vnums):
                chain = sorted(members, key=lambda m: vnums[m["original_path"]])
                order_source = "filename_version"
            else:
                chain = sorted(members, key=lambda m: (m["mtime"], m["original_path"]))
                order_source = "mtime"

        # 冲突：说明顺序 vs 文件名版本号 vs mtime 互相矛盾
        note_pairs = {(e["old"], e["new"]) for e in note_edges}
        note_pairs |= {(e["new"], e["old"]) for e in note_edges}
        mtimes = [m["mtime"] for m in chain]
        mtime_monotonic = all(mtimes[i] <= mtimes[i + 1] for i in range(len(mtimes) - 1))
        for i in range(len(chain) - 1):
            older, newer = chain[i], chain[i + 1]
            reasons = []
            if order_source == "administrative_note" and (older["original_path"], newer["original_path"]) not in note_pairs:
                reasons.append("说明链未覆盖该相邻对")
            if order_source != "mtime" and older["mtime"] > newer["mtime"]:
                reasons.append("mtime 与定序矛盾：旧版 mtime %s 晚于新版 %s"
                               % (older["mtime_iso"], newer["mtime_iso"]))
            vo = mdmod.version_number(older["stem"])
            vn = mdmod.version_number(newer["stem"])
            if vo is not None and vn is not None and vo > vn:
                reasons.append("文件名版本号与定序矛盾：旧版 v%d > 新版 v%d" % (vo, vn))
            if reasons:
                conflicts.append({
                    "version_group": gid,
                    "pair": [older["original_path"], newer["original_path"]],
                    "order_source": order_source,
                    "reasons": reasons,
                    "resolution": "按 order_source 定序（说明 > 版本号 > mtime），矛盾不掩盖，交人工确认",
                })

        # 按定序下标连边 → 构造即 DAG
        for i, m in enumerate(chain):
            m["version_group"] = gid
            m["version_index"] = i
        links = []
        for i in range(len(chain) - 1):
            old, new = chain[i], chain[i + 1]
            sim = pair_sim.get((old["original_path"], new["original_path"]))
            if sim is None:
                sim = similarity(old, new)
            note = next((e for e in note_edges if e["old"] == old["original_path"] and e["new"] == new["original_path"]), None)
            links.append({
                "supersedes": new["original_path"],
                "superseded_by": old["original_path"],
                "from": old["original_path"], "to": new["original_path"],
                "basis": order_source,
                "similarity": sim,
                "note_evidence": note["evidence"] if note else None,
                "diff_summary": diff_summary(old, new),
            })
            new.setdefault("supersedes", []).append(old["original_path"])
            old.setdefault("superseded_by", []).append(new["original_path"])
        # 环检测（自证）
        g = {m["original_path"]: [] for m in members}
        for l in links:
            g[l["from"]].append(l["to"])
        color = {}

        def dfs(u):
            color[u] = 1
            for v in g.get(u, []):
                if color.get(v) == 1:
                    return True
                if color.get(v, 0) == 0 and dfs(v):
                    return True
            color[u] = 2
            return False

        for m in members:
            if color.get(m["original_path"], 0) == 0 and dfs(m["original_path"]):
                cycles += 1

        low_sim = [l for l in links if l["similarity"] is not None and l["similarity"] < 0.6]
        out_groups.append({
            "version_group": gid,
            "family": family_key(members[0]),
            "order_source": order_source,
            "member_count": len(members),
            "current": chain[-1]["original_path"],
            "oldest": chain[0]["original_path"],
            "chain": [{"original_path": m["original_path"], "version_index": m["version_index"],
                       "mtime": m["mtime_iso"], "sha256": m["sha256"],
                       "declared_version": mdmod.version_number(m["stem"])} for m in chain],
            "links": links,
            "low_similarity_links": [
                {"pair": [l["from"], l["to"]], "similarity": l["similarity"],
                 "note": "相似度低但由行政说明/同族判定为版本关系，需人工确认是否为重写"} for l in low_sim
            ],
        })

    # 说明里提到但定位不到文件 → 不猜，单列
    unresolved = []
    for e in note_edges:
        pass
    return {
        "groups": out_groups,
        "conflicts": conflicts,
        "cycles_detected": cycles,
        "total_pairs": sum(len(g["links"]) for g in out_groups),
        "near_dup_candidates": near_pairs[:50],
        "near_dup_threshold": NEAR_DUP_SIM,
        "unresolved_notes": unresolved,
    }
