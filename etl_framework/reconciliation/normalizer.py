import re
import logging
from decimal import Decimal

import numpy as np
import pandas as pd

logger = logging.getLogger("etl_framework.reconciliation.normalizer")

_UUID_PATTERN = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}"
    r"-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


class TypeNormalizer:
    """Normalises SQL Server type edge cases before DataFrame comparison."""

    def normalize(self, df: pd.DataFrame, changed: dict[str, str] | None = None) -> pd.DataFrame:
        """``changed``, when given, receives the columns whose values no longer
        read as the source delivered them, with what they held: ``datetime``,
        ``decimal`` or ``uuid``."""
        df = df.copy(deep=False)
        columns = df.columns
        df.columns = range(len(columns))  # by position: a name can stand for several columns
        for position, col in enumerate(columns):
            before = df[position]
            after = self._normalize_column(before, col)
            if changed is not None and after is not before:
                if pd.api.types.is_datetime64_any_dtype(after):
                    changed[str(col)] = "datetime"
                else:
                    changed[str(col)] = "decimal" if pd.api.types.is_float_dtype(after) else "uuid"
            df[position] = after
        df.columns = columns
        return df

    def _normalize_column(self, series: pd.Series, col_name: str) -> pd.Series:
        # datetime: unify all to UTC
        if pd.api.types.is_datetime64_any_dtype(series):
            dtype = series.dtype
            if hasattr(dtype, "tz") and dtype.tz is not None:
                series = series.dt.tz_convert("UTC")
            else:
                series = series.dt.tz_localize("UTC")
            logger.debug("Normalized datetime column '%s' to UTC", col_name)
            return series

        # By position: a label can stand for several rows.
        present = series.notna().to_numpy()
        if not present.any():
            return series
        first_val = series.iloc[int(present.argmax())]

        # Decimal objects → float64
        if isinstance(first_val, Decimal):
            arr = np.fromiter(
                (
                    np.nan if (x is None or _is_nan(x) or (isinstance(x, Decimal) and x.is_nan())) else float(x)
                    for x in series
                ),
                dtype=np.float64,
                count=len(series),
            )
            logger.debug("Normalized Decimal column '%s' to float64", col_name)
            return pd.Series(arr, index=series.index, name=series.name)

        # String/object dtype: check for UUIDs and normalise to uppercase
        # pandas 3.x uses StringDtype ('str') instead of object for string columns;
        # is_object_dtype returns False there, so we check is_string_dtype as well.
        if pd.api.types.is_object_dtype(series) or pd.api.types.is_string_dtype(series):
            if isinstance(first_val, str) and _looks_like_uuid(first_val):
                series = series.str.upper()
                logger.debug("Normalized UUID column '%s' to uppercase", col_name)
            return series

        return series


def _is_nan(val: object) -> bool:
    try:
        return isinstance(val, float) and np.isnan(val)
    except (TypeError, ValueError):
        return False


def _looks_like_uuid(s: str) -> bool:
    return bool(_UUID_PATTERN.match(s))
