# -*- coding: utf-8 -*-
"""arclib.contract — `output_contract` 解析 / 归一化 / 别名与语义部分映射（v0.2b 重标定）。

问题：平台隐藏案例的 `output_contract` 字段名常与已知别名不同（`entries`、`ledger`、
`access_matrix`…）。旧版遇到陌生名只写 `null` + `unbound`，会丢契约覆盖分；
但 v0.2 首版把「命中一个关键词」饱和成 `confidence=1.0`，会产生「高置信错误映射」，
比 `null` 更危险（对抗测试：`project_name → case_id`、`record_id → inventory`、
`integrity_notes → archive_manifest` 都被标成 1.0/verified）。

v0.2b 的三条硬规则：
  1) **置信度重标定**：`semantic-partial` 的 confidence =
     token 加权覆盖率 × (0.70 + 0.30 × top1/top2 边际) × 词形长度惩罚，**硬上限 0.75**；
     `verified` **只允许 native/alias 且 conf ≥ 0.85 且形状匹配**为 true，semantic 一律 false。
  2) **形状校验**：契约声明了类型（string/array/object/integer…）而实际产物形状不兼容时，
     confidence 压到 ≤ 0.40 并标 `shape_mismatch=true`（`array` 声明对「对象内含数组」视为兼容）。
  3) **别名收紧**：`provenance → sources`；`name/id/key/slug → case_id` 保留但降到 0.60 且
     `verified=false`；`integrity` 只有在字段同时含 hash/checksum/manifest 时才偏 `archive_manifest`。

所有启发式（含被压分的）都保留在 `unbound_detail[]`（候选 + 原因 + 置信），不藏不确定性。
"""
from __future__ import annotations

import difflib
import json
import re

# ---------------------------------------------------------------- 已知别名表
# 契约字段 → 本包真实产物键。键已做 lower + 连字符/空格/驼峰归一。
ALIASES = {
    "case_id": "case_id", "caseid": "case_id", "challenge_id": "case_id", "challengeid": "case_id",
    "task_id": "case_id", "taskid": "case_id", "slug": "case_id",
    "name": "case_id", "case_name": "case_id", "identifier": "case_id", "key": "case_id",
    "status": "status", "run_status": "run_status", "state": "status", "outcome": "status",
    "summary": "summary", "result_summary": "summary", "overview": "summary", "abstract": "summary",
    "checks": "checks", "self_checks": "checks", "selfchecks": "checks", "verification": "checks",
    "validations": "checks", "qa": "checks",
    "uncertainty": "uncertainty", "uncertainties": "uncertainty", "gaps": "uncertainty",
    "unknowns": "uncertainty", "caveats": "uncertainty", "limitations": "uncertainty",
    "inventory": "inventory", "file_inventory": "inventory", "fileinventory": "inventory",
    "file_list": "inventory", "filelist": "inventory", "files": "inventory",
    "documents": "inventory", "records": "inventory", "items": "inventory", "ledger": "inventory",
    "archive": "archive", "archive_tree": "archive", "archivetree": "archive",
    "layout": "archive", "directory_tree": "archive", "tree": "archive",
    "manifest": "archive_manifest", "archive_manifest": "archive_manifest",
    "archivemanifest": "archive_manifest", "hashes": "archive_manifest",
    "checksums": "archive_manifest", "integrity": "archive_manifest",
    "version_chain": "version_chain", "versionchain": "version_chain",
    "versions": "version_chain", "version_groups": "version_chain", "lineage": "version_chain",
    "duplicates": "duplicates", "dedupe": "duplicates", "duplicate_groups": "duplicates",
    "dupe_clusters": "duplicates",
    "operations_log": "operations_log", "operationslog": "operations_log",
    "operations": "operations_log", "log": "operations_log", "logs": "operations_log",
    "changelog": "operations_log", "changes": "operations_log", "audit_log": "operations_log",
    "audit_trail": "operations_log", "conflict_log": "conflicts", "conflicts_log": "conflicts",
    "permissions": "permissions", "permissions_report": "permissions",
    "access": "permissions", "access_matrix": "permissions",
    "layout_convention": "layout_convention", "layout": "layout_convention",
    "directory_layout": "layout_convention", "archive_layout": "layout_convention",
    "path_template": "layout_convention", "naming_convention": "layout_convention",
    "metadata": "metadata_fields", "metadata_fields": "metadata_fields",
    "field_dictionary": "metadata_fields", "schema": "metadata_fields",
    "metrics": "metrics", "statistics": "metrics", "counts": "metrics", "stats": "metrics",
    "steps": "steps", "method": "steps", "reproduce": "steps", "procedure": "steps",
    "sources": "sources", "origin": "sources", "provenance": "sources", "citations": "sources",
    "conflicts": "conflicts",
    "notes": "notes", "remarks": "notes",
    "revisions": "revisions", "revision_notes": "revisions", "entries": "inventory",
}

# 弱别名：命中但语义可能不同（id/name/key 不等于案例标识），降置信、不 verified。
WEAK_ALIASES = {"name", "id", "key", "slug", "identifier", "task_id", "taskid"}
ALIAS_CONF_DEFAULT = 0.95
ALIAS_CONF_WEAK = 0.60

# 语义最近邻：每个产物键对应 (关键词, 说明)。关键词可为 str（权重 1.0）或 (str, 权重)。
KNOWN_ARTIFACTS = {
    "case_id": (["case", "caseid", ("challenge", 1.0), ("task", 1.0), ("slug", 0.8),
                 ("name", 0.45), ("identifier", 0.8), ("key", 0.45), ("id", 0.5),
                 "案例", "编号", "任务"],
                "案例标识"),
    "status": (["status", "state", "outcome", "health", "completion", "状态", "结果状态"],
               "运行状态"),
    "summary": (["summary", "abstract", "overview", "digest", "brief", "recap",
                 "摘要", "概述", "总结"],
                "计数闭合摘要"),
    "checks": (["check", "checks", "validation", "verify", "verification", "qa", "test",
                "assertion", "selfcheck", "检查", "校验", "自证"],
               "自证检查清单"),
    "uncertainty": (["uncertainty", "uncertain", "unknown", "gap", "caveat", "limitation",
                     "risk", "warning", "issue", "不确定", "未知", "风险", "缺口"],
                    "不确定性与缺口"),
    "inventory": (["inventory", "file", "files", "record", "records", "item", "items",
                   "entry", "entries", "listing", "catalog", "catalogue", "ledger", "register",
                   "document", "documents", "asset", "assets", "filelist",
                   "清单", "文件列表", "台账", "目录清单"],
                  "逐文件清单（inventory）"),
    "archive": (["archive", "tree", "layout", "structure", "folder", "directory", "hierarchy",
                 "organization", "归档", "目录树", "结构", "组织"],
                "真实归档目录树"),
    "archive_manifest": (["manifest", "checksum", "checksums", "hash", "hashes", "digest",
                          "signature", "fingerprint", "integrity",
                          "校验和", "哈希", "指纹", "完整性"],
                         "归档根哈希与逐条 sha256"),
    "version_chain": (["version", "versions", "revision", "lineage", "ancestry", "supersede",
                       "supersedes", "history", "chain", "版本", "版本链", "谱系", "取代"],
                      "版本组与取代关系 DAG"),
    "duplicates": (["duplicate", "duplicates", "dup", "dupe", "dedupe", "redundant", "clone",
                    "cluster", "clusters", "same", "重复", "去重", "副本组", "簇"],
                   "按内容的重复组"),
    "operations_log": (["operation", "operations", "log", "logs", "audit", "journal",
                        "changelog", "action", "actions", "activity", "trace", "event",
                        "events", "日志", "操作记录", "动作"],
                       "逐文件操作日志"),
    "permissions": (["permission", "permissions", "access", "acl", "mode", "rights",
                     "security", "readable", "owner", "权限", "访问", "可读性"],
                    "权限报告"),
    "metadata_fields": (["metadata", "meta", "field", "fields", "schema", "dictionary",
                         "attributes", "properties", "元数据", "字段", "字段字典"],
                        "元数据字段字典"),
    "metrics": (["metric", "metrics", "statistic", "statistics", "stats", "count", "counts",
                 "number", "numbers", "tally", "kpi", "指标", "统计", "计数"],
                "计数闭合指标"),
    "steps": (["step", "steps", "method", "procedure", "process", "recipe", "reproduce",
               "pipeline", "workflow", "howto", "步骤", "流程", "复跑"],
              "可复跑步骤"),
    "sources": (["source", "sources", "input", "origin", "citation", "evidence", "reference",
                 "references", "provenance", "来源", "输入", "证据", "出处"],
                "输入来源与证据"),
    "conflicts": (["conflict", "conflicts", "contradiction", "disagreement", "discrepancy",
                   "mismatch", "冲突", "矛盾", "不一致"],
                  "版本定序冲突"),
    "notes": (["note", "notes", "remark", "remarks", "comment", "comments", "annotation",
               "备注", "说明", "注解"],
              "自由备注"),
    "revisions": (["revision", "revisions", "amendment", "amendments", "fix", "fixes",
                   "repair", "修订", "修复", "改动"],
                  "复核后的修订记录"),
    "layout_convention": (["layout", "template", "structure", "directory", "folder",
                           "naming", "convention", "pattern", "organization",
                           "目录", "约定", "命名", "模板", "结构"],
                          "目录/命名约定来源与 pattern"),
}

# `integrity` 是危险词：只有在字段名同时带这些 token 时才允许指向 archive_manifest。
INTEGRITY_NEEDS = {"hash", "hashes", "checksum", "checksums", "manifest", "digest",
                   "fingerprint", "signature", "sha", "sha256"}

PARTIAL_MIN = 0.42        # 语义部分映射的最低分
CONFIDENT = 0.85          # ≥ 此分才允许 verified
SEMANTIC_CAP = 0.75       # semantic-partial 的硬上限（永不等于确定）
SHAPE_MISMATCH_CAP = 0.40  # 形状不兼容时的置信上限

# ---------------------------------------------------------------- 归一化
_MARK = re.compile(r"^[\s`*\-•·>#\d.)、]+")
_TYPE_SUFFIX = re.compile(r"\s*[\(（\[【:：]\s*(string|str|object|obj|array|list|dict|number|int|"
                          r"float|bool|boolean|integer|null|json|map|record|字符串|对象|数组|列表|数字|布尔)"
                          r"[\)）\]】]?\s*$", re.I)
_SEPS = re.compile(r"[,;|、，；\n\r\t]+")

CONTAINER_KEYS = {
    "required", "optional", "fields", "output_fields", "outputs", "properties",
    "required_fields", "optional_fields", "items", "schema", "output_contract",
    "expected_output", "contract", "deliverables", "deliverable", "output",
    "expected", "artifacts", "required_output", "columns", "keys", "entries_required",
}
META_KEYS = {
    "format", "type", "encoding", "lang", "language", "description", "desc",
    "note", "comment", "example", "example_value", "nullable", "required_flag",
}
_TYPE_WORDS = {"string", "str", "object", "obj", "array", "list", "dict", "number", "int",
               "float", "bool", "boolean", "integer", "null", "json", "yaml", "markdown",
               "csv", "tsv", "text", "map", "record", "文件", "数组", "对象", "字符串"}
_TYPE_CANON = {
    "string": "string", "str": "string", "text": "string", "字符串": "string",
    "integer": "number", "int": "number", "number": "number", "float": "number",
    "数字": "number",
    "boolean": "boolean", "bool": "boolean", "布尔": "boolean",
    "array": "array", "list": "array", "数组": "array", "列表": "array",
    "object": "object", "obj": "object", "dict": "object", "map": "object",
    "record": "object", "json": "object", "对象": "object",
}


def _clean_field_name(s: str) -> str:
    s = s.strip().strip("\"'`")
    s = _MARK.sub("", s).strip()
    s = _TYPE_SUFFIX.sub("", s).strip()
    s = s.strip("\"'`").strip()
    s = s.strip("[]{}()<>")
    s = s.rstrip("?*").strip()
    return s


def _looks_like_field(s: str) -> bool:
    if not s or len(s) > 80:
        return False
    if any(c.isspace() for c in s) and len(s.split()) > 4:
        return False
    return bool(re.search(r"[A-Za-z0-9\u4e00-\u9fff]", s))


def _as_type(word: str) -> str | None:
    return _TYPE_CANON.get((word or "").strip().lower())


def normalize_contract_value(v, _depth: int = 0, _out: list | None = None) -> list:
    """把任意形状的契约值归一化成字段名列表（保序去重）。"""
    if _out is None:
        _out = []
    if _depth > 6:
        return _out
    if v is None:
        return _out
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return _out
        if s[:1] in "[{" and s[-1:] in "]}":
            try:
                return normalize_contract_value(json.loads(s), _depth + 1, _out)
            except Exception:
                pass
        parts = [p for p in _SEPS.split(s) if p.strip()]
        if len(parts) == 1:
            parts = re.split(r"\s+(?:and|以及|与)\s+", parts[0])
        for p in parts:
            cand = _clean_field_name(p)
            if "=" in cand and len(cand.split("=")) == 2:
                cand = _clean_field_name(cand.split("=")[0])
            if _looks_like_field(cand):
                _out.append(cand)
        return _out
    if isinstance(v, (list, tuple, set)):
        for x in v:
            if isinstance(x, dict):
                picked = False
                for nk in ("name", "field", "id", "key", "path", "slug"):
                    nv = x.get(nk)
                    if isinstance(nv, str) and _looks_like_field(_clean_field_name(nv)):
                        cand = _clean_field_name(nv)
                        if cand.lower() not in _TYPE_WORDS:
                            _out.append(cand)
                        picked = True
                        break
                if not picked:
                    for k2 in x:
                        kl2 = str(k2).lower().strip()
                        if kl2 in META_KEYS or kl2 in CONTAINER_KEYS:
                            continue
                        cand2 = _clean_field_name(str(k2))
                        if _looks_like_field(cand2) and cand2.lower() not in _TYPE_WORDS:
                            _out.append(cand2)
            else:
                normalize_contract_value(x, _depth + 1, _out)
        return _out
    if isinstance(v, dict):
        for k, sub in v.items():
            kl = str(k).lower().strip()
            if kl in CONTAINER_KEYS:
                normalize_contract_value(sub, _depth + 1, _out)
                continue
            if kl in META_KEYS:
                continue
            cand = _clean_field_name(str(k))
            if _looks_like_field(cand) and cand.lower() not in _TYPE_WORDS:
                _out.append(cand)
            if isinstance(sub, dict):
                for nk in ("name", "field", "id", "key", "path", "slug"):
                    nv = sub.get(nk)
                    if isinstance(nv, str) and _looks_like_field(_clean_field_name(nv)):
                        cand2 = _clean_field_name(nv)
                        if cand2 not in _out:
                            _out.append(cand2)
                normalize_contract_value(sub, _depth + 1, _out)
            elif not isinstance(sub, str):
                normalize_contract_value(sub, _depth + 1, _out)
        return _out
    return _out


def _field_type_from_value(sub) -> str | None:
    """在「键→类型」对象里，从值推断声明类型（value 可能是 "array" 或 {"type":"array"}）。"""
    if isinstance(sub, str):
        return _as_type(sub)
    if isinstance(sub, dict):
        for k in ("type", "kind", "dtype", "datatype"):
            t = _as_type(str(sub.get(k, "")))
            if t:
                return t
    return None


def normalize_contract_spec(v, _depth: int = 0, _out: list | None = None) -> list:
    """与 normalize_contract_value 同一遍历，但保留可推断的声明类型。

    返回 [{"name": str, "type": str|None}]，顺序与 normalize_contract_value 一致。
    """
    if _out is None:
        _out = []
    if _depth > 6:
        return _out
    if v is None:
        return _out
    if isinstance(v, str):
        s = v.strip()
        if s[:1] in "[{" and s[-1:] in "]}":
            try:
                return normalize_contract_spec(json.loads(s), _depth + 1, _out)
            except Exception:
                pass
        parts = [p for p in _SEPS.split(s) if p.strip()]
        if len(parts) == 1:
            parts = re.split(r"\s+(?:and|以及|与)\s+", parts[0])
        for p in parts:
            raw = p.strip()
            cand = _clean_field_name(raw)
            if "=" in cand and len(cand.split("=")) == 2:
                cand = _clean_field_name(cand.split("=")[0])
            if not _looks_like_field(cand):
                continue
            m = _TYPE_SUFFIX.search(raw)
            t = _as_type(m.group(1)) if m else None
            if t is None and "=" in raw:
                t = _as_type(raw.split("=", 1)[1])
            _out.append({"name": cand, "type": t})
        return _out
    if isinstance(v, (list, tuple, set)):
        for x in v:
            if isinstance(x, dict):
                picked = False
                for nk in ("name", "field", "id", "key", "path", "slug"):
                    nv = x.get(nk)
                    if isinstance(nv, str) and _looks_like_field(_clean_field_name(nv)):
                        cand = _clean_field_name(nv)
                        if cand.lower() not in _TYPE_WORDS:
                            _out.append({"name": cand, "type": _field_type_from_value(x)})
                        picked = True
                        break
                if not picked:
                    for k2, sub2 in x.items():
                        kl2 = str(k2).lower().strip()
                        if kl2 in META_KEYS or kl2 in CONTAINER_KEYS:
                            continue
                        cand2 = _clean_field_name(str(k2))
                        if _looks_like_field(cand2) and cand2.lower() not in _TYPE_WORDS:
                            _out.append({"name": cand2, "type": _field_type_from_value(sub2)})
            else:
                normalize_contract_spec(x, _depth + 1, _out)
        return _out
    if isinstance(v, dict):
        for k, sub in v.items():
            kl = str(k).lower().strip()
            if kl in CONTAINER_KEYS:
                normalize_contract_spec(sub, _depth + 1, _out)
                continue
            if kl in META_KEYS:
                continue
            cand = _clean_field_name(str(k))
            if _looks_like_field(cand) and cand.lower() not in _TYPE_WORDS:
                _out.append({"name": cand, "type": _field_type_from_value(sub)})
            if isinstance(sub, dict):
                for nk in ("name", "field", "id", "key", "path", "slug"):
                    nv = sub.get(nk)
                    if isinstance(nv, str) and _looks_like_field(_clean_field_name(nv)):
                        cand2 = _clean_field_name(nv)
                        if cand2 not in [x["name"] for x in _out]:
                            _out.append({"name": cand2, "type": _field_type_from_value(sub)})
                normalize_contract_spec(sub, _depth + 1, _out)
            elif not isinstance(sub, str):
                normalize_contract_spec(sub, _depth + 1, _out)
        return _out
    return _out


def _dedupe(seq: list) -> list:
    seen, out = set(), []
    for x in seq:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


CONTRACT_KEYS = ("output_contract", "outputContract", "expected_output", "expectedOutput",
                 "result_contract", "required_fields", "requiredFields", "output_fields",
                 "outputFields", "contract", "outputs", "deliverables", "artifacts_required")


def _extract(case, spec_mode: bool, max_depth: int = 4):
    if not isinstance(case, dict):
        return [], None
    queue: list[tuple[dict, str, int]] = [(case, "", 0)]
    seen_ids = set()
    while queue:
        node, prefix, depth = queue.pop(0)
        if depth > max_depth or id(node) in seen_ids:
            continue
        seen_ids.add(id(node))
        for k in CONTRACT_KEYS:
            if k in node:
                raw = normalize_contract_spec(node[k]) if spec_mode else _dedupe(normalize_contract_value(node[k]))
                if spec_mode:
                    names, uniq = [], []
                    for it in raw:
                        if it["name"] not in names:
                            names.append(it["name"])
                            uniq.append(it)
                    raw = uniq
                if raw:
                    return raw, (prefix + k)
        for k in ("case", "meta", "metadata", "task", "spec", "result", "config", "payload",
                  "output", "output_format", "outputFormat", "deliverable"):
            sub = node.get(k)
            if isinstance(sub, dict):
                queue.append((sub, prefix + k + ".", depth + 1))
    return [], None


def extract_contract(case, max_depth: int = 4) -> tuple[list, str | None]:
    """返回 (字段名列表, 命中路径)。"""
    fields, src = _extract(case, False, max_depth)
    return fields, src


def extract_contract_spec(case, max_depth: int = 4) -> tuple[list, str | None]:
    """返回 ([{"name","type"}], 命中路径)。"""
    return _extract(case, True, max_depth)


# ---------------------------------------------------------------- 语义打分
_WORD_SPLIT = re.compile(r"[^0-9A-Za-z\u4e00-\u9fff]+")


def tokens(name: str) -> list:
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name or "")
    out = []
    for t in _WORD_SPLIT.split(s):
        t = t.strip().lower()
        if not t:
            continue
        if len(t) > 4 and t.endswith("s") and not t.endswith("ss"):
            t = t[:-1]
        out.append(t)
    return out


def _ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b).ratio()


def _kw_pairs(keywords):
    for k in keywords:
        if isinstance(k, tuple):
            yield k[0], float(k[1])
        else:
            yield k, 1.0


def _token_match(t: str, keyword: str) -> float:
    """单个 token 与关键词的匹配度（0..1，不含权重）。"""
    k = keyword.lower()
    kn = re.sub(r"[^0-9a-z\u4e00-\u9fff]", "", k)
    if not kn:
        return 0.0
    if t == kn:
        return 1.0
    if len(t) >= 4 and (t in kn or kn in t):
        return 0.6 * (min(len(t), len(kn)) / max(len(t), len(kn)))
    r = _ratio(t, kn)
    return 0.5 * r if r >= 0.6 else 0.0


def _coverage(field: str, keywords: list) -> float:
    """token 加权覆盖率：命中 token 权重和 / token 数（不因单 token 命中就饱和到 1）。"""
    toks = tokens(field)
    if not toks:
        return 0.0
    total = 0.0
    for t in toks:
        best = 0.0
        for kw, w in _kw_pairs(keywords):
            m = _token_match(t, kw)
            if m > 0:
                best = max(best, m * w)
        total += best
    return min(1.0, total / len(toks))


def _coverage_guarded(field: str, target: str, keywords: list) -> float:
    """带危险词护栏的覆盖率：`integrity` 无 hash/checksum 上下文时权重降到 0.35。"""
    toks = tokens(field)
    if not toks:
        return 0.0
    has_integrity_ctx = bool(set(toks) & INTEGRITY_NEEDS)
    total = 0.0
    for t in toks:
        best = 0.0
        for kw, w in _kw_pairs(keywords):
            if target == "archive_manifest" and kw == "integrity" and not has_integrity_ctx:
                w *= 0.35
            m = _token_match(t, kw)
            if m > 0:
                best = max(best, m * w)
        total += best
    return min(1.0, total / len(toks))


def score_map(field: str) -> dict:
    """返回 {target: coverage}（含护栏），按分降序。"""
    scores = {}
    for target, (kws, _desc) in KNOWN_ARTIFACTS.items():
        s = _coverage_guarded(field, target, kws)
        if s > 0:
            scores[target] = s
    return dict(sorted(scores.items(), key=lambda kv: (-kv[1], kv[0])))


def _len_factor(field: str) -> float:
    toks = tokens(field)
    if not toks:
        return 0.7
    if len(toks) == 1:
        return 0.85
    return 1.0


def score_field(field: str, target: str | None = None) -> float:
    """单产物或最佳 conf。给定时返回该 target 的最终置信（含边际与词形）。"""
    scores = score_map(field)
    if not scores:
        return 0.0
    tops = list(scores.items())
    top1, top2 = tops[0][1], (tops[1][1] if len(tops) > 1 else 0.0)
    margin = (top1 - top2) / top1 if top1 > 0 else 0.0
    factor = 0.70 + 0.30 * margin
    conf = min(SEMANTIC_CAP, top1 * factor * _len_factor(field))
    if target is None:
        return round(conf, 3)
    if target not in scores:
        return 0.0
    if target == tops[0][0]:
        return round(conf, 3)
    # 非 top1 候选：按其自身覆盖率给一个不高于 top1 的分
    return round(min(SEMANTIC_CAP, scores[target] * factor * _len_factor(field) * 0.8), 3)


def semantic_candidates(field: str, top: int = 3) -> list:
    scores = score_map(field)
    if not scores:
        return []
    tops = list(scores.items())
    top1, top2 = tops[0][1], (tops[1][1] if len(tops) > 1 else 0.0)
    margin = (top1 - top2) / top1 if top1 > 0 else 0.0
    factor = 0.70 + 0.30 * margin
    out = []
    for i, (target, cov) in enumerate(tops[:top]):
        desc = KNOWN_ARTIFACTS[target][1]
        if i == 0:
            conf = min(SEMANTIC_CAP, cov * factor * _len_factor(field))
        else:
            conf = min(SEMANTIC_CAP, cov * factor * _len_factor(field) * 0.8)
        out.append({"bound_to": target, "confidence": round(conf, 3),
                    "reason": ("字段名 %r 与产物 %r（%s）token 加权覆盖 %.3f、top1/top2 边际 %.3f → conf %.3f"
                               % (field, target, desc, cov, margin, conf))})
    return out


# ---------------------------------------------------------------- 形状校验
def value_shape(v) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    if isinstance(v, dict):
        return "object"
    return type(v).__name__


def shape_compatible(declared: str | None, value) -> bool:
    """声明类型 vs 实际值形状。`array` 对「对象内含数组」视为兼容（如 inventory.files）。"""
    if not declared:
        return True
    d = _TYPE_CANON.get(declared, declared)
    actual = value_shape(value)
    if d == "array":
        if actual == "array":
            return True
        if actual == "object" and isinstance(value, dict):
            return any(isinstance(x, list) for x in value.values())
        return False
    if d == "object":
        return actual == "object"
    if d == "string":
        return actual == "string"
    if d == "number":
        return actual == "number"
    if d == "boolean":
        return actual == "boolean"
    return True


# ---------------------------------------------------------------- 落位
def bind(contract: list, value_map: dict, aliases: dict | None = None,
         spec: list | None = None) -> dict:
    """把契约字段逐一落位；返回 bound/unbound/unbound_detail/resolved/stats/summary。

    * native  : 字段名 == 真实产物键
    * alias   : 命中别名表（弱别名如 name/id/key 降到 0.60 且不 verified）
    * semantic: 语义最近邻部分映射（confidence ≤ 0.75，一律 verified=false）
    * null    : 无候选（value 写 None），候选仍完整保留在 unbound_detail
    另外：声明类型与实际形状不兼容时 confidence ≤ 0.40 并标 `shape_mismatch`。
    """
    aliases = aliases or ALIASES
    type_map = {}
    for it in (spec or []):
        if isinstance(it, dict) and it.get("name"):
            type_map[it["name"]] = it.get("type")
        elif isinstance(it, str):
            type_map[it] = None

    bound: dict = {}
    unbound: list = []
    unbound_detail: list = []
    resolved: dict = {}
    stats = {"native": 0, "alias": 0, "semantic": 0, "null": 0, "total": len(contract),
             "shape_mismatch": 0, "weak_alias": 0, "verified": 0}

    for k in contract:
        norm = k.lower().replace("-", "_").replace(" ", "_")
        declared = type_map.get(k)
        target = None
        method = None
        conf = 0.0
        if k in value_map:
            target, method, conf = k, "native", 1.0
        elif norm in aliases and aliases[norm] in value_map:
            target = aliases[norm]
            conf = ALIAS_CONF_WEAK if norm in WEAK_ALIASES else ALIAS_CONF_DEFAULT
            method = "alias"
        else:
            cands = semantic_candidates(k)
            if cands and cands[0]["confidence"] >= PARTIAL_MIN:
                target = cands[0]["bound_to"]
                conf = cands[0]["confidence"]
                method = "semantic-partial"

        if target is None:
            unbound.append(k)
            cands = semantic_candidates(k)
            unbound_detail.append({
                "field": k, "bound_to": None, "method": "null-no-source",
                "confidence": (cands[0]["confidence"] if cands else 0.0),
                "candidates": cands,
                "declared_type": declared,
                "note": ("最佳候选置信 %.3f < 阈值 %.2f，未取用；不编造，保留候选供人工确认"
                         % (cands[0]["confidence"], PARTIAL_MIN)) if cands else
                        "本包无同义产物候选；未编造，保留为 null",
            })
            resolved[k] = None
            stats["null"] += 1
            continue

        actual = value_shape(value_map.get(target))
        shape_ok = shape_compatible(declared, value_map.get(target))
        if not shape_ok:
            conf = min(conf, SHAPE_MISMATCH_CAP)
            stats["shape_mismatch"] += 1
        verified = bool(method in ("native", "alias") and conf >= CONFIDENT and shape_ok)
        if method == "alias" and norm in WEAK_ALIASES:
            stats["weak_alias"] += 1
        if verified:
            stats["verified"] += 1

        bound[k] = {"bound_to": target, "method": method,
                    "confidence": round(conf, 3), "verified": verified,
                    "declared_type": declared, "actual_shape": actual,
                    "shape_mismatch": (not shape_ok)}
        if method == "alias":
            bound[k]["reason"] = ("命中别名表：%s -> %s%s" % (
                k, target, "（弱别名：名称类字段不等于案例标识，已降置信且不 verified）"
                if norm in WEAK_ALIASES else ""))
        elif method == "native":
            bound[k]["reason"] = "契约字段名与本包产物键同名"
        else:
            bound[k]["reason"] = "语义最近邻部分映射（启发式，未验证）"
        if not shape_ok:
            bound[k]["note"] = ("声明类型 %r 与实际产物形状 %r 不兼容 → 置信压到 ≤%.2f"
                                % (declared, actual, SHAPE_MISMATCH_CAP))
        resolved[k] = value_map.get(target)

        if method == "semantic-partial" or (method == "alias" and not verified) or not shape_ok:
            cands = semantic_candidates(k)
            if not shape_ok:
                for c in cands:
                    c["confidence"] = round(min(c["confidence"], SHAPE_MISMATCH_CAP), 3)
                if cands:
                    cands[0]["reason"] += "；形状不兼容，置信压到 ≤%.2f" % SHAPE_MISMATCH_CAP
            if method == "alias":
                cands = [{"bound_to": target, "confidence": round(conf, 3),
                          "reason": bound[k]["reason"]}] + [c for c in cands if c["bound_to"] != target]
            unbound_detail.append({
                "field": k, "bound_to": target, "method": method,
                "confidence": round(conf, 3), "declared_type": declared,
                "actual_shape": actual, "shape_mismatch": (not shape_ok),
                "candidates": cands[:3],
                "note": ("形状不兼容（声明 %s，实际 %s），已压分" % (declared, actual)) if not shape_ok
                        else ("弱别名/启发式映射，未验证" if method == "alias"
                              else "启发式部分映射（未验证）"),
            })
        if method == "semantic-partial":
            stats["semantic"] += 1
        elif method == "alias":
            stats["alias"] += 1
        else:
            stats["native"] += 1

    summary = {
        "declared": stats["total"],
        "bound_native": stats["native"],
        "bound_alias": stats["alias"],
        "bound_semantic": stats["semantic"],
        "shape_mismatch": stats["shape_mismatch"],
        "weak_alias": stats["weak_alias"],
        "verified": stats["verified"],
        "unbound": stats["null"],
    }
    return {"bound": bound, "unbound": unbound, "unbound_detail": unbound_detail,
            "resolved": resolved, "stats": stats, "summary": summary}
