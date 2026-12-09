"""Synthetic parity cases. `basis` says how much of the expectation is evidence:

Counts use the legacy meaning: `matched` = fully equal rows, `value_mismatches` = rows with at
least one differing value (see `legacy_classes` in the harness).

observed  the behaviour was seen in a real legacy sample (file layout, labels, pass/fail);
assumed   the behaviour follows the legacy tool's documented text or a reasonable reading
          and has NOT been confirmed by a real sample (see assumptions A1-A5 in the plan index).
"""
from __future__ import annotations

from dataclasses import dataclass, field

HEADER = "Book,Commodity,Trade Id,PV01,Clearing Date"
SAME3 = {"type": "same", "digits": 3}
PROFILE = {
    "header_row": "auto", "read_as_text": True, "default_matcher": SAME3,
    "matchers": {"Clearing Date": {"type": "substring", "start": 0, "end": 10}},
    "info_columns": ["Trade Id"],
}


@dataclass(frozen=True)
class Case:
    name: str
    basis: str                                   # "observed" | "assumed"
    expected: str
    candidate: str
    status: str                                  # "PASSED" | "FAILED"
    matched: int = 0
    missing_in_source: int = 0
    missing_in_target: int = 0
    value_mismatches: int = 0
    info_total: int = 0
    profile: dict = field(default_factory=lambda: PROFILE)
    key_columns: tuple[str, ...] = ("Book", "Commodity")


def _file(*rows: str, banner: bool = False) -> str:
    lines = ([",,,, > Data"] if banner else []) + [HEADER, *rows]
    return "\r\n".join(lines) + "\r\n"


CASES = [
    Case("identical_files", "observed",
         _file("A,X,1,10.5,01/12/2026 10:00:00 AM", "B,Y,2,5,"),
         _file("A,X,1,10.5,01/12/2026 10:00:00 AM", "B,Y,2,5,"),
         "PASSED", matched=2),
    Case("banner_line_before_header", "observed",
         _file("A,X,1,10.5,", banner=True), _file("A,X,1,10.5,", banner=True), "PASSED", matched=1),
    Case("header_only_expected_file", "observed",
         _file(), _file("A,X,1,10.5,"), "FAILED", missing_in_source=1),
    Case("single_side_candidate", "observed",
         _file("A,X,1,10.5,"), _file("A,X,1,10.5,", "B,Y,2,5,"), "FAILED", matched=1, missing_in_source=1),
    Case("info_column_difference_does_not_fail", "observed",
         _file("A,X,1,10.5,"), _file("A,X,999,10.5,"), "PASSED", matched=1, info_total=1),
    Case("single_side_expected", "assumed",
         _file("A,X,1,10.5,", "B,Y,2,5,"), _file("A,X,1,10.5,"), "FAILED", matched=1, missing_in_target=1),
    Case("value_difference", "assumed",
         _file("A,X,1,10.5,"), _file("A,X,1,11.5,"), "FAILED", value_mismatches=1),
    Case("same3_ignores_differences_below_the_third_decimal", "assumed",
         _file("A,X,1,10.1234,"), _file("A,X,1,10.1230,"), "PASSED", matched=1),
    Case("same3_rounding_boundary_is_a_difference", "assumed",
         _file("A,X,1,24.1449,"), _file("A,X,1,24.1444,"), "FAILED", value_mismatches=1),
    Case("same3_treats_4_and_4_000000_as_equal", "assumed",
         _file("A,X,1,4,"), _file("A,X,1,4.000000,"), "PASSED", matched=1),
    Case("equals_compares_text", "assumed",
         _file("A,X,1,4.000000,"), _file("A,X,1,4.0,"), "FAILED", value_mismatches=1,
         profile={**PROFILE, "matchers": {**PROFILE["matchers"], "PV01": {"type": "equals"}}}),
    Case("date_part_only_for_substring_matcher", "assumed",
         _file("A,X,1,10.5,01/12/2026 10:00:00 AM"), _file("A,X,1,10.5,01/12/2026 09:30:00 PM"), "PASSED", matched=1),
    Case("different_date_fails_the_substring_matcher", "assumed",
         _file("A,X,1,10.5,01/12/2026 10:00:00 AM"), _file("A,X,1,10.5,02/12/2026 10:00:00 AM"), "FAILED",
         value_mismatches=1),
]
