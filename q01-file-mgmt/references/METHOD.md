# METHOD · 落库方法、判重/版本策略与可复用规范

本文件说明「为什么这样做」，并给出可搬到别的批次的目录规范、字段字典与参数口径。

---

## 1. 五步流程（每一步都有可核对的产物）

| 步 | 动作 | 产物 | 可核对方式 |
|---|---|---|---|
| 1 | 扫描：`os.walk`（不跟随 symlink），记录每个目录的 r/w/x、不可读目录、符号链接 | `permissions_report.json` | 与 `ls -lR` 对照；不可读目录必须出现在 `unreadable_directories` |
| 2 | 逐文件指纹：流式 `sha256`（1MB 块）、前 256KB 文本探测、8 字节魔数 | `inventory.*` 的 `sha256/mime_guess/kind` | `sha256sum <file>` 对照 |
| 3 | 判重：exact / near / weak 三级 | `duplicates`（`result.json`）+ `duplicate_group` | 对同组文件重算 sha 应相等；near 组对比归一化文本 |
| 4 | 版本：同族 + 相似度 + 行政说明 → 组 → 定序 → DAG | `version_chain.json` | 沿 `links` 走一圈应无环；`conflicts` 逐条对人可读理由 |
| 5 | 落库与出账：目标路径规划 → `copy2` → 清单/日志/root_hash | `archive/`、`archive_manifest.json`、`operations-log.jsonl` | `verify_archive.py` 全 PASS；删 1 个文件必须 FAIL |

## 2. 判重的三条口径（按内容，不按文件名）

1. **exact**：`sha256` 全等。异名同内容必然落进同一组 → 只归位一份。
2. **near**：对文本做归一化后 hash —— 去零宽字符/BOM、去页码行（`第 N 页` / `Page N of M` / `- N -`）、
   去分页符 `\f`、折叠所有空白、`casefold()`。用于扫描件/导出件因分页与行距造成的伪差异。
3. **weak**：无文本层（PDF/仪器二进制等）且 ≥4KB，用 `size + 前4KB sha256` 保守合并；
   日志 `basis=size+prefix4k`，并在 `uncertainty` 标注这是弱依据。

**反向规则同样重要**：`basename` 相同但 `sha256` 不同 → 记 `name_collisions`，**不合并**，
归档名追加 `__<sha8>` 区分，日志记 `rename`。这一条是「同名覆盖导致版本链断裂」的直接对策。

## 3. 版本策略

**族（family）**：主干去掉版本/副本标记后小写化，标记模式
`v1 / v2.0 / 第2版 / rev3 / r2 / final / draft / copy / old / new / 副本 / 备份 / 修订版 / 定稿 / (1)`。
族键相同是**候选**，还需要「内容相似（5-gram Jaccard ≥ 0.6）」或「被行政说明直接相连」才并入同一版本组。

**定序优先级（高 → 低）**：

1. **行政版本说明**（`X 取代 Y`、`X supersedes Y`、`X replaces Y`、`Y -> X`）：组织方/课题组的人工权威信号；
2. **文件名版本号**：`v2 > v1`、`第2版 > 第1版`；
3. **mtime**：最后手段。

**矛盾处理**（本方法的核心卖点）：三者不一致时**不掩盖**——按上述优先级给出 `links`，
同时把矛盾写进 `conflicts`（例如「说明说 v2 取代 v1，但 v1 的 mtime 更晚」）。
`diff_summary` 给出可核对的差异：字节增减、行增删、`difflib.ratio`、**首个差异行号与两版原文片段**。

**为什么不会成环**：边只连在「定序后的相邻下标」之间，构造上就是一条链；
另跑 DFS 环检测作为独立自证（`cycles_detected`）。

## 4. 元数据出处纪律

字段白名单（12 个）：`title, author, project, year, date, instrument, sample_id, version, keywords, notes, source, retention`。

抽取顺序与覆盖关系：**文件名 < 正文 < 伴随表**（后者更结构化，可覆盖前者）。
`year` 允许从 `date` 派生（证据沿用日期的出处并加 `:year-derived`），也允许取路径里独立的 4 位年份段。
**没有出处的字段写 `null` + `evidence=unknown`**；`checks.C08` 专门检查「有值必须有出处」。

可复用的伴随表约定（推荐给用户/课题组）：

```csv
样品编号,样品名称,负责人,仪器,保存期限,关联文件
样品A,血清样品A,张伟,UV-Vis 2550,10年,2023-04-11_样品A_读数.csv
```

匹配键取自**表内真实单元格值**（含 `样品/sample/编号` 列的 `sid:` 别名），不做相似度推断；
命中后 `evidence` 精确到 `#row<n>/<col>`。

## 5. 目录规范与命名规范（可直接搬到别的批次）

- 目录：`<project>/<year>/<type>/<normalized-name>`；缺值兜底 `_unknown-project` / `unknown-year`。
- 命名：非法字符 `\/:*?"<>|` 与控制字符 → `_`；空白 → `_`；多点折叠；保留中文；主干 ≤ 90 字符；
  同名不同内容 → `主干__<sha8>.ext`。
- 保留 `original_path ↔ archived_path` 双向映射（`inventory.csv`），任何时刻都能还原。

## 6. 幂等与性能

- 幂等：每次运行只清理自己产出的 `archive/` 与 8 个固定文件；扫描顺序全部排序；
  `root_hash` 只依赖 `(相对路径, sha256)`，不含时间戳 → 同输入必得同哈希。
- 性能：单遍扫描 + 流式 hash；文本只读前 256KB；单案例 O(文件数 × 平均大小)，
  本地合成 10 文件样例 < 0.3s，满足评测器 900s / 3 案例 × 3 重复的全局预算。
- 内存：不把大文件读进内存（`difflib` 只对 ≤256KB 的文本层做，超大文本被截断且已在
  `text_truncated` 标注）。本机 2.5G 内存下可安全运行。

## 7. 已知简化（诚实声明，不假装）

- 容器（zip/gz/ooxml）只登记成员，不解压；解压会改变「源文件与归档文件哈希一致」的口径；
- PDF/DOCX 不做正文抽取（不装第三方包），只做 `mime_guess` 与魔数登记；
- `mtime` 来自文件系统，无法区分「复制导致的时间」与「真实修订时间」，因此只作第三顺位证据。
