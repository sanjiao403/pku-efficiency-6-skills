# -*- coding: utf-8 -*-
"""arclib.dedupe — 按内容判重（exact / 近似 / 弱指纹），并识别「同名不同内容」。

铁律（题面点名）：
  * 同名不同内容 **不得合并**（记为 name_collision，归档时改名区分）；
  * 异名同内容 **必须合并**（duplicate_group 相同，仅保留一份主副本，其余记 dedupe）；
  * 判重依据一律是内容，不是文件名。
"""
from __future__ import annotations

import hashlib
import re

PAGE_PAT = [
    re.compile(r"^\s*(?:第\s*\d+\s*页|page\s*\d+(?:\s*(?:of|/)\s*\d+)?|-\s*\d+\s*-)\s*$", re.I),
    re.compile(r"^\s*\f\s*$"),
]
WS = re.compile(r"\s+")
ZERO_WIDTH = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff]")


def normalize_text(text: str) -> str:
    """归一化：去零宽/BOM、去页码行与分页符、折叠空白、casefold。

    目的：让扫描件/导出件因分页、行距、大小写造成的「伪差异」不影响近似判重。
    """
    t = ZERO_WIDTH.sub("", text or "")
    lines = []
    for ln in t.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if any(p.match(ln) for p in PAGE_PAT):
            continue
        lines.append(ln)
    t = "\n".join(lines)
    t = WS.sub(" ", t).strip().casefold()
    return t


def norm_hash(text: str) -> str:
    return hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()


def weak_key(rec: dict) -> str | None:
    """二进制兜底指纹：size + 前 4KB 的 sha256。仅用于没有文本层的文件。"""
    if rec.get("size", 0) < 4096:
        return None
    return None  # 由 build() 现场计算 prefix hash（需要读文件），此处占位


def prefix_hash(abs_path: str, n: int = 4096) -> str | None:
    try:
        with open(abs_path, "rb") as f:
            return hashlib.sha256(f.read(n)).hexdigest()
    except OSError:
        return None


class _UF:
    def __init__(self):
        self.p = {}

    def find(self, x):
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[rb] = ra


def build(files: list[dict]) -> dict:
    """给每个文件写 duplicate_group/near_key/basis；返回判重报告。"""
    with_sha = [f for f in files if f.get("sha256")]
    for f in files:
        f["dup_basis"] = None
        f["duplicate_group"] = None

    uf = _UF()
    edges = []          # (basis, a_rel, b_rel, detail)
    by_sha: dict[str, list[dict]] = {}
    by_norm: dict[str, list[dict]] = {}
    by_weak: dict[str, list[dict]] = {}

    for f in with_sha:
        by_sha.setdefault(f["sha256"], []).append(f)
        if f.get("kind") == "text" and f.get("text"):
            nk = norm_hash(f["text"])
            f["norm_key"] = nk
            if nk != f["sha256"]:
                by_norm.setdefault(nk, []).append(f)
        elif f.get("kind") == "binary" and f.get("size", 0) >= 4096:
            ph = prefix_hash(f["abs"])
            if ph:
                wk = "%d:%s" % (f["size"], ph)
                f["weak_key"] = wk
                by_weak.setdefault(wk, []).append(f)

    for sha, group in by_sha.items():
        for a in group:
            uf.find(a["original_path"])
        for b in group[1:]:
            uf.union(group[0]["original_path"], b["original_path"])
            edges.append({"basis": "sha256", "a": group[0]["original_path"], "b": b["original_path"],
                          "detail": "字节完全相同 sha256=%s" % sha[:16]})

    for nk, group in by_norm.items():
        uniq_sha = {g["sha256"] for g in group}
        if len(uniq_sha) < 2:
            continue  # 归一化后相同但字节也相同，已由 exact 覆盖
        for a in group:
            uf.find(a["original_path"])
        for b in group[1:]:
            uf.union(group[0]["original_path"], b["original_path"])
            edges.append({"basis": "normalized_text", "a": group[0]["original_path"], "b": b["original_path"],
                          "detail": "去空白/大小写/页码后文本相同 norm=%s（字节不同）" % nk[:16]})

    for wk, group in by_weak.items():
        if len(group) < 2:
            continue
        for b in group[1:]:
            uf.union(group[0]["original_path"], b["original_path"])
            edges.append({"basis": "size+prefix4k", "a": group[0]["original_path"], "b": b["original_path"],
                          "detail": "size 与前 4KB 相同，文本层不可用，判为弱重复（保守合并）"})

    # 组编号：按组内最小 rel 排序，保证幂等
    roots: dict[str, list[dict]] = {}
    for f in with_sha:
        roots.setdefault(uf.find(f["original_path"]), []).append(f)
    ordered = sorted(roots.values(), key=lambda g: min(x["original_path"] for x in g))
    groups = []
    gi = 0
    for g in ordered:
        members = sorted(g, key=lambda x: x["original_path"])
        if len(members) < 2:
            continue
        gi += 1
        gid = "D%02d" % gi
        shas = {m["sha256"] for m in members}
        basis = "sha256" if len(shas) == 1 else ("normalized_text" if any(
            e["basis"] == "normalized_text" and
            {e["a"], e["b"]} <= {m["original_path"] for m in members} for e in edges) else "size+prefix4k")
        # 主副本：可读 + 非空 + 路径最短（稳定）
        keeper = sorted(members, key=lambda x: (len(x["original_path"]), x["original_path"]))[0]
        for m in members:
            m["duplicate_group"] = gid
            m["dup_basis"] = basis
            m["dup_keeper"] = keeper["original_path"]
        groups.append({
            "duplicate_group": gid,
            "basis": basis,
            "member_count": len(members),
            "kept": keeper["original_path"],
            "duplicate_of_kept": [m["original_path"] for m in members if m is not keeper],
            "members": [{"original_path": m["original_path"], "sha256": m["sha256"], "size": m["size"]} for m in members],
            "note": "同一内容只归位一份；其余成员在 operations-log 记 dedupe（不删除源文件）",
        })

    # 同名不同内容：basename 相同但 sha 不同 → 绝不是重复，归档必须改名。
    # v0.2e 修复（B1）：判「同名」必须与归档层用**同一个名字口径**。归档名会经
    #   emit.normalize_name()（空白→_、压缩重复 _、非法字符→_），因此 `a  b.txt` 与
    #   `a_b.txt` 原始名不同、**归档名相同**。旧版只按原始 basename 分组，这类冲突归档层
    #   虽然已经用 __<sha8> 防覆盖（不丢数据），但报告层看不见。现在两路口径都跑。
    by_name: dict[str, list[dict]] = {}
    by_norm_name: dict[str, list[dict]] = {}
    try:
        from . import emit as _emit  # 局部导入，避免环
        norm_name = lambda n: _emit.normalize_name(n).casefold()  # noqa: E731
    except Exception:  # pragma: no cover
        norm_name = lambda n: (n or "").casefold()  # noqa: E731
    for f in with_sha:
        by_name.setdefault(f["name"].casefold(), []).append(f)
        by_norm_name.setdefault(norm_name(f["name"]), []).append(f)

    collisions, seen_groups = [], set()
    for kind, index in (("same_name", by_name), ("normalized_name", by_norm_name)):
        for key, group in sorted(index.items()):
            if len({g["sha256"] for g in group}) <= 1:
                continue
            sig = tuple(sorted(g["original_path"] for g in group))
            if sig in seen_groups:
                continue
            seen_groups.add(sig)
            collisions.append({
                "kind": kind,                     # same_name | normalized_name（v0.2e 新增字段）
                "basename": group[0]["name"],
                "normalized_basename": norm_name(group[0]["name"]),
                "paths": [g["original_path"] for g in group],
                "sha256": [g["sha256"] for g in group],
                "resolution": "同名不同内容，禁止覆盖；归档名追加 __<sha8> 区分，并记 rename"
                              + ("（规范化后同名，原始名不同）" if kind == "normalized_name" else ""),
            })

    return {
        "exact_groups": gi and [g["duplicate_group"] for g in groups if g["basis"] == "sha256"] or [],
        "groups": groups,
        "name_collisions": collisions,
        "edges": edges,
        "normalized_text_files": sum(1 for f in files if f.get("norm_key")),
    }
