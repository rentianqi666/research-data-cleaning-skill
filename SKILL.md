---
name: research-data-cleaning
description: 把脏的科研表格数据清洗成可直接做下游统计的分析表，并产出字段级质量报告、逐单元格原值/状态台账、可逆单位映射与运行日志；清洗后的表保留每个原始值（<col>__raw）与状态（<col>__status），报告数字必须与结果表逐条对得上。Use when a case provides raw or aggregated tables (CSV text, record lists, wide exports), a data dictionary, per-metric unit/QC rules and a cleaning workorder, and asks for cleaned data, a data-quality report, or audit evidence about missing values, censored values, outliers, duplicate records and format/unit conversion. Not for statistical modelling, hypothesis testing, figure styling, or database administration.
---

# 科研数据清洗与处理（research-data-cleaning）

给 Agent 调用的一次性清洗流水线：读数据字典与工单 → 判定每个字段的语义与量纲 →
按规则清洗 → 出表 + 出报告 + 留下可复核证据。核心原则：**不臆造、不插补、不静默改值、
报告与结果表必须由同一份数据算出、每个原始值在主表里可回查**。

## 1. 什么时候用 / 不用

用：

- 输入里有表格（CSV/TSV 文本、记录数组、宽表、列式字典）、数据字典/字段说明、单位或 QC 规则、
  以及一份清洗工单（workorder）。
- 要求区分「未检测 / 低于检出限 / 录入缺失 / 真值 0」，识别重复记录，换算单位或格式，
  产出字段级问题清单与数据质量报告。

不用：

- 统计建模、假设检验、显著性比较（本 Skill 只出描述性核对，不做总体推断）。
- 出版级图表美化、论文写作、数据库运维与权限治理。**本 Skill 不生成图片**，只给出作图所需的
  数据与注意事项。
- 输入里没有实际表格、只有文字描述时：明确说明缺什么，不要凭空造数据。

## 2. 快速开始（一条命令）

在评测环境里，输入固定为 `/input/case.json`（有时同目录还有 `task.md`），工作目录 `/app/work`，
最终产物写 `/app/output`。

```bash
python3 /skills/weekly-skill/scripts/clean.py --case /input/case.json --out /app/output
```

`clean.py` 内部完成：结构发现 → 分类 → 去重 → 单位换算 → 范围检查 → 写产物 →
**自动跑一遍独立校验**（契约字段、case_id、产物存在、计数守恒、台账闭环），
结束时打印 JSON 摘要与 `all_pass`，并写出 `validation.json`。
只有 `all_pass=false` 时才需要单独排查：

```bash
python3 /skills/weekly-skill/scripts/validate.py --out /app/output --case /input/case.json
```

可选工具（不在默认主路径上，按需调用）：

```bash
python3 /skills/weekly-skill/scripts/probe.py    --case /input/case.json   # 结构不明时先看它认出了什么
python3 /skills/weekly-skill/scripts/profile.py  --out /app/output        # 字段画像 + 作图注意事项
python3 /skills/weekly-skill/scripts/clean.py    --case /input/case.json --out /app/output --cross-table  # 显式开启跨表对齐
python3 /skills/weekly-skill/scripts/selftest.py                          # 改动本 Skill 后的回归
```

依赖：只用 Python 3.8+ 标准库（无 pandas/numpy、无网络），离线可跑。

## 3. 输入契约（case.json 可能长什么样）

引擎不假设固定 schema，按内容发现：

| 元素 | 识别方式 | 常见键名 |
|-|-|-|
| 表格 | 记录数组 / 二维数组 / 带分隔符的文本 / 列式字典 / 指向 csv 的相对路径 / 嵌入式文件（含 base64） | `table`, `tables`, `rows`, `records`, `data`, `csv` |
| 数据字典 | 值为「字段说明对象」的字典（含 unit/type/range/description…） | `data_dictionary`, `dictionary`, `schema`, `fields` |
| 单位与 QC 规则 | 路径里带 rule/qc/limit/constraint/unit 的字典或列表 | `qc_rules`, `rules`, `units`, `spec` |
| 清洗工单 | 字符串列表或含 `steps` 的字典 | `workorder`, `work_order`, `steps`, `instructions` |
| 输出契约 | 字段名 → 说明 的字典（或 `[{name:…}]` 列表） | `output_contract`, `contract`, `expected_outputs` |

内联表找不到时依次兜底：`case.json` 同目录（及 `input/` 子目录）的 `*.csv/*.tsv/*.txt`、
`files:[{name,content}]` 这类嵌入式文件（含 base64）。**不扫描** Markdown 文档（说明性表格不是数据）、
输出目录与本引擎自己的产物；扫描所得的表会在 `uncertainty` 标注低置信。多个候选表时用 `--table-path` 指定。

## 4. 输出契约（写到 `--out`）

| 文件 | 内容 | 用途 |
|-|-|-|
| `cleaned_table.csv` | 分析表：首列 `record_id`；**每个字段**都带 `<列>__raw`（原始串）与 `<列>__status`（状态枚举） | 逐格对得上原表，可直接做下游统计 |
| `cell_status.csv` | 逐单元格台账：`record_id, source_row, field, status, reason, raw_value, cleaned_value` | 复核「哪个值被改过、为什么」 |
| `source_rows.csv` | 行级溯源：每个源行的去向（`kept`/`removed`/`candidate`/`dropped_blank`/`dropped_repeated_header`）与保留行 | 不连台账也能复原全表 |
| `issue_ledger.csv` | 字段/记录级问题清单：`row, field, issue, action, detail` | 字段级 QC 清单 |
| `dedup_removed.csv` | 被删重复行（整行完全相同，或工单/字典授权的按主键去重） | 去重可复核 |
| `duplicate_candidates.csv` | 无工单/字典授权时：只列候选组，不删行 | 保守去重 |
| `unit_conversions.json` | 每个字段的源单位/目标单位/系数/条数，可逆 | 单位换算留痕 |
| `joined_<表>.csv` / `cross_table.json` | `--cross-table` 或工单出现 join/merge/对齐/合并 等词且确有多个表时生成：归一化主键左连接与匹配统计 | 跨表对齐可复核 |
| `qc_report.json` | 字段统计（缺失/删失/非法/歧义/超限/换算，数值字段含 `median`/`p25`/`p75` 并标 `descriptive_only: true`）、重复组、工单符合性、自检结果 | 数据质量报告 |
| `validation.json` | 独立校验的逐项结果与 `all_pass` | 机器可判的验收结论 |
| `run_log.json` | 输入/策略/引擎 sha256、Python 版本、步骤、耗时、确定性声明 | 复跑依据 |
| `input_snapshot.json` | 输入原文快照 | 原始值留档 |
| `result.json` | 对外结果：`case_id`、`status`、`artifacts`、`quality`、`uncertainty`、`limitations`，并把 `output_contract` 的每个字段按原键名放在**顶层** | 评测入口 |
| `profile.json` / `chart_plan.json` / `plot_ready.csv` | 仅在调用 `profile.py` 时生成：字段画像、作图注意事项、可画图长表 | 统计与作图依据 |

### 状态枚举（`<列>__status`）

`valid`｜`missing`｜`sentinel`｜`censored`｜`out_of_range`｜`invalid`｜`converted`｜
`normalized`｜`encoding_repaired`｜`ambiguous_number`｜`ambiguous_date`

- `missing` 与 `sentinel` 分开：前者是空白/`NA`，后者是仪器缺失码（`-999`）。
- `censored` 表示低于检出限，`clean` 列留空但 `raw` 列保留 `<0.01`/`ND` 原串。
- `normalized` / `encoding_repaired`：文本被空白归一或乱码回译，原串在 `__raw`。
- `ambiguous_date` / `ambiguous_number`：两种解释都合法且无格式声明时，引擎**不猜**，留空并保留原串；
  若字典/工单声明了格式（`date_format`、`decimal_style`），按声明解析，状态为 `valid`。
- `out_of_range` 的值保留在 `clean` 列（只标记、不删除）。

`result.json.status`：**四个条件同时成立**才为 `success`——①引擎自检通过；②契约字段无未解决项；
③无 `not_available` 等占位值；④契约来源不是默认兜底。任一不满足为 `partial`，
`partial_reason` 列出具体原因（如 `contract_source_default`）。
引擎自身异常时写 `failed` 并在 `error` 说明，**不产出假结果**。

契约来源：`case.json` 声明了 `output_contract` 就用它（`qc_report.contract.source` 写明路径）；
没有声明时用内置默认契约（`cleaned_table`/`qc_report`/`issue_list`/`row_count`）并标注来源。
无法导出的字段写成 `{"status":"not_available","reason":…,"evidence":[…]}` 结构对象，不编数值。
校验把以下都判为「未满足」：`none`/`null`/`n/a` 等占位字符串、空容器、路径指向的文件不存在或为空、
数值型字段给出文本；这些都会让 `status` 落 `partial` 而非 `success`。

## 5. 方法（引擎做了什么，为什么这样做）

1. **解码与修复**：BOM/UTF-8/Latin-1 依次尝试；对 `Ã©` 一类乱码做 cp1252→UTF-8 回译；
   NFKC 归一；去零宽字符；统一破折号与全角数字。
2. **结构发现**：按内容而非键名找表；相同内容的多路径候选去重；重复表头行与整行空白先行剔除并记账。
3. **字段定型**：字典声明优先；否则按样本推断 number / date / text（阈值 80%）。
3.5 **工单策略提取**：从 workorder 文本里读出可执行的授权与格式——
   去重字段（"按 sample_id 去重"）、目标单位（"统一为 µg/mL"）、日期格式（"dd/mm/yyyy"）、
   缺失码（"-999 表示缺失"）。只采纳无歧义的声明（例如出现多个目标单位就不猜），
   并在 `qc_report.workorder_compliance` 里逐条给出"已执行/证据文件"。
4. **缺失分类**：空白/`NA` → `missing`；`-999` 等哨兵码 → `sentinel`；
   `<0.01`、`ND`、`未检出` → `censored`；`0` 保留为合法值。
5. **数值解析**：剥离单位文本；处理千分位、十进制逗号、科学计数法、全角数字、Unicode 负号。
   证据优先级：字典 `decimal_style` 声明 > 整列一致性证据 > 标 `ambiguous_number`（不猜）。
6. **日期解析**：证据优先级：字典 `date_format` 声明 > 整列证据（任一天 >12 即日在前）>
   标 `ambiguous_date` 并保留原串；有声明时按声明解析。
7. **去重（授权优先）**：决策顺序是 **工单明确指定 > 字典声明主键 > 只报候选**。
   - 工单写了「按 sample_id 去重」这类指令 → 按工单字段执行并记录授权来源；
   - 工单与字典冲突 → 用工单，同时报 `workorder_dictionary_key_conflict`；
   - 两者都未声明 → 只输出 `duplicate_candidates.csv`，一行不删（唯一率只作为候选证据）；
   - 整行完全相同的记录始终可直接删除。组内数值冲突只记录、不平均。
8. **单位换算**：仅当源单位与目标单位都被声明且同量纲时换算，写系数与条数；温度用仿射变换；
   量纲不匹配则拒绝并在 `uncertainty` 说明。长表按「每行自己的指标」换算。
9. **超限**：只用字典/规则的物理上下限与检出限判定，**只标记不删除**。
10. **跨表对齐**：默认关闭；`--cross-table` 显式开启，或工单出现 join/merge/对齐/合并 等词
    （否定句除外，如「不要合并」）且确有多个表时自动开启；单表案例不误触发。按归一化主键左连接，
    输出匹配/未匹配/重复键统计；键重叠过低明确报「无可靠共享键」，不强行拼接。
11. **出报告**：统计量由最终保留行算出；写完表后**重读 CSV 复核**行列数与计数守恒，
    并对工单逐条给出「检测到的动作/已执行/未执行」矩阵。
12. **不插补**：任何缺失/删失/非法/歧义值都留空 + 记账；不推断总体统计量。这是本课题的硬约束。

## 6. 结果怎么看、怎么转述

- 先看命令输出的 `all_pass`；不是 `true` 时按 `validation_failures` 定位。
- 再看 `result.json.status` 与 `qc_report.contract.unresolved`。
- 向用户汇报时至少给：行数进出、字段数、缺失/哨兵/删失/歧义/非法/超限计数、重复删除数与保留依据、
  单位换算系数、未解决的问题与不确定性。

## 7. 异常与降级（按现象查表）

| 现象 | 处置 |
|-|-|
| `no tabular data found` | 先 `probe.py`；把发现的 csv 放到 `--case` 同目录，引擎会扫描兜底；仍无则如实报告缺表 |
| 字典/规则没被发现 | 在报告里注明「字段语义未经字典确认」，类型按值推断 |
| 无工单/字典授权的主键重复 | 会看到 `duplicate_candidates.csv` 与 `mode=report_only`；唯一率只是候选证据，需要人工确认 |
| 单位未换算 | 看 `unit_conversions.json` 的 `reason`；不要猜目标单位 |
| 契约字段 `not_available` | 保留该状态并记入 `uncertainty`；禁止编造数值 |
| `all_pass=false` | 按 `validation.json` 的失败项处理：行数不符重跑；字段计数不符检查是否手改过表 |
| 歧义过多 | 说明数据本身缺格式声明；在报告里列出 `ambiguous_*` 计数，不要强行解释 |
| 全列缺失 / 空表 | 产出 0 值行与 `n_missing=n_total` 的字段统计，并写明「该字段全部缺失，未插补」 |
| 表极大（>10 万行） | 引擎单次调用完成，不要在 Agent 侧逐行改写 |

## 8. 交付前自检清单

1. 命令输出 `all_pass: true`（或已按 `validation.json` 处置完）。
2. `result.json` 的 `case_id` 与输入一致；`status` 不为 `failed`。
3. **每个字段**都有 `__raw` 与 `__status` 两列；`status` 只取固定枚举值。
4. `qc_report.fields` 每项都有 `n_missing_by_reason`，且删失/缺失/歧义分开计数。
5. `dedup_removed.csv` 的删除数与 `qc_report.duplicates.removed` 一致。
6. `unit_conversions.json` 里 `applied=true` 的条目都有 `factor` 与 `n_converted`。
7. 未解决的问题都在 `uncertainty` 或 `limitations` 里，没有「估计值冒充观测值」。

## 9. 最小调用示例（合成数据，仅为演示接口）

`examples/synthetic/case_smoke.json` 是**合成**案例（含乱码、哨兵码、删失、十进制逗号、
近似重复主键、超限值、混合日期），仅用于验证接口，不代表任何官方案例：

```bash
python3 scripts/clean.py --case examples/synthetic/case_smoke.json --out /tmp/demo
```

示意输出（节选；实际每个字段都带 `__raw`/`__status` 两列，这里为排版省略了部分）：

```csv
record_id,sample_id,analyte,value,value__raw,value__status,date,date__raw,date__status,note
R0001,S-001,Lead,12.5,12.5 mg/L,converted,2023-01-05,2023-01-05,valid,Café control
R0002,S-002,Lead,,NA,missing,2023-01-06,2023-01-06,valid,
R0008,S-007,Cadmium,,ND,censored,2023-01-11,2023-01-11,valid,not detected
R0006,S-005,Lead,3.5,"3,5",converted,,01/09/2023,ambiguous_date,decimal comma export
```

`R0008` 的 `value` 为空是**有意**的：原值 `ND` 属删失，`value__raw` 保留原串、状态为 `censored`，
不插补、不当 0；`R0006` 的日期两种解释都合法，引擎不猜，标 `ambiguous_date`。

## 10. 文件地图

```
SKILL.md                     本文件：调用方式与规则
config/cleaning_policy.json  缺失词表、哨兵码、单位别名与换算表、去重与报告策略
scripts/clean.py             清洗引擎（结构发现→分类→去重→换算→超限→报告→内置校验）
scripts/validate.py          独立校验器（重读产物，交叉检查，输出 all_pass）
scripts/probe.py             结构探针（清洗前确认发现了什么）
scripts/selftest.py          合成示例回归（5 个案例）
scripts/profile.py           字段画像 + 作图注意事项 + 可画图数据（可选）
scripts/ab_bench.py          同输入对照（朴素基线 vs 本 Skill，仅供开发参考，不是官方成绩）
references/WORKFLOW.md       方法细节、判定依据与取舍
references/RESULT_SCHEMA.md  每个输出文件的字段说明
references/TROUBLESHOOTING.md 失败模式与处置
examples/synthetic/          合成示例与说明（非官方案例、非预制答案）
templates/                   数据字典模板、case 骨架与「用到自己课题」的改法
```

## 11. 版本与边界

- 版本：2.1.0；无第三方依赖；结果确定性（无随机、稳定排序）。
- 适用边界：结构化表格清洗与质量报告。不适用于图像/信号原始数据、需要统计建模的任务。
- 已知限制：单位换算表覆盖质量浓度、物质的量浓度、质量、体积、质量比、无量纲比值、时间、温度；
  其他量纲需在 `config/cleaning_policy.json` 增补。日期与数字的双解一律不猜，交人工确认。
