---
name: source-linked-kb-qa
description: >
  科研知识库问答（带版本与段落引用）：在一组多文件、多版本、含重复副本与权限受限文件的科研资料里
  检索，逐题给出**每条论断都可回链到文件+版本+段落/页码+原文引文**的答案；自动识别版本链
  （supersedes/current）与重复副本，冲突版本并列原文，证据不足时明确弃权并说明缺什么。
  触发词：知识库问答、带来源引用的问答、证据回链、引用定位、段落引用、版本感知问答、
  多文件检索、资料库问答、科研资料问答、知识库检索、文档问答、问答可复核、证据不足、
  弃权、knowledge base QA、source-linked QA、citation-backed answer、evidence linking、
  document QA、versioned documents、retrieval with citations、abstain。
  不负责：无资料依据的开放式写作、需要联网检索的外部文献发现、纯文件归档整理（那是 file-archive 类技能）。
---

# source-linked-kb-qa · 科研知识库问答（每条答案都可回链）

给定一个知识库目录（`/input`）与一组问题（`/input/case.json` 或 `task.md`），产出
**逐题答案 + 每条 claim 的原文出处 + 机器可复核的 locator + 版本/冲突/弃权说明**。

> 核心原则：**答案里的每一句话都是原文的连续子串**（抽取式作答），并记录它在文件中的
> `char_span / 段落 / 行 / 页码`。宁可答案朴素、宁可弃权，也不写没有出处的转述。

## 0. 最短路径（两轮，照做即可）

```bash
# ── 第 1 轮：建索引 → 检索 → 逐题作答 → 证据回链 → 写产物
python3 <SKILL_DIR>/scripts/kb_qa.py --case /input/case.json --input /input --out /app/output
#    本地演练（没有 /input 时脚本会自动回退到 $PWD/input + $PWD/app/output）：
python3 <SKILL_DIR>/scripts/kb_qa.py --case ./work/sample/case.json \
    --input ./work/sample/input --out ./work/selftest/output

# ── 第 2 轮：独立复核引用（默认读 <out>/answers.jsonl）
python3 <SKILL_DIR>/scripts/verify_citations.py --input /input --out /app/output --tamper-check
```

**lite 硬预算**（防止评测侧超时/触顶，默认值可覆盖）：

| 约束 | 默认 | 行为 |
|-|-|-|
| 单案例墙钟 | `--deadline 5`（秒；`<=0` 关闭） | 每文件/每页/每题开始前检查；超时**降级不抛异常**：已索引的照常回答，未处理的写入 `uncertainty[kind=skipped_file]` 与 `checks.C14` |
| PDF 页数 | `MAX_PAGES=20` | `pdftotext -f 1 -l 20` / `pypdf pages[:20]` / 内置提取器读到第 20 页即停；记录 `pdf_truncated:true` + `pages_read` |
| 单文件读取 | 8MB | 超限标 `too_large` 跳过并记录，不硬读 |
| PDF 解压总量 | 16MB（单流 8MB） | 超限截断，不 OOM |
| **OCR 兜底（v0.3s 加固）** | `--ocr-budget 6`（每 PDF 秒）×`--ocr-max-files 3` | 文本层为空或 **<50 字符/页** 才尝试；**OCR 有自己的硬预算，与 `--deadline` 解耦**；`--ocr-budget 0` 完全关闭。**总时长上界 ≈ `--deadline + ocr-budget × ocr-max-files`（默认 ≈ 5+18=23s）** |

> **为什么 OCR 要自己的预算**：v3 把 OCR 挂在整轮 `--deadline`（默认 5s）上，
> 默认参数下 OCR 几乎永远跑不动（有成本、无收益）。v0.3s 让 OCR 用自己的秒表，
> 同时用"最多 N 个文件"封住总时长上界，并区分
> `ocr_disabled_by_budget_zero` / `ocr_disabled_by_max_files_zero` / `ocr_file_budget_exhausted` /
> `ocr_unavailable`（无工具）/ `ocr_no_text_or_failed`（跑了但抽不出字）——
> **不允许用一句"OCR 失败"糊过去**。OCR 文本一律标 `ocr_derived:true`，
> 引用它的坐标只能在缓存下来的 OCR 文本上复核（复核器标 `verify_basis=ocr_text_cache`）。

判读（**不要看退出码判断任务成败**：`kb_qa.py` 退出码恒 0，坏输入也会写出 `failed` 骨架）：

1. 读 `/app/output/result.json`：`status`（success/partial/failed）+ `checks`（C1–C22）+ `metrics`。
2. 必须满足：`metrics.citation_hit_rate == 1.0`、`metrics.version_violations == 0`、
   `checks` 无 FAIL（正常预算下）、`verification.tamper_check == "PASS"`。
   若本案例命中 `deadline`/`too_large`/`pdf_truncated`，`checks.C14` 会如实记录降级；
   此时 `status` 应为 `partial`，**不要**为了好看改成 success。
3. 第 2 轮 `verify_citations.py` 的**退出码 0 才是全部命中**（有 FAIL 时退出码 3）。
   若 `< 100%`：按 `verify-report.json` 里的 `failure_reasons` 处理——
   `wrong_locator` → 用报告里的实际偏移改 `char_span` 后复跑；
   `quote_not_found` / `sha_mismatch` → 该 claim 不可核实，**删掉该 claim** 或把该题降级为
   `abstained`（不得保留未核实的引文），然后重跑第 1 轮。
   `kb_qa.py` 内置了这一轮的自动版本：首轮复核不过就自动 `relocate / drop_claim / downgrade_to_abstain`
   再复跑，结果写在 `verification.repair`（轮次、修复前后失败数、每个动作）。
4. 只补真实缺口：材料里确实存在、脚本没识别的字段可手工补进 `result.json`；缺的资料一律写进
   `uncertainty`，**不要凭记忆补文献/数值**。
5. 扫一眼跨版本校准（v0.3s 口径）：
   - `metrics.superseded_evidence_answers` + `checks.C15`：**只有旧版覆盖时要披露**
     （`version_note.level=superseded_only` + `superseded_evidence`），但**不改 `status`**
     —— 披露与完成度是两件事；
   - `metrics.conflict_claims` + `checks.C16`：冲突 claim 必须 `conflict:true`
     且置信为**有界惩罚**（`confidence × 0.7`，字段 `confidence_before_conflict` /
     `conflict_penalty`），**不硬压到 low**；
   - `checks.C17/C21/C22`：产物无本机绝对路径、非弃权答案必带 claim、claim 不取标题句；
   - `verification.round2.advisory`：`line_anchor_inconsistent`（行号与字符偏移是否自洽）、
     `ocr_derived_citations` —— **只供审计，不影响任何 PASS/FAIL**。

## 1. 何时使用 / 何时不用

| 用 | 不用 |
|-|-|
| 一个多文件知识库里问「某事实是什么、出自哪份文件哪一段」 | 只有主题词、要发现外部文献（用文献检索类技能） |
| 需要区分「当前版本 vs 已被取代版本」再回答 | 要做文件归档/去重落库（用资料库管理类技能） |
| 需要机器可复核的证据坐标（文件+sha256+char_span+quote） | 需要自由创作/总结而不要求逐句出处 |
| 知识库可能缺资料，需要「敢说没有」并说明缺什么 | 需要联网抓取未授权全文 |

## 2. 输入自适应（脚本已内置，Agent 只需知道）

```
读 <case>.json
├─ case_id: case_id / caseId / id / case / task_id / name（缺失→目录名兜底，写 uncertainty）
├─ output_contract: {字段:说明} | [字段…] | {required_fields:[…]} | {fields:{…}}
├─ 问题: questions / qas / qa_pairs / queries / tasks / items / probes
│        单项可为 str 或 {qid|id|question|query|q|prompt|text}
├─ 问题文件: questions.md / questions.json / qa.json / qa.jsonl
├─ 都没有 → 从 task.md 抽问句行（以 ? / ？ 结尾）
└─ 文档元数据: documents / docs / library / materials / files / metadata（doc_id/group/title/version）
```

`/input` 下其它文件会自动摄入：`.txt/.md/.csv/.tsv/.json/.jsonl/.yaml/.yml/.log/.tex/.bib/.rst/.html/.xml`
按文本解码（UTF-8→GB18030→Latin-1 兜底），`.docx` 走 zip+XML，`.pdf` 走三级解析：

1. `pdftotext -layout` 存在就用它（`shutil.which` 探测）；
2. 其次尝试 `pypdf`（若环境已有）；
3. 最后用**内置极简 PDF 提取器**（zlib/FlateDecode + Tj/TJ + 十六进制串，见 `kblib/pdf.py`）。
   三者都失败 → 该文件标 `unreadable`（`pdf_no_text_layer_or_unsupported`），写进 `uncertainty` 与
   `permissions.json`，**不算已回答**。

路径自适应：默认按存在性选 `/input` + `/app/output`，不存在时回退到
`$PWD/input` + `$PWD/app/output`。不要假设技能装在某个固定绝对路径。

**问题文件不是证据**：`case.json`、`task.md`（以及被当作问题来源的 `questions.md/json`）会从证据索引里
排除，记录在 `result.result.coverage.excluded_question_files` 与 `index.json.excluded_files`。
否则问题文本会与自己匹配，出现"用问题回答问题"的假答案（本包自测时真实踩到并修掉，见
`references/FAILURE-MODES.md`）。

## 3. 输出契约（写 `/app/output`）

`result.json`（必需）+ `answers.jsonl` + `evidence-map.json` + `retrieval-log.jsonl` +
`index.json` + `versions.json` + `conflicts.json` + `permissions.json` + `verification.json` +
`verify-report.json`（第 2 轮）+ `ANSWER-REPORT.md` + `run.log`。

`answers.jsonl` 每行：

```jsonc
{"qid":"Q1","question":"…","status":"answered|partial|abstained","answer":"…",
 "claims":[{"claim_id":"C1","text":"<原文句>",
            "citations":[{"file":"protocol_v3.md","version_id":"v3@7cdbcae853e8",
                          "sha256":"…","locator":{"page":null,"paragraph":4,"line":12,
                                                  "char_span":[210,240]},"quote":"<原文>"}],
            "confidence":0.73}],
 "used_versions":[{"version_id":"…","file":"…","sha256":"…"}],
 "version_note":{"level":"superseded_only","message":"该结论来自已被取代版本 v1，当前版本（v3）未覆盖此内容",…},
 "missing_evidence":{"reason":"…","missing_terms":["…"],"detail":"…","what_would_help":"…"},
 "notes":["…"],"confidence":0.73}
```

`result.json` **顶层** = `case_id` + `case.json` 里 `output_contract` 声明的**全部字段** + 默认字段：

```jsonc
{"case_id":"…","status":"success|partial|failed","summary":"…",
 "result":{"questions":[…],"documents":[…],"versions":[…],"duplicates":[…],"conflicts":[…],
           "retrieval":{…},"coverage":{…}},
 "answers":[…],"claims":[…],"citations":[…],"evidence_map":{…},"retrieval_log":[…],
 "documents":[…],"versions":[…],"duplicates":[…],"conflicts":[…],"permissions":[…],
 "uncertainty":{"summary":"…","items":[…],"human_review":[…]},
 "checks":{"passed":13,"total":13,"items":[{"code":"C5","title":"…","ok":true,"detail":"…"}]},
 "metrics":{"citation_hit_rate":1.0,"citation_verified":8,"citation_failed":0,
            "answered":5,"partial":0,"abstained":1,"version_violations":0,
            "version_annotated":1,"conflicts":1,"repair_rounds":1,…},
 "verification":{"round1":{…},"round2":{…},"repair":{…},"tamper_check":"PASS"},
 "contract":{"covered":[…],"auto_filled":[…],"fields":{…}}, "outputs":{…}}
```

契约字段名不在内置映射时按描述兜底，并在 `contract.auto_filled` 标出——**这是要人工校正的地方**
（此时 C10 会 FAIL，属于诚实的失败信号）。

## 4. 版本与冲突规则

| 情况 | 行为 |
|-|-|
| 同一内容（sha256 相同）出现在多处 | 标 `duplicate_of`，**不重复计入版本数、不参与检索计分**，但仍出现在清单 |
| 文件名 `_v1/_v2/_final/副本` 或正文「版本：N / 取代 vN」 | 归为同一版本组，链式 `supersedes/superseded_by`，最后一个为 `current` |
| 行政版本声明与 mtime 矛盾 | `conflicts.json` 里 `version_order_mismatch`（并列声明与 mtime，按声明排序） |
| 同一问题在两个版本上给出不同说法 | `conflicts.json` 里 `version_evidence_disagreement`（两段原文并列 + 相似度 + 数值差异 + anchor 词） |
| 只能由旧版本回答 | `version_note.level=superseded_evidence` + `superseded_evidence{}` 字段 + 答案首句提示，且 **`status=partial`**（不当作 current 结论） |
| 两个版本结论相反/不一致 | `conflicts.json` 并列原文；相关 claim 标 **`conflict:true`** 且 **`confidence_level=low`**（数值置信 ≤0.3，人工确认前不得当定论） |
| 同名不同内容 | `same_name_different_content`，两者都保留，不自动合并 |

`version_id = v<组内序号>@<sha256 前 12 位>`：**同一内容必得同一 id**，跨文件也能对齐。

## 5. 弃权与不确定性

覆盖率为 IDF 加权（缺的稀有概念会把覆盖率压很低）。阈值：`<0.22 → abstained`、
`0.22–0.42 → partial`、`≥0.42 → answered`（可在 `kblib/answer.py` 顶部调整）。
弃权时 `missing_evidence` 必含：`reason`、`missing_terms`（没命中的概念）、`detail`、
`unreadable_files`、`searched_passages`、`what_would_help`。

## 6. 异常处置

| 场景 | 行为 |
|-|-|
| 扫描件/无文本层 PDF | `unreadable` + `pdf_no_text_layer_or_unsupported`；不猜内容 |
| 文件权限不足 / 目录不可读 | `permission_denied` / `dir_permission_denied`，进 `permissions.json` 与 `uncertainty` |
| 空文件 | 记 `empty_file`，保持可读但 0 块，不参与检索 |
| 二进制/编码失败 | `binary_like` / `decode_failed`，不硬解 |
| 超大文件（>3MB 文本） | 只索引前 3MB，`truncated=true` 写进 uncertainty |
| case.json 缺失/损坏 | 用目录名兜底 case_id，写 `failed`/`partial` 骨架 + `input_warning`，退出码仍 0 |
| 没有问题清单 | 仍产出资料索引/版本结构，`status=partial` + `no_questions_found` |
| 引用复核不过 | 自动 relocate / 删 claim / 降级弃权，再复跑；`verification.repair` 记录全过程 |

## 7. 已知限制

- 抽取式作答：不生成归纳性长答案；答案可读性让位于可复核性（每句都能逐字符核对）。
- 中文按 **bigram** 切词（无分词词典），同义词表在 `kblib/text.py` 的 `SYNONYMS`，可按领域补充。
- 版本组优先按文件名去后缀推断（无 `case.json` 元数据时）；重叠命名可能误并，已写入
  `uncertainty.human_review`，不假装确定。
- 内置 PDF 提取器不解析 CID→Unicode 字体映射，页码是内容流顺序而非物理页号（locator 中标注）；
  复杂版式/扫描件请走 `pdftotext`。
- 冲突判据含启发式（anchor 词 + Jaccard ≥ 0.5 + 相似度/数值差异），只登记"同属性不同说法"。
- 数值不做单位换算/四舍五入；原文怎么写就怎么引。

## 8. 资源

- `scripts/kb_qa.py`：唯一入口（建索引→检索→作答→回链→复核→写出）。
- `scripts/verify_citations.py`：独立复核器（回原文校验 quote，`--tamper-check` 自证灵敏度）。
- `scripts/kblib/`：`text`（切词/分句/版本线索）、`ingest`（扫描/抽取/定位）、`pdf`（内置 PDF）、
  `version`（版本/重复/冲突）、`retrieve`（TF-IDF + 标题加权）、`answer`（抽取式作答/弃权）、
  `verify`（复核/修复）、`emit`（产物与契约）、`case`（case.json 自适应）。
- `references/OUTPUT-CONTRACT.md`：字段逐项说明与复核步骤。
- `references/METHOD.md`：检索、版本、弃权、冲突的设计与阈值。
- `references/FAILURE-MODES.md`：失败模式与已知边界。
- `references/V0.3S-CHANGES.md`：**本包相对 v0.2/v3 的逐条改动与理由**（含实测抓出并修掉的三个真 bug、
  以及"哪些降级被刻意去掉"）。第一次接手本包请先读它。
- `examples/example-case.json` + `examples/example-result.json`：**合成的**最小示例（非官方案例结果）。

版本 1.0.0-lite-v3 · 纯标准库 · 不联网 · 单案例约 0.2s（合成 10 文件库实测，预算 5s）·
PDF ≤20 页 / 单文件 ≤8MB / 超时降级 · 退出码恒 0。
