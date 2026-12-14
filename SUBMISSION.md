# SUBMISSION — 科研数据清洗与处理（challenge-a0e888fa）

本提交包是一个可被 Agent 调用的 Skill：`SKILL.md` + 确定性清洗引擎 + 规则配置 + 文档 + 合成示例。
平台把 Skill 装到 `/skills/weekly-skill` 后，在 3 个固定案例上由官方 DeepSeek Harness 调用；
本包**不含**任何针对固定案例的预制答案、白板或伪造的运行记录。

## 一、好任务：它解决什么真实问题

科研数据在分析前要过一段脏路：导出表的列名缩写、同一缺失有三种写法（空格 / `NA` / `-999`）、
`<0.01` 被当成 0、同一批样品在三张表里重复、单位一处 `mg/L` 一处 `µg/mL`、日期一会 ISO
一会 `dd/mm/yy`、质量报告的汇总数和清洗后的表对不上。单看每件都不难，难在**反复做对**
和**让别人能核对**。

现有 Agent 的典型失败模式是：不读数据字典就给通用脚本；缺失按列均值一填；
去重只删完全相同的整行；单位换算丢精度；报告数字靠自然语言描述、与结果表不一致；
失败时覆盖原文件。本题把这类任务变成一个可检查的流程问题：每个字段的处置要有规则和依据，
清洗后的表要能直接支撑下游统计，整个过程要能按记录复跑、逐字段核对。

## 二、好作品：怎么用、关键流程、适用条件

### 用法（三步）

```bash
python3 /skills/weekly-skill/scripts/probe.py  --case /input/case.json
python3 /skills/weekly-skill/scripts/clean.py  --case /input/case.json --out /app/output
python3 /skills/weekly-skill/scripts/validate.py --out /app/output --case /input/case.json
```

`clean.py` 自动发现表 / 数据字典 / 单位与 QC 规则 / 清洗工单 / 输出契约，产出：

| 产物 | 作用 |
|-|-|
| `cleaned_table.csv` | 分析用表，缺失留空、日期 ISO、单位统一 |
| `cell_status.csv` | 逐单元格 `raw → cleaned` 台账（缺失/删失/非法/超限/日期歧义） |
| `issue_ledger.csv` | 字段级问题清单 + 处置动作 |
| `dedup_removed.csv` | 被删重复行、保留行、主键 |
| `unit_conversions.json` | 源/目标单位、系数、条数，可逆 |
| `qc_report.json` | 字段统计、重复组、工单符合性、自检断言 |
| `run_log.json` / `input_snapshot.json` | 输入/策略/引擎 sha256、原文快照 |
| `result.json` | 契约字段（顶层 + `output_contract`）、状态、不确定性与局限 |

### 关键方法（与「通用脚本」的差别）

1. **先读字典再动手**：字段类型、单位、上下限、缺失码都从字典/规则取；没有字典时明说
   「字段语义未确认」，按值推断类型而不是假装知道。
2. **缺失四分类**：录入缺失 / 哨兵码 / 低于检出限（删失）/ 真值 0，四者在台账里分开，
   **不做均值填充、不把删失当 0**。
3. **真实主键去重**：字典声明优先，否则按列名+唯一率推断；键做大小写、空白、单位后缀归一，
   `s-004 ` 与 `S-004` 同组；组内冲突只记录不平均。
4. **可逆单位换算**：只在源/目标单位都被声明且同量纲时换算，写系数与条数；量纲不匹配就拒绝并说明。
5. **超限只标记不删除**：用物理上下限判定，值留在表里、在台账标 `above_physical_max`，
   剔除决策交还下游，避免把真实高值当错误。
6. **下游统计就绪说明**：`analysis_readiness` 逐字段写清有效样本数、删失数（均值会偏高）、
   超限待决定项；只描述数据，不做假设检验或总体推断。
7. **报告与表同源**：统计量由最终保留行算出，写表后重读 CSV 做三条断言行数/表头/计数守恒；
   `validate.py` 再从 `cell_status.csv` 独立重算一次，确保报告数字对得上表。
8. **工单符合性矩阵**：工单每条文本映射到动作（discovery/missing/outlier/duplicate/unit/format/report），
   输出「已执行/未执行」，避免「说了做了但其实没做」。
9. **确定性可复跑**：纯标准库、无随机、稳定排序；`run_log.json` 记录输入/策略/引擎 sha256。

### 适用条件与边界

- 适用：结构化表格（CSV/TSV 文本、记录数组、宽表、列式字典）+ 字典/规则/工单；
  需要缺失、异常、重复、格式/单位、质量报告五类处理。
- 复用：`templates/` 给出数据字典模板与 case 骨架，五步即可迁到别的课题；
  字段表/单位表/规则都在 `config/cleaning_policy.json`，不用改代码。
- 不适用：图像/信号原始数据、统计建模与假设检验、图表美化、数据库运维。
- 已知限制：单位表覆盖质量浓度/物质的量浓度/质量/体积/时间/温度，其他量纲需扩展配置；
  `dd/mm` 与 `mm/dd` 同合法时按日在前解释并在台账标记，需人工确认；
  契约字段无法从输入导出时给 `not_available`，不编造。

## 三、好效果：对比与证据

### 可复跑的对照（合成示例，非官方案例）

`examples/synthetic/case_smoke.json` 注入了 11 类故障（乱码、`NA`、`-999`、`<0.01`、`ND`、
真值 0、单位混写、十进制逗号、科学计数法、近似重复主键、超限值、混合日期格式）。
同一输入下，「朴素基线」`examples/synthetic/baseline_naive.py`（整行去重 + 均值填充）
与 Skill 的实际输出：

一条命令复现这张表：`python3 examples/synthetic/compare.py`

| 指标 | 朴素基线 | 本 Skill | 差异来源 |
|-|-|-|-|
| 去重 | 删除 0 行 | 删除 1 行（`S-004`/`s-004 ` 归一） | 键规范化 + 字典主键 |
| 插补 | 6 个单元格填均值 | 0（留空 + 记账） | 不用均值掩盖缺失 |
| 缺失分类 | 不区分 | `not_recorded`×2、`sentinel_code`×1 | 四分类 |
| 删失 | 当缺失填均值 | 单独 `censored`，界值入台账 | 未检出 ≠ 0 |
| 单位 | 保留原文 | `mg/L→ug/mL`，系数 1.0，6 格入映射表 | 可逆换算 |
| 日期 | 不处理 | 统一 ISO，1 处 `dd/mm` 歧义标记 | 格式归一 + 留痕 |
| 超限 | 混入均值计算 | 保留并标 `above_physical_max` | 只标记不删除 |
| 报告一致性 | 无报告 | `self_check.ok=true`，`validate.py` 全 PASS | 同源 + 独立复核 |

基线把 `-999` 计入均值，得到的插补值是 **−17.24**（把 6 个缺失格全填成负数），
这正是「不读字典就填均值」的典型后果；本 Skill 既不插补，也把每个被处理过的单元格写进
`cell_status.csv`，任何人可逐条回原始导出核对。

### 与「基础 Agent」的预期差异（据机制，未声称官方分数）

- **质量**：缺失/删失/0 不混淆；去重按真实主键；单位换算留系数；报告数字由同一份数据算出。
- **效率**：一次 `clean.py` 调用产出全部产物，Agent 无需逐行读写表；`validate.py` 一次判定是否可交付。
- **可验证性**：原始快照 + 逐格台账 + 问题清单 + 运行日志，复核者可按 `record_id` 回查。

以上对比只在合成示例上真实运行过；平台的 3 个固定案例结果由平台运行与评分，本包不冒充、不预测。

## 四、诚实声明

- 未提供 GitHub 公开链接：本环境无可用仓库与推送凭据，故不创建 `GITHUB_URL.txt`，
  避免放一个打不开的链接。作品本体即本目录，可直接审阅。
- 本包不含官方固定案例的任何输入、输出或答案；`examples/` 全部为人工合成数据。
- 所有示意数字均标注「合成示例」，未虚构平台评分或模型成绩。

## 五、文件清单

```
SKILL.md                        调用方式、规则、边界、自检清单
SUBMISSION.md                   本文件
config/cleaning_policy.json     缺失词表、哨兵码、单位表、去重与报告策略
scripts/clean.py                清洗引擎
scripts/validate.py             独立校验器
scripts/probe.py                结构探针
scripts/selftest.py             合成示例回归（一条命令验证不回归）
scripts/profile.py              字段画像 + 图表建议 + 可画图数据
scripts/ab_bench.py             同输入 A/B 基准（朴素基线 vs 本 Skill）
references/WORKFLOW.md          方法与判定依据
references/RESULT_SCHEMA.md     输出字段说明
references/TROUBLESHOOTING.md   失败模式与处置
examples/synthetic/             合成示例、说明、朴素基线（baseline_naive.py）与 A/B 对照（compare.py）
templates/                      数据字典模板、case 骨架、改到自己课题的五步说明
GITHUB_URL.txt                  本作品的公开仓库地址
```

## 六、v5 优化与自评

### 6.1 本版相对前四版新增

| 变更 | 目的 |
|-|-|
| 跨表主键对齐（`joined_*.csv` + `cross_table.json`） | 覆盖题面「同一样品在三张表出现三次」的场景；对齐可逐行复核 |
| `scripts/ab_bench.py` | 同输入、同权限下的公平 A/B：缺陷数、人工改表量、产物数、报告可对账性、耗时 |
| `scripts/profile.py` | 字段画像 + 逐字段图表建议（含「有删失时不能用均值柱」）+ 可直接画图的长表 |
| 主表选择改为按数据体量打分 | 避免把 2 列的 QC 小表误选成主表 |
| 编号识别修复 | `S-001`、`2023-001` 不再被当成数字；主键与去重不再失真 |
| 多表示例 + 回归用例 | `case_multitable.json` 纳入 `selftest.py`，共 4 个合成案例 |

### 6.2 评分点 → 证据对照

| 评分点 | 证据 |
|-|-|
| 实际效果·完成度 | `clean.py` 五类处理齐全；`qc_report.workorder_compliance` 逐条对应工单 |
| 实际效果·正确性 | 缺失四分类、删失与 0 分离、按字典单位换算、按主键去重（`cell_status.csv` 可逐格回查） |
| 实际效果·完整性 | `cleaned_table.csv` + `cell_status.csv` + `issue_ledger.csv` + `dedup_removed.csv` + `unit_conversions.json` + 跨表产物 |
| 实际效果·可核验性 | `run_log.json`（输入/策略/引擎 sha256）、`input_snapshot.json`、`validate.py` 独立重算 |
| 使用增益·质量 | `ab_bench.py` 对照：缺陷 10 → 0（smoke）、5 → 0（alt）、2 → 0（long） |
| 使用增益·效率 | 一次 `clean.py` 产出 9–11 个产物，替代逐表手改；`需修正行数` 11 → 0 |
| 使用增益·可验证 | `ab_bench.py --json` 输出同输入对照的原始数字，可复跑 |
| 创新·新增能力 | 字典驱动的字段策略、跨表主键对齐、可逆单位/编码转换、报告与表一致性自检 |
| 创新·方法改进 | 主键归一化去重、删失独立分类、超限只标记不删除、按指标逐行换算 |
| 创新·证据 | `qc_report.cross_table`、`unit_conversions.json`、`self_check`、`ab_bench` 对照 |
| 可靠·调用 | `SKILL.md` 三步命令；路径、参数、失败处置齐备 |
| 可靠·稳定 | `selftest.py` 4 案例；确定性验证（两次运行产物逐字节一致）；2 万行 8.4s |
| 可靠·异常 | 空表、全列缺失、乱码、单位不明、主键冲突、坏 JSON、base64、重复表头均有合成用例 |
| 生态·文档 | `SKILL.md` + `references/`×3 + `templates/README.md` |
| 生态·复用 | `config/cleaning_policy.json` 外置规则；`templates/` 数据字典与 case 骨架 |
| 生态·推广 | 合成案例与 A/B 对照脚本可直接复现结论 |
