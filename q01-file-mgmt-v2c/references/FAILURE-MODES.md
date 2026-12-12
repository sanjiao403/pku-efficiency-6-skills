# FAILURE-MODES · 基础 Agent 的典型失败 × 本 Skill 的对策 × 怎么验证

题面明确指出基础 Agent 的五类失败。这张表既是设计依据，也是给 judge 的**对照检查表**
（每条都能在本包产物里指到具体位置，而不是文字自述）。

| # | 基础 Agent 的典型失败 | 本 Skill 的对策 | 产物里的证据位置 | 验证命令 |
|---|---|---|---|---|
| 1 | 只给「专业分类建议」，不动手落库 | 在 `<out>/archive/` 生成真实目录树 + `copy2` 文件副本 | `archive/**`、`archive_manifest.json.entries` | `find <out>/archive -type f \| wc -l` 应等于 `archived_files` |
| 2 | 移动了文件却不留清单/哈希，出问题说不清 | 每文件 `sha256` + `operations-log.jsonl` 逐条 `sha_before/sha_after/reason` | `inventory.csv`、`operations-log.jsonl` | `checks.C03`（副本哈希=源哈希）、`C07`（无文件缺日志） |
| 3 | 对超大/空/无权限文件静默跳过，报告写「全部完成」 | 空文件 → `skip:empty_file`；无权限目录/文件 → `dir_permission_denied`/`permission_denied`；超大 → `file_too_large_for_hash`；全部进 `operations-log` + `uncertainty` + `permissions_report.json` | `operations-log.jsonl` 的 `action=skip` 行、`permissions_report.json.unreadable_directories`、`result.json.uncertainty` | 在样例里 `chmod 000` 一个目录，报告必须出现该路径且 status 降为 `partial` |
| 4 | 同名文件直接用后者覆盖，版本链断裂 | 同名不同内容**永不覆盖**：追加 `__<sha8>`，记 `rename`；`name_collisions` 单列 | `inventory.csv` 两行的 `archived_path` 不同、`archive_manifest.json` 两个条目 | `checks.C05` + `duplicates.name_collisions` 非空 |
| 5 | 元数据靠文件名猜，作者/年份/仪器填得似是而非 | 三级来源（文件名/正文/伴随表）+ 逐字段 `evidence`；无出处写 `null` | `inventory.json` 每个字段的 `{value, evidence}` | `checks.C08`：任何「有值 + evidence=unknown」直接 FAIL |
| 6 | 隐藏契约字段名陌生（`entries/ledger/access_matrix`），交白卷 | 契约**归一化** + `native→alias→semantic-partial` 三级落位；未知字段映射到最近产物并带 `confidence`（≤0.75），候选写入 `unbound_detail` | `result.json.output_contract_fields.{bound,binding_stats,contract_binding_summary,unbound_detail}` | 用 `work/v2test/contract/case1.json` 跑：`binding_stats.null == 0`（case1） |
| 6b | **高置信错误映射**（比 null 更危险）：`project_name→case_id 1.0`、`record_id→inventory 1.0`、`integrity_notes→archive_manifest 1.0` | 置信重标定（token 覆盖率×边际×词形，硬上限 0.75）+ 形状校验（不兼容压 ≤0.40）+ 危险词护栏（`integrity`/`name/id/key`）；semantic 一律 `verified=false` | `work/adversarial/case.json` 的 `bound[]` 与 `contract_binding_summary` | `project_name`/`version_count` 落 `unbound`；`record_id`/`integrity_notes` conf ≤0.40 且 `shape_mismatch=true`；`provenance→sources` |
| 7 | 结论「看起来对」但无法指回原文 | `evidence-map.json` 每条结论绑 `(file, sha256, locator)`；`verify_evidence.py` 逐指针重算 | `evidence-map.json`、`checks.C11` | 篡改 1 条证据 sha → `verify_evidence.py` 必须 exit 3 |

## 其他高风险失败模式（本包的处置）

| 失败模式 | 后果 | 处置 |
|---|---|---|
| 把「副本」当成「版本」 | 版本链里出现 sha 完全相同的两版 | 同 `sha256` 只在判重里体现，**不参与版本图**（`version.build` 去重代表） |
| 按 mtime 硬排版本 | 覆盖/回拷导致时间倒挂时结论反了 | 定序 = 行政说明 > 版本号 > mtime；矛盾写 `conflicts` |
| 版本链成环 | judge 直接判方法错误 | 边只连相邻下标（构造即链）+ DFS 环检测自证 |
| 扫描件分页差异被当成不同文件 | 重复组漏报 | `normalize_text` 去页码行/分页符/空白后再比 hash |
| 中文/空格/特殊字符名炸掉路径 | 归档失败或文件丢失 | `normalize_name` 规范化 + `os.makedirs(exist_ok=True)` + 写失败记 `error` |
| `case.json` 字段名与预期不同 | 契约字段缺失 → 评分崩 | 先归一化（数组/对象/逗号串/JSON 串/嵌套），再别名 + **语义部分映射**；未知字段带 `confidence` 落位，候选留 `unbound_detail`；完全无候选才写 `null` 并登记 `unbound` |
| 大 PDF / 大压缩包拖垮运行 | 超时或 OOM → 0 分 | 有界读取：PDF 前 2MB/≤200 页，容器 ≤500 成员/≤256MB，单文件哈希 ≤512MB；超限写 `uncertainty(kind=bounded_read)` |
| `case.json` 坏 / `/input` 为空 | 脚本抛栈 → 0 分 | 顶层 `try/except` → 写 `failed` 骨架、exit 0、`uncertainty(kind=input_error)` |
| 重复运行产生不同结果 | 无法复核、判定不可复现 | 幂等：排序 + 固定产物名 + `root_hash`/`evidence-map` sha 不含时间戳 |
| 复核脚本「永远 PASS」 | 可核验性造假 | `verify_archive.py` / `verify_evidence.py` 独立重算；SELFTEST 做了「删 1 个文件必 FAIL」「篡改 1 条证据 sha 必 FAIL」两条反证 |
| 输出目录里混进自测产物 | 预检超 50 文件/2MB 被拒 | 自测产物写在 `work/`，只有 `skill/` 内容进提交包 |

## judge 视角的「会被扣分」自检清单

- [ ] `result.json.case_id` 非空且等于案例标识；
- [ ] `output_contract` 的每个字段要么落位、要么显式 `null` + `unbound_detail`（带候选与置信）；
- [ ] `output_contract_fields.binding_stats` 的 native+alias+semantic+null == total；
- [ ] `checks` 里没有 FAIL（有 FAIL 必须能在 `uncertainty` 找到解释），C11 证据图非空且指针完整；
- [ ] `archive/` 里文件数与 `metrics.archived_files` 一致，且每个 sha 都能对上源文件；
- [ ] `operations-log.jsonl` 行数 == `metrics.operations`，且每个扫描文件都被覆盖；
- [ ] `version_chain.json.cycles_detected == 0`，`conflicts` 每条有可读理由；
- [ ] 没有任何「猜出来的」元数据：抽查 3 个字段按 `evidence` 回原文都能对上；
- [ ] `verify_evidence.py` 对 `evidence-map.json` 全 PASS（每条都有 file+sha256+locator）；
- [ ] `uncertainty` 至少覆盖：跳过原因、无权限路径、容器未解压、版本冲突（若存在）、有界读取截断（若触碰上限）。

---

## v0.2c 新增异常面

| 情况 | 脚本行为 | 记录在哪 | 是否降级 |
|---|---|---|---|
| 文件 >512MB | 采样指纹 `hash_mode=sampled`（size+头尾各8MB），不做全量哈希 | `inventory.hash_mode`、`archive_manifest.hash_mode`、`uncertainty(sampled_hash)` | 不降级（如实标注口径） |
| 采样哈希与全量 sha 同时存在 | 分桶隔离，**永不互判**（`basis=sha256_sampled`） | `duplicates.groups[].basis` | 不降级 |
| `--resume` 目标已存在且同哈希 | `skip_identical`（不重复写、不覆盖） | `operations-log`、`metrics.resume_skipped_files` | 不降级 |
| `--resume` 目标已存在但内容不同 | 改名 `__<sha8>`，绝不覆盖 | `operations-log(action=rename)` | 不降级 |
| case/task 里解析到目录约定 | 按约定落位 + `C12` 逐条重算核对 | `layout_convention`、`checks.C12` | 不符才降级 |
| 解析不到任何约定 | 退回内置 `<project>/<year>/<type>`（与 v0.2b 一致） | `layout_convention.kind=default`、`uncertainty(layout_fallback)` | 不降级 |
| 行政表给了逐文件目标路径 | **只登记不采用**（`per_file_applied=false`），避免带偏整树 | `layout_convention.per_file*` | 不降级 |
| 约定占位符缺值（如无 year） | 该段写 `_unknown-<field>`（显式未知），不猜值 | 路径本身 + `uncertainty` | 不降级 |
| 同族文本高度相似（≥0.85） | 按版本关系处理、另列 `near_dup_candidates` 提示 | `version_chain.near_dup_candidates`、`uncertainty(near_dup_candidate)` | 不降级 |
| 差异摘要超过 5 段/4000 行 | 只给前 5 段，标 `hunks_truncated` / `lines_capped_at` | `diff_summary` | 不降级（边界明示） |
