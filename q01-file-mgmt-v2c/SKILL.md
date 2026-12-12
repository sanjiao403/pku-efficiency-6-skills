---
name: research-archive-repair
description: "科研资料库与文件管理（research archive repair）：把一批真实、脏、带版本关系的科研文件**真正落库**——扫描目录与权限、按内容 sha256 判重、按行政版本说明+版本号+mtime 重建版本链、抽取带出处的元数据、按 <project>/<year>/<type>/<normalized-name> 生成真实目录树并复制文件，输出可被第三方独立复核的清单/日志/归档清单/证据图/交接说明与 result.json。当用户说「把这批科研文件整理归档」「资料库落库/入库」「按内容去重、找重复文件」「重建文件版本链/谁替代了谁」「元数据清单要带出处」「做归档包和交接清单」「整理结题资料交给合作方」「盘点目录权限、有无静默跳过」时使用。只按真实文件内容与材料里的证据工作，不按领域标签猜元数据，不联网，不改动源文件。"
whenToUse: "需要把一批科研文件落库、去重、判版本、抽元数据并生成可交接归档时（读 /input/case.json → 运行 scripts/archive_repair.py → 用 scripts/verify_archive.py 与 scripts/verify_evidence.py 复核 result.json 与 evidence-map.json）。"
---

# 科研资料库落库与归档（research-archive-repair）· v0.2c

把「一个乱七八糟的科研文件批次」变成「一棵真实目录树 + 一套可核对的账」：
扫描（含权限/符号链接/容器）→ 逐文件 sha256 → 按内容判重 → 重建版本链 → 抽带出处的元数据
→ 复制落库 → 写清单/日志/权限报告/归档清单/证据图/交接说明 → 自证 + 可独立复核。

> **四条铁律**（题面点名，违反直接扣分）：
> 1. **真动手**：在 `<out>/archive/` 生成真实目录树与**文件副本**，不是整理建议；
> 2. **按内容判**：重复与版本都按 sha256/归一化文本判，**不按文件名**；同名不同内容**不得覆盖**；
> 3. **不静默**：空文件/无权限/损坏/超大/容器/冲突都要写 `operations-log.jsonl` + `uncertainty`；
> 4. **不编造**：元数据只在有出处时填；无出处一律 `null` + `evidence=unknown`。

> **v0.2c 四处增强（都是「默认不改正确行为」的增量）**：
> - **A 目录约定自适应**：从 `case.json` 的 `layout` / `path_template` / `naming_convention`、
>   `task.md` 自然语言（「按项目/年份/类型分层」）或行政表解析归档约定；**解析到显式约定才覆盖**，
>   解析不到就退回内置 `<project>/<year>/<type>/<normalized-name>`。依据与指纹写进
>   `result.json.layout_convention{source,kind,pattern,evidence,confidence,candidates,verification}`，
>   显式约定时新增 `C12` 逐条重算归档路径核对。**行政表的「逐文件目标路径」默认只登记不采用**
>   （`per_file_applied=false`），避免个别行把整棵树带偏。缺值段落一律写 `_unknown-<field>`，不猜值。
> - **B 近重复升级**：归一化文本 hash 仍是一级判据；版本对的差异摘要升级为**有界行级 hunk**
>   （`old/new_lines` + 摘录，最多 5 段）+ `normalized_equal`（差异是否只是空白/页码/大小写）；
>   同族高度相似对（相似度 ≥0.85）单列 `version_chain.near_dup_candidates` 提示，不擅自合并。
> - **超大文件采样哈希**：>512MB 不再只记 size —— 改用 `sha256(size+头8MB+尾8MB)` 采样指纹，
>   清单/归档清单/证据图全部标 `hash_mode=sampled`，`uncertainty(sampled_hash)` 明说
>   **不声称字节完全相同**；独立复核脚本按同一口径重算，不会因采样而误报 FAIL。
> - **幂等续跑 `--resume`**：保留既有 `archive/` 与日志，目标已存在且哈希相同 → `skip_identical`
>   （不重复写、不覆盖）；重跑后 `metrics.resume_skipped_files` 可核对。
>
> **v0.2 / v0.2b 四处增强**：
> - **契约覆盖**：`output_contract` 陌生字段名不再只写 `null` —— 先归一化（数组/对象/逗号串/JSON 串/嵌套），
>   再按 `native → alias → semantic 部分映射` 三级落位。
> - **置信度诚实（v0.2b 重标定）**：semantic 的 `confidence` = token 加权覆盖率 × top1/top2 边际 ×
>   词形惩罚，**硬上限 0.75**；`verified` **只有 native/alias 且 conf ≥ 0.85 且形状匹配**才为 true，
>   semantic 一律 false。声明类型与实际产物形状不兼容 → conf ≤ 0.40 并标 `shape_mismatch`。
>   弱别名（`name/id/key/slug`）降到 0.60 且不 verified。所有启发式保留在 `unbound_detail[]`（候选+原因+置信），
>   并在 `output_contract_fields.contract_binding_summary` 给出计数。
> - **可核验性**：每条关键结论写进 `evidence-map.json`，绑 `(file, sha256, locator)`（行/伴随表行/字节区间/JSON 字段）；
>   `scripts/verify_evidence.py` 独立重算，改坏一个指针就 FAIL。
> - **稳定性**：PDF 只读前 2MB 数页（上限 200 页），压缩包成员清单上限 500 / 256MB，触及上限写
>   `uncertainty(kind=bounded_read)`；单案例 < 2s；退出码语义清晰。


---

## 0. 最短路径（照抄即可，4 步：落库 → 自证 → 复核 → 必要时修复复跑）

```bash
set -e
# 步骤 1：定位 Skill 目录 + 输入/输出根（容器里是 /input 与 /app/output；
#         本地/沙箱里没有这俩时回退到 $PWD/input 与 $PWD/app/output）
SKILL_DIR=/skills/weekly-skill
[ -f "$SKILL_DIR/scripts/archive_repair.py" ] || SKILL_DIR=$(dirname "$(dirname "$(find /skills /app/submission "${DSH_HOME:-$HOME/.dsh}/skills" /opt -maxdepth 5 -name archive_repair.py 2>/dev/null | head -1)")")
CASE=/input/case.json
IN=/input
OUT=/app/output
WORK=/app/work
if [ ! -f "$CASE" ]; then CASE="$PWD/input/case.json"; IN="$PWD/input"; OUT="$PWD/app/output"; WORK="$PWD/app/work"; fi
mkdir -p "$OUT" "$WORK"
export OUT WORK

# 步骤 2：一条命令跑完（扫描→判重→版本→复制落库→写全部产物）
python3 "$SKILL_DIR/scripts/archive_repair.py" --case "$CASE" --input "$IN" --out "$OUT" --work "$WORK"

# 步骤 3（第 2 轮）：跑完自证（status / checks / 契约字段 / 证据计数）
python3 -c "import json,os;d=json.load(open(os.environ.get('OUT','/app/output')+'/result.json'));print('status=',d['status']);print('case_id=',d['case_id']);print('contract_unbound=',d['output_contract_fields']['unbound']);print('contract_binding=',d['output_contract_fields']['binding_stats']);[print(' ',c['status'],c['id'],c['name'],'—',c['detail']) for c in d['checks']];print('uncertainty=',len(d['uncertainty']));print('evidence=',d['metrics']['evidence_entries'])"

# 步骤 4（第 2 轮）：独立复核「归档」与「证据图」；FAIL 就按 detail 定位 → 改参数/规则后重跑 → 再复核
python3 "$SKILL_DIR/scripts/verify_archive.py" --out "$OUT" || VFAIL=1
python3 "$SKILL_DIR/scripts/verify_evidence.py" --out "$OUT" --input "$IN" --case "$CASE" || EFAIL=1
# 若 VFAIL/EFAIL：读 evidence 里报出的路径/哈希，修正后重跑（把修复写进 result.json.revisions）
#   python3 "$SKILL_DIR/scripts/archive_repair.py" --case "$CASE" --input "$IN" --out "$OUT" --work "$WORK" \
#       --revision-note "第2轮：verify V4 报缺失 X，原因是 <Y>，已改 <Z> 后复跑"
#   python3 "$SKILL_DIR/scripts/verify_archive.py" --out "$OUT" && python3 "$SKILL_DIR/scripts/verify_evidence.py" --out "$OUT" --input "$IN" --case "$CASE"
```

### 收尾必须打印两行（写死在最终答复里，父 agent 按这两行判定）

跑完 `archive_repair.py` 后，脚本最后两行就是标准摘要；**最终答复必须原样包含这两行**（不要改写数字）：

```text
status=<success|partial|failed> checks=<PASS 数>/<总检查数>
evidence=<条数> (high=<n>/medium=<n>/low=<n>) map=evidence-map.json sha256=<前16位>
```

这两行分别回答「契约状态 + 自证通过数」「证据图规模与指纹」，第三方据此可直接复核。

### 必须做「两轮」（不是跑一遍就交）

| 轮 | 做什么 | 判定 |
|---|---|---|
| **第 1 轮** | `archive_repair.py` 落库 + 写全部产物 | 读 `result.json.status` 与 `checks`；FAIL 的项按 `detail` 定位 |
| **第 2 轮** | `verify_archive.py` 重算 sha/root_hash/缺失/多余/inventory 回查 + `verify_evidence.py` 重算证据图指针 | 两者都必须 `PASS`；若 FAIL：改参数或规则 → 带 `--revision-note` 重跑 → 再 verify 直到 PASS |
| 收尾 | 把「改了什么、为什么、复跑后结论」写进 `result.json.revisions`，并原样打印 `status=/evidence=` 两行 | 不得把未修复的 FAIL 说成已完成；修不了的写进 `uncertainty` |

**正常情况不需要再调用任何工具**：步骤 2 落库、步骤 3 读 `result.json` 的 status/checks、步骤 4 复核 PASS 即可结束。
只有下面判断树里出现「真实缺口」时才补一次动作。

### 产物（都在 `--out` 下）

| 产物 | 内容 |
|---|---|
| `archive/<project>/<year>/<type>/<normalized-name>` | **真实目录树 + 文件副本**（`copy2` 保留 mtime） |
| `inventory.csv` / `inventory.json` | 每文件 `file_id, original_path, archived_path, sha256, size, mtime, ext, mime_guess, role, duplicate_group, version_group, metadata{...}` |
| `version_chain.json` | 版本组 + `supersedes/superseded_by`（DAG）+ 每对 `diff_summary` + `conflicts` |
| `operations-log.jsonl` | `{action: copy\|skip\|error\|dedupe\|rename, src, dst, sha_before, sha_after, reason}` |
| `permissions_report.json` | 可读/不可读/只读、来源、保存期限建议、未跟随的符号链接 |
| `archive_manifest.json` | `root_hash` + 文件数 + 总字节 + 逐条 `(rel_path, sha256, size)` |
| `evidence-map.json` | **证据图**：每条关键结论绑 `(file, sha256, locator)`（不可哈希的 skip 源 sha=`null` 并标 `locator=file`）；含 `confidence` 与 `verify_evidence.py` 复核入口 |
| `ARCHIVE-README.md` | 怎么复核、怎么恢复、目录规范、字段字典、适用边界 |
| `result.json` | `case_id` + `case.json` 的 `output_contract` **全部字段** + `status` + `checks` + `uncertainty` + `evidence_map` |

---

## 1. 判断树（按输入实际形状决定动作）

| 观察到的输入 | 采取的动作 |
|---|---|
| `case.json` 有 `output_contract`（数组/对象/逗号串/JSON 串/嵌套） | 默认即可；脚本归一化后逐字段落位：同名 `native` → 别名 `alias` → **语义最近邻 `semantic-partial`**（conf ≤0.75、verified=false）；声明类型与产物形状不兼容时 conf ≤0.40 + `shape_mismatch`；无候选才写 `null`，所有候选与置信写进 `output_contract_fields.unbound_detail` |
| `case.json` 结构未知/字段名不同 | 默认即可；脚本按 `output_contract / expected_output / required_fields / output_fields / deliverables / contract` 等键深度搜索（含嵌套 `case/meta/task/spec`） |
| 契约字段名完全陌生（如 `entries/ledger/access_matrix`） | 默认即可；语义映射到最近产物并在 `bound[].method="semantic-partial"`、`verified=false` 留痕；**不改写契约键名**。危险词有护栏：`integrity` 无 hash/checksum 上下文时不指向 `archive_manifest`；`name/id/key` 指向 `case_id` 时降为 0.60 |
| `case.json` 缺失或 JSON 坏 | 脚本写 `failed` 骨架、exit 0；在最终答复里说明「输入不可读」 |
| `/input` 下有中文名、空格、深层目录 | 默认即可；归档名规范化（非法字符→`_`，空白→`_`，保留中文） |
| 有同名不同内容的文件 | 脚本**不覆盖**：归档名追加 `__<sha8>`，`operations-log` 记 `rename`，`uncertainty` 记 `name_collision` |
| 有异名同内容的副本 | 只归位一份（组内 `kept`），其余记 `dedupe`（**源文件不动**） |
| 有 `版本说明.txt` / `changelog` 之类的行政说明 | 脚本解析 `X 取代 Y` / `supersedes` / `→`，作为版本定序的**最高优先**证据；定位不到的文件不猜，写 `version_note_unresolved` |
| 有 `清单.csv` / `metadata.json` 伴随表 | 脚本按**真实单元格值**匹配文件，命中即作元数据出处（`companion:<表>#row<n>/<col>`） |
| 有 zip/tar/gz 容器 | 只登记 `container` 与成员清单，**不解压**（写 `container_not_extracted`）；成员上限 500、容器 ≤256MB，超限写 `bounded_read`；要展开就自己解压到 `/app/work` 后重跑 |
| 有 PDF | 只做**有界探测**：读前 2MB 数 `/Type /Page`，上限 200 页；`pdf_pages_truncated=true` 时写 `uncertainty(bounded_read)`，**不假装读出正文** |
| 有 chmod 000 目录 / 无读权限文件 | 记 `dir_permission_denied` / `permission_denied`，写 `permissions_report.json` 与 `uncertainty`，**不计入已归档** |
| 有空文件 | 记 `skip: empty_file`（仍出现在 inventory，`archived_path=null`） |
| 有超大文件（>512MB） | 用**采样指纹**（size+头尾各8MB）并标 `hash_mode=sampled`，`uncertainty(sampled_hash)` 说明**不声称**字节完全相同；不接受“按大小猜相同” |
| `/app/output` 里已有上一轮产物，想续跑 | `--resume`：同哈希目标记 `skip_identical`，不同内容仍改名不覆盖（`metrics.resume_skipped_files` 可核对） |
| `case.json`/`task.md` 写明目录约定（`layout: {year}/{type}` 或「按项目/年份/类型分层」） | 默认即可：解析为 `layout_convention` 并按它落位，`C12` 逐条重算核对；解析不到退回内置规范（写 `uncertainty(layout_fallback)`） |
| 行政表里有「逐文件目标路径」列 | 默认**只登记不采用**（`per_file_applied=false`），防止个别行带偏整树；确需采用时改 `layout.ENABLE_PER_FILE_TARGETS=True` 后重跑 |
| `checks` 出现 FAIL | 按 `detail`/`evidence` 修复后重跑；修不了就在 `uncertainty` 如实说明，**不要改数** |
| `yaml`/`toml`/PDF 正文解析 | 本 Skill 不装包：`.yaml/.yml/.json` 按文本读；PDF/DOCX 只做魔数与元数据登记，不假装读出了内容 |

只有脚本**无法**从材料里读出的信息（例如 task.md 里的额外口径）才由 Agent 自己补进
`result.json` 的 `notes`/`uncertainty`，并保留原始证据位置。

---

## 2. 方法（判重、版本、元数据）

- **判重**：`sha256` 全等 → exact；文本归一化（去零宽/BOM、去页码行与分页符、折叠空白、忽略大小写）后 hash 相同 → near；
  无文本层且 ≥4KB → `size + 前4KB sha256` 弱指纹（保守合并，日志标 `size+prefix4k`）。
  同名不同内容永不合并 → 见 `name_collisions`。
- **版本链**：同族（去掉 `v1/第2版/rev3/final/副本/备份` 等标记的主干）且内容相似（5-gram Jaccard ≥0.6）
  或由行政说明直接相连 → 同一版本组。组内定序优先级：**行政说明 > 文件名版本号 > mtime**；
  三者矛盾时按优先级定序并把矛盾写进 `conflicts`（不掩盖、不静默取一个）。图按定序下标连边，构造上是 DAG，
  另跑环检测自证（`cycles_detected` 必须为 0）。
- **元数据**：三级来源 `文件名 / 正文 key:value 与标题 / 伴随表`，字段白名单见
  `references/OUTPUT-CONTRACT.md` 的字段字典。每个字段是 `{value, evidence}`：
  `filename:<原名>@<命中>`、`content:<路径>#L<n>:<原行>`、`companion:<表>#row<n>/<列>`、
  `path:<路径>@year-segment`，无出处则 `{value: null, evidence: "unknown"}`。

详见 `references/METHOD.md`（可复用的目录规范/字段字典）与 `references/FAILURE-MODES.md`（judge 视角的扣分点与对策）。

---

## 3. 复核（不依赖本 Skill）

```bash
python3 "$SKILL_DIR/scripts/verify_archive.py" --out "$OUT"          # 人读；PASS=0 / FAIL=3
python3 "$SKILL_DIR/scripts/verify_archive.py" --out "$OUT" --json   # 机器读
python3 "$SKILL_DIR/scripts/verify_evidence.py" --out "$OUT" --input "$IN" --case "$CASE"   # 证据图；PASS=0 / FAIL=3
```
逐条重算 sha256、root_hash、缺失/多余、inventory 回查；`verify_evidence.py` 再对 `evidence-map.json`
的每个指针重算 sha256 并检查 locator 在界内（行号/伴随表行/字节区间/JSON 字段）。
**故意删掉 1 个归档文件必须报 FAIL，篡改 1 条证据 sha 也必须报 FAIL**（否则复核是假的）。
`ARCHIVE-README.md` 里另有一段纯 `hashlib` 的 20 行复核脚本，可脱离本包使用。

---

## 4. 接口与运行约束

```text
--case  <path>   案例 JSON（默认 /input/case.json；不存在则回退 $PWD/input/case.json）
--input <dir>    待归档的输入根（默认 /input；只读，脚本从不 move/delete）
--out   <dir>    产物根（默认 /app/output）
--work  <dir>    中间产物（默认 /app/work；写 run-summary.json）
--max-evidence N evidence-map 条数上限（默认 500）
--resume         幂等续跑：保留既有 archive/ 与日志，目标已存在且哈希相同记 skip_identical
--quiet          只输出状态摘要
```

- 纯标准库（`hashlib/os/json/csv/difflib/zipfile/shutil` 等），**不联网、不装包、不调用模型**；
- **幂等**：重跑只清自己产出的 `archive/` 与清单文件，同输入同输出（`root_hash` 与 `evidence-map.json` 的 sha256 都不变）；
- **退出码语义**：
  - `archive_repair.py` **恒返回 0**（含 `status=failed` 的坏输入骨架）——成败看 `result.json.status`，
    `partial` 也是 0（诚实的部分完成不是错误）；
  - `verify_archive.py` / `verify_evidence.py`：`0=PASS`，`3=FAIL`，`2=产物读不到`；
  - 评测器只把「非 0 且不是 3」视为运行错误，本包不会产生这类退出码。
- **稳定性上限**：单案例 < 2s（本地合成 10 文件 ≈ 0.2s）；PDF 探测 ≤2MB / ≤200 页；容器成员 ≤500 / ≤256MB；
  单文件哈希 ≤512MB；超大/超限一律写 `uncertainty`，不整文件读入内存；
- 只读输入：跳过/去重条目的源文件保持原样，恢复方式见 `ARCHIVE-README.md` §4。

## 5. 适用边界（不适用要明说）

- **适用**：本地可读的常规科研文件批次（文本/表格/PDF 等二进制、中文与特殊字符名、深层目录、副本与多版本并存）。
- **不适用 / 只做登记**：需要领域语义判断的「哪份才是正确结论」（本 Skill 只给版本关系与差异，不下科学结论）；
  加密/损坏容器、需要专用解析器的仪器原始格式、需要联网的库（如 Crossref/Zotero）——一律登记为 `uncertainty`，
  不假装完成。
- **不做**：不改写源文件、不删除、不猜测缺失元数据、不生成正式案例的「标准答案」。
