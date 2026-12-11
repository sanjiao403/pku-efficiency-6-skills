# -*- coding: utf-8 -*-
"""文本基础工具：哈希、归一化、分句、切词、同义词、定位。

设计要点（对应题面「可回链」）：
* 所有定位都用「抽取后全文的绝对字符偏移」作为唯一真源；page/paragraph/line 都是
  由字符偏移推导出来的**人读标签**，复核时以 char_span 为准。
* 分句保留偏移，quote 永远是原文的连续子串（不做同义改写），因此可以逐字符复核。
"""
from __future__ import annotations

import hashlib
import re

# ---------------------------------------------------------------- 哈希 / 归一化

def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


_WS = re.compile(r"[\s\u3000]+")


def norm_ws(s: str) -> str:
    """空白归一化：所有空白（含全角空格、换行）折叠为单个半角空格。"""
    return _WS.sub(" ", s or "").strip()


def norm_key(s: str) -> str:
    """比对用归一化：去空白 + 小写 + 去常见标点。用于「白空格容错」的 quote 校验。"""
    return norm_ws(s).lower()


# ---------------------------------------------------------------- 切词

_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_LATIN = re.compile(r"[A-Za-z][A-Za-z0-9_.\-]{1,}")
_NUM = re.compile(r"\d+(?:\.\d+)?")

# 停用词（中英）。只影响检索打分，不影响引文。
STOP = set("""
的 了 是 在 和 与 及 或 有 无 对 为 以 于 中 上 下 这 那 其 之 也 都 而 就 被 把 让
一个 哪些 什么 怎么 如何 是否 多少 为什么 请问 吗 呢 吧 啊 我 我们 你 你们 它 他们
the a an of and or in on at for to from by with without is are was were be been being
what which who whom whose how why when where does do did can could should would will
this that these those it its as not no than then there their they we you i
""".split())

# 领域同义词（query 侧扩展，权重 0.55）。键与值都按「检索 token」写法：
# 中文按 2 字 bigram（见 tokenize），英文小写单词。
SYNONYMS = {
    "温度": ["温度", "temperature", "temp"],
    "产率": ["产率", "收率", "yield"],
    "样本": ["样本", "样品", "sample"],
    "方法": ["方法", "method", "approach", "protocol"],
    "结论": ["结论", "conclusion", "finding"],
    "结果": ["结果", "result", "outcome"],
    "作者": ["作者", "author"],
    "年份": ["年份", "year"],
    "数据": ["数据", "data", "dataset"],
    "指标": ["指标", "metric", "index"],
    "精度": ["精度", "准确率", "accuracy", "precision"],
    "误差": ["误差", "error", "deviation"],
    "剂量": ["剂量", "dose", "dosage"],
    "试剂": ["试剂", "reagent", "chemical"],
    "设备": ["设备", "仪器", "device", "instrument", "equipment"],
    "实验": ["实验", "试验", "experiment", "trial"],
    "限制": ["限制", "局限", "limitation", "caveat"],
    "假设": ["假设", "hypothesis", "assumption"],
    "统计": ["统计", "statistics", "statistical"],
    "显著": ["显著", "significant", "significance"],
    "相关": ["相关", "correlation", "correlate"],
    "版本": ["版本", "version", "revision"],
    "参数": ["参数", "parameter", "setting"],
    "材料": ["材料", "material"],
    "保存": ["保存", "储存", "storage", "preserve"],
    "权限": ["权限", "permission", "access"],
    "来源": ["来源", "source", "provenance"],
    "重复": ["重复", "duplicate", "redundant"],
    "冲突": ["冲突", "conflict", "contradiction"],
    "频率": ["频率", "frequency"],
    "时间": ["时间", "time", "duration"],
    "对照": ["对照", "control", "baseline"],
    "分析": ["分析", "analysis", "analyze"],
    "模型": ["模型", "model"],
    "预测": ["预测", "prediction", "predict"],
    "训练": ["训练", "training", "train"],
    "测试": ["测试", "test", "evaluation"],
    "文献": ["文献", "paper", "publication", "reference"],
    "引用": ["引用", "citation", "cite"],
    "段落": ["段落", "paragraph", "section"],
    "页码": ["页码", "page"],
    "基金": ["基金", "funding", "grant"],
    "批准": ["批准", "approval", "approved"],
    "伦理": ["伦理", "ethics", "irb"],
    "采样": ["采样", "sampling"],
    "重复性": ["重复性", "reproducibility", "repeatability"],
}


def tokenize(s: str) -> list[str]:
    """切词：英文/数字按词，中文按 bigram（单字成段时保留单字）。"""
    s = s or ""
    toks: list[str] = []
    low = s.lower()
    for m in _LATIN.finditer(low):
        w = m.group(0).strip(".-_")
        if len(w) >= 2 and w not in STOP:
            toks.append(w)
    for m in _NUM.finditer(low):
        toks.append(m.group(0))
    # 中文：按连续汉字段做 bigram
    run = []
    for ch in low:
        if _CJK.match(ch):
            run.append(ch)
        else:
            if run:
                toks.extend(_cjk_tokens("".join(run)))
                run = []
    if run:
        toks.extend(_cjk_tokens("".join(run)))
    return toks


# 功能字：出现在 bigram 里就丢弃该 bigram（避免「度是」「谁」这类噪声词拉低覆盖率）
FUNC_CHARS = set("的了是在和与及或有无对为以于中上下这那其之也都而就被把让吗呢吧啊"
                 "什么谁哪几多少怎怎样如何请问至从到跟并则便再还会能可要将把"
                 "我你他她它我们你们他们这个那个哪些该项该项请问")


def _cjk_tokens(run: str) -> list[str]:
    out = []
    if len(run) == 1:
        if run not in STOP and run not in FUNC_CHARS:
            out.append(run)
        return out
    for i in range(len(run) - 1):
        bg = run[i:i + 2]
        if bg in STOP:
            continue
        if bg[0] in FUNC_CHARS or bg[1] in FUNC_CHARS:
            continue
        out.append(bg)
    return out


def expand_query(s: str) -> dict[str, float]:
    """query -> {term: weight}。原词 1.0，同义词 0.55。"""
    base = tokenize(s)
    terms: dict[str, float] = {}
    for t in base:
        terms[t] = max(terms.get(t, 0.0), 1.0)
    for t in list(base):
        for alt in SYNONYMS.get(t, ()):
            alt = alt.lower()
            if alt in STOP:
                continue
            terms[alt] = max(terms.get(alt, 0.0), 0.55)
    return terms


# ---------------------------------------------------------------- 分句（带偏移）

_SENT_END = "。！？!?；;\n"


def split_sentences(text: str, start: int = 0, end: int | None = None) -> list[tuple[int, int]]:
    """把 [start,end) 切成句子级 span。返回 [(s,e)]，span 为原文连续区间。

    英文句点只在「后面是空白+大写/数字」时断句，避免切碎 3.14 / et al. 之类。
    """
    if end is None:
        end = len(text)
    spans: list[tuple[int, int]] = []
    i = start
    seg = start
    while i < end:
        ch = text[i]
        cut = False
        if ch in _SENT_END:
            cut = True
            # 把连续标点一起收进句子
            j = i + 1
            while j < end and text[j] in _SENT_END:
                j += 1
            i = j
        elif ch == ".":
            nxt = text[i + 1] if i + 1 < end else " "
            prev = text[i - 1] if i > start else " "
            if nxt.isspace() and prev.isalnum():
                j = i + 1
                k = j
                while k < end and text[k].isspace():
                    k += 1
                if k < end and (text[k].isupper() or text[k].isdigit()):
                    cut = True
                i = j
        if cut:
            a, b = seg, i
            if norm_ws(text[a:b]):
                spans.append((a, b))
            seg = i
        else:
            i += 1
    if seg < end and norm_ws(text[seg:end]):
        spans.append((seg, end))
    return spans


# ---------------------------------------------------------------- 版本线索

_VER_PATTERNS = [
    re.compile(r"(?:版本|版数|修订版|version|ver\.?|rev\.?)\s*[:：=]?\s*[vV]?(\d+(?:\.\d+){0,2})"),
    re.compile(r"[vV](\d+(?:\.\d+){0,2})\b"),
    re.compile(r"第\s*(\d+)\s*版"),
]

_SUPERSEDE_PATTERNS = [
    re.compile(r"(?:取代|替换|替代|supersedes?|replaces?|obsoletes?)\s*[:：]?\s*[vV]?(\d+(?:\.\d+){0,2})"),
    re.compile(r"(?:取代|替换|替代)\s*了?\s*[vV]?(\d+(?:\.\d+){0,2})"),
]


def find_version_note(text: str) -> dict:
    """从正文前 40 行抽版本声明与「取代」声明。返回 {version, supersedes, evidence}。"""
    head = "\n".join((text or "").splitlines()[:40])
    out: dict = {"version": None, "supersedes": None, "evidence": None}
    for pat in _VER_PATTERNS:
        m = pat.search(head)
        if m:
            out["version"] = _norm_ver(m.group(1))
            line = _line_of(head, m.start())
            out["evidence"] = norm_ws(line)[:200]
            break
    for pat in _SUPERSEDE_PATTERNS:
        m = pat.search(head)
        if m:
            out["supersedes"] = _norm_ver(m.group(1))
            break
    return out


def _norm_ver(v: str) -> str:
    parts = [str(int(p)) for p in v.split(".")]
    return ".".join(parts)


def _line_of(text: str, pos: int) -> str:
    a = text.rfind("\n", 0, pos) + 1
    b = text.find("\n", pos)
    return text[a:b if b >= 0 else len(text)]


# ---------------------------------------------------------------- 文件名版本/副本

_VER_SUFFIX = re.compile(
    r"(?:[\s_\-.()\[\]]*(?:v|ver|version|rev|revision|draft|final|copy|副本|最终|草稿|修订)"
    r"[\s_\-.]*(\d+(?:\.\d+){0,2})?[\s_\-.)\]]*)$",
    re.I,
)


def strip_version_suffix(stem: str) -> tuple[str, str | None]:
    """文件名去版本/副本尾巴：返回 (base, version)。"""
    s = stem
    ver = None
    for _ in range(3):
        m = _VER_SUFFIX.search(s)
        if not m:
            break
        if m.group(1):
            ver = _norm_ver(m.group(1))
        s = s[:m.start()].rstrip(" _-.()[]")
        if not s:
            break
    return (s or stem), ver


def is_copy_name(stem: str) -> bool:
    return bool(re.search(r"(?:copy|副本|拷[贝貝]|\(\d+\)|-\d+$)", stem, re.I))
