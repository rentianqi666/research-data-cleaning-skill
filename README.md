# research-data-cleaning

一个可被 Agent 调用的科研数据清洗 Skill：读数据字典与清洗工单，把脏表清成可直接做下游统计的分析表，
并同时产出**字段级质量报告、逐单元格台账、可逆单位映射、跨表对齐结果与运行日志**。报告里的每个数字
都与结果表对得上，可逐条复核。

A skill that turns messy scientific tables into an analysis-ready table **plus** an auditable
quality report: missing-value taxonomy, duplicate resolution on real keys, reversible unit and
encoding conversion, cross-table alignment, and a report whose numbers are recomputed from the
same rows that were written.

## 快速开始

```bash
python3 scripts/probe.py  --case /input/case.json                 # 先看它认出了什么
python3 scripts/clean.py  --case /input/case.json --out /app/output
python3 scripts/validate.py --out /app/output --case /input/case.json
python3 scripts/profile.py --out /app/output                      # 字段画像 + 图表建议
```

只用 Python 3.8+ 标准库，无第三方依赖，离线可跑。

## 它会交付什么

| 产物 | 内容 |
|-|-|
| `cleaned_table.csv` | 清洗后的分析表：缺失留空、日期 ISO、单位统一 |
| `cell_status.csv` | 逐单元格 `原值 → 新值` 与原因（缺失/删失/非法/超限/日期歧义） |
| `issue_ledger.csv` | 字段级问题清单与处置动作 |
| `dedup_removed.csv` | 被删重复行、保留行、主键 |
| `unit_conversions.json` | 源/目标单位、系数、条数，可逆 |
| `joined_*.csv` / `cross_table.json` | 多表时按归一化主键左连接与匹配统计 |
| `qc_report.json` | 字段统计、工单符合性、自检断言 |
| `profile.json` / `chart_plan.json` / `plot_ready.csv` | 统计与作图依据 |
| `run_log.json` / `input_snapshot.json` / `result.json` | 复跑证据与对外结果 |

## 设计原则

1. **不臆造、不插补**：缺失/删失/非法一律留空并记账，不推断总体统计量。
2. **四类缺失分开**：录入缺失、仪器哨兵码、低于检出限（删失）、真值 0。
3. **只标记不删除**：超出物理范围的值保留在表内并加标记，剔除决策交给下游。
4. **报告与表同源**：统计量由最终保留行算出，写完表后重读 CSV 复核。
5. **确定性**：无随机、稳定排序；同一输入两次运行产物逐字节一致。

## 目录

```
SKILL.md      调用方式、规则、边界与自检清单
config/       缺失词表、哨兵码、单位表、去重与报告策略
scripts/      clean / validate / probe / profile / ab_bench / selftest
references/   方法依据、输出字段说明、失败处置
examples/     合成示例（非官方案例）与 A/B 基线对照
templates/    数据字典模板、case 骨架
SUBMISSION.md 本作品的说明与自评
```

## 证据

- `python3 scripts/selftest.py`：4 个合成案例的回归，覆盖乱码、哨兵码、删失、十进制逗号、
  近似重复主键、超限、长表按指标、三表对齐、坏 JSON、空表。
- `python3 scripts/ab_bench.py --case examples/synthetic/case_smoke.json`：
  同输入下与朴素基线的对照（缺陷数、人工改表量、产物数、报告可对账性、耗时）。

合成示例仅用于演示接口与故障处理，不是任何官方案例，也不含预制答案。

## 适用边界

适用：结构化表格（CSV/TSV 文本、记录数组、宽表、列式字典）+ 数据字典/规则/工单。
不适用：图像与信号原始数据、统计建模与假设检验、图表美化、数据库运维。

## 许可

本仓库内容按 MIT 许可提供，可自由复用与修改。
