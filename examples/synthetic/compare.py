#!/usr/bin/env python3
"""Reproducible A/B comparison on the synthetic example: naive baseline vs this skill.

Both conditions see exactly the same input file. The baseline mimics a generic
prompt response (exact-row de-duplication, column-mean imputation, no unit or
date handling); the skill runs through scripts/clean.py.

This is evidence for the "gain is verifiable" criterion on SYNTHETIC data only.
It does not produce, predict or imitate any official Playground score.

Usage:
    python3 examples/synthetic/compare.py [--case path/to/case.json] [--json]
"""

import argparse
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import clean  # noqa: E402

DEFAULT_CASE = os.path.join(HERE, "case_smoke.json")


def baseline(case):
    rows = case["tables"]["assay_export"]["records"]
    seen, unique = set(), []
    for row in rows:
        signature = tuple(sorted(row.items()))
        if signature in seen:
            continue
        seen.add(signature)
        unique.append(dict(row))
    values, parseable = [], 0
    for row in unique:
        try:
            values.append(float(row["value"]))
            parseable += 1
        except (KeyError, TypeError, ValueError):
            values.append(None)
    numeric = [value for value in values if value is not None]
    mean = sum(numeric) / len(numeric) if numeric else 0.0
    imputed = 0
    for index, row in enumerate(unique):
        if values[index] is None:
            row["value"] = round(mean, 4)
            imputed += 1
    return {
        "rows_out": len(unique),
        "duplicates_removed": len(rows) - len(unique),
        "imputed_cells": imputed,
        "mean_used_for_imputation": round(mean, 4),
        "missing_vs_zero": "not distinguished",
        "censored_values": "imputed like missing",
        "unit_handling": "none",
        "date_normalisation": "none",
        "cell_level_audit": "none",
        "report_matches_table": "no report",
    }


def skill(case_path):
    workdir = tempfile.mkdtemp(prefix="compare-")
    try:
        policy = clean.load_policy(None)
        out_dir = os.path.join(workdir, "out")
        clean.run(case_path, out_dir, policy, os.path.join(ROOT, "config", "cleaning_policy.json"))
        with open(os.path.join(out_dir, "qc_report.json"), "r", encoding="utf-8") as handle:
            report = json.load(handle)
        fields = {field["field"]: field for field in report.get("fields", [])}
        value_field = fields.get("value", {})
        units = report.get("unit_conversions") or []
        applied = [entry for entry in units if entry.get("applied") and entry.get("field") == "value"]
        return {
            "rows_out": report["table"]["rows_out"],
            "duplicates_removed": report["duplicates"]["removed"],
            "imputed_cells": 0,
            "censored_values": "%d kept censored, not imputed" % sum(f.get("n_censored", 0) for f in fields.values()),
            "missing_vs_zero": "separated (missing=%d, censored=%d, invalid=%d)" % (
                sum(f.get("n_missing", 0) for f in fields.values()),
                sum(f.get("n_censored", 0) for f in fields.values()),
                sum(f.get("n_invalid", 0) for f in fields.values()),
            ),
            "unit_handling": "%s -> %s (factor %s, n=%s)" % (
                applied[0]["source_unit"], applied[0]["target_unit"], applied[0]["factor"], applied[0]["n_converted"]
            ) if applied else "none",
            "date_normalisation": "ISO 8601, ambiguous dates flagged",
            "cell_level_audit": "cell_status.csv",
            "report_matches_table": "self_check ok=%s" % report.get("self_check", {}).get("ok"),
            "out_of_range_flagged": sum(f.get("n_out_of_range", 0) for f in fields.values()),
        }
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Compare the naive baseline with the skill on one synthetic case.")
    parser.add_argument("--case", default=DEFAULT_CASE)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    with open(args.case, "r", encoding="utf-8") as handle:
        case = json.load(handle)
    base = baseline(case)
    ours = skill(args.case)
    keys = [
        ("rows_out", "输出行数"),
        ("duplicates_removed", "删除重复"),
        ("imputed_cells", "插补单元格"),
        ("missing_vs_zero", "缺失与 0"),
        ("censored_values", "删失处理"),
        ("unit_handling", "单位换算"),
        ("date_normalisation", "日期归一"),
        ("cell_level_audit", "逐格台账"),
        ("report_matches_table", "报告一致性"),
    ]
    comparison = [{"item": label, "baseline": base.get(key), "skill": ours.get(key)} for key, label in keys]
    if args.json:
        print(json.dumps({"case": args.case, "comparison": comparison}, ensure_ascii=False, indent=2))
    else:
        print("%-16s | %-34s | %s" % ("项目", "朴素基线", "本 Skill"))
        print("-" * 100)
        for row in comparison:
            print("%-16s | %-34s | %s" % (row["item"], row["baseline"], row["skill"]))
        print("\n注：本表只跑合成示例，用于证明差异可复现；不代表任何官方评分。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
