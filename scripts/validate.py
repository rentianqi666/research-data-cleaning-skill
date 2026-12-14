#!/usr/bin/env python3
"""Independent verifier for a cleaning run.

Re-reads the written artefacts instead of trusting the engine's memory, so a
report that disagrees with the table is caught. Prints machine-readable JSON
with an ``all_pass`` flag plus a per-check array, and exits non-zero on failure.

Usage:
    python scripts/validate.py --out /app/output [--case /input/case.json] [--json]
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

ANNOTATION_SUFFIXES = ("__raw", "__status")


def load_json(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def read_csv(path):
    if not os.path.isfile(path):
        return None, None
    with open(path, "r", encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle))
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
    try:
        result = load_json(result_path)
        add("result_json_valid", True, "result.json")
    except (OSError, ValueError) as exc:
        add("result_json_valid", False, "%s: %s" % (result_path, exc))
        return {"all_pass": False, "checks": checks, "out_dir": os.path.abspath(out_dir)}

    required = ["case_id", "status", "artifacts"]
    missing = [key for key in required if key not in result]
    add("required_result_keys", not missing, "missing=%s" % missing if missing else "ok")

    artifacts = result.get("artifacts") or {}
    absent = []
    for name, meta in artifacts.items():
        path = meta.get("path") if isinstance(meta, dict) else meta
        full = os.path.join(out_dir, path) if path else ""
        if not path or not os.path.isfile(full) or os.path.getsize(full) == 0:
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
        add("annotation_columns_present", False, "skipped")
    else:
        reported = (report.get("table") or {}).get("rows_out")
        artifact_rows = (artifacts.get("cleaned_table") or {}).get("rows")
        add(
            "row_count_consistent",
            reported == len(table_rows) and artifact_rows == len(table_rows),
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
            for kind in ("missing", "censored", "invalid", "ambiguous"):
                if got.get(kind, 0) != field.get("n_%s" % kind, 0):
                    mismatches.append("%s.%s report=%s ledger=%s" % (field["field"], kind, field.get("n_%s" % kind), got.get(kind, 0)))
        add("field_counts_consistent", not mismatches, "mismatches=%s" % mismatches[:5] if mismatches else "all %d fields agree" % len(report.get("fields", [])))

        # every empty analytical cell must be explained in the ledger
        explained = {}
        if status_header:
            index = {name: i for i, name in enumerate(status_header)}
            for row in status_rows:
                explained[(row[index["record_id"]], row[index["field"]])] = row[index["status"]]
        unexplained = []
        if header and "record_id" in header:
            rid = header.index("record_id")
            for row in table_rows:
                for column_index, column in enumerate(header):
                    if column == "record_id" or column.endswith(ANNOTATION_SUFFIXES):
                        continue
                    if row[column_index] == "" and (row[rid], column) not in explained:
                        unexplained.append("%s/%s" % (row[rid], column))
        add("every_empty_cell_explained", not unexplained, "unexplained=%s" % unexplained[:5] if unexplained else "ok")

        # raw/status annotation columns must exist for numeric and date fields
        needed = []
        for field in report.get("fields", []):
            needed.append(field["field"] + "__raw")
            needed.append(field["field"] + "__status")
        absent_annotations = [name for name in needed if name not in (header or [])]
        add("annotation_columns_present", not absent_annotations, "missing=%s" % absent_annotations if absent_annotations else "%d annotation columns" % len(needed))

        src_header, src_rows = read_csv(os.path.join(out_dir, "source_rows.csv"))
        if src_header:
            rid_index = header.index("record_id") if header and "record_id" in header else None
            kept_ids = {row[rid_index] for row in table_rows} if rid_index is not None else set()
            listed = {
                row[src_header.index("record_id")]
                for row in src_rows
                if src_header.index("disposition") < len(row) and row[src_header.index("disposition")] == "kept"
            }
            missing_rows = sorted(kept_ids - listed)
            add("source_rows_complete", not missing_rows, "missing=%s" % missing_rows[:5] if missing_rows else "%d kept rows traced" % len(listed))
        else:
            add("source_rows_complete", False, "source_rows.csv missing")

    dedup_header, dedup_rows = read_csv(os.path.join(out_dir, "dedup_removed.csv"))
    if report is not None and dedup_header is not None:
        removed = (report.get("duplicates") or {}).get("removed")
        add("no_unexplained_duplicates", removed == len(dedup_rows), "report=%s ledger=%s" % (removed, len(dedup_rows)))
    else:
        add("no_unexplained_duplicates", False, "dedup ledger or report missing")

    case = None
    if case_path and os.path.isfile(case_path):
        try:
            case = load_json(case_path)
        except (OSError, ValueError):
            case = None
        names = contract_names(case)
        absent_fields = [name for name in names if name not in result]
        add("contract_fields_present", not absent_fields, "missing=%s" % absent_fields if absent_fields else "%d fields" % len(names))
        if case is not None:
            expected_id = str(case.get("case_id") or case.get("id") or "").strip()
            got_id = str(result.get("case_id") or "").strip()
            add("case_id_matches", (not expected_id) or expected_id == got_id, "case=%s result=%s" % (expected_id, got_id))
        if case is not None and names:
            bad = []
            for name in names:
                value = result.get(name)
                if value is None:
                    bad.append(name + ":missing")
                elif isinstance(value, str) and value.strip().casefold() in ("", "none", "null", "n/a", "na", "unknown", "tbd"):
                    bad.append(name + ":placeholder")
                elif isinstance(value, dict) and value.get("status") == "not_available":
                    bad.append(name + ":not_available")
                elif isinstance(value, (list, dict)) and not value:
                    bad.append(name + ":empty_container")
                elif isinstance(value, str) and __import__("re").search(r"\.(csv|json|md|txt)$", value):
                    target = os.path.join(out_dir, value)
                    if not os.path.isfile(target):
                        bad.append(name + ":path_missing")
                    elif os.path.getsize(target) == 0:
                        bad.append(name + ":path_empty")
                elif any(token in name.casefold() for token in ("count", "rows", "number", "total")) and isinstance(value, str):
                    bad.append(name + ":expected_number_got_text")
            add("contract_values_meaningful", not bad, "problems=%s" % bad if bad else "%d fields fulfilled" % len(names))
        else:
            add("contract_values_meaningful", True, "no contract declared")
    else:
        add("contract_fields_present", True, "skipped (no --case)")
        add("case_id_matches", True, "skipped (no --case)")
        add("contract_values_meaningful", True, "skipped (no --case)")

    self_check = (report or {}).get("self_check") or {}
    add("report_self_check_passed", bool(self_check.get("ok")), "engine self_check ok=%s" % self_check.get("ok"))

    all_pass = all(item["ok"] for item in checks)
    status_ok = result.get("status") != "success" or all_pass
    checks.append({"name": "status_consistent_with_checks", "ok": status_ok, "detail": "status=%s all_pass=%s" % (result.get("status"), all_pass)})
    all_pass = all(item["ok"] for item in checks)
    return {"all_pass": all_pass, "checks": checks, "out_dir": os.path.abspath(out_dir), "case_id": result.get("case_id")}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Verify a cleaning run against its own artifacts.")
    parser.add_argument("--out", required=True, help="directory that holds result.json and the artifacts")
    parser.add_argument("--case", default=None, help="case.json used for the run (enables contract checks)")
    parser.add_argument("--json", action="store_true", help="print only JSON")
    parser.add_argument("--write", action="store_true", help="write validation.json into the output directory")
    args = parser.parse_args(argv)

    summary = check(args.out, args.case)
    if args.write:
        with open(os.path.join(args.out, "validation.json"), "w", encoding="utf-8") as handle:
            json.dump(summary, handle, ensure_ascii=False, indent=2)
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        for item in summary["checks"]:
            print("%-28s %s  %s" % (item["name"], "PASS" if item["ok"] else "FAIL", item["detail"]))
        print("all_pass:", "PASS" if summary["all_pass"] else "FAIL")
    return 0 if summary["all_pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
