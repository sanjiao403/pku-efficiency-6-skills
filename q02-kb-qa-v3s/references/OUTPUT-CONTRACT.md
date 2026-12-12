# 输出契约与复核步骤（OUTPUT-CONTRACT）

本文件解释 `/app/output` 每个产物的字段、取值域，以及**别人拿到产物后怎么独立复核**。

## 1. 产物清单

| 文件 | 作用 | 是否必需 |
|-|-|-|
| `result.json` | 主结果：`case_id` + `output_contract` 全字段 + `status` + `checks` + `metrics` + `uncertainty` | ✅ |
| `answers.jsonl` | 逐题答案 + claims + citations（每行一题） | ✅ |
| `evidence-map.json` | claim → 文件/版本/locator/quote 的扁平映射，含复核提示 | ✅ |
| `retrieval-log.jsonl` | 每题的检索词、命中块、分数、覆盖率、入选理由 | ✅ |
| `index.json` | 文件清单（sha256/抽取器/块数/可读性/版本 id/重复标记） | ✅ |
| `versions.json` | 版本组、supersedes 链、重复副本、冲突 | ✅ |
| `conflicts.json` | 版本冲突/顺序矛盾/同名不同内容，并列原文 | ✅ |
| `permissions.json` | 每个文件的 OS 可读/可写、脚本可读性、失败原因 | ✅ |
| `verification.json` | 第 1/2 轮复核结果、修复动作、tamper 自证 | ✅ |
| `verify-report.json` | 第 2 轮 `verify_citations.py` 的独立复核报告 | ✅ |
| `ANSWER-REPORT.md` | 人读报告：逐题答案 + 引用行号 + 复核命令 | ✅ |
| `run.log` | 运行日志（含 runtime_seconds，**不参与幂等断言**） | 可选 |

除 `run.log` 外，同一输入重复运行**逐字节一致**（已实测，见 `SELFTEST.md`）。

## 2. `result.json` 顶层

| 字段 | 类型 | 说明 |
|-|-|-|
| `case_id` | str | 回填 `case.json`；缺失时用输入目录名兜底并在 `uncertainty` 标注 |
| `status` | str | `success` = 有答案且无不可读文件/无 partial 题；`partial` = 有不可读文件或部分覆盖题或无问题清单；`failed` = 引用复核最终仍失败/运行异常 |
| `summary` | str | 一句话主结果（文件/版本/问答/命中率/违规数） |
| `result` | obj | 主结果块：`questions/documents/versions/duplicates/conflicts/retrieval/coverage` |
| `answers` | list | 与 `answers.jsonl` 相同 |
| `claims` | list | 所有 claim 扁平列表（每条都带 citations） |
| `citations` | list | 所有 citation 扁平列表（file/version_id/sha256/locator/quote） |
| `evidence_map` | obj | 证据映射（`items[]`） |
| `retrieval_log` | list | 检索日志（与 jsonl 相同） |
| `documents` | list | 文件清单（见 §4） |
| `versions` | list | 版本组（见 §5） |
| `duplicates` | list | 重复副本（`rel/duplicate_of/sha256/reason`） |
| `conflicts` | list | 冲突（见 §6） |
| `permissions` | list | 权限清单 |
| `result.coverage.excluded_question_files` | list | 被排除的问题/任务文件（case.json、task.md、问题清单），**不当证据** |
| `uncertainty` | obj | `{summary, items[], human_review[]}` |
| `checks` | obj | `{passed,total,items[{code,title,ok,detail}]}`，C1–C16（C15 旧版证据校准、C16 冲突 claim 校准） |
| `metrics` | obj | 见 §7 |
| `verification` | obj | `{round1, round2, repair, tamper_check}` |
| `contract` | obj | `{covered, auto_filled, fields}`；`auto_filled` 非空说明契约字段无内置映射，需人工校正 |
| `outputs` | obj | 产物名 → 文件名 |
| `budget` | obj | `{deadline_seconds, deadline_exceeded, elapsed_seconds_bucket}`（lite 墙钟预算与是否降级） |

## 3. `answers.jsonl` / claim / citation

```jsonc
{"qid":"Q2","question":"最佳孵育温度是多少？","status":"answered",
 "answer":"【版本冲突】… 孵育温度：30 °C，孵育时间 30 min。（出处：protocol_v3.md，第4段，第12行，v3@7cdbcae853e8）",
 "answer_style":"extractive_verbatim",
 "claims":[{"claim_id":"C1","text":"孵育温度：30 °C，孵育时间 30 min。",
   "citations":[{"file":"protocol_v3.md","version_id":"v3@7cdbcae853e8","sha256":"7cdb…",
                 "locator":{"page":null,"paragraph":4,"line":12,"char_span":[210,240]},
                 "quote":"孵育温度：30 °C，孵育时间 30 min。"}],
   "confidence":0.66}],
 "used_versions":[{"version_id":"v3@7cdbcae853e8","file":"protocol_v3.md","sha256":"7cdb…"}],
 "version_note":null,
 "missing_evidence":null,
 "notes":["版本冲突：…"],"confidence":0.66}
```

- `status`：`answered`（覆盖率 ≥0.42）/ `partial`（0.22–0.42）/ `abstained`（<0.22 或无命中）。
- `answer` 由 claim 的原文句子 + 出处拼成，**不做自由改写**。
- `quote` 是原文连续子串；`locator.char_span` 是**抽取全文的绝对字符偏移**（左闭右开）。
- `page` 仅 PDF 有值；纯文本 `page=null`，用 `paragraph`/`line` 定位。
- `version_id` 由内容 sha256 决定，`v<序号>@<sha12>`。

## 4. `documents[]`

`file_id, path, name, ext, size, mtime, sha256, readable, unreadable_reason, extractor, title,
pages, blocks, text_chars, version_id, version_label, group_id, is_current, duplicate_of,
version_note, truncated, skipped, pdf_truncated, pages_read, pages_total,
ocr{engine,langs,pages_ocr,confidence,confidence_level,truncated,cache,ocr_unavailable,reason,tools}`

`index.json` 另有 `excluded_files[]`（`rel + reason=question_or_task_file_not_evidence`）与
`walk_errors[]`（目录不可读）。

## 5. `versions[]`（版本组）

```jsonc
{"group_id":"protocol","group_source":"filename","title":"抑制剂筛选实验方案（现行）",
 "n_versions":3,"current_version_id":"v3@7cdbcae853e8",
 "versions":[{"version_id":"v1@2ea895af208d","label":"v1","rel":"protocol_v1.md",
              "sha256":"…","size":495,"mtime":…,"ordinal":1,"extractor":"plain-text",
              "version_note":{"version":"1","supersedes":null,"evidence":"版本：1"},
              "is_current":false,"supersedes":null,"superseded_by":"v2@…"}]}
```

`group_source ∈ case_metadata | case_title | filename | singleton`。`singleton` 表示没有版本兄弟。

## 6. `conflicts[]`

| kind | 含义 | items |
|-|-|-|
| `version_evidence_disagreement` | 同一问题在两个版本上原文不同（同属性、anchor 词一致、Jaccard ≥0.5） | 两段并列原文 + `locator` + `diff_summary{similarity,numbers_only_in_first,numbers_only_in_second,anchor_term}` |
| `version_order_mismatch` | 行政版本声明顺序与 mtime 顺序矛盾 | 各版本 `declared_version`/`mtime` |
| `same_name_different_content` | 同名不同内容且不构成版本链 | 各自 sha256/version_id |
| `duplicate_declared_version` | 组内正文声明的版本号重复但内容不同 | 声明值 |
| `directory_permission_denied` | 目录不可读 | 路径与原因 |

## 7. `metrics`

`files_total/files_readable/files_duplicate/files_unreadable/version_groups/versions/
duplicate_pairs/conflicts/passages_indexed/questions_total/answered/partial/abstained/
claims_total/citations_total/citation_hit_rate/citation_verified/citation_failed/
tamper_check/version_annotated/version_violations/extractors/repair_rounds/repair_actions`

- `citation_hit_rate` 必须为 `1.0`；`version_violations` 必须为 `0`（引用被取代版本却没 `version_note` 的条数）。

## 8. 怎么独立复核（三条命令）

```bash
# ① 复核全部引用（只容错空白，不改字）：退出码 0 = 全命中，3 = 有 FAIL
python3 scripts/verify_citations.py --input /input --out /app/output --tamper-check

# ② 抽查单条：按 evidence-map 的 char_span 截原文
python3 - <<'EOF'
import json, sys
em = json.load(open('/app/output/evidence-map.json'))
it = em['items'][0]
txt = open('/input/' + it['file'], encoding='utf-8').read()
s, e = it['locator']['char_span']
print(repr(txt[s:e]))
print(repr(it['quote']))
EOF

# ③ 重跑一致性：同一输入两次运行，diff 产物（run.log 除外）
```

人工判读顺序建议：`status` → `checks` 是否有 FAIL → `metrics.citation_hit_rate` →
`version_violations` → `uncertainty.human_review` → 逐题 `answer`/`claims`。
