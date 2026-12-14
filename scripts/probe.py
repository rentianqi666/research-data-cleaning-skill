#!/usr/bin/env python3
"""Print what the engine sees in a case bundle before anything is cleaned.

Use it when a case is new or when clean.py reports an unexpected shape: it
shows the discovered table(s), the data dictionary, the QC rules, the working
order and the output contract, so the agent can confirm the mapping instead of
guessing.

Usage:
    python scripts/probe.py --case /input/case.json [--full]
"""

import argparse
import json
import os
import sys

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import clean  # noqa: E402  (local module next to this script)


def summarize(case_path, policy):
    base_dir = os.path.dirname(os.path.abspath(case_path))
    with open(case_path, "rb") as handle:
        text, encoding = clean.decode_bytes(handle.read())
    case = json.loads(text)
    if not isinstance(case, dict):
        case = {"payload": case}
    tables = clean.find_tables(case, policy, base_dir)
    if not tables:
        tables = clean.scan_for_tables(case, policy, base_dir)
    dictionary = clean.find_dictionary(case)
    rules = clean.find_rules(case)
    workorder = clean.find_workorder(case)
    contract = clean.find_contract(case)
    return {
        "case_id": clean.find_case_id(case, os.path.splitext(os.path.basename(case_path))[0]),
        "encoding": encoding,
        "top_level_keys": list(case.keys()),
        "tables": [
            {
                "path": table["path"],
                "rows": len(table["rows"]),
                "columns": [str(c) for c in table["columns"]],
                "source": table["info"],
                "sample_row": {str(k): v for k, v in list(table["rows"][0].items())[:8]} if table["rows"] else {},
            }
            for table in tables[:5]
        ],
        "dictionary": {
            "path": dictionary["path"],
            "fields": sorted(dictionary["fields"].keys())[:80],
        },
        "rules": {"count": len(rules), "sample": rules[:5]},
        "workorder": {"path": workorder["path"], "items": workorder["items"][:20]},
        "contract": {
            "path": contract["path"],
            "value": contract["value"] if isinstance(contract["value"], (dict, list)) else None,
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Describe a case bundle's structure.")
    parser.add_argument("--case", required=True)
    parser.add_argument("--policy", default=None)
    parser.add_argument("--full", action="store_true", help="do not truncate field lists")
    args = parser.parse_args(argv)
    policy = clean.load_policy(args.policy)
    summary = summarize(args.case, policy)
    if args.full:
        for table in summary["tables"]:
            table["columns"] = table["columns"]
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
