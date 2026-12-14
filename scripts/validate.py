#!/usr/bin/env python3
"""Independent verifier for a cleaning run.

It re-reads the written artifacts instead of trusting the engine's in-memory
state, so a report that disagrees with the table is caught. Exit code 1 on any
failed check; the JSON summary is printed either way.

Usage:
    python scripts/validate.py --out /app/output [--case /input/case.json]
"""

import argparse
import csv
import json
import os
import sys

CHECK_ORDER = (
    "result_json_valid",
    "required_result_keys",
    "artifacts_exist",
    "row_count_consistent",
    "field_counts_consistent",
    "every_empty_cell_explained",
    "no_unexplained_duplicates",
    "contract_fields_present",
    "report_self_check_passed",
)


def load_json(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def read_csv(path):
    if not os.path.isfile(path):
        return None, None
    with open(path, "r", encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        rows = list(reader)
    if not rows:
        return [], []
    return rows[0], rows[1:]


def contract_names(case):
    if not isinstance(case, dict):
        return []
    for key, value in case.items():
        if str(key).lower() in ("output_contract", "result_contract", "expected_output", "required_output", "output_fields", "contract"):
            if isinstance(value, dict):
                return [str(k) for k in value.keys()]
            if isinstance(value, list):
                names = []
                for item in value:
                    if isinstance(item, str):
                        names.append(item)
                    elif isinstance(item, dict):
                        for candidate in ("name", "field", "key", "id", "output"):
                            if candidate in item:
                                names.append(str(item[candidate]))
                                break
                return names
    return []


def check(out_dir, case_path=None):
    checks = []

    def add(name, ok, detail):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    result_path = os.path.join(out_dir, "result.json")
    result = None
    try:
        result = load_json(result_path)
        add("result_json_valid", True, result_path)
    except (OSError, ValueError) as exc:
        add("result_json_valid", False, "%s: %s" % (result_path, exc))
        return {"ok": False, "checks": checks, "out_dir": os.path.abspath(out_dir)}

    required = ["case_id", "status", "artifacts"]
    missing = [key for key in required if key not in result]
    add("required_result_keys", not missing, "missing=%s" % missing if missing else "ok")

    artifacts = result.get("artifacts") or {}
    absent = []
    for name, meta in artifacts.items():
        path = meta.get("path") if isinstance(meta, dict) else meta
        if not path or not os.path.isfile(os.path.join(out_dir, path)):
            absent.append("%s:%s" % (name, path))
    add("artifacts_exist", not absent, "missing=%s" % absent if absent else "%d artifacts" % len(artifacts))

    header, table_rows = read_csv(os.path.join(out_dir, "cleaned_table.csv"))
    report = None
    report_path = os.path.join(out_dir, "qc_report.json")
    if os.path.isfile(report_path):
        report = load_json(report_path)

    if header is None or report is None:
        add("row_count_consistent", False, "cleaned_table.csv or qc_report.json missing")
        add("field_counts_consistent", False, "skipped")
    else:
        reported = (report.get("table") or {}).get("rows_out")
        artifact_rows = (artifacts.get("cleaned_table") or {}).get("rows")
        consistent = reported == len(table_rows) and artifact_rows == len(table_rows)
        add(
            "row_count_consistent",
            consistent,
            "table=%d report=%s artifact=%s" % (len(table_rows), reported, artifact_rows),
        )

        status_header, status_rows = read_csv(os.path.join(out_dir, "cell_status.csv"))
        counts = {}
        if status_header:
            index = {name: i for i, name in enumerate(status_header)}
            for row in status_rows:
                field = row[index["field"]]
                status = row[index["status"]]
                counts.setdefault(field, {}).setdefault(status, 0)
                counts[field][status] += 1
        mismatches = []
        for field in report.get("fields", []):
            got = counts.get(field["field"], {})
            for kind in ("missing", "censored", "invalid"):
                if got.get(kind, 0) != field.get("n_%s" % kind, 0):
                    mismatches.append("%s.%s report=%s ledger=%s" % (field["field"], kind, field.get("n_%s" % kind), got.get(kind, 0)))
        add("field_counts_consistent", not mismatches, "mismatches=%s" % mismatches[:5] if mismatches else "all %d fields agree" % len(report.get("fields", [])))

        if status_header:
            index = {name: i for i, name in enumerate(status_header)}
            explained = {}
            for row in status_rows:
                explained[(row[index["record_id"]], row[index["field"]])] = row[index["status"]]
            unexplained = []
            if header and "record_id" in header:
                rid = header.index("record_id")
                for row in table_rows:
                    for column_index, column in enumerate(header):
                        if column == "record_id":
                            continue
                        if row[column_index] == "" and (row[rid], column) not in explained:
                            unexplained.append("%s/%s" % (row[rid], column))
            add("every_empty_cell_explained", not unexplained, "unexplained=%s" % unexplained[:5] if unexplained else "ok")

    dedup_header, dedup_rows = read_csv(os.path.join(out_dir, "dedup_removed.csv"))
    if report is not None and dedup_header is not None:
        removed = (report.get("duplicates") or {}).get("removed")
        add("no_unexplained_duplicates", removed == len(dedup_rows), "report=%s ledger=%s" % (removed, len(dedup_rows)))
    else:
        add("no_unexplained_duplicates", False, "dedup ledger or report missing")

    if case_path and os.path.isfile(case_path):
        try:
            case = load_json(case_path)
        except (OSError, ValueError):
            case = None
        names = contract_names(case)
        absent_fields = [name for name in names if name not in result]
        add("contract_fields_present", not absent_fields, "missing=%s" % absent_fields if absent_fields else "%d fields" % len(names))
    else:
        add("contract_fields_present", True, "skipped (no --case)")

    self_check = (report or {}).get("self_check") or {}
    add("report_self_check_passed", bool(self_check.get("ok")), "engine self_check ok=%s" % self_check.get("ok"))

    ok = all(item["ok"] for item in checks)
    return {"ok": ok, "checks": checks, "out_dir": os.path.abspath(out_dir)}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Verify a cleaning run against its own artifacts.")
    parser.add_argument("--out", required=True, help="directory that holds result.json and the artifacts")
    parser.add_argument("--case", default=None, help="case.json used for the run (enables contract checks)")
    parser.add_argument("--json", action="store_true", help="print only JSON")
    args = parser.parse_args(argv)

    summary = check(args.out, args.case)
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        for item in summary["checks"]:
            print("%-24s %s  %s" % (item["name"], "PASS" if item["ok"] else "FAIL", item["detail"]))
        print("overall:", "PASS" if summary["ok"] else "FAIL")
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
