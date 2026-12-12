# -*- coding: utf-8 -*-
"""arclib.ingest — 目录扫描、哈希、类型嗅探、角色推断（纯 stdlib，无网络）。

设计原则：
  * 任何单文件失败都不中断整体（返回带 skip_reason 的记录）；
  * 不读入整个大文件（流式 hash，正文只取前 256KB 做归一化/文本判定）；
  * 不跟随 symlink（记录为 skip，避免把库外内容算进归档）。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import zipfile
from datetime import datetime, timezone

CHUNK = 1 << 20            # 1MB 流式 hash
TEXT_PROBE = 256 << 10     # 正文最多读 256KB
MAX_HASH_BYTES = 512 << 20 # 超过 512MB 改用**采样**指纹（不再整文件读入/读完）
SAMPLED_HEAD = 8 << 20     # 采样哈希读头/尾各 8MB

# --- 稳定性上限（v0.2）：PDF / 压缩包路径必须有界，禁止把大文件读进内存 -----------
PDF_PROBE_BYTES = 2 << 20      # 只读前 2MB 数页数（流式，绝不整文件读入）
PDF_MAX_PAGES = 200            # 页数统计上限（超过只记“≥上限”，不继续扫）
CONTAINER_MAX_MEMBERS = 500    # 容器成员清单上限
CONTAINER_LIST_MAX_BYTES = 256 << 20  # 超过 256MB 的压缩包不列成员，只登记容器
RE_PDF_PAGE = re.compile(rb"/Type\s*/Page[^s]")

TEXT_EXT = {".md", ".markdown", ".txt", ".csv", ".tsv", ".json", ".jsonl", ".yaml", ".yml",
            ".ini", ".cfg", ".log", ".xml", ".html", ".htm", ".rtf", ".tex", ".bib",
            ".py", ".sh", ".sql", ".conf", ".dat", ".asc", ".tbl"}
BIN_EXT = {".pdf", ".docx", ".doc", ".pptx", ".xlsx", ".xls", ".png", ".jpg", ".jpeg",
           ".gif", ".tif", ".tiff", ".bmp", ".zip", ".gz", ".tar", ".7z", ".rar",
           ".raw", ".wiff", ".mzml", ".fcs", ".h5", ".mat", ".bin", ".exe", ".dll"}

MIME = {
    ".md": "text/markdown", ".txt": "text/plain", ".csv": "text/csv", ".tsv": "text/tab-separated-values",
    ".json": "application/json", ".jsonl": "application/x-ndjson", ".yaml": "application/yaml",
    ".yml": "application/yaml", ".xml": "application/xml", ".html": "text/html", ".htm": "text/html",
    ".pdf": "application/pdf", ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".tif": "image/tiff",
    ".tiff": "image/tiff", ".gif": "image/gif", ".zip": "application/zip", ".gz": "application/gzip",
    ".tar": "application/x-tar", ".log": "text/plain", ".py": "text/x-python", ".sh": "text/x-shellscript",
}

# 角色词表：键 = 角色，值 = 命中词（文件名或目录段的子串，小写匹配）
ROLE_WORDS = [
    ("administrative_note", ["版本说明", "变更说明", "readme", "说明", "备注", "changelog", "release", "memo", "行政"]),
    ("metadata_table", ["清单", "元数据", "inventory", "metadata", "sample_list", "samplesheet", "样品表", "台账"]),
    ("raw_data", ["raw", "原始", "读数", "测量", "导出", "export", "data", "run", "log"]),
    ("scan", ["scan", "扫描", "ocr", "pdf扫描"]),
    ("supplement", ["supp", "补充", "附录", "appendix", "si_", "supporting"]),
    ("manuscript", ["manuscript", "稿件", "正文", "paper", "draft", "投稿"]),
    ("analysis_result", ["分析", "汇总", "结果", "result", "summary", "analysis", "report", "报告"]),
    ("protocol", ["协议", "protocol", "sop", "方法", "method"]),
    ("figure", ["图", "figure", "fig", "chart", "plot"]),
    ("table", ["表", "table", "汇总表"]),
]

EXT_ROLE = {".csv": "data_table", ".tsv": "data_table", ".json": "structured_data",
            ".xlsx": "data_table", ".pdf": "document", ".docx": "document",
            ".md": "document", ".txt": "note"}


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path: str, limit: int = MAX_HASH_BYTES):
    """流式 sha256；返回 (hex, bytes_read) 或 (None, 0) 表示读失败/超限。"""
    h = hashlib.sha256()
    n = 0
    with open(path, "rb") as f:
        while True:
            b = f.read(CHUNK)
            if not b:
                break
            n += len(b)
            if n > limit:
                return None, n
            h.update(b)
    return h.hexdigest(), n


def sha256_sampled(path: str) -> str:
    """超大文件的**采样**指纹：sha256(size + 头 8MB + 尾 8MB)。

    只是一种可重复的快速筛查指纹：**不声称**与全文件字节相同，调用方必须把
    `hash_mode="sampled"` 一起写进清单/证据，避免把它当成"完全一致"。
    """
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


def digest(path: str, mode: str = "auto"):
    """按需返回 (hex|None, hash_mode, error)。

    mode:
      "full"    -> 全文件 sha256（超大文件也会读完，慎用）
      "sampled" -> 采样指纹
      "auto"    -> size > MAX_HASH_BYTES 用 sampled，否则 full
    """
    try:
        size = os.path.getsize(path)
    except OSError as e:
        return None, mode if mode != "auto" else "full", str(e)
    use = mode
    if mode == "auto":
        use = "sampled" if size > MAX_HASH_BYTES else "full"
    if use == "sampled":
        try:
            return sha256_sampled(path), "sampled", None
        except OSError as e:
            return None, "sampled", str(e)
    try:
        d, _n = sha256_file(path, limit=1 << 62)
        return d, "full", None
    except OSError as e:
        return None, "full", str(e)


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _decode_text(raw: bytes):
    """尽力把字节解成文本；返回 (text|None, encoding|None)。"""
    for enc in ("utf-8-sig", "utf-8", "gb18030", "big5", "latin-1"):
        try:
            t = raw.decode(enc)
        except UnicodeDecodeError:
            continue
        if t.count("\x00") > max(4, len(t) // 100):
            return None, None
        return t, enc
    return None, None


def probe_pdf(path: str) -> dict:
    """有界探测 PDF：只读前 PDF_PROBE_BYTES 字节数 `/Type /Page`，最多计 PDF_MAX_PAGES 页。

    返回 {pdf_pages, pdf_pages_truncated, pdf_probe_bytes}。压缩对象流（ObjStm）里数不到页时
    返回 None，由调用方写 uncertainty，不假装读出内容。
    """
    info = {"pdf_pages": None, "pdf_pages_truncated": False, "pdf_probe_bytes": 0}
    try:
        with open(path, "rb") as f:
            data = f.read(PDF_PROBE_BYTES)
            more = bool(f.read(1))
    except OSError:
        return info
    info["pdf_probe_bytes"] = len(data)
    n = len(RE_PDF_PAGE.findall(data))
    if n == 0:
        return info
    if n >= PDF_MAX_PAGES:
        info["pdf_pages"] = PDF_MAX_PAGES
        info["pdf_pages_truncated"] = True
    else:
        info["pdf_pages"] = n
    if more:
        info["pdf_pages_truncated"] = True   # 只探测了前 2MB，页数可能更多
    return info


def sniff_magic(path: str, ext: str) -> dict:
    """前 8 字节魔数嗅探；返回 {magic, container, members}；PDF/容器路径全部有界。"""
    info = {"magic": None, "container": None, "container_members": [],
            "container_members_truncated": False, "container_limit_hit": None,
            "pdf_pages": None, "pdf_pages_truncated": False, "pdf_probe_bytes": 0}
    try:
        with open(path, "rb") as f:
            head = f.read(8)
    except OSError:
        return info
    if head.startswith(b"%PDF"):
        info["magic"] = "pdf"
        info.update(probe_pdf(path))
    elif head.startswith(b"PK\x03\x04"):
        info["magic"] = "zip"
        info["container"] = "zip"
    elif head.startswith(b"\x1f\x8b"):
        info["magic"] = "gzip"
        info["container"] = "gzip"
    elif head.startswith(b"\x89PNG"):
        info["magic"] = "png"
    elif head.startswith(b"\xff\xd8\xff"):
        info["magic"] = "jpeg"
    elif head.startswith(b"{\\rtf"):
        info["magic"] = "rtf"
    elif head.startswith(b"\xd0\xcf\x11\xe0"):
        info["magic"] = "ole2"
    if info["container"] == "zip":
        try:
            if os.path.getsize(path) > CONTAINER_LIST_MAX_BYTES:
                info["container_limit_hit"] = "size>%d" % CONTAINER_LIST_MAX_BYTES
                info["container_members"] = []
            else:
                with zipfile.ZipFile(path) as z:
                    names = [n for n in z.namelist() if not n.endswith("/")]
                info["container_members"] = names[:CONTAINER_MAX_MEMBERS]
                if len(names) > CONTAINER_MAX_MEMBERS:
                    info["container_members_truncated"] = True
        except Exception:
            info["container"] = "zip-unreadable"
    # docx/xlsx 也是 zip，但语义上不是「压缩包」——按扩展名纠正
    if info["container"] == "zip" and ext in (".docx", ".xlsx", ".pptx"):
        info["container"] = "ooxml"
    return info


def guess_mime(ext: str, magic: str | None) -> str:
    if magic == "pdf":
        return "application/pdf"
    if magic == "png":
        return "image/png"
    if magic == "jpeg":
        return "image/jpeg"
    if ext in MIME:
        return MIME[ext]
    if magic in ("zip", "ooxml"):
        return "application/zip"
    return "application/octet-stream"


def infer_role(rel: str, ext: str, text_head: str) -> tuple[str, str]:
    """角色推断：先看文件名，再看目录段，最后看扩展名/正文；证据可指回命中子串。

    优先级：文件名命中 > 目录命中；同级取更长（更具体）的关键词。
    """
    low = rel.lower()
    segs = [x for x in low.replace("\\", "/").split("/") if x]
    fname = segs[-1] if segs else low
    dname = "/".join(segs[:-1])
    for scope, hay, ev in (("filename", fname, "filename-pattern"), ("dirname", dname, "dirname-pattern")):
        best = None
        for role, words in ROLE_WORDS:
            for w in words:
                if w in hay:
                    if best is None or len(w) > len(best[0]):
                        best = (w, role)
        if best:
            return best[1], "%s:%s -> %s (%s)" % (ev, best[0], best[1], scope)
    if ext in EXT_ROLE:
        return EXT_ROLE[ext], "extension:%s -> %s" % (ext or "(none)", EXT_ROLE[ext])
    if text_head:
        head = text_head[:400].lower()
        for kw, role in ((u"摘要", "document"), ("abstract", "document"), ("# ", "document")):
            if kw in head:
                return role, "content-head:%r -> %s" % (kw, role)
    return "unclassified", "unknown"


def read_text_head(path: str) -> tuple[str | None, str | None, bool]:
    """读前 TEXT_PROBE 字节并解码。返回 (text|None, encoding, truncated)。"""
    try:
        with open(path, "rb") as f:
            raw = f.read(TEXT_PROBE)
            truncated = bool(f.read(1))
    except OSError:
        return None, None, False
    t, enc = _decode_text(raw)
    return t, enc, truncated


def scan(input_root: str) -> dict:
    """扫描 input_root，返回 {files:[rec], dirs:[rec], errors:[rec], symlinks:[rec]}。"""
    files, dirs, errors, symlinks = [], [], [], []
    if not os.path.isdir(input_root):
        errors.append({"path": input_root, "error": "input_missing", "detail": "输入目录不存在或不可读"})
        return {"files": files, "dirs": dirs, "errors": errors, "symlinks": symlinks}

    walk_errors = []

    def onerror(e):
        code = "dir_permission_denied" if isinstance(e, PermissionError) else "walk_error"
        walk_errors.append({"path": getattr(e, "filename", ""), "error": code, "detail": str(e)})

    for root, dnames, fnames in os.walk(input_root, onerror=onerror, followlinks=False):
        dnames.sort()
        fnames.sort()
        rel_dir = os.path.relpath(root, input_root)
        rel_dir = "" if rel_dir == "." else rel_dir.replace(os.sep, "/")
        # 目录权限（可列/不可列/可写）
        try:
            st = os.stat(root)
            mode = oct(st.st_mode & 0o777)
            readable = os.access(root, os.R_OK | os.X_OK)
            writable = os.access(root, os.W_OK)
        except OSError as e:
            mode, readable, writable = "unknown", False, False
            errors.append({"path": rel_dir or ".", "error": "stat_failed", "detail": str(e)})
        dirs.append({"rel_path": rel_dir or ".", "mode": mode, "readable": readable, "writable": writable})

        # 不可读目录：列表阶段已由 os.walk onerror 捕获；这里显式标记
        if not readable:
            errors.append({"path": rel_dir or ".", "error": "dir_permission_denied",
                           "detail": "目录不可列出/不可进入（os.access R|X 为假），其下文件未纳入清单"})
        # 子目录权限也提前探测（os.walk 对不可进入的子目录只会 onerror、不会 yield）
        for dn in dnames:
            sub = os.path.join(root, dn)
            if os.path.islink(sub):
                continue
            sub_rel = (rel_dir + "/" + dn) if rel_dir else dn
            try:
                st = os.stat(sub)
                r_ok = os.access(sub, os.R_OK | os.X_OK)
            except OSError:
                st, r_ok = None, False
            sub_rec = {"rel_path": sub_rel, "mode": oct(st.st_mode & 0o777) if st else "unknown",
                       "readable": bool(r_ok), "writable": os.access(sub, os.W_OK) if st else False}
            dirs.append(sub_rec)
            if not r_ok:
                errors.append({"path": sub_rel, "error": "dir_permission_denied",
                               "detail": "目录不可列出/不可进入，其下文件未纳入清单"})

        for fn in fnames:
            abspath = os.path.join(root, fn)
            rel = (rel_dir + "/" + fn) if rel_dir else fn
            if os.path.islink(abspath):
                symlinks.append({"rel_path": rel, "target": os.readlink(abspath),
                                 "reason": "symlink_not_followed"})
                continue
            rec = one_file(input_root, abspath, rel)
            files.append(rec)

    # chmod 000 目录在大多数实现里 os.walk 会 onerror，把根因补成同一条
    for e in walk_errors:
        rel = os.path.relpath(e["path"], input_root).replace(os.sep, "/") if e.get("path") else "."
        e["path"] = rel
        if not any(x["path"] == rel and x["error"] == e["error"] for x in errors):
            errors.append(e)
        if not any(d["rel_path"] == rel for d in dirs):
            dirs.append({"rel_path": rel, "mode": "unknown", "readable": False, "writable": False})
    # 目录唯一化（保留最保守的权限结论）
    uniq = {}
    for d in dirs:
        k = d["rel_path"]
        if k in uniq:
            uniq[k]["readable"] = uniq[k]["readable"] and d["readable"]
        else:
            uniq[k] = d
    dirs = [uniq[k] for k in sorted(uniq)]
    # 错误去重
    seen = set()
    errs = []
    for e in errors:
        k = (e.get("path"), e.get("error"))
        if k not in seen:
            seen.add(k)
            errs.append(e)
    return {"files": files, "dirs": dirs, "errors": errs, "symlinks": symlinks}


def one_file(input_root: str, abspath: str, rel: str) -> dict:
    name = os.path.basename(abspath)
    stem, ext = os.path.splitext(name)
    ext = ext.lower()
    rec = {
        "original_path": rel,
        "abs": abspath,
        "name": name,
        "stem": stem,
        "ext": ext,
        "size": 0,
        "mtime": 0.0,
        "mtime_iso": None,
        "mode": None,
        "readable": True,
        "sha256": None,
        "hash_mode": "full",
        "kind": "unknown",
        "encoding": None,
        "text": None,
        "mime_guess": guess_mime(ext, None),
        "role": "unclassified",
        "role_evidence": "unknown",
        "skip": None,
        "notes": [],
    }
    try:
        st = os.stat(abspath)
    except OSError as e:
        rec["readable"] = False
        rec["skip"] = "stat_failed"
        rec["notes"].append(str(e))
        return rec
    rec["size"] = st.st_size
    rec["mtime"] = st.st_mtime
    rec["mtime_iso"] = _iso(st.st_mtime)
    rec["mode"] = oct(st.st_mode & 0o777)
    if not os.access(abspath, os.R_OK):
        rec["readable"] = False
        rec["skip"] = "permission_denied"
        return rec

    magic_info = sniff_magic(abspath, ext)
    rec["magic"] = magic_info["magic"]
    rec["container"] = magic_info["container"]
    rec["container_members"] = magic_info["container_members"]
    rec["container_members_truncated"] = magic_info.get("container_members_truncated", False)
    rec["container_limit_hit"] = magic_info.get("container_limit_hit")
    rec["pdf_pages"] = magic_info.get("pdf_pages")
    rec["pdf_pages_truncated"] = magic_info.get("pdf_pages_truncated", False)
    rec["pdf_probe_bytes"] = magic_info.get("pdf_probe_bytes", 0)
    rec["mime_guess"] = guess_mime(ext, magic_info["magic"])

    if rec["size"] == 0:
        rec["kind"] = "empty"
        rec["sha256"] = sha256_bytes(b"")
        rec["hash_mode"] = "full"
        rec["skip"] = "empty_file"
        rec["role"], rec["role_evidence"] = infer_role(rel, ext, "")
        return rec

    try:
        if rec["size"] > MAX_HASH_BYTES:
            # 超大文件：采样指纹（可重复、有界读取），并明确标注 hash_mode
            rec["sha256"] = sha256_sampled(abspath)
            rec["hash_mode"] = "sampled"
            rec["notes"].append("size=%d > MAX_HASH_BYTES=%d，使用采样哈希 "
                                "sha256(size+head8MB+tail8MB)；不声称与全文件字节相同"
                                % (rec["size"], MAX_HASH_BYTES))
        else:
            digest, nread = sha256_file(abspath)
            if digest is None:
                rec["skip"] = "file_too_large_for_hash"
                rec["notes"].append("size=%d > MAX_HASH_BYTES=%d" % (nread, MAX_HASH_BYTES))
                return rec
            rec["sha256"] = digest
            rec["hash_mode"] = "full"
    except OSError as e:
        rec["readable"] = False
        rec["skip"] = "read_failed"
        rec["notes"].append(str(e))
        return rec

    text, enc, truncated = read_text_head(abspath)
    rec["encoding"] = enc
    rec["text_truncated"] = truncated
    is_binary_ext = ext in BIN_EXT
    if text is not None and not is_binary_ext and "\x00" not in text[:4096]:
        rec["kind"] = "text"
        rec["text"] = text
    else:
        rec["kind"] = "binary"
    rec["role"], rec["role_evidence"] = infer_role(rel, ext, text or "")
    return rec


def file_id(rel: str, sha: str | None) -> str:
    """稳定 file_id：F + 相对路径 hash 前 8 位（与顺序无关）。"""
    h = hashlib.sha256((rel or "").encode("utf-8")).hexdigest()[:8]
    return "F" + h


def dump_json(path: str, obj) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, sort_keys=False)
        f.write("\n")


def load_json(path: str):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def write_text(path: str, s: str) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(s)


__all__ = ["scan", "one_file", "sha256_file", "sha256_bytes", "infer_role", "read_text_head",
           "sniff_magic", "guess_mime", "file_id", "dump_json", "load_json", "write_text", "_iso"]
