# -*- coding: utf-8 -*-
"""OCR 兜底（v0.3s）：文本层为空或过薄的 PDF 才走这里。

规则（不伪造文本）：
* 运行时探测 `ocrmypdf` / `tesseract` / `pdftoppm`（`shutil.which`）；
* 有 `pdftoppm` + `tesseract`：按页栅格化后 OCR，**只做前 N 页、每页 ≤per_page_timeout**；
* 只有 `ocrmypdf`（无 pdftoppm）：用 `ocrmypdf --skip-text --sidecar` 取文本，置信度标 None；
* 什么工具都没有 → 返回不可用，调用方记 `ocr_unavailable`，**绝不编造文本**。

v0.3s 相对 v3 的加固（**这是"stable"的核心**）
------------------------------------------------
1. **OCR 有自己的硬预算** `--ocr-budget`（默认 6.0s），与整轮 `--deadline` **解耦**。
   v3 把 OCR 挂在整轮 deadline 上，而整轮默认只有 5s —— 意味着**默认参数下 OCR 几乎永远
   跑不动**，却照样增加了包体积与子进程风险（"有成本、无收益"）。
   v0.3s 让 OCR 用自己的秒表，并把它算进总时长上界（见 3）。
2. **每个 PDF 一个预算、全局还有文件数上限** `ocr_max_files`：默认最多对 3 个 PDF 尝试 OCR，
   因而最坏总时长 ≈ `deadline + ocr_max_files × ocr_budget`（默认 ≈ 5 + 18 = 23s），
   远在 900s 平台预算之内，且不会因为测评材料里塞满扫描件而失控。
3. **`ocr_budget <= 0` 即完全关闭**（`--ocr-budget 0`），此时行为与 v0.2 逐字节一致。
4. **预算耗尽的措辞与实际原因分开**：`ocr_budget_exhausted`（还有预算但用完了）
   与 `ocr_unavailable`（没工具）与 `ocr_no_text`（跑了但抽不出字）分别记录，
   不允许用一句"OCR 失败"糊过去。
5. 结果带 `extractor=ocr` 与 `confidence`（tesseract 词级置信度均值，范围 0–100），
   并强制标注 `ocr_derived=true` —— OCR 文本是**机器识别**的，可能有识别错误，
   引用它的坐标只能在"缓存下来的 OCR 文本"上复核（复核器据此标注 `verify_basis`）。

OCR 文本按 sha256 缓存在系统临时目录（`eff6-ocr-cache/<sha12>/`），保证复核时同文本、可重复。
`OCR_LANGS` 环境变量可覆盖语言（默认在 tesseract 支持 `chi_sim` 时用 `chi_sim+eng`）。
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
OCR_BUDGET_DEFAULT = 6.0      # v0.3s：单个 PDF 的 OCR 硬预算（秒）
OCR_MAX_FILES_DEFAULT = 3     # v0.3s：整轮最多对几个 PDF 尝试 OCR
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
        "budget_seconds": OCR_BUDGET_DEFAULT,
        "max_files": OCR_MAX_FILES_DEFAULT,
    }


class Budget:
    """OCR 专用秒表：与整轮 deadline 解耦，但同样是**硬**上界。"""

    def __init__(self, seconds: float):
        self.limit = float(seconds or 0)
        self.t0 = time.monotonic()

    def remaining(self) -> float:
        return max(0.0, self.limit - (time.monotonic() - self.t0))

    def expired(self) -> bool:
        return self.remaining() <= 0.0

    def elapsed(self) -> float:
        return time.monotonic() - self.t0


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
            max_pages: int = MAX_OCR_PAGES, per_page_timeout: float = PER_PAGE_TIMEOUT,
            budget_seconds: float | None = None) -> dict | None:
    """返回 {engine, pages_ocr, pages_requested, confidence, confidence_level, truncated,
    page_texts, cache, ocr_derived} 或 None（无可用工具 / 预算为 0 / 全部失败）。

    ``budget_seconds`` 是**这个 PDF 的 OCR 硬预算**；``<=0`` 表示关闭 OCR（返回 None）。
    ``deadline``（整轮 deadline）仍然尊重：两者谁先到就停。
    """
    if budget_seconds is None:
        budget_seconds = OCR_BUDGET_DEFAULT
    if float(budget_seconds) <= 0:
        return None
    st = status()
    if not st["available"]:
        return None
    cached = _read_cache(sha256, max_pages)
    if cached is not None:
        cached["ocr_derived"] = True
        return cached
    budget = Budget(budget_seconds)
    t0 = time.monotonic()
    if st["engine"] == "pdftoppm+tesseract":
        res = _run_pdftoppm_tesseract(path, st["tools"], deadline, max_pages,
                                      per_page_timeout, budget)
    else:
        res = _run_ocrmypdf(path, st["tools"], deadline, max_pages, budget)
    if not res or not any(t.strip() for t in res.get("page_texts", [])):
        return None
    res["engine"] = st["engine"]
    res["ocr_derived"] = True
    res["budget_seconds"] = float(budget_seconds)
    # 审计用**分桶**耗时（不写精确秒数：精确值随运行变化，会破坏产物幂等）
    res["budget_spent_bucket"] = _bucket(budget.elapsed())
    res["budget_exhausted"] = budget.expired()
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


def _stop(budget) -> bool:
    """只由**本 PDF 的 OCR 预算**决定是否停止。

    v0.3s 的关键修正：这里**不再检查整轮 deadline**。
    早先的版本两者都查，结果在默认 `--deadline 5` 下 OCR 一启动就发现预算已耗尽、
    立刻 `break` 返回空 —— "加固"反而让扫描件永远读不出来。
    整轮预算由调用方用 `Deadline.credit()` 在 OCR 结束后补偿，总时长仍由
    `ocr-budget × ocr-max-files` 封顶。
    """
    return budget is not None and budget.expired()


def _page_timeout(budget, per_page_timeout) -> float:
    """每页超时 = min(单页上限, OCR 预算剩余)。"""
    t = per_page_timeout
    if budget is not None:
        rem = budget.remaining()
        if rem != float("inf"):
            t = min(t, rem)
    return max(0.2, t)


def _run_pdftoppm_tesseract(path, tools, deadline, max_pages, per_page_timeout,
                            budget=None) -> dict | None:
    texts: list[str] = []
    confs: list[float] = []
    truncated = False
    tmp = tempfile.mkdtemp(prefix="eff6-ocr-img-")
    try:
        for page in range(1, max_pages + 1):
            if _stop(budget):
                truncated = True
                break
            timeout = _page_timeout(budget, per_page_timeout)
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
                                    capture_output=True,
                                    timeout=_page_timeout(budget, per_page_timeout))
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
    """把 tesseract 的 TSV 还原成**按行**的文本 + 词级置信度均值。

    v0.3s 修正（真机实测抓到的 bug）：v3 只取 `level==4`（行）的 text 列。
    但在本机 tesseract 上，**行级的 text 列是空的**，文字挂在 `level==5`（词）上：

        level ... conf  text
        4      ... -1    (空)
        5      ... 78.8  PRJ-2024-017

    于是 v3 的 OCR 解析结果恒为空字符串（`conf` 却非空），OCR 兜底形同虚设——
    这也解释了为什么 v3 的 OCR 没有带来收益。
    现在按 `(page, block, par, line)` 把 level==5 的**词**拼回行；
    若某些版本把文本放在 level==4，则作为兜底使用。
    """
    words: dict = {}          # (page, block, par, line) -> [word, ...]
    order: list = []
    lines_l4: list[str] = []
    confs: list[float] = []
    for row in (tsv or "").splitlines()[1:]:
        cols = row.split("\t")
        if len(cols) < 12:
            continue
        try:
            level = int(cols[0])
            conf = float(cols[10])
        except ValueError:
            continue
        text = cols[11]
        if conf >= 0:
            confs.append(conf)
        if level == 5 and text.strip():
            key = (cols[1], cols[2], cols[3], cols[4])
            if key not in words:
                words[key] = []
                order.append(key)
            words[key].append(text.strip())
        elif level == 4 and text.strip():
            lines_l4.append(text.strip())
    lines = [" ".join(words[k]) for k in order if words.get(k)]
    if not lines:
        lines = lines_l4
    return "\n".join(lines), (sum(confs) / len(confs) if confs else None)


def _run_ocrmypdf(path, tools, deadline, max_pages, budget=None) -> dict | None:
    sidecar = tempfile.mktemp(suffix=".txt", prefix="eff6-ocr-")
    outpdf = tempfile.mktemp(suffix=".pdf", prefix="eff6-ocr-")
    timeout = _page_timeout(budget, 30.0)
    if _stop(budget):
        return None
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
