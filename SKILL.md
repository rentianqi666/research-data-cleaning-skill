---
name: research-data-cleaning
description: 把脏的科研表格数据清洗成可直接做下游统计的分析表，并产出字段级质量报告、逐单元格状态台账、可逆单位映射与运行日志；报告数字必须与结果表逐条对得上。Use when a case provides raw/aggregated tables (CSV text, record lists, wide exports), a data dictionary, per-metric unit/QC rules and a cleaning workorder, and asks for cleaned data, a data-quality report, or audit evidence about missing values, outliers, duplicate records and format/unit conversion. Not for statistical modelling, hypothesis testing, figure styling or database administration.
---

# 科研数据清洗与处理（research-data-cleaning）

给 Agent 调用的一次性清洗流水线：读数据字典与工单 → 判定每个字段的语义与量纲 →
按规则清洗 → 出表 + 出报告 + 留下可复核证据。核心原则：**不臆造、不插补、不静默改值、
报告与结果表必须由同一份数据算出**。

## 1. 什么时候用 / 不用

用：

- 输入里有表格（CSV/TSV 文本、记录数组、宽表、列式字典）、数据字典/字段说明、单位或 QC 规则、
  以及一份清洗工单（workorder）。
- 要求区分「未检测 / 低于检出限 / 录入缺失 / 真值 0」，识别重复记录，换算单位或格式，
  产出字段级问题清单与数据质量报告。

不用：

- 统计建模、假设检验、显著性比较（本 Skill 只出描述性核对，不做总体推断）。
- 出版级图表美化、论文写作、数据库运维与权限治理。
- 输入里没有实际表格、只有文字描述时：明确说明缺什么，不要凭空造数据。

## 2. 快速开始（三步）

在评测环境里，输入固定为 `/input/case.json`（有时同目录还有 `task.md`），工作目录 `/app/work`，
最终产物写 `/app/output`。

```bash
# 0) 先看清结构（新案例或结构可疑时运行；输出是 JSON，读一遍再决定）
python3 /skills/weekly-skill/scripts/probe.py --case /input/case.json

# 1) 清洗（自动发现表/字典/规则/工单/契约，写全部产物）
python3 /skills/weekly-skill/scripts/clean.py  --case /input/case.json --out /app/output

# 2) 独立校验（重读产物，检查报告数字与表是否一致、契约字段是否齐全）
python3 /skills/weekly-skill/scripts/validate.py --out /app/output --case /input/case.json

# 可选：为下游统计与作图准备「字段画像 + 图表建议 + 可直接画图的数据」
python3 /skills/weekly-skill/scripts/profile.py --out /app/output

# 可选：同输入下与「朴素基线」做公平 A/B（证据用，不影响主流程）
python3 /skills/weekly-skill/scripts/ab_bench.py --case /input/case.json

# 可选：改动过本 Skill 时跑一遍回归（只用合成示例，不碰真实案例）
python3 /skills/weekly-skill/scripts/selftest.py
```

`clean.py` 正常时打印一段 JSON 摘要：`rows_in/rows_out`、`columns`、`kinds`、`issues`、
`duplicates_removed`、`self_check_ok`、`contract_fields`、`contract_unresolved`。
`validate.py` 逐项打印 PASS/FAIL；出现 FAIL 时按第 7 节处置后再交付。

依赖：只用 Python 3.8+ 标准库（无 pandas/numpy 依赖），因此离线、无网、任意容器都能跑。
唯一依赖是 Python 本身和 `config/cleaning_policy.json`（随 Skill 提供）。

## 3. 输入契约（case.json 可能长什么样）

引擎不假设固定 schema，按内容发现：

| 元素 | 识别方式 | 常见键名 |
|-|-|-|
| 表格 | 记录数组 / 二维数组 / 带分隔符的文本 / 列式字典 / 指向 csv 的相对路径 | `table`, `tables`, `rows`, `records`, `data`, `csv` |
| 数据字典 | 值为「字段说明对象」的字典（含 unit/type/range/description…） | `data_dictionary`, `dictionary`, `schema`, `fields` |
| 单位与 QC 规则 | 路径里带 rule/qc/limit/constraint/unit 的字典或列表 | `qc_rules`, `rules`, `units`, `spec` |
| 清洗工单 | 字符串列表或含 `steps` 的字典 | `workorder`, `work_order`, `steps`, `instructions`, `requirements` |
| 输出契约 | 字段名 → 说明 的字典（或 `[{name:…}]` 列表） | `output_contract`, `contract`, `expected_outputs` |

自动发现拿不准时，用 `probe.py` 的输出人工确认；必要时用 `--case` 指向真实文件、
或把表另存为 `/app/work/table.csv` 后让引擎的目录扫描兜底（见第 7 节）。

## 4. 输出契约（写到 `--out`）

| 文件 | 内容 | 用途 |
|-|-|-|
| `cleaned_table.csv` | 清洗后的分析表，首列 `record_id`，缺失/删失/非法单元格留空 | 直接做下游统计 |
| `cell_status.csv` | 逐单元格台账：`record_id, field, status, reason, raw_value, cleaned_value` | 复核「哪个值被改过、为什么」 |
| `issue_ledger.csv` | 字段/记录级问题清单：`row, field, issue, action, detail` | 字段级 QC 清单 |
| `dedup_removed.csv` | 被删重复行的主键、保留行、原因 | 去重可复核 |
| `unit_conversions.json` | 每个字段的源单位/目标单位/系数/条数，可逆 | 单位换算留痕 |
| `joined_<表名>.csv` / `cross_table.json` | 当案例有多张表时：按归一化主键左连接的结果与匹配统计（匹配/仅主表/仅副表/副表重复键） | 跨表对齐可复核 |
| `qc_report.json` | 字段级统计（缺失/删失/非法/超限/换算）、重复组、工单符合性、自检结果 | 数据质量报告 |
| `run_log.json` | 输入 sha256、策略 sha256、引擎 sha256、步骤、耗时、确定性声明 | 复跑依据 |
| `input_snapshot.json` | 输入原文快照 | 原始值留档 |
| `result.json` | 对外结果：`case_id`、`status`、`artifacts`、`quality`、`uncertainty`、`limitations`，并把 `output_contract` 的每个字段同时放在**顶层**和 `output_contract` 下 | 评测入口 |
| `profile.json` / `chart_plan.json` / `plot_ready.csv` | 字段画像（分位、类别、范围）、逐字段图表建议与理由、长表格式的可直接画图数据 | 统计假设与图表选择的依据 |

`result.json.status`：全部自检通过且契约字段可导出时 `success`，否则 `partial`；
引擎自身异常时写 `failed` 并在 `error` 说明，**不产出假结果**。

契约来源：`case.json` 声明了 `output_contract` 就用它（`qc_report.contract.source` 会写明路径）；
没有声明时用内置默认契约（`cleaned_table`/`qc_report`/`issue_list`/`row_count`），
并在报告里标注来源为 `default`，所以「推不出契约」不会变成空结果。

`qc_report.analysis_readiness`（也复制到 `result.json`）逐字段给出「下游统计前必须知道的事」：
有效样本数、是否有删失（均值会偏高）、是否有超限值待决定、是否有无法解析的值。
它只描述数据，**不做假设检验、不给总体推断**。

## 5. 方法（引擎做了什么，为什么这样做）

1. **解码与修复**：BOM/UTF-8/Latin-1 依次尝试；对 `Ã©` 一类乱码做 cp1252→UTF-8 回译；
   NFKC 归一；去零宽字符；统一破折号与全角数字。所有文本改动只影响取值，不改结构。
2. **结构发现**：按内容而非键名找表；优先「记录数多、字段多、路径含 table/data」者；
   相同内容的多路径候选去重，避免重复计数。内联表找不到时依次兜底：同目录 `*.csv/*.tsv/*.txt`、
   `*.md` 里的管道表格、`files:[{name,content}]` 这类嵌入式文件（含 base64 编码的文本表）。
   与表头完全相同的重复表头行、整行空白会被先行剔除并在 `issue_ledger.csv` 记账。
3. **字段定型**：字典声明优先；否则按样本推断 number / date / text（阈值 80%）。
4. **缺失分类**（关键：四类不可混）：
   - 空串/`NA`/`NULL`/`—` → `missing/not_recorded`（录入缺失）
   - `-999`、`-9999` 等哨兵码（字典 `missing_code` 或策略默认）→ `missing/sentinel_code`
   - `<0.01`、`ND`、`未检出`、`BDL`、`低于检出限` → `censored/below_detection_limit`（删失，**不是 0**）
   - `0` → 保留为合法值（真值 0 与删失分开）
5. **数值解析**：剥离单位文本；处理千分位、十进制逗号（`3,5`→3.5）、科学计数法、
   全角数字、Unicode 负号；列级歧义（`1,234`）有明确默认并在报告中留痕。
6. **去重**：主键优先取字典声明（`primary_key`），否则按列名（id/sample/subject/…）
   与唯一率推断；键做大小写、空白、分隔符、单位后缀归一，因此 `s-004 ` 与 `S-004` 同组。
   保留「有效值最多、同分取最先出现」的一条；剩余行写入 `dedup_removed.csv`；
   组内数值冲突**只记录不平均**（`duplicate_rows_conflict`）。
7. **单位换算**：仅当源单位与目标单位都被声明且同量纲时换算，写系数与条数；
   温度用仿射变换；量纲不匹配则拒绝换算并在 `uncertainty` 说明，值保持源单位。
8. **异常/超限**：只用字典/规则给出的物理上下限与检出限判定，**只标记不删除**；
  超限值保留在表内、在 `cell_status.csv` 标 `below_physical_min`/`above_physical_max`，
  让下游显式决定是否剔除。默认不做分布剔除（避免把真实高值当错误）。
9. **长表按指标处理**：若某一列装的是一组指标名（值能匹配字典键 ≥50%），则按**每一行自己的
   指标**取单位与上下限：单位按该指标声明换算到目标单位（`unit_conversions.json` 记
   `source_unit: per-row (by <指标列>)`），超限判据也按该指标自己的范围缩放；
   `qc_report.metrics` 给出每个指标的条数与缺失/删失/超限计数。
10. **跨表对齐**：案例若有多张表，按字典声明的主键（没有则按可匹配的列名）做归一化连接，
   输出 `joined_<表>.csv` 与 `cross_table.json`：用了哪个键、重叠率、匹配行数、仅主表/仅副表、
   副表重复键。键重叠过低时**明确报告「无可靠共享键」**，不乱连。
11. **出报告**：统计量由最终保留行算出；写完表后**重读 CSV 复核**行列数与缺失计数
   （`qc_report.self_check`），并对工单逐条给出「检测到的动作/已执行/未执行」矩阵。
12. **不插补**：任何缺失/删失/非法值都留空 + 记账；不推断总体统计量。这是本课题的硬约束。

## 6. 结果怎么看、怎么转述

- 先看 `validate.py` 是否全 PASS；再看 `result.json.status`。
- `contract_unresolved` 非空：说明某些契约字段无法从输入推出（不是引擎故障）。
  按第 7 节 4) 处理，不要把 `not_available` 改写成看似有数据的值。
- 向用户汇报时至少给：行数进出、字段数、缺失/删失/非法/超限计数、重复删除数与保留依据、
  单位换算系数、未解决的问题与不确定性。

## 7. 异常与降级（按现象查表）

| 现象 | 处置 |
|-|-|
| `no tabular data found` | 表可能在独立文件或嵌套更深：先 `probe.py`；把发现的 csv 复制到 `/app/work/` 或 `--case` 同目录，引擎会扫描兜底；仍无则如实报告缺表 |
| 字典/规则没被发现 | 用 `probe.py` 看 `dictionary.path`；若为 `null`，在报告里注明「字段语义未经字典确认」，类型按值推断 |
| 主键推断为空 | 检查 `qc_report.duplicates.key_columns`；无主键时只做整行精确去重，并在 `uncertainty` 说明 |
| 单位未换算 | 看 `unit_conversions.json` 的 `reason`：`no_target_unit_declared`/`incompatible_units:*`；不要猜目标单位 |
| 契约字段 `not_available` | 保留该状态并在 `uncertainty` 记录；禁止编造数值；可补充证据路径 |
| `validate.py` FAIL | 先看是哪一项：行数不符→重跑；字段计数不符→检查是否手改了表；空单元格未解释→补 ledger |
| 编码乱码 | 引擎已做回译；仍有 `�` 时在报告标注「原文疑似损坏，未猜值」 |
| 全列缺失 / 空表 | 引擎会产出 0 值行与 `n_missing=n_total` 的字段统计，报告里如实写「该字段全部缺失，未插补」 |
| 表极大（>10 万行） | 仍在 900s 预算内；不要在 Agent 侧逐行改写，交给引擎 |

## 8. 交付前自检清单

1. `python3 scripts/validate.py --out <out> --case <case.json>` 全 PASS。
2. `result.json` 里 `case_id` 与输入一致；`status` 不为 `failed`。
3. `qc_report.fields` 每个字段都有 `n_missing_by_reason`，且删失与 0 分开。
4. `dedup_removed.csv` 的删除数 = `qc_report.duplicates.removed`。
5. `unit_conversions.json` 里每个 `applied=true` 的条目都有 `factor` 与 `n_converted`。
6. 报告里没有「估计/推断」类数值冒充观测值。
7. 未解决的问题都出现在 `uncertainty` 或 `limitations`。

## 9. 最小调用示例（合成数据，仅为演示接口）

`examples/synthetic/case_smoke.json` 是**合成**案例（含乱码、哨兵码、删失、十进制逗号、
重复主键、超限值），仅用于验证接口，不代表任何官方案例：

```bash
python3 scripts/clean.py    --case examples/synthetic/case_smoke.json --out /tmp/demo
python3 scripts/validate.py --out /tmp/demo --case examples/synthetic/case_smoke.json
```

示意输出（节选，实际数值以运行结果为准）：

```json
{"status":"ok","case_id":"synthetic-smoke-001","rows_in":11,"rows_out":10,
 "duplicates_removed":1,"issues":4,"self_check_ok":true}
```

```csv
record_id,sample_id,analyte,value,date,note
R0001,S-001,Lead,12.5,2023-01-05,Café control
R0002,S-002,Lead,,2023-01-06,
R0006,S-005,Lead,3.5,2023-09-01,decimal comma export
```

`R0002` 的 `value` 为空是**有意**的：原值 `NA` 属录入缺失，留空并在 `cell_status.csv` 记账，
不插补、不当 0。

## 10. 文件地图

```
SKILL.md                     本文件：调用方式与规则
config/cleaning_policy.json  缺失词表、哨兵码、单位别名与换算表、去重与报告策略
scripts/clean.py             清洗引擎（结构发现→分类→去重→换算→超限→报告→契约）
scripts/validate.py          独立校验器（重读产物，交叉检查）
scripts/probe.py             结构探针（清洗前确认发现了什么）
scripts/selftest.py          合成示例回归（改 Skill 后一条命令验证不回归）
scripts/profile.py           字段画像 + 图表建议 + 可画图数据（统计/图表依据）
scripts/ab_bench.py          同输入 A/B 基准（朴素基线 vs 本 Skill，增益证据）
references/WORKFLOW.md       方法细节、判定依据与取舍
references/RESULT_SCHEMA.md  每个输出文件的字段说明
references/TROUBLESHOOTING.md 失败模式与处置（第 7 节的展开）
examples/synthetic/          合成示例与说明（非官方案例、非预制答案）
examples/synthetic/compare.py 朴素基线 vs 本 Skill 的 A/B 对照（合成数据，可复跑）
examples/synthetic/case_multitable.json 三表对齐示例（主键大小写/空格归一）
templates/                   数据字典模板、case 骨架与「用到自己课题」的改法
```

## 11. 版本与边界

- 版本：1.0.0；无第三方依赖；结果确定性（无随机、稳定排序）。
- 适用边界：结构化表格清洗与质量报告。不适用于图像/信号原始数据、需要统计建模的任务。
- 已知限制：单位换算表覆盖质量浓度、物质的量浓度、质量、体积、时间、温度；
  其他量纲需在 `config/cleaning_policy.json` 增补后才能换算。日期 `dd/mm` 与 `mm/dd`
  同时合法时按「日在前」解释并在台账标记，需人工确认。
