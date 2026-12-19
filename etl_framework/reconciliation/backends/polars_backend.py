from __future__ import annotations

import inspect
from datetime import timedelta

import pandas as pd

try:
    import polars as pl
    _POLARS_AVAILABLE = True
    # Blank keys pair with each other, as in a pandas merge. Renamed in Polars 1.24.
    _BLANK_KEYS_PAIR = "nulls_equal" if "nulls_equal" in inspect.signature(pl.DataFrame.join).parameters else "join_nulls"
except (ImportError, TypeError):
    _POLARS_AVAILABLE = False

from etl_framework.reconciliation.backends.base import BackendCompareResult
from etl_framework.reconciliation.compare_utils import blank_keys_pair, build_mismatch_summary, values_match
from etl_framework.reconciliation.models import MismatchRecord


class PolarsBackend:
    def __init__(
        self,
        key_columns: list[str],
        float_tolerance: float = 1e-9,
        null_equals_null: bool = True,
        mismatch_row_limit: int = 1000,
        column_tolerances: dict[str, float] | None = None,
        datetime_tolerance_seconds: float = 0.0,
    ) -> None:
        self._key_columns = key_columns
        self._float_tolerance = float_tolerance
        self._null_equals_null = null_equals_null
        self._mismatch_row_limit = mismatch_row_limit
        self._column_tolerances: dict[str, float] = column_tolerances or {}
        self._datetime_tolerance = timedelta(seconds=datetime_tolerance_seconds)

    def compare(self, df_source: pd.DataFrame, df_target: pd.DataFrame) -> list[MismatchRecord]:
        return self.compare_with_counts(df_source, df_target).mismatches

    def compare_with_counts(self, df_source: pd.DataFrame, df_target: pd.DataFrame) -> BackendCompareResult:
        if not _POLARS_AVAILABLE:
            raise ImportError(
                "polars is required for PolarsBackend. "
                "Install it with: pip install polars pyarrow"
            )
        value_cols = [c for c in df_source.columns if c not in self._key_columns]
        mismatches: list[MismatchRecord] = []

        src = pl.from_pandas(df_source).with_columns(pl.lit(True).alias("__in_src__"))
        tgt = pl.from_pandas(df_target).with_columns(pl.lit(True).alias("__in_tgt__"))
        src, tgt = self._align_key_types(src, tgt)

        joined = src.join(
            tgt, on=self._key_columns, how="full", coalesce=True, suffix="_tgt",
            **{_BLANK_KEYS_PAIR: blank_keys_pair(self._count_blank_key_pairs(src, tgt))},
        )
        in_src = pl.col("__in_src__").fill_null(False)
        in_tgt = pl.col("__in_tgt__").fill_null(False)
        both_sides = in_src & in_tgt

        col_specs = [
            (
                col,
                col,
                f"{col}_tgt",
                both_sides & self._value_mismatch_expr(col, col, f"{col}_tgt", df_source[col], df_target[col]),
            )
            for col in value_cols
            if col in joined.columns and f"{col}_tgt" in joined.columns
        ]

        count_row = joined.select(
            both_sides.sum().alias("matched"),
            (in_src & ~in_tgt).sum().alias("missing_in_target"),
            (~in_src & in_tgt).sum().alias("missing_in_source"),
            *[expr.sum().alias(f"__diff_{idx}") for idx, (_, _, _, expr) in enumerate(col_specs)],
        ).row(0)
        matched_count, missing_in_target_count, missing_in_source_count = count_row[:3]
        col_counts = [int(v or 0) for v in count_row[3:]]

        if missing_in_target_count:
            self._append_missing_records(
                joined,
                in_src & ~in_tgt,
                "missing_in_target",
                "present",
                "missing",
                mismatches,
            )
        if missing_in_source_count:
            self._append_missing_records(
                joined,
                ~in_src & in_tgt,
                "missing_in_source",
                "missing",
                "present",
                mismatches,
            )

        value_mismatch_count = sum(col_counts)
        value_counts_by_column = {
            str(col): count
            for (col, _, _, _), count in zip(col_specs, col_counts)
            if count
        }
        key_count = len(self._key_columns)
        for (col, src_col, tgt_col, mismatch_expr), col_count in zip(col_specs, col_counts):
            remaining = self._mismatch_row_limit - len(mismatches)
            if remaining <= 0:
                break
            if col_count == 0:
                continue
            record_cols = self._key_columns + [src_col, tgt_col]
            for row in joined.filter(mismatch_expr).select(record_cols).head(remaining).iter_rows(named=False):
                key_values = dict(zip(self._key_columns, row[:key_count]))
                mismatches.append(MismatchRecord(
                    key_values=key_values,
                    column_name=col,
                    source_value=row[key_count],
                    target_value=row[key_count + 1],
                    mismatch_type="value_diff",
                ))

        return BackendCompareResult(
            matched_count=int(matched_count),
            missing_in_target_count=int(missing_in_target_count),
            missing_in_source_count=int(missing_in_source_count),
            value_mismatch_count=value_mismatch_count,
            mismatches=mismatches,
            mismatch_summary=build_mismatch_summary(
                int(missing_in_target_count),
                int(missing_in_source_count),
                value_mismatch_count,
                value_counts_by_column,
                {str(col): int(matched_count) for col in value_cols},
            ),
        )

    def _count_blank_key_pairs(self, src, tgt) -> int:
        blank = pl.any_horizontal([pl.col(key).is_null() for key in self._key_columns])
        groups = [side.filter(blank).group_by(self._key_columns).agg(pl.len().alias("__rows__")) for side in (src, tgt)]
        if not all(group.height for group in groups):
            return 0
        both = groups[0].join(groups[1], on=self._key_columns, suffix="_tgt", **{_BLANK_KEYS_PAIR: True})
        return int((both["__rows__"].cast(pl.Float64) * both["__rows___tgt"].cast(pl.Float64)).sum())

    def _align_key_types(self, src, tgt):
        """Give int and float join keys one type, because a Polars join refuses the
        pair where a pandas merge accepts it. The same key commonly loads as int on
        one side and float on the other: a NUMERIC column arrives as Decimal and is
        normalised to float64, and a key column holding NULLs loads as float64.
        """
        for key in self._key_columns:
            src_type, tgt_type = src.schema[key], tgt.schema[key]
            if src_type.is_integer() and tgt_type.is_float():
                float_side = tgt[key]
            elif src_type.is_float() and tgt_type.is_integer():
                float_side = src[key]
            else:
                continue
            common = pl.Int64 if self._holds_only_whole_numbers(float_side) else pl.Float64
            src = src.with_columns(pl.col(key).cast(common))
            tgt = tgt.with_columns(pl.col(key).cast(common))
        return src, tgt

    @staticmethod
    def _holds_only_whole_numbers(series) -> bool:
        """Casting to float instead would merge int keys above 2**53 into one value,
        so a float column is read as int whenever that loses nothing."""
        values = series.drop_nulls()
        return bool(((values == values.floor()) & (values.abs() < 2.0**63)).all())

    def _append_missing_records(
        self,
        joined,
        mask,
        mismatch_type: str,
        source_value: str,
        target_value: str,
        mismatches: list[MismatchRecord],
    ) -> None:
        remaining = self._mismatch_row_limit - len(mismatches)
        if remaining <= 0:
            return
        for row in joined.filter(mask).select(self._key_columns).head(remaining).iter_rows(named=True):
            mismatches.append(MismatchRecord(
                key_values={k: row[k] for k in self._key_columns},
                column_name="<row>",
                source_value=source_value,
                target_value=target_value,
                mismatch_type=mismatch_type,
            ))

    def _value_mismatch_expr(
        self,
        col: str,
        src_col: str,
        tgt_col: str,
        source_series: pd.Series,
        target_series: pd.Series,
    ):
        s = pl.col(src_col)
        t = pl.col(tgt_col)
        src_null = s.is_null()
        tgt_null = t.is_null()
        both_null = src_null & tgt_null
        neither_null = ~src_null & ~tgt_null
        tol = self._column_tolerances.get(col, self._float_tolerance)

        if (
            (
                pd.api.types.is_datetime64_any_dtype(source_series)
                or pd.api.types.is_datetime64_any_dtype(target_series)
            )
            and self._datetime_tolerance.total_seconds() > 0
        ):
            tol_us = int(self._datetime_tolerance.total_seconds() * 1_000_000)
            val_eq = ((s - t).abs() <= pl.duration(microseconds=tol_us)).fill_null(False)
        elif pd.api.types.is_float_dtype(source_series) or pd.api.types.is_float_dtype(target_series):
            val_eq = (
                (s.cast(pl.Float64, strict=False) - t.cast(pl.Float64, strict=False)).abs() <= tol
            ).fill_null(False)
        elif self._can_compare_exactly(source_series, target_series):
            val_eq = (s == t).fill_null(False)
        elif self._string_like(source_series) and self._string_like(target_series):
            val_eq = (
                s.cast(pl.Utf8, strict=False) == t.cast(pl.Utf8, strict=False)
            ).fill_null(False)
        else:
            val_eq = pl.lit(False)

        return ~((both_null & pl.lit(self._null_equals_null)) | (neither_null & val_eq))

    @staticmethod
    def _can_compare_exactly(source_series: pd.Series, target_series: pd.Series) -> bool:
        return (
            source_series.dtype == target_series.dtype
            or (
                pd.api.types.is_numeric_dtype(source_series)
                and pd.api.types.is_numeric_dtype(target_series)
            )
        )

    @staticmethod
    def _string_like(series: pd.Series) -> bool:
        return pd.api.types.is_object_dtype(series) or pd.api.types.is_string_dtype(series)

    def _values_match(self, a, b, is_float: bool, is_dt: bool = False, tolerance: float | None = None) -> bool:
        return values_match(
            a,
            b,
            is_float=is_float,
            is_datetime=is_dt,
            null_equals_null=self._null_equals_null,
            float_tolerance=tolerance if tolerance is not None else self._float_tolerance,
            datetime_tolerance=self._datetime_tolerance,
        )
