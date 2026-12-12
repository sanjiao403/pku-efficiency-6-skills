# -*- coding: utf-8 -*-
"""摄入：扫描知识库目录，抽文本，切块并给出可复核的 locator。

每个文件产出 FileRec（dict）：
  path/rel/name/ext/size/mtime/sha256/readable/unreadable_reason/extractor
  text/full_text_sha256/title/blocks/version_note
blocks 里每块都有：page/paragraph/line_start/line_end/char_start/char_end/text/heading
char_start..char_end 是**抽取全文的绝对偏移**，是回链的唯一真源。
"""
from __future__ import annotations

import os
import re
import time
import zipfile

from . import ocr
from . import pdf
from .text import find_version_note, norm_ws, sha256_bytes


def _sha16(s: str) -> str:
    """OCR 文本的稳定锚点（16 位 hex），用于跨运行核对"识别出的文本是不是同一份"。"""
    import hashlib
    return hashlib.sha256((s or "").encode("utf-8", "replace")).hexdigest()[:16]

TEXT_EXT = {".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".jsonl", ".yaml", ".yml",
            ".log", ".tex", ".bib", ".py", ".html", ".htm", ".rst", ".ini", ".cfg", ".xml"}
PDF_EXT = {".pdf"}
DOCX_EXT = {".docx"}
SKIP_NAMES = {".DS_Store", "Thumbs.db"}
MAX_TEXT = 4 * 1024 * 1024          # 单文件抽文本上限（字符）
MAX_BLOCK = 1600                    # 单块最大字符，超过再切
MAX_FILE_BYTES = 8 * 1024 * 1024    # 单文件读取上限（lite 硬门，超过标 too_large）
OCR_MIN_CHARS_PER_PAGE = 50         # 文本层低于该密度（字符/页）才尝试 OCR
OCR_BUDGET_DEFAULT = 6.0            # v0.3s：单个 PDF 的 OCR 硬预算（秒），与整轮 deadline 解耦
OCR_MAX_FILES_DEFAULT = 3           # v0.3s：整轮最多对几个 PDF 尝试 OCR（上界可控）
OCR_MAX_PAGES = 10                  # v0.3s：单次 OCR 最多读几页
OCR_PER_PAGE_TIMEOUT = 5.0          # v0.3s：单页栅格化/识别的超时上限（秒）


class OcrGate:
    """OCR 闸门：把"这个 PDF 还能不能 OCR"集中到一处，便于统计与审计。

    v3 的 OCR 挂在整轮 deadline（默认 5s）上，默认参数下等于永不执行；
    v0.3s 给 OCR 自己的硬预算，同时用"最多 N 个文件"封住总时长上界。
    """

    def __init__(self, budget_seconds: float = OCR_BUDGET_DEFAULT,
                 max_files: int = OCR_MAX_FILES_DEFAULT,
                 max_pages: int = OCR_MAX_PAGES,
                 per_page_timeout: float = OCR_PER_PAGE_TIMEOUT):
        self.budget_seconds = float(budget_seconds or 0.0)
        self.max_files = int(max_files or 0)
        self.max_pages = int(max_pages or 0)
        self.per_page_timeout = float(per_page_timeout)
        self.attempted = 0
        self.succeeded = 0
        self.unavailable = 0
        self.no_text = 0
        self.budget_exhausted = 0
        self.credited_seconds = 0.0

    @property
    def enabled(self) -> bool:
        return self.budget_seconds > 0 and self.max_files > 0

    def can_attempt(self) -> tuple[bool, str]:
        if self.budget_seconds <= 0:
            return False, "ocr_disabled_by_budget_zero"
        if self.max_files <= 0:
            return False, "ocr_disabled_by_max_files_zero"
        if self.attempted >= self.max_files:
            return False, "ocr_file_budget_exhausted"
        return True, ""

    def summary(self) -> dict:
        return {
            "enabled": self.enabled,
            "budget_seconds_per_pdf": self.budget_seconds,
            "max_pages_per_pdf": self.max_pages,
            "per_page_timeout": self.per_page_timeout,
            "max_files": self.max_files,
            "attempted": self.attempted,
            "succeeded": self.succeeded,
            "unavailable": self.unavailable,
            "no_text": self.no_text,
            "file_budget_exhausted": self.budget_exhausted,
            "worst_case_extra_seconds": round(self.budget_seconds * self.max_files, 3),
            "deadline_credit_note": "OCR 耗时通过 Deadline.credit() 加回整轮交互预算，"
                                    "因此不会把后续问答挤成 skipped_deadline",
        }


def scan(input_dir: str, skip_paths: set[str] | None = None,
         deadline=None, ocr_gate: "OcrGate | None" = None) -> tuple[list[dict], list[dict], list[dict]]:
    """扫描知识库。skip_paths 里的文件（case.json / task.md / 问题清单）**不是证据**，不建索引：
    否则问题文本会与自己匹配，出现"用问题回答问题"的假答案。"""
    recs: list[dict] = []
    walk_errors: list[dict] = []
    excluded: list[dict] = []
    skip = {os.path.realpath(p) for p in (skip_paths or set())}
    gate = ocr_gate if ocr_gate is not None else OcrGate(0.0, 0)
    if not os.path.isdir(input_dir):
        return recs, [{"path": input_dir, "reason": "input_dir_missing"}], excluded
    for root, dirs, files in os.walk(input_dir):
        dirs.sort()
        # 无权限目录：os.walk 默认静默跳过，这里显式探测
        for d in list(dirs):
            p = os.path.join(root, d)
            if not os.access(p, os.R_OK | os.X_OK):
                walk_errors.append({"path": os.path.relpath(p, input_dir), "reason": "dir_permission_denied"})
        for fn in sorted(files):
            if fn in SKIP_NAMES:
                continue
            p = os.path.join(root, fn)
            if os.path.realpath(p) in skip:
                excluded.append({"rel": os.path.relpath(p, input_dir).replace(os.sep, "/"),
                                 "reason": "question_or_task_file_not_evidence"})
                continue
            if deadline is not None and deadline.expired():
                recs.append(_skip_rec(p, input_dir, "skipped_deadline"))
                continue
            recs.append(_one_file(p, input_dir, deadline, gate))
    return recs, walk_errors, excluded


def _skip_rec(path: str, input_dir: str, reason: str) -> dict:
    """未处理文件的占位记录：不假装读过，保留清单位置。"""
    rel = os.path.relpath(path, input_dir).replace(os.sep, "/")
    name = os.path.basename(path)
    stem, ext = os.path.splitext(name)
    rec = {"path": path, "rel": rel, "name": name, "stem": stem, "ext": ext.lower(),
           "size": None, "mtime": None, "sha256": None, "readable": False,
           "unreadable_reason": None, "skipped": reason, "extractor": None,
           "text": "", "title": None, "blocks": [],
           "version_note": {"version": None, "supersedes": None, "evidence": None},
           "truncated": False, "pages": 0, "pdf_truncated": False,
           "pages_read": None, "pages_total": None}
    try:
        st = os.stat(path)
        rec["size"], rec["mtime"] = st.st_size, st.st_mtime
    except OSError:
        pass
    return rec


def _one_file(path: str, input_dir: str, deadline=None, ocr_gate: "OcrGate | None" = None) -> dict:
    rel = os.path.relpath(path, input_dir).replace(os.sep, "/")
    name = os.path.basename(path)
    stem, ext = os.path.splitext(name)
    ext = ext.lower()
    gate = ocr_gate if ocr_gate is not None else OcrGate(0.0, 0)
    rec: dict = {
        "path": path, "rel": rel, "name": name, "stem": stem, "ext": ext,
        "size": None, "mtime": None, "sha256": None,
        "readable": False, "unreadable_reason": None, "extractor": None,
        "text": "", "title": None, "blocks": [], "version_note": {"version": None, "supersedes": None, "evidence": None},
        "truncated": False, "pages": 0, "skipped": None,
        "pdf_truncated": False, "pages_read": None, "pages_total": None, "ocr": None,
    }
    try:
        st = os.stat(path)
        rec["size"] = st.st_size
        rec["mtime"] = st.st_mtime
    except OSError as e:
        rec["unreadable_reason"] = "stat_failed:%s" % e.__class__.__name__
        return rec

    if (rec["size"] or 0) > MAX_FILE_BYTES:
        rec["skipped"] = "too_large"
        rec["unreadable_reason"] = "too_large_over_8MB"
        return rec
    try:
        with open(path, "rb") as fh:
            data = fh.read(MAX_FILE_BYTES + 1)
    except PermissionError:
        rec["unreadable_reason"] = "permission_denied"
        return rec
    except OSError as e:
        rec["unreadable_reason"] = "read_failed:%s" % e.__class__.__name__
        return rec

    rec["sha256"] = sha256_bytes(data)

    if st_size_zero(rec):
        rec["unreadable_reason"] = "empty_file"
        rec["readable"] = True          # 可读但无内容：可读、无文本
        rec["text"] = ""
        return rec

    text = None
    if ext in TEXT_EXT:
        text, why = _decode_text(data)
        rec["extractor"] = "plain-text"
        if text is None:
            rec["unreadable_reason"] = why or "decode_failed"
            return rec
    elif ext in PDF_EXT:
        # 三级降级：pdftotext -layout → pypdf → 内置极简提取器；文本层过薄再走 OCR 兜底
        got = pdf.extract_with_pdftotext(path, deadline)
        used = "pdftotext-layout"
        if got is None:
            got = pdf.extract_with_pypdf(data, deadline)
            used = "pypdf"
        if got is None:
            got = pdf.extract(data, deadline)
            used = "builtin-pdf"
        text = got["text"] if got else ""
        pages = got["pages"] if got else []
        pages_read = (got.get("pages_read") if got else 0) or len(pages)
        cpp = (len(text.strip()) / pages_read) if pages_read else 0.0
        thin = (not got) or pages_read == 0 or cpp < OCR_MIN_CHARS_PER_PAGE
        rec["pages"] = pages_read
        rec["pages_read"] = pages_read if got else None
        rec["pages_total"] = got.get("total_pages") if got else None
        rec["pdf_truncated"] = bool(got.get("truncated")) if got else False
        if thin:
            # v0.3s：OCR 需要过闸门（自己的硬预算 + 文件数上限），并用**自己的秒表**，
            # 不再挂在整轮 deadline 上（否则默认 5s 下永不执行，等于白背风险）。
            allowed, gate_reason = gate.can_attempt()
            ores = None
            if allowed:
                gate.attempted += 1
                _ocr_t0 = time.monotonic()
                ores = ocr.ocr_pdf(path, rec.get("sha256"), deadline,
                                   budget_seconds=gate.budget_seconds,
                                   per_page_timeout=gate.per_page_timeout,
                                   max_pages=gate.max_pages)
                # OCR 有自己的硬预算；把它花掉的时间**加回**整轮 deadline，
                # 否则会出现"OCR 跑完 → 交互预算已耗尽 → 所有问题 skipped_deadline"的崩坏。
                if deadline is not None and hasattr(deadline, "credit"):
                    deadline.credit(time.monotonic() - _ocr_t0)
            if ores:
                gate.succeeded += 1
                text, pages = ocr.pack_pages(ores["page_texts"])
                rec["extractor"] = "ocr"
                rec["ocr"] = {
                    "engine": ores.get("engine"), "langs": ores.get("langs"),
                    "pages_ocr": ores.get("pages_ocr"), "confidence": ores.get("confidence"),
                    "confidence_level": ores.get("confidence_level"),
                    "truncated": bool(ores.get("truncated")),
                    "text_layer_chars_per_page": round(cpp, 1),
                    "ocr_derived": True,
                    "budget_seconds": ores.get("budget_seconds"),
                    # 幂等性：不要把「耗时秒数」与「cache hit/miss」这类随运行变化的量写进产物
                    # （本机实测它们会让两次运行的 index.json/result.json 逐字节不同）。
                    # 改为写**稳定**的审计锚点：分桶耗时 + OCR 文本自身的 sha256。
                    "budget_spent_bucket": ores.get("budget_spent_bucket"),
                    "budget_exhausted": ores.get("budget_exhausted"),
                    "ocr_text_sha256": _sha16(text),
                }
                rec["pages"] = ores.get("pages_ocr") or len(pages)
                rec["pages_read"] = rec["pages"]
                rec["pdf_truncated"] = bool(ores.get("truncated"))
                _attach_pdf_pages(rec, text, pages)
                rec["readable"] = True
                _finish_text(rec, text)
                return rec
            st = ocr.status()
            if not allowed:
                gate.budget_exhausted += 1
                why = gate_reason
            elif not st["available"]:
                gate.unavailable += 1
                why = st["reason"] or "ocr_failed"
            else:
                gate.no_text += 1
                why = "ocr_no_text_or_failed"
            rec["ocr"] = {"ocr_unavailable": True,
                          "reason": why,
                          # 只记工具**文件名**，不记 which() 返回的本机绝对路径
                          "tools": {k: (os.path.basename(v) if v else None)
                                    for k, v in (st.get("tools") or {}).items()},
                          "budget_seconds": gate.budget_seconds,
                          "attempted": gate.attempted,
                          "text_layer_chars_per_page": round(cpp, 1),
                          "ocr_derived": False}
            if not got:
                rec["unreadable_reason"] = "pdf_no_text_layer_or_unsupported"
                rec["extractor"] = "pdf:pdftotext|pypdf|builtin(all_failed)+%s" % why
                return rec
            rec["extractor"] = used + "+%s" % why
        else:
            rec["extractor"] = used
        _attach_pdf_pages(rec, text, pages)
        rec["readable"] = True
        _finish_text(rec, text)
        return rec
    elif ext in DOCX_EXT:
        got = _docx_text(data)
        if got is None:
            rec["unreadable_reason"] = "docx_parse_failed"
            return rec
        text = got
        rec["extractor"] = "docx-xml"
    else:
        rec["unreadable_reason"] = "unsupported_type"
        return rec

    rec["readable"] = True
    _finish_text(rec, text)
    return rec


def st_size_zero(rec: dict) -> bool:
    return rec.get("size") == 0


def _decode_text(data: bytes) -> tuple[str | None, str | None]:
    if b"\x00" in data[:4096]:
        # 允许 UTF-16 BOM
        if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
            try:
                return data.decode("utf-16"), None
            except UnicodeDecodeError:
                pass
        nul = data.count(b"\x00")
        if nul > max(8, len(data) // 50):
            return None, "binary_like"
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return data.decode(enc), None
        except UnicodeDecodeError:
            continue
    return None, "decode_failed"


def _docx_text(data: bytes) -> str | None:
    try:
        with zipfile.ZipFile(__import__("io").BytesIO(data)) as z:
            names = [n for n in z.namelist() if n.startswith("word/") and n.endswith(".xml")]
            if "word/document.xml" in names:
                names = ["word/document.xml"] + [n for n in names if n != "word/document.xml"]
            parts = []
            for n in names:
                xml = z.read(n).decode("utf-8", "replace")
                xml = re.sub(r"</w:p>", "\n\n", xml)
                xml = re.sub(r"<w:tab[^>]*/>", "\t", xml)
                xml = re.sub(r"<[^>]+>", "", xml)
                parts.append(xml)
            return "\n".join(parts)
    except Exception:
        return None


def _attach_pdf_pages(rec: dict, text: str, pages: list[dict]) -> None:
    for pg in pages:
        rec["blocks"].extend(_blocks_from_span(text, pg["char_start"], pg["char_end"], page=pg["page"]))


def _finish_text(rec: dict, text: str) -> None:
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT]
        rec["truncated"] = True
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    rec["text"] = text
    rec["title"] = _guess_title(text, rec["stem"])
    if not rec["blocks"]:
        rec["blocks"] = _blocks_from_span(text, 0, len(text), page=None)
    rec["version_note"] = find_version_note(text)


def _guess_title(text: str, stem: str) -> str:
    for line in (text or "").splitlines()[:30]:
        s = line.strip()
        if not s:
            continue
        if s.startswith("#"):
            return norm_ws(s.lstrip("#"))[:200]
        if len(s) <= 120 and not s.endswith(("。", "，", ",", ";")):
            return norm_ws(s)[:200]
    return stem


def _blocks_from_span(text: str, start: int, end: int, page: int | None) -> list[dict]:
    """把 [start,end) 切块：空行分段 → 超长按行 → 再超长按句。"""
    blocks: list[dict] = []
    para_no = 0
    for (a, b) in _paragraph_spans(text, start, end):
        raw = text[a:b]
        if not norm_ws(raw):
            continue
        for (c, d) in _split_long(text, a, b):
            chunk = text[c:d]
            if not norm_ws(chunk):
                continue
            para_no += 1
            heading = bool(re.match(r"^\s*#{1,6}\s", chunk)) or bool(
                re.match(r"^\s*(?:第[一二三四五六七八九十\d]+[章节]|\d+(?:\.\d+)*[\.、]\s)", chunk))
            blocks.append({
                "page": page,
                "paragraph": para_no,
                "line_start": text.count("\n", 0, c) + 1,
                "line_end": text.count("\n", 0, d) + 1,
                "char_start": c,
                "char_end": d,
                "text": chunk,
                "heading": heading,
            })
    return blocks


def _paragraph_spans(text: str, start: int, end: int) -> list[tuple[int, int]]:
    """空行分段（允许空行里夹空格/制表符）。"""
    spans: list[tuple[int, int]] = []
    seg = start
    i = start
    n = end
    while i < n:
        if text[i] == "\n":
            j = i + 1
            while j < n and text[j] in " \t\u3000":
                j += 1
            if j < n and text[j] == "\n":
                spans.append((seg, i))
                while j < n and text[j] in " \t\n\u3000":
                    j += 1
                seg = j
                i = j
                continue
            i = j
            continue
        i += 1
    if seg < n:
        spans.append((seg, n))
    return [(a, b) for (a, b) in spans if norm_ws(text[a:b])]


def _split_long(text: str, a: int, b: int) -> list[tuple[int, int]]:
    """超长段落按句子边界再切，保证单块 ≤ MAX_BLOCK（除非单句本身超长）。"""
    if b - a <= MAX_BLOCK:
        return [(a, b)]
    from .text import split_sentences
    out: list[tuple[int, int]] = []
    cur = a
    for (x, y) in split_sentences(text, a, b):
        if y - cur > MAX_BLOCK and cur < x:
            out.append((cur, x))
            cur = x
    if cur < b:
        out.append((cur, b))
    return [(x, y) for (x, y) in out if norm_ws(text[x:y])]
