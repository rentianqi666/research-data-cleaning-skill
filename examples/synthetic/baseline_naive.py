#!/usr/bin/env python3
"""Naive baseline used only to show the gap on the SYNTHETIC example.

It mimics what a prompt-only agent typically does when handed this kind of
table: exact-row de-duplication, column-mean imputation of numeric gaps,
no unit handling, no per-cell ledger. It is a comparison helper for the
synthetic example, not part of the cleaning skill and not a benchmark score.

Usage: python3 examples/synthetic/baseline_naive.py
"""

import json
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CASE = os.path.join(HERE, "case_smoke.json")


def main():
    with open(CASE, "r", encoding="utf-8") as handle:
        case = json.load(handle)
    rows = case["tables"]["assay_export"]["records"]

    # 1) exact-row de-duplication (the usual shortcut)
    seen = set()
    unique = []
    for row in rows:
        signature = tuple(sorted(row.items()))
        if signature in seen:
            continue
        seen.add(signature)
        unique.append(row)

    # 2) numeric column, mean imputation, no unit stripping
    values = []
    for row in unique:
        try:
            values.append(float(row["value"]))
        except (KeyError, TypeError, ValueError):
            values.append(None)
    numeric = [v for v in values if v is not None]
    mean = statistics.mean(numeric) if numeric else 0.0
    imputed = 0
    for index, row in enumerate(unique):
        if values[index] is None:
            row["value"] = round(mean, 4)
            imputed += 1

    report = {
        "approach": "baseline: exact dup removal + column-mean imputation",
        "rows_in": len(rows),
        "rows_out": len(unique),
        "duplicates_removed": len(rows) - len(unique),
        "imputed_cells": imputed,
        "unit_handling": "none (values keep the export unit text)",
        "missing_vs_zero": "not distinguished",
        "date_normalisation": "none",
        "cell_level_audit": "none",
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
