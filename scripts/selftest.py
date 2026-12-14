#!/usr/bin/env python3
"""One-command regression test for this skill.

Runs both synthetic examples end to end into a temporary directory, checks the
documented invariants, and re-runs the independent verifier on each output.
Nothing here touches a real case; it only proves the engine still behaves as
documented after edits.

Usage:
    python3 scripts/selftest.py
"""

import json
import os
import shutil
import sys
import tempfile
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

import clean  # noqa: E402
import validate  # noqa: E402

CASES = [
    {
        "case": os.path.join(ROOT, "examples", "synthetic", "case_smoke.json"),
        "expect": {"rows_in": 11, "rows_out": 10, "duplicates_removed": 1, "censored": 1, "out_of_range": 1},
    },
    {
        "case": os.path.join(ROOT, "examples", "synthetic", "case_alt.json"),
        "expect": {"rows_in": 6, "rows_out": 5, "duplicates_removed": 1},
    },
    {
        "case": os.path.join(ROOT, "examples", "synthetic", "case_long.json"),
        "expect": {"rows_in": 5, "rows_out": 5, "duplicates_removed": 0, "censored": 1, "out_of_range": 1},
    },
    {
        "case": os.path.join(ROOT, "examples", "synthetic", "case_multitable.json"),
        "expect": {"rows_in": 4, "rows_out": 4, "duplicates_removed": 0, "censored": 1, "joined_tables": 2},
        "cross_table": True,
    },
]


def run_case(spec, workdir):
    policy = clean.load_policy(None)
    out_dir = os.path.join(workdir, os.path.basename(spec["case"]).replace(".json", "") + "_out")
    clean.run(spec["case"], out_dir, policy, os.path.join(ROOT, "config", "cleaning_policy.json"), None, bool(spec.get("cross_table")))
    with open(os.path.join(out_dir, "qc_report.json"), "r", encoding="utf-8") as handle:
        report = json.load(handle)
    results = []
    summary = report.get("table") or {}
    for key in ("rows_in", "rows_out"):
        expected = spec["expect"].get(key)
        actual = summary.get(key)
        results.append(("table.%s" % key, actual == expected, "expected %s got %s" % (expected, actual)))
    duplicates = report.get("duplicates") or {}
    results.append(("duplicates.removed", duplicates.get("removed") == spec["expect"]["duplicates_removed"], "report=%s" % duplicates.get("removed")))
    fields = {field["field"]: field for field in report.get("fields", [])}
    if "censored" in spec["expect"]:
        total_censored = sum(field.get("n_censored", 0) for field in fields.values())
        results.append(("censored_total", total_censored == spec["expect"]["censored"], "got %s" % total_censored))
    if "out_of_range" in spec["expect"]:
        total_range = sum(field.get("n_out_of_range", 0) for field in fields.values())
        results.append(("out_of_range_total", total_range == spec["expect"]["out_of_range"], "got %s" % total_range))
    if "joined_tables" in spec["expect"]:
        cross = report.get("cross_table") or {}
        joined = len(cross.get("joined_artifacts") or [])
        results.append(("joined_tables", joined == spec["expect"]["joined_tables"], "got %s" % joined))
    verdict = validate.check(out_dir, spec["case"])
    results.append(("validate", verdict["all_pass"], ",".join(c["name"] for c in verdict["checks"] if not c["ok"]) or "all pass"))
    return results


def main():
    workdir = tempfile.mkdtemp(prefix="cleaning-selftest-")
    failures = 0
    try:
        for spec in CASES:
            name = os.path.basename(spec["case"])
            try:
                results = run_case(spec, workdir)
            except Exception:
                failures += 1
                print("%-22s CRASH\n%s" % (name, traceback.format_exc()))
                continue
            for check, ok, detail in results:
                failures += 0 if ok else 1
                print("%-22s %-22s %s  %s" % (name, check, "PASS" if ok else "FAIL", detail))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    print("overall:", "PASS" if failures == 0 else "FAIL (%d)" % failures)
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
