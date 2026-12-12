# -*- coding: utf-8 -*-
"""OCR 兜底（lite-v3）：文本层为空或过薄的 PDF 才走这里。

规则（不伪造文本）：
* 运行时探测 `ocrmypdf` / `tesseract` / `pdftoppm`（`shutil.which`）；
* 有 `pdftoppm` + `tesseract`：按页栅格化后 OCR，**只做前 10 页、每页 ≤5s**；
* 只有 `ocrmypdf`（无 pdftoppm）：用 `ocrmypdf --skip-text --sidecar` 取文本，置信度标 None；
* 什么工具都没有 → 返回不可用，调用方记 `ocr_unavailable`，**绝不编造文本**。

结果带 `extractor=ocr` 与 `confidence`（tesseract 词级置信度均值，范围 0–100）。
OCR 文本按 sha256 缓存在系统临时目录（`eff6-ocr-cache/<sha12>/`），保证复核时同文本、可重复。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time

TOOL_NAMES = ("ocrmypdf", "tesseract", "pdftoppm")
MAX_OCR_PAGES = 10
PER_PAGE_TIMEOUT = 5.0
CACHE_ROOT = os.path.join(tempfile.gettempdir(), "eff6-ocr-cache")


def detect_tools() -> dict:
    return {n: shutil.which(n) for n in TOOL_NAMES}


def engine_of(tools: dict) -> str | None:
    if tools.get("pdftoppm") and tools.get("tesseract"):
        return "pdftoppm+tesseract"
    if tools.get("ocrmypdf"):
        return "ocrmypdf"
    return None


def langs() -> str:
    env = os.environ.get("OCR_LANGS")
    if env:
        return env
    exe = shutil.which("tesseract")
    if exe:
        try:
            p = subprocess.run([exe, "--list-langs"], capture_output=True, timeout=8)
            have = set(p.stdout.decode("utf-8", "replace").split())
            if "chi_sim" in have:
                return "chi_sim+eng"
        except (OSError, subprocess.SubprocessError):
            pass
    return "eng"


def status() -> dict:
    tools = detect_tools()
    eng = engine_of(tools)
    return {
        "available": bool(eng),
        "engine": eng,
        "tools": {k: v for k, v in tools.items()},
        "reason": None if eng else "no_ocr_tools",
    }


def _cache_dir(sha256: str | None) -> str:
    key = (sha256 or "nohash")[:16]
    return os.path.join(CACHE_ROOT, key)


def _read_cache(sha256: str | None, max_pages: int) -> dict | None:
    d = _cache_dir(sha256)
    meta_p = os.path.join(d, "meta.json")
    if not os.path.isfile(meta_p):
        return None
    try:
        meta = json.load(open(meta_p, encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    pages = []
    for i in range(1, min(max_pages, int(meta.get("pages_ocr") or 0)) + 1):
        p = os.path.join(d, "p%03d.txt" % i)
        if not os.path.isfile(p):
            return None
        pages.append(open(p, encoding="utf-8").read())
    meta["page_texts"] = pages
    meta["cache"] = "hit"
    return meta


def _write_cache(sha256: str | None, meta: dict, page_texts: list[str]) -> None:
    d = _cache_dir(sha256)
    try:
        os.makedirs(d, exist_ok=True)
        for i, t in enumerate(page_texts, 1):
            with open(os.path.join(d, "p%03d.txt" % i), "w", encoding="utf-8") as f:
                f.write(t)
        m = dict(meta)
        m.pop("page_texts", None)
        with open(os.path.join(d, "meta.json"), "w", encoding="utf-8") as f:
            json.dump(m, f, ensure_ascii=False)
    except OSError:
        pass


def ocr_pdf(path: str, sha256: str | None, deadline=None,
            max_pages: int = MAX_OCR_PAGES, per_page_timeout: float = PER_PAGE_TIMEOUT) -> dict | None:
    """返回 {engine, pages_ocr, pages_requested, confidence, confidence_level, truncated,
    page_texts, cache} 或 None（无可用工具/全部失败）。"""
    st = status()
    if not st["available"]:
        return None
    cached = _read_cache(sha256, max_pages)
    if cached is not None:
        return cached
    t0 = time.monotonic()
    if st["engine"] == "pdftoppm+tesseract":
        res = _run_pdftoppm_tesseract(path, st["tools"], deadline, max_pages, per_page_timeout)
    else:
        res = _run_ocrmypdf(path, st["tools"], deadline, max_pages)
    if not res or not any(t.strip() for t in res.get("page_texts", [])):
        return None
    res["engine"] = st["engine"]
    res["langs"] = langs()
    res["elapsed_bucket"] = _bucket(time.monotonic() - t0)
    _write_cache(sha256, res, res["page_texts"])
    res["cache"] = "miss"
    return res


def _bucket(sec: float) -> str:
    for edge in (0.5, 1, 2, 5, 10, 30, 60):
        if sec <= edge:
            return "<=%gs" % edge
    return ">60s"


def _run_pdftoppm_tesseract(path, tools, deadline, max_pages, per_page_timeout) -> dict | None:
    texts: list[str] = []
    confs: list[float] = []
    truncated = False
    tmp = tempfile.mkdtemp(prefix="eff6-ocr-img-")
    try:
        for page in range(1, max_pages + 1):
            if deadline is not None and deadline.expired():
                truncated = True
                break
            timeout = per_page_timeout
            if deadline is not None:
                rem = deadline.remaining()
                if rem != float("inf"):
                    if rem <= 0:
                        truncated = True
                        break
                    timeout = max(0.5, min(per_page_timeout, rem))
            img = os.path.join(tmp, "p%03d" % page)
            try:
                r = subprocess.run([tools["pdftoppm"], "-r", "200", "-f", str(page), "-l", str(page),
                                    "-png", "-singlefile", path, img],
                                   capture_output=True, timeout=timeout)
            except (OSError, subprocess.SubprocessError):
                break
            if r.returncode != 0 or not os.path.isfile(img + ".png"):
                break
            try:
                r2 = subprocess.run([tools["tesseract"], img + ".png", "stdout", "tsv"],
                                    capture_output=True, timeout=timeout)
            except (OSError, subprocess.SubprocessError):
                break
            if r2.returncode != 0:
                break
            text, conf = _parse_tsv(r2.stdout.decode("utf-8", "replace"))
            texts.append(text)
            if conf is not None:
                confs.append(conf)
        if not texts:
            return None
        if len(texts) >= max_pages:
            truncated = True
        return {
            "pages_ocr": len(texts), "pages_requested": max_pages, "truncated": truncated,
            "confidence": round(sum(confs) / len(confs), 1) if confs else None,
            "confidence_level": _conf_level(sum(confs) / len(confs) if confs else None),
            "page_texts": texts,
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _parse_tsv(tsv: str) -> tuple[str, float | None]:
    """tesseract TSV：level==4 是行、level==5 是词；conf 列取非负值求均值。"""
    lines: list[str] = []
    confs: list[float] = []
    for row in tsv.splitlines()[1:]:
        cols = row.split("\t")
        if len(cols) < 12:
            continue
        try:
            level = int(cols[0])
            conf = float(cols[10])
        except ValueError:
            continue
        text = cols[11]
        if level == 4 and text.strip():
            lines.append(text)
        if conf >= 0:
            confs.append(conf)
    return "\n".join(lines), (sum(confs) / len(confs) if confs else None)


def _run_ocrmypdf(path, tools, deadline, max_pages) -> dict | None:
    sidecar = tempfile.mktemp(suffix=".txt", prefix="eff6-ocr-")
    outpdf = tempfile.mktemp(suffix=".pdf", prefix="eff6-ocr-")
    timeout = 30.0
    if deadline is not None:
        rem = deadline.remaining()
        if rem != float("inf"):
            if rem <= 0:
                return None
            timeout = max(1.0, min(30.0, rem))
    try:
        r = subprocess.run([tools["ocrmypdf"], "--skip-text", "--sidecar", sidecar,
                            "-l", langs(), path, outpdf],
                           capture_output=True, timeout=timeout)
        if r.returncode != 0 or not os.path.isfile(sidecar):
            return None
        txt = open(sidecar, encoding="utf-8", errors="replace").read()
        parts = [p for p in txt.split("\f")]
        if parts and not parts[-1].strip():
            parts = parts[:-1]
        parts = parts[:max_pages]
        if not any(p.strip() for p in parts):
            return None
        return {"pages_ocr": len(parts), "pages_requested": max_pages,
                "truncated": len(parts) >= max_pages, "confidence": None,
                "confidence_level": "unknown", "page_texts": parts}
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        for p in (sidecar, outpdf):
            try:
                os.unlink(p)
            except OSError:
                pass


def _conf_level(conf: float | None) -> str:
    if conf is None:
        return "unknown"
    if conf >= 80:
        return "high"
    if conf >= 60:
        return "medium"
    return "low"


def pack_pages(page_texts: list[str]) -> tuple[str, list[dict]]:
    chunks: list[str] = []
    pages: list[dict] = []
    cursor = 0
    for i, t in enumerate(page_texts, 1):
        t = t.replace("\r\n", "\n").replace("\r", "\n")
        pages.append({"page": i, "text": t, "char_start": cursor, "char_end": cursor + len(t)})
        chunks.append(t)
        chunks.append("\n")
        cursor += len(t) + 1
    return "".join(chunks), pages
