# 清洗方法说明（WORKFLOW）

本文件解释 `scripts/clean.py` 每一步的判定依据，供复核者逐条对照。所有步骤都是确定性的：
同一输入 + 同一策略 → 同一输出（排序稳定、无随机数、无时间戳进入数据）。

## 0. 证据链

```
case.json ──sha256──┐
                    ├─→ run_log.json ──→ result.json（artifacts + sources）
policy.json ─sha256─┘
        │
        ├─→ cleaned_table.csv ──→ 下游统计
        ├─→ cell_status.csv   ──→ 逐格复核（raw → cleaned）
        ├─→ issue_ledger.csv  ──→ 字段级问题清单
        ├─→ unit_conversions.json（可逆）
        └─→ qc_report.json（自检：重读 CSV 对账）
```

## 1. 解码

| 现象 | 处置 | 依据 |
|-|-|-|
| BOM（`\ufeff`） | `utf-8-sig` 解码 | Excel 导出常见 |
| 纯 Latin-1 | 先试 UTF-8，失败再 Latin-1 | 最小破坏原则 |
| `Ã©` / `â€“` 乱码 | cp1252/latin-1 编码回 UTF-8 重解，成功且不再含乱码才采用 | 典型「UTF-8 被按 cp1252 读」 |
| 全角数字、`−`（U+2212） | NFKC + 显式映射 | 中文排版/仪器软件常见 |

## 2. 结构发现

- 遍历 JSON 全部路径，对每个候选打分：记录数组 > 二维数组 > 带分隔符文本 > 列式字典；
  路径含 `table/data/sheet/rows` 加分；路径像字典/规则/契约的扣到 0（避免把数据字典当表）。
- 同内容多路径（例如 `$.tables.x` 与其 `$.tables.x.records`）按「列名+行数+首行哈希」去重。
- 找不到内联表时，只扫描 `case.json` 同目录与 `input/` 子目录的 `*.csv|*.tsv|*.txt` 兜底；
  排除输出目录与本引擎自身产物，**不扫描 Markdown 文档**（说明性表格不是数据）。
  扫描所得的表在 `uncertainty` 标注低置信。
- 转录表常见的「表头下一整行是单位」写法会被识别：若首行数据里 ≥80% 的单元格是已知单位
  （`mg/L`、`%`、`h`…），该行不作为数据，而是并入列名（`Blank` → `Blank (mg/L)`），
  单位随后进入换算与量纲判断。

## 3. 字段定型

1. 字典 `type` 声明优先（`number/int/float`、`date/datetime`、`text/string`）。
2. 否则抽样 200 个非空值：≥80% 可解析为数值 → number；≥80% 可解析为日期 → date；否则 text。
3. 定型只决定解析器，不改变原值；解析失败会保留 raw 并记 `invalid`。

## 4. 缺失分类（四类分开，不允许合并）

> 工单里写明的缺失码（如「-999 表示缺失」）会在本次运行中并入哨兵码集合，
> 只影响本次运行，不改配置文件。

| 原始写法 | 分类 | 表中值 | 理由 |
|-|-|-|-|
| `""`、`NA`、`NULL`、`—`、`缺` | `missing/not_recorded` | 空 | 没登记 |
| `-999`、`-9999`（字典 `missing_code` 或策略默认） | `missing/sentinel_code` | 空 | 仪器/导出约定，不是测量值 |
| `<0.01`、`≤ LOD`、`ND`、`未检出`、`BDL` | `censored/below_detection_limit` | 空（界值记在台账） | 删失数据：只能知道「小于界值」 |
| `0`、`0.0` | `valid` | 0 | 真值 0 与删失必须分开 |
| 非数值文本出现在数值列 | `invalid/unparseable_number` | 空 | 解析失败，保留 raw |

为什么删失值不填 0、也不填 LOD/2：填 0 会系统性低估；填 LOD/2 是把假设当观测。
本 Skill 的选择是**留空 + 留界值 + 记账**，把统计处置权交还下游，并在报告中标明删失条数。

## 5. 数值解析

- 先剥单位（`12.5 mg/L` → 12.5），单位文本记录在台账里。
- 千分位与十进制：同时出现 `,` 与 `.` 时，靠右者视为小数点（`1.234,56` → 1234.56，
  `1,234.56` → 1234.56）；只有 `,` 且右侧 3 位、左侧非 0 → 按千分位；否则按十进制逗号。
- 单个 `1,234` 属真歧义：默认千分位，列级可覆盖（`config` 的 `number.decimal_comma_fallback`）。
- 科学计数法 `1.2e-3`、Unicode 负号、全角数字一并处理。
- 输出有效位默认 12 位（`%.12g`），不引入额外舍入误差。

> **歧义不猜**：单个分隔符、右侧恰好 3 位、左侧非 0 的写法（`1,234`）既可能是一千二百三十四，
> 也可能是一点二三四。引擎先按**整列证据**判定（该列是否还有 `3,5` 这类十进制逗号、是否只有
> `1,234` 这类写法）；判不出就标 `ambiguous_number`，分析列留空、`__raw` 保留原串。

> **日期同理**：`01/09/2023` 在日在前与月在前两种约定下都合法时，标 `ambiguous_date`，
> 不写规范化日期，等人工按数据来源确认。

## 6. 去重

1. **先删整行完全相同的记录**（每个字段的规范化文本都相同），这一步无语义风险。
2. 授权顺序：**工单明确指定 > 字典 `primary_key/is_key/key` 声明 > 只报候选**。
   工单写了「按 sample_id 去重」就按工单字段执行并记录授权来源；工单与字典冲突时用工单并报
   `workorder_dictionary_key_conflict`。
3. **没有授权就不删**：工单与字典都没声明时，只写 `duplicate_candidates.csv`（候选组 + 行号），
   一行都不删，并在 `issue_ledger.csv` 记 `duplicate_candidates_not_removed`。
   唯一率只是候选证据，**不是删除授权**。
4. 键规范化：NFKC + casefold + 去空白/下划线/斜杠 + 去尾随 `.0`，所以 `s-004 ` 与 `S-004` 同组。
5. 组内保留：有效单元格最多者；同分取源顺序最前。落选行写 `dedup_removed.csv`（含保留行与主键）。
6. 组内冲突：非空且不等的字段写入 `duplicate_rows_conflict` 的 `detail`，**不做平均、不做合并**。

## 7. 单位换算

> 目标单位优先取字段字典的 `target_unit`；字典没写但工单明确「统一为 µg/mL」时，
> 用工单里的单位（只在文本中恰好出现一个单位时采纳，出现多个则不猜）。

- 触发条件：字典/规则同时给出源单位与目标单位，且在同一量纲组内。
- **长表（每个测量一行）**：单位的来源是「这一行的指标」，不是列头。引擎先找指标列
  （该列取值能匹配字典键 ≥50%），再按每行指标取 `unit → target_unit` 逐行换算；
  超限边界也按该行指标自己的 `min/max` 缩放。`unit_conversions.json` 里这类条目记为
  `source_unit: "per-row (by <指标列>)"`、`method: "per_row"`，并给出 `n_converted`。
  指标级计数另见 `qc_report.metrics`。
- 组：质量浓度（µg/mL、mg/L、ng/mL、µg/L、ng/L、pg/mL、g/L、mg/mL，基 µg/mL）、
  物质的量浓度（mol/L、mmol/L、µmol/L、nmol/L，基 mol/L）、质量（kg…µg，基 kg）、
  体积（L、mL、µL，基 L）、时间（s、min、h，基 s）、温度（°C/K/°F，仿射）。
- 换算式：`value_target = value_source × (base[source] / base[target])`；温度单独仿射。
- 每次换算写 `factor`、`n_converted`、`method`，`reversible=true`（乘回即还原）。
- 不同量纲（如 mg/L → mol/L 缺摩尔质量）→ 拒绝，`reason=incompatible_units`，值保持源单位。

## 7.5 跨表对齐

- 触发条件：案例里除主表外还有别的表，且与主表存在同名（规范化后）列。
- 键选择：字典声明的主键优先；否则在共享列里选**重叠率最高**的一列。
- 归一化：NFKC + casefold + 去空白/下划线/斜杠 + 去尾随 `.0`，所以 `s-001 ` 与 `S-001` 同键。
- 输出：`joined_<表>.csv`（左连接，副表列加 `<表>__` 前缀，缺失留空）+ `cross_table.json`
  （重叠率、匹配行数、仅主表、仅副表、副表重复键）。键重叠低于 30% 时记 `weak_key_overlap`，
  完全无共享列时记 `no_shared_key`，**不会强行拼接**。
- 不合并同键多行：副表重复键只计数量并保留第一条，冲突交给人工确认。

## 7.6 下游统计与作图依据

- `scripts/profile.py` 在清洗结果上产出 `profile.json`（分位、类别、范围）、
  `chart_plan.json`（逐字段推荐图型 + 理由 + 应避免的画法）、`plot_ready.csv`（长表，可直接画）。
- 规则示例：有删失 → 用 ECDF/箱线图并标注检出限，避免均值柱状图；有超限 → 箱线图叠加超限点；
  高基数文本 → 不单独作图。全部标注 `descriptive_only: true`，不做假设检验。

## 8. 超限与异常

- 只用**显式**边界：字典 `min/max/range/loq/lod` 或规则里同名键。
- 越界 → `cell_status.csv` 标 `below_physical_min`/`above_physical_max`，值**保留**在表中；
  `issue_ledger.csv` 记一条，写明「保留并标记，剔除由下游显式决定」。
- 默认不做 IQR/z-score 剔除：删失、真实高值和加样失误在数值上不可区分，贸然剔除会引入偏差。
  `config.cleaning_policy.json` 的 `outlier.mode` 保留 `flag_only`。

## 9. 报告与自检

- 字段统计：`n_total / n_valid / n_missing(按原因) / n_censored / n_invalid / n_out_of_range /
  n_distinct / min / max / bounds / bounds_sources`。
- 写表后**重读** `cleaned_table.csv`：行数、表头、`valid+missing+censored+invalid == n_total`
  三项断言写入 `qc_report.self_check`；`validate.py` 再从 `cell_status.csv` 独立重算一次。
- 工单符合性：把 workorder 每条文本映射到动作（discovery/missing/outlier/duplicate/unit/format/report），
  输出 `applied` 与 `not_applied`，避免「说了做了但其实没做」。

## 10. 契约导出

- 读 `output_contract`（dict 或 list），按键名语义映射到产物：
  含 table/data→`cleaned_table.csv`；含 qc/quality/report→`qc_report.json`；
  含 issue/problem→`issue_ledger.csv`；含 dedup/duplicate→`dedup_removed.csv`；
  含 unit/conversion→`unit_conversions.json`；含 count/rows→计数。
- 无法映射 → `{"status":"not_available","reason":…}` 并进 `uncertainty`；不猜、不编。
- 契约字段同时写入 `result.json` 顶层与 `output_contract` 子对象，兼容两种读取方式。

## 11. 复跑

```bash
python3 scripts/clean.py --case <case.json> --out <out> --policy <policy.json>
```

同样的输入与策略产生逐字节相同的 `cleaned_table.csv`；`run_log.json` 记录输入/策略/引擎的
sha256 与耗时，任何人可据此复算并比对。
