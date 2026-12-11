# -*- coding: utf-8 -*-
"""内置极简 PDF 文本提取器（纯 stdlib 兜底路径）。

用途：评测机不保证有 `pdftotext`，也不保证有 `pypdf`。这里实现一个**够读简单文本 PDF**
的提取器：解析对象流里的 content stream（支持 FlateDecode 与未压缩），抽取 Tj/TJ/'/" 的
字符串，处理 PDF 转义、十六进制串（UTF-16BE）、基本换行算子。

已知限制（写进 result.uncertainty，不假装能读扫描件）：
* 不解析字体 CID→Unicode 映射；Identity-H 字体按 UTF-16BE 猜测，可能出乱码；
* 不解析 XObject Form / 加密 PDF / 对象流压缩的 xref；
* 页码 = 产出文本的 content stream 顺序，不等于 PDF 物理页号（在 locator 里标注）。
"""
from __future__ import annotations

import re
import zlib

MAX_STREAM = 24 * 1024 * 1024      # 单流解压上限
MAX_TOTAL = 48 * 1024 * 1024       # 全文件解压上限
_OP = re.compile(r"[A-Za-z'\"*][A-Za-z0-9'\"*]*")


def extract(data: bytes) -> tuple[str, list[dict]] | None:
    """返回 (全文, pages) 或 None。pages=[{page, text, char_start, char_end}]。"""
    try:
        streams = _content_streams(data)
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
        txt = _text_from_content(raw)
        if not txt or not txt.strip():
            continue
        total += len(txt)
        # 统一行尾，保证 char_span 与复核时一致
        txt = txt.replace("\r\n", "\n").replace("\r", "\n")
        a = cursor
        chunks.append(txt)
        cursor = a + len(txt)
        pages.append({"page": len(pages) + 1, "text": txt, "char_start": a, "char_end": cursor})
        chunks.append("\n")
        cursor += 1
    if not pages:
        return None
    return "".join(chunks), pages


def _content_streams(data: bytes) -> list[bytes]:
    out: list[bytes] = []
    pos = 0
    n = len(data)
    while True:
        i = data.find(b"stream", pos)
        if i < 0 or i > n:
            break
        # 排除 endstream 命中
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
        is_flate = b"FlateDecode" in head
        if is_flate:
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
    return out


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
            if ch in "\r\n":
                pass
            i += 1
    if pending:
        out.append("".join(pending))
    txt = "".join(out)
    txt = re.sub(r"[ \t]+\n", "\n", txt)
    txt = re.sub(r"\n{3,}", "\n\n", txt)
    return txt


def _lit_string(s: str, i: int) -> tuple[str, int]:
    # i 指向 '('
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
            elif e in "\r\n":          # 续行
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


# ---------------------------------------------------------------- 优先外部解析器

def extract_with_pdftotext(path: str) -> tuple[str, list[dict]] | None:
    """优先用 pdftotext -layout（保留版式，页码按 \\f 切分）。不可用/失败返回 None。"""
    import shutil
    import subprocess
    exe = shutil.which("pdftotext")
    if not exe:
        return None
    try:
        p = subprocess.run([exe, "-layout", path, "-"], capture_output=True, timeout=25)
    except (OSError, subprocess.SubprocessError):
        return None
    if p.returncode != 0 or not p.stdout:
        return None
    txt = p.stdout.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
    if not txt.strip():
        return None
    return _pages_from_text(txt)


def extract_with_pypdf(data: bytes) -> tuple[str, list[dict]] | None:
    """其次用 pypdf/PyPDF2（环境里已装才走这条路，不安装任何包）。"""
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
        pages_txt = []
        for pg in reader.pages[:200]:
            try:
                pages_txt.append(pg.extract_text() or "")
            except Exception:
                pages_txt.append("")
        txt = "\n".join(pages_txt)
        if not txt.strip():
            return None
        chunks: list[str] = []
        pages: list[dict] = []
        cur = 0
        for i, t in enumerate(pages_txt, 1):
            t = t.replace("\r\n", "\n").replace("\r", "\n")
            pages.append({"page": i, "text": t, "char_start": cur, "char_end": cur + len(t)})
            chunks.append(t)
            chunks.append("\n")
            cur += len(t) + 1
        return "".join(chunks), pages
    except Exception:
        return None


def _pages_from_text(txt: str) -> tuple[str, list[dict]]:
    chunks: list[str] = []
    pages: list[dict] = []
    cur = 0
    parts = txt.split("\f")
    for i, part in enumerate(parts, 1):
        if i == len(parts) and not part.strip():
            continue
        pages.append({"page": i, "text": part, "char_start": cur, "char_end": cur + len(part)})
        chunks.append(part)
        chunks.append("\n")
        cur += len(part) + 1
    return "".join(chunks), pages
