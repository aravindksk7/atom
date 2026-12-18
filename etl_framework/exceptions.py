class ETLFrameworkError(Exception):
    pass


class ConfigurationError(ETLFrameworkError):
    def __init__(self, message: str, field_name: str | None = None,
                 file_path: str | None = None) -> None:
        self.field_name = field_name
        self.file_path = file_path
        super().__init__(message)


class DatabaseConnectionError(ETLFrameworkError):
    def __init__(self, env_name: str, host: str, port: int, db_name: str) -> None:
        self.env_name = env_name
        self.host = host
        self.port = port
        self.db_name = db_name
        super().__init__(f"Cannot connect to '{env_name}' at {host}:{port}/{db_name}")


class QueryExecutionError(ETLFrameworkError):
    def __init__(self, env_name: str, query: str, original_error: Exception) -> None:
        self.env_name = env_name
        self.query = query
        self.original_error = original_error
        super().__init__(f"Query failed on '{env_name}': {original_error}")


class AutomicAPIError(ETLFrameworkError):
    def __init__(self, http_status: int, response_body: str, url: str) -> None:
        self.http_status = http_status
        self.response_body = response_body
        self.url = url
        super().__init__(f"Automic API error {http_status} at {url}")


class AutomicTimeoutError(ETLFrameworkError):
    def __init__(self, url: str, attempts: int, timeout_seconds: int) -> None:
        self.url = url
        self.attempts = attempts
        self.timeout_seconds = timeout_seconds
        super().__init__(f"Automic timeout after {attempts} attempts at {url}")


class ReportNotFoundError(ETLFrameworkError):
    def __init__(self, report_id: str, env_name: str) -> None:
        self.report_id = report_id
        self.env_name = env_name
        super().__init__(f"Report '{report_id}' not found in '{env_name}'")


class BOAPIError(ETLFrameworkError):
    def __init__(self, report_id: str, http_status: int, response_body: str) -> None:
        self.report_id = report_id
        self.http_status = http_status
        self.response_body = response_body
        super().__init__(f"SAP BO API error {http_status} for report '{report_id}'")


class DSAPIError(ETLFrameworkError):
    def __init__(self, job_name: str, http_status: int, response_body: str, url: str = "") -> None:
        self.job_name = job_name
        self.http_status = http_status
        self.response_body = response_body
        self.url = url
        snippet = response_body.strip()[:500] if response_body else ""
        message = f"SAP DS API error {http_status} for job '{job_name}'"
        if url:
            message = f"{message} at {url}"
        if snippet:
            message = f"{message}: {snippet}"
        super().__init__(message)


class ReportOutputError(ETLFrameworkError):
    def __init__(self, target_path: str, original_os_error: Exception) -> None:
        self.target_path = target_path
        self.original_os_error = original_os_error
        super().__init__(f"Cannot write report to '{target_path}': {original_os_error}")


class SchemaValidationError(ETLFrameworkError):
    def __init__(
        self,
        query_name: str,
        missing_in_target: list[str],
        extra_in_target: list[str],
        type_mismatches: list[dict[str, str]] | None = None,
    ) -> None:
        self.query_name = query_name
        self.missing_in_target = missing_in_target
        self.extra_in_target = extra_in_target
        self.type_mismatches = type_mismatches or []
        super().__init__(
            f"Schema mismatch in '{query_name}': "
            f"missing_in_target={missing_in_target}, "
            f"extra_in_target={extra_in_target}, "
            f"type_mismatches={self.type_mismatches}"
        )


class CompareRowLimitExceeded(RuntimeError):
    """Total loaded rows exceeded the configured max_compare_rows guardrail."""

    def __init__(self, query_name: str, total_rows: int, limit: int) -> None:
        super().__init__(
            f"Compare aborted for '{query_name}': {total_rows} rows loaded "
            f"exceeds max_compare_rows={limit}"
        )


class CompareMemoryExceeded(RuntimeError):
    """A comparison needs more memory than it may use, even with data on disk."""

    def __init__(self, megabytes: int, fixed: bool) -> None:
        change = (
            "Raise or clear the job's DuckDB Memory Limit" if fixed
            else "Give the Atom server more memory, or set ATOM_COMPARE_MEMORY higher"
        )
        super().__init__(
            f"The comparison needs more than the {megabytes} MB it may use. {change}, "
            "or compare fewer columns."
        )


class RepositoryError(ETLFrameworkError):
    def __init__(self, backend: str, operation: str, original_error: Exception) -> None:
        self.backend = backend
        self.operation = operation
        self.original_error = original_error
        super().__init__(
            f"Repository error [{backend}] during '{operation}': {original_error}"
        )


class APIRequestError(ETLFrameworkError):
    def __init__(self, url: str, http_status: int | None, message: str) -> None:
        self.url = url
        self.http_status = http_status
        self.message = message
        status_part = f" (status {http_status})" if http_status is not None else ""
        super().__init__(f"API request to '{url}' failed{status_part}: {message}")


class AWSError(ETLFrameworkError):
    """Base for all AWS-related framework errors."""


class S3ObjectNotFoundError(AWSError):
    def __init__(self, bucket: str, key: str) -> None:
        self.bucket = bucket
        self.key = key
        super().__init__(f"S3 object not found: s3://{bucket}/{key}")


class S3SelectError(AWSError):
    def __init__(self, bucket: str, key: str, original_error: Exception) -> None:
        self.bucket = bucket
        self.key = key
        self.original_error = original_error
        super().__init__(
            f"S3 Select failed for s3://{bucket}/{key}: {original_error}"
        )


class UnsupportedFormatError(AWSError):
    def __init__(self, fmt: str) -> None:
        self.fmt = fmt
        super().__init__(f"Unsupported file format: {fmt!r}")


class FileFormatValidationError(AWSError):
    def __init__(
        self,
        bucket: str,
        key: str,
        fmt: str,
        original_error: Exception,
        uri_scheme: str = "s3",
    ) -> None:
        self.bucket = bucket
        self.key = key
        self.fmt = fmt
        self.original_error = original_error
        self.uri_scheme = uri_scheme
        super().__init__(
            f"File {uri_scheme}://{bucket}/{key} is not valid {fmt}: {original_error}"
        )


class GCPError(ETLFrameworkError):
    """Base for all Google Cloud-related framework errors."""


class GCPCredentialError(GCPError):
    """Raised when Google Cloud credentials are invalid, unsafe, or unavailable."""


class GcsObjectNotFoundError(GCPError):
    def __init__(self, bucket: str, key: str) -> None:
        self.bucket = bucket
        self.key = key
        super().__init__(f"GCS object not found: gs://{bucket}/{key}")


class ObjectTooLargeError(GCPError):
    def __init__(self, size_bytes: int, limit_bytes: int, bucket: str = "", key: str = "") -> None:
        self.size_bytes = size_bytes
        self.limit_bytes = limit_bytes
        self.bucket = bucket
        self.key = key
        target = f" for gs://{bucket}/{key}" if bucket or key else ""
        super().__init__(
            f"GCS object size {size_bytes} bytes exceeds limit {limit_bytes} bytes{target}"
        )
