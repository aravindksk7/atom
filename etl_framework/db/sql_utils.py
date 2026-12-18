from __future__ import annotations

import re
from typing import Iterable


MUTATING_SQL_KEYWORDS = frozenset({
    "insert", "update", "delete", "drop", "alter", "truncate", "merge",
    "create", "replace", "grant", "revoke", "exec", "execute", "call",
})

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$#@]*$")
_BRACKET_SAFE_RE = re.compile(r"^[\w ]+$", re.UNICODE)
_BRACKETED_NAME_RE = re.compile(r"\[[\w ]+\]")
_DOLLAR_QUOTE_RE = re.compile(r"\$(?:[^\W\d]\w*)?\$")


def strip_trailing_semicolon(sql: str) -> str:
    return sql.strip().rstrip(";").strip()


def _without_comments(sql: str, backslash_escapes: bool = False) -> str:
    """Single left-to-right scan: literals become ``''``, comments become a space.

    Quoted identifiers ("x", [x]) are blanked the same way so a ``--`` inside
    them is not mistaken for a comment that hides a following statement.
    """
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch in ("'", '"', "["):
            close = "]" if ch == "[" else ch
            j = i + 1
            while j < n:
                if backslash_escapes and ch == "'" and sql[j] == "\\":
                    j += 2  # Postgres E'...' style: backslash escapes the next char
                    continue
                if sql[j] == close:
                    if close != "]" and j + 1 < n and sql[j + 1] == close:
                        j += 2  # doubled quote is an escape
                        continue
                    break
                j += 1
            out.append("''" if ch == "'" else '""')
            i = j + 1
        elif sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j == -1 else j
            out.append(" ")
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            i = n if j == -1 else j + 2
            out.append(" ")
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _without_postgres_comments(sql: str) -> str:
    """``_without_comments`` for PostgreSQL, where more can hide a statement:
    ``$tag$`` strings, nested comments, and ``[`` as an array rather than a quote.

    Every generic query is read this way too, so ``[name]`` is still blanked: it
    is a column name on SQL Server and cannot hold a statement on either.
    """
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        before = sql[i - 1] if i else " "
        in_word = before.isalnum() or before in "_$"
        if ch in ("'", '"'):
            escapes = ch == "'" and before in "eE" and not (i > 1 and (sql[i - 2].isalnum() or sql[i - 2] in "_$"))
            j = i + 1
            while j < n:
                if escapes and sql[j] == "\\":
                    j += 2
                elif sql[j] != ch:
                    j += 1
                elif sql.startswith(ch, j + 1):
                    j += 2  # doubled quote is an escape
                else:
                    break
            out.append(ch * 2)
            i = j + 1
        elif ch == "$" and not in_word and (tag := _DOLLAR_QUOTE_RE.match(sql, i)):
            end = sql.find(tag[0], tag.end())
            out.append("''")
            i = n if end == -1 else end + len(tag[0])
        elif ch == "[" and (name := _BRACKETED_NAME_RE.match(sql, i)):
            out.append('""')
            i = name.end()
        elif sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j == -1 else j
            out.append(" ")
        elif sql.startswith("/*", i):
            depth, i = 1, i + 2
            while i < n and depth:
                if sql.startswith("/*", i):
                    depth, i = depth + 1, i + 2
                elif sql.startswith("*/", i):
                    depth, i = depth - 1, i + 2
                else:
                    i += 1
            out.append(" ")
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _without_bigquery_comments(sql: str) -> str:
    """``_without_comments`` for GoogleSQL, whose rules differ enough to hide a
    statement from the generic scan: ``#`` comments, triple-quoted strings,
    backtick identifiers, and ``[`` as an array rather than a quote.

    Returns "" (not read-only) for anything unterminated or ambiguous.
    """
    sql = sql.replace("\r\n", "\n")
    if "\r" in sql:
        return ""  # a lone CR may or may not end a comment
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch in ("'", '"', "`"):
            quote = ch * 3 if ch != "`" and sql.startswith(ch * 3, i) else ch
            j = i + len(quote)
            while j < n and not sql.startswith(quote, j):
                if sql[j] == "\n" and len(quote) == 1:
                    return ""
                # Raw strings too: a backslash keeps the next quote from closing.
                j += 2 if sql[j] == "\\" else 1
            if j >= n:
                return ""
            out.append(" " if ch == "`" else "''")
            i = j + len(quote)
        elif ch == "#" or sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j == -1 else j
            out.append(" ")
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            if j == -1:
                return ""
            i = j + 2
            out.append(" ")
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def is_read_only_sql(sql: str, dialect: str = "") -> bool:
    if dialect == "bigquery":
        # REPLACE only reads here: a function, and SELECT * REPLACE (...).
        # CREATE OR REPLACE is still refused for its CREATE.
        return _read_only_after_cleaning(
            _without_bigquery_comments(sql), MUTATING_SQL_KEYWORDS - {"replace"},
        )
    # Dialects disagree on what is a literal or a comment (a backslash escapes a
    # quote in Postgres E'..' but not on SQL Server), so every reading must be read-only.
    return all(_read_only_after_cleaning(text) for text in (
        _without_comments(sql),
        _without_comments(sql, backslash_escapes=True),
        _without_postgres_comments(sql),
    ))


def _read_only_after_cleaning(text: str, blocked: frozenset[str] = MUTATING_SQL_KEYWORDS) -> bool:
    cleaned = strip_trailing_semicolon(text).strip()
    if not cleaned:
        return False
    if ";" in cleaned:
        return False
    tokens = [token.lower() for token in re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*\b", cleaned)]
    if not tokens:
        return False
    if tokens[0] not in {"select", "with"}:
        return False
    return not any(token in blocked for token in tokens)


def reject_mutating_sql(sql: str, dialect: str = "") -> str:
    if not is_read_only_sql(sql, dialect):
        raise ValueError("SQL must be a single read-only SELECT or WITH query")
    return strip_trailing_semicolon(sql)


def validate_identifier(identifier: str) -> str:
    if not _IDENTIFIER_RE.fullmatch(identifier):
        raise ValueError(f"Invalid SQL identifier: {identifier!r}")
    return identifier


def validate_identifiers(identifiers: Iterable[str]) -> list[str]:
    return [validate_identifier(identifier) for identifier in identifiers]


def quote_identifier(identifier: str, dialect: str = "sqlserver") -> str:
    d = dialect.lower()
    if d in {"sqlserver", "mssql"}:
        cleaned = identifier.strip()
        if not _BRACKET_SAFE_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid SQL identifier: {identifier!r}")
        return f"[{cleaned}]"
    validate_identifier(identifier)
    if d == "mysql":
        return f"`{identifier}`"
    return '"' + identifier.replace('"', '""') + '"'


def wrap_query(sql: str, alias: str = "q") -> str:
    validate_identifier(alias)
    return f"({reject_mutating_sql(sql)}) AS {quote_identifier(alias, 'ansi')}"
