# -*- coding: utf-8 -*-
"""arclib.emit — 真落库（复制文件）+ 全部清单/日志/报告/result.json 的产出。

「真落库」的定义（题面硬要求）：在 <out>/archive/ 下生成 `<project>/<year>/<type>/<normalized-name>`
真实目录树与**文件副本**，并保留 original_path 映射；同时给出可独立重算的哈希与日志。
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import shutil

from . import ingest

ILLEGAL = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
SPACE = re.compile(r"\s+")
DOTS = re.compile(r"\.{2,}")

RETENTION = {
    "raw_data": "原始数据：建议 ≥10 年（或按项目/机构数据政策）",
    "data_table": "数据表：建议 ≥10 年",
    "administrative_note": "行政记录：永久（版本与授权证据）",
    "metadata_table": "元数据台账：永久（复跑依据）",
    "manuscript": "稿件：建议 ≥7 年（含接收版本）",
    "analysis_result": "分析结果：建议 ≥7 年",
    "scan": "扫描件：按原件保管期限，建议 ≥10 年",
    "protocol": "方法/协议：随项目长期保存",
    "document": "文档：建议 ≥7 年",
    "unclassified": "未分类：先短期保留，补齐元数据后再定",
}


def normalize_name(name: str, limit: int = 90) -> str:
    """归档命名规范化：保留中文，非法字符替换为 _，压缩空白，保长度与扩展名。"""
    stem, ext = os.path.splitext(name)
    s = ILLEGAL.sub("_", stem)
    s = SPACE.sub("_", s)
    s = DOTS.sub(".", s)
    s = re.sub(r"[_]{2,}", "_", s).strip("_. ")
    if not s:
        s = "unnamed"
    ext = ext.lower()
    room = max(8, limit - len(ext))
    if len(s) > room:
        s = s[:room].rstrip("_")
    return s + ext


def _seg(s: str, fallback: str) -> str:
    v = (s or "").strip()
    v = ILLEGAL.sub("_", v)
    v = SPACE.sub("_", v)
    # 只压缩多余下划线与首尾空白/点；**保留**前导下划线，让 `_unknown-<field>` 不被吃掉
    v = re.sub(r"[_]{2,}", "_", v).strip(" .")
    return v or fallback


def normalize_rel(rel: str) -> str:
    """规范化约定的相对路径：目录段用 _seg，文件名用 normalize_name。"""
    parts = [p for p in (rel or "").replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts:
        return "unnamed"
    out = [_seg(p, "unnamed") for p in parts[:-1]]
    out.append(normalize_name(parts[-1]))
    return "/".join(out)


def plan_archive(files: list[dict], dup_index: dict, layout_spec: dict | None = None) -> tuple[dict, list[dict]]:
    """为每个文件定归档目标（先到先得 + 同名不同内容加 __<sha8>）；返回 (映射, 决策列表)。

    `layout_spec` 非空且声明了约定时，按约定生成目标；否则退回内置 `<project>/<year>/<type>/<name>`。
    """
    taken: dict[str, str] = {}
    mapping: dict[str, str] = {}
    decisions: list[dict] = []
    order = sorted(files, key=lambda f: f["original_path"])
    for f in order:
        md = f.get("metadata") or {}
        project = _seg((md.get("project") or {}).get("value"), "_unknown-project")
        year = _seg((md.get("year") or {}).get("value"), "_unknown-year")
        rtype = _seg(f.get("role") or "unclassified", "unclassified")
        base = normalize_name(f["name"])
        rel = "%s/%s/%s/%s" % (project, year, rtype, base)
        f["layout_default_name"] = base
        if layout_spec:
            from . import layout as layout_mod
            custom = layout_mod.build_target(f, layout_spec, base)
            if custom:
                rel = normalize_rel(custom)
        f["layout_target"] = rel
        renamed = None
        if rel in taken:
            prev_sha = taken[rel]
            if prev_sha == f.get("sha256"):
                f["archive_dedupe_target"] = rel
            else:
                stem, ext = os.path.splitext(base)
                rel = "%s/%s/%s/%s__%s%s" % (project, year, rtype, stem, (f.get("sha256") or "00000000")[:8], ext)
                renamed = "同名不同内容（sha 不同），改名避免覆盖"
        taken[rel] = f.get("sha256")
        mapping[f["original_path"]] = rel
        f["archived_path"] = rel
        decisions.append({
            "original_path": f["original_path"], "archived_path": rel,
            "renamed": renamed,
            "rule": "layout-convention" if (layout_spec and layout_spec.get("kind") != "default")
                    else "archive/<project>/<year>/<role>/<normalized-name>",
        })
    return mapping, decisions


def execute(files: list[dict], input_root: str, archive_root: str, dup_index: dict,
            resume: bool = False) -> list[dict]:
    """真正复制文件；返回 operations-log 行（copy|skip|error|dedupe|rename|skip_identical）。

    `resume=True`（`--resume`）时：目标已存在且内容哈希相同 → `skip_identical`，
    不重复写、不覆盖；目标存在但内容不同仍照原逻辑改名，绝不覆盖。
    """
    ops: list[dict] = []
    for f in sorted(files, key=lambda x: x["original_path"]):
        src = f["abs"]
        sha_before = f.get("sha256")
        dst_rel = f.get("archived_path")
        reason_bits = []

        if f.get("skip"):
            ops.append({
                "action": "skip", "src": f["original_path"], "dst": None,
                "sha_before": sha_before, "sha_after": None,
                "reason": "%s：%s" % (f["skip"], "; ".join(f.get("notes") or []) or "不得静默，已登记"),
            })
            f["archived_path"] = None
            f["archive_status"] = "skipped"
            continue

        dup_of = f.get("dup_keeper")
        if f.get("duplicate_group") and dup_of and dup_of != f["original_path"]:
            ops.append({
                "action": "dedupe", "src": f["original_path"], "dst": None,
                "sha_before": sha_before, "sha_after": sha_before,
                "reason": "与 %s 内容同组（%s，%s），只归位一份；源文件保留不删除"
                          % (dup_of, f["duplicate_group"], f.get("dup_basis")),
            })
            f["archived_path"] = None
            f["archive_status"] = "deduped"
            continue

        dst_abs = os.path.join(archive_root, dst_rel)
        mode = f.get("hash_mode") or "full"
        try:
            if resume and os.path.isfile(dst_abs):
                existing, _, _ = ingest.digest(dst_abs, mode)
                if existing and existing == sha_before:
                    ops.append({
                        "action": "skip_identical", "src": f["original_path"], "dst": dst_rel,
                        "sha_before": sha_before, "sha_after": existing,
                        "reason": "目标已存在且内容哈希相同（--resume 幂等重跑，不重复写、不覆盖）",
                    })
                    f["archive_status"] = "archived"
                    f["resume_state"] = "already_present"
                    continue
            os.makedirs(os.path.dirname(dst_abs), exist_ok=True)
            if f.get("renamed") or (os.path.exists(dst_abs) and _sha_of(dst_abs, mode) != sha_before):
                ops.append({
                    "action": "rename", "src": f["original_path"], "dst": dst_rel,
                    "sha_before": sha_before, "sha_after": sha_before,
                    "reason": f.get("rename_reason") or "归档名冲突或规范化改名，未覆盖任何既有文件",
                })
            shutil.copy2(src, dst_abs)          # copy2 保留 mtime
            sha_after, _, _ = ingest.digest(dst_abs, mode)
            ok = sha_after == sha_before
            ops.append({
                "action": "copy", "src": f["original_path"], "dst": dst_rel,
                "sha_before": sha_before, "sha_after": sha_after,
                "hash_mode": mode,
                "reason": ("copy2 保留 mtime；源与副本哈希一致" if ok
                           else "哈希不一致，副本不可信，需重做"),
            })
            f["archive_status"] = "archived" if ok else "hash_mismatch"
        except OSError as e:
            ops.append({
                "action": "error", "src": f["original_path"], "dst": dst_rel,
                "sha_before": sha_before, "sha_after": None,
                "reason": "写入失败：%s" % e,
            })
            f["archived_path"] = None
            f["archive_status"] = "error"
    return ops


def _sha_of(path: str, hash_mode: str = "full") -> str | None:
    try:
        return ingest.digest(path, hash_mode)[0]
    except OSError:
        return None


def inventory_rows(files: list[dict]) -> list[dict]:
    rows = []
    for f in sorted(files, key=lambda x: x["original_path"]):
        md = f.get("metadata") or {}
        rows.append({
            "file_id": f.get("file_id"),
            "original_path": f["original_path"],
            "archived_path": f.get("archived_path"),
            "sha256": f.get("sha256"),
            "hash_mode": f.get("hash_mode") or "full",
            "norm_key": (f.get("norm_key") or "")[:16] or None,
            "size": f.get("size"),
            "mtime": f.get("mtime_iso"),
            "ext": f.get("ext"),
            "mime_guess": f.get("mime_guess"),
            "role": f.get("role"),
            "role_evidence": f.get("role_evidence"),
            "duplicate_group": f.get("duplicate_group"),
            "duplicate_basis": f.get("dup_basis"),
            "duplicate_of": f.get("dup_keeper") if f.get("duplicate_group") else None,
            "version_group": f.get("version_group"),
            "version_index": f.get("version_index"),
            "archive_status": f.get("archive_status"),
            "skip_reason": f.get("skip"),
            "readable": f.get("readable"),
            "mode": f.get("mode"),
            "container": f.get("container"),
            "container_member_count": len(f.get("container_members") or []),
            "container_members_truncated": bool(f.get("container_members_truncated")),
            "pdf_pages": f.get("pdf_pages"),
            "pdf_pages_truncated": bool(f.get("pdf_pages_truncated")),
            "metadata": {k: v for k, v in md.items()},
        })
    return rows


def write_inventory(out_dir: str, rows: list[dict]) -> None:
    cols = ["file_id", "original_path", "archived_path", "sha256", "hash_mode", "norm_key",
            "size", "mtime", "ext",
            "mime_guess", "role", "role_evidence", "duplicate_group", "duplicate_basis",
            "duplicate_of", "version_group", "version_index", "archive_status", "skip_reason",
            "readable", "mode", "container", "container_member_count",
            "container_members_truncated", "pdf_pages", "pdf_pages_truncated"]
    with open(os.path.join(out_dir, "inventory.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols + ["metadata_json"])
        for r in rows:
            w.writerow([r.get(c) if r.get(c) is not None else "" for c in cols]
                       + [json.dumps(r["metadata"], ensure_ascii=False)])
    ingest.dump_json(os.path.join(out_dir, "inventory.json"), {"file_count": len(rows), "files": rows})


def write_ops(out_dir: str, ops: list[dict]) -> None:
    with open(os.path.join(out_dir, "operations-log.jsonl"), "w", encoding="utf-8") as f:
        for o in ops:
            f.write(json.dumps(o, ensure_ascii=False, sort_keys=True) + "\n")


def permissions_report(files: list[dict], scan_result: dict) -> dict:
    items = []
    for f in sorted(files, key=lambda x: x["original_path"]):
        items.append({
            "path": f["original_path"],
            "kind": "file",
            "readable": bool(f.get("readable")),
            "mode": f.get("mode"),
            "source": "input:%s" % f["original_path"],
            "archived": bool(f.get("archived_path")),
            "retention_suggestion": RETENTION.get(f.get("role") or "unclassified", RETENTION["unclassified"]),
            "note": f.get("skip") or "",
        })
    dirs = []
    for d in sorted(scan_result.get("dirs", []), key=lambda x: x["rel_path"]):
        dirs.append({
            "path": d["rel_path"], "kind": "directory", "readable": d["readable"],
            "writable": d["writable"], "mode": d["mode"],
            "retention_suggestion": "目录权限随项目策略；不可读目录需补授权后重跑",
        })
    denied = [d for d in dirs if not d["readable"]]
    return {
        "file_count": len(items),
        "readable_files": sum(1 for i in items if i["readable"]),
        "unreadable_files": sum(1 for i in items if not i["readable"]),
        "directories": dirs,
        "unreadable_directories": [d["path"] for d in denied],
        "symlinks_not_followed": scan_result.get("symlinks", []),
        "files": items,
        "scope_note": "本报告只描述本次运行实际观察到的权限；不推断未列出的路径",
    }


def archive_manifest(archive_root: str) -> dict:
    entries = []
    for root, dnames, fnames in os.walk(archive_root):
        dnames.sort()
        for fn in sorted(fnames):
            ap = os.path.join(root, fn)
            rel = os.path.relpath(ap, archive_root).replace(os.sep, "/")
            sha, _ = ingest.sha256_file(ap)
            entries.append({"archived_rel_path": rel, "sha256": sha, "size": os.path.getsize(ap)})
    entries.sort(key=lambda e: e["archived_rel_path"])
    return {
        "archive_root": "archive/",
        "file_count": len(entries),
        "total_bytes": sum(e["size"] for e in entries),
        "root_hash_algorithm": "sha256(\\n.join('<archived_rel_path>\\t<sha256>') + '\\n')",
        "root_hash": ingest.sha256_bytes(
            ("".join("%s\t%s\n" % (e["archived_rel_path"], e["sha256"]) for e in entries)).encode("utf-8")),
        "entries": entries,
    }


def recompute_root_hash(archive_root: str) -> tuple[str | None, int]:
    if not os.path.isdir(archive_root):
        return None, 0
    m = archive_manifest(archive_root)
    return m["root_hash"], m["file_count"]


def archive_readme(case_id, manifest, dup_report, version_report, metrics) -> str:
    lines = [
        "# ARCHIVE-README · 交付归档说明",
        "",
        "案例：`%s`" % case_id,
        "归档根：`archive/`（目录规范：`<project>/<year>/<type>/<normalized-name>`）",
        "",
        "## 1. 怎么复核（不需要本 Skill，仅用 python3 标准库）",
        "",
        "```bash",
        "# 重算归档根哈希并与 archive_manifest.json 对比",
        "python3 - <<'PY'",
        "import hashlib, json, os",
        "m = json.load(open('archive_manifest.json'))",
        "root = m['archive_root']",
        "ents = []",
        "for r, ds, fs in os.walk(root):",
        "    ds.sort()",
        "    for fn in sorted(fs):",
        "        p = os.path.join(r, fn)",
        "        rel = os.path.relpath(p, root).replace(os.sep, '/')",
        "        h = hashlib.sha256(open(p, 'rb').read()).hexdigest()",
        "        ents.append((rel, h))",
        "ents.sort()",
        "calc = hashlib.sha256(''.join('%%s\\t%%s\\n' %% (a, b) for a, b in ents).encode()).hexdigest()",
        "print('PASS' if calc == m['root_hash'] else 'FAIL', calc, m['root_hash'])",
        "PY",
        "",
        "# 或者直接用随包复核脚本",
        "python3 scripts/verify_archive.py --out . --json",
        "```",
        "",
        "## 2. 本次归档事实",
        "",
        "| 指标 | 值 |",
        "|---|---|",
        "| 归档文件数 | %s |" % manifest["file_count"],
        "| 归档总字节 | %s |" % manifest["total_bytes"],
        "| 根哈希 | `%s` |" % manifest["root_hash"],
        "| 重复组 | %s |" % len(dup_report.get("groups", [])),
        "| 版本组 | %s |" % len(version_report.get("groups", [])),
        "| 版本冲突 | %s |" % len(version_report.get("conflicts", [])),
        "| 跳过文件 | %s |" % metrics.get("skipped", 0),
        "",
        "## 3. 判重口径（按内容，不按文件名）",
        "",
        "- `sha256` 全等 → exact duplicate；",
        "- 文本归一化（去页码/分页符/零宽字符、折叠空白、忽略大小写）后 hash 相同 → near duplicate；",
        "- 无文本层且 size ≥ 4KB → `size + 前4KB sha256` 弱指纹（保守合并，日志标 `size+prefix4k`）；",
        "- **同名不同内容不合并**：`inventory.csv` 中 sha 不同、归档名加 `__<sha8>`，日志记 `rename`；",
        "- **异名同内容合并**：同组只归位一份（`kept`），其余成员日志记 `dedupe`，源文件不动。",
        "",
        "## 4. 怎么恢复",
        "",
        "1. 按 `inventory.csv` 的 `original_path` ↔ `archived_path` 映射还原：把 `archive/<archived_path>`",
        "   复制回源目录同名位置（`copy2` 会保留 mtime）；",
        "2. 跳过（skip）与去重（dedupe）的条目 `archived_path` 为空，原文件**从未被修改**，无需恢复动作；",
        "3. 若要撤销整批归档：删除 `archive/` 与本批生成的清单文件即可，输入目录本 Skill 只读。",
        "",
        "## 5. 适用边界",
        "",
        "- 只处理本机可读文件；不联网、不解压容器（容器只登记成员清单，见 `uncertainty`）；",
        "- 元数据只在有出处时填写；无出处一律 `null` + `evidence=unknown`；",
        "- 版本链依据「行政说明 > 文件名版本号 > mtime」，矛盾写进 `version_chain.json.conflicts`；",
        "- PDF 只做有界探测（前 2MB 数页数、上限 200 页），压缩包成员清单上限 500 个 / 256MB；",
        "  触及上限会在 `uncertainty(kind=bounded_read)` 里说明，不假装读出了正文。",
        "",
        "## 6. 证据图（v0.2）",
        "",
        "`evidence-map.json` 把本批的每条关键结论绑到 `(file, sha256, locator)`：",
        "落库副本、重复组、版本边、每个有值元数据字段、跳过/容器项、契约落位、root_hash。",
        "`locator` 支持 `L<n>`（行）、`row<n>/<col>`（伴随表）、`bytes:0-…`（区间/哈希锚点）、",
        "`sha256:<hex>`、`field:<json-path>`。独立复核：",
        "",
        "```bash",
        "python3 scripts/verify_evidence.py --out . --input ../input --case ../input/case.json",
        "```",
        "",
        "它逐条重算 sha256 并检查 locator 在界内；PASS=0 / FAIL=3。改坏任一指针必须报 FAIL。",
        "",
    ]
    return "\n".join(lines)
