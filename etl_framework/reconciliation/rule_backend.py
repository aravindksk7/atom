"""DuckDB comparison that applies a job's pass rules.

Every cell of a paired row gets a status: 0 it matches, -1 it is a difference,
or the number of the first rule that passed it. One-sided rows get the same
kind of status. Counts, records and samples are all read from those statuses.

Speed: rules are only evaluated for cells that differ (or must be checked
although equal), a conversion that several rules need is computed once per
cell, and one scan counts every rule. A statement joins both sides again, so
samples are read together and never with one statement per rule.
"""
from __future__ import annotations

from collections.abc import Iterator
import dataclasses
import sys
from typing import Any

import duckdb
import numpy as np
import pandas as pd

from etl_framework.reconciliation.backends.base import BackendCompareResult
from etl_framework.reconciliation.backends.duckdb_backend import (
    _DIFF_TABLE, DuckDBBackend, _deltas, physical_names, register_frame, series_kind,
)
from etl_framework.reconciliation.backends.sampling_backend import SamplingBackend
from etl_framework.reconciliation.column_names import column_key, find_column
from etl_framework.reconciliation.compare_memory import run_with_memory, spill_root
from etl_framework.reconciliation.compare_utils import build_mismatch_summary
from etl_framework.reconciliation.models import MismatchRecord
from etl_framework.reconciliation.pass_rules import (
    ALL_COLUMNS, RULE_VIOLATION, SAMPLES_PER_RULE, ActiveRule, ActiveRules, check_sql, clean_text, condition_sql,
    make_resolver,
)
from etl_framework.reconciliation.rule_formula import NUMBER, RAW, ColumnNotFound, Expr, sql_literal, to_text, type_category

_ROW_STATUS = "__row_status"
_MAX_FILTERED_COUNTS = 3  # rules on one column
_SAMPLE_ROWS = 1000  # rows read at once when looking for samples


class RuleBackend(DuckDBBackend):
    def __init__(
        self, key_columns: list[str], rules: ActiveRules, *,
        exact_types: bool = False, memory_limit: str | None = None, segment_columns: list[str] | None = None, **options,
    ) -> None:
        super().__init__(key_columns, **options)
        self._rules = rules
        # pandas never finds a date equal to a date with a time.
        self._exact_types = exact_types
        self._memory_limit = memory_limit
        self._segment_columns = segment_columns or []

    def compare_with_counts(self, df_source: pd.DataFrame, df_target: pd.DataFrame) -> BackendCompareResult:
        con = duckdb.connect()
        try:
            con.execute("SET TimeZone = 'UTC'")
            con.execute(f"SET temp_directory = {sql_literal(spill_root())}")
            names = physical_names([*df_source.columns, *df_target.columns])
            register_frame(con, "_src", _for_duckdb(df_source).rename(columns=names).assign(__atom_in_src__=True))
            register_frame(con, "_tgt", _for_duckdb(df_target).rename(columns=names).assign(__atom_in_tgt__=True))

            return run_with_memory(con, lambda: self.compare_relations(
                con, "_src", "_tgt",
                source_columns=list(df_source.columns), target_columns=list(df_target.columns),
                src_marker="__atom_in_src__", tgt_marker="__atom_in_tgt__",
                kinds={str(c): _rule_kind(df_source[c]) for c in df_source.columns},
                names=names,
            ), self._memory_limit)
        finally:
            con.close()

    def _prepare_relations(self, con, src_rel, tgt_rel, *, source_columns, target_columns, src_marker, tgt_marker, kinds, names=None):
        self._names = names or {}
        _keep_shared_conversions(con)
        summary = self._rules.empty_summary()
        warnings: list[str] = summary["warnings"]
        src_types, tgt_types = self._types(con, src_rel), self._types(con, tgt_rel)

        cleaned, from_src, from_tgt = self._with_matching_keys(con, src_rel, tgt_rel, src_types, tgt_types, warnings)
        if cleaned["source"]:
            self._warn_new_duplicates(con, src_rel, from_src, "source", warnings)
            self._warn_new_duplicates(con, tgt_rel, from_tgt, "target", warnings)

        kinds = self._integer_kinds(con, kinds, from_src, from_tgt)
        target_set = set(target_columns)
        value_columns = [
            c for c in source_columns
            if c not in self._key_columns and c in target_set and c not in (src_marker, tgt_marker)
        ]
        self._value_names = {str(c) for c in value_columns}
        self._segment_cells = {}
        if cleaned["source"]:
            positions = {**{str(k): f"__key_{{}}_{i}" for i, k in enumerate(self._key_columns)},
                         **{str(c): f"__{{}}_{i}" for i, c in enumerate(value_columns)}}
            self._segment_cells = {c: positions[str(c)] for c in self._segment_columns if str(c) in positions}
        joined = self._joined_sql(from_src, from_tgt, value_columns, src_marker, tgt_marker)
        columns = self._column_expressions(value_columns, src_types, tgt_types, cleaned["source"])

        row_status = self._row_status(columns, warnings)
        checked, shared, statuses = [], [], []
        self._can_violate: set[int] = set()
        self._sample_cells = [
            ", ".join(
                f"CAST(__{side}_{i} AS VARCHAR)" if "INT" in types.get(str(c), "").upper() else f"__{side}_{i}"
                for side, types in (("src", src_types), ("tgt", tgt_types))
            ) for i, c in enumerate(value_columns)
        ]
        for idx, column in enumerate(value_columns):
            differs = self._differs(idx, column, kinds.get(str(column), "other"), src_types, tgt_types)
            checked.append(f"(__in_src__ AND __in_tgt__ AND {differs}) AS __differs_{idx}")
            status, must_hold, conversions = self._cell_status(idx, column, columns, warnings)
            wrong = f"__differs_{idx}"
            if must_hold:
                self._can_violate.add(idx)
                checked.append(f"(__in_src__ AND __in_tgt__ AND ({' OR '.join([differs, *must_hold])})) AS __wrong_{idx}")
                wrong = f"__wrong_{idx}"
            statuses.append(f"CASE WHEN NOT {wrong} THEN 0 {status} ELSE -1 END AS __status_{idx}")
            shared += [f"CASE WHEN {wrong} THEN {sql} END AS {name}" for name, sql in conversions.items()]
        self._warn_unused_columns(value_columns, warnings)

        flagged = (
            f"WITH joined AS ({joined}), "
            f"checked AS (SELECT {', '.join(['*', *checked])} FROM joined), "
            f"converted AS (SELECT {', '.join(['*', *shared])} FROM checked), "
            f"flagged AS (SELECT {', '.join(['*', f'{row_status} AS {_ROW_STATUS}', *statuses])} FROM converted) "
        )
        return flagged, value_columns, summary

    def relations_to_pair(self, con, src_rel, tgt_rel, names) -> tuple[str, str]:
        self._names = names
        types = self._types(con, src_rel), self._types(con, tgt_rel)
        return self._with_matching_keys(con, src_rel, tgt_rel, *types, [])[1:]

    def _with_matching_keys(self, con, src_rel, tgt_rel, src_types, tgt_types, warnings):
        """The cleaned key columns, and SQL for both sides with keys that can be paired."""
        cleaned = self._key_cleaning(src_types, tgt_types, warnings)
        replace_src, replace_tgt = dict(cleaned["source"]), dict(cleaned["target"])
        for key in self._key_columns:
            if key not in cleaned["source"]:
                self._match_key_types(con, key, (src_rel, src_types, replace_src), (tgt_rel, tgt_types, replace_tgt))
        return cleaned, self._side_sql(src_rel, replace_src), self._side_sql(tgt_rel, replace_tgt)

    def compare_relations(
        self, con, src_rel, tgt_rel, *, source_columns, target_columns, src_marker, tgt_marker, kinds, names=None,
    ) -> BackendCompareResult:
        """As in the base class. The kind ``integer`` stands for whole numbers
        that pandas would turn into floats when a row is missing in source."""
        flagged, value_columns, summary = self._prepare_relations(
            con, src_rel, tgt_rel, source_columns=source_columns, target_columns=target_columns,
            src_marker=src_marker, tgt_marker=tgt_marker, kinds=kinds, names=names,
        )
        return self._collect(con, flagged, value_columns, summary)

    def stream_relation_mismatches(
        self, con, src_rel, tgt_rel, *, source_columns, target_columns, src_marker, tgt_marker, kinds, names=None,
        vectors_per_chunk: int = 4,
    ) -> Iterator[MismatchRecord]:
        """Stream all un-passed mismatches (including rule violations) in bounded chunks."""
        old_limit = self._mismatch_row_limit
        self._mismatch_row_limit = sys.maxsize
        try:
            flagged, value_columns, summary = self._prepare_relations(
                con, src_rel, tgt_rel, source_columns=source_columns, target_columns=target_columns,
                src_marker=src_marker, tgt_marker=tgt_marker, kinds=kinds, names=names,
            )
            missing_tgt, missing_src, left, _ = self._read_counts(con, flagged, value_columns, summary)
            value_counts_by_col = {str(value_columns[i]): n for i, n in left.items()}
            materialize = self._should_materialize(missing_tgt, missing_src, value_counts_by_col)
            if materialize:
                predicates: list[str] = []
                if missing_tgt > 0 or missing_src > 0:
                    predicates.append(f"({_ROW_STATUS} = -1)")
                for idx in range(len(value_columns)):
                    if left.get(idx, 0) > 0:
                        predicates.append(f"__status_{idx} = -1")
                if predicates:
                    con.execute(
                        f"CREATE OR REPLACE TEMP TABLE {_DIFF_TABLE} AS "
                        f"{flagged} SELECT * FROM flagged WHERE {' OR '.join(predicates)}"
                    )
                else:
                    materialize = False
            try:
                prefix = "" if materialize else flagged
                rel = _DIFF_TABLE if materialize else "flagged"
                keys = ", ".join(f"__key_{i}" for i in range(len(self._key_columns)))
                segments = "".join(
                    f", {cell.format(side)}" for cell in self._segment_cells.values() for side in ("src", "tgt")
                )
                for count, side, kind, shown in (
                    (missing_tgt, "NOT __in_tgt__", "missing_in_target", ("present", "missing")),
                    (missing_src, "NOT __in_src__", "missing_in_source", ("missing", "present")),
                ):
                    if not count:
                        continue
                    sql = f"{prefix} SELECT {keys}{segments} FROM {rel} WHERE {side} AND {_ROW_STATUS} = -1"
                    for row in self._iter_rows(con, sql, vectors_per_chunk=vectors_per_chunk):
                        yield MismatchRecord(
                            dict(zip(self._key_columns, row)), "<row>", shown[0], shown[1], kind,
                            segment_values=self._segments(row, kind != "missing_in_source"),
                        )
                for idx, column in enumerate(value_columns):
                    if not left.get(idx):
                        continue
                    sql = (f"{prefix} SELECT {keys}{segments}, __src_{idx}, __tgt_{idx}, __differs_{idx} FROM {rel} "
                           f"WHERE __status_{idx} = -1")
                    for row in self._iter_rows(con, sql, vectors_per_chunk=vectors_per_chunk):
                        source, target, differs = row[-3:]
                        delta, relative = _deltas(source, target)
                        yield MismatchRecord(
                            key_values=dict(zip(self._key_columns, row)), column_name=column,
                            source_value=source, target_value=target,
                            mismatch_type="value_diff" if differs else RULE_VIOLATION,
                            delta=delta, relative_delta=relative, segment_values=self._segments(row, True),
                        )
            finally:
                if materialize:
                    con.execute(f"DROP TABLE IF EXISTS {_DIFF_TABLE}")
        finally:
            self._mismatch_row_limit = old_limit

    # ------------------------------------------------------------------
    # Building the query
    # ------------------------------------------------------------------

    def _types(self, con, rel: str) -> dict[str, str]:
        logical = {physical: column for column, physical in self._names.items()}
        described = con.execute(f"DESCRIBE SELECT * FROM {self._q(rel)}").fetchall()
        return {logical.get(row[0], row[0]): row[1] for row in described}

    def _integer_kinds(self, con, kinds, from_src, from_tgt) -> dict[str, str]:
        """In pandas a row missing in source turns whole numbers into floats, and
        a tolerance then applies to them. Follow that, so attaching a rule or
        growing past the size limit does not change a job's verdict."""
        if "integer" not in kinds.values():
            return kinds
        tolerant = max(self._float_tolerance, *self._column_tolerances.values(), 0) > 1e-9 and con.execute(
            f"SELECT EXISTS (FROM {from_tgt} AS t WHERE NOT EXISTS (FROM {from_src} AS s WHERE {self._pairs_on()}))"
        ).fetchone()[0]
        return {c: ("float" if tolerant else "other") if kind == "integer" else kind for c, kind in kinds.items()}

    def _key_cleaning(self, src_types, tgt_types, warnings) -> dict[str, dict[object, str]]:
        """SQL that replaces each key column covered by a key rule, per side."""
        cleaned: dict[str, dict[object, str]] = {"source": {}, "target": {}}
        for rule in self._rules.rules:
            d = rule.definition
            if d.scope != "key":
                continue
            if not d.columns or ALL_COLUMNS in d.columns:
                keys = list(self._key_columns)
            else:
                keys = []
                for name in d.columns:
                    found = name if name in self._key_columns else find_column(self._key_columns, name)
                    if found is None:
                        warnings.append(f"Rule '{rule.name}' was not applied to '{name}': it is not a key column")
                    else:
                        keys.append(found)
            for key in keys:
                for side, types in (("source", src_types), ("target", tgt_types)):
                    current = cleaned[side].get(key) or to_text(Expr(self._col(key), RAW, types.get(str(key), "")))
                    cleaned[side][key] = clean_text(current, d.check)
        return cleaned

    def _side_sql(self, rel: str, replace: dict[object, str]) -> str:
        if not replace:
            return self._q(rel)
        items = ", ".join(f"{sql} AS {self._col(key)}" for key, sql in replace.items())
        return f"(SELECT * REPLACE ({items}) FROM {self._q(rel)})"

    def _match_key_types(self, con, key, source, target) -> None:
        """A side without any key value has an arbitrary type and takes the
        other side's; two sides of different types cannot be paired."""
        src, tgt = (type_category(types.get(str(key), "")) for _, types, _ in (source, target))
        if src != tgt:
            for (rel, _, replace), (_, other_types, _) in ((source, target), (target, source)):
                if con.execute(f"SELECT COUNT({self._col(key)}) FROM {self._q(rel)}").fetchone()[0] == 0:
                    replace[key] = f"CAST(NULL AS {other_types[str(key)]})"
                    return
            raise ValueError(
                f"Key column '{key}' holds {src} values in source and {tgt} values in target, so rows cannot be "
                "paired. Attach a key pass rule that cleans this column, or convert it in the query."
            )

    def _warn_new_duplicates(self, con, rel: str, cleaned: str, label: str, warnings: list[str]) -> None:
        keys = ", ".join(self._col(k) for k in self._key_columns)

        def extra_rows(relation: str) -> int:
            return int(con.execute(
                f"SELECT COALESCE(SUM(n - 1), 0) FROM (SELECT COUNT(*) AS n FROM {relation} GROUP BY {keys} HAVING COUNT(*) > 1)"
            ).fetchone()[0])

        added = extra_rows(cleaned) - extra_rows(self._q(rel))
        if added > 0:
            warnings.append(f"Key clean-up gave {added} {label} row(s) the same key as another row")

    def _joined_sql(self, from_src, from_tgt, value_columns, src_marker, tgt_marker) -> str:
        select = []
        for i, key in enumerate(self._key_columns):
            select += [
                f"COALESCE(s.{self._col(key)}, t.{self._col(key)}) AS __key_{i}",
                f"s.{self._col(key)} AS __key_src_{i}", f"t.{self._col(key)} AS __key_tgt_{i}",
            ]
        for i, column in enumerate(value_columns):
            select += [f"s.{self._col(column)} AS __src_{i}", f"t.{self._col(column)} AS __tgt_{i}"]
        select += [
            f"COALESCE(s.{self._q(src_marker)}, FALSE) AS __in_src__",
            f"COALESCE(t.{self._q(tgt_marker)}, FALSE) AS __in_tgt__",
        ]
        return f"SELECT {', '.join(select)} FROM {from_src} AS s FULL OUTER JOIN {from_tgt} AS t ON {self._pairs_on()}"

    def _column_expressions(self, value_columns, src_types, tgt_types, cleaned_keys) -> dict[str, dict[object, Expr]]:
        out: dict[str, dict[object, Expr]] = {"source": {}, "target": {}}
        for side, types, short in (("source", src_types, "src"), ("target", tgt_types, "tgt")):
            for i, key in enumerate(self._key_columns):
                db_type = "VARCHAR" if key in cleaned_keys else types.get(str(key), "")
                out[side][key] = Expr(f"__key_{short}_{i}", RAW, db_type)
            for i, column in enumerate(value_columns):
                out[side][column] = Expr(f"__{short}_{i}", RAW, types.get(str(column), ""))
        return out

    def _row_status(self, columns, warnings) -> str:
        cases = []
        for number, rule in enumerate(self._rules.rules, start=1):
            scope = rule.definition.scope
            if scope not in ("missing_in_target", "missing_in_source"):
                continue
            side = "NOT __in_tgt__" if scope == "missing_in_target" else "NOT __in_src__"
            try:
                sql = condition_sql(rule.definition, make_resolver(columns, None, rule_name=rule.name))
            except ColumnNotFound as exc:
                _add_once(warnings, str(exc))
                continue
            cases.append(f"WHEN {side} AND {sql} THEN {number}")
        return f"CASE WHEN __in_src__ AND __in_tgt__ THEN 0 {' '.join(cases)} ELSE -1 END"

    def _cell_status(self, idx, column, columns, warnings) -> tuple[str, list[str], dict[str, str]]:
        """The rules of one column: the WHEN branches, what must hold even for
        equal values, and the named conversions the branches refer to."""
        names: dict[str, str] = {}

        def share(sql: str) -> str:
            return names.setdefault(sql, f"__shared_{idx}_{len(names)}__")

        both_blank = f"(__src_{idx} IS NULL AND __tgt_{idx} IS NULL)"
        cases, must_hold = [], []
        equal_too = any(r.definition.check_equal_values and self._covers(r, column) for r in self._rules.rules)
        for number, rule in enumerate(self._rules.rules, start=1):
            if not self._covers(rule, column):
                continue
            resolve = make_resolver(columns, column, rule_name=rule.name)

            def resolve_shared(side: str, name: str | None, resolve=resolve) -> Expr:
                found = resolve(side, name)
                return dataclasses.replace(found, share=share) if name is None else found

            try:
                passes = check_sql(rule.definition, resolve_shared)
                applies = condition_sql(rule.definition, resolve)
            except ColumnNotFound as exc:
                _add_once(warnings, str(exc))
                continue
            credit = f"CASE WHEN __differs_{idx} THEN {number} ELSE 0 END" if equal_too else str(number)
            cases.append(f"WHEN {passes} THEN {credit}")
            if rule.definition.check_equal_values:
                must_hold.append(f"({applies} AND NOT {both_blank})")
        branches = " ".join(cases)
        conversions = {}
        full: dict[str, str] = {}
        for sql, name in names.items():
            for inner, inner_sql in full.items():  # a date is read from the shared text
                sql = sql.replace(inner, inner_sql)
            full[name] = sql
            if branches.count(name) > 1:
                conversions[name] = sql
            else:  # used once: computing it up front would only cost time
                branches = branches.replace(name, sql)
        return branches, must_hold, conversions

    def _differs(self, idx, column, kind, src_types, tgt_types) -> str:
        types = src_types.get(str(column), ""), tgt_types.get(str(column), "")
        src, tgt = (type_category(t) for t in types)
        only_date = [t.upper() == "DATE" for t in types]
        if (src != tgt and {src, tgt} != {"bool", NUMBER}) or (self._exact_types and only_date[0] != only_date[1]):
            # Text never equals a number, as in the pandas comparison; DuckDB
            # would try to convert one side and could stop the run.
            same = f"(__src_{idx} IS NULL AND __tgt_{idx} IS NULL)" if self._null_equals_null else "FALSE"
            return f"(NOT {same})"
        if kind == "float" and NUMBER not in (src, tgt):
            kind = "other"
        return f"({self._mismatch_condition(f'__src_{idx}', f'__tgt_{idx}', kind, column)})"

    def _covers(self, rule: ActiveRule, column: object) -> bool:
        d = rule.definition
        if d.scope != "value":
            return False
        if ALL_COLUMNS in d.columns or str(column) in d.columns:
            return True
        # A name that is spelled exactly like one column means only that column.
        return any(column_key(c) == column_key(column) and c not in self._value_names for c in d.columns)

    def _warn_unused_columns(self, value_columns, warnings) -> None:
        present = {column_key(c) for c in value_columns}
        for rule in self._rules.rules:
            if rule.definition.scope != "value" or ALL_COLUMNS in rule.definition.columns:
                continue
            for name in rule.definition.columns:
                if column_key(name) not in present:
                    _add_once(warnings, f"Rule '{rule.name}' was not applied to '{name}': the column is not compared")

    # ------------------------------------------------------------------
    # Reading the result
    # ------------------------------------------------------------------

    def _read_counts(self, con, flagged: str, value_columns, summary) -> tuple[int, int, dict[int, int], int]:
        rules = self._rules.rules
        selects = [
            "COUNT(*) FILTER (WHERE __in_src__ AND __in_tgt__)",
            f"COUNT(*) FILTER (WHERE NOT __in_tgt__ AND {_ROW_STATUS} = -1)",
            f"COUNT(*) FILTER (WHERE NOT __in_src__ AND {_ROW_STATUS} = -1)",
        ]
        row_rules = [
            (number, rule.definition.scope) for number, rule in enumerate(rules, start=1)
            if rule.definition.scope in ("missing_in_target", "missing_in_source")
        ]
        selects += [f"COUNT(*) FILTER (WHERE {_ROW_STATUS} = {number})" for number, _ in row_rules]
        # Filtered counts are fastest for a few rules on a column, one histogram
        # for many: 10 "*" rules took 5 times longer with filtered counts.
        covering = [[n for n, rule in enumerate(rules, start=1) if self._covers(rule, c)] for c in value_columns]
        for idx, numbers in enumerate(covering):
            if len(numbers) > _MAX_FILTERED_COUNTS:
                selects.append(f"HISTOGRAM(__status_{idx})")
            else:
                selects += [f"COUNT(*) FILTER (WHERE __status_{idx} = {number})" for number in (-1, *numbers)]
        can_violate = sorted(self._can_violate)
        selects += [f"COUNT(*) FILTER (WHERE __status_{idx} = -1 AND NOT __differs_{idx})" for idx in can_violate]
        row = con.execute(f"{flagged} SELECT {', '.join(selects)} FROM flagged").fetchone()
        matched, missing_tgt, missing_src = (int(v or 0) for v in row[:3])
        values = iter(row[3:])

        for number, scope in row_rules:
            count = int(next(values) or 0)
            summary["total_passed"] += count
            summary["rules"][number - 1][f"passed_{scope}"] = count
        left: dict[int, int] = {}
        for idx, column in enumerate(value_columns):
            numbers = covering[idx]
            if len(numbers) > _MAX_FILTERED_COUNTS:
                counts = next(values) or {}
            else:
                counts = {number: int(next(values) or 0) for number in (-1, *numbers)}
            left[idx] = int(counts.get(-1, 0))
            for number, count in sorted(counts.items()):
                if number > 0 and count:
                    entry = summary["rules"][number - 1]
                    summary["total_passed"] += count
                    entry["passed_values"] += count
                    entry["by_column"][str(column)] = count
        summary["violations"] += sum(int(v or 0) for v in values)
        return missing_tgt, missing_src, left, matched

    def _collect(self, con, flagged: str, value_columns, summary) -> BackendCompareResult:
        missing_tgt, missing_src, left, matched = self._read_counts(con, flagged, value_columns, summary)

        value_count = sum(left.values())
        total_passed = summary["total_passed"]
        value_counts_by_col = {str(value_columns[i]): n for i, n in left.items()}
        sample_queries = sum(
            1 if (entry["passed_missing_in_target"] or entry["passed_missing_in_source"]) else len(entry["by_column"])
            for entry in summary["rules"]
        )
        has_row_rule = any(
            entry["passed_missing_in_target"] or entry["passed_missing_in_source"]
            for entry in summary["rules"]
        )
        passed_cols = {
            col for entry in summary["rules"] for col, count in entry["by_column"].items() if count
        }
        materialize = self._should_materialize(
            missing_tgt,
            missing_src,
            value_counts_by_col,
            extra_queries=sample_queries,
            extra_rows=total_passed,
        )
        if materialize:
            predicates: list[str] = []
            if missing_tgt > 0 or missing_src > 0 or has_row_rule:
                predicates.append(f"{_ROW_STATUS} != 0")
            for idx, col in enumerate(value_columns):
                if left.get(idx, 0) > 0 or str(col) in passed_cols:
                    predicates.append(f"__status_{idx} != 0")
            if predicates:
                con.execute(
                    f"CREATE OR REPLACE TEMP TABLE {_DIFF_TABLE} AS "
                    f"{flagged} SELECT * FROM flagged WHERE {' OR '.join(predicates)}"
                )
            else:
                materialize = False
        try:
            prefix = "" if materialize else flagged
            rel = _DIFF_TABLE if materialize else "flagged"
            mismatches = self._records(con, prefix, rel, value_columns, left, missing_tgt, missing_src)
            self._add_samples(con, prefix, rel, value_columns, summary)
        finally:
            if materialize:
                con.execute(f"DROP TABLE IF EXISTS {_DIFF_TABLE}")
        mismatch_summary: dict[str, Any] = build_mismatch_summary(
            missing_tgt, missing_src, value_count,
            value_counts_by_col,
            {str(c): matched for c in value_columns},
        )
        mismatch_summary["pass_rules"] = summary
        return BackendCompareResult(
            matched_count=matched, missing_in_target_count=missing_tgt, missing_in_source_count=missing_src,
            value_mismatch_count=value_count, mismatches=mismatches, mismatch_summary=mismatch_summary,
        )

    def _records(self, con, flagged, rel, value_columns, left, missing_tgt, missing_src) -> list[MismatchRecord]:
        records: list[MismatchRecord] = []
        keys = ", ".join(f"__key_{i}" for i in range(len(self._key_columns)))
        segments = "".join(
            f", {cell.format(side)}" for cell in self._segment_cells.values() for side in ("src", "tgt")
        )
        for count, side, kind, shown in (
            (missing_tgt, "NOT __in_tgt__", "missing_in_target", ("present", "missing")),
            (missing_src, "NOT __in_src__", "missing_in_source", ("missing", "present")),
        ):
            room = self._mismatch_row_limit - len(records)
            if not count or room <= 0:
                continue
            sql = f"{flagged} SELECT {keys}{segments} FROM {rel} WHERE {side} AND {_ROW_STATUS} = -1 LIMIT {room}"
            records += [
                MismatchRecord(
                    dict(zip(self._key_columns, row)), "<row>", shown[0], shown[1], kind,
                    segment_values=self._segments(row, kind != "missing_in_source"),
                ) for row in self._rows(con, sql)
            ]
        for idx, column in enumerate(value_columns):
            room = self._mismatch_row_limit - len(records)
            if room <= 0:
                break
            if not left.get(idx):
                continue
            sql = (f"{flagged} SELECT {keys}{segments}, __src_{idx}, __tgt_{idx}, __differs_{idx} FROM {rel} "
                   f"WHERE __status_{idx} = -1 LIMIT {room}")
            for row in self._rows(con, sql):
                source, target, differs = row[-3:]
                delta, relative = _deltas(source, target)
                records.append(MismatchRecord(
                    key_values=dict(zip(self._key_columns, row)), column_name=column,
                    source_value=source, target_value=target,
                    mismatch_type="value_diff" if differs else RULE_VIOLATION,
                    delta=delta, relative_delta=relative, segment_values=self._segments(row, True),
                ))
        return records

    def _segments(self, row: tuple, in_source: bool) -> dict[str, Any] | None:
        """Read from the source row, or from the target row without one."""
        if not self._segment_cells:
            return None
        first = len(self._key_columns) + (0 if in_source else 1)
        return {c: row[first + 2 * i] for i, c in enumerate(self._segment_cells)}

    def _add_samples(self, con, flagged, rel, value_columns, summary) -> None:
        keys = ", ".join(f"__key_{i}" for i in range(len(self._key_columns)))
        positions = {str(c): i for i, c in enumerate(value_columns)}

        def sample(row, column, source, target) -> dict[str, Any]:
            return {
                "key_values": {str(k): _plain(v) for k, v in zip(self._key_columns, row)},
                "column": column, "source_value": _plain(source), "target_value": _plain(target),
            }

        # (rule number, column index, how many): most are found in one read of
        # the first rows a rule passed; only rare ones need their own statement.
        wanted: list[tuple[int, int, int]] = []
        for number, entry in enumerate(summary["rules"], start=1):
            room = SAMPLES_PER_RULE
            for column, count in entry["by_column"].items():
                if room <= 0:
                    break
                wanted.append((number, positions[column], min(room, count)))
                room -= count
        first = self._first_samples(con, flagged, rel, keys, wanted) if (not flagged and len(wanted) > 0) or len(wanted) > 2 else {}
        if flagged and len(wanted) <= 2:
            first = {}

        for number, entry in enumerate(summary["rules"], start=1):
            if entry["passed_missing_in_target"] or entry["passed_missing_in_source"]:
                shown = ("present", "missing") if entry["passed_missing_in_target"] else ("missing", "present")
                sql = f"{flagged} SELECT {keys} FROM {rel} WHERE {_ROW_STATUS} = {number} LIMIT {SAMPLES_PER_RULE}"
                entry["samples"] = [sample(row, "<row>", *shown) for row in self._rows(con, sql)]
                continue
            for column in entry["by_column"]:
                room = SAMPLES_PER_RULE - len(entry["samples"])
                if room <= 0:
                    break
                idx = positions[column]
                rows = first.get((number, idx), [])
                if len(rows) < min(room, entry["by_column"][column]):
                    sql = (f"{flagged} SELECT {keys}, {self._sample_cells[idx]} FROM {rel} "
                           f"WHERE __status_{idx} = {number} LIMIT {room}")
                    rows = self._rows(con, sql)
                entry["samples"] += [sample(row, column, row[-2], row[-1]) for row in rows[:room]]

    def _first_samples(self, con, flagged, rel, keys, wanted) -> dict[tuple[int, int], list[tuple]]:
        """Samples for many rules from one statement."""
        columns = list(dict.fromkeys(idx for _, idx, _ in wanted))
        cells = ", ".join(f"__status_{i}, {self._sample_cells[i]}" for i in columns)
        numbers: dict[int, list[str]] = {}
        for number, idx, _ in wanted:
            numbers.setdefault(idx, []).append(str(number))
        hit = " OR ".join(f"__status_{i} IN ({', '.join(n)})" for i, n in numbers.items())
        found: dict[tuple[int, int], list[tuple]] = {}
        key_count = len(self._key_columns)
        for row in self._rows(con, f"{flagged} SELECT {keys}, {cells} FROM {rel} WHERE {hit} LIMIT {_SAMPLE_ROWS}"):
            for position, idx in enumerate(columns):
                status, source, target = row[key_count + 3 * position: key_count + 3 * position + 3]
                if status > 0:
                    rows = found.setdefault((status, idx), [])
                    if len(rows) < SAMPLES_PER_RULE:
                        rows.append((*row[:key_count], source, target))
        return found


def _keep_shared_conversions(con) -> None:
    """This DuckDB optimizer step copies a shared conversion back into every
    rule that uses it (4 times slower with 10 rules on a column). The
    connection serves one comparison, so the setting reaches nothing else."""
    step = "partial_aggregate_pushdown"
    if con.execute("SELECT COUNT(*) FROM duckdb_optimizers() WHERE name = ?", [step]).fetchone()[0]:
        con.execute(f"SET disabled_optimizers = '{step}'")


def _add_once(warnings: list[str], message: str) -> None:
    if message not in warnings:
        warnings.append(message)


def _plain(value: Any) -> str | None:
    return None if value is None else str(value)


def _rule_kind(series: pd.Series) -> str:
    return "integer" if isinstance(series.dtype, np.dtype) and series.dtype.kind in "iu" else series_kind(series)


def _for_duckdb(df: pd.DataFrame) -> pd.DataFrame:
    """Object columns of mixed Python types become text, which DuckDB can hold."""
    out = df.copy(deep=False)
    out.columns = [str(c) for c in out.columns]
    for column in out.columns:
        series = out[column]
        if not pd.api.types.is_object_dtype(series):
            continue
        if pd.api.types.infer_dtype(series, skipna=True).startswith("mixed"):
            out[column] = series.map(lambda v: None if _is_missing(v) else str(v)).astype(object)
        elif series.isna().any():
            out[column] = series.astype(object).where(series.notna(), None)
    return out


def _is_missing(value: Any) -> bool:
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):  # lists and dicts
        return False


def rule_backend_for(engine, rules: ActiveRules, *, sample_from: object | None = None):
    """The backend an in-memory ReconciliationEngine uses when rules are active."""
    backend = RuleBackend(
        list(engine._key_columns), rules,
        memory_limit=engine._duckdb_memory_limit, segment_columns=engine._segment_columns, **engine_options(engine),
    )
    if isinstance(sample_from, SamplingBackend):
        return SamplingBackend(backend, sample_frac=sample_from.sample_frac, seed=sample_from._seed)
    return backend


def engine_options(engine) -> dict[str, Any]:
    return {
        "float_tolerance": engine._float_tolerance,
        "null_equals_null": engine._null_equals_null,
        "mismatch_row_limit": engine._mismatch_row_limit,
        "column_tolerances": engine._column_tolerances,
        "datetime_tolerance_seconds": engine._datetime_tolerance.total_seconds(),
    }
