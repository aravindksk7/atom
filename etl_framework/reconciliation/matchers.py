"""Apply a comparison profile (matchers and INFO columns) to a pair of frames.

Semantics follow the legacy comparison tool as far as it was observed; the rest are
assumptions A1-A3 in the plan index. Keep this file the single place that encodes them.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

import pandas as pd

from etl_framework.reconciliation.column_names import column_key, find_column
from etl_framework.reconciliation.profile import ComparisonProfile, Matcher

INFO_DIFF_LIMIT = 200
_NUMBER_RE = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and math.isnan(value):
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    if isinstance(value, float) and value.is_integer():
        # A blank cell makes pandas read a whole column as float; 5.0 there is
        # the 5 of an int column on the other side, and must read the same.
        return str(int(value))
    return str(value)


def _same(text: str, digits: int) -> str:
    """Assumption A1: numbers are compared rounded half-up to `digits` decimals; anything
    that is not a plain decimal number (dates, codes, 'NaN', 'inf') is compared as text."""
    candidate = text.strip()
    if not _NUMBER_RE.match(candidate):
        return text
    try:
        rounded = Decimal(candidate).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return text
    out = format(rounded, "f")
    if out.startswith("-") and not any(ch in "123456789" for ch in out):
        out = out[1:]  # "-0.000" and "0.000" are the same number
    return out


def transform(series: pd.Series, matcher: Matcher) -> pd.Series:
    texts = series.map(_text)
    if matcher.type == "equals":  # assumption A2: exact text equality
        return texts
    if matcher.type == "same":
        def fn(value: str) -> str:
            return _same(value, matcher.digits)
    else:
        def fn(value: str) -> str:
            return value[matcher.start:matcher.end]
    mapping = {value: fn(value) for value in texts.unique()}
    return texts.map(mapping)


@dataclass
class ProfileOutcome:
    applied: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    info_differences: dict = field(default_factory=lambda: {
        "total": 0, "by_column": {}, "samples": [], "truncated": False,
    })

    def to_summary(self, profile: ComparisonProfile) -> dict:
        return {
            "read_as_text": profile.read_as_text,
            "applied": dict(self.applied),
            "warnings": list(self.warnings),
            "info_differences": self.info_differences,
        }


def _by_key(columns) -> dict[str, list[object]]:
    found: dict[str, list[object]] = {}
    for column in columns:
        found.setdefault(column_key(column), []).append(column)
    return found


def _info_differences(src, tgt, info_columns, key_columns, warnings) -> dict:
    result = {"total": 0, "by_column": {}, "samples": [], "truncated": False}
    pairs = []
    for name in info_columns:
        s_col, t_col = find_column(src.columns, name), find_column(tgt.columns, name)
        if s_col is None or t_col is None:
            warnings.append(f"INFO column '{name}' not found in both files")
            continue
        pairs.append((str(s_col), s_col, t_col))
    if not pairs:
        return result
    if not key_columns:
        warnings.append("INFO differences skipped: the job has no key columns to line rows up")
        return result
    s_keys = [find_column(src.columns, k) for k in key_columns]
    t_keys = [find_column(tgt.columns, k) for k in key_columns]
    if any(k is None for k in s_keys + t_keys):
        warnings.append("INFO differences skipped: a key column is missing from one of the files")
        return result
    if src.duplicated(subset=s_keys).any() or tgt.duplicated(subset=t_keys).any():
        warnings.append("INFO differences skipped: key values are not unique")
        return result

    key_alias = [f"k{i}" for i in range(len(key_columns))]
    val_alias = [f"v{i}" for i in range(len(pairs))]
    left = src[s_keys + [p[1] for p in pairs]].copy()
    right = tgt[t_keys + [p[2] for p in pairs]].copy()
    left.columns = key_alias + val_alias
    right.columns = key_alias + val_alias
    for frame in (left, right):
        for column in frame.columns:
            frame[column] = frame[column].map(_text)
    merged = left.merge(right, on=key_alias, how="inner", suffixes=("_s", "_t"))
    if merged.empty and not left.empty and not right.empty:
        warnings.append(
            "INFO differences: no rows matched on the key columns (check the key values, or read as text)"
        )

    for i, (label, _, _) in enumerate(pairs):
        differing = merged[merged[f"v{i}_s"] != merged[f"v{i}_t"]]
        if differing.empty:
            continue
        result["by_column"][label] = int(len(differing))
        result["total"] += int(len(differing))
        for _, row in differing.iterrows():
            if len(result["samples"]) >= INFO_DIFF_LIMIT:
                result["truncated"] = True
                break
            result["samples"].append({
                "key": {key_columns[j]: row[key_alias[j]] for j in range(len(key_alias))},
                "column": label,
                "source": row[f"v{i}_s"],
                "target": row[f"v{i}_t"],
            })
    return result


def apply_profile(
    df_source: pd.DataFrame,
    df_target: pd.DataFrame,
    profile: ComparisonProfile,
    key_columns: list[str],
) -> tuple[pd.DataFrame, pd.DataFrame, ProfileOutcome]:
    outcome = ProfileOutcome()
    warnings = outcome.warnings
    src, tgt = df_source.copy(), df_target.copy()

    for label, frame in (("source", src), ("target", tgt)):
        if any(str(c).startswith("Unnamed:") for c in frame.columns):
            warnings.append(f"{label} file has unnamed columns: the header row may be wrong (see header_row)")

    key_keys = {column_key(k) for k in key_columns}
    info_keys = {column_key(c) for c in profile.info_columns}
    clash = sorted(profile.info_columns, key=str)
    clash = [c for c in clash if column_key(c) in key_keys]
    if clash:
        raise ValueError(f"INFO column(s) cannot also be key columns: {', '.join(clash)}")

    outcome.info_differences = _info_differences(src, tgt, profile.info_columns, list(key_columns), warnings)
    src = src.drop(columns=[c for c in src.columns if column_key(c) in info_keys])
    tgt = tgt.drop(columns=[c for c in tgt.columns if column_key(c) in info_keys])

    src_cols, tgt_cols = _by_key(src.columns), _by_key(tgt.columns)
    explicit = {column_key(name): matcher for name, matcher in profile.matchers.items()}
    for name in profile.matchers:
        key = column_key(name)
        if key in key_keys:
            warnings.append(f"matcher for key column '{name}' ignored: key columns are compared as read")
        elif key not in src_cols or key not in tgt_cols:
            warnings.append(f"matcher for column '{name}' ignored: column not found in both files")

    for key, s_group in src_cols.items():
        t_group = tgt_cols.get(key)
        if t_group is None or key in key_keys:
            continue
        matcher = explicit.get(key, profile.default_matcher)
        if matcher is None:
            continue
        if len(s_group) > 1 or len(t_group) > 1:
            names = ", ".join(sorted({str(c) for c in s_group + t_group}))
            warnings.append(
                f"columns {names} have the same name once case and punctuation are ignored; "
                f"the matcher {matcher.label()} is applied to all of them"
            )
        for s_col in s_group:
            src[s_col] = transform(src[s_col], matcher)
            outcome.applied[str(s_col)] = matcher.label()
        for t_col in t_group:
            tgt[t_col] = transform(tgt[t_col], matcher)
    return src, tgt, outcome
