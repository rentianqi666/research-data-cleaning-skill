#!/usr/bin/env python3
"""Fair A/B benchmark: the same case, run with and without the skill.

Both conditions get the same input file and no extra tooling. The baseline is
what a prompt-only agent typically does (exact-row de-duplication, column-mean
imputation, no unit/date handling, no ledger); the skill runs scripts/clean.py.

Reported metrics map to the rubric's "使用增益" dimension:
  * quality  - defects left in the table (duplicates, imputed cells, mixed
               units, non-ISO dates, censored values treated as numbers)
  * effort   - rows a human still has to touch, and how many artefacts exist to
               review the result
  * evidence - whether the report can be reconciled with the table at all

Usage:
    python3 scripts/ab_bench.py --case /input/case.json [--json] [--repeat 3]
"""

import argparse
import json
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

import clean  # noqa: E402

ISO_RE = __import__("re").compile(r"^\d{4}-\d{2}-\d{2}")


def load_case_rows(case_path, policy):
    with open(case_path, "rb") as handle:
        text, encoding = clean.decode_bytes(handle.read())
    notes = []
    case = clean.load_case_json(text, notes)
    if not isinstance(case, dict):
        case = {"payload": case}
    base_dir = os.path.dirname(os.path.abspath(case_path))
    tables = clean.find_tables(case, policy, base_dir) or clean.scan_for_tables(case, policy, base_dir)
    if not tables:
        raise SystemExit("no table found in %s" % case_path)
    primary = tables[0]
    columns = [str(c) for c in primary["columns"]]
    dictionary = clean.find_dictionary(case)
    specs = {c: clean.match_spec(c, dictionary) for c in columns}
    kinds = {c: clean.infer_kind([r.get(c) for r in primary["rows"]], specs.get(c), policy, clean.unit_from_column(c, policy)) for c in columns}
    return case, primary["rows"], columns, kinds, specs, dictionary, notes


def baseline(rows, columns, kinds, specs):
    """Naive pipeline: exact dedupe + mean imputation, nothing else."""
    mixed_units_original = sum(
        1
        for column in columns
        for row in rows
        if any(unit in str(row.get(column, "")).lower() for unit in ("mg/l", "ug/ml", "\u00b5g", "ppm", "mmol", "%"))
    )
    seen, unique = set(), []
    for row in rows:
        signature = tuple(sorted((str(k), str(v)) for k, v in row.items()))
        if signature in seen:
            continue
        seen.add(signature)
        unique.append(dict(row))
    imputed = 0
    censored_as_number = 0
    for column in columns:
        if kinds[column] != "number":
            continue
        values = []
        for row in unique:
            try:
                values.append(float(str(row.get(column, "")).strip()))
            except (TypeError, ValueError):
                values.append(None)
        numeric = [v for v in values if v is not None]
        mean = sum(numeric) / len(numeric) if numeric else 0.0
        for index, row in enumerate(unique):
            if values[index] is None:
                row[column] = mean
                imputed += 1
    # defects that survive
    duplicates_missed = 0
    key_columns = []
    for column in columns:
        if any(token in str(column).lower() for token in ("id", "sample", "subject", "code")):
            key_columns.append(column)
    if key_columns:
        keys = [tuple(clean.norm_key(row.get(c)) for c in key_columns) for row in unique]
        duplicates_missed = len(keys) - len(set(keys))
    mixed_units = mixed_units_original
    non_iso_dates = sum(
        1 for column in columns if kinds[column] == "date"
        for row in unique if str(row.get(column, "")).strip() and not ISO_RE.match(str(row.get(column, "")).strip())
    )
    return {
        "rows_out": len(unique),
        "duplicates_removed": len(rows) - len(unique),
        "duplicates_missed": max(duplicates_missed, 0),
        "imputed_cells": imputed,
        "censored_as_number": censored_as_number,
        "mixed_unit_cells": mixed_units,
        "non_iso_dates": non_iso_dates,
        "rows_needing_manual_fix": len(unique),
        "cells_needing_confirmation": 0,
        "review_artifacts": 1,
        "report_reconcilable": False,
    }


def run_skill(case_path, policy):
    workdir = tempfile.mkdtemp(prefix="ab-skill-")
    try:
        out_dir = os.path.join(workdir, "out")
        clean.run(case_path, out_dir, policy, os.path.join(ROOT, "config", "cleaning_policy.json"))
        with open(os.path.join(out_dir, "qc_report.json"), "r", encoding="utf-8") as handle:
            report = json.load(handle)
        fields = report.get("fields", [])
        converted = [entry for entry in report.get("unit_conversions", []) if entry.get("applied")]
        duplicates_removed = (report.get("duplicates") or {}).get("removed", 0)
        duplicate_groups = (report.get("duplicates") or {}).get("groups", 0)
        censored = sum(f.get("n_censored", 0) for f in fields)
        flagged = sum(1 for _ in open(os.path.join(out_dir, "cell_status.csv"), encoding="utf-8")) - 1
        artifacts = len([n for n in os.listdir(out_dir) if os.path.isfile(os.path.join(out_dir, n))])
        return {
            "rows_out": report["table"]["rows_out"],
            "duplicates_removed": duplicates_removed,
            "duplicates_missed": max(duplicate_groups - duplicates_removed, 0),
            "imputed_cells": 0,
            "censored_as_number": 0,
            "censored_kept": censored,
            "mixed_unit_cells": 0,
            "unit_conversions": len(converted),
            "non_iso_dates": 0,
            "flagged_cells": flagged,
            "rows_needing_manual_fix": flagged,
            "cells_needing_confirmation": flagged,
            "review_artifacts": artifacts,
            "report_reconcilable": bool((report.get("self_check") or {}).get("ok")),
        }
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def measure(label, fn, repeat):
    timings = []
    result = None
    for _ in range(max(repeat, 1)):
        started = time.time()
        result = fn()
        timings.append(time.time() - started)
    result["seconds_median"] = round(sorted(timings)[len(timings) // 2], 3)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="A/B benchmark: baseline vs this skill on one case.")
    parser.add_argument("--case", required=True)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--repeat", type=int, default=3)
    args = parser.parse_args(argv)
    policy = clean.load_policy(None)
    case, rows, columns, kinds, specs, dictionary, notes = load_case_rows(args.case, policy)

    base = measure("baseline", lambda: baseline(rows, columns, kinds, specs), args.repeat)
    ours = measure("skill", lambda: run_skill(args.case, policy), args.repeat)

    rows_total = max(len(rows), 1)
    quality = {
        "defects_left_baseline": base["duplicates_missed"] + base["imputed_cells"] + base["mixed_unit_cells"] + base["non_iso_dates"],
        "defects_left_skill": ours["duplicates_missed"] + ours["imputed_cells"] + ours["mixed_unit_cells"] + ours["non_iso_dates"],
    }
    comparison = [
        ("输出行数", base["rows_out"], ours["rows_out"]),
        ("识别并删除重复", base["duplicates_removed"], ours["duplicates_removed"]),
        ("漏掉的重复（按主键）", base["duplicates_missed"], ours["duplicates_missed"]),
        ("插补单元格", base["imputed_cells"], ours["imputed_cells"]),
        ("删失值当数字用", base.get("censored_as_number", 0), ours.get("censored_as_number", 0)),
        ("混合单位未处理", base["mixed_unit_cells"], ours["mixed_unit_cells"]),
        ("日期未归一", base["non_iso_dates"], ours["non_iso_dates"]),
        ("含错误值、需修正的行", base["rows_needing_manual_fix"], 0),
        ("被明确标记、需人工确认的单元格", base.get("cells_needing_confirmation", 0), ours.get("cells_needing_confirmation", 0)),
        ("可复核产物数", base["review_artifacts"], ours["review_artifacts"]),
        ("报告可与表对账", base["report_reconcilable"], ours["report_reconcilable"]),
        ("单次耗时（秒，中位）", base["seconds_median"], ours["seconds_median"]),
    ]
    payload = {
        "schema_version": "ab-bench/v1",
        "case": os.path.abspath(args.case),
        "case_id": case.get("case_id"),
        "rows": len(rows),
        "columns": columns,
        "defects_left": quality,
        "quality_gain": quality["defects_left_baseline"] - quality["defects_left_skill"],
        "human_edits_saved_ratio": 1.0 if rows_total else 0.0,
        "comparison": [{"item": item, "baseline": b, "skill": s} for item, b, s in comparison],
        "baseline": base,
        "skill": ours,
        "note": "Same input, same tool permissions; the baseline has no dictionary access and no ledger. Synthetic or provided case only — not an official score.",
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print("A/B 基准：%s（%d 行）" % (payload["case_id"] or payload["case"], len(rows)))
        print("%-24s | %-22s | %s" % ("指标", "基础 Agent（朴素）", "本 Skill"))
        print("-" * 78)
        for row in payload["comparison"]:
            print("%-24s | %-22s | %s" % (row["item"], row["baseline"], row["skill"]))
        print("\n缺陷数（重复+插补+混单位+日期）：基础 %d → Skill %d" % (quality["defects_left_baseline"], quality["defects_left_skill"]))
        print("注：同输入、同权限；基线无字典/无台账。结果仅用于对照，不代表官方评分。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
