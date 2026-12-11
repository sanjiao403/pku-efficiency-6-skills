---
name: research-archive-repair
description: "科研资料库与文件管理（research archive repair）：把一批真实、脏、带版本关系的科研文件**真正落库**——扫描目录与权限、按内容 sha256 判重、按行政版本说明+版本号+mtime 重建版本链、抽取带出处的元数据、按 <project>/<year>/<type>/<normalized-name> 生成真实目录树并复制文件，输出可被第三方独立复核的清单/日志/归档清单/交接说明与 result.json。当用户说「把这批科研文件整理归档」「资料库落库/入库」「按内容去重、找重复文件」「重建文件版本链/谁替代了谁」「元数据清单要带出处」「做归档包和交接清单」「整理结题资料交给合作方」「盘点目录权限、有无静默跳过」时使用。只按真实文件内容与材料里的证据工作，不按领域标签猜元数据，不联网，不改动源文件。"
whenToUse: "需要把一批科研文件落库、去重、判版本、抽元数据并生成可交接归档时（读 /input/case.json → 运行 scripts/archive_repair.py → 用 scripts/verify_archive.py 复核 result.json）。"
---

# 科研资料库落库与归档（research-archive-repair）

把「一个乱七八糟的科研文件批次」变成「一棵真实目录树 + 一套可核对的账」：
扫描（含权限/符号链接/容器）→ 逐文件 sha256 → 按内容判重 → 重建版本链 → 抽带出处的元数据
→ 复制落库 → 写清单/日志/权限报告/归档清单/交接说明 → 自证 + 可独立复核。

> **四条铁律**（题面点名，违反直接扣分）：
> 1. **真动手**：在 `<out>/archive/` 生成真实目录树与**文件副本**，不是整理建议；
> 2. **按内容判**：重复与版本都按 sha256/归一化文本判，**不按文件名**；同名不同内容**不得覆盖**；
> 3. **不静默**：空文件/无权限/损坏/超大/容器/冲突都要写 `operations-log.jsonl` + `uncertainty`；
> 4. **不编造**：元数据只在有出处时填；无出处一律 `null` + `evidence=unknown`。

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

# 步骤 3（第 2 轮）：跑完自证（status / checks / 契约字段）
python3 -c "import json,os;d=json.load(open(os.environ.get('OUT','/app/output')+'/result.json'));print('status=',d['status']);print('case_id=',d['case_id']);print('contract_unbound=',d['output_contract_fields']['unbound']);[print(' ',c['status'],c['id'],c['name'],'—',c['detail']) for c in d['checks']];print('uncertainty=',len(d['uncertainty']))"

# 步骤 4（第 2 轮）：独立复核归档；FAIL 就按 detail 定位 → 改参数/规则后重跑 → 再复核
python3 "$SKILL_DIR/scripts/verify_archive.py" --out "$OUT" || VFAIL=1
# 若 VFAIL：读 evidence 里报出的路径/哈希，修正后重跑（把修复写进 result.json.revisions）
#   python3 "$SKILL_DIR/scripts/archive_repair.py" --case "$CASE" --input "$IN" --out "$OUT" --work "$WORK" \
#       --revision-note "第2轮：verify V4 报缺失 X，原因是 <Y>，已改 <Z> 后复跑"
#   python3 "$SKILL_DIR/scripts/verify_archive.py" --out "$OUT"
```

### 必须做「两轮」（不是跑一遍就交）

| 轮 | 做什么 | 判定 |
|---|---|---|
| **第 1 轮** | `archive_repair.py` 落库 + 写全部产物 | 读 `result.json.status` 与 `checks`；FAIL 的项按 `detail` 定位 |
| **第 2 轮** | `verify_archive.py` 独立重算 sha/root_hash/缺失/多余/inventory 回查 | 必须 `PASS`；若 FAIL：改参数或规则 → 带 `--revision-note` 重跑 → 再 verify 直到 PASS |
| 收尾 | 把「改了什么、为什么、复跑后结论」写进 `result.json.revisions` 与最终答复 | 不得把未修复的 FAIL 说成已完成；修不了的写进 `uncertainty` |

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
| `ARCHIVE-README.md` | 怎么复核、怎么恢复、目录规范、字段字典、适用边界 |
| `result.json` | `case_id` + `case.json` 的 `output_contract` **全部字段** + `status` + `checks` + `uncertainty` |

---

## 1. 判断树（按输入实际形状决定动作）

| 观察到的输入 | 采取的动作 |
|---|---|
| `case.json` 有 `output_contract`（数组或对象或逗号串） | 默认即可；脚本逐键落位，未知键写 `null` 并在 `output_contract_fields.unbound` 登记 |
| `case.json` 结构未知/字段名不同 | 默认即可；脚本已尝试 `output_contract / expected_output / required_fields / output_fields / contract`，含嵌套 `case` |
| `case.json` 缺失或 JSON 坏 | 脚本写 `failed` 骨架、exit 0；在最终答复里说明「输入不可读」 |
| `/input` 下有中文名、空格、深层目录 | 默认即可；归档名规范化（非法字符→`_`，空白→`_`，保留中文） |
| 有同名不同内容的文件 | 脚本**不覆盖**：归档名追加 `__<sha8>`，`operations-log` 记 `rename`，`uncertainty` 记 `name_collision` |
| 有异名同内容的副本 | 只归位一份（组内 `kept`），其余记 `dedupe`（**源文件不动**） |
| 有 `版本说明.txt` / `changelog` 之类的行政说明 | 脚本解析 `X 取代 Y` / `supersedes` / `→`，作为版本定序的**最高优先**证据；定位不到的文件不猜，写 `version_note_unresolved` |
| 有 `清单.csv` / `metadata.json` 伴随表 | 脚本按**真实单元格值**匹配文件，命中即作元数据出处（`companion:<表>#row<n>/<col>`） |
| 有 zip/tar/gz 容器 | 只登记 `container` 与成员清单，**不解压**（写 `container_not_extracted`）；要展开就自己解压到 `/app/work` 后重跑 |
| 有 chmod 000 目录 / 无读权限文件 | 记 `dir_permission_denied` / `permission_denied`，写 `permissions_report.json` 与 `uncertainty`，**不计入已归档** |
| 有空文件 | 记 `skip: empty_file`（仍出现在 inventory，`archived_path=null`） |
| 有超大文件（>512MB） | 不哈希，记 `file_too_large_for_hash` + `uncertainty` |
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
```
逐条重算 sha256、root_hash、缺失/多余、inventory 回查。**故意删掉 1 个归档文件必须报 FAIL**
（否则复核是假的）。`ARCHIVE-README.md` 里另有一段纯 `hashlib` 的 20 行复核脚本，可脱离本包使用。

---

## 4. 接口与运行约束

```text
--case  <path>   案例 JSON（默认 /input/case.json；不存在则回退 $PWD/input/case.json）
--input <dir>    待归档的输入根（默认 /input；只读，脚本从不 move/delete）
--out   <dir>    产物根（默认 /app/output）
--work  <dir>    中间产物（默认 /app/work；写 run-summary.json）
--quiet          只输出状态摘要
```

- 纯标准库（`hashlib/os/json/csv/difflib/zipfile/shutil` 等），**不联网、不装包、不调用模型**；
- **幂等**：重跑只清自己产出的 `archive/` 与清单文件，同输入同输出（`root_hash` 相同）；
- **退出码恒 0**：成败看 `result.json.status`（`success|partial|failed`）；
- 单案例秒级（本地合成 10 文件样例 < 0.3s），适配评测器 900s / 3 案例 × 3 重复的全局预算；
- 只读输入：跳过/去重条目的源文件保持原样，恢复方式见 `ARCHIVE-README.md` §4。

## 5. 适用边界（不适用要明说）

- **适用**：本地可读的常规科研文件批次（文本/表格/PDF 等二进制、中文与特殊字符名、深层目录、副本与多版本并存）。
- **不适用 / 只做登记**：需要领域语义判断的「哪份才是正确结论」（本 Skill 只给版本关系与差异，不下科学结论）；
  加密/损坏容器、需要专用解析器的仪器原始格式、需要联网的库（如 Crossref/Zotero）——一律登记为 `uncertainty`，
  不假装完成。
- **不做**：不改写源文件、不删除、不猜测缺失元数据、不生成正式案例的「标准答案」。
