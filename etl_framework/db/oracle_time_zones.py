"""Makes Oracle return zoned timestamps in UTC.

The driver drops the offset: 03:00 +02:00 and 03:00 +00:00 both arrive as
03:00. It returns WITH LOCAL TIME ZONE values in the database's zone, and fails
on named zones such as Europe/Paris. Only the database can convert them.
"""
from __future__ import annotations

import logging
import re

from sqlalchemy import text

logger = logging.getLogger("etl_framework.db.oracle_time_zones")

_ZONED = {"DB_TYPE_TIMESTAMP_TZ", "DB_TYPE_TIMESTAMP_LTZ"}
_QUERY = re.compile(r"(?:\s|\(|--[^\n]*(?:\n|$)|/\*.*?\*/)*(?:SELECT|WITH)\b", re.IGNORECASE | re.DOTALL)


def is_query(sql: str) -> bool:
    """Whether ``sql`` only reads. Parsing can already run other statements."""
    return _QUERY.match(sql) is not None


def in_utc(conn, query: str) -> str:
    """``query`` with its zoned timestamps converted to UTC, on a SQLAlchemy
    connection. Unchanged for other databases and for queries without any."""
    if conn.dialect.name != "oracle" or not is_query(query):
        return query
    try:
        with conn.connection.driver_connection.cursor() as cursor:
            cursor.parse(str(text(query).compile(dialect=conn.dialect)))
            described = cursor.description or []
    except Exception as exc:  # running the query reports what is wrong with it
        logger.debug("The columns of an Oracle query could not be read: %s", exc)
        return query
    if not any(d[1].name in _ZONED for d in described):
        return query
    cells = []
    for number, column in enumerate(described):
        cell = f"atom_c{number}"
        if column[1].name in _ZONED:
            cell = f"SYS_EXTRACT_UTC(CAST({cell} AS TIMESTAMP(9) WITH TIME ZONE))"
        name = column[0].replace(":", r"\:")  # not a parameter
        cells.append(f'{cell} AS "{name}"')
    # Names by position, because a query may return one name twice.
    names = ", ".join(f"atom_c{number}" for number in range(len(described)))
    return f"WITH atom_zoned ({names}) AS (\n{query}\n) SELECT {', '.join(cells)} FROM atom_zoned"
