# OUTPUT-CONTRACT · 产物字段字典与 result.json 契约

本文件是**可复用的字段字典**：换一批文件也能按同一套字段与命名落库。
所有字段名、目录段、日志动作都是**固定枚举**，便于第三方脚本核对。

---

## 1. 目录规范（归档树）

```
<out>/archive/<project>/<year>/<type>/<normalized-name>
```

| 段 | 取值规则 | 缺值兜底 |
|---|---|---|
| `<project>` | 元数据 `project`（正文 项目/项目号 或伴随表），仅保留 `[A-Za-z0-9\u4e00-\u9fff._-]` | `_unknown-project` |
| `<year>` | 元数据 `year`（4 位），来自 文件名日期 / 正文 日期 / 路径年份段 / 日期派生 | `unknown-year` |
| `<type>` | 角色 `role`（见 §4） | `unclassified` |
| `<normalized-name>` | 原名：非法字符 `\/:*?"<>|` 与控制字符 → `_`；空白 → `_`；多点折叠；保留扩展名与小写扩展名；主干截断到 90 字符 | `unnamed` |

**同名不同内容**：第二个及以后的同目标文件在主干后追加 `__<sha256前8位>`，并在
`operations-log.jsonl` 记 `action=rename`。**永不覆盖**已存在的归档文件。

## 2. inventory 字段（`inventory.csv` 一行 / `inventory.json` 一条）

| 字段 | 类型 | 说明 |
|---|---|---|
| `file_id` | str | `F` + `sha256(original_path)[:8]`，与扫描顺序无关、稳定 |
| `original_path` | str | 相对 `--input` 的 POSIX 路径 |
| `archived_path` | str\|null | 相对 `<out>/archive/` 的目标；`skupped/deduped/error` 时为 `null` |
| `sha256` | str\|null | 源文件内容哈希（超大/不可读时为 `null`） |
| `size` | int | 字节数 |
| `mtime` | str | ISO-8601 UTC（`copy2` 保留同一 mtime） |
| `ext` | str | 小写扩展名（含点） |
| `mime_guess` | str | 扩展名表 + 魔数校正（`%PDF`→`application/pdf`，`PK\x03\x04`→zip 等） |
| `role` | str | 见 §4 枚举 |
| `role_evidence` | str | `filename-pattern:<命中词> -> <role> (<位置>)` / `extension:<ext>` / `unknown` |
| `duplicate_group` | str\|null | `D01…`；同组即同一内容 |
| `duplicate_basis` | str\|null | `sha256` / `normalized_text` / `size+prefix4k` |
| `duplicate_of` | str\|null | 组内保留的主副本 `original_path` |
| `version_group` | str\|null | `V01…` |
| `version_index` | int\|null | 组内定序下标（0=最旧） |
| `archive_status` | str | `archived` / `deduped` / `skipped` / `error` / `hash_mismatch` |
| `skip_reason` | str\|null | 见 §5 枚举 |
| `readable` / `mode` | bool / str | 权限探针结果 / `0o644` 形式 |
| `container` | str\|null | `zip` / `gzip` / `ooxml` / `zip-unreadable` |
| `container_member_count` | int | 容器成员数（≤500，超限截断） |
| `container_members_truncated` | bool | 容器成员/大小触及上限（对应 `uncertainty(kind=bounded_read)`） |
| `pdf_pages` | int\|null | PDF 页数（有界探测：前 2MB、上限 200；数不到为 `null`） |
| `pdf_pages_truncated` | bool | 页数被探测上限截断（是下界，不是精确值） |
| `metadata` | object | 见 §3；CSV 里以 `metadata_json` 列承载 |

## 3. metadata（每个字段都是 `{value, evidence}`）

固定 12 个键，**总是存在**（缺值写 `null`）：

`title, author, project, year, date, instrument, sample_id, version, keywords, notes, source, retention`

`evidence` 的四种合法形状：

| 形状 | 例 |
|---|---|
| 文件名 | `filename:2023-04-11_样品A_读数.csv@date:2023-04-11` |
| 正文 | `content:data/raw/analysis/结果汇总_v1.md#L3:作者: 张伟` |
| 伴随表 | `companion:meta/样品清单.csv#row2/负责人` |
| 路径段 | `path:报告/2023/深/层/目录/manuscript.md@year-segment:2023` |

无出处：`{"value": null, "evidence": "unknown"}`。**有值却没有出处视为 BUG**（`checks.C08` 会 FAIL）。

## 4. role 枚举

`raw_data`（原始数据/读数/导出）、`data_table`、`structured_data`、`scan`（扫描件）、
`supplement`（补充材料）、`manuscript`（稿件/正文）、`analysis_result`（分析/汇总/报告）、
`protocol`（方法/协议/SOP）、`figure`/`table`、`administrative_note`（版本说明/变更记录）、
`metadata_table`（清单/台账/索引）、`document`、`note`、`unclassified`。

推断顺序：**文件名命中 > 目录段命中 > 扩展名 > 正文标题特征**；同级取更长（更具体）的命中词。
每个 role 都带 `role_evidence`，不允许出现「无证据的领域标签」。

## 5. skip / error 原因枚举

`empty_file`、`permission_denied`、`stat_failed`、`read_failed`、`file_too_large_for_hash`、
`dir_permission_denied`、`walk_error`、`symlink_not_followed`（不进 files，进 `permissions.symlinks_not_followed`）、
写入侧 `error` + 原因字符串。

## 6. operations-log 动作枚举

| action | 何时 | dst |
|---|---|---|
| `copy` | 正常落库；`sha_before == sha_after` 自证 | 归档相对路径 |
| `rename` | 归档名冲突（同名不同内容）或规范化改名 | 归档相对路径 |
| `dedupe` | 同内容组内的非主副本，不重复归位 | `null` |
| `skip` | 空文件/无权限/超大/不可读 | `null` |
| `error` | 写入失败 | 尝试的目标路径 |

每条都必须有 `reason`（人可读、可核对），且 `sha_before`/`sha_after` 两列不得缺失（未知写 `null`）。

## 7. version_chain.json

```json
{
  "groups": [{
    "version_group": "V01",
    "family": "结果汇总",
    "order_source": "administrative_note | filename_version | mtime",
    "member_count": 2,
    "current": "<最新版本 original_path>",
    "oldest": "<最旧版本 original_path>",
    "chain": [{"original_path": "...", "version_index": 0, "mtime": "...", "sha256": "...", "declared_version": 1}],
    "links": [{
      "from": "<旧>", "to": "<新>",
      "supersedes": "<新>", "superseded_by": "<旧>",
      "basis": "administrative_note",
      "similarity": 0.5629,
      "note_evidence": "content:admin/版本说明.txt#L3:...",
      "diff_summary": {"bytes_before": 244, "bytes_after": 283, "bytes_delta": 39,
                       "lines_added": 4, "lines_removed": 4, "ratio": 0.6667,
                       "first_difference": {"old_line": 1, "new_line": 1,
                                            "old_excerpt": "...", "new_excerpt": "..."}}
    }],
    "low_similarity_links": [{"pair": ["<旧>", "<新>"], "similarity": 0.56, "note": "..."}]
  }],
  "conflicts": [{"version_group": "V01", "pair": ["<旧>", "<新>"],
                 "order_source": "administrative_note",
                 "reasons": ["mtime 与定序矛盾：..."], "resolution": "..."}],
  "cycles_detected": 0,
  "total_pairs": 1
}
```

- `chains` 单向（旧→新），边只在下标相邻处连，**构造即 DAG**；`cycles_detected` 是独立自证。
- `basis` 说明「谁定的序」，`note_evidence` 给出行政说明原文位置（无说明则 `null`）。
- `conflicts` 是**并列**信息，不覆盖 `links`：既给结论，也给矛盾。

## 8. result.json（平台契约）

顶层固定键：

| 键 | 说明 |
|---|---|
| `case_id` | 从 `case.json` 的 `case_id/challenge_id/id/task_id/slug/name` 依次取第一个非空；取不到用文件名主干 |
| `status` | `success` / `partial` / `failed`（判定规则见 §9） |
| `summary` | 一句话计数闭合摘要 |
| `checks` | `[{id, name, status: PASS\|FAIL, detail}]`，C01–C10，每条可独立重算 |
| `uncertainty` | `[{kind, detail, impact, how_to_resolve}]`，`kind` 见下表 |
| `output_contract` / `output_contract_fields` | 声明的契约键清单 + `declared/bound/unbound/source` |
| `metrics` | 计数闭合：扫描/归档/去重/跳过/错误/重复组/版本组/冲突/字节/root_hash/elapsed_ms/evidence 计数 |
| `evidence_map` | `{path, entry_count, confidence_histogram, sha256, how_to_verify}`（证据图摘要） |
| `steps` / `sources` / `notes` / `artifacts` / `skill` | 可复跑步骤、来源、边界说明、产物列表、入口 |

**契约键落位**（v0.2b 三级 + 部分映射 + 形状校验）：`contract.extract_contract_spec` 先做**归一化**——契约可以是
数组、对象、逗号/分号/顿号串、JSON 字符串、嵌套 `required/optional/deliverables`，一律拆成字段名（保序去重）
并尽量保留声明类型（`"ledger": "array"` / `{"name":"x","type":"object"}`）。随后逐字段：

| 级别 | 条件 | confidence | verified |
|---|---|---|---|
| `native` | 字段名与本包产物键同名 | 1.0 | conf≥0.85 且形状匹配 → true |
| `alias` | 命中别名表（`inventory/files/entries/ledger` → `inventory` 等） | 0.95；弱别名 `name/id/key/slug` → **0.60** | 弱别名一律 false |
| `semantic-partial` | 未知字段语义最近邻且 conf ≥ 0.42 | = token 加权覆盖率 × (0.70+0.30×top1/top2 边际) × 词形惩罚，**硬上限 0.75** | **一律 false** |
| `null-no-source` | 无候选（或最佳候选 < 0.42） | — | 值 `null`；候选与置信保留 |

- **形状校验**：声明类型（string/array/object/integer/boolean）与实际产物形状不兼容时，confidence 压到
  **≤ 0.40** 并标 `shape_mismatch=true`、`declared_type`/`actual_shape` 落位；`array` 声明对「对象内含数组」
  （如 `inventory.files`、`version_chain.groups`）视为兼容。
- **危险词护栏**：`integrity` 只有在字段名同时含 hash/checksum/manifest/digest 时才偏 `archive_manifest`；
  `provenance/origin` → `sources`（不是 `permissions`）。
- `output_contract_fields` 结构：
  `{declared[], bound{field:{bound_to,method,confidence,verified,declared_type,actual_shape,shape_mismatch,reason,note}},
  unbound[字段名], unbound_detail[{field,bound_to,method,confidence,candidates[],note}],
  binding_stats{native,alias,semantic,null,total,shape_mismatch,weak_alias,verified},
  contract_binding_summary{declared,bound_native,bound_alias,bound_semantic,shape_mismatch,weak_alias,verified,unbound},
  source, policy}`。
**任何启发式映射都不藏**：`unbound_detail` 同时收录「已部分映射但未验证」「弱别名」「形状不兼容」「写 null」四类记录。

`uncertainty.kind` 枚举：`input_error`、`scan_error`、`access_denied`、`symlink`、
`duplicate_group`、`name_collision`、`container_not_extracted`、`version_conflict`、
`near_dup_ambiguous`、`version_note_unresolved`、`missing_contract`、`bounded_read`、`runtime_error`。

## 8b. evidence-map.json（v0.2 证据图）

每条关键结论（落库副本、重复组、版本边、有值元数据、跳过/容器、契约落位、root_hash）绑一组指针：

```json
{"evidence_id": "EV0001", "kind": "copy", "claim": "源 X 已复制为 archive/Y，sha 一致",
 "confidence": "high", "verified": true, "artifact": "inventory.json",
 "evidence": [{"file": "data/raw/a.csv", "root": "input", "sha256": "<64hex>",
               "locator": "bytes:0-<64hex>", "locator_type": "byte_range", "excerpt": "…"}]}
```

- `root` ∈ `input` / `out` / `case`，`file` 相对该根；`sha256` 是**取证据时**的文件内容哈希；
- `locator` 语法：`L<n>` / `L<n>-<m>`（行）、`row<n>/<col>`（伴随表）、`bytes:0-<n|hash>`、
  `sha256:<hex>`、`field:<json-path>`、`name:<命中>`、`path-seg:<值>`；
- 顶层含 `entry_count`、`confidence_histogram`、`kind_histogram`、`unverified_entries`、
  `truncated`（条数上限 500）与 `how_to_verify`；
- 复核：`python3 scripts/verify_evidence.py --out <out> --input <in> --case <case.json>`
  逐条重算 sha256 并检查 locator 在界内；`0=PASS / 3=FAIL`。**篡改任一指针必须 FAIL**。

## 9. checks（C01–C11）与 status 规则

| id | 判据 |
|---|---|
| C01 | 扫描到 ≥1 文件且 case.json 可读 |
| C02 | `archive/` 存在且有归档文件（`archived > 0`） |
| C03 | 所有 `copy` 操作 `sha_before == sha_after`，且无 `hash_mismatch` |
| C04 | `inventory` 条数 == 扫描文件数（skip/dedupe 也算） |
| C05 | 每个重复组都有 `basis`（内容依据），同名不同内容未被合并 |
| C06 | `cycles_detected == 0` |
| C07 | 每个扫描文件都在 `operations-log` 里出现（不静默） |
| C08 | 没有任何「有值但 evidence=unknown」的元数据字段 |
| C09 | 重算归档 `root_hash` 与 `archive_manifest.json` 一致 |
| C10 | `output_contract` 解析成功（或 case 本身不可读，已在 uncertainty 说明） |
| C11 | `evidence-map.json` 非空，且每条证据都带 `file+locator`（sha256 除不可哈希的 skip 源外必须存在；可被 verify_evidence 复算） |

`status`（由 C01–C10 的输入决定，C11 是自证项）：

- `failed`：case.json 不可读，或扫描到 0 个文件；
- `partial`：有 skip / 不可读 / error / hash_mismatch / 版本冲突 / 契约缺失（**诚实的部分完成**）；
- `success`：以上都没有（重复与去重是正常产物，不算 partial；容器未解压写 uncertainty 但不降级）。

退出码：`archive_repair.py` 恒 0（`partial` 也是 0）；两个 verify 脚本 `0=PASS / 3=FAIL / 2=读不到`。

---

## v0.2c 新增/变更字段

| 字段 | 位置 | 含义 |
|---|---|---|
| `layout_convention.source` | result.json | 约定出处：`case.json#field:layout` / `task.md#L<n>` / `builtin-default` |
| `layout_convention.kind` | result.json | `template` / `key-value` / `natural-language` / `default` |
| `layout_convention.pattern` | result.json | 生效的目录+命名模式（如 `year/type::<name>`） |
| `layout_convention.evidence` | result.json | `{file, locator, excerpt}`（可回原文核对） |
| `layout_convention.candidates` | result.json | 所有候选约定及 confidence（证明不是只挑一个） |
| `layout_convention.per_file_applied` | result.json | 行政表逐文件路径是否被采用（v0.2c 默认 `false`，只登记） |
| `layout_convention.verification` | result.json | `C12` 自证：`{checked, failures, detail}` |
| `inventory.csv:hash_mode` | 产物 | `full` \| `sampled`（>512MB 采样指纹） |
| `inventory.csv:norm_key` | 产物 | 归一化文本哈希前 16 位（近重复判据，可复算） |
| `archive_manifest.hash_mode` | 产物 | 每条的哈希口径；`root_hash` 仍按 sha 串计算 |
| `operations-log:action=skip_identical` | 产物 | `--resume` 下「目标已存在且同哈希」的动作 |
| `metrics.resume_skipped_files` | result.json | 本次续跑跳过数 |
| `metrics.sampled_hash_files` | result.json | 采样哈希文件数 |
| `metrics.near_dup_candidates` | result.json | 高度相似对数量（提示，不合并） |
| `version_chain.links[].diff_summary.hunks[]` | version_chain.json | 有界行级差异（≤5 段，行号区间+摘录） |
| `version_chain.links[].diff_summary.normalized_equal` | version_chain.json | 差异是否仅为空白/页码/大小写 |
| `version_chain.near_dup_candidates[]` | version_chain.json | 同族相似度 ≥0.85 的对（`similarity`/`norm_equal`） |
| `uncertainty[kind=sampled_hash]` | result.json | 采样哈希的边界声明（不声称字节相同） |
| `uncertainty[kind=near_dup_candidate]` | result.json | 高度相似但未合并的提示 |
| `uncertainty[kind=layout_fallback]` | result.json | 未解析到约定、退回内置规范 |

**C12（仅显式约定时产出）**：对每个已归档文件按 `layout_convention.pattern` 重算目标路径，
与 `archive/<path>` 比对；同名冲突的 `__<sha8>` 后缀算通过。任一条不符 → `C12 FAIL` 且 `status=partial`。
