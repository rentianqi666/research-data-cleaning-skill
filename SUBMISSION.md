# SUBMISSION — 科研数据清洗与处理（challenge-a0e888fa）

本提交包是一个可被 Agent 调用的 Skill：`SKILL.md` + 确定性清洗引擎 + 规则配置 + 文档 + 合成示例。
平台把 Skill 装到 `/skills/weekly-skill`，在 3 个固定案例上由官方 DeepSeek Harness 调用；
本包**不含**针对固定案例的预制答案、白板或伪造的运行记录。

## 一、好任务：它解决什么真实问题

科研数据在分析前要过一段脏路：导出表的列名缩写、同一缺失有三种写法（空格 / `NA` / `-999`）、
`<0.01` 被当成 0、同一批样品在几张表里重复、单位一处 `mg/L` 一处 `µg/mL`、日期一会 ISO
一会 `dd/mm/yy`、质量报告的汇总数和清洗后的表对不上。单看每件都不难，难在**反复做对**
和**让别人能核对**。

现有 Agent 的典型失败模式是：不读数据字典就给通用脚本；缺失按列均值一填；
去重只删完全相同的整行；单位换算丢精度；报告数字靠自然语言描述、与结果表不一致；
失败时覆盖原文件。本题把这类任务变成一个可检查的流程问题：每个字段的处置要有规则和依据，
清洗后的表要能直接支撑下游统计，整个过程要能按记录复跑、逐字段核对。

## 二、好作品：怎么用、关键流程、适用条件

### 用法（一条命令）

```bash
python3 /skills/weekly-skill/scripts/clean.py --case /input/case.json --out /app/output
```

命令内部完成：结构发现 → 字段定型 → 缺失/删失/歧义分类 → 去重 → 单位换算 → 范围检查 →
写产物 → **独立校验**（契约字段、case_id、产物存在、计数守恒、台账闭环），
打印 `all_pass` 并写 `validation.json`。只有校验失败时才需要单独运行 `validate.py` 排查。

### 关键设计

1. **主表逐格保真**：**每个字段**（含文本/ID）在原列之外各带 `<列>__raw`（原始字符串）与 `<列>__status`
   （`valid`/`missing`/`sentinel`/`censored`/`out_of_range`/`invalid`/`converted`/
   `normalized`/`encoding_repaired`/`ambiguous_number`/`ambiguous_date`）。`<0.01`、`-999`、`NA`、`3,5` 原样留在 `__raw`，
   分析列留空 —— 既不插补，也不让原始信息从表里消失。
2. **缺失四分类**：录入缺失 / 仪器哨兵码 / 低于检出限（删失）/ 真值 0，四者在状态列与台账里分开。
3. **歧义不猜**：`dd/mm` 与 `mm/dd` 同时合法 → `ambiguous_date`；`1,234` 无法由整列证据判定 →
   `ambiguous_number`。留空、保留原串、列入 `issue_ledger.csv`。
4. **去重授权优先**：工单明确指定 > 字典声明主键 > 只报候选。工单写了「按 sample_id 去重」就按工单执行
   并记录授权；与字典冲突时用工单并报冲突；两者都未声明时只输出 `duplicate_candidates.csv`；
   整行完全相同的记录始终删除。组内数值冲突只记录、不平均。
5. **可逆单位换算**：只在源/目标单位都声明且同量纲时换算，写系数与条数；量纲不匹配就拒绝并说明。
6. **超限只标记不删除**：用物理上下限判定，值留在表内并加状态，剔除决策交还下游。
7. **报告与表同源**：统计量由最终保留行算出，写完表后重读 CSV 做计数守恒断言，
   再由 `validate.py` 从台账独立重算一次。
8. **契约实体化**：`result.json` 顶层按原键名回传 `output_contract` 的每个字段；
   无法导出的字段写成 `{"status","reason","evidence"}` 结构对象，不编数值。
   `status=success` 需要**四个条件**同时满足：引擎自检通过、契约字段无未解决项、无占位值、
   契约来源不是默认兜底；任一不满足为 `partial` 并写 `partial_reason`。
9. **跨表对齐是可选能力**：默认关闭；`--cross-table` 显式开启，或工单出现 join/merge/对齐/合并 等词
   （否定句除外）且确有多个表时自动开启；单表案例不误触发。输出匹配/未匹配/重复键统计，
   键重叠过低明确报「无可靠共享键」。
10. **确定性**：纯标准库、无随机、稳定排序；同一输入两次运行产物逐字节一致。

### 适用条件与边界

- 适用：结构化表格（CSV/TSV 文本、记录数组、宽表、列式字典）+ 字典/规则/工单；
  需要缺失、异常、重复、格式/单位、质量报告五类处理。
- 复用：`templates/` 给出数据字典模板与 case 骨架，五步即可迁到别的课题；
  字段表/单位表/规则都在 `config/cleaning_policy.json`，不用改代码。
- 不适用：图像/信号原始数据、统计建模与假设检验、图表美化、数据库运维。
- **本 Skill 不生成图片**：只给出字段画像、作图注意事项与可直接画图的数据表。

## 三、好效果：故障覆盖表（合成数据，非官方成绩）

`examples/synthetic/` 是 5 个人工合成案例，每类故障都有「输入 → 产物 → 可核对的落点」。
它们只用于证明**机制**生效，不代表任何官方分数，也不预测平台结果。

| 注入的故障 | 引擎的处理 | 可核对的落点 |
|-|-|-|
| UTF-8 被按 cp1252 读（`CafÃ©`） | 回译为 `Café` | `cleaned_table.csv` 的 `note` 列 |
| 录入缺失（`NA`、空串） | `missing`，分析列留空 | `value__raw` + `value__status` |
| 仪器哨兵码（`-999`） | `sentinel`，与缺失分开 | 同上 + `qc_report.fields[].n_missing_by_reason` |
| 低于检出限（`<0.01`、`ND`） | `censored`，保留界值原串，不当 0 | `value__raw="<0.01"`、状态 `censored` |
| 真值 0 | 保留为 `valid` | 状态列 `valid` 且值为 0 |
| 数值里混单位（`12.5 mg/L`） | 解析数值 + 按字典换算 | `unit_conversions.json`（系数、条数） |
| 十进制逗号（`3,5`） | 解析为 3.5 | `value__raw="3,5"`、`value=3.5` |
| 科学计数法（`1.2e-3`） | 解析为 0.0012 | `cleaned_table.csv` |
| 近似重复主键（`S-004` / `s-004 `） | 归一化后识别；工单/字典授权时删除并记录 | `dedup_removed.csv` |
| 主键无工单/字典授权 | 只输出候选、不删行（唯一率仅作候选证据） | `duplicate_candidates.csv`、`mode=report_only` |
| 超限值（912 > 上限 500） | 保留并标 `out_of_range` | `value__status`、`issue_ledger.csv` |
| 混合日期（`01/09/2023` 双解） | 不猜，标 `ambiguous_date` | `date__raw` 原串、状态列 |
| 分页重复表头 / 整行空白 | 先行剔除并记账 | `issue_ledger.csv` 的 `repeated_header_rows_removed` |
| 坏 JSON（智能引号/尾逗号/截断） | 有界修复并记录修复动作 | `run_log.json` 的 `repairs` |
| base64 内嵌表 | 解码后按分隔符解析 | `cleaned_table.csv` |
| 长表按指标声明单位 | 逐行按指标换算、按指标判超限 | `qc_report.metrics`、`unit_conversions.json` |
| 三表共享主键 | `--cross-table` 时左连接并统计匹配情况 | `joined_*.csv`、`cross_table.json` |

回归与稳定性（可复跑）：`python3 scripts/selftest.py` 覆盖上述 5 个合成案例，22 项断言；
两次运行 5 个产物 sha256 完全一致；2 万行 × 5 列带故障数据单次约 8.4 秒。
`scripts/ab_bench.py` 提供一个「朴素基线」对照，仅作开发参考，**不作为官方增益证据**。

## 四、诚实声明

- **公开仓库**：https://github.com/rentianqi666/research-data-cleaning-skill（Public，无需登录可打开）。
  仓库内容与本提交包一致；`GITHUB_URL.txt` 第一行是仓库地址，第二行指向 `SKILL.md`。
- 本包不含官方固定案例的任何输入、输出或答案；`examples/` 全部为人工合成数据。
- 未预测平台分数，未声称通过官方固定案例；所有示意数字均标注为合成示例。
- 平台返回的分项不可见，本包不对评分结果作任何承诺。

## 五、文件清单

```
SKILL.md                        调用方式、规则、边界、自检清单
SUBMISSION.md                   本文件
README.md                       仓库首页简介
GITHUB_URL.txt                  公开仓库地址与入口文件
config/cleaning_policy.json     缺失词表、哨兵码、单位表、去重与报告策略
scripts/clean.py                清洗引擎（含内置独立校验）
scripts/validate.py             独立校验器（重算并输出 all_pass）
scripts/probe.py                结构探针
scripts/selftest.py             合成示例回归
scripts/profile.py              字段画像 + 作图注意事项（可选）
scripts/ab_bench.py             同输入对照（开发参考，非官方成绩）
references/WORKFLOW.md          方法与判定依据
references/RESULT_SCHEMA.md     输出字段说明
references/TROUBLESHOOTING.md   失败模式与处置
examples/synthetic/             5 个合成案例、说明与对照脚本
templates/                      数据字典模板、case 骨架、迁移说明
```

## 六、本版（v8 / 代码 2.1.0）相对上一版的变更

| 变更 | 原因 |
|-|-|
| 主表增加 `<列>__raw` / `<列>__status` | 逐格对得上原表：删失/哨兵/歧义的原串不再只存在于台账 |
| 日期与数字双解不再猜测 | 避免把 `03/04`、`1,234` 静默解释成某一个值 |
| 去重改为「授权优先」：工单 > 字典 > 只报候选（唯一率仅作候选证据） | 不误删、也不挡住明确工单 |
| 跨表对齐：`--cross-table` 显式开启或工单关键词自动触发（否定句除外） | 单表案例不产生空转产物 |
| 契约字段实体化 + 独立校验内置到主命令 | `success` 需要四条件同时满足 |
| 主流程收敛为一条命令 | 评测预算内减少 Agent 的中间判断 |
| 文档与声明统一（GitHub、文件清单、命令） | 消除自相矛盾 |
| `__raw`/`__status` 覆盖到文本与 ID 字段 | 文本归一化、乱码回译也不再就地改写无痕迹 |
| 新增 `source_rows.csv` 行级溯源 | 被剔除的表头/空行/重复行有源行去向，不连台账也能复原 |
| 去重改为「工单授权 > 字典声明 > 只报候选」 | 明确工单不会被统计阈值挡住，也不退回误删 |
| 契约校验增加「值语义」与「非占位」断言 | 字段存在不等于契约满足；`not_available` 强制 partial |
| 日期/数字按字典声明解析（`date_format`、`decimal_style`） | 有证据就规范化，无证据才标歧义 |
| 工单策略提取：去重字段、目标单位、日期格式、缺失码从 workorder 文本读取 | 工单是明确的用户授权，不该被"未声明"挡住 |
| 兜底扫描隔离：只扫 case 同目录的 csv/tsv/txt，排除文档/输出目录/自产物，扫描表标注低置信 | 防止把 task.md 的说明表格当数据（会毁掉隐藏案例） |
| 失败可追溯：`failed` 时保留 `case_id` 与 `diagnosis` | 失败不再丢身份信息 |
| 重跑清旧产物：运行前清理同名产物与 `joined_*.csv` | 不混入上次残留 |
| 未执行工单步骤写入 `result.json.uncertainty` | 没做的事显式可见 |
| 描述性统计 `median/p25/p75`（`descriptive_only: true`） | 只描述观测值，不做推断 |
| 工单否定句识别（「不要合并」不触发去重/跨表） | 避免误触发 |
| 契约占位变体识别（`none`/`null`/空容器/路径空文件） | 字段存在≠契约满足 |

## 七、证据索引（文件 → 它能证明什么）

| 文件 | 能证明什么 |
|-|-|
| `cleaned_table.csv` | **每个字段**的原始串（`__raw`）、处理结果（原列）与状态（`__status`）在同一行可对照 |
| `cell_status.csv` | 每个非平凡单元格的原值、原因与处置，可按 `record_id + field` 回查 |
| `source_rows.csv` | 每个源行的去向（保留/删除/候选/空行/重复表头），可复原全表 |
| `issue_ledger.csv` | 字段级问题与动作，含重复表头、歧义、超限、换算 |
| `dedup_removed.csv` / `duplicate_candidates.csv` | 删了什么、为什么删；没删的候选组是什么 |
| `unit_conversions.json` | 源/目标单位、系数、条数与可逆性 |
| `qc_report.json` | 每字段的缺失/删失/歧义/非法/超限计数、重复组、工单符合性、自检断言 |
| `validation.json` | 独立重读产物后的逐项 PASS/FAIL 与总体 `all_pass` |
| `run_log.json` / `input_snapshot.json` | 输入/策略/引擎哈希、Python 版本、修复动作、原文快照 |
| `result.json` | 契约字段（顶层原键名）、状态、不确定性、局限 |
| `profile.json` / `chart_plan.json` | 字段画像与作图注意事项（有删失时不用均值柱等） |
| `examples/synthetic/` | 每类故障的输入与期望行为，可一条命令复跑 |
| `templates/` | 迁移到其他课题所需的字典与 case 骨架 |
