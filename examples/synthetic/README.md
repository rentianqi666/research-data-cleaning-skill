# 合成示例（非官方案例、非预制答案）

`case_smoke.json` 是**人工合成**的小案例，只用来演示接口与故障处理，
与 Playground 的固定案例无关，也不构成任何预置答案。

另外两个同目录文件同样是合成的：

| 文件 | 演示什么 |
|-|-|
| `case_alt.json` | 分号分隔、字典写成 `[{name, unit, type}]` 列表、无输出契约（走默认契约）、`subject`+`visit` 组合去重 |
| `case_long.json` | 长表（一行一个测量），单位与上下限**按指标**声明，逐行换算 `mg/L→µg/mL` 并按各自范围判超限 |

## 注入了哪些故障

| 故障 | 注入位置 | 期望处理 |
|-|-|-|
| Excel 式乱码（UTF-8 被按 cp1252 读） | `note`：`CafÃ©` | 回译为 `Café` |
| 录入缺失 | `value`：`NA`、空串 | `missing/not_recorded`，表中留空 |
| 哨兵码 | `value`：`-999` | `missing/sentinel_code`，表中留空 |
| 删失 | `value`：`<0.01`、`ND` | `censored/below_detection_limit`，不填 0 |
| 真值 0 | `value`：`0` | 保留为 `valid`，与删失区分 |
| 数值里混单位 | `value`：`12.5 mg/L` | 解析为 `12.5`，单位换算按字典 |
| 十进制逗号 | `value`：`3,5` | 解析为 `3.5` |
| 科学计数法 | `value`：`1.2e-3` | 解析为 `0.0012` |
| 近似重复主键 | `S-004` 与 `s-004 `（大小写+空格） | 归一同键，保留更完整的一行 |
| 超限值 | `value`：`912`（上限 500） | 保留并标记 `above_physical_max` |
| 日期格式混杂 | `2023-01-05` / `2023/01/07` / `01/09/2023` | 统一 ISO；`dd/mm` 歧义标记待确认 |

## 运行

```bash
python3 scripts/clean.py    --case examples/synthetic/case_smoke.json --out /tmp/demo
python3 scripts/validate.py --out /tmp/demo --case examples/synthetic/case_smoke.json
```

## 期望的关键结果（截至 1.0.0）

- `rows_in=11`，`rows_out=10`（删除 1 条重复）。
- `value` 字段：`n_valid=6`、`n_missing=3`（`not_recorded`×2 + `sentinel_code`×1）、
  `n_censored=1`、`n_out_of_range=1`。
- `unit_conversions.json`：`value` 由 `mg/L` → `ug/mL`，`factor=1.0`，`n_converted=6`。
- `qc_report.self_check.ok=true`，`validate.py` 全 PASS。

数值以实际运行为准；若与上表不符，说明引擎版本或策略被改动过，请核对 `run_log.json` 的 sha256。
