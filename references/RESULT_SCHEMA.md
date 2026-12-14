# 输出字段说明（RESULT SCHEMA）

## result.json（对外入口）

| 字段 | 类型 | 说明 |
|-|-|-|
| `schema_version` | string | 固定 `result/v1` |
| `case_id` | string | 取自输入（`case_id/id/case/task_id/name`），无则用文件名 |
| `status` | string | `success` / `partial` / `failed` |
| `summary` | string | 一句话：行数进出、字段数、问题数、去重数 |
| `artifacts` | object | 每个产物的 `path`、行数或列 |
| `quality` | object | `self_check_ok`、缺失/删失/非法/超限合计、`imputation: none` |
| `workorder_compliance` | array | 工单逐条：`step`、`detected_actions`、`applied`、`not_applied` |
| `sources` | array | 输入/策略/字典/规则的定位（含 sha256 或 JSON 路径） |
| `uncertainty` | array | 无法确定的问题与处置（不隐藏） |
| `limitations` | array | 方法边界 |
| `output_contract` | object | 按 `case.json` 的 `output_contract` 逐字段导出 |
| `<契约字段>` | any | 同上，另在顶层复制一份，兼容只读顶层的校验器 |

## qc_report.json

| 字段 | 说明 |
|-|-|
| `input` | `path`、`sha256`、`bytes`、`encoding` |
| `table` | `rows_in`、`rows_out`、`columns`、`source_path`（表在 JSON 里的路径） |
| `summary` | `rows/rows_in/rows_out/issues/fields/duplicates_removed` |
| `fields[]` | `field`、`kind`、`unit`、`target_unit`、`n_total`、`n_valid`、`n_missing`、`n_missing_by_reason`、`n_censored`、`n_invalid`、`n_ambiguous`、`n_out_of_range`、`n_distinct`、`min`、`max`、`median`、`p25`、`p75`（按有效数值计算，删失/缺失/歧义不计入）、`descriptive_only`、`bounds`、`bounds_sources`、`rule` |
| `metrics[]` | 长表才有：每个指标的 `rows` 与该指标下每个数值列的 `n/valid/missing/censored/invalid/out_of_range/unit` |
| `duplicates` | `key_columns`、`key_source`、`method`、`groups`、`removed`、`details[]` |
| `cross_table` | 多表时才有：`tables[]`（每张副表：`key`、`overlap_ratio`、`matched_rows`、`only_in_primary`、`only_in_other`、`duplicate_keys_in_other`、`artifact`）与 `joined_artifacts[]`；无可靠共享键时 `status=no_shared_key` |
| `unit_conversions[]` | 同 `unit_conversions.json` 的 `entries` |
| `workorder_compliance[]` | 工单符合性矩阵 |
| `analysis_readiness[]` | 下游统计前必须知道的事：`n_valid`、删失/超限/无法解析的条数、`needs_decision_before_statistics`、`descriptive_only: true`、`population_inference: not performed` |
| `imputation` | `policy: none` 及理由 |
| `diagnostics` | 字典/规则/表候选/契约在 JSON 中的路径 |
| `self_check` | `ok` 与三条断言的实际值（行数、表头、计数守恒） |
| `contract` | `path`、`source`（`case.json:…` 或 `default(no contract declared in case.json)`）、`fields`、`unresolved` |

## cleaned_table.csv

- 首列 `record_id`（`R0001` 起，对应源顺序），其余为原字段（列名归一后）。
- **每个字段**各带两列：`<列>__raw`（原始字符串，逐字保留）与 `<列>__status`（固定枚举）。
- 分析列（原列名）：可计算时输出数值 / ISO 日期；缺失、删失、歧义、非法一律留空。
- 超限值保留在分析列，状态为 `out_of_range`，是否剔除由下游显式决定。
- **空的分析单元格必有 `cell_status.csv` 对应行**（`validate.py` 校验）。

### 状态枚举

| 状态 | 含义 |
|-|-|
| `valid` | 正常值 |
| `missing` | 空白或 `NA`/`NULL` 等录入缺失 |
| `sentinel` | 仪器缺失码（如 `-999`） |
| `censored` | 低于检出限（`<0.01`、`ND`、`未检出`），原串在 `__raw` |
| `out_of_range` | 超出字典/规则的物理范围，值保留 |
| `invalid` | 无法解析（原串在 `__raw`） |
| `converted` | 做过单位换算（系数见 `unit_conversions.json`） |
| `ambiguous_number` | 千分位/小数逗号两解，未强行解释 |
| `ambiguous_date` | `dd/mm` 与 `mm/dd` 两解，未强行解释 |
| `normalized` | 文本被 NFKC/空白归一，原串在 `__raw` |
| `encoding_repaired` | 乱码回译（如 `CafÃ©` → `Café`），原串在 `__raw` |

## cell_status.csv

`record_id, source_row, field, status, reason, raw_value, cleaned_value`

- `status`：`valid` / `missing` / `censored` / `invalid`
- `source_row`：该单元格来自输入表的第几行（1 基），与 `source_rows.csv` 对应。
- `reason`：`not_recorded`、`sentinel_code`、`below_detection_limit`、`unparseable_number`、
  `unparseable_date`、`ambiguous_dd_mm_vs_mm_dd_interpreted_day_first`、`excel_serial_decoded`、
  `unit_converted`，以及超限标记 `below_physical_min` / `above_physical_max`
- 只列非平凡单元格（缺失/删失/非法/超限/日期歧义）；正常值不逐条列出以控制体积。

## source_rows.csv

`source_row, disposition, record_id, kept_row, reason`

- 每个源行一条，`disposition` 取 `kept` / `removed` / `candidate` / `dropped_blank` /
  `dropped_repeated_header`；`kept` 行给出保留后的 `record_id`，`removed` 行给出 `kept_row`。
- 用于在不连接 `cell_status.csv` 的情况下复原"源表每一行去了哪里"。

## issue_ledger.csv

`row, field, issue, action, detail`

- `row` 为 `record_id` 或 `*`（字段级/全局）。
- `issue`：`unparseable_value`、`duplicate_rows_conflict`、`unit_converted`、
  `ambiguous_date_interpretation`、`below_physical_min`、`above_physical_max` 等。
- `action` 明确「保留/标记/删除/拒绝换算」，不写模糊表述。

## dedup_removed.csv

`row, source_index, reason, kept_row, key`

- `source_index` 是原表 1 基行号，便于回到原始导出定位。
- `key` 是规范化后的主键值（JSON）。

## unit_conversions.json

`{"schema_version":"unit-map/v1","case_id":…,"entries":[…]}`，每条：

| 字段 | 说明 |
|-|-|
| `field` | 字段名 |
| `source_unit` / `target_unit` | 源/目标单位（来自字典或规则） |
| `applied` | 是否真的换算 |
| `factor` | 乘数（仿射温度时为 `null`，看 `method`） |
| `method` | `linear` / `affine_temperature` / `identity` |
| `n_converted` | 实际换算的单元格数 |
| `reason` | 未换算时的原因（`no_target_unit_declared`、`incompatible_units:…`） |
| `reversible` | 是否可无损还原 |

## run_log.json

`case_id`、`skill_version`、`python`、`policy.sha256`、`engine_sha256`、`input_sha256`、
`deterministic`（无随机）、`steps[]`、`elapsed_seconds`。
