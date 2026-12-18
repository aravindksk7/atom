"""The small formula language of pass rules, compiled to DuckDB SQL.

``target == left(trim(source), 20)`` is parsed with Python's ``ast``, checked
against an allow-list and turned into SQL. User text only ever reaches the SQL
as a quoted literal. Conversions use TRY_CAST, so a value that does not fit
gives NULL, which the caller treats as "not passed".
"""
from __future__ import annotations

import ast
import warnings
from dataclasses import dataclass, field
from typing import Callable

MAX_FORMULA_LENGTH = 2000
MAX_FORMULA_NODES = 300

TEXT, NUMBER, DATE, BOOL, RAW, NULL = "text", "number", "date", "bool", "raw", "null"

# Formats tried for text that is not already an ISO date. Day comes first in
# the ambiguous d/m/y forms; a rule can name its own format instead.
DATE_FORMATS = (
    "%d/%m/%Y", "%d/%m/%Y %H:%M", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %I:%M:%S %p",
    "%Y%m%d", "%Y%m%d%H%M%S", "%Y/%m/%d", "%Y/%m/%d %H:%M:%S",
    "%d-%b-%Y", "%d-%b-%Y %H:%M:%S", "%d-%b-%y", "%d.%m.%Y", "%d.%m.%Y %H:%M:%S",
)


class FormulaError(ValueError):
    """The formula is not valid; the message is shown to the user."""


class ColumnNotFound(LookupError):
    """The formula names a column this comparison does not have."""


@dataclass(frozen=True)
class Expr:
    sql: str
    type: str
    db_type: str = ""  # DuckDB type of a RAW expression
    # Gives a costly conversion a name, so several rules on one cell share it.
    share: Callable[[str], str] | None = field(default=None, compare=False, repr=False)


def _shared(expr: Expr, sql: str) -> str:
    return expr.share(sql) if expr.share else sql


def sql_literal(value: str) -> str:
    return "'" + value.replace("\x00", "").replace("'", "''") + "'"


def type_category(db_type: str) -> str:
    """``number``, ``date``, ``bool``, ``text`` or ``other`` for a DuckDB type."""
    upper = (db_type or "VARCHAR").upper()
    if upper.startswith(("TIMESTAMP", "DATE")):
        return DATE
    if upper.startswith(("DOUBLE", "FLOAT", "REAL", "DECIMAL", "TINYINT", "SMALLINT", "INTEGER",
                         "BIGINT", "HUGEINT", "UTINYINT", "USMALLINT", "UINTEGER", "UBIGINT", "UHUGEINT")):
        return NUMBER
    if upper.startswith("BOOL"):
        return BOOL
    if upper.startswith(("VARCHAR", "ENUM", "UUID")):
        return TEXT
    return "other"


def to_text(expr: Expr) -> str:
    if expr.type == TEXT:
        return expr.sql
    if expr.type == NULL:
        return "CAST(NULL AS VARCHAR)"
    is_number = expr.type == NUMBER or (expr.type == RAW and type_category(expr.db_type) == NUMBER)
    if is_number and "INT" in (expr.db_type or "").upper():
        return _shared(expr, f"CAST({expr.sql} AS VARCHAR)")
    if is_number:
        # An integer column with blanks arrives as DOUBLE; '5.0' would then
        # differ from the '5' on the other side.
        num = f"CAST({expr.sql} AS DOUBLE)"
        return _shared(expr, f"(CASE WHEN {num} = TRUNC({num}) AND ABS({num}) < 1e15 "
                             f"THEN CAST(TRY_CAST({expr.sql} AS BIGINT) AS VARCHAR) ELSE CAST({expr.sql} AS VARCHAR) END)")
    return f"CAST({expr.sql} AS VARCHAR)"


def trimmed(expr: Expr) -> str:
    return _shared(expr, f"TRIM({to_text(expr)})")


def to_number(expr: Expr) -> str:
    if expr.type == NUMBER:
        return expr.sql
    if expr.type == DATE:
        raise FormulaError("a date cannot be used as a number; use days_between() or hours_between()")
    if expr.type == NULL:
        return "CAST(NULL AS DOUBLE)"
    if expr.type == RAW and type_category(expr.db_type) == NUMBER:
        return _shared(expr, _finite(f"CAST({expr.sql} AS DOUBLE)"))
    text = trimmed(expr)
    grouped = "[-+]?[0-9]{1,3}(,[0-9]{3})+([.][0-9]+)?"  # 1,234.50
    # Only text with a comma can be grouped; the pattern is costly.
    plain = (f"CASE WHEN CONTAINS({text}, ',') THEN CASE WHEN REGEXP_FULL_MATCH({text}, '{grouped}') "
             f"THEN REPLACE({text}, ',', '') END ELSE {text} END")
    return _shared(expr, _finite(_if_starts_with("0123456789+-.", text, f"TRY_CAST({plain} AS DOUBLE)")))


def _if_starts_with(characters: str, text: str, conversion: str) -> str:
    """A conversion that fails is far slower than one that works, so text that
    cannot be converted is sorted out by its first character."""
    return f"(CASE WHEN CONTAINS('{characters}', LEFT({text}, 1)) THEN {conversion} END)"


def _finite(number: str) -> str:
    """NaN and infinity become NULL; NaN <= NaN is true in DuckDB."""
    return f"(CASE WHEN ISFINITE({number}) THEN {number} END)"


def to_date(expr: Expr, date_format: str | None = None) -> str:
    if expr.type == DATE:
        return expr.sql
    if expr.type == NULL:
        return "CAST(NULL AS TIMESTAMP)"
    if expr.type == RAW and type_category(expr.db_type) == DATE:
        return f"CAST({expr.sql} AS TIMESTAMP)"
    text = trimmed(expr)
    if date_format:
        return _shared(expr, f"TRY_STRPTIME({text}, {sql_literal(date_format)})")
    formats = ", ".join(sql_literal(f) for f in DATE_FORMATS)
    # Letters and signs: 'epoch', 'infinity' and years before 0 are timestamps.
    return _shared(expr, _if_starts_with(
        "0123456789+-eEiI", text, f"COALESCE(TRY_CAST({text} AS TIMESTAMP), TRY_STRPTIME({text}, [{formats}]))"))


def to_bool(expr: Expr) -> str:
    if expr.type == BOOL:
        return expr.sql
    raise FormulaError("expected a comparison that is true or false, for example: target == source")


def numbers_equal(left: str, right: str) -> str:
    """Equal apart from floating-point noise, so ``source * 1.2`` can match."""
    return f"(ABS({left} - {right}) <= 1e-9 * GREATEST(1, ABS({left}), ABS({right})))"


def blank(expr: Expr) -> str:
    if expr.type == RAW and type_category(expr.db_type) in (NUMBER, DATE, BOOL):
        return f"({expr.sql} IS NULL)"
    return f"({expr.sql} IS NULL OR TRIM({to_text(expr)}) = '')"


def _trunc_day(value: str) -> str:
    return f"CAST(DATE_TRUNC('day', {value}) AS TIMESTAMP)"


def _between(unit_seconds: int) -> Callable[..., str]:
    return lambda a, b: f"(DATE_DIFF('second', {a}, {b}) / {unit_seconds}.0)"


def _add(unit: str) -> Callable[..., str]:
    # TRY: a result outside the range of dates is NULL and does not end the run.
    return lambda d, n: f"TRY({d} + TRY_CAST(ROUND({n}) AS INTEGER) * INTERVAL 1 {unit})"


def _int(value: str) -> str:
    return f"CAST(GREATEST(-10000, LEAST(10000, TRUNC({value}))) AS BIGINT)"


# name: (argument types, how many may be left out, result type, SQL builder)
_FUNCTIONS: dict[str, tuple[tuple[str, ...], int, str, Callable[..., str]]] = {
    "trim": ((TEXT,), 0, TEXT, lambda s: f"TRIM({s})"),
    "upper": ((TEXT,), 0, TEXT, lambda s: f"UPPER({s})"),
    "lower": ((TEXT,), 0, TEXT, lambda s: f"LOWER({s})"),
    "left": ((TEXT, NUMBER), 0, TEXT, lambda s, n: f"LEFT({s}, {_int(n)})"),
    "right": ((TEXT, NUMBER), 0, TEXT, lambda s, n: f"RIGHT({s}, {_int(n)})"),
    "substring": ((TEXT, NUMBER, NUMBER), 0, TEXT,
                  lambda s, start, n: f"SUBSTRING({s}, {_int(start)}, {_int(n)})"),
    "replace": ((TEXT, TEXT, TEXT), 0, TEXT, lambda s, a, b: f"REPLACE({s}, {a}, {b})"),
    "length": ((TEXT,), 0, NUMBER, lambda s: f"CAST(LENGTH({s}) AS DOUBLE)"),
    "strip_zeros": ((TEXT,), 0, TEXT, lambda s: f"REGEXP_REPLACE({s}, '^0+([0-9A-Za-z])', '\\1')"),
    "digits": ((TEXT,), 0, TEXT, lambda s: f"REGEXP_REPLACE({s}, '[^0-9]', '', 'g')"),
    "contains": ((TEXT, TEXT), 0, BOOL, lambda s, a: f"CONTAINS({s}, {a})"),
    "starts_with": ((TEXT, TEXT), 0, BOOL, lambda s, a: f"STARTS_WITH({s}, {a})"),
    "ends_with": ((TEXT, TEXT), 0, BOOL, lambda s, a: f"ENDS_WITH({s}, {a})"),
    "number": ((NUMBER,), 0, NUMBER, lambda n: n),
    "round": ((NUMBER, NUMBER), 1, NUMBER, lambda n, d="0": f"ROUND({n}, CAST({_int(d)} AS INTEGER))"),
    "abs": ((NUMBER,), 0, NUMBER, lambda n: f"ABS({n})"),
    "floor": ((NUMBER,), 0, NUMBER, lambda n: f"FLOOR({n})"),
    "ceil": ((NUMBER,), 0, NUMBER, lambda n: f"CEIL({n})"),
    "date": ((DATE,), 0, DATE, _trunc_day),
    "datetime": ((DATE,), 0, DATE, lambda d: d),
    "add_days": ((DATE, NUMBER), 0, DATE, _add("DAY")),
    "add_hours": ((DATE, NUMBER), 0, DATE, _add("HOUR")),
    "days_between": ((DATE, DATE), 0, NUMBER, _between(86400)),
    "hours_between": ((DATE, DATE), 0, NUMBER, _between(3600)),
    "minutes_between": ((DATE, DATE), 0, NUMBER, _between(60)),
    "year": ((DATE,), 0, NUMBER, lambda d: f"CAST(YEAR({d}) AS DOUBLE)"),
    "month": ((DATE,), 0, NUMBER, lambda d: f"CAST(MONTH({d}) AS DOUBLE)"),
    "day": ((DATE,), 0, NUMBER, lambda d: f"CAST(DAY({d}) AS DOUBLE)"),
}
_SPECIAL_FUNCTIONS = ("is_blank", "coalesce", "concat", "matches")
FUNCTION_NAMES = tuple(sorted([*_FUNCTIONS, *_SPECIAL_FUNCTIONS]))
_CONVERT = {TEXT: to_text, NUMBER: to_number, DATE: to_date, BOOL: to_bool}
_COMPARE = {ast.Eq: "=", ast.NotEq: "<>", ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">="}
_ARITHMETIC = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*"}


def parse_formula(text: str) -> ast.expr:
    """Parse and allow-list check; raises FormulaError with a readable message."""
    text = (text or "").strip()
    if not text:
        raise FormulaError("the formula is empty")
    if len(text) > MAX_FORMULA_LENGTH:
        raise FormulaError(f"the formula is longer than {MAX_FORMULA_LENGTH} characters")
    # Line breaks are layout only; "(" ")" lets a formula span lines.
    wrapped = f"({text}\n)"
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # '\d' in a pattern is fine: strings are read raw
            tree = ast.parse(wrapped, mode="eval")
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        hint = ""
        if "=" in text and "==" not in text:
            hint = " Use == to compare two values."
        raise FormulaError(f"the formula could not be read: {getattr(exc, 'msg', None) or exc}.{hint}") from exc
    if sum(1 for _ in ast.walk(tree)) > MAX_FORMULA_NODES:
        raise FormulaError("the formula is too complex; split it into several rules")
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            segment = ast.get_source_segment(wrapped, node) or ""
            if len(segment) < 2 or segment[0] not in "'\"" or segment[0] != segment[-1] or segment[:3] in ("'''", '"""'):
                raise FormulaError("write text in plain single or double quotes")
            if "\n" in segment:
                raise FormulaError("text in quotes cannot span lines")
            node.value = segment[1:-1]
    return tree.body


def formula_columns(tree: ast.expr) -> set[tuple[str, str | None]]:
    """``(side, column)`` pairs the formula reads; column None is the rule's own column."""
    found: set[tuple[str, str | None]] = set()
    qualified: set[int] = set()
    for node in ast.walk(tree):
        side_node = None
        if isinstance(node, ast.Attribute):
            side_node, name = node.value, node.attr
        elif isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
            side_node, name = node.value, node.slice.value
        if isinstance(side_node, ast.Name) and side_node.id in ("source", "target") and isinstance(name, str):
            found.add((side_node.id, name))
            qualified.add(id(side_node))
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in ("source", "target") and id(node) not in qualified:
            found.add((node.id, None))
    return found


class FormulaCompiler:
    """``resolve(side, column)`` returns the RAW Expr of a column; column None
    means the column the rule is being applied to."""

    def __init__(self, resolve: Callable[[str, str | None], Expr]) -> None:
        self._resolve = resolve

    def condition(self, tree: ast.expr) -> str:
        return f"COALESCE({to_bool(self.compile(tree))}, FALSE)"

    def compile(self, node: ast.expr) -> Expr:
        method = getattr(self, f"_{type(node).__name__.lower()}", None)
        if method is None:
            raise FormulaError(f"{type(node).__name__} is not supported in a formula")
        return method(node)

    # -- values ---------------------------------------------------------

    def _constant(self, node: ast.Constant) -> Expr:
        value = node.value
        if value is None:
            return Expr("NULL", NULL)
        if isinstance(value, bool):
            return Expr("TRUE" if value else "FALSE", BOOL)
        if isinstance(value, (int, float)):
            number = float(value)
            if number != number or number in (float("inf"), float("-inf")):
                raise FormulaError("the number is too large")
            return Expr(f"CAST({number!r} AS DOUBLE)", NUMBER)
        if isinstance(value, str):
            return Expr(sql_literal(value), TEXT)
        raise FormulaError(f"unsupported value: {value!r}")

    def _name(self, node: ast.Name) -> Expr:
        if node.id in ("source", "target"):
            return self._resolve(node.id, None)
        lowered = node.id.lower()
        if lowered in ("null", "none"):
            return Expr("NULL", NULL)
        if lowered in ("true", "false"):
            return Expr(lowered.upper(), BOOL)
        raise FormulaError(
            f"unknown name '{node.id}'. Use source.{node.id} or target.{node.id} for a column, and quotes for text"
        )

    def _attribute(self, node: ast.Attribute) -> Expr:
        return self._column(node.value, node.attr)

    def _subscript(self, node: ast.Subscript) -> Expr:
        name = node.slice.value if isinstance(node.slice, ast.Constant) else None
        if not isinstance(name, str):
            raise FormulaError("write a column with spaces as source['Column Name']")
        return self._column(node.value, name)

    def _column(self, side: ast.expr, name: str) -> Expr:
        if not isinstance(side, ast.Name) or side.id not in ("source", "target"):
            raise FormulaError("columns are written as source.column or target.column")
        return self._resolve(side.id, name)

    # -- operators ------------------------------------------------------

    def _unaryop(self, node: ast.UnaryOp) -> Expr:
        if isinstance(node.op, ast.Not):
            return Expr(f"(NOT {to_bool(self.compile(node.operand))})", BOOL)
        if isinstance(node.op, ast.USub):
            return Expr(f"(- {to_number(self.compile(node.operand))})", NUMBER)
        if isinstance(node.op, ast.UAdd):
            return Expr(to_number(self.compile(node.operand)), NUMBER)
        raise FormulaError("unsupported operator")

    def _binop(self, node: ast.BinOp) -> Expr:
        left_expr, right_expr = self.compile(node.left), self.compile(node.right)
        kinds = {left_expr.type, right_expr.type}
        if isinstance(node.op, ast.Add) and TEXT in kinds and kinds <= {TEXT, RAW}:
            return Expr(f"({to_text(left_expr)} || {to_text(right_expr)})", TEXT)
        left, right = to_number(left_expr), to_number(right_expr)
        if isinstance(node.op, ast.Div):
            return Expr(f"({left} / NULLIF({right}, 0))", NUMBER)
        op = _ARITHMETIC.get(type(node.op))
        if op is None:
            raise FormulaError("supported arithmetic is + - * /")
        return Expr(f"({left} {op} {right})", NUMBER)

    def _boolop(self, node: ast.BoolOp) -> Expr:
        joiner = " AND " if isinstance(node.op, ast.And) else " OR "
        # Each part is made definite first, so a blank value cannot turn
        # "not (a and b)" into an unknown that hides the rest.
        parts = [f"COALESCE({to_bool(self.compile(v))}, FALSE)" for v in node.values]
        return Expr("(" + joiner.join(parts) + ")", BOOL)

    def _ifexp(self, node: ast.IfExp) -> Expr:
        test = to_bool(self.compile(node.test))
        yes, no = self.compile(node.body), self.compile(node.orelse)
        kind = self._common_type(yes, no)
        return Expr(f"(CASE WHEN {test} THEN {_CONVERT[kind](yes)} ELSE {_CONVERT[kind](no)} END)", kind)

    def _compare(self, node: ast.Compare) -> Expr:
        parts = []
        left_node = node.left
        for op, right_node in zip(node.ops, node.comparators):
            parts.append(self._one_comparison(op, left_node, right_node))
            left_node = right_node
        return Expr("(" + " AND ".join(parts) + ")", BOOL)

    def _one_comparison(self, op: ast.cmpop, left_node: ast.expr, right_node: ast.expr) -> str:
        left = self.compile(left_node)
        if isinstance(op, (ast.In, ast.NotIn)):
            if not isinstance(right_node, (ast.List, ast.Tuple, ast.Set)) or not right_node.elts:
                raise FormulaError("use 'in' with a list, for example: source.region in ['EU', 'UK']")
            options = [self._equal(left, self.compile(item)) for item in right_node.elts]
            joined = "(" + " OR ".join(f"COALESCE({o}, FALSE)" for o in options) + ")"
            return joined if isinstance(op, ast.In) else f"(NOT {joined})"
        right = self.compile(right_node)
        if NULL in (left.type, right.type):
            if not isinstance(op, (ast.Is, ast.IsNot, ast.Eq, ast.NotEq)):
                raise FormulaError("None can only be used with == or !=")
            other = right if left.type == NULL else left
            negate = isinstance(op, (ast.IsNot, ast.NotEq))
            return f"({other.sql} IS {'NOT ' if negate else ''}NULL)"
        if isinstance(op, (ast.Is, ast.IsNot)):
            raise FormulaError("use == or != to compare values")
        if isinstance(op, ast.Eq):
            return self._equal(left, right)
        if isinstance(op, ast.NotEq):
            return f"(NOT {self._equal(left, right)})"
        kind = self._common_type(left, right)
        if kind == BOOL:
            raise FormulaError("true/false values can only be compared with == or !=")
        return f"({_CONVERT[kind](left)} {_COMPARE[type(op)]} {_CONVERT[kind](right)})"

    def _equal(self, left: Expr, right: Expr) -> str:
        if NULL in (left.type, right.type):
            return f"({(right if left.type == NULL else left).sql} IS NULL)"
        kind = self._common_type(left, right)
        a, b = _CONVERT[kind](left), _CONVERT[kind](right)
        return numbers_equal(a, b) if kind == NUMBER else f"({a} = {b})"

    @staticmethod
    def _common_type(left: Expr, right: Expr) -> str:
        known = [e.type for e in (left, right) if e.type not in (RAW, NULL)]
        if len(known) == 2 and known[0] != known[1]:
            if set(known) == {TEXT, DATE}:
                return DATE
            if set(known) == {TEXT, NUMBER}:
                return NUMBER
            raise FormulaError(f"cannot compare a {known[0]} with a {known[1]}")
        if known:
            return known[0]
        raws = {type_category(e.db_type) for e in (left, right) if e.type == RAW}
        if len(raws) == 1 and raws <= {NUMBER, DATE}:
            return raws.pop()
        return TEXT

    # -- functions ------------------------------------------------------

    def _call(self, node: ast.Call) -> Expr:
        if not isinstance(node.func, ast.Name) or node.keywords:
            raise FormulaError("only the listed functions can be called, with plain arguments")
        name = node.func.id.lower()
        if any(isinstance(a, ast.Starred) for a in node.args):
            raise FormulaError("only plain arguments are supported")
        if name in _SPECIAL_FUNCTIONS:
            return getattr(self, f"_fn_{name}")(node.args)
        spec = _FUNCTIONS.get(name)
        if spec is None:
            raise FormulaError(f"unknown function '{node.func.id}'. Available: {', '.join(FUNCTION_NAMES)}")
        types, optional, result, build = spec
        if not len(types) - optional <= len(node.args) <= len(types):
            expected = len(types) if not optional else f"{len(types) - optional} to {len(types)}"
            raise FormulaError(f"{name}() takes {expected} value(s), got {len(node.args)}")
        args = [_CONVERT[kind](self.compile(arg)) for kind, arg in zip(types, node.args)]
        return Expr(build(*args), result)

    def _fn_is_blank(self, args: list[ast.expr]) -> Expr:
        if len(args) != 1:
            raise FormulaError("is_blank() takes 1 value")
        return Expr(blank(self.compile(args[0])), BOOL)

    def _fn_coalesce(self, args: list[ast.expr]) -> Expr:
        if len(args) != 2:
            raise FormulaError("coalesce() takes 2 values")
        first, second = self.compile(args[0]), self.compile(args[1])
        kind = self._common_type(first, second)
        return Expr(f"COALESCE({_CONVERT[kind](first)}, {_CONVERT[kind](second)})", kind)

    def _fn_concat(self, args: list[ast.expr]) -> Expr:
        if not args:
            raise FormulaError("concat() needs at least 1 value")
        return Expr("(" + " || ".join(to_text(self.compile(a)) for a in args) + ")", TEXT)

    def _fn_matches(self, args: list[ast.expr]) -> Expr:
        if len(args) != 2 or not isinstance(args[1], ast.Constant) or not isinstance(args[1].value, str):
            raise FormulaError("matches() takes a value and a pattern in quotes")
        return Expr(f"REGEXP_FULL_MATCH({to_text(self.compile(args[0]))}, {sql_literal(args[1].value)})", BOOL)
