"""Pass rules: expected differences that count as pass while the rule is on.

This module holds a rule's definition, its validation and the SQL of its
checks. ``rule_backend`` runs them inside the comparison. See
docs/pass-rules.md for the user documentation.
"""
from __future__ import annotations

import contextlib
import contextvars
import functools
import re
from dataclasses import dataclass
from typing import Annotated, Any, Callable, Iterable, Iterator, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from etl_framework.reconciliation.column_names import column_key, find_column
from etl_framework.reconciliation.rule_formula import (
    DATE, NUMBER, RAW, TEXT, ColumnNotFound, Expr, FormulaCompiler, FormulaError, blank, formula_columns,
    numbers_equal, parse_formula, sql_literal, to_date, to_number, to_text,
    trimmed, type_category,
)

PASS_RULE_JOB_TYPES = ("reconciliation", "api_reconciliation", "compare")
ALL_COLUMNS = "*"
SAMPLES_PER_RULE = 5
RULE_VIOLATION = "rule_violation"
_PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)[^{}]*\}\}")


class _Check(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AlwaysCheck(_Check):
    """Any difference in the column passes."""
    type: Literal["always"]


class BothPresentCheck(_Check):
    """Both sides hold a value; for generated IDs."""
    type: Literal["both_present"]


class DateCheck(_Check):
    type: Literal["date"]
    mode: Literal["any_date", "same_day", "within", "offset"] = "any_date"
    hours: float = Field(default=0, ge=-876000, le=876000)
    tolerance_minutes: float = Field(default=0, ge=0, le=5256000)
    date_format: str | None = Field(default=None, max_length=50)

    @model_validator(mode="after")
    def _check_hours(self) -> "DateCheck":
        if self.mode == "within" and self.hours <= 0:
            raise ValueError("'within' needs a number of hours above 0")
        if self.date_format is not None and not self.date_format.strip():
            self.date_format = None
        if self.date_format and "%" not in self.date_format:
            raise ValueError("the date format uses % codes, for example %d/%m/%Y")
        return self


class MaskCheck(_Check):
    type: Literal["mask"]
    pattern: str = Field(min_length=1, max_length=500)
    same_length: bool = False


class ValuePair(_Check):
    source: str = Field(max_length=1000)
    target: str = Field(max_length=1000)


class ValueMapCheck(_Check):
    type: Literal["value_map"]
    pairs: list[ValuePair] = Field(min_length=1, max_length=500)


class TextOptions(_Check):
    trim: bool = False
    collapse_spaces: bool = False
    ignore_case: bool = False
    strip_leading_zeros: bool = False
    max_length: int | None = Field(default=None, ge=1, le=10000)


class SameTextCheck(TextOptions):
    type: Literal["same_text"]

    @model_validator(mode="after")
    def _needs_an_option(self) -> "SameTextCheck":
        if not (self.trim or self.collapse_spaces or self.ignore_case or self.strip_leading_zeros or self.max_length):
            raise ValueError("choose at least one text clean-up option")
        return self


class NumberCheck(_Check):
    type: Literal["number"]
    factor: float = Field(default=1, allow_inf_nan=False)
    tolerance: float = Field(default=0, ge=0, allow_inf_nan=False)
    tolerance_percent: float = Field(default=0, ge=0, le=100)
    round_digits: int | None = Field(default=None, ge=0, le=10)

    @model_validator(mode="after")
    def _needs_an_option(self) -> "NumberCheck":
        if self.factor == 0:
            raise ValueError("the factor cannot be 0")
        if self.factor == 1 and not self.tolerance and not self.tolerance_percent and self.round_digits is None:
            raise ValueError("set a factor, a tolerance or a number of decimals")
        return self


class PercentCheck(_Check):
    """Both sides are numbers, and target is at most ``percent`` % of source away from it."""
    type: Literal["percent"]
    percent: float = Field(default=0, le=100, allow_inf_nan=False)

    @model_validator(mode="after")
    def _needs_a_threshold(self) -> "PercentCheck":
        if self.percent <= 0:
            raise ValueError("enter a threshold above 0 percent")
        return self


class EquivalentValuesCheck(_Check):
    """Both sides are in the list; an empty entry stands for a blank value."""
    type: Literal["equivalent_values"]
    values: list[str] = Field(min_length=2, max_length=100)


class FormulaCheck(_Check):
    type: Literal["formula"]
    expression: str = Field(min_length=1)


RuleCheck = Annotated[
    Union[AlwaysCheck, BothPresentCheck, DateCheck, MaskCheck, ValueMapCheck, SameTextCheck, NumberCheck,
          PercentCheck, EquivalentValuesCheck, FormulaCheck],
    Field(discriminator="type"),
]


class PassRuleDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: Literal["value", "key", "missing_in_target", "missing_in_source"] = "value"
    columns: list[str] = Field(default_factory=list, max_length=500)
    check: RuleCheck | None = None
    condition: str = ""
    check_equal_values: bool = False

    @field_validator("columns")
    @classmethod
    def _clean_columns(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(name for name in (str(v).strip() for v in value) if name))

    @model_validator(mode="after")
    def _check_scope(self) -> "PassRuleDefinition":
        self.condition = self.condition.strip()
        if self.scope == "value":
            if not self.columns:
                raise ValueError("name at least one column, or * for every column")
            if self.check is None:
                raise ValueError("choose a check")
            if self.check.type == "always":
                if ALL_COLUMNS in self.columns:
                    raise ValueError("'always pass' needs named columns; * would pass every difference")
                if self.check_equal_values:
                    raise ValueError("'always pass' cannot also check equal values")
        elif self.scope == "key":
            if self.check is None or self.check.type != "same_text":
                raise ValueError("a key rule needs the 'same text' check: it cleans keys before rows are paired")
            if self.condition or self.check_equal_values:
                raise ValueError("a key rule has no condition and no equal-value check")
        else:
            if self.columns or self.check is not None or self.check_equal_values:
                raise ValueError("a missing-row rule has only a condition")
            if not self.condition:
                raise ValueError("a missing-row rule needs a condition, so lost rows are not hidden")
        self._check_formulas()
        return self

    def _check_formulas(self) -> None:
        if self.condition:
            tree = parse_formula(self.condition)
            used = formula_columns(tree)
            if self.scope != "value":
                side = "source" if self.scope == "missing_in_target" else "target"
                if any(name is None for _, name in used):
                    raise ValueError(f"name a column in the condition, for example {side}.created_date")
                if not any(s == side for s, _ in used):
                    raise ValueError(f"the condition must use a {side} column; the other side has no row")
        if self.check is not None and self.check.type == "formula" and not formula_columns(parse_formula(self.check.expression)):
            raise ValueError("the formula must use source or target")
        error = _dry_run(self)
        if error:
            raise ValueError(error)

    def formulas(self) -> list[str]:
        found = [self.condition] if self.condition else []
        if self.check is not None and self.check.type == "formula":
            found.append(self.check.expression)
        return found

    def describe(self) -> str:
        """One plain sentence for lists and reports."""
        text = _describe_check(self)
        return f"{text} when {self.condition}" if self.condition else text


def _describe_check(d: PassRuleDefinition) -> str:
    if d.scope == "missing_in_target":
        return "Row missing in target passes"
    if d.scope == "missing_in_source":
        return "Row missing in source passes"
    columns = "every column" if ALL_COLUMNS in d.columns else ", ".join(d.columns) or "all key columns"
    c = d.check
    if c.type == "same_text":
        parts = [label for on, label in (
            (c.trim, "trim"), (c.collapse_spaces, "collapse spaces"), (c.strip_leading_zeros, "strip leading zeros"),
            (c.ignore_case, "ignore case"), (c.max_length, f"first {c.max_length} characters"),
        ) if on]
        prefix = "Pair rows on cleaned keys" if d.scope == "key" else "Same text after clean-up"
        return f"{prefix} ({', '.join(parts)}): {columns}"
    if c.type == "date":
        label = {
            "any_date": "Any valid date on both sides", "same_day": "Same day, any time",
            "within": f"Dates within {c.hours:g} hours",
            "offset": f"Target is {c.hours:g} hours after source",
        }[c.mode]
        if c.mode == "offset" and c.tolerance_minutes:
            label += f" (within {c.tolerance_minutes:g} minutes)"
    elif c.type == "number":
        parts = [p for on, p in (
            (c.factor != 1, f"source x {c.factor:g}"), (c.round_digits is not None, f"{c.round_digits} decimals"),
            (c.tolerance, f"within {c.tolerance:g}"), (c.tolerance_percent, f"within {c.tolerance_percent:g}%"),
        ) if on]
        label = f"Same number ({', '.join(parts)})"
    elif c.type == "percent":
        label = f"Number within {c.percent:g}% of source"
    else:
        label = {
            "always": "Any difference passes", "both_present": "Both sides have a value",
            "mask": f"Target matches the mask {getattr(c, 'pattern', '')}",
            "value_map": "Mapped values", "equivalent_values": "Equivalent values",
            "formula": f"Formula {getattr(c, 'expression', '')}",
        }[c.type]
    return f"{label}: {columns}"


@dataclass(frozen=True)
class ActiveRule:
    name: str
    definition: PassRuleDefinition


@dataclass(frozen=True)
class ActiveRules:
    """The rules of one job, in attached order."""
    rules: tuple[ActiveRule, ...] = ()
    disabled: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.rules)

    @property
    def needs_every_row(self) -> bool:
        """Pushdown skips rows that agree, which these rules must still see."""
        return any(r.definition.scope == "key" or r.definition.check_equal_values for r in self.rules)

    def uses_column(self, column: object) -> bool:
        key = column_key(column)
        for rule in self.rules:
            d = rule.definition
            if ALL_COLUMNS in d.columns or any(column_key(c) == key for c in d.columns):
                return True
            for formula in d.formulas():
                if any(name is not None and column_key(name) == key for _, name in formula_columns(parse_formula(formula))):
                    return True
        return False

    def empty_summary(self) -> dict[str, Any]:
        return {
            "total_passed": 0,
            "violations": 0,
            "rules": [rule_summary(r) for r in self.rules],
            "disabled": list(self.disabled),
            "warnings": [],
        }


def rule_summary(rule: ActiveRule) -> dict[str, Any]:
    return {
        "name": rule.name,
        "description": rule.definition.describe(),
        "definition": rule.definition.model_dump(mode="json", exclude_none=True),
        "passed_values": 0,
        "passed_missing_in_target": 0,
        "passed_missing_in_source": 0,
        "by_column": {},
        "samples": [],
    }


def unresolved_variables(definition: Any) -> list[str]:
    """Names of ``{{variable}}`` placeholders left in a substituted definition."""
    if isinstance(definition, str):
        return _PLACEHOLDER_RE.findall(definition)
    if isinstance(definition, dict):
        definition = list(definition.values())
    if isinstance(definition, list):
        return [name for item in definition for name in unresolved_variables(item)]
    return []


def merge_summaries(summaries: Iterable[dict[str, Any] | None]) -> dict[str, Any] | None:
    """Add up the pass-rule summaries of a job's file pairs."""
    merged: dict[str, Any] | None = None
    by_name: dict[str, dict[str, Any]] = {}
    for summary in summaries:
        if not isinstance(summary, dict):
            continue
        if merged is None:
            merged = {"total_passed": 0, "violations": 0, "rules": [], "disabled": list(summary.get("disabled") or []),
                      "warnings": []}
        merged["total_passed"] += int(summary.get("total_passed") or 0)
        merged["violations"] += int(summary.get("violations") or 0)
        for warning in summary.get("warnings") or []:
            if warning not in merged["warnings"]:
                merged["warnings"].append(warning)
        for rule in summary.get("rules") or []:
            into = by_name.get(rule["name"])
            if into is None:
                into = {**rule, "by_column": dict(rule.get("by_column") or {}), "samples": list(rule.get("samples") or [])}
                by_name[rule["name"]] = into
                merged["rules"].append(into)
                continue
            for field in ("passed_values", "passed_missing_in_target", "passed_missing_in_source"):
                into[field] += int(rule.get(field) or 0)
            for column, count in (rule.get("by_column") or {}).items():
                into["by_column"][column] = into["by_column"].get(column, 0) + int(count)
            room = SAMPLES_PER_RULE - len(into["samples"])
            into["samples"].extend((rule.get("samples") or [])[:max(0, room)])
    return merged


def rules_from_summary(summary: dict[str, Any] | None) -> ActiveRules:
    """The rules a finished run used, for rebuilding its differences."""
    stored = ((summary or {}).get("pass_rules") or {}).get("rules") or []
    return ActiveRules(tuple(
        ActiveRule(r["name"], PassRuleDefinition.model_validate(r["definition"])) for r in stored
    ))


# ----------------------------------------------------------------------
# The active rules of the job running in this context
# ----------------------------------------------------------------------

_active: contextvars.ContextVar[ActiveRules] = contextvars.ContextVar("atom_pass_rules", default=ActiveRules())


def current_pass_rules() -> ActiveRules:
    return _active.get()


@contextlib.contextmanager
def use_pass_rules(rules: ActiveRules) -> Iterator[None]:
    """Every ReconciliationEngine built inside the block applies ``rules``."""
    token = _active.set(rules)
    try:
        yield
    finally:
        _active.reset(token)


# ----------------------------------------------------------------------
# SQL of a check
# ----------------------------------------------------------------------

Resolver = Callable[[str, Union[str, None]], Expr]


def clean_text(value: str, options: TextOptions) -> str:
    if options.collapse_spaces:
        value = f"REGEXP_REPLACE({value}, '\\s+', ' ', 'g')"
    if options.trim:
        value = f"TRIM({value})"
    if options.strip_leading_zeros:
        value = f"REGEXP_REPLACE({value}, '^0+([0-9A-Za-z])', '\\1')"
    if options.ignore_case:
        value = f"LOWER({value})"
    if options.max_length:
        value = f"LEFT({value}, {int(options.max_length)})"
        if options.trim:  # the cut can land just after a space
            value = f"RTRIM({value})"
    return value


def check_sql(definition: PassRuleDefinition, resolve: Resolver) -> str:
    """Boolean SQL, never NULL: does the rule pass this cell? Raises
    ColumnNotFound when the rule names a column the comparison lacks."""
    sql = f"COALESCE({_check_body(definition.check, resolve)}, FALSE)"
    if definition.condition:
        # CASE, unlike AND, skips the check for rows outside the condition.
        sql = f"(CASE WHEN {condition_sql(definition, resolve)} THEN {sql} ELSE FALSE END)"
    return sql


def condition_sql(definition: PassRuleDefinition, resolve: Resolver) -> str:
    if not definition.condition:
        return "TRUE"
    return FormulaCompiler(resolve).condition(parse_formula(definition.condition))


def _check_body(check: Any, resolve: Resolver) -> str:
    if check.type == "always":
        return "TRUE"
    if check.type == "formula":
        return FormulaCompiler(resolve).condition(parse_formula(check.expression))
    source, target = resolve("source", None), resolve("target", None)
    if check.type == "both_present":
        return f"(NOT {blank(source)} AND NOT {blank(target)})"
    if check.type == "date":
        return _date_sql(check, to_date(source, check.date_format), to_date(target, check.date_format))
    if check.type == "mask":
        sql = f"REGEXP_FULL_MATCH({to_text(target)}, {sql_literal(check.pattern)})"
        if check.same_length:
            sql += f" AND LENGTH({to_text(target)}) = LENGTH({to_text(source)})"
        return f"({sql})"
    if check.type == "value_map":
        s, t = trimmed(source), trimmed(target)

        def holds(value: str, listed: str) -> str:
            listed = listed.strip()
            return f"{value} = {sql_literal(listed)}" if listed else f"COALESCE({value}, '') = ''"
        return "(" + " OR ".join(f"({holds(s, p.source)} AND {holds(t, p.target)})" for p in check.pairs) + ")"
    if check.type == "same_text":
        return f"({clean_text(to_text(source), check)} = {clean_text(to_text(target), check)})"
    if check.type == "number":
        s, t = f"({to_number(source)} * CAST({check.factor!r} AS DOUBLE))", to_number(target)
        options = []
        if check.round_digits is not None:
            options.append(numbers_equal(f"ROUND({s}, {check.round_digits})", f"ROUND({t}, {check.round_digits})"))
        if check.tolerance or check.tolerance_percent or not options:
            allowed = f"GREATEST({check.tolerance!r}, ABS({s}) * {check.tolerance_percent / 100!r})"
            options.append(f"(ABS({t} - {s}) <= {allowed} + 1e-9 * GREATEST(1, ABS({s})))")
        return "(" + " OR ".join(options) + ")"
    if check.type == "percent":
        s, t = to_number(source), to_number(target)
        # The last term covers floating-point noise, so exactly N % passes.
        return f"(ABS({t} - {s}) <= ABS({s}) * {check.percent / 100!r} + 1e-9 * ABS({s}))"
    if check.type == "equivalent_values":
        listed = [v.strip() for v in check.values]
        blank_too = "TRUE" if "" in listed else "FALSE"

        def is_listed(expr: Expr) -> str:
            is_number = expr.type == RAW and type_category(expr.db_type) == NUMBER
            # A number never equals a word, so N/A needs no number turned into text.
            texts = ", ".join(sql_literal(v) for v in listed if not is_number or _reads_as_number(v))
            if not texts:
                return f"({expr.sql} IS NULL AND {blank_too})"
            return f"COALESCE({trimmed(expr)} IN ({texts}), {blank_too})"
        return f"(CASE WHEN {is_listed(source)} THEN {is_listed(target)} ELSE FALSE END)"
    raise FormulaError(f"unknown check '{check.type}'")


def _reads_as_number(text: str) -> bool:
    try:
        float(text)
    except ValueError:
        return False
    return True


def _date_sql(check: DateCheck, source: str, target: str) -> str:
    if check.mode == "any_date":
        return f"({source} IS NOT NULL AND {target} IS NOT NULL)"
    if check.mode == "same_day":
        return f"(CAST({source} AS DATE) = CAST({target} AS DATE))"
    seconds = f"DATE_DIFF('second', {source}, {target})"
    if check.mode == "within":
        return f"(ABS({seconds}) <= {check.hours * 3600!r})"
    return f"(ABS({seconds} - {check.hours * 3600!r}) <= {check.tolerance_minutes * 60!r})"


def make_resolver(
    columns: dict[str, dict[object, Expr]], own: object | None, *, rule_name: str,
) -> Resolver:
    """``columns[side]`` maps a column name to its expression; ``own`` is the
    column the rule is being applied to."""
    def resolve(side: str, name: str | None) -> Expr:
        available = columns[side]
        if name is None:
            if own is None:
                raise FormulaError("this formula needs a column name, for example source.amount")
            return available[own]
        found = name if name in available else find_column(available, name)
        if found is None:
            raise ColumnNotFound(f"Rule '{rule_name}' was not applied: column '{name}' is not in both sides")
        return available[found]
    return resolve


def _dry_run(definition: PassRuleDefinition) -> str | None:
    """Run the rule's SQL on one empty row so that a bad pattern, format or
    type shows when the rule is saved and not in the middle of a run."""
    raw = Expr("CAST(NULL AS VARCHAR)", RAW, "VARCHAR")

    def resolve(side: str, name: str | None) -> Expr:
        if name is None and definition.scope != "value":
            raise FormulaError("name a column, for example source.amount")
        return raw

    try:
        if definition.scope == "key":
            sql = clean_text("CAST(NULL AS VARCHAR)", definition.check)
        elif definition.scope == "value":
            sql = check_sql(definition, resolve)
        else:
            sql = condition_sql(definition, resolve)
    except FormulaError as exc:
        return str(exc)
    return _sql_error(sql, getattr(definition.check, "pattern", None), getattr(definition.check, "date_format", None))


@functools.lru_cache(maxsize=2048)
def _sql_error(sql: str, pattern: str | None, date_format: str | None) -> str | None:
    """Cached: every run of every job validates its rules again."""
    import duckdb

    con = duckdb.connect()
    try:
        con.execute(f"SELECT {sql}").fetchone()
        # A pattern is only compiled when there is text to match.
        if pattern:
            con.execute("SELECT REGEXP_FULL_MATCH('x', ?)", [pattern]).fetchone()
        if date_format:
            con.execute(f"SELECT TRY_STRPTIME('x', {sql_literal(date_format)})").fetchone()
    except duckdb.Error as exc:
        return f"the rule could not be evaluated: {str(exc).splitlines()[0]}"
    finally:
        con.close()
    return None


__all__ = [
    "ALL_COLUMNS", "DATE", "NUMBER", "PASS_RULE_JOB_TYPES", "RULE_VIOLATION", "SAMPLES_PER_RULE", "TEXT",
    "ActiveRule", "ActiveRules", "PassRuleDefinition", "check_sql", "clean_text", "condition_sql",
    "current_pass_rules", "make_resolver", "merge_summaries", "rule_summary", "rules_from_summary",
    "unresolved_variables", "use_pass_rules",
]
