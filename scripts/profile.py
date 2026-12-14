#!/usr/bin/env python3
"""Describe the cleaned data and say which chart is defensible for each field.

The challenge asks for the records that later statistics and figures depend on.
This script profiles every field of the cleaned table, writes a long-format
"plot ready" table, and recommends a chart per field *with the reason and the
thing to avoid* (for example: never a mean bar chart when values are censored).

Outputs (into --out, next to cleaned_table.csv):
    profile.json        per-field counts, quantiles, categories, ranges
    chart_plan.json     recommended chart + why + what to avoid + inputs needed
    plot_ready.csv      record_id, field, value, status  (long format)

Descriptive only: no hypothesis tests, no population inference.

Usage:
    python3 scripts/profile.py --out /app/output
"""

import argparse
import csv
import json
import os
import sys

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


def read_csv(path):
    with open(path, "r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def quantile(values, q):
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * q
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


def profile(out_dir):
    table_path = os.path.join(out_dir, "cleaned_table.csv")
    report_path = os.path.join(out_dir, "qc_report.json")
    if not os.path.isfile(table_path):
        raise SystemExit("cleaned_table.csv not found in %s — run clean.py first" % out_dir)
    rows = read_csv(table_path)
    report = {}
    if os.path.isfile(report_path):
        with open(report_path, "r", encoding="utf-8") as handle:
            report = json.load(handle)
    field_meta = {field["field"]: field for field in report.get("fields", [])}
    columns = [
        c
        for c in (rows[0].keys() if rows else [])
        if c != "record_id" and not c.endswith("__raw") and not c.endswith("__status")
    ]

    profiles, chart_plan, plot_rows = [], [], []
    for column in columns:
        values = [row[column] for row in rows if row[column] != ""]
        meta = field_meta.get(column, {})
        kind = meta.get("kind") or ("number" if values and all(_is_number(v) for v in values) else "text")
        entry = {
            "field": column,
            "kind": kind,
            "n_rows": len(rows),
            "n_valid": len(values),
            "n_missing": len(rows) - len(values),
            "n_distinct": len(set(values)),
            "unit": meta.get("unit"),
        }
        if kind == "number" and values:
            numeric = [float(v) for v in values]
            entry.update(
                {
                    "min": min(numeric),
                    "p25": round(quantile(numeric, 0.25), 6),
                    "median": round(quantile(numeric, 0.5), 6),
                    "p75": round(quantile(numeric, 0.75), 6),
                    "max": max(numeric),
                    "n_zero": sum(1 for v in numeric if v == 0),
                }
            )
        elif values:
            counts = {}
            for value in values:
                counts[value] = counts.get(value, 0) + 1
            entry["top_values"] = sorted(counts.items(), key=lambda kv: -kv[1])[:8]
        profiles.append(entry)

        censored = meta.get("n_censored", 0)
        out_of_range = meta.get("n_out_of_range", 0)
        if kind == "number":
            if censored:
                chart, why, avoid = (
                    "ECDF 或箱线图（标注检出限）",
                    "%d 个值低于检出限，只能用删失信息表达" % censored,
                    "均值柱状图会系统性低估，且把删失当 0 是错的",
                )
            elif out_of_range:
                chart, why, avoid = (
                    "箱线图 + 超限点单独标注",
                    "%d 个值超出字典范围，需要看见而不被平均掉" % out_of_range,
                    "去掉超限值再画的图会掩盖异常",
                )
            elif entry["n_distinct"] <= 10:
                chart, why, avoid = ("计数柱状图", "取值很少，分布以频次为主", "不要画连续密度图")
            else:
                chart, why, avoid = ("直方图 + 箱线图", "连续量，需同时看形状与离散程度", "不要只报均值")
        elif kind == "date":
            chart, why, avoid = ("按时间分箱的计数折线", "日期型，先看覆盖与断层", "不要按时间求和")
        elif entry["n_distinct"] <= 12:
            chart, why, avoid = ("类别计数柱状图", "类别少，频次即可说明", "不要用饼图比较多类")
        else:
            chart, why, avoid = ("不单独作图，仅在表中列出", "高基数文本，画图无信息量", "不要按 ID 排序画点图")
        chart_plan.append(
            {
                "field": column,
                "chart": chart,
                "why": why,
                "avoid": avoid,
                "inputs": ["plot_ready.csv: field=%s" % column],
                "descriptive_only": True,
            }
        )
        for row in rows:
            raw = row[column]
            status = "valid" if raw != "" else "missing"
            plot_rows.append([row["record_id"], column, raw, status])

    with open(os.path.join(out_dir, "profile.json"), "w", encoding="utf-8") as handle:
        json.dump({"schema_version": "profile/v1", "case_id": report.get("case_id"), "fields": profiles}, handle, ensure_ascii=False, indent=2)
    with open(os.path.join(out_dir, "chart_plan.json"), "w", encoding="utf-8") as handle:
        json.dump({"schema_version": "chart-plan/v1", "case_id": report.get("case_id"), "charts": chart_plan}, handle, ensure_ascii=False, indent=2)
    with open(os.path.join(out_dir, "plot_ready.csv"), "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["record_id", "field", "value", "status"])
        writer.writerows(plot_rows)
    return {"fields": len(profiles), "charts": len(chart_plan), "plot_rows": len(plot_rows), "out_dir": os.path.abspath(out_dir)}


def _is_number(text):
    try:
        float(text)
        return True
    except (TypeError, ValueError):
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(description="Profile a cleaned table and plan defensible charts.")
    parser.add_argument("--out", required=True)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    summary = profile(args.out)
    print(json.dumps(summary, ensure_ascii=False, indent=2) if args.json else "profiled %d fields, %d chart suggestions, %d plot rows" % (summary["fields"], summary["charts"], summary["plot_rows"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
