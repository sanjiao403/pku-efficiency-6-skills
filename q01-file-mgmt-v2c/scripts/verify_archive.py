#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_archive.py — 独立复核归档（不信任 archive_repair.py 的自述，全部重算）。

用法：
    python3 scripts/verify_archive.py --out /app/output            # 人读
    python3 scripts/verify_archive.py --out /app/output --json     # 机器读
    python3 scripts/verify_archive.py --archive /some/archive --manifest .../archive_manifest.json

检查项（每条独立可判）：
  V1 归档目录存在且非空
  V2 逐文件重算 sha256 与 manifest 一致
  V3 重算 root_hash 与 manifest 一致
  V4 无缺失（manifest 有的文件都在） / 无多余（磁盘有的文件都在 manifest 里）
  V5 inventory.csv 的 archived_path 都能在磁盘找到，且 sha 与 inventory 记录一致
  V6 文件数/总字节与 manifest 自洽

退出码：0 = 全部 PASS；3 = 有 FAIL（便于 CI/人工判读）。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sys


SAMPLED_OVER = 512 << 20      # 与 archive_repair.py 的 MAX_HASH_BYTES 对齐
SAMPLED_HEAD = 8 << 20


def sha256_file(path: str) -> str | None:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def sha256_sampled(path: str) -> str | None:
    """与主流程一致的采样指纹：sha256(size + 头 8MB + 尾 8MB)。"""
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
        return h.hexdigest()
    except OSError:
        return None


def content_sha(path: str, mode: str = "auto") -> str | None:
    """按 manifest 声明的 hash_mode 复算：full / sampled / auto（默认按大小推断）。"""
    try:
        size = os.path.getsize(path)
    except OSError:
        return None
    if mode == "sampled":
        return sha256_sampled(path)
    if mode == "full":
        return sha256_file(path)
    return sha256_sampled(path) if size > SAMPLED_OVER else sha256_file(path)


def root_hash(entries) -> str:
    """root_hash = sha256( join('<rel>\\t<sha>\\n') )，entries 已按 rel 排序。"""
    s = "".join("%s\t%s\n" % (e["archived_rel_path"], e["sha256"]) for e in entries)
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def walk_archive(archive_root: str, mode_map: dict | None = None):
    mode_map = mode_map or {}
    out = []
    for root, dnames, fnames in os.walk(archive_root):
        dnames.sort()
        for fn in sorted(fnames):
            ap = os.path.join(root, fn)
            rel = os.path.relpath(ap, archive_root).replace(os.sep, "/")
            out.append({"archived_rel_path": rel,
                        "sha256": content_sha(ap, mode_map.get(rel, "auto")),
                        "size": os.path.getsize(ap)})
    out.sort(key=lambda e: e["archived_rel_path"])
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="独立复核归档完整性")
    ap.add_argument("--out", default="/app/output", help="产物目录（含 archive/ 与 manifest）")
    ap.add_argument("--archive", help="归档目录；默认 <out>/archive")
    ap.add_argument("--manifest", help="manifest 路径；默认 <out>/archive_manifest.json")
    ap.add_argument("--inventory", help="inventory.csv 路径；默认 <out>/inventory.csv")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    out_dir = os.path.abspath(args.out)
    archive_root = os.path.abspath(args.archive or os.path.join(out_dir, "archive"))
    manifest_path = os.path.abspath(args.manifest or os.path.join(out_dir, "archive_manifest.json"))
    inv_path = os.path.abspath(args.inventory or os.path.join(out_dir, "inventory.csv"))

    checks = []

    def add(cid, name, ok, detail, fails=None):
        checks.append({"id": cid, "name": name, "status": "PASS" if ok else "FAIL",
                       "detail": detail, "evidence": (fails or [])[:20]})

    ok_v1 = os.path.isdir(archive_root) and any(
        f for _, _, fs in os.walk(archive_root) for f in fs)
    add("V1", "归档目录存在且非空", ok_v1,
        "archive=%s" % archive_root if ok_v1 else "空目录或不存在：%s" % archive_root)

    manifest = None
    if os.path.isfile(manifest_path):
        try:
            manifest = json.load(open(manifest_path, "r", encoding="utf-8"))
        except Exception as e:
            add("V0", "manifest 可解析", False, "%s: %s" % (manifest_path, e))
    else:
        add("V0", "manifest 存在", False, "找不到 %s" % manifest_path)
    if manifest is None:
        res = {"verdict": "FAIL", "checks": checks}
        print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else "FAIL manifest 缺失/不可解析")
        return 3

    on_disk = walk_archive(archive_root, {e.get("archived_rel_path"): (e.get("hash_mode") or "auto")
                                          for e in manifest.get("entries", [])})
    disk = {e["archived_rel_path"]: e for e in on_disk}
    man = {e["archived_rel_path"]: e for e in manifest.get("entries", [])}

    mism = [{"path": p, "manifest": man[p]["sha256"], "disk": disk[p]["sha256"]}
            for p in sorted(set(disk) & set(man)) if disk[p]["sha256"] != man[p]["sha256"]]
    add("V2", "逐文件 sha256 与 manifest 一致", not mism,
        "%d 个文件重算完成，不一致 %d" % (len(disk), len(mism)), mism)

    missing = sorted(set(man) - set(disk))
    add("V4", "无缺失文件", not missing, "manifest 有 %d 个、磁盘 %d 个，缺失 %d"
        % (len(man), len(disk), len(missing)), [{"missing": m} for m in missing])

    extra = sorted(set(disk) - set(man))
    add("V4b", "无多余文件", not extra, "磁盘多出 %d 个（manifest 未登记）" % len(extra),
        [{"extra": e} for e in extra])

    recomputed = root_hash(on_disk)
    add("V3", "root_hash 可重算且一致", recomputed == manifest.get("root_hash"),
        "重算 %s vs manifest %s" % (recomputed[:16], str(manifest.get("root_hash"))[:16]),
        [{"recomputed": recomputed, "manifest": manifest.get("root_hash")}]
        if recomputed != manifest.get("root_hash") else [])

    self_count = manifest.get("file_count")
    self_bytes = manifest.get("total_bytes")
    ok_v6 = (self_count == len(on_disk) == len(man)
             and self_bytes == sum(e["size"] for e in on_disk))
    add("V6", "文件数/总字节自洽", ok_v6,
        "manifest 记 %s 个 / %s 字节；磁盘 %d 个 / %d 字节"
        % (self_count, self_bytes, len(on_disk), sum(e["size"] for e in on_disk)))

    inv_fail = []
    inv_rows = 0
    if os.path.isfile(inv_path):
        with open(inv_path, "r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                inv_rows += 1
                ap = (row.get("archived_path") or "").strip()
                if not ap:
                    continue
                p = os.path.join(archive_root, ap)
                if not os.path.isfile(p):
                    inv_fail.append({"path": ap, "why": "inventory 指向的归档文件不存在"})
                elif content_sha(p, (row.get("hash_mode") or "auto").strip() or "auto") != \
                        (row.get("sha256") or "").strip():
                    inv_fail.append({"path": ap, "why": "归档文件 sha 与 inventory 记录不一致"})
        add("V5", "inventory 映射可回查", not inv_fail,
            "%d 行 inventory，失败 %d" % (inv_rows, len(inv_fail)), inv_fail)
    else:
        add("V5", "inventory 存在", False, "找不到 %s" % inv_path)

    fails = [c for c in checks if c["status"] != "PASS"]
    verdict = "PASS" if not fails else "FAIL"
    res = {"verdict": verdict, "archive": archive_root,
           "file_count": len(on_disk), "total_bytes": sum(e["size"] for e in on_disk),
           "root_hash": recomputed, "checks": checks,
           "fail_count": len(fails)}
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print("== verify_archive == %s" % verdict)
        print("archive: %s  files=%d  bytes=%d" % (archive_root, len(on_disk), res["total_bytes"]))
        print("root_hash: %s" % recomputed)
        for c in checks:
            print("  [%s] %s %s — %s" % (c["status"], c["id"], c["name"], c["detail"]))
            for e in c["evidence"]:
                print("        evidence:", json.dumps(e, ensure_ascii=False)[:200])
    return 0 if not fails else 3


if __name__ == "__main__":
    sys.exit(main())
