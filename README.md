# research-data-cleaning

一个可被 Agent 调用的科研数据清洗 Skill：读数据字典与清洗工单，把脏表清成可直接做下游统计的分析表，
并同时产出**字段级质量报告、逐单元格原值/状态台账、可逆单位映射与运行日志**。清洗后的表里每个数值都
带原始串（`__raw`）与状态（`__status`），报告里的每个数字都与结果表对得上。

A skill that turns messy scientific tables into an analysis-ready table **plus** an auditable
quality report. Every numeric or date cell keeps its original text (`__raw`) and a fixed-vocabulary
status (`__status`), so no censored value, sentinel code or ambiguous date silently disappears.

## 快速开始（一条命令）

```bash
python3 scripts/clean.py --case /input/case.json --out /app/output
```

命令内部完成结构发现、分类、去重、单位换算、范围检查、产物写出，以及一次**独立校验**
（契约字段、`case_id`、产物存在、计数守恒、台账闭环），结束打印 `all_pass` 并写 `validation.json`。

只用 Python 3.8+ 标准库，无第三方依赖，离线可跑。

## 它会交付什么

| 产物 | 内容 |
|-|-|
| `cleaned_table.csv` | 分析表：原列 + `<列>__raw`（原始串）+ `<列>__status`（状态枚举） |
| `cell_status.csv` | 逐单元格原值、原因与处置，可按 `record_id + field` 回查 |
| `issue_ledger.csv` | 字段级问题清单与动作 |
| `dedup_removed.csv` / `duplicate_candidates.csv` | 删了什么；没删的候选组是什么 |
| `unit_conversions.json` | 源/目标单位、系数、条数，可逆 |
| `qc_report.json` | 字段统计（缺失/哨兵/删失/歧义/非法/超限）、工单符合性、自检断言 |
| `validation.json` | 独立校验逐项结果与 `all_pass` |
| `run_log.json` / `input_snapshot.json` / `result.json` | 复跑证据与对外结果 |

## 状态枚举

`valid`｜`missing`｜`sentinel`｜`censored`｜`out_of_range`｜`invalid`｜`converted`｜
`ambiguous_number`｜`ambiguous_date`

- `missing` 是空白或 `NA`，`sentinel` 是仪器缺失码（`-999`），两者分开；
- `censored` 是低于检出限：分析列留空、`__raw` 保留 `<0.01`/`ND` 原串，**不当 0**；
- `ambiguous_*` 表示两种解释都合法，引擎**不猜**，留空并保留原串；
- `out_of_range` 的值保留在分析列，只标记、不删除。

## 设计原则

1. **不臆造、不插补**：缺失/删失/非法/歧义一律留空并记账，不推断总体统计量。
2. **逐格保真**：原始串与状态和分析值同行可对照，不必去关联第二张表。
3. **授权优先**：整行完全相同才直接删；按主键的重复只在工单指定或字典声明时删除，
   否则只出候选、一行不删（唯一率仅作候选证据）。
4. **歧义不猜**：`dd/mm` 与 `mm/dd`、`1,234` 之类交由整列证据或人工决定。
5. **报告与表同源**：统计量由最终保留行算出，写完表后重读 CSV 复核，再由独立脚本重算一次。
6. **确定性**：无随机、稳定排序；同一输入两次运行产物逐字节一致。

## 目录

```
SKILL.md      调用方式、规则、边界与自检清单
config/       缺失词表、哨兵码、单位表、去重与报告策略
scripts/      clean / validate / probe / profile / ab_bench / selftest
references/   方法依据、输出字段说明、失败处置
examples/     5 个合成案例（非官方案例）与对照脚本
templates/    数据字典模板、case 骨架
SUBMISSION.md 本作品的说明、故障覆盖表与证据索引
```

## 证据

- `python3 scripts/selftest.py`：5 个合成案例、22 项断言，覆盖乱码、哨兵码、删失、十进制逗号、
  近似重复主键、超限、长表按指标、三表对齐、坏 JSON、空表。
- 两次运行 5 个产物 sha256 完全一致；2 万行 × 5 列约 8.4 秒。

合成示例仅用于演示接口与故障处理，不是任何官方案例，也不含预制答案。

## 适用边界

适用：结构化表格（CSV/TSV 文本、记录数组、宽表、列式字典）+ 数据字典/规则/工单。
不适用：图像与信号原始数据、统计建模与假设检验、图表美化、数据库运维。本 Skill 不生成图片。

## 许可

MIT。
