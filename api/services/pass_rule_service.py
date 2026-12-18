"""Stored pass rules: which jobs use them, what a run applies, and the try-it check."""
from __future__ import annotations

import dataclasses
from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session

from api.schemas import JobDefinition
from api.services.variable_resolution import substitute_in_params
from etl_framework.reconciliation.models import ReconciliationResult
from etl_framework.reconciliation.pass_rules import (
    ALL_COLUMNS, PASS_RULE_JOB_TYPES, RULE_VIOLATION, ActiveRule, ActiveRules, PassRuleDefinition,
    unresolved_variables, use_pass_rules,
)
from etl_framework.reconciliation.rule_formula import formula_columns, parse_formula
from etl_framework.repository.repository import JobRepository, PassRuleRepository

_TRY_KEY = "__try_row__"
_TRY_VALUE = "value"


def jobs_using_rules(db: Session) -> dict[str, list[str]]:
    """Rule name -> names of the jobs it is attached to."""
    used: dict[str, list[str]] = {}
    for job in JobRepository(db).list():
        for name in (job.params or {}).get("pass_rules") or []:
            used.setdefault(str(name), []).append(job.name)
    return used


def unknown_rule_names(db: Session, names: list[str]) -> list[str]:
    repo = PassRuleRepository(db)
    return [name for name in names if repo.get_by_name(name) is None]


_FIELD_LABELS = {
    "pattern": "mask pattern", "expression": "formula", "max_length": "maximum length", "round_digits": "decimals",
    "tolerance_minutes": "tolerance in minutes", "tolerance_percent": "tolerance in percent",
    "percent": "threshold in percent", "date_format": "date format",
}


def validation_message(exc: ValidationError) -> str:
    """The first problem, in words that match the rule editor."""
    error = exc.errors()[0]
    kind, limits = str(error.get("type", "")), error.get("ctx") or {}
    path = [str(p) for p in error.get("loc", ())]
    field = path[-1] if path else ""
    label = _FIELD_LABELS.get(field, field.replace("_", " "))
    if kind == "value_error":  # our own validators already use plain words
        return str(error["msg"]).removeprefix("Value error, ")
    if kind == "string_too_short":
        return f"enter the {label}"
    if kind == "too_short":
        return "enter at least one pair" if field == "pairs" else f"enter at least {limits.get('min_length')} {label}"
    if kind == "greater_than_equal":
        return f"{label} must be {limits.get('ge'):g} or more"
    if kind == "less_than_equal":
        return f"{label} must be {limits.get('le'):g} or less"
    if kind.startswith("int_"):
        return f"{label} must be a whole number"
    message = str(error.get("msg", "invalid rule"))
    return f"{'.'.join(path)}: {message}" if path else message


def resolve_job_rules(db: Session, names: list[str], variables: dict[str, str]) -> ActiveRules:
    """The rules a job applies now. Raises when a rule is gone or cannot be
    used, so a job never runs with fewer rules than it says it has."""
    repo = PassRuleRepository(db)
    active: list[ActiveRule] = []
    disabled: list[str] = []
    for name in names:
        stored = repo.get_by_name(name)
        if stored is None:
            raise ValueError(f"Pass rule '{name}' is attached to this job but does not exist")
        if not stored.enabled:
            disabled.append(name)
            continue
        active.append(ActiveRule(name, resolve_definition(stored.definition, variables, name)))
    return ActiveRules(tuple(active), tuple(disabled))


def resolve_definition(definition: dict[str, Any], variables: dict[str, str], name: str) -> PassRuleDefinition:
    resolved = substitute_in_params(definition, variables)
    missing = unresolved_variables(resolved)
    if missing:
        raise ValueError(f"Pass rule '{name}' uses variable(s) without a value: {', '.join(sorted(set(missing)))}")
    try:
        return PassRuleDefinition.model_validate(resolved)
    except ValidationError as exc:
        raise ValueError(f"Pass rule '{name}' is not valid: {validation_message(exc)}") from exc


def with_pass_rules(db: Session, job: JobDefinition, variables: dict[str, str], case_fn):
    """Wrap a job's case so that its comparison applies the attached rules."""
    if not job.pass_rules:
        return case_fn

    def run():
        if job.job_type not in PASS_RULE_JOB_TYPES:
            raise ValueError(f"Pass rules do not apply to {job.job_type} jobs; detach them from this job")
        rules = resolve_job_rules(db, job.pass_rules, variables)
        with use_pass_rules(rules):
            result = case_fn()
        summary = getattr(result, "mismatch_summary", None) or {}
        if not isinstance(result, ReconciliationResult) or summary.get("pass_rules"):
            return result
        # No row comparison took the rules: all are off, or the job compares
        # something other than rows. The run must show that either way.
        report = rules.empty_summary()
        if rules:
            report["warnings"].append("The rules were not applied: this job did not compare rows")
        return dataclasses.replace(result, mismatch_summary={**summary, "pass_rules": report})

    return run


# ----------------------------------------------------------------------
# Try a rule on one pair of rows
# ----------------------------------------------------------------------

def rule_inputs(definition: PassRuleDefinition) -> list[dict[str, str]]:
    """The cells a person has to fill in to try the rule."""
    sides = {"missing_in_target": ("source",), "missing_in_source": ("target",)}.get(
        definition.scope, ("source", "target"),
    )
    columns = [c for c in definition.columns if c != ALL_COLUMNS]
    if not columns and definition.scope in ("value", "key"):
        columns = [_TRY_VALUE]
    found = [(side, column) for side in sides for column in columns]
    for formula in definition.formulas():
        for side, column in sorted(formula_columns(parse_formula(formula)), key=str):
            if column is not None:
                found += [(s, column) for s in sides]
    return [{"side": side, "column": column} for side, column in dict.fromkeys(found)]


def try_rule(definition: PassRuleDefinition, source: dict[str, str | None], target: dict[str, str | None]) -> dict:
    """Outcome for one row: ``pass``, ``fail`` or ``equal`` (nothing to decide)."""
    import pandas as pd

    from etl_framework.reconciliation.rule_backend import RuleBackend

    columns = list(dict.fromkeys([*source, *target])) or [_TRY_VALUE]
    rules = ActiveRules((ActiveRule("rule", definition),))
    if definition.scope == "key":
        keys = [c for c in columns if not definition.columns or ALL_COLUMNS in definition.columns or c in definition.columns]
        if not keys:
            raise ValueError("enter a value for the rule's key column")
    else:
        keys = [_TRY_KEY]

    def frame(row: dict[str, str | None], present: bool) -> pd.DataFrame:
        data = {_TRY_KEY: ["1"], **{c: [row.get(c)] for c in columns}}
        return pd.DataFrame(data, dtype=object).iloc[: 1 if present else 0]

    result = RuleBackend(keys, rules, null_safe_keys=True).compare_with_counts(
        frame(source, definition.scope != "missing_in_source"),
        frame(target, definition.scope != "missing_in_target"),
    )
    summary = result.mismatch_summary["pass_rules"]
    failures = [
        {"column": str(m.column_name), "source_value": m.source_value, "target_value": m.target_value,
         "reason": "The values are equal but break the rule" if m.mismatch_type == RULE_VIOLATION else "Still a difference"}
        for m in result.mismatches
    ]
    if definition.scope == "key":
        paired = result.matched_count == 1
        outcome, message = ("pass", "The rows are paired") if paired else ("fail", "The rows are not paired")
        failures = []
    elif failures:
        outcome, message = "fail", "The rule does not pass this row"
    elif summary["total_passed"]:
        outcome, message = "pass", "The rule passes this row"
    else:
        outcome, message = "equal", "The values are equal, so the rule has nothing to pass"
    return {"outcome": outcome, "message": message, "failures": failures, "warnings": summary["warnings"]}
