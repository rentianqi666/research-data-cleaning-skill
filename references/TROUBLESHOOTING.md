# 失败模式与处置（TROUBLESHOOTING）

先跑 `probe.py` 看发现结果，再按现象查表。所有处置都以「不编造、不静默」为前提。

## A. 引擎报错或找不到数据

| 现象 | 原因 | 处置 |
|-|-|-|
| `no tabular data found ...` | 表不在 `case.json`，或在独立文件里，或路径嵌套太深 | 1) `probe.py` 看 `tables`；2) 把数据文件放到 `--case` 同目录或 `input/` 子目录，引擎会扫描；3) 仍无则如实报告「输入缺表」，`result.json.status=failed` |
| `JSONDecodeError` | `case.json` 被截断/带 BOM/编码异常 | 用 `probe.py` 看 `encoding`；必要时 `python3 -c` 手工读取修复副本到 `/app/work/case_fixed.json`，`--case` 指向它，并在报告注明修复动作 |
| 表是 base64 或嵌在 `files:[{name,content}]` | 导出损坏或打包方式特殊 | 引擎会自动尝试 base64→文本、嵌入内容→按分隔符解析；仍失败时把解码后的文本另存为 `/app/work/table.csv` |
| 表里有重复表头行 / 整行空白 | 分页转录 | 引擎自动剔除并在 `issue_ledger.csv` 记 `repeated_header_rows_removed`，行号可回查 |
| `KeyError` / `TypeError` | 结构超出引擎假设（如顶层是数组） | 顶层数组会被包成 `{"payload": …}`；仍失败时把可疑片段另存为最小复现文件再跑，报告里写明 |
| 输出 `status=failed` | 引擎捕获到异常并写了失败结果 | 读 `result.json.error`；修好后重跑；不要把 failed 改成 success |

## B. 发现结果不对

| 现象 | 处置 |
|-|-|
| `dictionary.path` 为 `null` | 字典键名不常见或结构是「列表套对象」；引擎会尝试 `[{name, unit}]` 形式；仍无 → 报告注明「字段语义未确认」，类型按值推断 |
| 选中了错误的表 | 看 `probe.py` 的 `tables[]`：把目标表写成独立 CSV 放到 `--case` 同目录，或先人工确认列数/行数再改调用 |
| `rules.count` 为 0 | 规则可能写在 `task.md` 文本里；读 `task.md`，把关键上下限/单位补进 `config/cleaning_policy.json` 的覆盖文件（`--policy`），并在报告说明来源 |
| `workorder` 为空 | 任务说明可能在 `task.md`；仍按通用清洗流程执行，并在 `limitations` 注明「工单文本不可解析」 |

## C. 清洗结果可疑

| 现象 | 排查 |
|-|-|
| 某数值列大量 `unparseable_number` | 看 `cell_status.csv` 的 `raw_value`：是否带单位/百分号/范围写法（`10-20`）；范围写法应人工确认后按约定拆分或标 invalid |
| 删失被算成 0 | 检查原文是否为 `0`；只有 `<LOD`/`ND`/`未检出` 才是删失。若字典把 `0` 定义为未检出，用 `missing_code` 覆盖 |
| 去重删太多 | 看 `qc_report.duplicates.key_columns`：若推断键恰好是低基数列（如 `batch`），把字典 `primary_key` 显式写上再跑 |
| 去重删太少 | 键里有空格/大小写差异时应已被归一；若 `mode=report_only`，说明主键是推断的且置信度不足，候选在 `duplicate_candidates.csv`，需人工确认 |
| 去重删太多 | 检查字典是否声明了 `primary_key`；未声明时引擎只在唯一率 ≥0.95 才自动删 |
| 多表没被对齐 | 跨表对齐默认关闭，需要 `--cross-table` 显式开启；单表案例不产生该产物 |
| 单位换算没发生 | `unit_conversions.json` 的 `reason`：`no_target_unit_declared` → 字典缺目标单位；`incompatible_units:*` → 量纲不同（如质量浓度↔物质的量浓度需摩尔质量） |
| 换算系数看起来反了 | 系数定义为 `target = source × (base[source] / base[target])`；核对 `base` 表（基单位在 `config` 里注释） |
| 日期整体偏移 | `dd/mm` 与 `mm/dd` 同合法时按「日在前」；台账有 `ambiguous_*` 标记，需人工确认 |
| 超限值消失了 | 不应消失：引擎只标记不删除；若表里没有，检查是否被重复删除或被下游脚本覆盖 |

## D. 校验失败（validate.py FAIL）

| 失败项 | 处置 |
|-|-|
| `row_count_consistent` | 表被手工改过；重跑 `clean.py`，不要手改 `cleaned_table.csv` |
| `field_counts_consistent` | `qc_report.json` 与 `cell_status.csv` 不一致；重跑，禁止手改报告数字 |
| `every_empty_cell_explained` | 表里有空单元格但台账没记录；通常是手改表导致，重跑 |
| `contract_fields_present` | `result.json` 缺契约字段；检查 `qc_report.contract.unresolved`，按 `SKILL.md` 第 7 节补 `not_available` 而不是编值 |
| `artifacts_exist` | 产物路径缺失；确认 `--out` 未被清理 |

## E. 环境与预算

| 现象 | 处置 |
|-|-|
| `python3` 不存在 | 试 `python`；评测镜像两者其一可用 |
| 无写权限 `/app/output` | 改写到 `/app/work/output`，交付时明确说明实际路径 |
| 接近 900s / 64 次请求 | 先跑一次 `clean.py`（一次请求内完成），只用 `probe.py` 处理异常结构，避免逐行交互 |
| 输出过大 | 引擎已只对非平凡单元格记账；超大表可加 `--policy` 关闭 `reporting.include_per_row_ledger` |

## F. 保持诚实的三条底线

1. 契约字段推不出来 → `not_available` + 原因，不编数值。
2. 缺失/删失 → 留空 + 记账，不均值填充、不填 0。
3. 超限 → 保留 + 标记，是否剔除写清楚由谁决定。
