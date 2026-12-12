# 方法说明（METHOD）：检索、版本、弃权、冲突

本文件说明「为什么这样做」与「阈值在哪、怎么调」，便于他人复跑与改进。

## 1. 总体流程

```
扫描 /input
  → 排除问题/任务文件（case.json / task.md / 问题清单）——它们不是证据
  → 每文件：大小/mtime/sha256/权限/抽取器/文本块（带 char_span）
  → 版本图：sha256 判重复；文件名/正文版本声明/mtime 建 supersedes 链
  → 块级索引（TF-IDF，中文 bigram + 英文词，标题/文件名加权，current 版本 ×1.08）
  → 逐题：检索 top-8 → IDF 加权覆盖率判 answered/partial/abstained
  → 句级选 claim（每文件最多 1 条，最多 3 条）→ 生成 citation（file/version/sha/locator/quote）
  → 版本优先（current 优先；只有旧版覆盖时强制 version_note）
  → 同属性跨版本不一致 → conflicts.json 并列原文
  → 写出产物 → 第 1 轮复核 → （不通过则 relocate/删 claim/降级）→ 复跑
```

## 2. 抽取与定位（可回链的根）

- 纯文本按空白归一化后的**绝对字符偏移**记录 `char_span`；段落由空行切分，行号由偏移换算。
- 段落超 1600 字符时按句子边界再切（`MAX_BLOCK`），保证检索粒度与引用粒度都不过粗。
- PDF 三级降级：`pdftotext -layout`（页码按 `\f` 切）→ `pypdf` → 内置提取器（zlib + Tj/TJ +
  十六进制串）。**页码与 char_span 都来自同一次抽取**，所以复核器用同一路径重抽即可对齐。
- 抽取器不写回原文件；`sha256` 只用于识别「引用的是哪个版本」，不用于校验内容正确性。

## 3. 切词与检索

- 中文：连续汉字段取 **bigram**；含功能字（的/是/在/…）的 bigram 丢弃（减少「度是」噪声）。
- 英文/数字：小写化，长度 ≥2，去停用词；数字保留（"92"、"30" 可检索）。
- 同义词：`kblib/text.py: SYNONYMS`，query 侧扩展权重 0.55（如 产率→yield、温度→temperature）。
- 打分：`Σ w·idf·tf/(tf+1.2)·1.4` + 文件名/标题命中 +0.35·w·idf + 小标题块 +0.12，
  current 版本 ×1.08，整句短语命中 ×1.25，再按块长度做对数归一。
- 排序：`rank = 0.7·coverage + 0.3·score/max_score`；**覆盖率优先**，因为弃权判据看覆盖率。

## 4. 覆盖率与弃权阈值

覆盖率 = 命中词的 `w·idf` 之和 / 全部查询词的 `w·idf` 之和（缺失的稀有词也计入分母）。

| 覆盖率 | 状态 | 行为 |
|-|-|-|
| `< 0.22` | `abstained` | 不出答案，写 `missing_evidence`（缺哪些概念、不可读文件、检索规模、需要补什么） |
| `0.22 – 0.42` | `partial` | 只输出命中的原文，并在答案前加「部分覆盖」提示 |
| `≥ 0.42` | `answered` | 正常作答 |

阈值定义在 `kblib/answer.py` 顶部（`ABSTAIN_COV` / `PARTIAL_COV`）。IDF 加权是关键：
「伦理审批编号」这类稀有概念在知识库里没有时，分母被抬高、覆盖率迅速掉到 0.06 左右，
不会因为「项目」这种常见词命中就被硬答。

## 5. 版本判定

1. 组键优先级：`case.json` 元数据（doc_id/doc_group/title+version）> 文件名去版本后缀 > 单文件成组。
2. 顺序：正文版本声明 > 文件名版本号 > mtime > 路径；最后一个为 `current`。
3. `version_id = v<序号>@<sha256[:12]>`：同内容必同 id，跨目录对齐也成立。
4. 同 sha256 → `duplicate_of`（选非 copy 名、路径最短者为正本），**不计版本数、不进检索**。
5. 引用规则：claim 只在 current 版本有答案时丢弃旧版 claim（并在 notes 记录）；
   只有旧版覆盖 → `version_note.level=superseded_only` + 答案首句强制提示；
   `metrics.version_violations` 统计「引用旧版且无标注」的条数，必须为 0。

## 6. 冲突判定（防误报）

只在以下条件全满足时登记 `version_evidence_disagreement`：

1. 只看**最佳命中所在版本组**（避免把别的组的背景段落拉进来）；
2. 组内至少两个版本覆盖率 ≥0.30；
3. 两段都含 **anchor**：最佳命中里在语料中 df 最小的查询词（"回答的是同一属性"）；
4. 命中词 Jaccard ≥0.5；
5. 原文相似度 <0.92，或数值集合不一致。

登记内容：两段原文 + `locator` + `diff_summary{similarity, matched_term_jaccard, anchor_term,
numbers_only_in_first, numbers_only_in_second}` + `resolution`。

## 7. 两轮自检（可直接跑给评委看）

- 第 1 轮：`kb_qa.py` 写出产物后**立刻用 `verify.py` 回原文复核**（不是自证，是重新读盘、重算 sha、
  重抽文本、比对 span）。
- 不通过时：`wrong_locator` → 按报告里的真实偏移重定位；`quote_not_found`/`sha_mismatch` →
  删除该 claim；答案已无 claim → 降级 `abstained`。动作全部写进 `verification.repair.actions`。
- 复跑后再复核一次，`metrics.citation_hit_rate`/`citation_failed` 用**第二轮**结果。
- 灵敏度自证：`tamper_check` 把第 1 条 quote 改 1 个字符再复核，必须判失败（`C11`）。
  这证明校验不是恒真——是本作品「可核验性」的硬证据。

## 8. 性能与预算（lite）

- 纯 stdlib、无网络、无子进程（除非环境有 `pdftotext`，一次调用 ≤20s 且受 deadline 约束）。
- 单案例墙钟预算 `--deadline 5`（默认）：`kblib/deadline.py` 在**每文件/每页/每题**开始前检查；
  超时只降级：已索引文件照常回答，未处理文件记 `skipped_deadline`、未答题记
  `missing_evidence.reason=skipped_deadline`，全部进 `uncertainty` 与 `checks.C14`，不抛异常。
- PDF 最多 20 页（三条路径都截断）；截断记 `pdf_truncated=true` + `pages_read`，不假装读全。
- 单文件读取上限 8MB（`too_large` 跳过）；PDF 解压总量 16MB、单流 8MB。
- 合成 10 文件库实测 0.19–0.44s、峰值 RSS ≈20MB；3 案例 ×3 重复远低于 900s 预算。
- 幂等：所有 dict/list 排序都有确定性 tie-break；耗时不写精确值（只写 `elapsed_seconds_bucket`）。

## 8.1 OCR 兜底（lite-v3）

- 触发条件：PDF 文本层为空，或密度 **<50 字符/页**（`ingest.OCR_MIN_CHARS_PER_PAGE`）。
- 引擎探测：`pdftoppm + tesseract`（首选，栅格化 200dpi 后逐页 OCR）→ 只有 `ocrmypdf`
  （`--skip-text --sidecar`）→ 都没有则 `ocr_unavailable`。
- 上限：前 **10 页**、每页 **≤5s**，并受 `--deadline` 约束；超限/超时置 `truncated=true`。
- 置信度：tesseract TSV 词级 conf 均值（0–100）→ `high ≥80 / medium ≥60 / low`；
  ocrmypdf 路径无词级置信度，记 `confidence=null, confidence_level=unknown`。
- 缓存：按文件 sha256 存 `/tmp/eff6-ocr-cache/<sha12>/`，保证复核时同文本、可重复、免二次 OCR。
- **不伪造**：OCR 失败或无工具时该文件标 `unreadable`/薄文本层如实标注，问题走弃权。

## 8.2 跨版本校准（lite-v3）

| 情形 | 输出 |
|-|-|
| current 版本无依据、只有旧版本有 | `version_note.level=superseded_evidence` + `superseded_evidence{used/current/reason/policy}`；**`status=partial`**，答案首句显式提示 |
| 两版本结论相反/不一致 | `conflicts.json[kind=version_evidence_disagreement]` 并列两段原文 + `diff_summary`；相关 claim `conflict:true`、`confidence≤0.3`、`confidence_level=low` |
| 完全无依据 | `abstained` + `missing_evidence{missing_concepts, missing_files, permission_denied, searched_passages, what_would_help}` |
| 自检 | `checks.C15`（superseded → partial）、`checks.C16`（冲突 claim → conflict+low） |

## 9. 可改进方向

- 中文改真正的分词/词向量（当前 bigram 会把「品冻」这类跨词噪声带进 anchor 选择）。
- PDF 加 CID→Unicode 映射（ToUnicode CMap）以支持中文嵌入字体。
- 冲突判定可加入「同一属性模板」（如 `温度[:：]数字`）做结构化比对，减少对 anchor 的依赖。
- 支持表格结构化抽取（CSV 按列/行建块），提升数值型问题的定位精度。
