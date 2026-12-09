"""Turn legacy result HTML files into saved multi-file reconciliation jobs."""
from __future__ import annotations

import posixpath
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable

from api.schemas import JobDefinition
from api.services.compare_bulk_import import SheetError, read_table  # noqa: F401  (SheetError re-exported)
from api.services.legacy_result_parser import (
    LegacyResultError, LegacyResultHtml, parse_result_html, split_legacy_path,
)
from etl_framework.reconciliation.column_names import column_key

INVENTORY_COLUMNS = (
    "report_name", "report_type", "key_columns", "exclude_columns", "ignore_timestamp_columns",
)
INVENTORY_REQUIRED = ("report_name", "key_columns")
INVENTORY_ALIASES = {
    "report name": "report_name",
    "report type": "report_type",
    "primary keys": "key_columns",
    "columns ignored": "exclude_columns",
    "timestamp ignored": "ignore_timestamp_columns",
}

_NAME_SPLIT = re.compile(r"[,;\r\n\t]+")
_DATE_SUFFIX = re.compile(r"^(?P<stem>.+)_(?P<date>\d{8})(?P<ext>\.[A-Za-z0-9]+)$")
_PATTERN_CHARS = re.compile(r"[{}*?\[\]]")


@dataclass(frozen=True)
class ImportOptions:
    expected_root: str
    candidate_root: str
    expected_prefix: str | None = None
    candidate_prefix: str | None = None
    date_variable: str | None = None
    # Assumption A3: columns without an explicit matcher use same(3).
    default_matcher: dict | None = field(default_factory=lambda: {"type": "same", "digits": 3})
    read_as_text: bool = True


def split_names(cell: str) -> list[str]:
    names: list[str] = []
    for part in _NAME_SPLIT.split(cell or ""):
        name = " ".join(part.split()).strip(" .")
        if name and name not in names:
            names.append(name)
    return names


def derive_pattern(file_name: str) -> tuple[str, str, bool]:
    """Assumption A9: a business date appears as ``_YYYYMMDD`` before the extension."""
    if _PATTERN_CHARS.search(file_name):
        raise ValueError(f"file name '{file_name}' contains pattern characters ({{ }} * ? [ ])")
    match = _DATE_SUFFIX.match(file_name)
    if match:
        stem, ext = match.group("stem"), match.group("ext")
        return stem, f"{stem}_{{date:%Y%m%d}}{ext}", True
    return posixpath.splitext(file_name)[0], file_name, False


def map_directory(legacy_dir: str, prefix: str | None, root: str) -> str:
    base = root.rstrip("/\\") or root
    if not prefix:
        return base
    wanted = prefix.replace("\\", "/").rstrip("/")
    actual = legacy_dir.replace("\\", "/").rstrip("/")
    if actual == wanted:
        return base
    if not actual.startswith(wanted + "/"):
        raise ValueError(f"legacy folder '{legacy_dir}' is not under the prefix '{prefix}'")
    return f"{base}/{actual[len(wanted) + 1:]}"


def suggest_prefix(directories: list[str]) -> str:
    split = [d.replace("\\", "/").rstrip("/").split("/") for d in directories if d]
    if not split:
        return ""
    common: list[str] = []
    for parts in zip(*split):
        if len(set(parts)) != 1:
            break
        common.append(parts[0])
    return "/".join(common)


def build_job(result: LegacyResultHtml, options: ImportOptions) -> JobDefinition:
    expected_dir, expected_name = split_legacy_path(result.expected_path)
    candidate_dir, candidate_name = split_legacy_path(result.candidate_path)
    stem, source_pattern, has_date = derive_pattern(expected_name)
    candidate_stem, target_pattern, candidate_has_date = derive_pattern(candidate_name)
    if (stem, has_date) != (candidate_stem, candidate_has_date):
        raise ValueError(
            f"expected file '{expected_name}' and candidate file '{candidate_name}' differ in name"
        )
    file_mapping: dict[str, Any] = {
        "strategy": "explicit",
        "match_on": ["date"] if has_date else [],
        "unmatched_policy": "fail",
        "source": {"kind": "local", "pattern": source_pattern,
                   "root": map_directory(expected_dir, options.expected_prefix, options.expected_root)},
        "target": {"kind": "local", "pattern": target_pattern,
                   "root": map_directory(candidate_dir, options.candidate_prefix, options.candidate_root)},
    }
    if has_date and options.date_variable:
        file_mapping["filters"] = {"date": "{{" + options.date_variable + ":%Y%m%d}}"}

    profile: dict[str, Any] = {
        "header_row": "auto",
        "read_as_text": options.read_as_text,
        "matchers": {name: m.to_profile_dict() for name, m in result.matchers.items()},
        "info_columns": result.info_columns,
    }
    if options.default_matcher:
        profile["default_matcher"] = dict(options.default_matcher)

    return JobDefinition(
        name=stem,
        description=f"Imported from legacy result '{result.external_reference}'",
        tags=["legacy-import", result.external_reference],
        job_type="reconciliation",
        key_columns=result.keys,
        params={
            "source_mode": "multi_file",
            "file_mapping": file_mapping,
            "comparison_profile": profile,
            "legacy_import": {
                "external_reference": result.external_reference,
                "script_reference": result.script_reference,
                "test_cycle": result.test_cycle,
                "legacy_status": result.status,
                "expected_path": result.expected_path,
                "candidate_path": result.candidate_path,
            },
        },
    )


# Inventory sheet -------------------------------------------------------------------------------

def read_inventory(filename: str, content: bytes) -> list[dict[str, str]]:
    return read_table(
        filename, content, allowed=INVENTORY_COLUMNS, required=INVENTORY_REQUIRED, aliases=INVENTORY_ALIASES,
    )


def _inventory_row(result: LegacyResultHtml, stem: str, inventory: list[dict[str, str]]):
    reference = result.external_reference.upper()
    untyped = []
    for row in inventory:
        name = row.get("report_name", "").strip().upper()
        kind = row.get("report_type", "").strip().upper()
        if kind and (f"{name}_{kind}" == reference or (name == stem.upper() and reference.endswith("_" + kind))):
            return row
        if not kind and name:
            untyped.append((name, row))
    # Report Type is an optional column: a row without it matches on its name --
    # the file stem or the whole reference first, else the longest name the
    # reference starts with ("TRADE" for TRADE_INTERNAL).
    for name, row in untyped:
        if name in (stem.upper(), reference):
            return row
    prefixed = [(name, row) for name, row in untyped if reference.startswith(name + "_")]
    return max(prefixed, key=lambda item: len(item[0]))[1] if prefixed else None


def cross_check(result: LegacyResultHtml, stem: str, inventory: list[dict[str, str]]) -> list[str]:
    row = _inventory_row(result, stem, inventory)
    if row is None:
        return ["no inventory row matches this report"]
    messages: list[str] = []
    wanted_keys = {column_key(k) for k in result.keys}
    sheet_keys = {column_key(k) for k in split_names(row.get("key_columns", ""))}
    if wanted_keys != sheet_keys:
        messages.append(
            f"inventory keys {split_names(row.get('key_columns', ''))} differ from the result's keys {result.keys}"
        )
    info = {column_key(c): c for c in result.info_columns}
    sheet_ignored = {column_key(c): c for c in split_names(row.get("exclude_columns", ""))}
    for key, name in sheet_ignored.items():
        if key not in info:
            messages.append(f"inventory lists ignored column '{name}' that is not marked INFO in the result")
    for key, name in info.items():
        if key not in sheet_ignored:
            messages.append(f"result marks '{name}' as INFO but the inventory does not list it as ignored")
    for name in split_names(row.get("ignore_timestamp_columns", "")):
        key = column_key(name)
        matcher = next((m for n, m in result.matchers.items() if column_key(n) == key), None)
        if key not in info and (matcher is None or matcher.kind != "substring"):
            messages.append(f"inventory timestamp column '{name}' has no substring matcher in the result")
    return messages


# Commit validation ------------------------------------------------------------------------------

def validate_commit_jobs(jobs: list[JobDefinition]) -> list[str]:
    errors: list[str] = []
    names = [job.name for job in jobs]
    duplicates = sorted({n for n in names if names.count(n) > 1})
    if duplicates:
        errors.append(f"Duplicate job names: {', '.join(duplicates)}")
    for job in jobs:
        mapping = job.params.get("file_mapping") or {}
        if job.job_type != "reconciliation" or job.params.get("source_mode") != "multi_file":
            errors.append(f"{job.name}: only multi-file reconciliation jobs can be imported")
        elif not job.params.get("legacy_import"):
            errors.append(f"{job.name}: not created by the legacy import")
        elif any((mapping.get(side) or {}).get("kind") != "local" for side in ("source", "target")):
            errors.append(f"{job.name}: the legacy import only creates jobs with local folders")
    return errors


# Preview ----------------------------------------------------------------------------------------

Probe = Callable[[str, str, "str | None"], dict]


def preview_import(
    files: list[tuple[str, str]],
    options: ImportOptions,
    existing_job_names: set[str],
    *,
    probe: Probe,
    pinned_date: str | None,
    inventory: list[dict[str, str]] | None = None,
) -> dict:
    rows: list[dict[str, Any]] = []
    parsed: dict[int, LegacyResultHtml] = {}
    expected_dirs: list[str] = []
    candidate_dirs: list[str] = []

    for index, (filename, html) in enumerate(files):
        row: dict[str, Any] = {
            "row_number": index + 1, "filename": filename, "job_name": "", "external_reference": "",
            "status": "valid", "will_update": False, "errors": [], "warnings": [], "drift": [],
            "files": None, "summary": None, "job": None,
        }
        rows.append(row)
        try:
            result = parse_result_html(html)
        except LegacyResultError as exc:
            row["errors"].append(str(exc))
            continue
        parsed[index] = result
        row["external_reference"] = result.external_reference
        expected_dirs.append(split_legacy_path(result.expected_path)[0])
        candidate_dirs.append(split_legacy_path(result.candidate_path)[0])
        try:
            job = build_job(result, options)
        except ValueError as exc:
            row["errors"].append(str(exc))
            continue
        row["job_name"] = job.name
        row["job"] = job.model_dump()
        row["summary"] = {
            "keys": result.keys, "info_columns": len(result.info_columns), "matchers": len(result.matchers),
        }

    _resolve_duplicates(rows)

    for index, row in enumerate(rows):
        if row["job"] is None or row["status"] != "valid" or row["errors"]:
            continue
        mapping = row["job"]["params"]["file_mapping"]
        has_date = bool(mapping["match_on"])
        use_pin = pinned_date if (has_date and "filters" in mapping) else None
        sides = {}
        for side in ("source", "target"):
            spec = mapping[side]
            outcome = probe(spec["root"], spec["pattern"], use_pin)
            sides[side] = {"root": spec["root"], "pattern": spec["pattern"],
                           "total": outcome.get("total", 0), "pinned": outcome.get("pinned")}
            if outcome.get("error"):
                row["errors"].append(f"{side} folder: {outcome['error']}")
            elif sides[side]["total"] == 0:
                row["errors"].append(f"no file matches '{spec['pattern']}' in {spec['root']}")
            elif use_pin and sides[side]["pinned"] == 0:
                row["warnings"].append(f"no {side} file for the pinned date {pinned_date}")
        row["files"] = sides
        row["will_update"] = row["job_name"] in existing_job_names
        if inventory is not None:
            row["drift"] = cross_check(parsed[index], row["job_name"], inventory)

    for row in rows:
        if row["errors"] and row["status"] == "valid":
            row["status"] = "invalid"

    summary: dict[str, Any] | None = None
    if inventory is not None:
        uncovered = []
        for inv in inventory:
            matched = any(
                _inventory_row(parsed[i], rows[i]["job_name"], [inv]) is not None
                for i in parsed if rows[i]["job"] is not None
            )
            if not matched:
                label = inv.get("report_name", "?") + (f" ({inv['report_type']})" if inv.get("report_type") else "")
                uncovered.append(label)
        summary = {"rows": len(inventory), "uncovered": uncovered}

    counts = Counter(row["status"] for row in rows)
    return {
        "rows": rows,
        "valid_count": counts["valid"],
        "invalid_count": counts["invalid"],
        "skipped_count": counts["skipped"],
        "pinned_date": pinned_date,
        "suggested": {
            "expected_prefix": suggest_prefix(expected_dirs),
            "candidate_prefix": suggest_prefix(candidate_dirs),
        },
        "inventory": summary,
    }


def _configuration(job: dict[str, Any]) -> tuple:
    """What a job compares; provenance (legacy paths, status, description, tags) is left out so
    results of the same report from different runs or dates collapse into one job."""
    params = job.get("params") or {}
    return (job.get("key_columns"), params.get("file_mapping"), params.get("comparison_profile"))


def _resolve_duplicates(rows: list[dict[str, Any]]) -> None:
    """Two result files for the same file stem: identical jobs collapse, different ones are errors."""
    seen: dict[str, dict[str, Any]] = {}
    for row in rows:
        name = row["job_name"]
        if not name or row["job"] is None:
            continue
        first = seen.get(name)
        if first is None:
            seen[name] = row
        elif _configuration(first["job"]) == _configuration(row["job"]):
            row["status"] = "skipped"
            row["warnings"].append(f"same configuration as row {first['row_number']}; skipped")
            row["job"] = None
        else:
            message = f"job name '{name}' is produced by different configurations (rows {first['row_number']} and {row['row_number']})"
            for bad in (first, row):
                if message not in bad["errors"]:
                    bad["errors"].append(message)
