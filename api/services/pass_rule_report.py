"""What the pass rules did in a finished result, for downloads and CI output.

Runs without rules keep every field blank, so a 0 always means "rules ran and
passed nothing".
"""
from __future__ import annotations

from typing import Any

PASS_RULE_COLUMNS = ("passed_by_rules", "rule_violations", "pass_rules")


def pass_rule_info(result: Any) -> dict[str, Any] | None:
    summary = getattr(result, "mismatch_summary", None)
    info = summary.get("pass_rules") if isinstance(summary, dict) else None
    return info if isinstance(info, dict) else None


def rule_passed(rule: dict[str, Any]) -> int:
    return sum(int(rule.get(f) or 0) for f in ("passed_values", "passed_missing_in_target", "passed_missing_in_source"))


def pass_rule_cells(info: dict[str, Any] | None) -> dict[str, Any]:
    """The PASS_RULE_COLUMNS of one job. The text never starts with a rule name,
    so a name such as "=A1" cannot become a spreadsheet formula."""
    if info is None:
        return dict.fromkeys(PASS_RULE_COLUMNS, "")
    parts = [f"{rule_passed(rule)} by {rule.get('name')}" for rule in info.get("rules") or []]
    parts += [f"off: {name}" for name in info.get("disabled") or []]
    parts += [f"warning: {warning}" for warning in info.get("warnings") or []]
    return {
        "passed_by_rules": int(info.get("total_passed") or 0),
        "rule_violations": int(info.get("violations") or 0),
        "pass_rules": "; ".join(parts),
    }


def pass_rule_lines(result: Any) -> list[str]:
    info = pass_rule_info(result)
    if info is None:
        return []
    lines = [
        f"pass rule '{rule.get('name')}': {rule_passed(rule)} expected difference(s) passed"
        for rule in info.get("rules") or []
    ]
    if info.get("violations"):
        lines.append(f"pass rules: {int(info['violations'])} equal value(s) broke a rule")
    lines += [f"pass rule '{name}': turned off, not applied" for name in info.get("disabled") or []]
    lines += [f"pass rule warning: {warning}" for warning in info.get("warnings") or []]
    return lines
