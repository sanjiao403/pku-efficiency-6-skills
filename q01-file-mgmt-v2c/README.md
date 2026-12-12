# 科研资料库与文件管理 · research-archive-repair（v0.2）

> 效率赛 6 期（efficiency-6）· challenge `challenge-2bfd9194`（科研资料库与文件管理）
> 形态：**单命令 stdlib 脚本 + 可独立复核的归档 + 证据图 + 可交接的清单**
> 一句话：把一批真实、脏、带版本的科研文件**真正落库**，按内容判重、按证据判版本、按出处写元数据，
> 并留下「归档账 + 证据图」两套能被第三方逐字节重算的记录。

**先读**：[`SKILL.md`](SKILL.md)（§0 四条命令照抄即可）→ [`references/OUTPUT-CONTRACT.md`](references/OUTPUT-CONTRACT.md)（字段字典）
→ [`references/METHOD.md`](references/METHOD.md)（判重/版本策略）→ [`SUBMISSION.md`](SUBMISSION.md)（好任务/好作品/好效果）。

---

## 1. 3 分钟跑通（合成样例，非官方结果）

```bash
# 0) 需要一个输入目录：input/case.json + 若干真实文件
#    （形状见 examples/example-case.json / examples/example-command.md）
# 1) 落库（扫描 → 判重 → 版本 → 复制 → 清单/日志/报告/证据图）
python3 scripts/archive_repair.py --case input/case.json --input input --out app/output --work app/work

# 2) 看结果（脚本最后两行就是标准摘要，原样贴进答复）
#    status=<...> checks=<PASS>/<总>
#    evidence=<条数> (high=/medium=/low=) map=evidence-map.json sha256=<前16位>

# 3) 独立复核（重算 sha256 / root_hash / 缺失 / 多余 / inventory 回查 + 证据图全部指针）
python3 scripts/verify_archive.py --out app/output      # PASS=0，FAIL=3
python3 scripts/verify_evidence.py --out app/output --input input --case input/case.json   # PASS=0，FAIL=3
```

例外情况只有两类，都写进了 `SKILL.md` 的判断树：输入不可读（写 `failed` 骨架、exit 0）、
复核 FAIL（按 evidence 定位 → 改参数/规则 → 带 `--revision-note` 重跑）。

## 2. 这个包解决什么

题面点名基础 Agent 的五个典型失败，本包逐条给了**可核对的**对策（详见 [`references/FAILURE-MODES.md`](references/FAILURE-MODES.md)）：

| 失败 | 对策（产物里的位置） |
|---|---|
| 只给分类建议、不动手 | `<out>/archive/<project>/<year>/<type>/<name>` 里是**真实文件副本**（`archive_manifest.json` 逐条 sha） |
| 动了文件不留账 | `operations-log.jsonl` 每条 `action/src/dst/sha_before/sha_after/reason` |
| 静默跳过难处理文件 | 空/无权限/超大/容器/冲突 → `skip`/`uncertainty`/`permissions_report.json`，**不漏** |
| 同名覆盖导致版本链断裂 | 同名不同内容**永不覆盖**：`__<sha8>` + `rename` + `name_collisions` |
| 元数据靠猜 | 每字段 `{value, evidence}`，三级来源（文件名/正文/伴随表），无出处 `null` |
| 契约字段名陌生就交白卷 | `output_contract` 归一化后 `native→alias→semantic-partial` 三级落位；semantic 置信 **≤0.75 且一律 verified=false**，形状不兼容压 ≤0.40，候选留在 `unbound_detail`（不编造、更不制造高置信错误映射） |
| 结论无法复核 | `evidence-map.json` 每条结论绑 `(file, sha256, locator)`；`verify_evidence.py` 逐指针重算，篡改必 FAIL |

## 3. 包结构

```text
SKILL.md                     入口（触发词、最短路径、判断树、两轮复核、两行摘要）
scripts/archive_repair.py    单命令：扫描→判重→版本→落库→出账→证据图→result.json
scripts/verify_archive.py    独立复核：重算 sha/root_hash/缺失/多余/inventory 回查
scripts/verify_evidence.py   独立复核：证据图逐指针重算 sha256 + locator 界内检查
scripts/arclib/              ingest / dedupe / version / metadata / emit / contract / evidence 七个模块
references/                  OUTPUT-CONTRACT（字段字典 + 契约映射策略 + evidence-map 语法）· METHOD · FAILURE-MODES
examples/                    合成最小示例（case + 命令与示意输出，明确标注非官方）
SUBMISSION.md                好任务 / 好作品 / 好效果
GITHUB_URL.txt               公开作品链接（第一行）
```

## 4. 硬约束（已遵守）

- 纯 Python 标准库；**不联网**、不装包、不调用模型；
- 单案例**秒级**（合成 10 文件 ≈ 0.2s，620 成员 zip + 300 页 PDF 合计 < 1s），适配评测器 900s / 3 案例 × 3 重复；
- **幂等**：同输入同输出，`root_hash` 与 `evidence-map.json` 的 sha256 都不含时间戳；重跑只清自己产出的文件；
- **退出码**：`archive_repair.py` 恒 0（含 `failed` 骨架、`partial`）；verify 脚本 `0=PASS / 3=FAIL / 2=读不到`；
- **有界读取**：PDF ≤2MB/≤200 页、容器 ≤500 成员/≤256MB、单文件哈希 ≤512MB，超限写 `uncertainty(bounded_read)`；
- 源目录**只读**：只 `copy2`，从不 move/delete；
- 全部产物为 UTF-8 文本（无二进制提交物）。

## v0.2c 变更（相对 v0.2b，默认行为保持不变）

- **A 目录约定自适应**：解析 `case.json`/`task.md`/行政表里的归档约定，**有显式约定才覆盖**，
  否则完全沿用内置 `<project>/<year>/<type>`；依据、候选、confidence 与 `C12` 自证写进
  `result.json.layout_convention`（`source`/`evidence` 可回原文核对）。
- **B 近重复升级**：版本对差异摘要升级为**有界行级 hunk**（行号区间+摘录，≤5 段）+
  `normalized_equal`；同族高度相似对单列 `near_dup_candidates` 提示，不擅自合并。
- **超大文件采样哈希**：>512MB 用 `sha256(size+头8MB+尾8MB)`，全链路标 `hash_mode=sampled`
  并写 `uncertainty(sampled_hash)`，**不声称**字节相同；复核脚本按声明口径重算。
- **`--resume` 幂等续跑**：同哈希目标 `skip_identical`，不重复写、不覆盖。
- 一致性细节：缺值目录段统一为 `_unknown-<field>`（v0.2b 里 year 段写作 `unknown-year`，
  现与 `_unknown-project` 统一；同输入只影响该段的字面名）。
- 文件数 21 / 273KB，仍纯 stdlib、无网、单案例 < 0.5s。
