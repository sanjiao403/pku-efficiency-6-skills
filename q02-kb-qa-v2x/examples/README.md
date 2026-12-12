# 最小调用示例（合成，非官方案例）

这里的两个文件是**示例**，不是正式案例输入，也不是正式案例结果：

- `example-case.json`：`case.json` 的输入形状（`case_id` / `output_contract` / `documents` / `questions`）。
- `example-result.json`：在本地**合成知识库**上真实运行得到的输出（已裁剪为 2 题），
  用来展示 `answers/claims/citations/evidence_map/metrics/checks/uncertainty` 的实际形状。
  其中 `case_id` 改为 `example-kb-qa-demo`，并带 `_comment` 标注为示例。

## 怎么自己跑一遍（不需要真实案例）

```bash
# 1) 造一个最小知识库（两个版本 + 一个问题）
mkdir -p /tmp/demo/input
cat > /tmp/demo/input/protocol_v1.md <<'EOF'
# 实验方案
版本：1
孵育温度：25 °C。
EOF
cat > /tmp/demo/input/protocol_v2.md <<'EOF'
# 实验方案
版本：2
取代 v1
孵育温度：30 °C。
EOF
cat > /tmp/demo/input/locked.md <<'EOF'
草稿：产率 88%。
EOF
chmod 000 /tmp/demo/input/locked.md
cat > /tmp/demo/input/case.json <<'EOF'
{"case_id":"demo","questions":[{"qid":"Q1","question":"孵育温度是多少？"},
                                {"qid":"Q2","question":"伦理审批编号是多少？"}]}
EOF

# 2) 第 1 轮：作答 + 证据回链
python3 <SKILL_DIR>/scripts/kb_qa.py --case /tmp/demo/input/case.json \
    --input /tmp/demo/input --out /tmp/demo/output

# 3) 第 2 轮：独立复核引用
python3 <SKILL_DIR>/scripts/verify_citations.py --input /tmp/demo/input \
    --out /tmp/demo/output --tamper-check
```

预期：`Q1` 引用 `protocol_v2.md`（当前版本），`Q2` 为 `abstained` 并说明缺少
「伦理/审批/编号」；`citation_hit_rate=1.0`；`tamper_check=PASS`；
`verify_citations.py` 退出码 0。

## 示例输出里值得看的字段

| 字段 | 看点 |
|-|-|
| `answers[].claims[].citations[0].locator.char_span` | 唯一真源：抽取全文的绝对偏移，可直接截原文 |
| `answers[].version_note` | 只由旧版本回答时的强制提示 |
| `answers[].missing_evidence` | 弃权时「缺什么」，不是一句「无法回答」 |
| `versions[].versions[].supersedes` | 版本链；`is_current` 标当前版本 |
| `conflicts[].diff_summary` | 两版本原文并列后的数值/相似度差异 |
| `checks.items` | C1–C13 自检，FAIL 即真实缺口 |
| `verification.repair` | 两轮自检：首轮失败数 → 修复动作 → 复跑失败数 |
