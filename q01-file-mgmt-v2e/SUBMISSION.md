# SUBMISSION · 科研资料库与文件管理（challenge-2bfd9194）

> 效率赛 6 期（efficiency-6）· 作品名 `research-archive-repair` · 形态：单命令 stdlib 脚本 + 可独立复核的归档账
> 本文件只写作品本身；正式测试结果由平台生成，本文不声称任何平台分数。

## 一、好任务：它解决什么真实问题，为什么值得做

科研课题结题要把几百个文件交给合作方，里面混着仪器原始数据、扫描件、补充材料、旧版分析稿和改过名的备份；
目录按人、按时间、按项目各建一套，元数据只存在于某个人的记忆里。真正的困难不是「把文件拖进文件夹」，
而是**让这批资料半年后还能被找到、被信任、被交接**。

现有 Agent 在这个场景的失败很具体：能给一份看起来很专业的分类建议却不动手落库；能移动文件但不留清单与哈希，
出了错说不清动了哪些；对超大文件、深层目录、中文名、无权限目录静默跳过却报告「全部完成」；
遇到同名文件直接用后者覆盖，版本链断裂；元数据靠文件名猜，作者/年份/仪器填得似是而非。

所以这道题值得做的点不是「整理得多整齐」，而是三件**可被检查**的事：目录树与清单是否与约定一致；
重复与版本关系是否按**内容**而不是文件名判断；整个过程能否被他人按记录复跑并核对。
本作品只做这一小段，但把这一段做成了可核验、可交接、可复用的最小成果。

## 二、好作品：怎么用、关键流程、输入输出、适用条件

**怎么用（两条命令）**

```bash
python3 scripts/archive_repair.py --case /input/case.json --input /input --out /app/output --work /app/work
python3 scripts/verify_archive.py --out /app/output        # PASS=0 / FAIL=3
```

**关键流程（8 步，全部落成产物）**

1. **扫描**：`os.walk` 不跟随 symlink，记录每个目录的 r/w/x、不可读目录、符号链接（`permissions_report.json`）；
2. **指纹**：流式 `sha256`（1MB 块）+ 前 256KB 文本探测 + 8 字节魔数 → `kind/mime_guess`；
3. **判重（按内容）**：`sha256` 全等 = exact；文本归一化（去页码行/分页符/零宽字符、折叠空白、忽略大小写）后 hash 相同 = near；
   无文本层且 ≥4KB 用 `size + 前4KB sha256` 弱指纹。**异名同内容合并，同名不同内容绝不合并**；
4. **版本链**：同族（去掉 `v1/第2版/rev3/final/副本/备份` 等标记的主干）+ 内容相似（5-gram Jaccard ≥0.6），
   或由**行政版本说明**（`X 取代 Y`）直接相连 → 版本组；组内定序 **行政说明 > 文件名版本号 > mtime**；
   三者矛盾不掩盖，写进 `conflicts`；边只连相邻下标（构造即 DAG）+ DFS 环检测自证；
   每对给 `diff_summary`（字节增减/行增删/`difflib.ratio`/**首个差异行号与两版原文片段**）；
5. **元数据（带出处）**：三级来源 文件名 / 正文 key:value 与标题 / 伴随表（按真实单元格值匹配，
   含 `样品/sample` 列的 `sid:` 别名）；每个字段 `{value, evidence}`，证据形如
   `filename:…@date:…`、`content:<路径>#L3:作者: 张伟`、`companion:<表>#row2/负责人`；无出处 `null` + `unknown`；
6. **真落库**：`<out>/archive/<project>/<year>/<type>/<normalized-name>`，`copy2` 保留 mtime，
   同名不同内容追加 `__<sha8>`，写失败记 `error`；
7. **出账**：`inventory.csv/json`、`operations-log.jsonl`（`copy|skip|dedupe|rename|error` + `sha_before/sha_after/reason`）、
   `permissions_report.json`、`archive_manifest.json`（`root_hash` + 逐条 sha）、`ARCHIVE-README.md`（复核与恢复步骤）；
8. **自证与复核**：`result.json.checks` C01–C11 每条可独立重算；`verify_archive.py` 重算 sha/root_hash/缺失/多余/inventory 回查；
   同时把每条关键结论绑 `(file, sha256, locator)` 落成 `evidence-map.json`，由 `verify_evidence.py` 逐指针重算。

**契约覆盖（v0.2 重点）**：`output_contract` 先**归一化**（数组 / 对象 / 逗号分号顿号串 / JSON 字符串 / 嵌套
`required/optional/deliverables`），再三级落位：同名 `native` → 别名 `alias`（`files/entries/ledger → inventory` 等）
→ **语义最近邻 `semantic-partial`**（未知字段按 token 加权覆盖率 × top1/top2 边际 × 词形惩罚映射到最接近的产物，
`confidence` **硬上限 0.75** 且 **一律 `verified=false`**）。声明类型与实际产物形状不兼容时压到 **≤0.40** 并标
`shape_mismatch`；弱别名（`name/id/key`）降到 0.60；危险词有护栏（`integrity` 无 hash/checksum 上下文不指向 `archive_manifest`，
`provenance→sources`）。映射不到的键仍存在、值为 `null`；**所有启发式映射与候选**都保留在
`output_contract_fields.unbound_detail[]`（含 `confidence`、`candidates`、`note`），计数写入 `contract_binding_summary`，
既尽量覆盖契约字段，又**不制造高置信错误映射**。

**输入 / 输出**

- 输入：`case.json`（结构自适应：`output_contract` 支持数组/对象/逗号串/JSON 串/嵌套，字段名不写死）+ 一批真实文件；
- 输出：上述 8 类产物 + `result.json`（`case_id` + `output_contract` **全部字段** + `status` + `checks` + `uncertainty` + `evidence_map`）；
- 契约字段逐键有落位记录，语义映射不到的键**仍然存在**、值为 `null`，并在 `unbound_detail` 保留候选与置信说明「无对应证据，未编造」；
- 跑完脚本最后两行固定输出 `status=… checks=…` 与 `evidence=…`，可直接贴进交付答复。

**适用条件与边界**

- 适用：本地可读的常规科研文件批次（文本/表格/PDF 等二进制、中文与特殊字符名、深层目录、副本与多版本并存）；
- 只登记不处理：容器（zip/gz/ooxml）只记成员不解压；PDF/DOCX 不抽正文（不装包）；加密/专用仪器格式登记为 `uncertainty`；
- 不做：改写或删除源文件、猜测缺失元数据、给「哪份结论才对」的科学判断（只给版本关系与差异）；
- 运行约束：纯标准库、不联网、单案例秒级、幂等、退出码恒 0（坏输入写 `failed` 骨架）。

## 三、好效果：有无对比、效果如何、边界在哪

说明：平台的白板对照与正式案例结果由平台生成，本文**不声称**任何平台分数或官方对照数字。
下面给出的是可在本地复现的对照口径与本包的实测数字（合成样例，非官方）。

**对照口径（同一输入、同一权限、同一次运行）**

| 环节 | 基础 Agent 的常见行为 | 本包的行为 | 可复核的差别 |
|---|---|---|---|
| 落库 | 输出分类建议 | 真实复制 7 个文件到 `archive/`，逐条 sha 自证 | `archive_manifest.json` 条目数 = `metrics.archived_files` |
| 判重 | 按文件名/肉眼判 | 1 组 exact（sha 全等）+ 1 组 near（归一化文本相同）+ 1 组同名不同内容**未合并** | `duplicates.groups[].basis` + `name_collisions` |
| 版本 | 按 mtime 排或直接覆盖 | `V01` 版本链 1 条边，`basis=administrative_note`，带 `diff_summary`；mtime 矛盾写 `conflicts` | `version_chain.json` + `cycles_detected=0` |
| 元数据 | 猜作者/年份/仪器 | 36 个字段有值且**全部有出处**；84 个无出处字段写 `null` | `checks.C08` PASS（有值必带 evidence） |
| 契约字段 | 陌生字段名写 `null` 了事 / 高置信错接 | 11 个陌生字段（`entries/checksums/access_matrix/audit_trail/lineage/dupe_clusters/…`）**100% 落位**，unknown 0；对抗契约下危险字段被正确降级：`project_name`/`version_count` → `null`，`record_id`/`integrity_notes` conf **0.40** 且 `shape_mismatch`，`provenance→sources` | `output_contract_fields.contract_binding_summary`（对抗集：native 1 / alias 4 / semantic 2 / shape_mismatch 2 / unbound 2） |
| 结论复核 | 无法复核 | 58 条结论 → `evidence-map.json` 70 个指针 `(_file, sha256, locator)`；篡改 1 条 sha 必 FAIL | `verify_evidence.py` 的 PASS/FAIL 与逐条 detail |
| 静默跳过 | 报告「全部完成」 | 空文件 `skip:empty_file`、`chmod 000` 目录进 `permissions_report.unreadable_directories`，status 降为 `partial` | `operations-log` + `uncertainty` |
| 可核验 | 无法复核 | `verify_archive.py` 独立重算 root_hash；**故意删 1 个归档文件必须 FAIL** | SELFTEST 里的反证输出 |

**本地实测（合成样例，见仓库 `work/SELFTEST.md`）**：3 个样例（脏库 10 文件 / 扁平小库 4 文件 + 容器 / 坏输入）
全部端到端跑通，单案例 < 0.3s，`checks` 全 PASS（坏输入按设计 FAIL 并 `status=failed`），
`verify_archive.py` 对正确归档 PASS、对删 1 文件 FAIL；`verify_evidence.py` 对 70 个证据指针全 PASS、对篡改 1 条 sha FAIL。
稳定性边界另做实测：300 页合成 PDF 只记 200 页并标 `bounded_read`，620 成员 zip 只列 500 个成员，合计 < 1s。

**效果边界**：本包提升的是「契约覆盖、可核验性与诚实性」，不是「科学结论正确性」；
语义部分映射是对字段**命名**的启发式对齐（带 confidence、可人工改判），不是对文件内容的编造；
它不会替用户判断哪份是正确版本，只把版本关系、差异与矛盾摆出来交给人工确认。

---

## v0.2e（在平台 70.0 的 v0.2b 底子上，只做一处修复）

**唯一改动（B1）**：`duplicates.name_collisions` 过去只按**原始 basename** 分组，
因此「原始名不同、但 `normalize_name()` 之后归档名相同」的冲突（`a  b.txt` vs `a_b.txt`）
不会进报告 —— 归档层本来就用 `__<sha8>` 防覆盖（**没有丢任何文件**），但报告层看不见这条冲突，
违反题面「重名冲突不许静默」。修复：按原始名 + 规范化名**两路**分组，冲突项新增
`kind`（`same_name` / `normalized_name`）与 `normalized_basename`，并给
`metrics.name_collisions` / `metrics.normalized_name_collisions` 计数。

**明确不含**（避免把已知掉分项带进来）：目录约定自适应（v0.3 67.0 / v0.2c 62.67 两次实测均低于 v0.2b）、
`--resume`、超大文件采样哈希、版本 diff 的 hunk 升级、`_unknown-<field>` 改名。
除 B1 外，判重阈值、目录、归档名、哈希、verify 行为与 v0.2b **逐行一致**。

验收：`preflight6.py` 11 PASS / 0 FAIL；`work-v2c/run_selftest.py --pkg pkg-v2e` 与
`--pkg pkg-v2` 结果**逐项相同**（v0.2c 特性项在两者上同样不适用）；对抗压测 `c8`（B1 验收用例）
由 FAIL 转 PASS；`pkg-v2 → pkg-v2e` 的 diff 仅落在 2 个 `.py` + 文档字段表。
