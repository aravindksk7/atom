# etl_framework/reconciliation/file_mapping.py
"""Shared file discovery, pairing, and result-aggregation for multi-file
(1:M / M:N) reconciliation jobs.

This module owns the file-mapping logic that ``api/schemas.py``,
``etl_framework/runner/job_validation.py``, and ``api/services/run_executor.py``
all need, so those three call sites share one implementation instead of each
re-deriving the same "source_mode" file-path rules (see the architecture doc
in docs/superpowers/plans/2026-07-22-multi-file-reconciliation-architecture.md
for why that triplication existed before this module).
"""
from __future__ import annotations

import dataclasses
import difflib
import json
import os
import re
import stat
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence
from urllib.parse import quote, urlparse

import pandas as pd

from etl_framework.reconciliation.models import MismatchRecord, ReconciliationResult
from etl_framework.reconciliation.pass_rules import merge_summaries
from etl_framework.runner.state import TestStatus
from etl_framework.utils.logging import get_logger

logger = get_logger("reconciliation.file_mapping")

_TOKEN_RE = re.compile(r"\{(?P<name>[a-zA-Z_][a-zA-Z0-9_]*)(?::(?P<spec>[^}]*))?\}")

_STRFTIME_DIGIT_WIDTH = {"%Y": 4, "%m": 2, "%d": 2, "%H": 2, "%M": 2, "%S": 2}

_TOKEN_SPEC_REGEX_PREFIX = "regex("


def _custom_spec_to_regex(token_name: str, spec: str) -> str:
    if not spec.startswith(_TOKEN_SPEC_REGEX_PREFIX) or not spec.endswith(")"):
        return ""
    inner = spec[len(_TOKEN_SPEC_REGEX_PREFIX):-1]
    if not inner:
        raise ValueError(f"file pattern token '{token_name}' has empty regex")
    try:
        re.compile(inner)
    except re.error as exc:
        raise ValueError(
            f"file pattern token '{token_name}' has invalid regex: {exc}"
        ) from exc
    if "(?P<" in inner:
        raise ValueError(
            f"file pattern token '{token_name}' custom regex must not define named groups"
        )
    return inner


def _spec_to_regex(spec: str | None, token_name: str) -> str:
    if not spec:
        return r"[^_./\\]+"
    builtins = {
        "num": r"\d+",
        "number": r"\d+",
        "alpha": r"[A-Za-z]+",
        "alnum": r"[A-Za-z0-9]+",
        "any": r"[^/\\]+",
    }
    if spec in builtins:
        return builtins[spec]
    custom = _custom_spec_to_regex(token_name, spec)
    if custom:
        return custom
    out: list[str] = []
    i = 0
    while i < len(spec):
        two = spec[i:i + 2]
        if two in _STRFTIME_DIGIT_WIDTH:
            out.append(r"\d{%d}" % _STRFTIME_DIGIT_WIDTH[two])
            i += 2
        else:
            out.append(re.escape(spec[i]))
            i += 1
    return "".join(out)


def _find_regex_spec_end(pattern: str, spec_start: int) -> int | None:
    i = spec_start + len(_TOKEN_SPEC_REGEX_PREFIX)
    depth = 1
    in_char_class = False
    escaped = False
    while i < len(pattern):
        ch = pattern[i]
        if escaped:
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == "[":
            in_char_class = True
        elif ch == "]" and in_char_class:
            in_char_class = False
        elif not in_char_class:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return i + 1
        i += 1
    return None


def _find_token_end(pattern: str, spec_start: int) -> int | None:
    if pattern.startswith(_TOKEN_SPEC_REGEX_PREFIX, spec_start):
        regex_end = _find_regex_spec_end(pattern, spec_start)
        if regex_end is None or regex_end >= len(pattern) or pattern[regex_end] != "}":
            return None
        return regex_end + 1
    end = pattern.find("}", spec_start)
    if end == -1:
        return None
    return end + 1


def _glob_segment_to_regex(segment: str) -> str:
    """Translate bare glob characters (``*``, ``?``) outside any ``{token}``
    into regex, escaping everything else literally."""
    out: list[str] = []
    for ch in segment:
        if ch == "*":
            out.append(".*")
        elif ch == "?":
            out.append(".")
        else:
            out.append(re.escape(ch))
    return "".join(out)


def compile_token_pattern(pattern: str) -> re.Pattern[str]:
    """Compile a filename pattern into a named-group regex.

    Two placeholder kinds are supported and may be mixed:
    - ``{token}`` / ``{token:%Y%m%d}`` -- a named capture group used for
      pairing (see ``pair_files``). ``%Y``/``%m``/``%d``/``%H``/``%M``/``%S``
      in the spec become fixed-width digit groups; any other spec text is
      matched literally.
    - bare ``*`` / ``?`` -- plain glob wildcards, for patterns that need
      dynamic discovery but no pairing key (see ``FileMappingSpec``).
    """
    regex_parts: list[str] = []
    pos = 0
    while pos < len(pattern):
        match = _TOKEN_RE.search(pattern, pos)
        if match is None:
            break
        token_end = _find_token_end(pattern, match.start("spec")) if match.group("spec") is not None else match.end()
        if token_end is None:
            spec = match.group("spec")
            if spec and spec.startswith(_TOKEN_SPEC_REGEX_PREFIX):
                name = match.group("name")
                raise ValueError(f"file pattern token '{name}' has invalid regex")
            break
        regex_parts.append(_glob_segment_to_regex(pattern[pos:match.start()]))
        name = match.group("name")
        spec = pattern[match.start("spec"):token_end - 1] if match.group("spec") is not None else None
        regex_parts.append(f"(?P<{name}>{_spec_to_regex(spec, name)})")
        pos = token_end
    regex_parts.append(_glob_segment_to_regex(pattern[pos:]))
    return re.compile("^" + "".join(regex_parts) + "$")


@dataclass(frozen=True)
class DiscoveredFile:
    path: str
    file_name: str
    tokens: dict[str, str]


# Deepest directory level a recursive discovery will descend to. Guards against
# pathological or cyclic trees (e.g. an SFTP server exposing a directory loop).
_MAX_RECURSION_DEPTH = 20


def _raise_walk_error(exc: OSError) -> None:
    raise exc


def discover_local_files(root: Path, pattern: str, *, recursive: bool = False) -> list[DiscoveredFile]:
    """Match files under ``root`` against ``pattern``. By default only files
    directly under ``root`` are considered; ``recursive=True`` also walks
    subfolders (up to ``_MAX_RECURSION_DEPTH`` levels). Subdirectories that
    resolve outside ``root`` (symlinks, Windows junctions) are not entered.
    An unreadable or missing ``root`` raises ``OSError``, as in the
    non-recursive case. ``pattern`` always matches the basename.

    ``root`` must already be a trusted, resolved directory -- callers outside
    this module (e.g. ``RunExecutor``) are responsible for allow-listing it
    first (see ``api.services.file_source.resolve_allowed_path``), the same
    way every other file-backed job resolves paths today.
    """
    regex = compile_token_pattern(pattern)
    root = Path(root)
    if recursive:
        root_resolved = root.resolve()
        candidates: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(root, onerror=_raise_walk_error):
            dirnames[:] = [
                d for d in dirnames
                if (Path(dirpath) / d).resolve().is_relative_to(root_resolved)
            ]
            depth = len(Path(dirpath).relative_to(root).parts)
            if depth >= _MAX_RECURSION_DEPTH and dirnames:
                logger.warning(
                    "Recursive discovery under %s stopped at the %d-level depth cap; deeper folders were skipped",
                    root,
                    _MAX_RECURSION_DEPTH,
                )
                dirnames[:] = []
            candidates.extend(Path(dirpath) / name for name in filenames)
        candidates.sort(key=str)
    else:
        candidates = sorted(root.iterdir())
    discovered: list[DiscoveredFile] = []
    for candidate in candidates:
        if not candidate.is_file():
            continue
        match = regex.match(candidate.name)
        if match is None:
            continue
        discovered.append(DiscoveredFile(
            path=str(candidate),
            file_name=candidate.name,
            tokens=match.groupdict(),
        ))
    return discovered


def _parse_bucket_root(root: str, scheme: str) -> tuple[str, str]:
    parsed = urlparse(root)
    if parsed.scheme != scheme or not parsed.netloc:
        label = "S3" if scheme == "s3" else "GCS"
        raise ValueError(f"{label} file source root must be {scheme}://bucket/prefix")
    prefix = parsed.path.lstrip("/")
    if prefix and not prefix.endswith("/"):
        prefix += "/"
    return parsed.netloc, prefix


def _discover_object_files(
    items: Iterable[dict[str, Any]],
    *,
    scheme: str,
    bucket: str,
    prefix: str,
    root: str,
    pattern: str,
    recursive: bool = False,
) -> list[DiscoveredFile]:
    regex = compile_token_pattern(pattern)
    discovered: list[DiscoveredFile] = []
    depth_cap_hit = False
    for item in items:
        key = str(item.get("Key") or "")
        if not key or key.endswith("/"):
            continue
        relative = key[len(prefix):] if prefix and key.startswith(prefix) else key
        if "/" in relative and not recursive:
            continue
        if relative.count("/") > _MAX_RECURSION_DEPTH:
            if not depth_cap_hit:
                depth_cap_hit = True
                logger.warning(
                    "Recursive discovery under %s stopped at the %d-level depth cap; deeper keys were skipped",
                    root,
                    _MAX_RECURSION_DEPTH,
                )
            continue
        file_name = Path(relative).name
        match = regex.match(file_name)
        if match is None:
            continue
        discovered.append(DiscoveredFile(
            path=f"{scheme}://{bucket}/{quote(key, safe='/')}",
            file_name=file_name,
            tokens=match.groupdict(),
        ))
    return sorted(discovered, key=lambda f: f.path)


def discover_s3_files(client: Any, root: str, pattern: str, *, recursive: bool = False) -> list[DiscoveredFile]:
    """Discover S3 objects under ``root`` whose basename matches ``pattern``.
    By default only objects directly under the prefix are considered;
    ``recursive=True`` also includes nested keys (up to ``_MAX_RECURSION_DEPTH``
    levels). ``root`` must be ``s3://bucket/prefix``; callers own client
    construction and credentials so tests can inject a fake client without
    requiring boto3.
    """
    bucket, prefix = _parse_bucket_root(root, "s3")
    paginator = client.get_paginator("list_objects_v2")
    items = (
        item
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix)
        for item in (page.get("Contents", []) or [])
    )
    return _discover_object_files(
        items, scheme="s3", bucket=bucket, prefix=prefix, root=root, pattern=pattern, recursive=recursive,
    )


def discover_gcs_files(client: Any, root: str, pattern: str, *, recursive: bool = False) -> list[DiscoveredFile]:
    """Discover Cloud Storage objects under ``root`` whose basename matches
    ``pattern``. By default only objects directly under the prefix are
    considered; ``recursive=True`` also includes nested keys (up to
    ``_MAX_RECURSION_DEPTH`` levels). ``root`` must be ``gs://bucket/prefix``.
    """
    bucket, prefix = _parse_bucket_root(root, "gs")
    return _discover_object_files(
        client.list_objects(bucket, prefix),
        scheme="gs",
        bucket=bucket,
        prefix=prefix,
        root=root,
        pattern=pattern,
        recursive=recursive,
    )


def discover_sftp_files(client: Any, root: str, pattern: str, *, recursive: bool = False) -> list[DiscoveredFile]:
    """Discover regular files under an SFTP directory. By default only files
    directly under ``root`` are considered; ``recursive=True`` also walks
    subdirectories (up to ``_MAX_RECURSION_DEPTH`` levels). Callers own client
    construction and credentials so tests can inject a fake client without
    requiring paramiko.
    """
    regex = compile_token_pattern(pattern)
    root_path = root.rstrip("/") or "/"
    discovered: list[DiscoveredFile] = []

    def _walk(directory: str, depth: int) -> None:
        for item in client.listdir_attr(directory):
            file_name = str(getattr(item, "filename", ""))
            mode = getattr(item, "st_mode", 0)
            path = f"{directory}/{file_name}" if directory != "/" else f"/{file_name}"
            if recursive and mode and stat.S_ISDIR(mode):
                if depth < _MAX_RECURSION_DEPTH:
                    _walk(path, depth + 1)
                else:
                    logger.warning(
                        "Recursive discovery under %s stopped at the %d-level depth cap; %s was not entered",
                        root,
                        _MAX_RECURSION_DEPTH,
                        path,
                    )
                continue
            if mode and not stat.S_ISREG(mode):
                continue
            match = regex.match(file_name)
            if match is None:
                continue
            discovered.append(DiscoveredFile(path=path, file_name=file_name, tokens=match.groupdict()))

    _walk(root_path, 0)
    return sorted(discovered, key=lambda f: f.path)


def discover_crushftp_files(client: Any, root: str, pattern: str, *, recursive: bool = False) -> list[DiscoveredFile]:
    """Discover files under a CrushFTP directory over its HTTP API. Same
    contract as ``discover_sftp_files``; ``client`` is an
    ``api.services.crushftp_client.CrushFtpHttpClient`` (or a test double with
    the same ``list``). A file's path comes from the listing itself, since the
    server may answer for a different directory than the one asked for (an
    account with a single virtual folder gets that folder for ``/``).
    """
    regex = compile_token_pattern(pattern)
    discovered: list[DiscoveredFile] = []

    def _walk(directory: str, depth: int) -> None:
        for entry in client.list(directory):
            if entry.is_dir:
                if not recursive:
                    continue
                if depth < _MAX_RECURSION_DEPTH:
                    _walk(entry.path, depth + 1)
                else:
                    logger.warning(
                        "Recursive discovery under %s stopped at the %d-level depth cap; %s was not entered",
                        root,
                        _MAX_RECURSION_DEPTH,
                        entry.path,
                    )
                continue
            match = regex.match(entry.name)
            if match is None:
                continue
            discovered.append(DiscoveredFile(path=entry.path, file_name=entry.name, tokens=match.groupdict()))

    _walk(root.rstrip("/") or "/", 0)
    return sorted(discovered, key=lambda f: f.path)


@dataclass(frozen=True)
class FileGroup:
    key: tuple[str, ...]
    files: list[DiscoveredFile]


@dataclass(frozen=True)
class FilePair:
    key: tuple[str, ...]
    source: FileGroup
    target: FileGroup


@dataclass(frozen=True)
class FileMappingResult:
    match_on: tuple[str, ...]
    pairs: list[FilePair]
    unmatched_sources: list[FileGroup]
    unmatched_targets: list[FileGroup]


def _group_by_key(
    files: list[DiscoveredFile], match_on: Sequence[str]
) -> dict[tuple[str, ...], FileGroup]:
    buckets: dict[tuple[str, ...], list[DiscoveredFile]] = {}
    for discovered in files:
        try:
            key = tuple(discovered.tokens[name] for name in match_on)
        except KeyError as exc:
            raise ValueError(
                f"file '{discovered.file_name}' matched the pattern but is "
                f"missing match_on token {exc}"
            ) from exc
        buckets.setdefault(key, []).append(discovered)
    return {
        key: FileGroup(key=key, files=sorted(group, key=lambda d: d.file_name))
        for key, group in buckets.items()
    }


def pair_files(
    source_files: list[DiscoveredFile],
    target_files: list[DiscoveredFile],
    match_on: Sequence[str],
) -> FileMappingResult:
    """Group each side's discovered files by the values of ``match_on``
    tokens, then join the two sides on that key. A key present on both
    sides becomes one ``FilePair`` (possibly many files per side, if several
    shards share a key); a key present on only one side is reported as
    unmatched. An empty ``match_on`` collapses every discovered file on a
    side into a single group (key ``()``), for patterns that need dynamic
    discovery but no pairing key at all.
    """
    source_groups = _group_by_key(source_files, match_on)
    target_groups = _group_by_key(target_files, match_on)

    pairs: list[FilePair] = []
    unmatched_sources: list[FileGroup] = []
    unmatched_targets: list[FileGroup] = []

    for key in sorted(set(source_groups) | set(target_groups)):
        source_group = source_groups.get(key)
        target_group = target_groups.get(key)
        if source_group is not None and target_group is not None:
            pairs.append(FilePair(key=key, source=source_group, target=target_group))
        elif source_group is not None:
            unmatched_sources.append(source_group)
        else:
            assert target_group is not None
            unmatched_targets.append(target_group)

    return FileMappingResult(
        match_on=tuple(match_on),
        pairs=pairs,
        unmatched_sources=unmatched_sources,
        unmatched_targets=unmatched_targets,
    )


@dataclass(frozen=True)
class FileSourceSpec:
    kind: str
    root: str
    pattern: str
    readiness: "ReadinessSpec | None" = None
    credentials_ref: str | None = None
    recursive: bool = False


@dataclass(frozen=True)
class FileMappingSpec:
    strategy: str
    match_on: tuple[str, ...]
    source: FileSourceSpec
    target: FileSourceSpec
    unmatched_policy: str = "fail"
    automated: "AutomatedMappingSpec | None" = None
    filters: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_params(cls, params: dict[str, Any]) -> "FileMappingSpec":
        raw = params.get("file_mapping")
        if not isinstance(raw, dict):
            raise ValueError(
                "multi_file reconciliation jobs require a 'file_mapping' object in params"
            )
        strategy = raw.get("strategy", "explicit")
        if strategy not in ("explicit", "automated"):
            raise ValueError(
                f"file_mapping.strategy '{strategy}' is not supported yet; "
                "'explicit' and 'automated' are implemented"
            )
        match_on = tuple(raw.get("match_on") or [])
        source = _parse_file_source(raw.get("source"), "source")
        target = _parse_file_source(raw.get("target"), "target")
        unmatched_policy = raw.get("unmatched_policy", "fail")
        if unmatched_policy not in ("fail", "warn", "ignore"):
            raise ValueError(
                "file_mapping.unmatched_policy must be 'fail', 'warn', or "
                f"'ignore', got {unmatched_policy!r}"
            )
        automated = (
            _parse_automated_mapping(raw.get("automated_mapping"))
            if strategy == "automated"
            else None
        )
        if strategy == "explicit" and not match_on:
            # An empty match_on collapses every discovered file on a side into
            # one group (see pair_files), producing a single aggregate pair
            # instead of one per file set. That is a legitimate mode for
            # tokenless glob patterns -- "compare this bucket against that
            # one" -- so it stays allowed there. But a pattern that declares
            # {tokens} and then keys on none of them is a contradiction: the
            # tokens exist precisely to pair on. Left unchecked it silently
            # reports one row for N files, with no unmatched groups to hint
            # at why (both sides share the same empty key).
            shared_tokens = sorted(
                set(compile_token_pattern(source.pattern).groupindex)
                & set(compile_token_pattern(target.pattern).groupindex)
            )
            if shared_tokens:
                raise ValueError(
                    "file_mapping.match_on is required when strategy is "
                    "'explicit' and the patterns declare tokens; otherwise "
                    "every file collapses into a single pair. Available on "
                    f"both sides: {', '.join(shared_tokens)}"
                )
        raw_filters = raw.get("filters") or {}
        if not isinstance(raw_filters, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in raw_filters.items()
        ):
            raise ValueError("file_mapping.filters must be an object of token name -> text value")
        if raw_filters:
            declared = set(compile_token_pattern(source.pattern).groupindex) & set(
                compile_token_pattern(target.pattern).groupindex
            )
            unknown = sorted(set(raw_filters) - declared)
            if unknown:
                raise ValueError(
                    "file_mapping.filters names token(s) not declared in both patterns: "
                    + ", ".join(unknown)
                )
        return cls(
            strategy=strategy,
            match_on=match_on,
            source=source,
            target=target,
            unmatched_policy=unmatched_policy,
            automated=automated,
            filters=dict(raw_filters),
        )


_SMB_HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.\-]{0,253}[A-Za-z0-9])?$")


def valid_smb_host(host: str) -> bool:
    return bool(_SMB_HOST_RE.fullmatch(host.strip()))


def parse_unc_root(root: str) -> tuple[str, str]:
    """Split a UNC path (``\\\\server\\share`` or ``\\\\server\\share\\sub\\path``)
    into its server and share segments. Accepts ``/`` as well as ``\\`` as a
    separator and strips whitespace around each segment. Raises ``ValueError``
    for anything that isn't a well-formed UNC path with at least a server and
    a share, or whose server segment isn't a valid host name -- used both to
    validate an ``smb`` location's root and to build the
    ``net use \\\\server\\share`` resource for it."""
    if not root.startswith("\\\\"):
        raise ValueError(f"SMB root must be a UNC path (\\\\server\\share\\...): {root!r}")
    parts = re.split(r"[\\/]+", root[2:])
    if len(parts) < 2 or not parts[0].strip() or not parts[1].strip():
        raise ValueError(f"SMB root must include both a server and a share: {root!r}")
    server, share = parts[0].strip(), parts[1].strip()
    if not valid_smb_host(server):
        raise ValueError(f"SMB root's server segment is not a valid host name: {root!r}")
    return server, share


def _parse_file_source(raw: Any, side: str) -> FileSourceSpec:
    if not isinstance(raw, dict):
        raise ValueError(
            f"file_mapping.{side} requires an object with 'kind', 'root', and 'pattern'"
        )
    kind = raw.get("kind", "local")
    if kind not in {"local", "s3", "sftp", "smb", "crushftp", "gcs"}:
        raise ValueError(
            f"file_mapping.{side}.kind '{kind}' is not supported yet; "
            "supported kinds are 'local', 's3', 'sftp', 'smb', 'crushftp', and 'gcs'"
        )
    root = raw.get("root")
    pattern = raw.get("pattern")
    if not root or not pattern:
        raise ValueError(f"file_mapping.{side} requires both 'root' and 'pattern'")
    readiness = _parse_readiness(raw.get("readiness"), side)
    credentials_ref = raw.get("credentials_ref")
    recursive = raw.get("recursive", False)
    if not isinstance(recursive, bool):
        raise ValueError(f"file_mapping.{side}.recursive must be true or false")
    return FileSourceSpec(
        kind=kind,
        root=root,
        pattern=pattern,
        readiness=readiness,
        credentials_ref=str(credentials_ref) if credentials_ref else None,
        recursive=recursive,
    )


def apply_filters(files: list[DiscoveredFile], filters: Mapping[str, str]) -> list[DiscoveredFile]:
    """Keep files whose captured token equals the filter value. Called at run time, after
    ``{{variable}}`` placeholders in the job params were substituted."""
    if not filters:
        return files
    for name, value in filters.items():
        if "{{" in value:
            raise ValueError(
                f"file_mapping.filters['{name}'] still contains an unresolved variable: {value}"
            )
    return [f for f in files if all(f.tokens.get(name) == value for name, value in filters.items())]


def _group_summary(group: FileGroup, match_on: tuple[str, ...]) -> dict[str, Any]:
    return {
        "key": dict(zip(match_on, group.key)),
        "files": [f.file_name for f in group.files],
    }


def aggregate_reconciliation_results(
    job_name: str,
    mapping: FileMappingResult,
    pair_results: list[ReconciliationResult],
) -> ReconciliationResult:
    """Roll a list of per-pair ``ReconciliationResult``s (one per
    ``mapping.pairs`` entry, in the same order) up into a single aggregate
    result, the same shape ``RunExecutor`` already persists as one
    ``TestResult`` row per job. The per-pair breakdown -- and the unmatched
    groups from ``mapping`` -- are embedded in ``mismatch_summary`` so no
    database migration or change to any existing report consumer is needed
    in this phase.
    """
    if len(pair_results) != len(mapping.pairs):
        raise ValueError(
            f"aggregate_reconciliation_results requires one result per mapped "
            f"pair, got {len(pair_results)} results for {len(mapping.pairs)} pairs"
        )

    all_mismatches: list[MismatchRecord] = []
    pair_summaries: list[dict[str, Any]] = []
    pairs_passed = 0
    pairs_errored = 0
    # Consumers read these from the summary, the same as for a single-file
    # result: column stats, the report charts and the Differences column filter.
    by_column: dict[str, int] = {}
    compared_rows_by_column: dict[str, int] = {}
    info_difference_total = 0
    for pair, result in zip(mapping.pairs, pair_results):
        pair_summary = result.mismatch_summary if isinstance(result.mismatch_summary, dict) else {}
        pair_profile = pair_summary.get("profile")
        info_difference_total += int(((pair_profile or {}).get("info_differences") or {}).get("total", 0) or 0)
        for totals, summary_key in (
            (by_column, "by_column"),
            (compared_rows_by_column, "compared_rows_by_column"),
        ):
            for column, count in (pair_summary.get(summary_key) or {}).items():
                totals[column] = totals.get(column, 0) + int(count or 0)
        if mapping.match_on:
            pair_key = dict(zip(mapping.match_on, pair.key))
        else:
            pair_key = {
                "source_file": pair.source.files[0].file_name if pair.source.files else None,
                "target_file": pair.target.files[0].file_name if pair.target.files else None,
            }
        for mismatch in result.mismatches:
            all_mismatches.append(dataclasses.replace(
                mismatch,
                key_values={**mismatch.key_values, "__pair__": pair_key},
            ))
        if result.status == TestStatus.PASSED:
            pairs_passed += 1
        elif result.status == TestStatus.ERROR:
            pairs_errored += 1
        error_message = (
            result.mismatch_summary.get("error")
            if isinstance(result.mismatch_summary, dict)
            else None
        )
        pair_summaries.append({
            "key": pair_key,
            "status": result.status.value,
            "error": error_message,
            "source_files": [f.file_name for f in pair.source.files],
            "target_files": [f.file_name for f in pair.target.files],
            "source_row_count": result.source_row_count,
            "target_row_count": result.target_row_count,
            "matched_count": result.matched_count,
            "missing_in_target_count": result.missing_in_target_count,
            "missing_in_source_count": result.missing_in_source_count,
            "value_mismatch_count": result.value_mismatch_count,
            "source_artifact_path": (
                result.mismatch_summary.get("pair_source_artifact_path")
                if isinstance(result.mismatch_summary, dict)
                else None
            ),
            "target_artifact_path": (
                result.mismatch_summary.get("pair_target_artifact_path")
                if isinstance(result.mismatch_summary, dict)
                else None
            ),
            "profile": pair_profile,
            "rule_passed_count": int((pair_summary.get("pass_rules") or {}).get("total_passed", 0) or 0),
        })

    pass_rules = merge_summaries(
        r.mismatch_summary.get("pass_rules") for r in pair_results if isinstance(r.mismatch_summary, dict)
    )
    total_pairs = len(mapping.pairs)
    total_source_files = sum(len(p.source.files) for p in mapping.pairs)
    total_target_files = sum(len(p.target.files) for p in mapping.pairs)

    if pairs_errored:
        overall_status = TestStatus.ERROR
    elif pairs_passed == total_pairs:
        overall_status = TestStatus.PASSED
    else:
        overall_status = TestStatus.FAILED

    return ReconciliationResult(
        query_name=job_name,
        source_env=pair_results[0].source_env if pair_results else "",
        target_env=pair_results[0].target_env if pair_results else "",
        source_row_count=sum(r.source_row_count for r in pair_results),
        target_row_count=sum(r.target_row_count for r in pair_results),
        matched_count=sum(r.matched_count for r in pair_results),
        missing_in_target_count=sum(r.missing_in_target_count for r in pair_results),
        missing_in_source_count=sum(r.missing_in_source_count for r in pair_results),
        value_mismatch_count=sum(r.value_mismatch_count for r in pair_results),
        mismatches=all_mismatches,
        status=overall_status,
        executed_at=min((r.executed_at for r in pair_results), default=datetime.now(timezone.utc)),
        duration_seconds=sum(r.duration_seconds for r in pair_results),
        mismatch_summary={
            "file_pairs": pair_summaries,
            "unmatched_sources": [_group_summary(g, mapping.match_on) for g in mapping.unmatched_sources],
            "unmatched_targets": [_group_summary(g, mapping.match_on) for g in mapping.unmatched_targets],
            "pairs_total": total_pairs,
            "pairs_passed": pairs_passed,
            "pairs_failed": total_pairs - pairs_passed - pairs_errored,
            "pairs_errored": pairs_errored,
            "by_column": by_column,
            "compared_rows_by_column": compared_rows_by_column,
            "info_difference_total": info_difference_total,
            **({"pass_rules": pass_rules} if pass_rules is not None else {}),
        },
        source_file_name=f"{total_source_files} file(s) across {total_pairs} pair(s)",
        target_file_name=f"{total_target_files} file(s) across {total_pairs} pair(s)",
    )


def _filename_similarity(source_name: str, target_name: str) -> float:
    """Compare two filenames by their stem (name minus extension) using
    ``difflib``'s ratio, so ``sales_east_20260101.csv`` and
    ``financials_east_20260101.dat`` score higher than two unrelated names,
    regardless of extension.
    """
    source_stem = Path(source_name).stem
    target_stem = Path(target_name).stem
    return difflib.SequenceMatcher(None, source_stem, target_stem).ratio()


def _column_signature_similarity(source_columns: Sequence[str], target_columns: Sequence[str]) -> float:
    """Jaccard similarity of two column-name sets. Two schemas with no
    columns at all are considered a perfect match (there's nothing to
    disagree on); otherwise |intersection| / |union|.
    """
    source_set = set(source_columns)
    target_set = set(target_columns)
    if not source_set and not target_set:
        return 1.0
    union = source_set | target_set
    if not union:
        return 1.0
    return len(source_set & target_set) / len(union)


def _row_count_ratio(source_rows: int, target_rows: int) -> float:
    """Ratio of the smaller row count to the larger, in [0, 1]. Two empty
    datasets are considered a perfect match.
    """
    if source_rows == 0 and target_rows == 0:
        return 1.0
    return min(source_rows, target_rows) / max(source_rows, target_rows)


KNOWN_SIMILARITY_SIGNALS: tuple[str, ...] = ("filename_tokens", "column_signature", "row_count_ratio")


def _combined_similarity(signal_scores: dict[str, float], signals: Sequence[str]) -> float:
    """Average the named ``signals`` out of ``signal_scores`` (which always
    carries all of ``KNOWN_SIMILARITY_SIGNALS`` -- ``signals`` just selects
    which ones count toward the final score, so the manifest can still show
    every signal even when only some are configured to matter).
    """
    selected = [signal_scores[name] for name in signals]
    return sum(selected) / len(selected)


@dataclass(frozen=True)
class AutomatedMappingSpec:
    similarity_threshold: float = 0.7
    signals: tuple[str, ...] = KNOWN_SIMILARITY_SIGNALS


def _parse_automated_mapping(raw: Any) -> AutomatedMappingSpec:
    if raw is None:
        return AutomatedMappingSpec()
    if not isinstance(raw, dict):
        raise ValueError("file_mapping.automated_mapping must be an object")
    threshold = raw.get("similarity_threshold", 0.7)
    if not isinstance(threshold, (int, float)) or isinstance(threshold, bool) or not (0.0 <= threshold <= 1.0):
        raise ValueError(
            "file_mapping.automated_mapping.similarity_threshold must be a "
            f"number between 0.0 and 1.0, got {threshold!r}"
        )
    signals = tuple(raw.get("signals") or KNOWN_SIMILARITY_SIGNALS)
    unknown = [name for name in signals if name not in KNOWN_SIMILARITY_SIGNALS]
    if unknown:
        raise ValueError(
            f"file_mapping.automated_mapping.signals has unknown signal(s): {unknown}"
        )
    if not signals:
        raise ValueError("file_mapping.automated_mapping.signals must not be empty")
    return AutomatedMappingSpec(similarity_threshold=float(threshold), signals=signals)


@dataclass(frozen=True)
class SimilarityScore:
    source: DiscoveredFile
    target: DiscoveredFile
    score: float
    signal_scores: dict[str, float]


def pair_files_automated(
    source_files: list[DiscoveredFile],
    source_frames: dict[str, pd.DataFrame],
    target_files: list[DiscoveredFile],
    target_frames: dict[str, pd.DataFrame],
    automated: AutomatedMappingSpec,
) -> tuple[FileMappingResult, list[SimilarityScore]]:
    """Guess source-to-target file pairs by structural similarity instead of
    shared key tokens. Every source file is scored against every target file
    using ``automated.signals``; candidates are matched greedily from the
    highest combined score down, each file used at most once, stopping once
    the remaining best candidate scores below ``automated.similarity_threshold``.

    Unlike ``pair_files``, this always produces single-file ``FileGroup``s
    (one file per side per pair) -- guessing which *shards* belong together
    from structural similarity alone is not attempted in this phase; use
    ``strategy: "explicit"`` with ``match_on`` for shard collapsing.
    """
    candidates: list[SimilarityScore] = []
    for source_file in source_files:
        source_df = source_frames[source_file.path]
        for target_file in target_files:
            target_df = target_frames[target_file.path]
            signal_scores = {
                "filename_tokens": _filename_similarity(source_file.file_name, target_file.file_name),
                "column_signature": _column_signature_similarity(
                    list(source_df.columns), list(target_df.columns)
                ),
                "row_count_ratio": _row_count_ratio(len(source_df), len(target_df)),
            }
            combined = _combined_similarity(signal_scores, automated.signals)
            candidates.append(SimilarityScore(
                source=source_file, target=target_file, score=combined, signal_scores=signal_scores,
            ))

    candidates.sort(key=lambda c: (-c.score, c.source.file_name, c.target.file_name))

    used_sources: set[str] = set()
    used_targets: set[str] = set()
    pairs: list[FilePair] = []
    scores: list[SimilarityScore] = []
    for candidate in candidates:
        if candidate.score < automated.similarity_threshold:
            break
        if candidate.source.path in used_sources or candidate.target.path in used_targets:
            continue
        used_sources.add(candidate.source.path)
        used_targets.add(candidate.target.path)
        pairs.append(FilePair(
            key=(candidate.source.file_name, candidate.target.file_name),
            source=FileGroup(key=(candidate.source.file_name,), files=[candidate.source]),
            target=FileGroup(key=(candidate.target.file_name,), files=[candidate.target]),
        ))
        scores.append(candidate)

    unmatched_sources = [
        FileGroup(key=(f.file_name,), files=[f]) for f in source_files if f.path not in used_sources
    ]
    unmatched_targets = [
        FileGroup(key=(f.file_name,), files=[f]) for f in target_files if f.path not in used_targets
    ]

    return FileMappingResult(
        match_on=(),
        pairs=pairs,
        unmatched_sources=unmatched_sources,
        unmatched_targets=unmatched_targets,
    ), scores


class FileMappingManifestWriter:
    """Writes a lineage artifact recording every file-mapping decision for
    one multi_file job execution -- which files were discovered, how they
    were paired (and with what similarity score, for automated matches), and
    which groups were left unmatched. Mirrors the existing
    ``etl_framework.reporting.metrics.MetricsWriter`` pattern (a small class
    holding an output path, with a single ``write`` method).
    """

    def __init__(self, output_path: str) -> None:
        self._output_path = output_path

    def write(
        self,
        run_id: str,
        job_name: str,
        spec: FileMappingSpec,
        mapping: FileMappingResult,
        similarity_scores: list[SimilarityScore] | None,
    ) -> None:
        parent = os.path.dirname(self._output_path)
        if parent:
            os.makedirs(parent, exist_ok=True)

        scores_by_pair_key = (
            {(s.source.path, s.target.path): s for s in similarity_scores}
            if similarity_scores is not None
            else {}
        )

        pairs_payload = []
        for pair in mapping.pairs:
            score = None
            if pair.source.files and pair.target.files:
                score = scores_by_pair_key.get((pair.source.files[0].path, pair.target.files[0].path))
            pairs_payload.append({
                "mapping_method": spec.strategy,
                "similarity_score": score.score if score is not None else None,
                "signal_scores": score.signal_scores if score is not None else None,
                "source_files": [f.file_name for f in pair.source.files],
                "target_files": [f.file_name for f in pair.target.files],
            })

        payload = {
            "run_id": run_id,
            "job_name": job_name,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "strategy": spec.strategy,
            "match_on": list(mapping.match_on),
            "pairs": pairs_payload,
            "unmatched_sources": [_group_summary(g, mapping.match_on) for g in mapping.unmatched_sources],
            "unmatched_targets": [_group_summary(g, mapping.match_on) for g in mapping.unmatched_targets],
        }

        with open(self._output_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)

        logger.info(
            "File mapping manifest written to %s (%d pair(s), %d unmatched source group(s), %d unmatched target group(s))",
            self._output_path, len(mapping.pairs), len(mapping.unmatched_sources), len(mapping.unmatched_targets),
        )


@dataclass(frozen=True)
class ReadinessSpec:
    expected_count: int
    poll_interval_seconds: float = 5.0
    timeout_seconds: float = 300.0


def _parse_readiness(raw: Any, side: str) -> "ReadinessSpec | None":
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError(f"file_mapping.{side}.readiness must be an object")
    expected_count = raw.get("expected_count")
    if not isinstance(expected_count, int) or isinstance(expected_count, bool) or expected_count < 1:
        raise ValueError(f"file_mapping.{side}.readiness.expected_count must be a positive integer")
    poll_interval = raw.get("poll_interval_seconds", 5.0)
    if not isinstance(poll_interval, (int, float)) or isinstance(poll_interval, bool) or poll_interval <= 0:
        raise ValueError(f"file_mapping.{side}.readiness.poll_interval_seconds must be a positive number")
    timeout = raw.get("timeout_seconds", 300.0)
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
        raise ValueError(f"file_mapping.{side}.readiness.timeout_seconds must be a positive number")
    return ReadinessSpec(
        expected_count=int(expected_count),
        poll_interval_seconds=float(poll_interval),
        timeout_seconds=float(timeout),
    )


def wait_for_ready_files(
    discover: Callable[[], list[DiscoveredFile]],
    readiness: ReadinessSpec,
    sleep: Callable[[float], None] = time.sleep,
) -> list[DiscoveredFile]:
    """Poll ``discover`` until it returns at least ``readiness.expected_count``
    files, or raise ``TimeoutError`` once ``readiness.timeout_seconds`` has
    elapsed. For a local root a live process is still actively writing into
    (e.g. several files spooled by one DB job), this avoids pairing/comparing
    against a partial write. ``sleep`` is injectable for tests; production
    callers use the real ``time.sleep``.
    """
    waited = 0.0
    discovered = discover()
    while len(discovered) < readiness.expected_count:
        if waited >= readiness.timeout_seconds:
            raise TimeoutError(
                f"only {len(discovered)} of {readiness.expected_count} expected file(s) "
                f"appeared within {readiness.timeout_seconds}s"
            )
        sleep(readiness.poll_interval_seconds)
        waited += readiness.poll_interval_seconds
        discovered = discover()
    return discovered


class FileWatchTimeout(TimeoutError):
    """Raised by wait_for_watched_file when no match was found before
    max_tries was exhausted or the current time passed window_end."""

    def __init__(self, message: str, tries: int, elapsed_seconds: float) -> None:
        super().__init__(message)
        self.tries = tries
        self.elapsed_seconds = elapsed_seconds


@dataclass(frozen=True)
class WatchSpec:
    poll_interval_seconds: float = 30.0
    max_tries: int | None = None
    window_start: str | None = None   # "HH:MM" (recurring) or ISO datetime (one-shot)
    window_end: str | None = None     # "HH:MM" (recurring) or ISO datetime (one-shot)
    content_text: str | None = None
    content_is_regex: bool = False

    def __post_init__(self) -> None:
        if self.max_tries is None and not self.window_end:
            raise ValueError(
                "WatchSpec requires max_tries and/or window_end -- an unbounded watch is not allowed"
            )
        if self.poll_interval_seconds <= 0:
            raise ValueError("WatchSpec.poll_interval_seconds must be a positive number")
        if self.max_tries is not None and (
            not isinstance(self.max_tries, int) or isinstance(self.max_tries, bool) or self.max_tries < 1
        ):
            raise ValueError("WatchSpec.max_tries must be a positive integer")


@dataclass(frozen=True)
class WatchResult:
    file: DiscoveredFile
    tries: int
    elapsed_seconds: float
    matched_snippet: str | None = None


_CONTENT_SNIPPET_LENGTH = 200


def _resolve_window_bound(value: str | None, reference: datetime) -> datetime | None:
    """"HH:MM" resolves against `reference`'s own date (recurring window);
    anything else is parsed as a full ISO datetime (one-shot window)."""
    if value is None:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        pass
    hour_str, sep, minute_str = value.partition(":")
    if not sep:
        raise ValueError(f"invalid time window value: {value!r}; expected 'HH:MM' or an ISO datetime")
    try:
        hour, minute = int(hour_str), int(minute_str)
    except ValueError as exc:
        raise ValueError(f"invalid time window value: {value!r}; expected 'HH:MM' or an ISO datetime") from exc
    return reference.replace(hour=hour, minute=minute, second=0, microsecond=0)


def wait_for_watched_file(
    discover: Callable[[], list[DiscoveredFile]],
    spec: WatchSpec,
    read_text: Callable[["DiscoveredFile"], str] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> WatchResult:
    """Poll `discover()` until a candidate matches (filtered by `spec.content_text`
    via `read_text`, when given), or raise FileWatchTimeout once `spec.max_tries`
    is exhausted or `now()` passes `spec.window_end`. If `spec.window_start` is in
    the future, sleeps until it before the first `discover()` call. `sleep`/`now`
    are injectable for tests; production callers use the real clock.
    """
    start_now = now()
    window_start = _resolve_window_bound(spec.window_start, start_now)
    window_end = _resolve_window_bound(spec.window_end, start_now)

    if window_start is not None and start_now < window_start:
        sleep((window_start - start_now).total_seconds())

    content_regex = re.compile(spec.content_text) if (spec.content_text and spec.content_is_regex) else None
    tries = 0

    while True:
        current = now()
        if window_end is not None and current > window_end:
            raise FileWatchTimeout(
                f"no matching file found before window_end ({spec.window_end}) after {tries} attempt(s)",
                tries=tries,
                elapsed_seconds=(current - start_now).total_seconds(),
            )
        tries += 1
        for candidate in discover():
            if spec.content_text is None:
                return WatchResult(candidate, tries, (now() - start_now).total_seconds())
            if read_text is None:
                raise ValueError("content_text match requires a read_text callable")
            text = read_text(candidate)
            matched = content_regex.search(text) if content_regex is not None else spec.content_text in text
            if matched:
                snippet = text[:_CONTENT_SNIPPET_LENGTH]
                return WatchResult(candidate, tries, (now() - start_now).total_seconds(), matched_snippet=snippet)
        if spec.max_tries is not None and tries >= spec.max_tries:
            raise FileWatchTimeout(
                f"no matching file found after {tries} attempt(s) (max_tries={spec.max_tries})",
                tries=tries,
                elapsed_seconds=(now() - start_now).total_seconds(),
            )
        sleep(spec.poll_interval_seconds)
