"""Parsers for result files written by a legacy report-comparison tool.

Only the structural labels of those files are used (table headings, field roles). The
tool's own name never appears here, so the parsers work on any file with this layout.
"""
from __future__ import annotations

import csv
import io
import re
from collections import Counter
from dataclasses import dataclass

from bs4 import BeautifulSoup


class LegacyResultError(ValueError):
    """A legacy result file could not be understood."""


@dataclass(frozen=True)
class LegacyMatcher:
    kind: str  # "equals" | "same" | "substring"
    digits: int | None = None
    start: int | None = None
    end: int | None = None

    def to_profile_dict(self) -> dict:
        if self.kind == "equals":
            return {"type": "equals"}
        if self.kind == "same":
            return {"type": "same", "digits": self.digits if self.digits is not None else 3}
        return {"type": "substring", "start": self.start, "end": self.end}


@dataclass(frozen=True)
class LegacyField:
    role: str  # "KEY" | "INFO" | "MATCHING"
    name: str
    matcher: LegacyMatcher | None


@dataclass(frozen=True)
class LegacyResultHtml:
    external_reference: str
    status: str
    script_reference: str
    test_cycle: str
    expected_path: str
    candidate_path: str
    fields: tuple[LegacyField, ...]

    @property
    def keys(self) -> list[str]:
        return [f.name for f in self.fields if f.role == "KEY"]

    @property
    def info_columns(self) -> list[str]:
        return [f.name for f in self.fields if f.role == "INFO"]

    @property
    def matchers(self) -> dict[str, LegacyMatcher]:
        return {f.name: f.matcher for f in self.fields if f.role == "MATCHING" and f.matcher is not None}


_ROLES = {"KEY", "INFO", "MATCHING"}
_CONFIG_HEADER = ["type", "field name", "matcher", "parameter"]
_SAME_RE = re.compile(r"^same\s*\(\s*(\d+)\s*\)$", re.IGNORECASE)
_SUBSTRING_PARAM_RE = re.compile(r"^\s*(\d+)\s*,\s*(\d+)\s*$")


def _parse_matcher(name: str, parameter: str, field: str) -> LegacyMatcher:
    cleaned = name.strip()
    lowered = cleaned.lower()
    if lowered == "equals":
        return LegacyMatcher("equals")
    same = _SAME_RE.match(cleaned)
    if same:
        return LegacyMatcher("same", digits=int(same.group(1)))
    if lowered == "same":
        return LegacyMatcher("same", digits=3)  # the tool's own help text: default is 3 digits
    if lowered == "substring":
        match = _SUBSTRING_PARAM_RE.match(parameter or "")
        if not match:
            raise LegacyResultError(
                f"substring matcher for field '{field}' needs a 'start,end' parameter, got {parameter!r}"
            )
        start, end = int(match.group(1)), int(match.group(2))
        if end <= start:
            raise LegacyResultError(
                f"substring matcher for field '{field}': end must be greater than start ({parameter})"
            )
        return LegacyMatcher("substring", start=start, end=end)
    raise LegacyResultError(f"unsupported matcher '{name}' for field '{field}'")


def _text(node) -> str:
    return node.get_text(" ", strip=True)


def parse_result_html(html: str) -> LegacyResultHtml:
    soup = BeautifulSoup(html, "html.parser")

    heading = soup.find("h1")
    heading_text = _text(heading) if heading else ""
    status_match = re.search(r"with Result:\s*([A-Za-z_]+)", heading_text)
    ref_from_heading = re.search(r":\s*([A-Za-z0-9_\-]+)\s+with Result:", heading_text)

    inputs: dict[str, str] = {}
    for row in soup.find_all("tr"):
        cells = row.find_all(["th", "td"])
        if len(cells) == 2 and cells[0].name == "th" and cells[1].name == "td":
            inputs[_text(cells[0]).rstrip(":").strip()] = _text(cells[1])

    ref_node = soup.find(string=re.compile(r"^\s*External Reference:\s*\S"))
    if ref_node:
        external_reference = str(ref_node).split(":", 1)[1].strip()
    elif ref_from_heading:
        external_reference = ref_from_heading.group(1)
    else:
        raise LegacyResultError("could not find the external reference in the result file")

    expected = inputs.get("Expected (Benchmark) File")
    candidate = inputs.get("Candidate File")
    if not expected or not candidate:
        raise LegacyResultError("result file does not list both the expected and the candidate file")

    config_table = None
    for table in soup.find_all("table"):
        first_row = table.find("tr")
        if first_row is None:
            continue
        headings = [_text(th).lower() for th in first_row.find_all("th")]
        if headings == _CONFIG_HEADER:
            config_table = table
            break
    if config_table is None:
        raise LegacyResultError("could not find the effective configuration table in the result file")

    fields: list[LegacyField] = []
    for row in config_table.find_all("tr")[1:]:
        cells = [_text(td) for td in row.find_all("td")]
        if len(cells) != 4 or cells[0].upper() not in _ROLES:
            continue
        role, name, matcher_name, parameter = cells[0].upper(), cells[1], cells[2], cells[3]
        matcher = _parse_matcher(matcher_name, parameter, name) if role == "MATCHING" else None
        fields.append(LegacyField(role=role, name=name, matcher=matcher))

    if not any(f.role == "KEY" for f in fields):
        raise LegacyResultError(f"configuration '{external_reference}' has no KEY fields")

    return LegacyResultHtml(
        external_reference=external_reference,
        status=status_match.group(1).upper() if status_match else "",
        script_reference=inputs.get("Test Script External Reference", ""),
        test_cycle=inputs.get("Test Cycle", ""),
        expected_path=expected,
        candidate_path=candidate,
        fields=tuple(fields),
    )


def split_legacy_path(path: str) -> tuple[str, str]:
    normalised = path.strip().replace("\\", "/")
    directory, _, name = normalised.rpartition("/")
    return directory, name


# Result CSV ------------------------------------------------------------------------

# Observed: "match", "Single Side Candidate". ASSUMED (assumption A4): "Single Side Expected".
# Any other label is treated as a value difference (assumption A5).
OUTCOME_CLASS = {
    "match": "matched",
    "single side candidate": "missing_in_source",
    "single side expected": "missing_in_target",
}


def classify_label(label: str) -> str:
    return OUTCOME_CLASS.get(label.strip().lower(), "value_diff")


@dataclass(frozen=True)
class LegacyOutcome:
    total: int
    by_label: dict[str, int]

    @property
    def by_class(self) -> dict[str, int]:
        counts: Counter[str] = Counter()
        for label, count in self.by_label.items():
            counts[classify_label(label)] += count
        return dict(counts)


def parse_result_csv(text: str) -> LegacyOutcome:
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    if not reader.fieldnames or "Matching Result" not in reader.fieldnames:
        raise LegacyResultError("result CSV has no 'Matching Result' column")
    counts = Counter((row.get("Matching Result") or "").strip() for row in reader)
    return LegacyOutcome(total=sum(counts.values()), by_label=dict(counts))
