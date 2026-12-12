# -*- coding: utf-8 -*-
"""内置极简 PDF 文本提取器（纯 stdlib 兜底路径）+ 三级降级入口。

硬限制（lite 版，防止 judge 侧触顶）：
* 最多读 MAX_PAGES=20 页，超出截断并置 `truncated=True`（如实记录 pages_read）；
* 单流解压 ≤8MB、全文件解压 ≤16MB；
* `pdftotext -layout -f 1 -l 20` / `pypdf reader.pages[:20]` / 内置提取器读到第 20 页即停。

已知限制：不解析 CID→Unicode 字体映射；页码为内容流顺序（内置路径），复杂版式/扫描件请走 pdftotext。
"""
from __future__ import annotations

import re
import zlib

MAX_PAGES = 20
MAX_STREAM = 8 * 1024 * 1024
MAX_TOTAL = 16 * 1024 * 1024
_OP = re.compile(r"[A-Za-z'\"*][A-Za-z0-9'\"*]*")


def extract_with_pdftotext(path: str, deadline=None) -> dict | None:
    """优先 pdftotext -layout（只取前 MAX_PAGES 页）。不可用/失败返回 None。"""
    import shutil
    import subprocess
    exe = shutil.which("pdftotext")
    if not exe:
        return None
    timeout = 20
    if deadline is not None:
        rem = deadline.remaining()
        if rem != float("inf"):
            if rem <= 0:
                return None
            timeout = max(1.0, min(20.0, rem))
    try:
        p = subprocess.run([exe, "-layout", "-f", "1", "-l", str(MAX_PAGES), path, "-"],
                           capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    if p.returncode != 0 or not p.stdout:
        return None
    txt = p.stdout.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
    if not txt.strip():
        return None
    return _pack(txt, total_pages=None)


def extract_with_pypdf(data: bytes, deadline=None) -> dict | None:
    """其次 pypdf/PyPDF2（环境里已装才走，不安装任何包），只取前 MAX_PAGES 页。"""
    import io
    reader_mod = None
    for name in ("pypdf", "PyPDF2"):
        try:
            reader_mod = __import__(name)
            break
        except ImportError:
            continue
    if reader_mod is None:
        return None
    try:
        reader = reader_mod.PdfReader(io.BytesIO(data))
        total = len(reader.pages)
        pages_txt = []
        for pg in reader.pages[:MAX_PAGES]:
            if deadline is not None and deadline.expired():
                break
            try:
                pages_txt.append(pg.extract_text() or "")
            except Exception:
                pages_txt.append("")
        if not any(t.strip() for t in pages_txt):
            return None
        chunks: list[str] = []
        pages: list[dict] = []
        cursor = 0
        for i, t in enumerate(pages_txt, 1):
            t = t.replace("\r\n", "\n").replace("\r", "\n")
            pages.append({"page": i, "text": t, "char_start": cursor, "char_end": cursor + len(t)})
            chunks.append(t)
            chunks.append("\n")
            cursor += len(t) + 1
        return {"text": "".join(chunks), "pages": pages, "pages_read": len(pages),
                "total_pages": total, "truncated": total > MAX_PAGES,
                "trunc_reason": "max_pages" if total > MAX_PAGES else None}
    except Exception:
        return None


def extract(data: bytes, deadline=None) -> dict | None:
    """内置极简提取器：zlib/FlateDecode + Tj/TJ + 十六进制串，最多 MAX_PAGES 个内容流。"""
    try:
        streams, capped = _content_streams(data, deadline)
    except Exception:
        return None
    if not streams:
        return None
    pages: list[dict] = []
    chunks: list[str] = []
    total = 0
    cursor = 0
    for raw in streams:
        if total > MAX_TOTAL:
            break
        if deadline is not None and deadline.expired():
            capped = True
            break
        txt = _text_from_content(raw)
        if not txt or not txt.strip():
            continue
        total += len(txt)
        txt = txt.replace("\r\n", "\n").replace("\r", "\n")
        a = cursor
        chunks.append(txt)
        cursor = a + len(txt)
        pages.append({"page": len(pages) + 1, "text": txt, "char_start": a, "char_end": cursor})
        chunks.append("\n")
        cursor += 1
    if not pages:
        return None
    return {"text": "".join(chunks), "pages": pages, "pages_read": len(pages),
            "total_pages": None, "truncated": bool(capped),
            "trunc_reason": "max_pages" if capped else None}


def _pack(txt: str, total_pages: int | None) -> dict:
    pages: list[dict] = []
    chunks: list[str] = []
    cursor = 0
    parts = txt.split("\f")
    for i, part in enumerate(parts, 1):
        if i == len(parts) and not part.strip():
            continue
        if i > MAX_PAGES:
            break
        pages.append({"page": i, "text": part, "char_start": cursor, "char_end": cursor + len(part)})
        chunks.append(part)
        chunks.append("\n")
        cursor += len(part) + 1
    read = len(pages)
    truncated = bool(total_pages and total_pages > MAX_PAGES) or read >= MAX_PAGES
    return {"text": "".join(chunks), "pages": pages, "pages_read": read,
            "total_pages": total_pages, "truncated": truncated,
            "trunc_reason": "max_pages" if truncated else None}


def _content_streams(data: bytes, deadline=None) -> tuple[list[bytes], bool]:
    out: list[bytes] = []
    capped = False
    pos = 0
    n = len(data)
    while len(out) < MAX_PAGES:
        if deadline is not None and deadline.expired():
            return out, True
        i = data.find(b"stream", pos)
        if i < 0 or i > n:
            break
        if data[max(0, i - 3):i] == b"end":
            pos = i + 6
            continue
        j = i + 6
        if data[j:j + 2] == b"\r\n":
            j += 2
        elif data[j:j + 1] in (b"\n", b"\r"):
            j += 1
        k = data.find(b"endstream", j)
        if k < 0:
            break
        payload = data[j:k]
        head = data[max(0, i - 800):i]
        if b"FlateDecode" in head:
            try:
                payload = zlib.decompress(payload)
            except Exception:
                try:
                    payload = zlib.decompress(payload, -15)
                except Exception:
                    pos = k + 9
                    continue
        if len(payload) > MAX_STREAM:
            payload = payload[:MAX_STREAM]
        if b"BT" in payload or b"Tj" in payload or b"TJ" in payload:
            out.append(payload)
        pos = k + 9
    if len(out) >= MAX_PAGES:
        capped = True
    return out, capped


def _text_from_content(buf: bytes) -> str:
    s = buf.decode("latin-1", "replace")
    out: list[str] = []
    i = 0
    n = len(s)
    pending: list[str] = []
    last_num = 0.0
    arr: list[str] | None = None
    while i < n:
        ch = s[i]
        if ch == "%":
            j = s.find("\n", i)
            i = n if j < 0 else j + 1
        elif ch == "(":
            txt, i = _lit_string(s, i)
            (arr if arr is not None else pending).append(txt)
        elif ch == "<" and i + 1 < n and s[i + 1] != "<":
            txt, i = _hex_string(s, i)
            (arr if arr is not None else pending).append(txt)
        elif ch == "[":
            arr = []
            i += 1
        elif ch == "]":
            if arr is not None:
                pending.append("".join(arr))
            arr = None
            i += 1
        elif ch.isdigit() or ch in "+-.":
            m = re.match(r"[-+]?\d*\.?\d+", s[i:])
            if m:
                try:
                    last_num = float(m.group(0))
                except ValueError:
                    last_num = 0.0
                i += len(m.group(0))
            else:
                i += 1
        elif ch.isalpha() or ch in "'\"":
            m = _OP.match(s, i)
            if not m:
                i += 1
                continue
            op = m.group(0)
            i = m.end()
            if op in ("Tj", "'", '"'):
                if pending:
                    out.append("".join(pending))
                pending = []
                if op in ("'", '"'):
                    out.append("\n")
            elif op == "TJ":
                if pending:
                    out.append("".join(pending))
                pending = []
                if last_num <= -80:
                    out.append(" ")
            elif op in ("Td", "TD", "T*", "TL", "Tm", "BT", "ET"):
                if pending:
                    out.append("".join(pending))
                pending = []
                out.append("\n")
        else:
            i += 1
    if pending:
        out.append("".join(pending))
    txt = "".join(out)
    txt = re.sub(r"[ \t]+\n", "\n", txt)
    txt = re.sub(r"\n{3,}", "\n\n", txt)
    return txt


def _lit_string(s: str, i: int) -> tuple[str, int]:
    i += 1
    depth = 1
    buf: list[str] = []
    n = len(s)
    while i < n:
        c = s[i]
        if c == "\\":
            i += 1
            if i >= n:
                break
            e = s[i]
            if e in "nrtbf":
                buf.append({"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f"}[e])
                i += 1
            elif e in "()\\":
                buf.append(e)
                i += 1
            elif e in "\r\n":
                i += 1
                if e == "\r" and i < n and s[i] == "\n":
                    i += 1
            elif e.isdigit():
                j = i
                num = ""
                while j < n and s[j].isdigit() and len(num) < 3:
                    num += s[j]
                    j += 1
                try:
                    buf.append(chr(int(num, 8) & 0xFF))
                except ValueError:
                    pass
                i = j
            else:
                buf.append(e)
                i += 1
            continue
        if c == "(":
            depth += 1
            buf.append(c)
            i += 1
            continue
        if c == ")":
            depth -= 1
            i += 1
            if depth == 0:
                break
            buf.append(c)
            continue
        buf.append(c)
        i += 1
    return "".join(buf), i


def _hex_string(s: str, i: int) -> tuple[str, int]:
    i += 1
    j = s.find(">", i)
    if j < 0:
        return "", len(s)
    h = re.sub(r"[^0-9A-Fa-f]", "", s[i:j])
    if len(h) % 2:
        h += "0"
    try:
        raw = bytes.fromhex(h)
    except ValueError:
        return "", j + 1
    return _decode_pdf_bytes(raw), j + 1


def _decode_pdf_bytes(raw: bytes) -> str:
    if raw[:2] == b"\xfe\xff":
        try:
            return raw[2:].decode("utf-16-be")
        except UnicodeDecodeError:
            pass
    if raw and all(32 <= b < 127 or b in (9, 10, 13) for b in raw):
        return raw.decode("latin-1")
    try:
        dec = raw.decode("utf-16-be")
        if any("\u4e00" <= c <= "\u9fff" for c in dec):
            return dec
    except UnicodeDecodeError:
        pass
    return raw.decode("latin-1", "replace")
