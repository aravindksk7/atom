from __future__ import annotations

import re
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from api.schemas import JobDefinition
from api.services.variable_types import resolve_date_expression
from etl_framework.repository.repository import ConfigRepository, CustomVariableRepository

_PLACEHOLDER_RE = re.compile(
    r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?::\s*([^{}]+?)\s*)?\}\}"
)


def resolve_variables(
    db: Session,
    config_id: int | None,
    overrides: dict[str, str] | None = None,
) -> dict[str, str]:
    """Merge global default -> per-Config override -> launch override, then
    evaluate any 'today'/'today+N'/'today-N' date value to a concrete ISO
    date. Call this once per run (not once per job) so every job in a
    sequence sees identical values, even across a midnight boundary."""
    global_vars = CustomVariableRepository(db).list()
    global_names = {v.name for v in global_vars}
    var_types = {v.name: v.var_type for v in global_vars}

    resolved: dict[str, str] = {
        v.name: v.default_value for v in global_vars if v.default_value is not None
    }

    # A blank/empty-string override (config-level or launch-level) is treated
    # as "no override for this run" and falls through to the next-lower-
    # priority value rather than being stored as "" -- this is intentional,
    # mirroring how a blank `default_value` is normalized to None elsewhere
    # in this feature (see CustomVariableCreate/Update in api/schemas.py).
    # Do not change `and value` to a presence check (`name in cfg_overrides`)
    # without re-reading the design spec's blank-means-inherit policy.
    if config_id is not None:
        cfg = ConfigRepository(db).get(config_id)
        cfg_overrides = (cfg.config_json or {}).get("variables", {}) if cfg is not None else {}
        for name, value in cfg_overrides.items():
            if name in global_names and value:
                resolved[name] = str(value)

    for name, value in (overrides or {}).items():
        if name in global_names and value:
            resolved[name] = str(value)

    for name in list(resolved):
        if var_types.get(name) == "date":
            resolved[name] = resolve_date_expression(str(resolved[name]))

    return resolved


def _substitute_text(text: str, variables: dict[str, str]) -> str:
    def _replace(match: re.Match) -> str:
        value = variables.get(match.group(1))
        if value is None:
            return match.group(0)
        fmt = match.group(2)
        if fmt is None:
            return value
        try:
            return date.fromisoformat(value).strftime(fmt)
        except ValueError:
            return match.group(0)
    return _PLACEHOLDER_RE.sub(_replace, text)


def _substitute_value(value: Any, variables: dict[str, str]) -> Any:
    if isinstance(value, str):
        return _substitute_text(value, variables)
    if isinstance(value, dict):
        return {k: _substitute_value(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [_substitute_value(v, variables) for v in value]
    return value


def substitute_in_job(job: JobDefinition, variables: dict[str, str]) -> JobDefinition:
    """Return a copy of `job` with every {{name}} in `query` and every string
    leaf inside `params` (dicts/lists walked recursively) replaced by its
    resolved value. An unresolved placeholder (e.g. a typo'd name) is left
    verbatim rather than raising."""
    if not variables:
        return job
    return job.model_copy(update={
        "query": _substitute_text(job.query, variables),
        "params": _substitute_value(job.params, variables),
    })


def substitute_in_params(params: dict, variables: dict[str, str]) -> dict:
    """Return ``params`` with every ``{{name}}`` / ``{{name:fmt}}`` replaced (nested values
    included). Used where a route has params but no JobDefinition (e.g. file-mapping preview)."""
    if not variables:
        return params
    return _substitute_value(params, variables)
