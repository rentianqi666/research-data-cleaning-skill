#!/usr/bin/env python3
"""Deterministic cleaning engine for the research-data-cleaning skill.

Stdlib only (Python 3.8+). Reads a case bundle (JSON), discovers the tables,
the data dictionary, the QC rules, the working order and the output contract,
then produces an analysis-ready table, a field-level QC report, a per-cell
status ledger, a reversible unit map, a run log and result.json.

Design rules that the engine enforces:
  * no imputation, no population inference, no invented values;
  * every modified cell keeps its raw value in a side ledger;
  * all report numbers are computed from the same in-memory records that are
    written to cleaned_table.csv, and are re-verified after writing;
  * the run is deterministic: no randomness, no timestamps in the data path,
    stable ordering, sorted JSON keys for hashing.
"""

import argparse
import base64
import binascii
import csv
import hashlib
import io
import json
import math
import os
import re
import sys
import time
import unicodedata
from datetime import datetime, timedelta

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

VERSION = "2.1.0"
HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_ROOT = os.path.dirname(HERE)

# ----------------------------------------------------------------------------
# text utilities
# ----------------------------------------------------------------------------

MOJIBAKE_RE = re.compile(r"[\u00c3\u00c2\u00e2\u20ac\ufffd]")
ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\ufeff"), None)
DASHES = {"\u2013": "-", "\u2014": "-", "\u2212": "-", "\u2012": "-", "\u2015": "-"}


def repair_mojibake(text):
    """Undo UTF-8 text that was decoded as cp1252/latin-1 (classic export bug)."""
    if not isinstance(text, str) or not MOJIBAKE_RE.search(text):
        return text
    for enc in ("cp1252", "latin-1"):
        try:
            fixed = text.encode(enc).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
        if fixed and fixed != text and not MOJIBAKE_RE.search(fixed):
            return fixed
    return text


def normalize_text(value, policy):
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    if policy.get("text", {}).get("repair_mojibake", True):
        value = repair_mojibake(value)
    if policy.get("text", {}).get("nfkc_normalize", True):
        value = unicodedata.normalize("NFKC", value)
    if policy.get("text", {}).get("strip_zero_width", True):
        value = value.translate(ZERO_WIDTH)
    for dash, plain in DASHES.items():
        value = value.replace(dash, plain)
    if policy.get("text", {}).get("collapse_whitespace", True):
        value = re.sub(r"\s+", " ", value)
    return value.strip()


def norm_key(value):
    """Canonical form used for duplicate keys only (never written as data)."""
    text = unicodedata.normalize("NFKC", "" if value is None else str(value)).casefold()
    text = re.sub(r"[\s_\-/\\]+", "", text)
    text = re.sub(r"\.0+$", "", text)
    return text


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def decode_bytes(raw):
    for enc in ("utf-8-sig", "utf-8"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    text = raw.decode("latin-1")
    repaired = repair_mojibake(text)
    return repaired, "latin-1(repair)"


SMART_QUOTES = {"\u201c": '"', "\u201d": '"', "\u2018": "'", "\u2019": "'", "\u00ab": '"', "\u00bb": '"'}


def load_case_json(text, notes):
    """Parse case JSON, with bounded repair for common export damage.

    Repairs never invent content: they only normalise quotes, drop trailing
    commas, and (as a last resort) keep the longest balanced prefix so the
    readable part of a truncated file can still be cleaned. Every repair is
    recorded in ``notes``.
    """
    candidates = [("raw", text)]
    fixed = "".join(SMART_QUOTES.get(ch, ch) for ch in text)
    fixed = fixed.replace("\u00a0", " ")
    fixed = re.sub(r",\s*([}\]])", r"\1", fixed)
    fixed = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", fixed)
    if fixed != text:
        candidates.append(("repaired:quotes+trailing_commas", fixed))
    for label, candidate in candidates:
        try:
            obj = json.loads(candidate)
        except ValueError:
            continue
        if label != "raw":
            notes.append(label)
        return obj
    prefix_cut = longest_balanced_prefix(fixed)
    if prefix_cut:
        try:
            obj = json.loads(fixed[:prefix_cut])
        except ValueError:
            obj = None
        if obj is not None:
            notes.append("repaired:truncated_to_balanced_prefix(%d/%d chars)" % (prefix_cut, len(fixed)))
            return obj
    raise ValueError("case JSON is not parseable even after bounded repair")


def longest_balanced_prefix(text):
    depth = 0
    in_string = False
    escaped = False
    cuts = []
    for index, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
            if depth == 0:
                cuts.append(index + 1)
    return cuts[-1] if cuts else 0


# ----------------------------------------------------------------------------
# discovery
# ----------------------------------------------------------------------------

def walk(node, path="$"):
    yield path, node
    if isinstance(node, dict):
        for key, value in node.items():
            yield from walk(value, path + "." + str(key))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            if isinstance(value, (dict, list)):
                yield from walk(value, path + "[%d]" % index)


def ci_get(mapping, names):
    if not isinstance(mapping, dict):
        return None
    lowered = {str(k).lower(): v for k, v in mapping.items()}
    for name in names:
        if name.lower() in lowered:
            return lowered[name.lower()]
    return None


TABLE_PATH_HINTS = ("table", "data", "sheet", "csv", "tsv", "rows", "records", "grid", "matrix", "表")
NON_TABLE_PATH_HINTS = ("dictionary", "dict", "schema", "rule", "contract", "workorder", "note", "meta", "field", "variable", "codebook")
RULE_KEYS = {
    "field", "metric", "analyte", "parameter", "column", "name", "min", "max", "minimum", "maximum",
    "unit", "units", "target_unit", "rule", "note", "allowed", "type", "range", "loq", "lod", "source",
}
SPEC_KEYS = {
    "name", "field", "column", "variable", "unit", "units", "uom", "type", "dtype", "datatype",
    "description", "desc", "min", "max", "range", "allowed", "allowed_values", "format",
    "meaning", "note", "notes", "missing", "missing_code", "loq", "lod", "precision", "role",
}


def is_spec_list(value):
    """True when a list of objects is a field dictionary, not a data table."""
    if not (isinstance(value, list) and len(value) >= 2 and all(isinstance(r, dict) for r in value)):
        return False
    for row in value:
        if not set(str(k).lower() for k in row.keys()) <= SPEC_KEYS:
            return False
    return True


def is_rule_list(value):
    """True when a list of objects encodes QC rules rather than data rows."""
    if not (isinstance(value, list) and len(value) >= 1 and all(isinstance(r, dict) for r in value)):
        return False
    if not all(set(str(k).lower() for k in row.keys()) <= RULE_KEYS for row in value):
        return False
    return any(
        str(k).lower() in ("min", "max", "minimum", "maximum", "unit", "units", "target_unit", "range", "loq", "lod")
        for row in value
        for k in row.keys()
    )


def table_score(path, value):
    low = path.lower()
    if any(hint in low for hint in NON_TABLE_PATH_HINTS):
        return 0
    if is_spec_list(value) or is_rule_list(value):
        return 0
    rows, cols = 0, 0
    if isinstance(value, list) and value and all(isinstance(r, dict) for r in value):
        if any(isinstance(ci_get(row, ("content", "text", "data", "body", "csv")), str) for row in value):
            return 55 + min(len(value), 10)
        rows = len(value)
        keys = set()
        for row in value[:50]:
            keys.update(row.keys())
        cols = len(keys)
    elif isinstance(value, list) and len(value) >= 2 and all(isinstance(r, (list, tuple)) for r in value):
        rows = len(value)
        cols = max(len(r) for r in value[:50])
    elif isinstance(value, str) and "\n" in value:
        lines = [ln for ln in value.splitlines() if ln.strip()]
        delimiter = max((",", "\t", ";", "|"), key=lambda d: lines[0].count(d) if lines else 0)
        if lines and lines[0].count(delimiter) >= 1:
            rows = max(len(lines) - 1, 0)
            cols = lines[0].count(delimiter) + 1
    elif isinstance(value, dict) and value:
        lists = [v for v in value.values() if isinstance(v, list) and v and all(not isinstance(i, (dict, list)) for i in v)]
        if len(lists) >= 2:
            rows = max(len(v) for v in lists)
            cols = len(lists)
    if not rows and cols < 2:
        return 0
    score = 20 + min(rows, 200) * 2 + min(cols, 20) * 4
    if any(hint in low for hint in TABLE_PATH_HINTS):
        score += 10
    return score


def parse_delimited(text, policy):
    """Parse CSV/TSV/semicolon/markdown-pipe text into (columns, rows)."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip("\ufeff\n ")
    lines = [ln for ln in text.split("\n") if ln.strip()]
    if not lines:
        return [], []
    if lines[0].lstrip().startswith("|") and len(lines) >= 3 and re.match(r"^\s*\|?[\s:|-]+\|[\s:|-]*$", lines[1]):
        rows = []
        for line in lines:
            stripped = line.strip()
            if re.match(r"^\|?[\s:|-]+\|[\s:|-]*$", stripped):
                continue
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            rows.append(cells)
        header, body = rows[0], rows[1:]
        return [h or "col%d" % (i + 1) for i, h in enumerate(header)], [dict(zip([h or "col%d" % (i + 1) for i, h in enumerate(header)], r)) for r in body]
    header_line = lines[0]
    delimiter = max((",", "\t", ";", "|"), key=lambda d: header_line.count(d))
    if header_line.count(delimiter) == 0:
        delimiter = ","
    rows = list(csv.reader(io.StringIO("\n".join(lines)), delimiter=delimiter, skipinitialspace=True))
    header = [normalize_text(c, policy) or "col%d" % (i + 1) for i, c in enumerate(rows[0])]
    body = rows[1:]
    # transcriptions often put the unit on its own row right below the header
    if body and is_unit_row(body[0], policy, len(header)):
        units = [normalize_text(c, policy) for c in body[0]]
        header = [("%s (%s)" % (h, u) if u and u not in h else h) for h, u in zip(header, units)]
        body = body[1:]
    out = []
    for raw in body:
        if not any(cell.strip() for cell in raw):
            continue
        padded = list(raw) + [""] * (len(header) - len(raw))
        out.append(dict(zip(header, padded[: len(header)])))
    return header, out


def is_unit_row(cells, policy, width):
    """True when a row consists mostly of known unit tokens (mg/L, %, h, ...)."""
    aliases = policy.get("units", {}).get("aliases", {})
    known = set(aliases.keys()) | {str(v).casefold() for v in aliases.values()}
    tokens = [str(c).strip() for c in cells if str(c).strip()]
    if not tokens or len(tokens) < max(2, int(0.6 * max(width, 1))):
        return False
    hits = sum(1 for token in tokens if token.casefold() in known)
    return hits >= max(2, 0.8 * len(tokens))


def normalize_table_value(value, path, policy, base_dir):
    if isinstance(value, str):
        candidate = value.strip()
        if len(candidate) >= 60 and re.match(r"^[A-Za-z0-9+/=\s]+$", candidate):
            try:
                decoded = base64.b64decode(re.sub(r"\s+", "", candidate), validate=True)
                decoded_text, _ = decode_bytes(decoded)
            except (ValueError, UnicodeDecodeError, binascii.Error):
                decoded_text = ""
            if decoded_text and "\n" in decoded_text and any(d in decoded_text for d in (",", "\t", ";", "|")):
                columns, rows = parse_delimited(decoded_text, policy)
                if columns:
                    return columns, rows, {"source": "base64_encoded_text"}
        if len(candidate) < 400 and re.search(r"\.(csv|tsv|txt)$", candidate, re.I):
            for root in (base_dir, os.path.dirname(base_dir), os.getcwd()):
                if not root:
                    continue
                full = os.path.join(root, candidate)
                if os.path.isfile(full):
                    with open(full, "rb") as handle:
                        text, _ = decode_bytes(handle.read())
                    columns, rows = parse_delimited(text, policy)
                    return columns, rows, {"source_file": full, "delimiter": "auto"}
        columns, rows = parse_delimited(value, policy)
        return columns, rows, {"source": "inline_text", "delimiter": "auto"}
    if isinstance(value, list) and value and all(isinstance(r, dict) for r in value):
        best = None
        for entry in value:
            content = ci_get(entry, ("content", "text", "data", "body", "csv", "payload"))
            if not isinstance(content, str) or len(content.strip()) < 20:
                continue
            inner_columns, inner_rows, inner_info = normalize_table_value(content, path + ".<file>", policy, base_dir)
            if inner_columns and (best is None or len(inner_rows) > len(best[1])):
                best = (inner_columns, inner_rows, {"source": "embedded_file", "detail": inner_info})
        if best:
            return best
    if isinstance(value, list) and value and all(isinstance(r, dict) for r in value):
        columns = []
        for row in value:
            for key in row.keys():
                if key not in columns:
                    columns.append(str(key))
        rows = [{str(k): row.get(k, "") for k in columns} for row in value]
        return columns, rows, {"source": "list_of_objects"}
    if isinstance(value, list) and value and all(isinstance(r, (list, tuple)) for r in value):
        header = [normalize_text(c, policy) or "col%d" % (i + 1) for i, c in enumerate(value[0])]
        if all(re.match(r"^[+-]?\d+(\.\d+)?$", str(c).strip()) for c in value[0]):
            header = ["col%d" % (i + 1) for i in range(len(value[0]))]
            body = value
        else:
            body = value[1:]
        rows = []
        for raw in body:
            padded = list(raw) + [""] * (len(header) - len(raw))
            rows.append(dict(zip(header, padded[: len(header)])))
        return header, rows, {"source": "list_of_lists"}
    if isinstance(value, dict):
        inner = ci_get(value, ("rows", "records", "data"))
        if inner is not None:
            return normalize_table_value(inner, path, policy, base_dir)
        lists = {
            k: v
            for k, v in value.items()
            if isinstance(v, list) and v and all(not isinstance(item, (dict, list)) for item in v)
        }
        if len(lists) >= 2:
            length = max(len(v) for v in lists.values())
            rows = []
            for index in range(length):
                rows.append({k: (v[index] if index < len(v) else "") for k, v in lists.items()})
            return list(lists.keys()), rows, {"source": "column_orientation"}
    return None, None, {}


def find_tables(case, policy, base_dir):
    candidates = []
    for path, value in walk(case):
        score = table_score(path, value)
        if not score:
            continue
        columns, rows, info = normalize_table_value(value, path, policy, base_dir)
        if not columns or rows is None or len(columns) < 2:
            continue
        if any(isinstance(cell, dict) for row in rows[:5] for cell in row.values()):
            continue
        candidates.append(
            {
                "path": path,
                "score": score + len(rows),
                "columns": columns,
                "rows": rows,
                "info": info,
            }
        )
    candidates.sort(key=lambda c: c["score"], reverse=True)
    unique = []
    seen = set()
    for candidate in candidates:
        try:
            signature = (
                tuple(str(c) for c in candidate["columns"]),
                len(candidate["rows"]),
                json.dumps(candidate["rows"][0], sort_keys=True, default=str)[:240],
            )
        except (TypeError, IndexError):
            signature = ("unknown", id(candidate))
        if signature in seen:
            continue
        seen.add(signature)
        unique.append(candidate)
    return unique


HINT_DICT_KEYS = (
    "unit", "units", "description", "desc", "type", "dtype", "datatype", "range", "min", "max",
    "meaning", "note", "notes", "definition", "format", "allowed", "allowed_values", "precision",
    "missing", "missing_code", "loq", "lod", "detection_limit", "scale", "role", "semantics",
    "\u5355\u4f4d", "\u8bf4\u660e", "\u542b\u4e49", "\u7c7b\u578b", "\u8303\u56f4", "\u5141\u8bb8", "\u7f3a\u5931",
    "\u68c0\u51fa\u9650",
)


def dictionary_score(path, value):
    if not isinstance(value, dict) or not value:
        return 0
    sub = [v for v in value.values() if isinstance(v, dict)]
    if len(sub) < 1 or len(sub) < 0.6 * len(value):
        return 0
    hits = 0
    for spec in sub:
        for key in spec.keys():
            lowered = str(key).lower()
            if any(hint in lowered for hint in HINT_DICT_KEYS):
                hits += 1
    if hits == 0:
        return 0
    score = hits + 4 * len(sub)
    low = path.lower()
    if any(h in low for h in ("dictionary", "dict", "schema", "field", "column", "variable", "meta", "codebook", "\u5b57\u5178")):
        score += 40
    return score


def find_dictionary(case):
    best = None
    for path, value in walk(case):
        score = dictionary_score(path, value)
        if score and (best is None or score > best[0]):
            best = (score, path, value)
    if best:
        return {"path": best[1], "fields": best[2], "score": best[0]}
    # list-of-fields form: [{"name": "...", "unit": "..."}]
    best = None
    for path, value in walk(case):
        if not isinstance(value, list) or len(value) < 2 or not all(isinstance(v, dict) for v in value):
            continue
        if not any(("name" in v or "field" in v or "column" in v) for v in value):
            continue
        hits = sum(1 for v in value for k in v if any(h in str(k).lower() for h in HINT_DICT_KEYS))
        if hits:
            score = hits + 40
            if best is None or score > best[0]:
                best = (score, path, value)
    if best:
        fields = {}
        for entry in best[2]:
            name = ci_get(entry, ("name", "field", "column", "variable"))
            if name:
                fields[str(name)] = {k: v for k, v in entry.items() if str(k).lower() not in ("name", "field", "column", "variable")}
        return {"path": best[1], "fields": fields, "score": best[0]}
    return {"path": None, "fields": {}, "score": 0}


RULE_HINTS = ("rule", "qc", "limit", "constraint", "spec", "range", "unit", "quality", "valid", "\u89c4\u5219", "\u8d28\u63a7", "\u9650\u5236")


def find_rules(case):
    entries = []
    for path, value in walk(case):
        low = path.lower()
        if not any(hint in low for hint in RULE_HINTS):
            continue
        if isinstance(value, dict):
            if any(isinstance(v, (dict, list)) for v in value.values()):
                for key, sub in value.items():
                    if isinstance(sub, dict):
                        merged = dict(sub)
                        merged.setdefault("field", key)
                        merged["_source"] = path + "." + str(key)
                        entries.append(merged)
                    elif isinstance(sub, list):
                        for item in sub:
                            if isinstance(item, dict):
                                merged = dict(item)
                                merged.setdefault("field", key)
                                merged["_source"] = path + "." + str(key)
                                entries.append(merged)
            else:
                merged = dict(value)
                merged["_source"] = path
                entries.append(merged)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    merged = dict(item)
                    merged["_source"] = path
                    entries.append(merged)
                elif isinstance(item, str) and any(hint in item.lower() for hint in RULE_HINTS):
                    entries.append({"text": item, "_source": path})
    unique = []
    seen = set()
    for entry in entries:
        signature = json.dumps({k: v for k, v in entry.items() if k != "_source"}, sort_keys=True, default=str)
        if signature in seen:
            continue
        seen.add(signature)
        unique.append(entry)
    return unique


def find_workorder(case):
    best = None
    for path, value in walk(case):
        low = path.lower()
        if not any(h in low for h in ("workorder", "work_order", "steps", "instructions", "requirements", "tasks", "checklist", "\u5de5\u5355", "\u6b65\u9aa4", "\u8981\u6c42")):
            continue
        items = []
        if isinstance(value, list):
            for item in value:
                if isinstance(item, str):
                    items.append(item)
                elif isinstance(item, dict):
                    text = ci_get(item, ("step", "task", "instruction", "text", "action", "description", "desc"))
                    items.append(str(text) if text else json.dumps(item, ensure_ascii=False)[:400])
        elif isinstance(value, dict):
            inner = ci_get(value, ("steps", "items", "tasks", "instructions"))
            if isinstance(inner, list):
                return find_workorder({"workorder": inner})
            text = ci_get(value, ("text", "description", "summary"))
            if text:
                items.append(str(text))
        elif isinstance(value, str):
            items = [ln.strip(" -*\t") for ln in value.splitlines() if ln.strip(" -*\t")]
        if items and (best is None or len(items) > len(best[1])):
            best = (path, items)
    return {"path": best[0] if best else None, "items": best[1] if best else []}


def find_contract(case):
    for path, value in walk(case):
        low = path.lower()
        if not any(h in low for h in ("output_contract", "result_contract", "contract", "expected_output", "required_output", "output_fields")):
            continue
        if isinstance(value, (dict, list)) and value:
            return {"path": path, "value": value}
    return {"path": None, "value": None}


def find_case_id(case, fallback):
    for key in ("case_id", "id", "case", "task_id", "name", "case_name"):
        value = ci_get(case, (key,))
        if isinstance(value, (str, int)) and str(value).strip():
            return str(value).strip()
    return fallback


# ----------------------------------------------------------------------------
# value parsing
# ----------------------------------------------------------------------------

NUMBER_RE = re.compile(r"[+-]?(?:\d+(?:[.,'\s]\d+)*)(?:[eE][+-]?\d+)?")
EXCEL_EPOCH = datetime(1899, 12, 30)


def parse_number(raw, prefer_thousands=None):
    """Return float or raise ValueError. Handles units, thousands, decimal comma."""
    if raw is None:
        raise ValueError("empty")
    text = unicodedata.normalize("NFKC", str(raw)).strip()
    if not text:
        raise ValueError("empty")
    text = text.replace("\u2212", "-").replace("\u2013", "-").replace("\u2014", "-")
    match = NUMBER_RE.search(text)
    if not match:
        raise ValueError("no_number")
    # reject digits that are part of an identifier such as "S-001" or "ID12":
    # a number must start at the string start or after a non-alphanumeric char
    if match.start() > 0 and text[match.start() - 1].isalnum():
        raise ValueError("embedded_in_token")
    # reject code-like tokens such as "2023-001" or "12-34": a lone leading number
    # followed by a dash and more digits is an identifier or a range, not a value
    if re.match(r"^\s*[+-]?\d+\s*-\s*\d+\s*$", text):
        raise ValueError("looks_like_code_or_range")
    body = match.group(0).replace(" ", "").replace("'", "").replace("\u00a0", "")
    exponent = ""
    exp_match = re.search(r"[eE][+-]?\d+$", body)
    if exp_match:
        exponent = exp_match.group(0)
        body = body[: exp_match.start()]
    has_dot = "." in body
    has_comma = "," in body
    if has_dot and has_comma:
        if body.rfind(",") > body.rfind("."):
            body = body.replace(".", "").replace(",", ".")
        else:
            body = body.replace(",", "")
    elif has_comma:
        parts = body.split(",")
        if len(parts) > 2:
            body = "".join(parts)
        else:
            left, right = parts
            digits = left.lstrip("+-")
            if len(right) == 3 and digits and digits != "0" and len(digits) <= 3:
                if prefer_thousands is True:
                    body = left + right
                elif prefer_thousands is False:
                    body = left + "." + right
                else:
                    raise ValueError("ambiguous_thousands")
            else:
                body = left + "." + right
    elif has_dot:
        parts = body.split(".")
        if len(parts) > 2:
            body = "".join(parts)
    try:
        value = float(body + exponent)
    except ValueError:
        raise ValueError("bad_number")
    if math.isnan(value) or math.isinf(value):
        raise ValueError("non_finite")
    return value


def parse_date(raw):
    """Return (datetime, note) or raise ValueError."""
    text = unicodedata.normalize("NFKC", str(raw)).strip()
    if not text:
        raise ValueError("empty")
    text = text.replace("/", "-").replace(".", "-")
    text = re.sub(r"\s+", " ", text)
    ambiguous = ""
    day_first = re.match(r"^(\d{1,2})-(\d{1,2})-\d{4}$", text)
    if day_first and int(day_first.group(1)) <= 12 and int(day_first.group(2)) <= 12:
        ambiguous = "ambiguous_dd_mm_vs_mm_dd_interpreted_day_first"
    for fmt in (
        "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
        "%Y-%m", "%d-%m-%Y", "%m-%d-%Y", "%Y%m%d", "%d-%m-%Y %H:%M:%S",
    ):
        try:
            return datetime.strptime(text, fmt), ambiguous
        except ValueError:
            continue
    if re.match(r"^\d{5}(\.\d+)?$", text):
        serial = float(text)
        if 20000 <= serial <= 80000:
            return EXCEL_EPOCH + timedelta(days=serial), "excel_serial_decoded"
    raise ValueError("unparsed_date")


DATE_FORMAT_ALIASES = {
    "dd/mm/yyyy": "%d/%m/%Y",
    "dd-mm-yyyy": "%d-%m-%Y",
    "mm/dd/yyyy": "%m/%d/%Y",
    "mm-dd-yyyy": "%m-%d-%Y",
    "yyyy-mm-dd": "%Y-%m-%d",
    "yyyy/mm/dd": "%Y/%m/%d",
    "%d/%m/%Y": "%d/%m/%Y",
    "%m/%d/%Y": "%m/%d/%Y",
    "%Y-%m-%d": "%Y-%m-%d",
}


def explicit_date_format(spec):
    """The date order declared by the dictionary/workorder, if any."""
    if not isinstance(spec, dict):
        return None
    declared = ci_get(spec, ("date_format", "dateformat", "format", "\u65e5\u671f\u683c\u5f0f"))
    if not isinstance(declared, str):
        return None
    cleaned = declared.strip()
    if cleaned in DATE_FORMAT_ALIASES:
        return DATE_FORMAT_ALIASES[cleaned]
    return DATE_FORMAT_ALIASES.get(cleaned.casefold(), None)


def explicit_decimal_style(spec):
    """True = comma is thousands, False = comma is decimal, None = undeclared."""
    if not isinstance(spec, dict):
        return None
    declared = ci_get(spec, ("decimal_style", "decimal", "number_format"))
    if not isinstance(declared, str):
        return None
    lowered = declared.strip().casefold()
    if lowered in ("comma_decimal", "comma", "european", "decimal_comma"):
        return False
    if lowered in ("thousands", "point", "us", "dot_decimal"):
        return True
    return None


def infer_thousands_hint(values, policy):
    """Column-level decision for the 1,234 vs 1.234 ambiguity.

    Returns True (comma is a thousands separator), False (comma is a decimal
    mark) or None (genuinely ambiguous — the caller must not guess).
    """
    ambiguous = 0
    decimal_evidence = 0
    for raw in values:
        if raw is None:
            continue
        text = normalize_text(raw, policy)
        if re.search(r"\d,\d{3}(?:\D|$)", text) and not re.search(r"\d,\d{1,2}(?:\D|$)", text) and not re.search(r"\d,\d{4,}", text):
            ambiguous += 1
        elif re.search(r"\d,\d{1,2}(?:\D|$)", text) or re.search(r"\d,\d{4,}", text):
            decimal_evidence += 1
    if decimal_evidence and not ambiguous:
        return False
    if ambiguous and not decimal_evidence:
        return True
    return None


def infer_kind(values, spec, policy, unit_hint=None):
    declared = ""
    if isinstance(spec, dict):
        declared = str(ci_get(spec, ("type", "dtype", "datatype", "format", "\u7c7b\u578b")) or "").lower()
    if any(token in declared for token in ("date", "time", "datetime", "\u65e5\u671f")):
        return "date"
    if any(token in declared for token in ("int", "float", "number", "numeric", "decimal", "double", "\u6570\u503c")):
        return "number"
    if any(token in declared for token in ("str", "text", "string", "categor", "enum", "\u6587\u672c")):
        return "text"
    samples = [v for v in values if isinstance(v, str) and v.strip()][:200]
    present = [v for v in values if v is not None and str(v).strip() != ""]
    native_numbers = [v for v in present if isinstance(v, (int, float)) and not isinstance(v, bool)]
    if present and len(native_numbers) >= 0.8 * len(present):
        return "number"
    if not samples:
        return "text"
    dateish = re.compile(r"(\d{4}[-/.]\d{1,2}[-/.]\d{1,2})|(\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4})")
    dated = sum(1 for sample in samples if dateish.search(sample))
    if dated >= 0.8 * len(samples):
        return "date"
    numeric = 0
    missingish = 0
    missing_tokens = set(policy.get("missing_tokens", []))
    censor_tokens = set(policy.get("censor_tokens", []))
    censor_prefixes = tuple(policy.get("censor_prefixes", []))
    for sample in samples:
        try:
            parse_number(sample)
            numeric += 1
        except ValueError:
            lowered = sample.casefold()
            if (
                lowered in missing_tokens
                or lowered in censor_tokens
                or any(lowered.startswith(prefix) or lowered.startswith(token + " ") for token in censor_tokens for prefix in censor_prefixes)
                or any(lowered.startswith(prefix) for prefix in censor_prefixes)
            ):
                missingish += 1
    if numeric >= 0.8 * len(samples):
        if len({norm_key(v) for v in samples}) <= 1 and len(samples) >= 3:
            return "text"  # every value parses but they are all identical: an identifier or constant code
        return "number"
    if numeric > 0 and (numeric + missingish) >= 0.8 * len(samples):
        return "number"  # a numeric measure with censored/blank cells is still numeric
    if unit_hint and numeric >= 0.5 * len(samples):
        return "number"  # a declared unit plus mostly numeric values settles the tie
    dated = 0
    for sample in samples[:80]:
        try:
            parse_date(sample)
            dated += 1
        except ValueError:
            pass
    if dated >= 0.8 * min(80, len(samples)):
        return "date"
    return "text"


# ----------------------------------------------------------------------------
# unit handling
# ----------------------------------------------------------------------------

UNIT_PAREN_RE = re.compile(r"[\(\[]\s*([^\)\]]{1,20})\s*[\)\]]\s*$")


def unit_from_column(name, policy):
    match = UNIT_PAREN_RE.search(str(name))
    if not match:
        return None
    token = match.group(1).strip().lower()
    aliases = policy.get("units", {}).get("aliases", {})
    return aliases.get(token, token if token in set(aliases.values()) else None)


def convert_value(value, source_unit, target_unit, policy):
    """Return (converted, factor, method) or raise KeyError/ValueError."""
    units = policy.get("units", {}).get("conversions", {})
    if source_unit == target_unit:
        return value, 1.0, "identity"
    if source_unit and target_unit and {source_unit.lower(), target_unit.lower()} & {"degc", "degf", "k"} and source_unit != target_unit:
        celsius = {"degC": value, "K": value - 273.15, "degF": (value - 32.0) * 5.0 / 9.0}[source_unit]
        back = {"degC": celsius, "K": celsius + 273.15, "degF": celsius * 9.0 / 5.0 + 32.0}[target_unit]
        return back, None, "affine_temperature"
    for group_name, table in units.items():
        if source_unit in table and target_unit in table:
            factor = float("%.12g" % (table[source_unit] / table[target_unit]))
            return float("%.12g" % (value * factor)), factor, "linear"
    raise KeyError("incompatible_units:%s->%s" % (source_unit, target_unit))


def unit_alias(token, policy):
    if not isinstance(token, str) or not token.strip():
        return None
    key = token.strip().casefold()
    aliases = policy.get("units", {}).get("aliases", {})
    return aliases.get(key, token.strip())


def detect_metric_column(columns, kinds, rows, dictionary):
    """Find the column that holds metric names, for long-format (tidy) tables."""
    fields = (dictionary or {}).get("fields") or {}
    if len(fields) < 2:
        return None, 0.0
    keys = {canonical_name(k) for k in fields}
    best_column, best_ratio = None, 0.0
    for column in columns:
        if kinds.get(column) != "text":
            continue
        values = [norm_key(row.get(column)) for row in rows if str(row.get(column) or "").strip()]
        if not values:
            continue
        hits = sum(1 for value in values if canonical_name(value) in keys)
        ratio = hits / float(len(values))
        if ratio > best_ratio:
            best_column, best_ratio = column, ratio
    return (best_column, best_ratio) if best_ratio >= 0.5 else (None, best_ratio)


def plan_per_row_units(kept, columns, kinds, metric_column, rules, policy, issues):
    """Convert long-format values whose unit is declared per metric, not per column."""
    if not metric_column:
        return []
    entries = []
    for column in columns:
        if column == metric_column or kinds.get(column) != "number":
            continue
        if spec_unit(column, {}, policy):
            continue  # the column already carries its own unit; column mode wins
        targets = set()
        for record in kept:
            spec = record.get("row_spec") or {}
            target = unit_alias(ci_get(spec, ("target_unit", "canonical_unit", "output_unit", "unit_target", "\u76ee\u6807\u5355\u4f4d")), policy)
            if target:
                targets.add(target)
        if len(targets) != 1:
            continue
        target = targets.pop()
        converted = 0
        for record in kept:
            spec = record.get("row_spec") or {}
            metric_name = record.get("metric_name") or ""
            source = spec_unit(metric_name, spec, policy)
            cell = record["cells"][column]
            if not source or not isinstance(cell.get("value"), float) or cell["kind"] not in ("valid", "censored"):
                continue
            try:
                new_value, factor, method = convert_value(cell["value"], source, target, policy)
            except (KeyError, ValueError):
                continue
            cell["raw_value"] = cell["value"]
            cell["value"] = new_value
            if cell["kind"] == "valid":
                cell["reason"] = "unit_converted"
            record.setdefault("unit_ctx", {})[column] = {"source": source, "target": target, "factor": factor}
            converted += 1
        if converted:
            entries.append(
                {
                    "field": column,
                    "source_unit": "per-row (by %s)" % metric_column,
                    "target_unit": target,
                    "applied": True,
                    "factor": None,
                    "reason": "",
                    "n_converted": converted,
                    "reversible": True,
                    "method": "per_row",
                }
            )
            issues.append(
                {
                    "row": "*",
                    "field": column,
                    "issue": "unit_converted",
                    "action": "each value converted from its own metric unit",
                    "detail": "target=%s n=%d keyed by %s" % (target, converted, metric_column),
                }
            )
    return entries


# ----------------------------------------------------------------------------
# cell classification
# ----------------------------------------------------------------------------

def cell_status_code(cell):
    """Fixed vocabulary for the per-cell status column."""
    kind = cell.get("kind")
    if kind == "censored":
        return "censored"
    if kind == "missing":
        return "sentinel" if cell.get("reason") == "sentinel_code" else "missing"
    if kind == "ambiguous":
        return cell.get("reason") or "ambiguous"
    if kind == "invalid":
        return "invalid"
    if cell.get("qc"):
        return "out_of_range"
    if cell.get("reason") in ("normalized", "encoding_repaired"):
        return cell["reason"]
    if cell.get("reason") == "unit_converted":
        return "converted"
    return "valid"


def classify(raw, kind, spec, policy, prefer_thousands=None):
    """Return dict(kind, value, reason, detail)."""
    text = normalize_text(raw, policy)
    lowered = text.casefold()
    missing_tokens = set(policy.get("missing_tokens", []))
    if text == "" or lowered in missing_tokens:
        return {"kind": "missing", "value": None, "reason": "not_recorded", "detail": "", "raw": "" if raw is None else str(raw)}
    censor_tokens = set(policy.get("censor_tokens", []))
    censor_prefixes = tuple(policy.get("censor_prefixes", []))
    is_censored = False
    if kind in ("number", "date"):
        is_censored = any(lowered.startswith(p) or lowered == p for p in censor_prefixes) or any(
            tok and (lowered == tok or lowered.startswith(tok + " ") or lowered.startswith(tok + "<")) for tok in censor_tokens
        )
    if is_censored:
        bound = None
        stripped = re.sub(r"^\s*(?:<=?|\u2264|\uff1c|lt\.?|less than)\s*", "", text, flags=re.I)
        stripped = re.sub(r"^\s*(?:nd|n\.d\.?|bdl|lod|loq|not detected|\u672a\u68c0\u51fa|\u4f4e\u4e8e\u68c0\u51fa\u9650)\s*", "", stripped, flags=re.I)
        try:
            bound = parse_number(stripped)
        except ValueError:
            bound = None
        return {"kind": "censored", "value": bound, "reason": "below_detection_limit", "detail": text, "raw": str(raw)}
    declared_missing = set()
    if isinstance(spec, dict):
        for key in ("missing_code", "missing_codes", "missing"):
            extra = ci_get(spec, (key,))
            if isinstance(extra, (list, tuple)):
                for item in extra:
                    try:
                        declared_missing.add(float(item))
                    except (TypeError, ValueError):
                        declared_missing.add(str(item))
            elif extra is not None:
                try:
                    declared_missing.add(float(extra))
                except (TypeError, ValueError):
                    declared_missing.add(str(extra))
    sentinels = set(declared_missing) | set(policy.get("sentinel_codes", []))
    if kind == "number":
        try:
            value = parse_number(text, prefer_thousands)
        except ValueError as exc:
            if str(exc) == "ambiguous_thousands":
                return {"kind": "ambiguous", "value": None, "reason": "ambiguous_number", "detail": text, "raw": str(raw)}
            return {"kind": "invalid", "value": None, "reason": "unparseable_number", "detail": text + ":" + str(exc), "raw": str(raw)}
        if value in sentinels:
            return {"kind": "missing", "value": None, "reason": "sentinel_code", "detail": text, "raw": str(raw)}
        return {"kind": "valid", "value": value, "reason": "", "detail": "", "raw": str(raw)}
    if kind == "date":
        declared_format = explicit_date_format(spec)
        if declared_format:
            candidate = text.replace("-", "/").replace(".", "/") if "/" in declared_format else text.replace("/", "-").replace(".", "-")
            try:
                parsed = datetime.strptime(candidate, declared_format)
                has_time = (parsed.hour, parsed.minute, parsed.second) != (0, 0, 0)
                return {
                    "kind": "valid",
                    "value": parsed.strftime("%Y-%m-%dT%H:%M:%S" if has_time else "%Y-%m-%d"),
                    "reason": "declared_format",
                    "detail": "",
                    "raw": str(raw),
                }
            except ValueError:
                pass
        try:
            parsed, note = parse_date(text)
        except ValueError:
            return {"kind": "invalid", "value": None, "reason": "unparseable_date", "detail": text, "raw": str(raw)}
        if note.startswith("ambiguous"):
            return {"kind": "ambiguous", "value": None, "reason": "ambiguous_date", "detail": text, "raw": str(raw)}
        has_time = (parsed.hour, parsed.minute, parsed.second) != (0, 0, 0)
        return {
            "kind": "valid",
            "value": parsed.strftime("%Y-%m-%dT%H:%M:%S" if has_time else "%Y-%m-%d"),
            "reason": note,
            "detail": "",
            "raw": str(raw),
        }
    raw_text = "" if raw is None else str(raw)
    note = ""
    if raw_text != text:
        note = "encoding_repaired" if repair_mojibake(raw_text) == text else "normalized"
    return {"kind": "valid", "value": text, "reason": note, "detail": "", "raw": raw_text}


def fmt_number(value, digits=12):
    if value is None:
        return ""
    if float(value) == int(value) and abs(value) < 1e15:
        return str(int(value))
    return "%.*g" % (digits, value)


def cell_text(cell, digits=12):
    if cell["kind"] == "valid":
        if isinstance(cell["value"], float):
            return fmt_number(cell["value"], digits)
        return str(cell["value"])
    return ""


def cell_repr(cell):
    """Raw-or-clean text used to compare duplicate rows without losing evidence."""
    if cell.get("kind") == "valid":
        return cell_text(cell)
    return str(cell.get("raw", ""))


# ----------------------------------------------------------------------------
# duplicate handling
# ----------------------------------------------------------------------------

DEDUP_WORDS = ("\u53bb\u91cd", "\u67e5\u91cd", "\u91cd\u590d", "\u5408\u5e76", "dedupe", "dedup", "duplicate", "unique")


def workorder_dedup_key(workorder_items, columns):
    """Extract the deduplication key the workorder explicitly authorises.

    A workorder that says "dedupe on sample_id" is user authorisation and must
    outrank any statistical guess. Returns (columns, source_text) or ([], "").
    """
    for item in workorder_items or []:
        text = str(item)
        lowered = text.casefold()
        if not any(word in lowered for word in DEDUP_WORDS):
            continue
        hits = []
        for column in columns:
            name = str(column).casefold()
            if len(name) >= 3 and (name in lowered or norm_key(name) in norm_key(lowered)):
                hits.append(column)
        if hits:
            return hits, text
    return [], ""


def parse_workorder_policies(workorder_items, policy):
    """Extract cleaning policy the workorder states in words.

    Only unambiguous statements are honoured: a single target unit, an explicit
    date pattern, or a sentinel number next to a missing-value word. Anything
    ambiguous is left to the dictionary and reported instead of guessed.
    """
    text = " \n ".join(str(item) for item in workorder_items or [])
    lowered = text.casefold()
    aliases = policy.get("units", {}).get("aliases", {})
    known_units = {str(value) for value in aliases.values()}

    units_in_text = []
    for token in re.findall(r"[a-z\u00b5\u03bc%/]+(?:\s*/\s*[a-z\u00b5\u03bc]+)?", lowered):
        compact = re.sub(r"\s+", "", token)
        alias = aliases.get(compact)
        if alias and alias not in units_in_text:
            units_in_text.append(alias)

    date_format = None
    for pattern, fmt in DATE_FORMAT_ALIASES.items():
        if pattern in lowered:
            date_format = fmt
            break

    sentinels = []
    for match in re.finditer(r"(-?\d{2,5})\s*(?:\u8868\u793a|\u4ee3\u8868|=|\u4e3a)?\s*(?:\u7f3a\u5931|\u672a\u6d4b|\u672a\u68c0\u51fa|\u65e0\u6548|missing|not measured|not detected)", lowered):
        try:
            sentinels.append(float(match.group(1)))
        except ValueError:
            continue

    return {
        "target_unit_candidates": units_in_text,
        "target_unit": units_in_text[0] if len(units_in_text) == 1 else None,
        "date_format": date_format,
        "missing_codes": sentinels,
        "source_text": text[:500],
    }


def build_dedup_keys(columns, rows, dictionary, policy):
    specs = {}
    for column in columns:
        spec = match_spec(column, dictionary)
        if isinstance(spec, dict):
            specs[column] = spec
    declared = []
    for column, spec in specs.items():
        key_flag = ci_get(spec, ("primary_key", "is_key", "key", "primary", "\u4e3b\u952e"))
        if key_flag not in (None, False, "", 0):
            declared.append(column)
    if declared:
        return declared, "declared_in_dictionary", True
    patterns = policy.get("dedup", {}).get("key_name_patterns", [])
    candidates = []
    for column in columns:
        score = 0
        for pattern in patterns:
            try:
                if re.search(pattern, str(column), re.I):
                    score += 1
            except re.error:
                continue
        if score:
            values = [norm_key(row.get(column)) for row in rows if norm_key(row.get(column))]
            if values:
                uniqueness = len(set(values)) / float(len(values))
                candidates.append((score + uniqueness, column, uniqueness))
    candidates.sort(reverse=True)
    limit = policy.get("dedup", {}).get("max_key_columns", 3)
    # greedy: only accept an inferred key that actually separates rows; add columns
    # until the combination is (near) unique. A single 50%-unique id column must
    # never be used on its own, otherwise distinct visits collapse into one group.
    ordered = [c[1] for c in candidates]
    chosen = []
    combined = None
    for column in ordered[:limit]:
        trial = chosen + [column]
        keys = [tuple(norm_key(row.get(c)) for c in trial) for row in rows]
        combined = len(set(keys)) / float(len(keys)) if keys else 0.0
        chosen = trial
        if combined >= 0.98:
            break
    if chosen and combined is not None and combined >= 0.8:
        confident = combined >= 0.95
        return chosen, "inferred_from_column_names(uniqueness=%.2f)" % combined, confident
    return [], "none", False


def dedupe(rows, columns, key_columns, issues, keep_policy, allow_delete=True):
    # 1) exact full-row duplicates are byte-identical records: safe to drop
    exact_groups = {}
    for index, row in enumerate(rows):
        signature = tuple(norm_key(cell_repr(row.get("cells", {}).get(column, {}))) for column in columns)
        exact_groups.setdefault(signature, []).append(index)
    exact_drop = set()
    removed = []
    for signature, members in exact_groups.items():
        if len(members) < 2:
            continue
        for other in members[1:]:
            exact_drop.add(other)
            removed.append(
                {
                    "row": rows[other].get("record_id"),
                    "source_index": rows[other].get("__src"),
                    "reason": "exact_duplicate",
                    "kept_row": rows[members[0]].get("record_id"),
                    "key": {},
                }
            )
    if exact_drop:
        issues.append(
            {
                "row": "*",
                "field": "*",
                "issue": "exact_duplicate_rows_removed",
                "action": "rows identical in every field were removed",
                "detail": "%d rows" % len(exact_drop),
            }
        )
    rows = [row for index, row in enumerate(rows) if index not in exact_drop]
    if not key_columns:
        return rows, removed, {"key_columns": [], "method": "exact_full_row_only", "groups": 0, "removed": len(removed), "candidates": []}
    completeness = []
    for row in rows:
        score = 0
        for column in columns:
            cell = row.get("cells", {}).get(column, {})
            if cell.get("kind") == "valid":
                score += 1
        completeness.append(score)
    groups = {}
    for index, row in enumerate(rows):
        key = tuple(norm_key(row.get("cells", {}).get(column, {}).get("value", row.get(column, ""))) for column in key_columns)
        groups.setdefault(key, []).append(index)
    kept_rows = []
    removed_indexes = set()
    group_report = []
    candidates = []
    for key, members in groups.items():
        if len(members) == 1:
            continue
        if not allow_delete:
            candidates.append(
                {
                    "key": {c: cell_text(rows[members[0]]["cells"][c]) if c in rows[members[0]]["cells"] else "" for c in key_columns},
                    "rows": [rows[m].get("record_id") for m in members],
                }
            )
            continue
        ranked = sorted(members, key=lambda i: (-completeness[i], i))
        keeper = ranked[0]
        conflicts = []
        for other in ranked[1:]:
            removed_indexes.add(other)
            diffs = []
            for column in columns:
                a = cell_repr(rows[keeper]["cells"][column]) if column in rows[keeper]["cells"] else ""
                b = cell_repr(rows[other]["cells"][column]) if column in rows[other]["cells"] else ""
                if norm_key(a) != norm_key(b) and a and b:
                    diffs.append({"field": column, "kept": a, "dropped": b})
            if diffs:
                conflicts.append({"dropped_row": rows[other].get("record_id"), "fields": diffs})
            removed.append(
                {
                    "row": rows[other].get("record_id"),
                    "source_index": rows[other].get("__src"),
                    "reason": "duplicate_key",
                    "kept_row": rows[keeper].get("record_id"),
                    "key": {c: cell_text(rows[keeper]["cells"][c]) if c in rows[keeper]["cells"] else "" for c in key_columns},
                }
            )
        if conflicts:
            issues.append(
                {
                    "row": rows[keeper].get("record_id"),
                    "field": ",".join(key_columns),
                    "issue": "duplicate_rows_conflict",
                    "action": "kept_most_complete_row, conflict recorded, no averaging",
                    "detail": json.dumps(conflicts, ensure_ascii=False)[:600],
                }
            )
        group_report.append(
            {
                "key": {c: cell_text(rows[keeper]["cells"][c]) if c in rows[keeper]["cells"] else "" for c in key_columns},
                "n": len(members),
                "kept": rows[keeper].get("record_id"),
            }
        )
    for index, row in enumerate(rows):
        if index not in removed_indexes:
            kept_rows.append(row)
    return kept_rows, removed, {
        "key_columns": key_columns,
        "method": keep_policy,
        "groups": len(group_report),
        "removed": len(removed),
        "details": group_report,
        "mode": "delete" if allow_delete else "report_only",
        "candidates": candidates,
    }


# ----------------------------------------------------------------------------
# schema matching
# ----------------------------------------------------------------------------

def canonical_name(name):
    text = unicodedata.normalize("NFKC", str(name)).casefold()
    text = UNIT_PAREN_RE.sub("", text)
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", text)


def match_spec(column, dictionary):
    fields = dictionary.get("fields") or {}
    if not fields:
        return {}
    if column in fields:
        return fields[column]
    lowered = {str(k).casefold(): v for k, v in fields.items()}
    if str(column).casefold() in lowered:
        return lowered[str(column).casefold()]
    target = canonical_name(column)
    for key, value in fields.items():
        if canonical_name(key) == target:
            return value
    for key, value in fields.items():
        if canonical_name(key) and (canonical_name(key) in target or target in canonical_name(key)):
            return value
    return {}


def spec_unit(column, spec, policy):
    unit = None
    if isinstance(spec, dict):
        unit = ci_get(spec, ("unit", "units", "uom", "\u5355\u4f4d"))
    if isinstance(unit, str) and unit.strip():
        token = unit.strip().lower()
        aliases = policy.get("units", {}).get("aliases", {})
        return aliases.get(token, unit.strip())
    return unit_from_column(column, policy)


def spec_bounds(spec, rules, column):
    bounds = {"min": None, "max": None, "loq": None, "lod": None, "target_unit": None}
    sources = []
    if isinstance(spec, dict):
        for key in ("min", "minimum", "lower", "lower_bound", "low", "\u4e0b\u9650"):
            value = ci_get(spec, (key,))
            if isinstance(value, (int, float)):
                bounds["min"] = float(value)
                sources.append("dictionary:%s" % key)
        for key in ("max", "maximum", "upper", "upper_bound", "high", "\u4e0a\u9650"):
            value = ci_get(spec, (key,))
            if isinstance(value, (int, float)):
                bounds["max"] = float(value)
                sources.append("dictionary:%s" % key)
        for key in ("loq", "lod", "detection_limit", "limit_of_detection"):
            value = ci_get(spec, (key,))
            if isinstance(value, (int, float)):
                bounds[key if key in ("loq", "lod") else "lod"] = float(value)
                sources.append("dictionary:%s" % key)
        for key in ("target_unit", "canonical_unit", "output_unit", "unit_target", "\u76ee\u6807\u5355\u4f4d"):
            value = ci_get(spec, (key,))
            if isinstance(value, str) and value.strip():
                bounds["target_unit"] = value.strip()
                sources.append("dictionary:%s" % key)
        if isinstance(ci_get(spec, ("range", "\u8303\u56f4")), (list, tuple)) and len(ci_get(spec, ("range",))) == 2:
            low, high = ci_get(spec, ("range",))
            if isinstance(low, (int, float)):
                bounds["min"] = float(low)
                sources.append("dictionary:range[0]")
            if isinstance(high, (int, float)):
                bounds["max"] = float(high)
                sources.append("dictionary:range[1]")
    for rule in rules:
        field = ci_get(rule, ("field", "metric", "analyte", "parameter", "column", "name", "id"))
        if not isinstance(field, str) or canonical_name(field) != canonical_name(column):
            continue
        for key in ("min", "minimum", "lower", "low"):
            value = ci_get(rule, (key,))
            if isinstance(value, (int, float)) and bounds["min"] is None:
                bounds["min"] = float(value)
                sources.append("%s:%s" % (rule.get("_source", "rule"), key))
        for key in ("max", "maximum", "upper", "high"):
            value = ci_get(rule, (key,))
            if isinstance(value, (int, float)) and bounds["max"] is None:
                bounds["max"] = float(value)
                sources.append("%s:%s" % (rule.get("_source", "rule"), key))
        if bounds["target_unit"] is None:
            value = ci_get(rule, ("target_unit", "unit", "\u76ee\u6807\u5355\u4f4d"))
            if isinstance(value, str) and value.strip():
                bounds["target_unit"] = value.strip()
                sources.append("%s:unit" % rule.get("_source", "rule"))
    bounds["sources"] = sources
    return bounds


# ----------------------------------------------------------------------------
# report and contract helpers
# ----------------------------------------------------------------------------

def round_sig(value, digits=6):
    if isinstance(value, float):
        return float("%.*g" % (digits, value))
    return value


def quantile(values, q):
    """Linear-interpolation quantile used for descriptive field statistics."""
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


def build_workorder_compliance(workorder, executed):
    mapping = {
        "discovery": ("dictionary", "\u5b57\u5178", "field semantics", "\u5b57\u6bb5\u8bed\u4e49", "read the data", "schema", "codebook"),
        "missing": ("missing", "\u7f3a\u5931", "\u586b\u8865", "\u63d2\u8865", "null", "not detected", "\u672a\u68c0\u51fa", "blank", "sentinel"),
        "outlier": ("outlier", "\u5f02\u5e38", "\u79bb\u7fa4", "\u8d85\u9650", "\u6781\u503c", "out of range", "physical"),
        "duplicate": ("duplicate", "\u91cd\u590d", "\u53bb\u91cd", "dedup"),
        "unit": ("unit", "\u5355\u4f4d", "\u6362\u7b97", "\u91cf\u7eb2", "convert", "concentration", "mg/l", "ug/ml", "\u00b5g"),
        "format": ("format", "\u683c\u5f0f", "\u7f16\u7801", "\u65e5\u671f", "encoding", "date", "iso", "delimiter", "\u5206\u9694"),
        "report": ("report", "\u62a5\u544a", "\u8d28\u91cf", "qc", "count", "consisten"),
    }
    evidence = {
        "discovery": ["qc_report.json#diagnostics"],
        "missing": ["cell_status.csv", "qc_report.json#fields"],
        "outlier": ["issue_ledger.csv", "qc_report.json#fields"],
        "duplicate": ["dedup_removed.csv", "duplicate_candidates.csv", "source_rows.csv"],
        "unit": ["unit_conversions.json"],
        "format": ["cleaned_table.csv", "cell_status.csv"],
        "report": ["qc_report.json", "validation.json"],
    }
    rows = []
    for item in workorder:
        text = str(item).casefold()
        actions = []
        for action, tokens in mapping.items():
            if any(token in text for token in tokens):
                actions.append(action)
        if not actions:
            actions = ["unspecified"]
        rows.append(
            {
                "step": item,
                "detected_actions": actions,
                "applied": [a for a in actions if executed.get(a)],
                "not_applied": [a for a in actions if not executed.get(a) and a != "unspecified"],
                "evidence": sorted({path for a in actions if executed.get(a) for path in evidence.get(a, [])}),
            }
        )
    return rows


def fill_contract(contract, artifacts, report, rows_meta, policy):
    values = {}
    unresolved = []
    entries = []
    if isinstance(contract, dict):
        entries = [(k, v) for k, v in contract.items()]
    elif isinstance(contract, list):
        for item in contract:
            if isinstance(item, str):
                entries.append((item, ""))
            elif isinstance(item, dict):
                name = ci_get(item, ("name", "field", "key", "id", "output"))
                entries.append((str(name) if name else json.dumps(item)[:40], item))
    for name, description in entries:
        low = name.casefold()
        value = None
        if any(t in low for t in ("clean", "cleaned", "table", "data", "dataset")) and any(t in low for t in ("row", "table", "data", "record")):
            value = {
                "artifact": "cleaned_table.csv",
                "rows": rows_meta["rows_out"],
                "columns": ["record_id"] + rows_meta["columns"],
            }
        elif any(t in low for t in ("qc", "quality", "report", "check")):
            value = {"artifact": "qc_report.json", "summary": report.get("summary", {})}
        elif any(t in low for t in ("issue", "problem", "defect", "finding", "anomal")):
            value = {"artifact": "issue_ledger.csv", "count": report.get("summary", {}).get("issues", 0)}
        elif any(t in low for t in ("dedup", "duplicat", "\u91cd\u590d")):
            value = {"artifact": "dedup_removed.csv", "removed": report.get("duplicates", {}).get("removed", 0)}
        elif any(t in low for t in ("unit", "conversion", "mapping", "\u5355\u4f4d")):
            value = {"artifact": "unit_conversions.json", "entries": len(report.get("unit_conversions", []))}
        elif any(t in low for t in ("log", "change", "decision", "rationale", "trace")):
            value = {"artifact": "run_log.json"}
        elif any(t in low for t in ("count", "number", "total", "n_", "rows")):
            for key in ("rows_out", "rows_in", "issues"):
                if key in low and key in report.get("summary", {}):
                    value = report["summary"][key]
                    break
            if value is None and "rows" in report.get("summary", {}):
                value = report["summary"]["rows"]
        elif any(t in low for t in ("field", "column", "schema", "dictionary", "\u5b57\u6bb5")):
            value = {"artifact": "qc_report.json#fields", "count": len(report.get("fields", []))}
        if value is None:
            unresolved.append(name)
            value = {
                "status": "not_available",
                "reason": policy.get("contract", {}).get("unavailable_reason", "not derivable"),
                "evidence": ["qc_report.json", "result.json:artifacts"],
            }
        values[name] = value
    return values, unresolved, entries


# ----------------------------------------------------------------------------
# main pipeline
# ----------------------------------------------------------------------------

def write_csv(path, header, rows):
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        for row in rows:
            writer.writerow(row)


def scan_for_tables(case, policy, base_dir):
    """Fallback used when case.json carries no inline table: read sibling data files.

    Deliberately narrow: only .csv/.tsv/.txt, never markdown (task briefs often
    contain tables that are not data), never our own output artefacts, and never
    a directory that looks like an output folder. A wrong table is worse than an
    honest failure.
    """
    ARTEFACT_NAMES = {
        "cleaned_table.csv",
        "cell_status.csv",
        "issue_ledger.csv",
        "dedup_removed.csv",
        "duplicate_candidates.csv",
        "source_rows.csv",
        "plot_ready.csv",
    }
    SKIP_DIR_HINTS = ("out", "output", "result", "report", ".git", "__pycache__")
    SKIP_MD_NAMES = ("task.md", "readme.md", "instructions.md", "submission.md", "rubric.md", "notes.md")
    roots = []
    for root in (base_dir, os.path.join(base_dir or ".", "input"), os.path.join(os.getcwd(), "input"), os.getcwd(), "/input"):
        if root and os.path.isdir(root) and root not in roots:
            roots.append(root)
    candidates = []
    for root in roots:
        try:
            names = sorted(os.listdir(root))
        except OSError:
            continue
        for name in names:
            if name.casefold() in ARTEFACT_NAMES:
                continue
            if not re.search(r"\.(csv|tsv|txt)$", name, re.I):
                continue
            full = os.path.join(root, name)
            if not os.path.isfile(full):
                continue
            if any(hint in part.casefold() for part in full.split(os.sep)[:-1] for hint in SKIP_DIR_HINTS):
                continue
            try:
                with open(full, "rb") as handle:
                    snippet, _ = decode_bytes(handle.read(4 * 1024 * 1024))
                columns, rows = parse_delimited(snippet, policy)
            except (OSError, UnicodeDecodeError):
                continue
            if columns and rows and len(columns) >= 2:
                candidates.append(
                    {
                        "path": full,
                        "score": len(rows) + len(columns),
                        "columns": columns,
                        "rows": rows,
                        "info": {"source_file": full, "detected_by": "directory_scan", "low_confidence": True},
                    }
                )
    candidates.sort(key=lambda c: c["score"], reverse=True)
    # last resort: a markdown data table, but never from the task brief or docs
    if not candidates:
        for root in roots:
            try:
                names = sorted(os.listdir(root))
            except OSError:
                continue
            for name in names:
                if not re.search(r"\.(md|markdown)$", name, re.I) or name.casefold() in SKIP_MD_NAMES:
                    continue
                full = os.path.join(root, name)
                if not os.path.isfile(full):
                    continue
                try:
                    with open(full, "rb") as handle:
                        snippet, _ = decode_bytes(handle.read(4 * 1024 * 1024))
                except OSError:
                    continue
                for block in markdown_tables(snippet):
                    columns, rows = parse_delimited(block, policy)
                    if columns and rows and len(columns) >= 2:
                        candidates.append(
                            {
                                "path": full,
                                "score": len(rows) + len(columns),
                                "columns": columns,
                                "rows": rows,
                                "info": {"source_file": full, "detected_by": "markdown_scan", "low_confidence": True},
                            }
                        )
                        break
    candidates.sort(key=lambda c: c["score"], reverse=True)
    return candidates


def markdown_tables(text):
    """Extract pipe tables from markdown, returning each table as delimited text."""
    lines = text.splitlines()
    blocks = []
    current = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("|") and stripped.count("|") >= 2:
            current.append(stripped)
        elif current:
            if len(current) >= 2:
                blocks.append("\n".join(current))
            current = []
    if len(current) >= 2:
        blocks.append("\n".join(current))
    return blocks


def build_cross_table(records, columns, tables, out_dir, issues):
    """Align the cleaned primary table with any sibling tables on a shared key.

    The challenge statement describes the same sample appearing in several
    tables; this reports which key was used, how many rows matched, and keeps a
    joined artefact so the alignment can be checked row by row. It never guesses
    a mapping: with no credible shared key the step reports that instead.
    """
    if len(tables) < 2:
        return None, []
    results = []
    joined_written = []
    for index, table in enumerate(tables[1:], start=1):
        label = "table%d" % index
        other_columns = [str(c) for c in table["columns"]]
        shared = []
        for primary_column in columns:
            for other_column in other_columns:
                if canonical_name(primary_column) and canonical_name(primary_column) == canonical_name(other_column):
                    shared.append((primary_column, other_column))
                    break
        if not shared:
            results.append({"table": label, "path": table["path"], "status": "no_shared_key", "shared_columns": []})
            continue
        best = None
        for primary_column, other_column in shared:
            primary_keys = {
                norm_key(record["cells"][primary_column]["value"])
                for record in records
                if record["cells"][primary_column]["kind"] == "valid" and norm_key(record["cells"][primary_column]["value"])
            }
            other_keys = {norm_key(row.get(other_column)) for row in table["rows"] if norm_key(row.get(other_column))}
            if not primary_keys or not other_keys:
                continue
            overlap = len(primary_keys & other_keys) / float(len(primary_keys))
            if best is None or overlap > best[0]:
                best = (overlap, primary_column, other_column, primary_keys & other_keys)
        if not best or best[0] < 0.3:
            results.append(
                {
                    "table": label,
                    "path": table["path"],
                    "status": "weak_key_overlap",
                    "shared_columns": [p for p, _ in shared][:5],
                    "best_overlap": round(best[0], 3) if best else 0.0,
                }
            )
            continue
        overlap, primary_column, other_column, intersection = best
        lookup = {}
        duplicate_keys = 0
        for row in table["rows"]:
            key = norm_key(row.get(other_column))
            if not key:
                continue
            if key in lookup:
                duplicate_keys += 1
                continue
            lookup[key] = row
        matched = 0
        only_primary = 0
        joined_rows = []
        for record in records:
            key = norm_key(record["cells"][primary_column].get("value", ""))
            other = lookup.get(key) if key else None
            if other is not None:
                matched += 1
            elif key:
                only_primary += 1
            joined_rows.append((record, other))
        secondary_columns = [c for c in other_columns if c != other_column][:20]
        joined_header = ["record_id", primary_column] + ["%s__%s" % (label, c) for c in secondary_columns]
        write_csv(
            os.path.join(out_dir, "joined_%s.csv" % label),
            joined_header,
            [
                [record["record_id"], cell_text(record["cells"][primary_column])] + ["" if other is None else str(other.get(c, "")) for c in secondary_columns]
                for record, other in joined_rows
            ],
        )
        joined_written.append("joined_%s.csv" % label)
        stats = {
            "table": label,
            "path": table["path"],
            "status": "joined",
            "key": {"primary_column": primary_column, "other_column": other_column},
            "overlap_ratio": round(overlap, 4),
            "rows_primary": len(records),
            "rows_other": len(table["rows"]),
            "unique_keys_primary": len({norm_key(r["cells"][primary_column].get("value", "")) for r in records if r["cells"][primary_column]["kind"] == "valid"}),
            "unique_keys_other": len({norm_key(row.get(other_column)) for row in table["rows"] if norm_key(row.get(other_column))}),
            "matched_rows": matched,
            "only_in_primary": only_primary,
            "only_in_other": len(set(lookup) - intersection),
            "duplicate_keys_in_other": duplicate_keys,
            "artifact": "joined_%s.csv" % label,
        }
        results.append(stats)
        if only_primary or duplicate_keys:
            issues.append(
                {
                    "row": "*",
                    "field": primary_column,
                    "issue": "cross_table_alignment",
                    "action": "matched on normalised key; unmatched and duplicate keys reported",
                    "detail": "%s: matched=%d only_primary=%d duplicates_in_other=%d" % (label, matched, only_primary, duplicate_keys),
                }
            )
    payload = {"schema_version": "cross-table/v1", "tables": results, "joined_artifacts": joined_written}
    return payload, joined_written


def run(case_path, out_dir, policy, policy_path, table_hint=None, enable_cross_table=False):
    started = time.time()
    os.makedirs(out_dir, exist_ok=True)
    base_dir = os.path.dirname(os.path.abspath(case_path)) if os.path.isfile(case_path) else case_path
    if os.path.isdir(case_path):
        candidate = os.path.join(case_path, "case.json")
        if os.path.isfile(candidate):
            case_path = candidate
        base_dir = os.path.abspath(case_path if os.path.isdir(case_path) else os.path.dirname(case_path))
    with open(case_path, "rb") as handle:
        raw = handle.read()
    text, encoding = decode_bytes(raw)
    repair_notes = []
    case = load_case_json(text, repair_notes)
    if not isinstance(case, dict):
        case = {"payload": case}

    case_id = find_case_id(case, os.path.splitext(os.path.basename(case_path))[0])
    discovery = {"tables": [], "dictionary_path": None, "rules": 0, "workorder_path": None, "contract_path": None}

    # output hygiene: a rerun must not mix with files from a previous run
    for stale in (
        "cleaned_table.csv",
        "cell_status.csv",
        "issue_ledger.csv",
        "dedup_removed.csv",
        "duplicate_candidates.csv",
        "source_rows.csv",
        "unit_conversions.json",
        "qc_report.json",
        "run_log.json",
        "result.json",
        "validation.json",
        "input_snapshot.json",
        "cross_table.json",
        "profile.json",
        "chart_plan.json",
        "plot_ready.csv",
    ):
        try:
            os.remove(os.path.join(out_dir, stale))
        except OSError:
            pass
    for name in sorted(os.listdir(out_dir)):
        if name.startswith("joined_") and name.endswith(".csv"):
            try:
                os.remove(os.path.join(out_dir, name))
            except OSError:
                pass

    tables = find_tables(case, policy, base_dir)
    if not tables:
        tables = scan_for_tables(case, policy, base_dir)
    if table_hint and tables:
        selected = [t for t in tables if table_hint.casefold() in str(t["path"]).casefold()]
        if selected:
            tables = selected
    if not tables:
        raise ValueError("no tabular data found in case.json or next to it (looked for lists of objects, delimited text, column-oriented dicts, csv/tsv files)")
    dictionary = find_dictionary(case)
    rules = find_rules(case)
    workorder = find_workorder(case)
    contract = find_contract(case)

    primary = tables[0]
    scan_fallback = bool((primary.get("info") or {}).get("low_confidence"))
    columns = [str(c) for c in primary["columns"]]
    rows = primary["rows"]
    discovery["tables"] = [{"path": t["path"], "rows": len(t["rows"]), "columns": len(t["columns"]), "source": t["info"]} for t in tables]
    discovery["dictionary_path"] = dictionary["path"]
    discovery["rules"] = len(rules)
    discovery["workorder_path"] = workorder["path"]
    discovery["contract_path"] = contract["path"]

    specs = {column: match_spec(column, dictionary) for column in columns}
    wo_policy = parse_workorder_policies(workorder.get("items"), policy)
    if wo_policy["missing_codes"]:
        policy["sentinel_codes"] = sorted(set(policy.get("sentinel_codes", [])) | set(wo_policy["missing_codes"]))
    for column in columns:
        spec = dict(specs.get(column) or {})
        if wo_policy["date_format"] and not explicit_date_format(spec):
            spec.setdefault("date_format", wo_policy["date_format"])
        if wo_policy["target_unit"] and not ci_get(spec, ("target_unit", "canonical_unit", "output_unit", "unit_target")):
            spec.setdefault("target_unit", wo_policy["target_unit"])
        specs[column] = spec
    kinds = {}
    for column in columns:
        kinds[column] = infer_kind([row.get(column) for row in rows], specs.get(column), policy, unit_from_column(column, policy))
    thousand_hints = {}
    for column in columns:
        if kinds[column] == "number":
            declared_style = explicit_decimal_style(specs.get(column))
            thousand_hints[column] = declared_style if declared_style is not None else infer_thousands_hint([row.get(column) for row in rows], policy)
    metric_column, metric_coverage = detect_metric_column(columns, kinds, rows, dictionary)
    discovery["metric_column"] = metric_column
    discovery["metric_coverage"] = round(metric_coverage, 3)

    with open(os.path.join(out_dir, "input_snapshot.json"), "w", encoding="utf-8") as handle:
        handle.write(text)

    issues = []
    records = []
    ambiguous_dates = 0
    header_key = [norm_key(column) for column in columns]
    source_rows = []
    repeated_header_rows = []
    blank_indexes = []
    blank_rows = 0
    for index, row in enumerate(rows):
        values = [normalize_text(row.get(column), policy) for column in columns]
        if not any(values):
            blank_indexes.append(index + 1)
            blank_rows += 1
            continue
        if [norm_key(value) for value in values] == header_key:
            repeated_header_rows.append(index + 1)
            continue
        source_rows.append((index, row))

    for position, (index, row) in enumerate(source_rows):
        cells = {}
        for column in columns:
            cells[column] = classify(row.get(column), kinds[column], specs.get(column), policy, thousand_hints.get(column))
            if kinds[column] == "date" and cells[column].get("reason", "").startswith("ambiguous"):
                ambiguous_dates += 1
        record = {"__src": index + 1, "record_id": "R%04d" % (position + 1), "cells": cells}
        if metric_column:
            name_cell = cells.get(metric_column, {})
            record["metric_name"] = name_cell.get("value") if name_cell.get("kind") == "valid" else ""
            record["row_spec"] = match_spec(record["metric_name"] or "", dictionary)
        records.append(record)
    if repeated_header_rows:
        issues.append(
            {
                "row": "*",
                "field": "*",
                "issue": "repeated_header_rows_removed",
                "action": "rows identical to the header were dropped before cleaning",
                "detail": "source row numbers %s" % repeated_header_rows[:20],
            }
        )
    if ambiguous_dates:
        issues.append(
            {
                "row": "*",
                "field": ",".join(c for c in columns if kinds[c] == "date"),
                "issue": "ambiguous_date_interpretation",
                "action": "day-first applied, flagged for human confirmation",
                "detail": "%d date cells were valid under both dd/mm and mm/dd; see cell_status.csv" % ambiguous_dates,
            }
        )

    # duplicate handling on canonical keys
    dict_keys, dict_method, dict_confident = build_dedup_keys(columns, [row for _, row in source_rows], dictionary, policy)
    wo_keys, wo_text = workorder_dedup_key(workorder.get("items"), columns)
    conflict = None
    if wo_keys:
        key_columns, key_method, allow_delete, authorization = wo_keys, "workorder", True, "workorder"
        if dict_method.startswith("declared") and dict_keys and {norm_key(k) for k in dict_keys} != {norm_key(k) for k in wo_keys}:
            conflict = {
                "workorder_key": wo_keys,
                "dictionary_key": dict_keys,
                "resolution": "workorder wins (explicit instruction), conflict reported",
            }
            issues.append(
                {
                    "row": "*",
                    "field": ",".join(wo_keys),
                    "issue": "workorder_dictionary_key_conflict",
                    "action": "used the workorder key, reported the conflict",
                    "detail": "workorder=%s dictionary=%s" % (wo_keys, dict_keys),
                }
            )
    elif dict_confident and dict_keys:
        key_columns, key_method, allow_delete, authorization = dict_keys, dict_method, True, "dictionary"
    elif dict_keys:
        key_columns, key_method, allow_delete, authorization = dict_keys, dict_method, False, "none(weak_inference)"
    else:
        key_columns, key_method, allow_delete, authorization = [], "none", False, "none"
    kept, removed, dedup_report = dedupe(
        records, columns, key_columns, issues, policy.get("dedup", {}).get("keep", "most_complete_then_first"), allow_delete
    )
    dedup_report["key_source"] = key_method
    dedup_report["key_confident"] = allow_delete
    dedup_report["key_authorization"] = authorization
    dedup_report["workorder_text"] = wo_text
    dedup_report["conflict"] = conflict
    if key_columns and not allow_delete:
        issues.append(
            {
                "row": "*",
                "field": ",".join(key_columns),
                "issue": "duplicate_candidates_not_removed",
                "action": "no workorder/dictionary authorisation; rows kept, candidates reported for manual decision",
                "detail": "key=%s source=%s" % (key_columns, key_method),
            }
        )

    per_row_entries = plan_per_row_units(kept, columns, kinds, metric_column, rules, policy, issues)
    per_row_fields = {entry["field"] for entry in per_row_entries}
    per_row_targets = {entry["field"]: entry["target_unit"] for entry in per_row_entries}

    # unit conversion: plan first (so bounds are converted with the same factor), then apply
    unit_map = []
    unit_plan = {}
    for column in columns:
        if column in per_row_fields:
            continue
        spec = specs.get(column)
        source_unit = spec_unit(column, spec, policy)
        target_unit = spec_bounds(spec, rules, column).get("target_unit")
        entry = {
            "field": column,
            "source_unit": source_unit,
            "target_unit": target_unit,
            "applied": False,
            "factor": None,
            "reason": "",
            "n_converted": 0,
            "reversible": True,
        }
        if not source_unit and not target_unit:
            entry["reason"] = "no_unit_metadata"
        elif not target_unit:
            entry["reason"] = "no_target_unit_declared"
        elif not source_unit:
            entry["reason"] = "no_source_unit_declared"
        elif source_unit == target_unit:
            entry["reason"] = "identity"
            entry["applied"] = True
            entry["method"] = "identity"
        else:
            try:
                _, factor, method = convert_value(1.0, source_unit, target_unit, policy)
            except (KeyError, ValueError) as exc:
                entry["reason"] = str(exc)
            else:
                entry.update({"applied": True, "factor": factor if method == "linear" else None, "method": method})
        unit_plan[column] = entry
        unit_map.append(entry)
    unit_map.extend(per_row_entries)

    for column, entry in unit_plan.items():
        if not entry["applied"] or entry["source_unit"] == entry["target_unit"]:
            continue
        converted = 0
        for record in kept:
            cell = record["cells"][column]
            if cell["kind"] in ("valid", "censored") and isinstance(cell["value"], float):
                try:
                    new_value, _, _ = convert_value(cell["value"], entry["source_unit"], entry["target_unit"], policy)
                except (KeyError, ValueError):
                    continue
                cell["raw_value"] = cell["value"]
                cell["value"] = new_value
                if cell["kind"] == "valid":
                    cell["reason"] = "unit_converted"
                converted += 1
        entry["n_converted"] = converted
        if converted:
            issues.append(
                {
                    "row": "*",
                    "field": column,
                    "issue": "unit_converted",
                    "action": "multiplied by factor" if entry["factor"] is not None else "converted (affine)",
                    "detail": "%s -> %s factor=%s n=%d" % (entry["source_unit"], entry["target_unit"], entry["factor"], converted),
                }
            )

    # range / physical bound checks (never delete, only flag)
    def scaled_bound(column, value):
        if value is None:
            return None
        entry = unit_plan.get(column) or {}
        if not entry.get("applied") or entry.get("source_unit") == entry.get("target_unit"):
            return value
        try:
            converted, _, _ = convert_value(float(value), entry["source_unit"], entry["target_unit"], policy)
            return converted
        except (KeyError, ValueError):
            return value

    field_stats = {}
    for column in columns:
        spec = specs.get(column)
        bounds = spec_bounds(spec, rules, column)
        bound_min = scaled_bound(column, bounds["min"])
        bound_max = scaled_bound(column, bounds["max"])
        valid_values = []
        missing = 0
        missing_reasons = {}
        censored = 0
        invalid = 0
        ambiguous = 0
        out_of_range = 0
        for record in kept:
            cell = record["cells"][column]
            if cell["kind"] == "missing":
                missing += 1
                missing_reasons[cell["reason"]] = missing_reasons.get(cell["reason"], 0) + 1
            elif cell["kind"] == "censored":
                censored += 1
            elif cell["kind"] == "invalid":
                invalid += 1
                issues.append({"row": record["record_id"], "field": column, "issue": "unparseable_value", "action": "kept as missing, raw preserved", "detail": cell.get("detail", "")})
            elif cell["kind"] == "ambiguous":
                ambiguous += 1
                issues.append(
                    {
                        "row": record["record_id"],
                        "field": column,
                        "issue": cell.get("reason", "ambiguous"),
                        "action": "value left unresolved, original text preserved in <field>__raw",
                        "detail": cell.get("detail", ""),
                    }
                )
            elif cell["kind"] == "valid" and isinstance(cell["value"], float):
                record_min, record_max = bound_min, bound_max
                context = (record.get("unit_ctx") or {}).get(column)
                if context and context.get("factor"):
                    row_bounds = spec_bounds(record.get("row_spec") or {}, rules, record.get("metric_name") or "")
                    record_min = row_bounds["min"] * context["factor"] if row_bounds["min"] is not None else None
                    record_max = row_bounds["max"] * context["factor"] if row_bounds["max"] is not None else None
                if record_min is not None and cell["value"] < record_min:
                    cell["qc"] = "below_physical_min"
                    out_of_range += 1
                elif record_max is not None and cell["value"] > record_max:
                    cell["qc"] = "above_physical_max"
                    out_of_range += 1
                if cell.get("qc"):
                    cell["reason"] = ";".join([r for r in (cell.get("reason", ""), cell["qc"]) if r])
                    issues.append(
                        {
                            "row": record["record_id"],
                            "field": column,
                            "issue": cell["qc"],
                            "action": "retained in table, flagged, excluded only by downstream choice",
                            "detail": "%s not in [%s, %s]" % (cell["value"], record_min, record_max),
                        }
                    )
                valid_values.append(cell["value"])
            elif cell["kind"] == "valid":
                valid_values.append(cell["value"])
        numeric_values = [v for v in valid_values if isinstance(v, float)]
        plan = unit_plan.get(column) or {}
        value_unit = plan.get("target_unit") if plan.get("applied") and plan.get("target_unit") else spec_unit(column, spec, policy)
        if column in per_row_targets:
            value_unit = per_row_targets[column]
        field_stats[column] = {
            "field": column,
            "kind": kinds[column],
            "unit": value_unit,
            "source_unit": spec_unit(column, spec, policy),
            "target_unit": bounds.get("target_unit"),
            "n_total": len(kept),
            "n_valid": len(valid_values),
            "n_missing": missing,
            "n_missing_by_reason": missing_reasons,
            "n_censored": censored,
            "n_invalid": invalid,
            "n_ambiguous": ambiguous,
            "n_out_of_range": out_of_range,
            "n_distinct": len({str(v) for v in valid_values}),
            "min": round_sig(min(numeric_values), 6) if numeric_values else None,
            "max": round_sig(max(numeric_values), 6) if numeric_values else None,
            "median": round_sig(quantile(numeric_values, 0.5), 6) if numeric_values else None,
            "p25": round_sig(quantile(numeric_values, 0.25), 6) if numeric_values else None,
            "p75": round_sig(quantile(numeric_values, 0.75), 6) if numeric_values else None,
            "descriptive_only": True,
            "bounds": {
                "min": scaled_bound(column, bounds["min"]),
                "max": scaled_bound(column, bounds["max"]),
                "loq": scaled_bound(column, bounds["loq"]),
                "lod": scaled_bound(column, bounds["lod"]),
            },
            "bounds_in_source_units": {k: bounds[k] for k in ("min", "max", "loq", "lod") if bounds.get(k) is not None},
            "bounds_sources": bounds.get("sources", []),
            "rule": "dictionary+rules" if bounds.get("sources") else "no_explicit_bound",
        }

    metrics_summary = []
    if metric_column:
        grouped = {}
        for record in kept:
            name = record.get("metric_name") or "(unnamed)"
            bucket = grouped.setdefault(name, {"metric": name, "rows": 0, "fields": {}})
            bucket["rows"] += 1
            for column in columns:
                if column == metric_column or kinds[column] != "number":
                    continue
                cell = record["cells"][column]
                stat = bucket["fields"].setdefault(
                    column,
                    {
                        "n": 0,
                        "valid": 0,
                        "missing": 0,
                        "censored": 0,
                        "invalid": 0,
                        "out_of_range": 0,
                        "unit": spec_unit(name, record.get("row_spec") or {}, policy),
                    },
                )
                stat["n"] += 1
                if cell["kind"] == "valid":
                    stat["valid"] += 1
                elif cell["kind"] == "missing":
                    stat["missing"] += 1
                elif cell["kind"] == "censored":
                    stat["censored"] += 1
                elif cell["kind"] == "invalid":
                    stat["invalid"] += 1
                elif cell["kind"] == "ambiguous":
                    stat["ambiguous"] = stat.get("ambiguous", 0) + 1
                if cell.get("qc"):
                    stat["out_of_range"] += 1
        metrics_summary = sorted(grouped.values(), key=lambda item: item["metric"])

    cross_table_reason = "flag" if enable_cross_table else ""
    if not enable_cross_table and len(tables) > 1:
        wo_text_all = " ".join(str(item) for item in workorder.get("items") or []).casefold()
        if any(token in wo_text_all for token in ("join", "merge", "\u5bf9\u9f50", "\u5173\u8054", "\u8fde\u63a5", "\u5408\u5e76", "\u591a\u8868", "\u4e09\u5f20\u8868", "\u4e24\u5f20\u8868", "align", "link")):
            enable_cross_table = True
            cross_table_reason = "workorder_mentions_joining"
    cross_table, joined_artifacts = (None, [])
    if enable_cross_table:
        cross_table, joined_artifacts = build_cross_table(kept, columns, tables, out_dir, issues)
        if cross_table:
            cross_table["trigger"] = cross_table_reason

    # write cleaned table
    table_path = os.path.join(out_dir, "cleaned_table.csv")
    header = ["record_id"]
    for column in columns:
        header.append(column)
        header.append(column + "__raw")
        header.append(column + "__status")
    expected_header = list(header)
    table_rows = []
    for record in kept:
        row = [record["record_id"]]
        for column in columns:
            cell = record["cells"][column]
            row.append(cell_text(cell))
            row.append(str(cell.get("raw", "")))
            row.append(cell_status_code(cell))
        table_rows.append(row)
    write_csv(table_path, header, table_rows)

    # per-cell status ledger
    status_rows = []
    for record in kept:
        for column in columns:
            cell = record["cells"][column]
            if cell["kind"] == "valid" and not cell.get("qc") and cell.get("reason", "") in ("", "unit_converted"):
                continue
            status_rows.append(
                [
                    record["record_id"],
                    record.get("__src", ""),
                    column,
                    cell["kind"],
                    cell.get("reason", ""),
                    cell.get("raw", cell.get("detail", "")),
                    cell_text(cell) if cell["kind"] == "valid" else "",
                ]
            )
    write_csv(
        os.path.join(out_dir, "cell_status.csv"),
        ["record_id", "source_row", "field", "status", "reason", "raw_value", "cleaned_value"],
        status_rows,
    )

    # row-level provenance: every source row accounted for, no need to join the cell ledger
    disposition = {}
    for record in kept:
        disposition[record["__src"]] = ["kept", record["record_id"], "", ""]
    for entry in removed:
        source_index = entry.get("source_index")
        if source_index is not None:
            disposition[source_index] = ["removed", entry.get("row", ""), entry.get("kept_row", ""), entry.get("reason", "")]
    for group in dedup_report.get("candidates") or []:
        for rid in group.get("rows", []):
            match = next((item for item in records if item.get("record_id") == rid), None)
            if match:
                disposition[match["__src"]] = ["candidate", rid, "", "duplicate_candidate"]
    for index in repeated_header_rows:
        disposition[index] = ["dropped_repeated_header", "", "", "row identical to header"]
    for index in blank_indexes:
        disposition[index] = ["dropped_blank", "", "", "empty row"]
    manifest = []
    for source_index in sorted(disposition):
        item = disposition[source_index]
        manifest.append([source_index, item[0], item[1], item[2], item[3]])
    write_csv(os.path.join(out_dir, "source_rows.csv"), ["source_row", "disposition", "record_id", "kept_row", "reason"], manifest)

    # field-level issue ledger
    write_csv(
        os.path.join(out_dir, "issue_ledger.csv"),
        ["row", "field", "issue", "action", "detail"],
        [[i.get("row", ""), i.get("field", ""), i.get("issue", ""), i.get("action", ""), i.get("detail", "")] for i in issues],
    )

    # removed duplicates
    write_csv(
        os.path.join(out_dir, "dedup_removed.csv"),
        ["row", "source_index", "reason", "kept_row", "key"],
        [[d["row"], d["source_index"], d["reason"], d["kept_row"], json.dumps(d["key"], ensure_ascii=False)] for d in removed],
    )
    candidates = dedup_report.get("candidates") or []
    if candidates:
        write_csv(
            os.path.join(out_dir, "duplicate_candidates.csv"),
            ["key", "rows", "n"],
            [[json.dumps(c["key"], ensure_ascii=False), ",".join(c["rows"]), len(c["rows"])] for c in candidates],
        )

    with open(os.path.join(out_dir, "unit_conversions.json"), "w", encoding="utf-8") as handle:
        json.dump({"schema_version": "unit-map/v1", "case_id": case_id, "entries": unit_map}, handle, ensure_ascii=False, indent=2)

    executed = {
        "missing": True,
        "outlier": True,
        "duplicate": bool(key_columns),
        "unit": any(entry["applied"] for entry in unit_map),
        "format": True,
        "report": True,
    }
    compliance = build_workorder_compliance(workorder["items"], executed)

    readiness = []
    for column in columns:
        stats = field_stats[column]
        if stats["kind"] != "number":
            continue
        notes = []
        needs = []
        total = max(stats["n_total"], 1)
        if stats["n_missing"]:
            notes.append("%d/%d values are missing (%.0f%%); downstream n must be reported" % (stats["n_missing"], total, 100.0 * stats["n_missing"] / total))
        if stats["n_censored"]:
            notes.append("%d values are censored (below detection limit); a mean of observed values is biased upward" % stats["n_censored"])
            needs.append("censoring-aware summary or an explicit statement that censored values are excluded")
        if stats["n_out_of_range"]:
            notes.append("%d values sit outside the declared bounds and were retained with a flag" % stats["n_out_of_range"])
            needs.append("explicit include/exclude decision with the flag column as evidence")
        if stats["n_invalid"]:
            notes.append("%d values could not be parsed and are kept as missing" % stats["n_invalid"])
        readiness.append(
            {
                "field": column,
                "unit": stats.get("unit"),
                "n_total": stats["n_total"],
                "n_valid": stats["n_valid"],
                "notes": notes,
                "needs_decision_before_statistics": needs,
                "descriptive_only": True,
                "population_inference": "not performed",
            }
        )

    report = {
        "schema_version": "qc-report/v1",
        "case_id": case_id,
        "generated_by": {"skill": "research-data-cleaning", "version": VERSION, "engine": "scripts/clean.py"},
        "input": {"path": os.path.abspath(case_path), "sha256": sha256_file(case_path), "bytes": len(raw), "encoding": encoding},
        "table": {"rows_in": len(rows), "rows_out": len(kept), "columns": columns, "source_path": primary["path"]},
        "summary": {
            "rows": len(kept),
            "rows_in": len(rows),
            "rows_out": len(kept),
            "issues": len(issues),
            "fields": len(columns),
            "duplicates_removed": len(removed),
        },
        "fields": list(field_stats.values()),
        "metrics": metrics_summary,
        "duplicates": dedup_report,
        "cross_table": cross_table,
        "unit_conversions": unit_map,
        "workorder_compliance": compliance,
        "analysis_readiness": readiness,
        "cross_table": cross_table,
        "imputation": {"policy": "none", "reason": "values are never imputed; missing/censored/invalid cells stay empty and are surfaced in cell_status.csv"},
        "diagnostics": {
            "dictionary": dictionary["path"],
            "rules": len(rules),
            "tables": discovery["tables"],
            "contract": contract["path"],
            "metric_column": metric_column,
            "metric_coverage": round(metric_coverage, 3),
            "input_repairs": repair_notes,
            "blank_rows_dropped": blank_rows,
            "repeated_header_rows_dropped": len(repeated_header_rows),
        },
    }

    # self check: recompute counts from the written table
    checked_rows = 0
    with open(table_path, "r", encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader, [])
        for _ in reader:
            checked_rows += 1
    checks = [
        {"name": "rows_reported_equals_rows_written", "ok": checked_rows == len(kept), "reported": len(kept), "written": checked_rows},
        {"name": "columns_reported_equals_header", "ok": header == expected_header},
        {
            "name": "missing_counts_sum_to_total",
            "ok": all(
                stats["n_valid"] + stats["n_missing"] + stats["n_censored"] + stats["n_invalid"] + stats.get("n_ambiguous", 0) == stats["n_total"]
                for stats in field_stats.values()
            ),
        },
        {
            "name": "raw_and_status_columns_present",
            "ok": all((column + "__raw") in expected_header and (column + "__status") in expected_header for column in columns),
        },
        {
            "name": "status_values_in_vocabulary",
            "ok": all(
                cell_status_code(record["cells"][column])
                in (
                    "valid",
                    "missing",
                    "sentinel",
                    "censored",
                    "out_of_range",
                    "invalid",
                    "converted",
                    "ambiguous_number",
                    "ambiguous_date",
                    "normalized",
                    "encoding_repaired",
                )
                for record in kept
                for column in columns
            ),
        },
        {
            "name": "source_rows_accounted_for",
            "ok": len(manifest) == len(rows),
            "manifest_rows": len(manifest),
            "input_rows": len(rows),
        },
    ]
    report["self_check"] = {"ok": all(c["ok"] for c in checks), "checks": checks}

    rows_meta = {"rows_out": len(kept), "rows_in": len(rows), "columns": columns}
    contract_value = contract["value"]
    contract_source = "case.json:%s" % contract["path"] if contract_value else "default(no contract declared in case.json)"
    if not contract_value:
        contract_value = {
            "cleaned_table": "analysis-ready table",
            "qc_report": "field-level quality report consistent with the table",
            "issue_list": "per-record and per-field issues with the action taken",
            "row_count": "number of rows in the cleaned table",
        }
    contract_values, unresolved, contract_entries = fill_contract(contract_value, {}, report, rows_meta, policy)
    report["contract"] = {"path": contract["path"], "source": contract_source, "fields": [e[0] for e in contract_entries], "unresolved": unresolved}

    with open(os.path.join(out_dir, "qc_report.json"), "w", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)

    run_log = {
        "schema_version": "run-log/v1",
        "case_id": case_id,
        "skill_version": VERSION,
        "python": sys.version,
        "platform": sys.platform,
        "policy_version": policy.get("schema_version"),
        "policy": {"path": policy_path, "sha256": sha256_file(policy_path) if policy_path and os.path.isfile(policy_path) else None},
        "engine_sha256": sha256_file(os.path.abspath(__file__)),
        "input_sha256": sha256_file(case_path),
        "deterministic": {"random_seed": None, "randomness_used": False, "ordering": "source_order"},
        "steps": [
            {"step": "decode", "detail": {"encoding": encoding, "repairs": repair_notes}},
            {"step": "discover", "detail": discovery},
            {"step": "classify", "detail": {c: kinds[c] for c in columns}},
            {"step": "dedupe", "detail": {"key_columns": key_columns, "key_source": key_method, "removed": len(removed)}},
            {"step": "units", "detail": [{"field": e["field"], "applied": e["applied"], "source": e["source_unit"], "target": e["target_unit"]} for e in unit_map]},
            {"step": "range_checks", "detail": {"fields": len(field_stats)}},
            {"step": "write", "detail": ["cleaned_table.csv", "cell_status.csv", "issue_ledger.csv", "dedup_removed.csv", "unit_conversions.json", "qc_report.json"]},
        ],
        "elapsed_seconds": round(time.time() - started, 3),
    }
    with open(os.path.join(out_dir, "run_log.json"), "w", encoding="utf-8") as handle:
        json.dump(run_log, handle, ensure_ascii=False, indent=2)

    artifacts = {
        "cleaned_table": {"path": "cleaned_table.csv", "rows": len(kept), "columns": ["record_id"] + columns, "format": "csv"},
        "cell_status": {"path": "cell_status.csv", "rows": len(status_rows), "format": "csv"},
        "issue_ledger": {"path": "issue_ledger.csv", "rows": len(issues)},
        "dedup_removed": {"path": "dedup_removed.csv", "rows": len(removed)},
        "source_rows": {"path": "source_rows.csv", "rows": len(manifest)},
        "unit_conversions": {"path": "unit_conversions.json"},
        "qc_report": {"path": "qc_report.json"},
        "run_log": {"path": "run_log.json"},
    }
    if cross_table:
        with open(os.path.join(out_dir, "cross_table.json"), "w", encoding="utf-8") as handle:
            json.dump(cross_table, handle, ensure_ascii=False, indent=2)
        artifacts["cross_table"] = {"path": "cross_table.json", "tables": len(cross_table.get("tables", []))}
    for position, joined_name in enumerate(joined_artifacts, start=1):
        artifacts["joined_table_%d" % position] = {"path": joined_name}

    uncertainty = []
    for step in compliance:
        if step.get("not_applied"):
            uncertainty.append(
                {
                    "issue": "workorder step not applied: %s" % step["step"],
                    "action": "not_applied=%s" % step["not_applied"],
                }
            )
    for name in unresolved:
        uncertainty.append({"contract_field": name, "issue": "not derivable from provided inputs", "action": "reported as not_available with artifact pointers"})
    if not key_columns:
        uncertainty.append({"issue": "no duplicate key could be declared or inferred", "action": "only exact full-row duplicates were checked"})
    if scan_fallback:
        uncertainty.append(
            {
                "issue": "the case.json carried no inline table; data was read from a sibling file",
                "action": "verify that %s is the intended input" % tables[0]["path"],
            }
        )
    if repair_notes:
        uncertainty.append(
            {
                "issue": "the input JSON was not valid as-is; bounded repair applied",
                "action": "; ".join(repair_notes) + " — values were not invented, but review the input if the case is expected to be clean",
            }
        )
    for entry in unit_map:
        if entry["applied"]:
            continue
        if kinds.get(entry["field"]) != "number" and not (entry["source_unit"] or entry["target_unit"]):
            continue
        if not entry["applied"]:
            uncertainty.append({"field": entry["field"], "issue": "unit conversion not applied: " + entry["reason"], "action": "values kept in source unit"})
    if report.get("diagnostics", {}).get("dictionary") is None:
        uncertainty.append({"issue": "no data dictionary found", "action": "column types inferred from values; field semantics unverified"})

    limitations = [
        "No imputation or population inference is performed by design.",
        "Out-of-range values are flagged, not removed; downstream analysis must decide exclusion explicitly.",
        "Units are converted only when the dictionary or QC rules declare a target unit.",
    ]
    if not rows:
        limitations.append("The input table contains zero data rows; cleaned_table.csv carries the header only.")
        uncertainty.append({"issue": "empty input table", "action": "reported zero rows instead of failing or inventing data"})

    result = {
        "schema_version": "result/v1",
        "case_id": case_id,
        "status": "success"
        if (
            report["self_check"]["ok"]
            and not unresolved
            and not [k for k, v in contract_values.items() if isinstance(v, dict) and v.get("status") == "not_available"]
            and not contract_source.startswith("default")
        )
        else "partial",
        "summary": "Cleaned %d rows (%d in) across %d fields; %d issues; %d duplicates removed; report/tables cross-checked."
        % (len(kept), len(rows), len(columns), len(issues), len(removed)),
        "artifacts": artifacts,
        "quality": {
            "self_check_ok": report["self_check"]["ok"],
            "missing_total": sum(s["n_missing"] for s in field_stats.values()),
            "censored_total": sum(s["n_censored"] for s in field_stats.values()),
            "invalid_total": sum(s["n_invalid"] for s in field_stats.values()),
            "out_of_range_total": sum(s["n_out_of_range"] for s in field_stats.values()),
            "imputation": "none",
        },
        "workorder_compliance": compliance,
        "sources": [
            {"type": "input", "path": os.path.abspath(case_path), "sha256": sha256_file(case_path)},
            {"type": "policy", "path": os.path.abspath(policy_path) if policy_path else None},
            {"type": "dictionary", "json_path": dictionary["path"]},
            {"type": "rules", "count": len(rules)},
        ],
        "uncertainty": uncertainty,
        "limitations": limitations,
        "output_contract": contract_values,
    }
    for name, value in contract_values.items():
        if name not in result:
            result[name] = value
    with open(os.path.join(out_dir, "result.json"), "w", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)

    # built-in acceptance gate: success is only claimed when the independent
    # verifier agrees (contract keys, case_id, artefacts, counts, ledger links)
    verification = {"all_pass": False, "checks": [], "error": None}
    try:
        import validate as _validate

        verification = _validate.check(out_dir, os.path.abspath(case_path))
    except Exception as exc:  # never hide a verifier crash
        verification = {"all_pass": False, "checks": [], "error": "%s: %s" % (type(exc).__name__, exc)}
    verification.pop("out_dir", None)  # keep validation.json byte-identical across output directories
    with open(os.path.join(out_dir, "validation.json"), "w", encoding="utf-8") as handle:
        json.dump(verification, handle, ensure_ascii=False, indent=2)
    if not verification.get("all_pass") and result.get("status") == "success":
        result["status"] = "partial"
        result.setdefault("uncertainty", []).append(
            {"issue": "independent verification failed", "action": "status downgraded to partial; see validation.json"}
        )
        with open(os.path.join(out_dir, "result.json"), "w", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2)

    summary = {
        "status": "ok",
        "case_id": case_id,
        "out_dir": os.path.abspath(out_dir),
        "rows_in": len(rows),
        "rows_out": len(kept),
        "columns": columns,
        "kinds": kinds,
        "issues": len(issues),
        "duplicates_removed": len(removed),
        "self_check_ok": report["self_check"]["ok"],
        "all_pass": bool(verification.get("all_pass")),
        "verification_failures": [c["name"] for c in verification.get("checks", []) if not c.get("ok")],
        "contract_fields": [e[0] for e in contract_entries],
        "contract_unresolved": unresolved,
        "artifacts": sorted(artifacts),
    }
    return summary


def load_policy(path):
    with open(os.path.join(SKILL_ROOT, "config", "cleaning_policy.json"), "r", encoding="utf-8") as handle:
        policy = json.load(handle)
    if path:
        with open(path, "r", encoding="utf-8") as handle:
            override = json.load(handle)
        deep_update(policy, override)
    return policy


def deep_update(base, override):
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            deep_update(base[key], value)
        else:
            base[key] = value
    return base


def main(argv=None):
    parser = argparse.ArgumentParser(description="Clean a research-data case bundle deterministically.")
    parser.add_argument("--case", required=True, help="case.json path (or a directory containing case.json)")
    parser.add_argument("--out", required=True, help="output directory")
    parser.add_argument("--policy", default=None, help="optional policy override JSON")
    parser.add_argument("--table-path", default=None, help="substring of the JSON path when the case holds several tables")
    parser.add_argument("--cross-table", action="store_true", help="also align sibling tables on a shared key (off by default)")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)
    default_policy_path = os.path.join(SKILL_ROOT, "config", "cleaning_policy.json")
    policy_path = args.policy or default_policy_path
    try:
        policy = load_policy(args.policy)
        summary = run(args.case, args.out, policy, policy_path, args.table_path, args.cross_table)
        if not args.quiet:
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:  # never die silently: write an honest partial result
        os.makedirs(args.out, exist_ok=True)
        case_id_guess = os.path.splitext(os.path.basename(args.case))[0]
        try:
            with open(args.case, "rb") as handle:
                raw = handle.read()
            text, _ = decode_bytes(raw)
            parsed = load_case_json(text, [])
            if isinstance(parsed, dict):
                case_id_guess = find_case_id(parsed, case_id_guess)
        except Exception:
            pass
        failure = {
            "schema_version": "result/v1",
            "case_id": case_id_guess,
            "status": "failed",
            "error": "%s: %s" % (type(exc).__name__, exc),
            "summary": "cleaning could not run; no fabricated results were produced",
            "artifacts": {},
            "uncertainty": [{"issue": str(exc)}],
            "diagnosis": {
                "input": os.path.abspath(args.case),
                "hint": "run scripts/probe.py on the input to see what was discovered",
            },
        }
        with open(os.path.join(args.out, "result.json"), "w", encoding="utf-8") as handle:
            json.dump(failure, handle, ensure_ascii=False, indent=2)
        if not args.quiet:
            print(json.dumps(failure, ensure_ascii=False, indent=2))
        return 2


if __name__ == "__main__":
    sys.exit(main())

