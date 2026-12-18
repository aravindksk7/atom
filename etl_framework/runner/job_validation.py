from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any

from pydantic import ValidationError

from api.schemas import BOCompareRequest, MatrixCompareRequest, ReconFileCompareRequest, SQLCompareRequest
from etl_framework.assertions.comparators import validate_assertion


class ValidationSeverity(str, Enum):
    ERROR = "error"
    WARNING = "warning"


@dataclass(frozen=True)
class ValidationIssue:
    field: str
    message: str
    severity: ValidationSeverity = ValidationSeverity.ERROR


S3_FORMATS = {"csv", "json", "parquet", "orc"}


def _params(job: Any) -> dict[str, Any]:
    if isinstance(job, dict):
        return dict(job.get("params") or {})
    return dict(getattr(job, "params", {}) or {})


def _job_type(job: Any) -> str:
    if isinstance(job, dict):
        return str(job.get("job_type") or "reconciliation")
    return str(getattr(job, "job_type", "reconciliation"))


def _has_config_ref(params: dict[str, Any]) -> bool:
    return bool(params.get("config_id") or params.get("config"))


def _require_non_empty(params: dict[str, Any], field: str, issues: list[ValidationIssue], label: str = "S3") -> None:
    if not params.get(field):
        issues.append(ValidationIssue(f"params.{field}", f"{label} jobs require '{field}' in params"))


def _require_glue_non_empty(params: dict[str, Any], field: str, issues: list[ValidationIssue]) -> None:
    if not params.get(field):
        issues.append(ValidationIssue(f"params.{field}", f"aws_glue_catalog_compare jobs require '{field}' in params"))


def _non_negative_int(params: dict[str, Any], field: str, issues: list[ValidationIssue]) -> int | None:
    if field not in params or params.get(field) in (None, ""):
        return None
    try:
        value = int(params[field])
    except (TypeError, ValueError):
        issues.append(ValidationIssue(f"params.{field}", f"{field} must be a non-negative integer"))
        return None
    if value < 0:
        issues.append(ValidationIssue(f"params.{field}", f"{field} must be a non-negative integer"))
        return None
    return value


def _positive_int(params: dict[str, Any], field: str, issues: list[ValidationIssue]) -> int | None:
    if field not in params or params.get(field) in (None, ""):
        return None
    try:
        value = int(params[field])
    except (TypeError, ValueError):
        issues.append(ValidationIssue(f"params.{field}", f"{field} must be a positive integer"))
        return None
    if value <= 0:
        issues.append(ValidationIssue(f"params.{field}", f"{field} must be a positive integer"))
        return None
    return value


def _validate_store_common(
    params: dict[str, Any], issues: list[ValidationIssue], fields: tuple[str, ...], label: str = "S3"
) -> None:
    if not _has_config_ref(params):
        issues.append(ValidationIssue("params.config_id", f"{label} jobs require 'config_id' or 'config' in params"))
    for field in fields:
        _require_non_empty(params, field, issues, label=label)


def _validate_s3_format(params: dict[str, Any], issues: list[ValidationIssue]) -> None:
    fmt = params.get("fmt")
    if fmt not in S3_FORMATS:
        issues.append(ValidationIssue("params.fmt", "fmt must be one of csv, json, parquet, or orc"))


def _validate_store_row_count(params: dict[str, Any], issues: list[ValidationIssue], label: str = "S3") -> None:
    _validate_store_common(params, issues, ("bucket", "key"), label=label)
    _validate_s3_format(params, issues)
    min_rows = _non_negative_int(params, "min_rows", issues)
    max_rows = _non_negative_int(params, "max_rows", issues)
    if min_rows is not None and max_rows is not None and min_rows > max_rows:
        issues.append(ValidationIssue("params.min_rows", "min_rows must be less than or equal to max_rows"))


def _validate_store_format_validation(params: dict[str, Any], issues: list[ValidationIssue], label: str = "S3") -> None:
    _validate_store_common(params, issues, ("bucket", "key"), label=label)
    _validate_s3_format(params, issues)
    expected_schema = params.get("expected_schema")
    if expected_schema is not None:
        if not isinstance(expected_schema, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in expected_schema.items()):
            issues.append(ValidationIssue("params.expected_schema", "expected_schema must map column names to type strings"))


def _validate_store_partition_check(params: dict[str, Any], issues: list[ValidationIssue], label: str = "S3") -> None:
    _validate_store_common(params, issues, ("bucket", "prefix"), label=label)
    _non_negative_int(params, "min_partitions", issues)
    expected_columns = params.get("expected_columns")
    if expected_columns is not None:
        if not isinstance(expected_columns, list) or not expected_columns or not all(isinstance(v, str) and v for v in expected_columns):
            issues.append(ValidationIssue("params.expected_columns", "expected_columns must be a non-empty list of strings"))


def _validate_glue_catalog_compare(params: dict[str, Any], issues: list[ValidationIssue]) -> None:
    if not _has_config_ref(params):
        issues.append(ValidationIssue("params.config_id", "aws_glue_catalog_compare jobs require 'config_id' or 'config' in params"))
    for field in ("source_database", "source_table", "target_database", "target_table"):
        _require_glue_non_empty(params, field, issues)
    for field in ("compare_location", "compare_formats", "compare_partitions"):
        if field in params and not isinstance(params.get(field), bool):
            issues.append(ValidationIssue(f"params.{field}", f"{field} must be a boolean"))


GLUE_JOB_EXPECTED_STATUSES = {None, "SUCCEEDED", "FAILED", "STOPPED", "TIMEOUT", "ERROR"}


def _validate_aws_glue_job_run(params: dict[str, Any], issues: list[ValidationIssue]) -> None:
    if not _has_config_ref(params):
        issues.append(ValidationIssue("params.config_id", "aws_glue_job_run jobs require 'config_id' or 'config' in params"))
    if not params.get("job_name"):
        issues.append(ValidationIssue("params.job_name", "aws_glue_job_run jobs require 'job_name' in params"))
    if params.get("expected_status") not in GLUE_JOB_EXPECTED_STATUSES:
        issues.append(ValidationIssue("params.expected_status", "expected_status must be SUCCEEDED, FAILED, STOPPED, TIMEOUT, or ERROR"))
    if "arguments" in params and not isinstance(params.get("arguments"), dict):
        issues.append(ValidationIssue("params.arguments", "arguments must be a dict"))
    _positive_int(params, "max_attempts", issues)
    if "poll_interval_seconds" in params:
        try:
            if float(params["poll_interval_seconds"]) <= 0:
                issues.append(ValidationIssue("params.poll_interval_seconds", "poll_interval_seconds must be a positive number"))
        except (TypeError, ValueError):
            issues.append(ValidationIssue("params.poll_interval_seconds", "poll_interval_seconds must be a positive number"))


def _validate_metric_assertions(params: dict[str, Any], issues: list[ValidationIssue]) -> None:
    if "metric_assertions" not in params:
        return
    metric_assertions = params.get("metric_assertions")
    if not isinstance(metric_assertions, dict):
        issues.append(ValidationIssue("params.metric_assertions", "metric_assertions must be an object"))
        return
    for path, raw_assertion in metric_assertions.items():
        for error in validate_assertion(path, raw_assertion):
            issues.append(ValidationIssue(f"params.metric_assertions.{path}", error))


def _validate_aws_athena_query(params: dict[str, Any], issues: list[ValidationIssue]) -> None:
    if not _has_config_ref(params):
        issues.append(ValidationIssue("params.config_id", "Athena jobs require 'config_id' or 'config' in params"))
    for field in ("query", "output_location"):
        if not params.get(field):
            issues.append(ValidationIssue(f"params.{field}", f"Athena jobs require '{field}' in params"))
    min_rows = _non_negative_int(params, "min_rows", issues)
    max_rows_assert = _non_negative_int(params, "max_rows_assert", issues)
    _non_negative_int(params, "max_rows", issues)
    _positive_int(params, "max_attempts", issues)
    if "poll_interval_seconds" in params:
        try:
            if float(params["poll_interval_seconds"]) < 0:
                issues.append(ValidationIssue("params.poll_interval_seconds", "poll_interval_seconds must be non-negative"))
        except (TypeError, ValueError):
            issues.append(ValidationIssue("params.poll_interval_seconds", "poll_interval_seconds must be non-negative"))
    if min_rows is not None and max_rows_assert is not None and min_rows > max_rows_assert:
        issues.append(ValidationIssue("params.min_rows", "min_rows must be less than or equal to max_rows_assert"))
    if params.get("expected_status") not in (None, "SUCCEEDED", "FAILED", "CANCELLED"):
        issues.append(ValidationIssue("params.expected_status", "expected_status must be SUCCEEDED, FAILED, or CANCELLED"))
    _validate_metric_assertions(params, issues)


def _validate_bigquery_query(params: dict[str, Any], issues: list[ValidationIssue]) -> None:
    from etl_framework.db.sql_utils import is_read_only_sql
    from etl_framework.gcp.bigquery import validate_maximum_bytes_billed

    if not _has_config_ref(params):
        issues.append(ValidationIssue("params.config_id", "BigQuery jobs require 'config_id' or 'config' in params"))
    query = params.get("query")
    if not query:
        issues.append(ValidationIssue("params.query", "BigQuery jobs require 'query' in params"))
    elif not is_read_only_sql(str(query), dialect="bigquery"):
        issues.append(ValidationIssue("params.query", "BigQuery query must be a single read-only SELECT or WITH query"))
    min_rows = _non_negative_int(params, "min_rows", issues)
    max_rows_assert = _non_negative_int(params, "max_rows_assert", issues)
    _non_negative_int(params, "max_rows", issues)
    if min_rows is not None and max_rows_assert is not None and min_rows > max_rows_assert:
        issues.append(ValidationIssue("params.min_rows", "min_rows must be less than or equal to max_rows_assert"))
    if "maximum_bytes_billed" in params and params.get("maximum_bytes_billed") not in (None, ""):
        try:
            validate_maximum_bytes_billed(params["maximum_bytes_billed"])
        except ValueError as exc:
            issues.append(ValidationIssue("params.maximum_bytes_billed", str(exc)))
    if "timeout_seconds" in params and params.get("timeout_seconds") not in (None, ""):
        raw_timeout = params["timeout_seconds"]
        try:
            if isinstance(raw_timeout, bool) or float(raw_timeout) <= 0:
                issues.append(ValidationIssue("params.timeout_seconds", "timeout_seconds must be a positive number"))
        except (TypeError, ValueError):
            issues.append(ValidationIssue("params.timeout_seconds", "timeout_seconds must be a positive number"))
    if params.get("expected_status") not in (None, "SUCCEEDED", "FAILED"):
        issues.append(ValidationIssue("params.expected_status", "expected_status must be SUCCEEDED or FAILED"))
    _validate_metric_assertions(params, issues)


AIRFLOW_TASK_STATES = {"success", "failed", "skipped", "upstream_failed", "running", "queued"}


def _validate_airflow_dag_run(params: dict[str, Any], issues: list[ValidationIssue]) -> None:
    if not _has_config_ref(params):
        issues.append(ValidationIssue("params.config_id", "airflow_dag_run jobs require 'config_id' or 'config' in params"))
    if not params.get("dag_id"):
        issues.append(ValidationIssue("params.dag_id", "airflow_dag_run jobs require 'dag_id' in params"))
    if params.get("expected_status") not in (None, "success", "failed"):
        issues.append(ValidationIssue("params.expected_status", "expected_status must be None, 'success', or 'failed'"))
    if "conf" in params and not isinstance(params.get("conf"), dict):
        issues.append(ValidationIssue("params.conf", "conf must be an object"))
    _positive_int(params, "max_attempts", issues)
    if "poll_interval_seconds" in params:
        try:
            if float(params["poll_interval_seconds"]) <= 0:
                issues.append(ValidationIssue("params.poll_interval_seconds", "poll_interval_seconds must be a positive number"))
        except (TypeError, ValueError):
            issues.append(ValidationIssue("params.poll_interval_seconds", "poll_interval_seconds must be a positive number"))
    if "task_assertions" in params:
        task_assertions = params.get("task_assertions")
        if not isinstance(task_assertions, dict):
            issues.append(ValidationIssue("params.task_assertions", "task_assertions must map task ids to expected states"))
        else:
            for task_id, expected in task_assertions.items():
                if not isinstance(expected, str) or expected not in AIRFLOW_TASK_STATES:
                    issues.append(ValidationIssue(
                        f"params.task_assertions.{task_id}",
                        "task_assertions values must be one of success, failed, skipped, upstream_failed, running, queued",
                    ))


def _validate_file_watcher(params: dict[str, Any], issues: list[ValidationIssue]) -> None:
    location = params.get("location")
    if not isinstance(location, dict):
        issues.append(ValidationIssue("params.location", "file_watcher jobs require a 'location' object in params"))
        location = {}
    kind = location.get("kind")
    if kind not in ("local", "s3", "sftp", "scp", "smb", "crushftp", "gcs"):
        issues.append(ValidationIssue(
            "params.location.kind", "file_watcher location.kind must be 'local', 's3', 'sftp', 'scp', 'smb', 'crushftp', or 'gcs'",
        ))
    if not location.get("root"):
        issues.append(ValidationIssue("params.location.root", "file_watcher location requires 'root'"))
    if not location.get("pattern"):
        issues.append(ValidationIssue("params.location.pattern", "file_watcher location requires 'pattern'"))
    if kind in ("s3", "sftp", "scp", "smb", "crushftp", "gcs") and not location.get("credentials_ref"):
        issues.append(ValidationIssue(
            "params.location.credentials_ref",
            f"file_watcher location.kind '{kind}' requires 'credentials_ref'",
        ))
    max_tries = params.get("max_tries")
    if max_tries is None and not params.get("window_end"):
        issues.append(ValidationIssue(
            "params", "file_watcher jobs require 'max_tries' and/or 'window_end' -- an unbounded watch is not allowed",
        ))
    if isinstance(max_tries, bool):
        issues.append(ValidationIssue("params.max_tries", "max_tries must be a positive integer"))
    elif max_tries is not None and not isinstance(max_tries, int):
        issues.append(ValidationIssue("params.max_tries", "max_tries must be a positive integer"))
    elif max_tries is not None:
        _positive_int(params, "max_tries", issues)
    if "poll_interval_seconds" in params:
        try:
            positive_poll_interval = float(params["poll_interval_seconds"]) > 0
        except (TypeError, ValueError):
            positive_poll_interval = False
        if not positive_poll_interval:
            issues.append(ValidationIssue("params.poll_interval_seconds", "poll_interval_seconds must be a positive number"))
    content_match = params.get("content_match")
    if content_match is not None and (not isinstance(content_match, dict) or not content_match.get("text")):
        issues.append(ValidationIssue("params.content_match", "file_watcher content_match, if given, requires a 'text' field"))


def _validate_file_transfer(params: dict[str, Any], issues: list[ValidationIssue]) -> None:
    from etl_framework.reconciliation.file_transfer_spec import file_transfer_param_errors

    for field, message in file_transfer_param_errors(params):
        issues.append(ValidationIssue(field, message))


def validate_job_definition(job: Any) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    job_type = _job_type(job)
    params = _params(job)
    if job_type == "s3_row_count":
        _validate_store_row_count(params, issues, label="S3")
    elif job_type == "s3_format_validation":
        _validate_store_format_validation(params, issues, label="S3")
    elif job_type == "s3_partition_check":
        _validate_store_partition_check(params, issues, label="S3")
    elif job_type == "gcs_row_count":
        _validate_store_row_count(params, issues, label="GCS")
    elif job_type == "gcs_format_validation":
        _validate_store_format_validation(params, issues, label="GCS")
    elif job_type == "gcs_partition_check":
        _validate_store_partition_check(params, issues, label="GCS")
    elif job_type == "aws_glue_catalog_compare":
        _validate_glue_catalog_compare(params, issues)
    elif job_type == "aws_glue_job_run":
        _validate_aws_glue_job_run(params, issues)
    elif job_type == "aws_athena_query":
        _validate_aws_athena_query(params, issues)
    elif job_type == "bigquery_query":
        _validate_bigquery_query(params, issues)
    elif job_type == "airflow_dag_run":
        _validate_airflow_dag_run(params, issues)
    elif job_type == "file_watcher":
        _validate_file_watcher(params, issues)
    elif job_type == "file_transfer":
        _validate_file_transfer(params, issues)
    query = str(_get(job, "query", "") or "")
    key_columns = list(_get(job, "key_columns", []) or [])

    if not str(_get(job, "name", "") or "").strip():
        issues.append(ValidationIssue("name", "job name is required"))
    issues += _pass_rule_issues(job, job_type)
    if job_type == "reconciliation":
        source_mode = params.get("source_mode")
        if source_mode == "bo_live":
            if not params.get("report_id"):
                issues.append(ValidationIssue("params.report_id", "bo_live reconciliation jobs require report_id"))
            if not params.get("bo_report_id"):
                issues.append(ValidationIssue("params.bo_report_id", "bo_live reconciliation jobs require bo_report_id"))
            _validate_file_source(params, "target", issues)
            if not _has_file_source(params, "target"):
                issues.append(ValidationIssue("params", "bo_live reconciliation jobs require a target file"))
            # key_columns is optional -- RunExecutor infers a shared ID column
            # or falls back to positional row matching.
        elif source_mode == "multi_file":
            from etl_framework.reconciliation.file_mapping import FileMappingSpec
            from etl_framework.reconciliation.profile import ComparisonProfile
            try:
                FileMappingSpec.from_params(params)
            except ValueError as exc:
                issues.append(ValidationIssue("params.file_mapping", str(exc)))
            try:
                ComparisonProfile.from_params(params)
            except ValueError as exc:
                issues.append(ValidationIssue("params.comparison_profile", str(exc)))
        elif source_mode == "files" or _has_file_source(params, "source") or _has_file_source(params, "target"):
            _validate_file_source(params, "source", issues)
            _validate_file_source(params, "target", issues)
            if not _has_file_source(params, "source") or not _has_file_source(params, "target"):
                issues.append(ValidationIssue("params", "file-backed reconciliation jobs require source and target files"))
            # key_columns is optional for file-backed jobs -- RunExecutor infers a
            # shared ID column or falls back to positional row matching.
        else:
            if not query.strip():
                issues.append(ValidationIssue("query", "reconciliation jobs require a query"))
            if not key_columns:
                issues.append(ValidationIssue("key_columns", "reconciliation jobs require key_columns"))
    elif job_type == "freshness":
        if not params.get("timestamp_column"):
            issues.append(ValidationIssue("params.timestamp_column", "freshness jobs require timestamp_column"))
        _validate_file_source(params, "source", issues)
        if not query.strip() and not _has_file_source(params, "source"):
            issues.append(ValidationIssue("query", "freshness jobs require a query or source file"))
    elif job_type in {"schema_snapshot", "profile"}:
        _validate_file_source(params, "source", issues)
        if not query.strip() and not _has_file_source(params, "source"):
            issues.append(ValidationIssue("query", f"{job_type} jobs require a query or source file"))
    elif job_type == "cross_job_assertion":
        if not params.get("source_job") or not params.get("target_job"):
            issues.append(ValidationIssue("params", "cross_job_assertion requires source_job and target_job"))
    elif job_type == "api_reconciliation":
        if not params.get("source_api_endpoint"):
            issues.append(ValidationIssue("params.source_api_endpoint", "api_reconciliation jobs require source_api_endpoint"))
        if not key_columns:
            issues.append(ValidationIssue("key_columns", "api_reconciliation jobs require key_columns"))
    elif job_type == "bo_report":
        if not params.get("report_id"):
            issues.append(ValidationIssue("params.report_id", "bo_report jobs require report_id"))
    elif job_type == "automic_job":
        if not params.get("job_name") and not params.get("run_id"):
            issues.append(ValidationIssue("params", "automic_job jobs require job_name or run_id"))
    elif job_type == "bo_job":
        if not params.get("object_id"):
            issues.append(ValidationIssue("params.object_id", "bo_job jobs require object_id"))
    elif job_type == "ds_job":
        if not params.get("job_name"):
            issues.append(ValidationIssue("params.job_name", "ds_job jobs require job_name"))
    elif job_type == "compare":
        compare_type = params.get("compare_type")
        request = params.get("request")
        if compare_type not in ("bo", "recon_file", "matrix", "sql"):
            issues.append(ValidationIssue(
                "params.compare_type",
                "compare jobs require compare_type of 'bo', 'recon_file', 'matrix', or 'sql'",
            ))
        if not isinstance(request, dict):
            issues.append(ValidationIssue(
                "params.request",
                "compare jobs require the compare request body in params.request",
            ))
        elif compare_type == "bo":
            try:
                parsed_bo = BOCompareRequest.model_validate(request)
            except ValidationError as exc:
                issues.append(ValidationIssue(
                    "params.request",
                    f"compare BO request is invalid: {_validation_error_message(exc)}",
                ))
            else:
                for field, source, label in (
                    ("params.request.source_a", parsed_bo.source_a, "Source A"),
                    ("params.request.source_b", parsed_bo.source_b, "Source B"),
                ):
                    if source.source_type in ("upload", "run"):
                        issues.append(ValidationIssue(
                            field,
                            f"compare job {label} uses a "
                            f"{'past run' if source.source_type == 'run' else 'file upload'}, "
                            "which cannot be re-run on a schedule - use a live, path, or api source",
                        ))
                    if source.source_type == "live" and not (source.doc_id or parsed_bo.doc_id):
                        issues.append(ValidationIssue(
                            field,
                            f"compare job {label} live source requires doc_id",
                        ))
        elif compare_type == "recon_file":
            try:
                parsed_file = ReconFileCompareRequest.model_validate(request)
            except ValidationError as exc:
                issues.append(ValidationIssue(
                    "params.request",
                    f"compare recon_file request is invalid: {_validation_error_message(exc)}",
                ))
            else:
                for field, stored, content, label in (
                    ("params.request.source_a", parsed_file.stored_run_id, parsed_file.file_a_content_b64, "Source A"),
                    ("params.request.source_b", parsed_file.stored_run_id_b, parsed_file.file_b_content_b64, "Source B"),
                ):
                    if stored or content:
                        issues.append(ValidationIssue(
                            field,
                            f"compare job {label} uses a "
                            f"{'stored run' if stored else 'file upload'}, "
                            "which cannot be re-run on a schedule - use a file path",
                        ))
        elif compare_type == "matrix":
            try:
                parsed_matrix = MatrixCompareRequest.model_validate(request)
            except ValidationError as exc:
                issues.append(ValidationIssue(
                    "params.request",
                    f"compare matrix request is invalid: {_validation_error_message(exc)}",
                ))
            else:
                for field, source, label in (
                    ("params.request.source_a", parsed_matrix.source_a, "Source A"),
                    ("params.request.source_b", parsed_matrix.source_b, "Source B"),
                ):
                    if source.source_type == "file" and source.file_b64 and not source.file_path:
                        issues.append(ValidationIssue(
                            field,
                            f"compare job {label} is an upload, which cannot be re-run on a "
                            "schedule - use a file path or another repeatable source",
                        ))
                    if (
                        source.source_type == "sql"
                        and source.config_id is None
                        and not (source.model_extra or {}).get("connection_string")
                    ):
                        issues.append(ValidationIssue(
                            field,
                            f"compare job {label} is a SQL source, which needs a config_id "
                            "or a connection_string",
                        ))
        elif compare_type == "sql":
            try:
                SQLCompareRequest.model_validate(request)
            except ValidationError as exc:
                issues.append(ValidationIssue(
                    "params.request",
                    f"compare sql request is invalid: {_validation_error_message(exc)}",
                ))
        for field in ("rules", "pass_condition", "depends_on"):
            if params.get(field) or _get(job, field, None):
                issues.append(ValidationIssue(
                    f"params.{field}",
                    f"{field} is ignored for compare jobs - compare runs do not go "
                    "through the reconciliation job path",
                    ValidationSeverity.WARNING,
                ))
    elif job_type == "dbt_artifact":
        if not params.get("run_results_path"):
            issues.append(ValidationIssue("params.run_results_path", "dbt_artifact jobs require run_results_path"))
    return issues


def _pass_rule_issues(job: Any, job_type: str) -> list[ValidationIssue]:
    from etl_framework.reconciliation.pass_rules import PASS_RULE_JOB_TYPES

    if not _get(job, "pass_rules", None) or job_type in PASS_RULE_JOB_TYPES:
        return []
    return [ValidationIssue(
        "pass_rules", f"pass rules apply to {', '.join(PASS_RULE_JOB_TYPES)} jobs, not to {job_type} jobs",
    )]


def raise_for_validation_issues(issues: list[ValidationIssue]) -> None:
    errors = [issue for issue in issues if issue.severity == ValidationSeverity.ERROR]
    if errors:
        raise ValueError("; ".join(f"{issue.field}: {issue.message}" for issue in errors))


def _validation_error_message(exc: ValidationError) -> str:
    first = exc.errors()[0]
    location = ".".join(str(part) for part in first.get("loc", ()))
    message = str(first.get("msg", "invalid request"))
    if location:
        return f"{location}: {message}"
    return message


def _get(job: Any, name: str, default: Any = None) -> Any:
    if isinstance(job, dict):
        return job.get(name, default)
    return getattr(job, name, default)


def _file_value(params: dict[str, Any], prefix: str, field: str) -> Any:
    # Canonical key convention, matching api/schemas.py's _job_file_value() and
    # api/services/run_executor.py's _job_file_value() -- e.g. "source_file_path",
    # with a "file_a_path"/"file_b_path" fallback. This function previously looked
    # up "source_path" (no "_file_" infix), which no producer of file-mode job
    # params (the frontend job modal, run_executor.py, or schemas.py's own pydantic
    # validator) ever writes -- so a well-formed file-backed job created through the
    # real UI was rejected here with a 422 despite passing every other check.
    side = "a" if prefix == "source" else "b"
    nested = params.get(prefix)
    if isinstance(nested, dict) and nested.get(field):
        return nested.get(field)
    return params.get(f"{prefix}_file_{field}") or params.get(f"file_{side}_{field}")


def _has_file_source(params: dict[str, Any], prefix: str) -> bool:
    return bool(_file_value(params, prefix, "path") or _file_value(params, prefix, "content_b64"))


def _validate_file_source(params: dict[str, Any], prefix: str, issues: list[ValidationIssue]) -> None:
    if _file_value(params, prefix, "content_b64") and not _file_value(params, prefix, "name"):
        issues.append(ValidationIssue(f"params.{prefix}", f"{prefix} file uploads require a file name for format detection"))
