#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_evidence.py — 独立复核 evidence-map.json：逐条重算 sha256 并检查 locator 在界内。

不依赖本 Skill 的其他模块（除 arclib 的流式哈希），只用标准库；不联网。
用法：
    python3 scripts/verify_evidence.py --out /app/output --input /input --case /input/case.json
    python3 scripts/verify_evidence.py --out /app/output --json
退出码：0 = 全部 PASS；3 = 有 FAIL；2 = evidence-map.json 读不到。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sys

RE_LINE = re.compile(r"^L(\d+)(?:-(\d+))?$")
RE_BYTES = re.compile(r"^bytes:0-(.+)$")
RE_SHA = re.compile(r"^sha256:([0-9a-f]{64})$")
RE_ROW = re.compile(r"^(?:row|item)(\d+)(?:/(.+))?$")
RE_FIELD = re.compile(r"^field:(.+)$")
MAX_READ = 5 << 20          # locator 检查最多读 5MB（有界）
MAX_POINTERS = 5000


SAMPLED_OVER = 512 << 20      # 与 archive_repair.py 的 MAX_HASH_BYTES 对齐
SAMPLED_HEAD = 8 << 20


def sha256_file(path: str):
    h = hashlib.sha256()
    n = 0
    try:
        with open(path, "rb") as f:
            while True:
                b = f.read(1 << 20)
                if not b:
                    break
                n += len(b)
                h.update(b)
    except OSError:
        return None, 0
    return h.hexdigest(), n


def sha256_sampled(path: str):
    """与主流程一致的采样指纹（>512MB 的文件用它；manifest/指针也按同一口径记录）。"""
    try:
        size = os.path.getsize(path)
        h = hashlib.sha256()
        with open(path, "rb") as f:
            head = f.read(SAMPLED_HEAD)
            if size > SAMPLED_HEAD:
                f.seek(max(SAMPLED_HEAD, size - SAMPLED_HEAD))
                tail = f.read(SAMPLED_HEAD)
            else:
                tail = b""
        h.update(b"sampled\0")
        h.update(str(size).encode("ascii") + b"\0")
        h.update(head)
        h.update(b"\0tail\0")
        h.update(tail)
        return h.hexdigest(), size
    except OSError:
        return None, 0


def content_sha(path: str):
    """按主流程口径取内容指纹：>512MB 采样，否则全量。"""
    try:
        size = os.path.getsize(path)
    except OSError:
        return None, 0
    return sha256_sampled(path) if size > SAMPLED_OVER else sha256_file(path)


def read_head(path: str, limit: int = MAX_READ) -> bytes | None:
    try:
        with open(path, "rb") as f:
            return f.read(limit)
    except OSError:
        return None


def check_json_field(path: str, field_path: str) -> tuple[bool, str]:
    name = field_path.split("/")[-1].strip()
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
    except Exception as e:
        return False, "JSON 读取失败：%s" % e

    def walk(o, depth=0):
        if depth > 8:
            return False
        if isinstance(o, dict):
            if name in o:
                return True
            return any(walk(v, depth + 1) for v in o.values())
        if isinstance(o, list):
            # 契约也可以是字段名数组（["status", "inventory", ...]）
            if any(isinstance(x, str) and x.strip() == name for x in o[:500]):
                return True
            return any(walk(v, depth + 1) for v in o[:200])
        return False

    return (True, "字段 %r 存在于 JSON" % name) if walk(d) else (False, "JSON 里找不到字段 %r" % name)


def check_row(path: str, n: int, col: str | None) -> tuple[bool, str]:
    """伴随表 row<n>/<col>：CSV 看行数（含表头）与列名；JSON 看列表长度。"""
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext in (".csv", ".tsv"):
            with open(path, "r", encoding="utf-8-sig", newline="") as f:
                rd = csv.reader(f, delimiter="\t" if ext == ".tsv" else ",")
                rows = list(rd)
            if len(rows) < n:
                return False, "CSV 只有 %d 行，定位到 row%d" % (len(rows), n)
            if col:
                header = [c.strip() for c in (rows[0] if rows else [])]
                if col.strip() not in header and col.strip() not in [c.strip() for c in header]:
                    return False, "CSV 表头无列 %r（表头：%s）" % (col, ",".join(header[:8]))
            return True, "CSV 第 %d 行存在%s" % (n, "，列 %r 存在" % col if col else "")
        if ext == ".json":
            with open(path, "r", encoding="utf-8") as f:
                d = json.load(f)
            items = d if isinstance(d, list) else (d.get("rows") or d.get("items") or d.get("records") or [])
            if not isinstance(items, list) or len(items) < n:
                return False, "JSON 条目不足，定位到 item%d" % n
            if col and isinstance(items[n - 1], dict) and col not in items[n - 1]:
                # JSON 行可能从 0 或 1 计；放宽为「任意行含该列」
                if not any(isinstance(x, dict) and col in x for x in items):
                    return False, "JSON 里找不到列 %r" % col
            return True, "JSON 第 %d 条存在%s" % (n, "，列 %r 存在" % col if col else "")
    except Exception as e:
        return False, "伴随表读取失败：%s" % e
    return True, "非表格扩展名 %s，仅确认文件存在" % ext


def check_pointer(ptr: dict, roots: dict) -> tuple[bool, str]:
    root = ptr.get("root") or "input"
    rel = ptr.get("file") or ""
    base = roots.get(root)
    if not base:
        return False, "root=%s 无解析路径" % root
    path = base if (root == "case" and os.path.isfile(base)) else os.path.join(base, rel)
    if root == "case":
        path = base
    if not os.path.isfile(path):
        return False, "文件不存在：%s（root=%s）" % (rel or path, root)
    sha, size = content_sha(path)
    want = ptr.get("sha256")
    if want and sha != want:
        return False, "sha256 不符：磁盘 %s… vs 记录 %s…" % ((sha or "?")[:12], want[:12])
    loc = ptr.get("locator") or "file"
    lt = ptr.get("locator_type") or "file"
    if lt == "line":
        m = RE_LINE.match(loc)
        if not m:
            return False, "locator 不是合法行号：%r" % loc
        n = int(m.group(1))
        data = read_head(path) or b""
        lines = data.decode("utf-8", "replace").count("\n") + 1
        if n > lines:
            return False, "行号 %d 超出文件行数 %d（可能只读了前 5MB）" % (n, lines)
        return True, "L%d 在界内（文件 ≥%d 行）" % (n, lines)
    if lt == "companion_row":
        m = RE_ROW.match(loc.split("/")[0]) if "/" in loc else RE_ROW.match(loc)
        if not m:
            # 形如 row2/负责人
            m2 = re.match(r"^(?:row|item)(\d+)/(.+)$", loc)
            if not m2:
                return False, "locator 不是合法伴随表定位：%r" % loc
            return check_row(path, int(m2.group(1)), m2.group(2))
        col = loc.split("/", 1)[1] if "/" in loc else None
        return check_row(path, int(m.group(1)), col)
    if lt == "byte_range":
        m = RE_BYTES.match(loc)
        if not m:
            return False, "locator 不是合法字节区间：%r" % loc
        tail = m.group(1)
        if RE_SHA.match("sha256:" + tail):
            return (True, "字节区间以内容哈希锚定，与记录一致") if tail == want else \
                   (False, "字节区间哈希锚点与 sha256 不符")
        if tail.isdigit():
            if size < int(tail):
                return False, "区间终点 %s 超过文件大小 %d" % (tail, size)
            return True, "区间 0-%s 在 %d 字节内" % (tail, size)
        return True, "非数值锚点，仅确认文件存在"
    if lt == "content_hash":
        m = RE_SHA.match(loc)
        if not m:
            return False, "locator 不是合法内容哈希：%r" % loc
        return (True, "内容哈希一致") if m.group(1) == sha else (False, "内容哈希与重算不符")
    if lt == "json_field":
        m = RE_FIELD.match(loc)
        if not m:
            return False, "locator 不是合法 JSON 字段：%r" % loc
        return check_json_field(path, m.group(1))
    if lt == "filename":
        body = loc.split(":", 1)[1] if ":" in loc else loc
        # `name:date:2023-04-11` / `name:year:2023` / `name:sample:A`：核对命中值确实在文件名里
        if ":" in body:
            tag, val = body.split(":", 1)
            if val and val not in (rel or ""):
                return False, "文件名 %r 里没有命中值 %r（tag=%s）" % (rel, val, tag)
            return True, "文件名命中 %s=%s 可核对" % (tag, val)
        return True, "文件名出处标签 %r（无具体值时只确认文件存在）" % body
    if lt == "path_segment":
        m = re.search(r"path-seg:(\S+)", loc)
        if m and m.group(1) not in (rel or "").split("/"):
            return False, "路径里没有段 %r" % m.group(1)
        return True, "路径段出处可核对"
    return True, "仅确认文件存在（locator=%r）" % loc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="独立复核 evidence-map.json（不联网、纯 stdlib）")
    ap.add_argument("--out", required=True, help="产物根（含 evidence-map.json）")
    ap.add_argument("--input", default=None, help="输入根（默认取 evidence-map.roots.input）")
    ap.add_argument("--case", default=None, help="case.json 路径（默认取 evidence-map.roots.case）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    out_dir = os.path.abspath(a.out)
    map_path = os.path.join(out_dir, "evidence-map.json")
    if not os.path.isfile(map_path):
        print("[FAIL] evidence-map.json 不存在：%s" % map_path)
        return 2
    try:
        with open(map_path, "r", encoding="utf-8") as f:
            em = json.load(f)
    except Exception as e:
        print("[FAIL] evidence-map.json 解析失败：%s" % e)
        return 2

    roots = dict(em.get("roots") or {})
    roots["out"] = out_dir
    if a.input:
        roots["input"] = os.path.abspath(a.input)
    if a.case:
        roots["case"] = os.path.abspath(a.case)

    checks, fails = [], []
    nptr = 0
    for e in em.get("entries", []):
        for p in e.get("evidence", []):
            if nptr >= MAX_POINTERS:
                break
            nptr += 1
            ok, detail = check_pointer(p, roots)
            row = {"evidence_id": e.get("evidence_id"), "kind": e.get("kind"),
                   "file": p.get("file"), "root": p.get("root"),
                   "locator": p.get("locator"), "sha256_ok": ok, "detail": detail}
            checks.append(row)
            if not ok:
                fails.append(row)
        if nptr >= MAX_POINTERS:
            break

    if a.json:
        print(json.dumps({"evidence_map": map_path, "checked": len(checks),
                          "failed": len(fails), "entries": em.get("entry_count", 0),
                          "checks": checks, "failures": fails}, ensure_ascii=False, indent=1))
    print("== verify_evidence == %s" % ("PASS" if not fails else "FAIL"))
    print("evidence-map: %s（%d 条结论 / %d 个指针）"
          % (map_path, em.get("entry_count", 0), len(checks)))
    print("指针核对：PASS %d / FAIL %d" % (len(checks) - len(fails), len(fails)))
    for r in fails[:10]:
        print("  [FAIL] %s %s (%s) — %s" % (r["evidence_id"], r["file"], r["locator"], r["detail"]))
    return 0 if not fails else 3


if __name__ == "__main__":
    raise SystemExit(main())
