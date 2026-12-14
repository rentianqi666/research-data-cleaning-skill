# 模板：把本 Skill 用到你自己的课题上

三个文件、五步：

1. **`data_dictionary_template.json`** —— 复制成 `my_dictionary.json`，把每个 `[_]` 占位符换成你的
   字段名和说明。最少要写清：`type`（number/date/text）、`unit`、`target_unit`、`min`/`max`、
   `missing_code`、`primary_key`。不知道的就留空，引擎会按值推断并在报告里注明「语义未确认」。
2. **`case_skeleton.json`** —— 复制成 `my_case.json`，把 `data_dictionary`、`table`（或 csv 路径）、
   `workorder`、`output_contract` 换成你的内容。
3. 跑：

```bash
python3 scripts/probe.py --case my_case.json          # 先确认它认出了哪张表、哪些字段
python3 scripts/clean.py --case my_case.json --out out
python3 scripts/validate.py --out out --case my_case.json
```

4. 看 `out/qc_report.json` 的 `contract.unresolved` 与 `uncertainty`：需要你决定的事项会列在那里。
5. 把 `out/cleaned_table.csv` 交给下游统计；要复核某个值时，按 `record_id` 在
   `cell_status.csv` 里查它原来的写法和处置原因。

## 常见改法

| 你的情况 | 改哪里 |
|-|-|
| 湿度/温度这类非质量浓度单位 | 在 `config/cleaning_policy.json` 的 `units.conversions` 里加一组 `base` 系数 |
| 缺失码不止 `-999` | 字典里 `missing_code` 写成列表 `[-999, -9999]`，或改策略的 `sentinel_codes` |
| 主键是「受试者+访视」两列 | 字典两列都写 `"primary_key": true` |
| 表是长表（一行一个指标） | 字典按**指标名**建键，值里写该指标的 `unit`/`target_unit`/`min`/`max` |
| 一个 case 里有多张表 | 用 `--table-path` 指定 JSON 路径片段，例如 `--table-path measurements` |

模板里的 `_comment`/`_template` 键只是说明，删掉不影响运行。
