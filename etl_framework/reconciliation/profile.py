"""Comparison profile: how a multi-file job reads files and compares columns."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from etl_framework.reconciliation.column_names import column_key
from etl_framework.reconciliation.tabular_read import ReadOptions

MATCHER_TYPES = ("equals", "same", "substring")
_PROFILE_KEYS = {"header_row", "read_as_text", "default_matcher", "matchers", "info_columns"}


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True)
class Matcher:
    type: str
    digits: int = 3
    start: int = 0
    end: int = 0

    @classmethod
    def from_dict(cls, raw: Any, where: str) -> "Matcher":
        if not isinstance(raw, dict):
            raise ValueError(f"{where}: matcher must be an object")
        kind = raw.get("type")
        if kind not in MATCHER_TYPES:
            raise ValueError(f"{where}: matcher type must be one of {', '.join(MATCHER_TYPES)} (got {kind!r})")
        allowed = {"equals": {"type"}, "same": {"type", "digits"}, "substring": {"type", "start", "end"}}[kind]
        extra = sorted(set(raw) - allowed)
        if extra:
            raise ValueError(f"{where}: unexpected field(s) for matcher '{kind}': {', '.join(extra)}")
        if kind == "same":
            digits = raw.get("digits", 3)
            if not _is_int(digits) or not 0 <= digits <= 10:
                raise ValueError(f"{where}: digits must be a whole number from 0 to 10")
            return cls("same", digits=digits)
        if kind == "substring":
            start, end = raw.get("start", 0), raw.get("end")
            if not _is_int(start) or start < 0:
                raise ValueError(f"{where}: start must be a whole number >= 0")
            if not _is_int(end) or end <= start:
                raise ValueError(f"{where}: end must be a whole number greater than start")
            return cls("substring", start=start, end=end)
        return cls("equals")

    def to_dict(self) -> dict:
        if self.type == "same":
            return {"type": "same", "digits": self.digits}
        if self.type == "substring":
            return {"type": "substring", "start": self.start, "end": self.end}
        return {"type": "equals"}

    def label(self) -> str:
        if self.type == "same":
            return f"same({self.digits})"
        if self.type == "substring":
            return f"substring({self.start},{self.end})"
        return "equals"


@dataclass(frozen=True)
class ComparisonProfile:
    header_row: int | str | None
    read_as_text: bool
    default_matcher: Matcher | None
    matchers: dict[str, Matcher]
    info_columns: tuple[str, ...]

    @classmethod
    def from_params(cls, params: dict | None) -> "ComparisonProfile | None":
        raw = (params or {}).get("comparison_profile")
        if raw is None:
            return None
        if not isinstance(raw, dict):
            raise ValueError("params.comparison_profile must be an object")
        unknown = sorted(set(raw) - _PROFILE_KEYS)
        if unknown:
            raise ValueError(f"comparison_profile has unknown field(s): {', '.join(unknown)}")

        header_row = raw.get("header_row", "auto")
        if header_row is not None and header_row != "auto" and (not _is_int(header_row) or header_row < 0):
            raise ValueError("comparison_profile.header_row must be \"auto\", null, or a whole number >= 0")

        read_as_text = raw.get("read_as_text", False)
        if not isinstance(read_as_text, bool):
            raise ValueError("comparison_profile.read_as_text must be true or false")

        default_raw = raw.get("default_matcher")
        default_matcher = Matcher.from_dict(default_raw, "comparison_profile.default_matcher") if default_raw else None

        matchers: dict[str, Matcher] = {}
        seen: set[str] = set()
        raw_matchers = raw.get("matchers") or {}
        if not isinstance(raw_matchers, dict):
            raise ValueError("comparison_profile.matchers must be an object of column name -> matcher")
        for name, matcher_raw in raw_matchers.items():
            if not isinstance(name, str) or not name.strip():
                raise ValueError("comparison_profile.matchers keys must be column names")
            key = column_key(name)
            if key in seen:
                raise ValueError(f"comparison_profile.matchers lists column '{name}' more than once")
            seen.add(key)
            matchers[name.strip()] = Matcher.from_dict(matcher_raw, f"comparison_profile.matchers['{name}']")

        info: list[str] = []
        info_keys: set[str] = set()
        raw_info = raw.get("info_columns") or []
        if not isinstance(raw_info, list):
            raise ValueError("comparison_profile.info_columns must be a list of column names")
        for item in raw_info:
            name = str(item).strip()
            key = column_key(name)
            if not name or key in info_keys:
                continue
            if key in seen:
                raise ValueError(f"INFO column '{name}' must not also have a matcher")
            info_keys.add(key)
            info.append(name)

        return cls(
            header_row=header_row,
            read_as_text=read_as_text,
            default_matcher=default_matcher,
            matchers=matchers,
            info_columns=tuple(info),
        )

    def read_options(self) -> ReadOptions:
        return ReadOptions(header_row=self.header_row, as_text=self.read_as_text)
