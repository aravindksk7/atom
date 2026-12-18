"""Pass rules in the comparison engine: checks, scopes, formulas and parity."""
from __future__ import annotations

from types import SimpleNamespace

import pandas as pd
import pytest
from pydantic import ValidationError

from etl_framework.reconciliation.engine import ReconciliationEngine
from etl_framework.reconciliation.pass_rules import (
    ActiveRule, ActiveRules, PassRuleDefinition, merge_summaries, rules_from_summary, unresolved_variables,
    use_pass_rules,
)
from etl_framework.runner.state import TestStatus


def rules(*definitions: dict, disabled: tuple[str, ...] = ()) -> ActiveRules:
    return ActiveRules(
        tuple(ActiveRule(f"r{i}", PassRuleDefinition.model_validate(d)) for i, d in enumerate(definitions, 1)), disabled,
    )


def value_rule(check: dict, columns=("v",), **extra) -> dict:
    return {"scope": "value", "columns": list(columns), "check": check, **extra}


def _db(frame, name):
    return SimpleNamespace(_env=SimpleNamespace(name=name), execute_query=lambda query, params=None: frame.copy())


def _engine(source, target, active=None, keys=("id",), **options):
    return ReconciliationEngine(
        _db(source, "source"), _db(target, "target"), key_columns=list(keys), pass_rules=active, **options,
    )


def compare(source, target, active: ActiveRules, keys=("id",), **options):
    if not isinstance(source, pd.DataFrame):
        source = pd.DataFrame({"id": range(len(source)), "v": source})
        target = pd.DataFrame({"id": range(len(target)), "v": target})
    return _engine(source, target, active, keys, **options).reconcile("q", "q")


def passed(result) -> bool:
    return result.status == TestStatus.PASSED


def one(source, target, check: dict, **extra) -> bool:
    """Does the check pass a single differing cell?"""
    result = compare([source], [target], rules(value_rule(check, **extra)))
    return passed(result)


# --- checks ------------------------------------------------------------

@pytest.mark.parametrize("source,target,check,expected", [
    ("a", "b", {"type": "always"}, True),
    ("a", None, {"type": "always"}, True),
    ("a1", "b2", {"type": "both_present"}, True),
    ("a1", "  ", {"type": "both_present"}, False),
    ("a1", None, {"type": "both_present"}, False),
    ("2026-01-01 10:00:00", "2026-02-03 11:00:00", {"type": "date"}, True),
    ("2026-01-01", "not a date", {"type": "date"}, False),
    ("2026-01-01 01:00:00", "2026-01-01 23:00:00", {"type": "date", "mode": "same_day"}, True),
    ("2026-01-01 23:00:00", "2026-01-02 01:00:00", {"type": "date", "mode": "same_day"}, False),
    ("2026-01-01 23:00:00", "2026-01-02 01:00:00", {"type": "date", "mode": "within", "hours": 2}, True),
    ("2026-01-01 23:00:00", "2026-01-02 01:00:01", {"type": "date", "mode": "within", "hours": 2}, False),
    ("2026-01-01 10:00:00", "2026-01-01 15:30:00", {"type": "date", "mode": "offset", "hours": 5.5}, True),
    ("2026-01-01 15:30:00", "2026-01-01 10:00:00", {"type": "date", "mode": "offset", "hours": 5.5}, False),
    ("01/02/2026", "03/02/2026", {"type": "date", "date_format": "%d/%m/%Y"}, True),
    ("John", "XXXX", {"type": "mask", "pattern": "X+", "same_length": True}, True),
    ("John", "XXXXX", {"type": "mask", "pattern": "X+", "same_length": True}, False),
    ("John", "Jane", {"type": "mask", "pattern": "X+"}, False),
    ("M", "Male", {"type": "value_map", "pairs": [{"source": "M", "target": "Male"}]}, True),
    ("M", "Female", {"type": "value_map", "pairs": [{"source": "M", "target": "Male"}]}, False),
    (" John  Smith ", "john smith",
     {"type": "same_text", "trim": True, "collapse_spaces": True, "ignore_case": True}, True),
    ("00042", "42", {"type": "same_text", "strip_leading_zeros": True}, True),
    ("ABCDEFGH", "ABCDE", {"type": "same_text", "max_length": 5}, True),
    ("ABCDEFGH", "ABXDE", {"type": "same_text", "max_length": 5}, False),
    (10.0, 1000.0, {"type": "number", "factor": 100}, True),
    (10.0, 10.04, {"type": "number", "tolerance": 0.05}, True),
    (10.0, 10.06, {"type": "number", "tolerance": 0.05}, False),
    (200.0, 201.9, {"type": "number", "tolerance_percent": 1}, True),
    (200.0, 203.0, {"type": "number", "tolerance_percent": 1}, False),
    (1.23456, 1.23, {"type": "number", "round_digits": 2}, True),
    ("1,234.50", "1234.5", {"type": "number", "tolerance": 0.001}, True),
    ("NaN", "5", {"type": "number", "tolerance": 1}, False),
    (200.0, 210.0, {"type": "percent", "percent": 5}, True),
    (200.0, 190.0, {"type": "percent", "percent": 5}, True),
    (200.0, 210.01, {"type": "percent", "percent": 5}, False),
    (200.0, 189.99, {"type": "percent", "percent": 5}, False),
    (-200.0, -210.0, {"type": "percent", "percent": 5}, True),
    (-200.0, 200.0, {"type": "percent", "percent": 100}, False),
    (0.1, 0.11, {"type": "percent", "percent": 10}, True),
    (1e-5, 2e-5, {"type": "percent", "percent": 5}, False),
    (1000.0, 1005.0, {"type": "percent", "percent": 0.5}, True),
    (100, 103, {"type": "percent", "percent": 3}, True),
    ("1,000.00", "1050", {"type": "percent", "percent": 5}, True),
    (0.0, 0.001, {"type": "percent", "percent": 100}, False),
    ("0", "0.00", {"type": "percent", "percent": 1}, True),
    ("10", None, {"type": "percent", "percent": 100}, False),
    (None, "10", {"type": "percent", "percent": 100}, False),
    ("10", "ten", {"type": "percent", "percent": 100}, False),
    ("NaN", "5", {"type": "percent", "percent": 100}, False),
    ("inf", "5", {"type": "percent", "percent": 100}, False),
    ("inf", "5", {"type": "formula", "expression": "number(source) == number(target)"}, False),
    ("7", "8", {"type": "formula", "expression": "source + 1 == target"}, True),
    ("N/A", None, {"type": "equivalent_values", "values": ["", "N/A", "NULL"]}, True),
    ("N/A", "x", {"type": "equivalent_values", "values": ["", "N/A"]}, False),
    ("abc", "ABC-1", {"type": "formula", "expression": "target == upper(source) + '-1'"}, True),
    ("abc", "ABC-2", {"type": "formula", "expression": "target == upper(source) + '-1'"}, False),
])
def test_check_decides_a_difference(source, target, check, expected):
    assert one(source, target, check) is expected


def test_passed_difference_is_counted_and_sampled():
    result = compare(["a", "b", "c"], ["a", "x", "y"], rules(value_rule({"type": "always"})))
    assert passed(result) and result.value_mismatch_count == 0
    rule = result.mismatch_summary["pass_rules"]["rules"][0]
    assert rule["passed_values"] == 2 and rule["by_column"] == {"v": 2}
    assert {s["source_value"] for s in rule["samples"]} == {"b", "c"}


def test_first_attached_rule_gets_the_credit():
    active = rules(value_rule({"type": "both_present"}), value_rule({"type": "always"}))
    summary = compare(["a", "b"], ["x", None], active).mismatch_summary["pass_rules"]
    assert [r["passed_values"] for r in summary["rules"]] == [1, 1]
    assert summary["total_passed"] == 2


def test_other_columns_still_fail():
    source = pd.DataFrame({"id": [1], "run_date": ["2026-01-01"], "amount": [5.0]})
    target = pd.DataFrame({"id": [1], "run_date": ["2026-05-01"], "amount": [6.0]})
    result = compare(source, target, rules(value_rule({"type": "date"}, ["RUN_DATE"])))
    assert not passed(result) and result.value_mismatch_count == 1
    assert [m.column_name for m in result.mismatches] == ["amount"]


def test_star_covers_every_column():
    source = pd.DataFrame({"id": [1], "a": ["x "], "b": ["Y"]})
    target = pd.DataFrame({"id": [1], "a": ["x"], "b": ["y"]})
    check = {"type": "same_text", "trim": True, "ignore_case": True}
    assert passed(compare(source, target, rules(value_rule(check, ["*"]))))


def test_percentage_on_every_column_leaves_text_differences():
    source = pd.DataFrame({"id": [1], "qty": [100], "amount": [10.0], "name": ["a"]})
    target = pd.DataFrame({"id": [1], "qty": [104], "amount": [9.6], "name": ["b"]})
    result = compare(source, target, rules(value_rule({"type": "percent", "percent": 5}, ["*"])))
    assert [m.column_name for m in result.mismatches] == ["name"]
    rule = result.mismatch_summary["pass_rules"]["rules"][0]
    assert rule["by_column"] == {"qty": 1, "amount": 1}
    assert rule["description"] == "Number within 5% of source: every column"


def test_condition_limits_the_rule():
    source = pd.DataFrame({"id": [1, 2], "kind": ["test", "live"], "v": ["a", "a"]})
    target = pd.DataFrame({"id": [1, 2], "kind": ["test", "live"], "v": ["b", "b"]})
    result = compare(source, target, rules(value_rule({"type": "always"}, condition="source.kind == 'test'")))
    assert result.value_mismatch_count == 1
    assert result.mismatches[0].key_values["id"] == 2


def test_formula_reads_other_columns():
    source = pd.DataFrame({"id": [1, 2], "net": [10.0, 10.0], "Tax Rate": [0.2, 0.2], "gross": [0.0, 0.0]})
    target = pd.DataFrame({"id": [1, 2], "net": [10.0, 10.0], "Tax Rate": [0.2, 0.2], "gross": [12.0, 13.0]})
    expression = "round(source.net * (1 + source['Tax Rate']), 2) == target"
    result = compare(source, target, rules(value_rule({"type": "formula", "expression": expression}, ["gross"])))
    assert result.value_mismatch_count == 1 and result.mismatches[0].key_values["id"] == 2


def test_unmasked_equal_values_fail_only_when_asked():
    mask = {"type": "mask", "pattern": "X+"}
    assert passed(compare(["John"], ["John"], rules(value_rule(mask))))
    result = compare(["John", "Ann"], ["John", "XXX"], rules(value_rule(mask, check_equal_values=True)))
    assert not passed(result) and result.value_mismatch_count == 1
    assert result.mismatches[0].mismatch_type == "rule_violation"
    assert result.mismatch_summary["pass_rules"]["violations"] == 1


def test_equal_value_check_ignores_blank_pairs():
    mask = value_rule({"type": "mask", "pattern": "X+"}, check_equal_values=True)
    assert passed(compare([None, "Ann"], [None, "XXX"], rules(mask)))


# --- rows and keys -----------------------------------------------------

def test_missing_rows_pass_only_when_the_condition_holds():
    source = pd.DataFrame({"id": [1, 2, 3], "status": ["A", "test", "B"]})
    target = pd.DataFrame({"id": [1, 4], "status": ["A", "new"]})
    active = rules(
        {"scope": "missing_in_target", "condition": "source.status == 'test'"},
        {"scope": "missing_in_source", "condition": "target.status == 'new'"},
    )
    result = compare(source, target, active)
    assert (result.missing_in_target_count, result.missing_in_source_count) == (1, 0)
    summary = result.mismatch_summary["pass_rules"]["rules"]
    assert summary[0]["passed_missing_in_target"] == 1 and summary[1]["passed_missing_in_source"] == 1


def test_key_rule_pairs_rows_before_the_comparison():
    source = pd.DataFrame({"id": ["0001 ", "a2"], "v": [1, 2]})
    target = pd.DataFrame({"id": ["1", "A2"], "v": [1, 2]})
    key = {"scope": "key", "check": {"type": "same_text", "trim": True, "strip_leading_zeros": True, "ignore_case": True}}
    assert not passed(compare(source, target, ActiveRules()))
    result = compare(source, target, rules(key))
    assert passed(result) and result.matched_count == 2


def test_key_rule_pairs_text_keys_with_number_keys():
    source = pd.DataFrame({"id": ["001", "002"], "v": [1, 2]})
    target = pd.DataFrame({"id": [1, 2], "v": [1, 2]})
    key = {"scope": "key", "check": {"type": "same_text", "strip_leading_zeros": True}}
    assert passed(compare(source, target, rules(key)))


def test_key_rule_that_merges_rows_warns():
    source = pd.DataFrame({"id": ["1", "01"], "v": [1, 1]})
    target = pd.DataFrame({"id": ["1"], "v": [1]})
    key = {"scope": "key", "check": {"type": "same_text", "strip_leading_zeros": True}}
    warnings = compare(source, target, rules(key)).mismatch_summary["pass_rules"]["warnings"]
    assert any("1 source row(s) the same key" in w for w in warnings)


@pytest.mark.parametrize("ids", [[1, 2], ["a", "b"]])
@pytest.mark.parametrize("empty", ["source", "target"])
@pytest.mark.parametrize("strategy", ["in_memory", "streaming"])
def test_one_empty_side_is_all_missing_rows(ids, empty, strategy):
    full = pd.DataFrame({"id": ids, "v": ["x", "y"]})
    none = pd.DataFrame({"id": [], "v": []}, dtype=object)
    source, target = (none, full) if empty == "source" else (full, none)
    result = compare(source, target, rules(value_rule({"type": "always"})), strategy=strategy)
    missing = result.missing_in_source_count if empty == "source" else result.missing_in_target_count
    assert missing == 2 and not passed(result)


def test_keys_of_different_types_explain_the_fix():
    source, target = pd.DataFrame({"id": ["1"], "v": [1]}), pd.DataFrame({"id": [1], "v": [1]})
    with pytest.raises(ValueError, match="Attach a key pass rule"):
        compare(source, target, rules(value_rule({"type": "always"})))


def test_unknown_column_is_a_warning_and_passes_nothing():
    result = compare(["a"], ["b"], rules(value_rule({"type": "always"}, ["nope"]),
                                         value_rule({"type": "always"}, condition="source.gone == 1")))
    warnings = result.mismatch_summary["pass_rules"]["warnings"]
    assert not passed(result)
    assert any("'nope'" in w for w in warnings) and any("'gone'" in w for w in warnings)


@pytest.mark.parametrize("function", ["add_days", "add_hours"])
@pytest.mark.parametrize("strategy", ["in_memory", "streaming"])
def test_a_date_out_of_range_fails_its_cell_and_not_the_job(function, strategy):
    source = pd.DataFrame({"id": [1, 2, 3], "v": pd.to_datetime(["2026-01-01"] * 3), "n": [999_999_999, 24, -2_000_000_000]})
    target = source.assign(v=pd.Timestamp("2026-01-02") if function == "add_hours" else pd.Timestamp("2026-01-25"))
    active = rules(value_rule({"type": "formula", "expression": f"target == {function}(source, source.n)"}))
    result = compare(source, target, active, strategy=strategy)
    assert sorted(m.key_values["id"] for m in result.mismatches) == [1, 3]


@pytest.mark.parametrize("pair,source,target,expected", [
    (("", "Unknown"), None, "Unknown", True),
    (("", "Unknown"), "  ", "Unknown", True),
    (("", "Unknown"), "x", "Unknown", False),
    (("", "Unknown"), None, "other", False),
    (("N/A", ""), "N/A", None, True),
    (("N/A", ""), "N/A", "x", False),
    (("M", "Male"), None, "Male", False),
])
def test_an_empty_side_of_a_mapped_pair_is_a_blank(pair, source, target, expected):
    check = {"type": "value_map", "pairs": [{"source": pair[0], "target": pair[1]}]}
    assert one(source, target, check) is expected


def test_a_blank_number_maps_too():
    source = pd.DataFrame({"id": [1, 2], "v": [None, 5.0]})
    check = {"type": "value_map", "pairs": [{"source": "", "target": "0"}]}
    assert passed(compare(source, source.fillna(0), rules(value_rule(check))))


def test_a_rule_for_one_of_two_names_that_differ_by_case():
    source = pd.DataFrame({"id": [1], "V": ["a"], "v": ["a"]})
    target = pd.DataFrame({"id": [1], "V": ["b"], "v": ["b"]})
    for columns, left in ((["v"], {"V": 1}), (["V"], {"v": 1}), (["V", "v"], {})):
        result = compare(source, target, rules(value_rule({"type": "always"}, columns)))
        assert result.mismatch_summary["by_column"] == left


# --- same numbers as the plain engine ----------------------------------

def _mixed_frames():
    source = pd.DataFrame({
        "id": [1, 2, 3, 4, None], "name": ["a", "b", None, "d", "n"], "amount": [1.0, 2.5, None, 4.0, 5.0],
        "flag": [True, False, True, True, False], "mixed": ["1", 2, None, "x", "y"],
        "day": pd.to_datetime(["2026-01-01", "2026-01-02", None, "2026-01-04", "2026-01-05"]),
    })
    target = pd.DataFrame({
        "id": [1, 2, 3, 5, None], "name": ["a", "B", None, "e", "n"], "amount": [1.0, 2.6, 3.0, 4.0, 5.0],
        "flag": [True, True, True, True, False], "mixed": ["1", 2, None, "x", "z"],
        "day": pd.to_datetime(["2026-01-01", "2026-01-03", None, "2026-01-04", "2026-01-05"]),
    })
    return source, target


def test_rule_that_matches_nothing_gives_the_plain_result():
    source, target = _mixed_frames()
    plain = compare(source, target, ActiveRules())
    ruled = compare(source, target, rules(value_rule({"type": "always"}, ["absent"])))
    for field in ("matched_count", "value_mismatch_count", "missing_in_target_count", "missing_in_source_count"):
        assert getattr(ruled, field) == getattr(plain, field), field
    assert ruled.mismatch_summary["by_column"] == plain.mismatch_summary["by_column"]


def test_context_rules_reach_engines_built_inside():
    frame = pd.DataFrame({"id": [1], "v": ["a"]})
    with use_pass_rules(rules(value_rule({"type": "always"}))):
        inside = _engine(frame, frame.assign(v="b"))
    assert passed(inside.reconcile("q", "q"))
    assert not passed(_engine(frame, frame.assign(v="b")).reconcile("q", "q"))


@pytest.mark.parametrize("strategy", ["streaming", "auto"])
def test_streaming_gives_the_in_memory_result(strategy):
    source = pd.DataFrame({"id": ["01", "2", "3"], "v": ["John", "Ann", "Bo"], "n": [1.0, 2.0, 3.0]})
    target = pd.DataFrame({"id": ["1", "2", "4"], "v": ["XXX", "Ann", "XX"], "n": [1.4, 2.0, 4.0]})
    active = rules(
        {"scope": "key", "check": {"type": "same_text", "strip_leading_zeros": True}},
        value_rule({"type": "mask", "pattern": "X+"}, check_equal_values=True),
        value_rule({"type": "percent", "percent": 40}, ["n"]),
        {"scope": "missing_in_target", "condition": "source.n == 3"},
    )
    expected, got = compare(source, target, active), compare(source, target, active, strategy=strategy)
    for field in ("matched_count", "value_mismatch_count", "missing_in_target_count", "missing_in_source_count"):
        assert getattr(got, field) == getattr(expected, field), field
    assert (expected.value_mismatch_count, expected.missing_in_source_count, expected.missing_in_target_count) == (1, 1, 0)
    assert got.mismatch_summary["pass_rules"] == expected.mismatch_summary["pass_rules"]


def test_summary_rebuilds_the_same_rules():
    active = rules(value_rule({"type": "mask", "pattern": "X+"}, check_equal_values=True))
    result = compare(["John"], ["XXX"], active)
    assert rules_from_summary(result.mismatch_summary).rules == active.rules


def test_merge_adds_counts_and_caps_samples():
    active = rules(value_rule({"type": "always"}))
    summary = compare(list("abcd"), list("wxyz"), active).mismatch_summary["pass_rules"]
    merged = merge_summaries([summary, None, summary])
    assert merged["total_passed"] == 8 and merged["rules"][0]["by_column"] == {"v": 8}
    assert len(merged["rules"][0]["samples"]) == 5
    assert merge_summaries([None]) is None


# --- many rules --------------------------------------------------------

def _statements(active) -> tuple[int, object]:
    """Number of joins of both sides, and the result, for 8 differing columns."""
    import duckdb

    from etl_framework.reconciliation.rule_backend import RuleBackend

    con, joins = duckdb.connect(), []

    class Spy:
        def execute(self, sql, *args):
            joins.append("FULL OUTER JOIN" in sql)
            return con.execute(sql, *args)

    columns = [f"c{i}" for i in range(8)]
    for rel, value in (("s", "'a' || i"), ("t", "'b' || i")):
        cells = ", ".join(f"{value} AS {c}" for c in columns)
        con.execute(f"CREATE TABLE {rel} AS SELECT i AS id, {cells}, TRUE AS m{rel} FROM range(50) r(i)")
    result = RuleBackend(["id"], active).compare_relations(
        Spy(), "s", "t", source_columns=["id", *columns], target_columns=["id", *columns],
        src_marker="ms", tgt_marker="mt", kinds={},
    )
    con.close()
    return sum(joins), result


def test_more_rules_do_not_mean_more_joins():
    few, _ = _statements(rules(*[value_rule({"type": "both_present"}, [f"c{i}"]) for i in range(8)]))
    many, result = _statements(rules(
        *[value_rule({"type": "both_present"}, [f"c{i}"]) for i in range(8)],
        *[value_rule({"type": "equivalent_values", "values": ["", f"n{i}"]}, ["*"]) for i in range(20)],
    ))
    assert many == few <= 2
    summary = result.mismatch_summary["pass_rules"]
    assert [r["passed_values"] for r in summary["rules"]] == [50] * 8 + [0] * 20
    assert all(len(r["samples"]) == 5 for r in summary["rules"][:8])


@pytest.mark.parametrize("extra", [0, 1, 6])
def test_counts_do_not_depend_on_the_number_of_rules(extra):
    """Few and many rules on a column are counted in different ways."""
    active = rules(
        value_rule({"type": "date"}), value_rule({"type": "percent", "percent": 5}),
        *[value_rule({"type": "equivalent_values", "values": ["x", f"n{i}"]}) for i in range(extra)],
        value_rule({"type": "mask", "pattern": "X+"}, check_equal_values=True),
    )
    result = compare(["2026-01-01", "100", "Ann", "Bob", "same"], ["01/05/2026", "104", "XX", "no", "same"], active)
    summary = result.mismatch_summary["pass_rules"]
    assert [r["passed_values"] for r in summary["rules"]] == [1, 1, *[0] * extra, 1]
    assert (result.value_mismatch_count, summary["violations"], summary["total_passed"]) == (2, 1, 3)


def test_rules_that_share_a_conversion_agree_with_single_rules():
    dates = [{"type": "date", "mode": "within", "hours": h} for h in (1, 24, 48)]
    texts = [{"type": "date", "date_format": "%d/%m/%Y"}, {"type": "number", "tolerance": 1}, {"type": "percent", "percent": 5}]
    source, target = ["2026-01-01", "01/01/2026", "1,000", "text", "epoch"], ["2026-01-02", "05/01/2026", "1000.5", "words", "x"]
    result = compare(source, target, rules(*[value_rule(c) for c in [*dates, *texts]]))
    expected = [i for i, pair in enumerate(zip(source, target)) if not any(one(*pair, c) for c in [*dates, *texts])]
    assert sorted(m.key_values["id"] for m in result.mismatches) == expected == [3, 4]


def test_a_blank_among_whole_numbers_keeps_samples_whole():
    source = pd.DataFrame({"id": [1, 2], "v": pd.array([5, None], dtype="Int64")})
    target = pd.DataFrame({"id": [1, 2], "v": pd.array([6, 7], dtype="Int64")})
    result = compare(source, target, rules(value_rule({"type": "always"})), strategy="streaming")
    samples = result.mismatch_summary["pass_rules"]["rules"][0]["samples"]
    assert sorted((s["source_value"] or "", s["target_value"]) for s in samples) == [("", "7"), ("5", "6")]


# --- validation --------------------------------------------------------

@pytest.mark.parametrize("definition,message", [
    (value_rule({"type": "always"}, []), "at least one column"),
    (value_rule({"type": "always"}, ["*"]), "needs named columns"),
    (value_rule({"type": "always"}, check_equal_values=True), "equal values"),
    (value_rule({"type": "mask", "pattern": "("}), "could not be evaluated"),
    (value_rule({"type": "date", "mode": "within"}), "above 0"),
    (value_rule({"type": "same_text"}), "at least one"),
    (value_rule({"type": "number"}), "factor"),
    (value_rule({"type": "formula", "expression": "1 == 1"}), "source or target"),
    (value_rule({"type": "formula", "expression": "__import__('os')"}), "__import__"),
    (value_rule({"type": "formula", "expression": "source.a.b == target"}), "formula|column|supported|allowed"),
    (value_rule({"type": "formula", "expression": "read_csv(source) == target"}), "read_csv"),
    ({"scope": "missing_in_target"}, "needs a condition"),
    ({"scope": "missing_in_target", "condition": "target.x == 1"}, "source column"),
    ({"scope": "key", "check": {"type": "always"}}, "same text"),
])
def test_bad_definitions_are_refused(definition, message):
    with pytest.raises(ValidationError, match=message):
        PassRuleDefinition.model_validate(definition)


def test_text_in_a_formula_stays_text():
    assert one("a", "x'); DROP TABLE y; --", {"type": "formula", "expression": "target == \"x'); DROP TABLE y; --\""})


def test_unresolved_variables_are_found_at_any_depth():
    assert unresolved_variables({"condition": "source.d == '{{run_date}}'", "check": [{"p": "{{ x }}"}]}) == ["run_date", "x"]
