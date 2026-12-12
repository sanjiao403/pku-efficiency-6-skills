# 失败模式与边界（FAILURE-MODES）

按「现象 → 本 Skill 的行为 → 复核时怎么看 → 建议处置」记录。原则：**不把未完成写成完成**。

## 1. 输入与解析

| 现象 | 行为 | 在哪看 | 建议处置 |
|-|-|-|-|
| `case.json` 缺失 | 目录名兜底 `case_id`，`status=partial`，`uncertainty.items[kind=input_warning]` | `result.uncertainty` | 确认输入挂载路径 |
| `case.json` 非 JSON | 逐行尝试 JSONL，失败则空 case 继续扫目录；`input_warning` | `uncertainty` + `run.log` | 检查文件是否被截断 |
| 没有 `output_contract` | 只写默认字段，`contract.covered` 为空 | `result.contract` | 手工按案例说明补字段 |
| 契约字段无内置映射 | 兜底对象 + `contract.auto_filled`，**C10 FAIL** | `checks.C10` | 按案例说明人工回填 |
| 没有问题清单 | 仍产出索引/版本/冲突，`status=partial`，`no_questions_found` | `uncertainty` | 在 `task.md` 用「? / ？」结尾提问 |
| 问题文件被当成证据 | **本包自测真实踩到**：评测容器把 `case.json`/`task.md` 放在 `/input` 里，若不排除，问题文本会与自身匹配（覆盖率≈1.0），出现"引用问题本身来回答问题"的假答案（Q4 弃权题被硬答） | `result.result.coverage.excluded_question_files`、`index.json.excluded_files` | 已修：按绝对路径排除 case/task/questions 文件 |
| 问题字段名很奇怪 | `case.py` 会试 `questions/qas/queries/tasks/items/probes` 与 `question/query/q/prompt/text` | `changelog[0]`、`summary` | 若仍为空，写 `questions.md` |

## 2. 文件与权限

| 现象 | 行为 | 在哪看 |
|-|-|-|
| 文件 `chmod 000` | `unreadable_reason=permission_denied`，不进索引、不算已回答 | `permissions.json`、`uncertainty`、`metrics.files_unreadable` |
| 目录不可读 | `walk_errors` + `conflicts[kind=directory_permission_denied]` | `index.json.walk_errors` |
| 空文件 | `empty_file`，可读但 0 块 | `documents[]` |
| 二进制/编码异常 | `binary_like` / `decode_failed`，不硬解 | `documents[].unreadable_reason` |
| >4MB 文本 | 只索引前 4MB，`truncated=true` | `uncertainty[kind=truncated_file]` |
| 单文件 >8MB | `too_large` 跳过并记录，不读取 | `documents[].skipped`、`uncertainty[kind=skipped_file]` |
| 墙钟超预算（`--deadline 5`） | 已索引的照常回答；未处理文件/题标 `skipped_deadline`；不抛异常 | `checks.C14`、`uncertainty`、`budget` |
| PDF >20 页 | 只读前 20 页，`pdf_truncated=true` + `pages_read` | `documents[]`、`uncertainty[kind=pdf_truncated]` |

## 3. PDF

| 现象 | 行为 |
|-|-|
| 环境有 `pdftotext` | 优先用它（`-layout`），页码按 `\f` 精确切分 |
| 环境有 `pypdf` | 次选，逐页 `extract_text()` |
| 都没有 | 内置提取器（zlib + Tj/TJ + 十六进制串），能读简单文本 PDF |
| 扫描件/无文本层 | 三级全失败后**先试 OCR**（前 10 页、每页 ≤5s）：成功 → `extractor=ocr` + `confidence`；无工具 → `ocr_unavailable` 且 `unreadable`，**不伪造文本** |
| 中文嵌入字体（CID） | 可能乱码（无 ToUnicode 解析），已在 `uncertainty[kind=pdf_extraction]` 声明 |
| 加密 PDF | 解析失败 → 标 `unreadable`，不猜内容 |
| PDF 解压总量 >16MB | 截断，不 OOM | 同 `pdf_truncated` |

**已知风险**：内置提取器的页码是「内容流顺序」，不等于物理页号；对多页 PDF 建议以 `char_span`
为准复核（`verify_citations.py` 就是这么做的）。

## 4. 版本

| 现象 | 行为 | 风险 |
|-|-|-|
| 文件名无版本标记，仅正文有「版本：2」 | 按正文声明排序；组键仍靠文件名基名或 case 元数据 | 若文件名完全不同，可能分成两组 |
| 版本声明与 mtime 矛盾 | `conflicts[kind=version_order_mismatch]`，按声明排序 | 声明本身可能错，需人工确认 |
| 只有旧版本覆盖问题 | 强制 `version_note=superseded_only` + 答案首句提示 | 若旧版本实际仍有效，会显得保守 |
| 同名不同内容 | `same_name_different_content`，两者保留 | 不自动合并，可能重复召回 |
| 重复副本（sha 相同） | `duplicate_of`，不进检索 | 清单里仍可见 |

## 5. 检索与作答

| 现象 | 行为 | 复核 |
|-|-|-|
| 问题用词与原文差异大 | 同义词扩展（权重 0.55）仍可能漏；覆盖率低 → 弃权 | `retrieval-log` 的 `missing_terms` |
| 中文跨词 bigram 噪声 | 功能字过滤后仍可能留「品冻」类噪声，影响 anchor 选择 | `retrieval-log` 的 `query_terms` |
| 问题含多个子问题 | 每题只作一次检索，可能只覆盖其中一问 | 拆成多条问题更稳 |
| 答案需要跨文件推断 | 不做推断，只并列多文件原文；`status` 多为 `answered` 但答案偏"资料汇编" | 逐条 citation 核对 |
| 表格型数值 | CSV 按文本块检索，能命中行但定位到整行/整段 | `locator.paragraph/line` |
| 知识库确实没有 | `abstained` + `missing_evidence.missing_terms/what_would_help` | C7 检查 |

## 6. 引用复核

| `failure_reasons` | 含义 | 自动修复动作 |
|-|-|-|
| `wrong_locator` | quote 在全文可找到，但不在给定 `char_span` | `relocate`：改 `char_span` 与 `line` 后复跑 |
| `quote_not_found` | quote 在抽取文本中不存在（改写/伪造/文件变了） | `drop_claim`；若无 claim → `downgrade_to_abstain` |
| `sha_mismatch` | 记录的 sha256 与磁盘不一致（文件被替换） | `drop_claim` 并在 `repair.actions` 记录 |
| `locator_out_of_range` | `char_span` 超出文本长度 | 先按 `drop_claim` 处理（不强行外推） |
| `unreadable` / `file_missing` | 文件不可读/已删除 | `drop_claim` |
| `quote_not_in_raw_bytes` | 结构化检查通过但原文字节里找不到（抽取器错位） | `drop_claim`（宁可弃权） |

修复动作全部进 `verification.repair.actions`；修复后的命中率进 `metrics.citation_hit_rate`。
若修复后仍不通过，`status=failed`，不会伪造成 `success`。

## 5.1 跨版本校准（lite-v3 新增）

| 现象 | 行为 |
|-|-|
| 只有旧版本能回答 | `version_note.level=superseded_evidence` + `status=partial`（不再是 answered） |
| 两版本结论相反 | `conflicts.json` 并列 + claim `conflict:true` + `confidence_level=low` |
| OCR 文本有个别错字 | 引用仍指向 OCR 文本的 `char_span`，复核比对 OCR 文本（缓存一致）；`confidence` 如实标出 |
| OCR 不可用 | `uncertainty[kind=ocr_unavailable]` 记录缺失工具与文本层密度，问题走弃权 |

## 6.1 复核器/修复器自身的坑（已修，留档）

| 现象 | 原因 | 修复 |
|-|-|-|
| `relocate` 后复核仍 FAIL | 用归一化串下标当原文 `char_span`，空白折叠导致错位（实测 163→160） | `verify.find_normalized_span()` 建「归一化字符→原文下标」映射再回填；单测覆盖 relocate 与 drop_claim 两条路径 |
| `quote_not_in_raw_bytes` 只在纯文本检查 | PDF 的 quote 无法用原始字节比对（压缩流） | 该情况只做抽取文本比对，报告里标 `skipped_non_text`，不冒充硬校验 |

> 教训：**校验器本身也需要被校验**。所以本包除 100% 命中率外，还保留
> `tamper_check`（改 1 字必失败）与 repair 单测，避免"恒真校验"。

## 7. 不适用 / 明确不做

- ❌ 不联网、不调用外部检索 API、不抓取未授权全文。
- ❌ 不生成没有原文出处的转述、推断或数值计算（如「约等于」「平均后约为」）。
- ❌ 不修改 `/input` 下的任何文件（不重命名、不移动、不改权限）。
- ❌ 不做文件归档/去重落库（那是资料库管理类技能）。
- ❌ 不解析扫描件图像（无 OCR）；不解析加密 PDF。
- ❌ 不在包里写死本机绝对路径、账号、API Key。
