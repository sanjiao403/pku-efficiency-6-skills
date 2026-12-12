# 最小调用示例（**示意输出，非官方正式案例结果**）

> 本文件里的路径与数字都来自**本地合成样例**（随包 `examples/example-case.json` 描述的形状），
> 用于说明接口与完整流程；**不是**平台 3 个固定案例的答案，也不冒充正式结果。

## 1. 准备（合成）

```bash
# 假设已有如下输入（合成样例，任意自造即可）
#   input/case.json                      ← 见 examples/example-case.json
#   input/data/raw/2023-04-11_样品A_读数.csv
#   input/data/raw/backup/2023-04-11_样品A_读数_副本.csv   （与上者字节相同）
#   input/data/raw/analysis/结果汇总_v1.md
#   input/data/raw/analysis/结果汇总_v2.md                 （v1 的修订版）
#   input/admin/版本说明.txt              ← 写着「结果汇总_v2.md 取代 结果汇总_v1.md」
#   input/meta/样品清单.csv               ← 样品编号/负责人/仪器/保存期限
```

## 2. 调用（一条命令）

```bash
python3 skill/scripts/archive_repair.py \
  --case input/case.json --input input --out app/output --work app/work
```

## 3. 示意输出（节选，数值来自合成样例）

```text
status: partial
summary: 扫描 10 个文件（2342 字节），归档 7 个到 archive/，去重 2、跳过 1、错误 0；
         重复组 2（exact 1 / near 1）、版本组 1、冲突 1、不可读目录 1。状态 partial。
  [PASS] C01 输入可扫描 — 扫描到 10 个文件、14 个目录；case.json 已读取
  [PASS] C02 归档目录树生成 — 归档 7 个文件到 archive/（字节 1780）
  [PASS] C03 副本哈希与源一致 — 7 条 copy 操作逐条比对 sha_before/sha_after
  [PASS] C04 清单覆盖全部扫描文件 — inventory 行数 10 = 扫描文件数 10（含 skip/dedupe 条目）
  [PASS] C05 判重按内容且不误并同名文件 — 重复组 2（exact 1 / near 1），同名不同内容 1 组未合并
  [PASS] C06 版本链无环 — 版本组 1、有向边 1、检测到环 0
  [PASS] C07 每个文件都有操作记录 — operations-log 11 行（copy 7 / skip 1 / dedupe 2 / rename 1 / error 0）
  [PASS] C08 元数据无出处不取值 — 有值字段 29 个全部带 evidence；无出处字段 91 个写 null
  [PASS] C09 归档根哈希可重算 — 重算 c9b6363881f02718… vs manifest c9b6363881f02718…（7 文件）
  [PASS] C10 契约字段齐备 — output_contract 解析出 9 个字段
  [PASS] C11 证据图可机械复核 — evidence-map.json 58 条，每条都带 file+sha256+locator；high 47 / medium 10 / low 1
summary: …
uncertainty: 8
status=partial checks=11/11
evidence=58 (high=47/medium=10/low=1) map=evidence-map.json sha256=9d63a273a64b25cb
```

> 最后两行是 v0.2 的固定收尾格式，必须原样出现在交付答复里。

独立复核（两个脚本都必须 PASS）：

```bash
python3 skill/scripts/verify_archive.py  --out app/output                                    # exit 0
python3 skill/scripts/verify_evidence.py --out app/output --input input --case input/case.json # exit 0
```

生成的目录树（示意）：

```text
app/output/
├── archive/
│   ├── PKU-NSFC-32071/2023/analysis_result/结果汇总_v1.md
│   ├── PKU-NSFC-32071/2023/analysis_result/结果汇总_v2.md
│   ├── _unknown-project/2023/raw_data/2023-04-11_样品A_读数.csv
│   ├── _unknown-project/2023/manuscript/manuscript.md
│   ├── _unknown-project/unknown-year/manuscript/manuscript__0e33630e.md   ← 同名不同内容改名
│   ├── _unknown-project/unknown-year/administrative_note/版本说明.txt
│   └── _unknown-project/unknown-year/metadata_table/样品清单.csv
├── inventory.csv / inventory.json
├── version_chain.json          ← V01：结果汇总_v1 → v2，basis=administrative_note，附 diff_summary
├── operations-log.jsonl        ← copy 7 / dedupe 2 / skip 1（空文件）/ rename 1
├── permissions_report.json     ← 含 data/locked（chmod 000）不可读目录
├── archive_manifest.json       ← root_hash + 7 条 (rel_path, sha256, size)
├── evidence-map.json           ← 58 条结论 / 70 个 (file, sha256, locator) 指针，可 verify_evidence 复核
├── ARCHIVE-README.md
└── result.json                 ← status/checks(C01–C11)/output_contract_fields/evidence_map
```

`result.json` 的 `duplicates` 片段（示意）：

```json
{
  "groups": [
    {"duplicate_group": "D01", "basis": "normalized_text", "member_count": 2,
     "kept": "admin/版本说明.txt",
     "duplicate_of_kept": ["admin/版本说明_导出.txt"],
     "note": "同一内容只归位一份；其余成员在 operations-log 记 dedupe（不删除源文件）"},
    {"duplicate_group": "D02", "basis": "sha256", "member_count": 2,
     "kept": "data/raw/2023-04-11_样品A_读数.csv",
     "duplicate_of_kept": ["data/raw/backup/2023-04-11_样品A_读数_副本.csv"]}
  ],
  "name_collisions": [
    {"basename": "manuscript.md",
     "paths": ["归档/manuscript.md", "报告/2023/深/层/目录/manuscript.md"],
     "resolution": "同名不同内容，禁止覆盖；归档名追加 __<sha8> 区分，并记 rename"}
  ]
}
```

## 4. 复核

```bash
python3 skill/scripts/verify_archive.py --out app/output        # PASS → exit 0 / FAIL → exit 3
python3 skill/scripts/verify_archive.py --out app/output --json # 机器可读，含逐条 evidence
```

示意：

```text
== verify_archive == PASS
archive: app/output/archive  files=7  bytes=1780
root_hash: c9b6363881f027185396b82fedd40ffb169795169aee5311c34b839df855f1fc
  [PASS] V1 归档目录存在且非空
  [PASS] V2 逐文件 sha256 与 manifest 一致 — 7 个文件重算完成，不一致 0
  [PASS] V4 无缺失文件 / [PASS] V4b 无多余文件
  [PASS] V3 root_hash 可重算且一致
  [PASS] V5 inventory 映射可回查 — 10 行 inventory，失败 0
```

反证（**故意删 1 个归档文件**，必须 FAIL）：

```text
  [FAIL] V4 无缺失文件 — manifest 有 7 个、磁盘 6 个，缺失 1
        evidence: {"missing": "_unknown-project/unknown-year/manuscript/manuscript.md"}
  [FAIL] V3 root_hash 可重算且一致 — 重算 52834860… vs manifest c9b63638…
  [FAIL] V6 文件数/总字节自洽 — manifest 记 7 个 / 1780 字节；磁盘 6 个 / 1539 字节
```

## 5. 边界

- 走这条路径的前提：`python3` ≥ 3.8、纯标准库；不需要网络、不需要第三方包；
- 源文件只读，脚本只 `copy2`；`skip`/`dedupe` 的条目源文件保持原样；
- 容器不解压、PDF/DOCX 不抽正文，均在 `uncertainty` 里登记（见 `references/METHOD.md` §7）。
