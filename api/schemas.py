from __future__ import annotations
from datetime import date, datetime
from enum import Enum
from typing import Annotated, Any, Literal
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from etl_framework.bo_layout.extract import ALLOWED_TABLE_SETTINGS
from etl_framework.bo_layout.model import PdfReadOptions


NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class ConfigCreate(BaseModel):
    name: str
    env_name: str
    config_data: dict[str, Any] = {}


class ConfigUpdate(BaseModel):
    name: str | None = None
    env_name: str | None = None
    config_data: dict[str, Any] | None = None


class ConfigOut(BaseModel):
    id: int
    name: str
    env_name: str
    config_data: dict[str, Any]
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class FileServerProfileCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    kind: Literal["sftp", "scp", "s3", "smb", "crushftp", "gcs"]
    description: str = ""
    host: str | None = None
    port: int = 22
    username: str | None = None
    auth_method: Literal["password", "private_key", "api_key", "gcp_adc", "gcp_json", "anonymous"] | None = None
    password: str | None = None
    private_key: str | None = None
    key_passphrase: str | None = None
    host_key_fingerprint: str | None = None
    aws_access_key_id: str | None = None
    aws_secret_access_key: str | None = None
    aws_session_token: str | None = None
    region_name: str | None = None
    endpoint_url: str | None = None
    protocol: Literal["https", "sftp"] | None = None
    api_key_header: str | None = None
    api_key: str | None = None
    tls_ca_bundle: str | None = None
    gcp_credentials_json: str | None = None
    gcp_project: str | None = None
    gcp_impersonate_service_account: str | None = None


class FileServerProfileUpdate(BaseModel):
    name: str | None = None
    kind: Literal["sftp", "scp", "s3", "smb", "crushftp", "gcs"] | None = None
    description: str | None = None
    host: str | None = None
    port: int | None = None
    username: str | None = None
    auth_method: Literal["password", "private_key", "api_key", "gcp_adc", "gcp_json", "anonymous"] | None = None
    password: str | None = None
    private_key: str | None = None
    key_passphrase: str | None = None
    host_key_fingerprint: str | None = None
    aws_access_key_id: str | None = None
    aws_secret_access_key: str | None = None
    aws_session_token: str | None = None
    region_name: str | None = None
    endpoint_url: str | None = None
    protocol: Literal["https", "sftp"] | None = None
    api_key_header: str | None = None
    api_key: str | None = None
    tls_ca_bundle: str | None = None
    gcp_credentials_json: str | None = None
    gcp_project: str | None = None
    gcp_impersonate_service_account: str | None = None


class FileServerProfileOut(BaseModel):
    id: int
    name: str
    kind: str
    description: str
    host: str | None = None
    port: int
    username: str | None = None
    auth_method: str | None = None
    password: str | None = None
    private_key: str | None = None
    key_passphrase: str | None = None
    host_key_fingerprint: str | None = None
    aws_access_key_id: str | None = None
    aws_secret_access_key: str | None = None
    aws_session_token: str | None = None
    region_name: str | None = None
    endpoint_url: str | None = None
    protocol: str | None = None
    api_key_header: str | None = None
    api_key: str | None = None
    tls_ca_bundle: str | None = None
    gcp_credentials_json: str | None = None
    gcp_project: str | None = None
    gcp_impersonate_service_account: str | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class FileServerTestResult(BaseModel):
    status: Literal["ok", "unpinned", "mismatch", "error"]
    presented_fingerprint: str | None = None
    pinned_fingerprint: str | None = None
    message: str | None = None


class CustomVariableCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    var_type: Literal["text", "number", "date", "alphanumeric"]
    default_value: str | None = None
    description: str = ""

    @field_validator("name")
    @classmethod
    def _validate_name(cls, v: str) -> str:
        from api.services.variable_types import validate_variable_name
        validate_variable_name(v)
        return v

    @model_validator(mode="after")
    def _validate_default_value(self) -> "CustomVariableCreate":
        if self.default_value == "":
            self.default_value = None
        if self.default_value:
            from api.services.variable_types import validate_variable_value
            validate_variable_value(self.default_value, self.var_type)
        return self


class CustomVariableUpdate(BaseModel):
    var_type: Literal["text", "number", "date", "alphanumeric"] | None = None
    default_value: str | None = None
    description: str | None = None

    @model_validator(mode="after")
    def _validate_default_value(self) -> "CustomVariableUpdate":
        if self.default_value == "":
            self.default_value = None
        if self.default_value and self.var_type:
            from api.services.variable_types import validate_variable_value
            validate_variable_value(self.default_value, self.var_type)
        return self


class CustomVariableOut(BaseModel):
    id: int
    name: str
    var_type: str
    default_value: str | None
    description: str
    created_at: datetime
    updated_at: datetime


class PassRuleDefinitionIn(BaseModel):
    definition: dict[str, Any]


class PassRuleCreate(PassRuleDefinitionIn):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    enabled: bool = True

    @field_validator("name")
    @classmethod
    def _clean_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("enter a name")
        return value


class PassRuleUpdate(BaseModel):
    """The name is fixed: jobs and finished runs refer to it."""
    model_config = ConfigDict(extra="forbid")

    description: str | None = Field(default=None, max_length=2000)
    enabled: bool | None = None
    definition: dict[str, Any] | None = None


class PassRuleTryRequest(PassRuleDefinitionIn):
    source: dict[str, str | None] = Field(default_factory=dict)
    target: dict[str, str | None] = Field(default_factory=dict)


class PassRuleOut(BaseModel):
    id: int
    name: str
    description: str
    enabled: bool
    definition: dict[str, Any]
    summary: str
    jobs: list[str]
    created_at: datetime
    updated_at: datetime


class FrameworkErrorOut(BaseModel):
    error_type: str
    message: str
    field_name: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class ConfigValidationRequest(BaseModel):
    env_name: str
    config_data: dict[str, Any] = Field(default_factory=dict)


class ConfigValidationOut(BaseModel):
    ok: bool
    env_name: str
    config_data: dict[str, Any] | None = None
    errors: list[FrameworkErrorOut] = Field(default_factory=list)


class ConfigImportYamlRequest(BaseModel):
    yaml_content: str = Field(min_length=1)


class TestResultOverrideRequest(BaseModel):
    status: Literal["PASSED"] = "PASSED"
    reason: str = Field(min_length=1, max_length=4000)

    @model_validator(mode="after")
    def validate_reason(self) -> "TestResultOverrideRequest":
        self.reason = self.reason.strip()
        if not self.reason:
            raise ValueError("reason must contain agreed actions")
        return self



ReconStrategy = Literal["in_memory", "streaming", "pushdown", "auto"]
# A DuckDB size such as 4GB or 512MiB, or blank for the automatic limit. It is
# interpolated into a SET statement, so nothing else is accepted.
DUCKDB_MEMORY_LIMIT_PATTERN = r"^(\d+(\.\d+)?\s*(KB|MB|GB|TB|KiB|MiB|GiB|TiB))?$"
LARGE_TABLE_SETTING_NAMES = (
    "reconciliation_strategy", "pushdown_buckets", "stream_batch_size", "duckdb_memory_limit", "auto_stream_rows",
)


# An in-memory comparison of query results above this many rows finishes on disk.
DEFAULT_AUTO_STREAM_ROWS = 1_000_000


class RunSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    use_live_connections: bool = False
    execution_mode: Literal["parallel", "sequential"] = "parallel"
    max_workers: int = Field(default=4, ge=1)
    max_duration_seconds: float = Field(default=0, ge=0)
    float_tolerance: float = Field(default=1e-9, gt=0)
    schema_mismatch_policy: Literal["warn", "error"] = "warn"
    null_equals_null: bool = True
    chunk_size: int = Field(default=0, ge=0)
    use_hash_precheck: bool = True
    comparison_backend: Literal["pandas", "polars"] = "pandas"
    run_profile: Literal["full", "shadow"] = "full"
    shadow_sample_frac: float = Field(default=0.02, gt=0, le=1.0)
    mismatch_row_limit: int = Field(default=1000, ge=1)
    max_compare_rows: int = Field(default=0, ge=0)
    # Large-table strategy: in_memory (pandas/polars), streaming (DuckDB on
    # disk), pushdown (per-bucket hashes in each database, then DuckDB for the
    # buckets that differ) or auto (pushdown where supported, else streaming).
    reconciliation_strategy: ReconStrategy = "in_memory"
    pushdown_buckets: int = Field(default=16384, ge=1, le=1_000_000)
    stream_batch_size: int = Field(default=100_000, ge=1_000, le=5_000_000)
    duckdb_memory_limit: str = Field(default="", pattern=DUCKDB_MEMORY_LIMIT_PATTERN)
    # in_memory only: 0 never moves a comparison to disk.
    auto_stream_rows: int = Field(default=DEFAULT_AUTO_STREAM_ROWS, ge=0)
    exclude_columns: list[str] = Field(default_factory=list)
    key_columns: list[str] = Field(default_factory=list)
    health_check: bool = False
    metrics_enabled: bool = True
    notes: str = ""
    max_retries: int = Field(default=0, ge=0, le=10)
    retry_delay_seconds: float = Field(default=30.0, ge=0)
    retry_on: list[Literal["error", "timeout"]] = Field(default_factory=lambda: ["error"])


class AuditEventOut(BaseModel):
    id: int
    actor: str | None = None
    action: str
    resource_type: str
    resource_id: str | None = None
    diff: dict[str, Any] | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class DQRule(BaseModel):
    type: Literal[
        "not_null", "unique", "row_count_min", "row_count_max",
        "row_count_between", "column_mean_between", "match_regex", "custom_sql",
        "column_max_length", "column_min_length", "value_in_set", "value_not_in_set",
        "column_contains", "date_range", "positive_values", "negative_values",
        # New rule types
        "completeness_ratio", "distinct_count_between", "column_sum_between",
        "column_std_dev_between", "column_percentile", "column_type_check",
        "column_value_between", "cross_column_consistency", "pii_mask_check",
        "no_whitespace", "referential_check", "custom_sql_assert",
        # Statistical validation rule types
        "outlier_zscore", "outlier_iqr", "outlier_grubbs",
        "distribution_ks_test", "distribution_chi_square", "distribution_anderson_darling",
        "hypothesis_test_proportion", "anomaly_detection_sigma",
    ]
    column: str | None = None
    min_value: float | None = None
    max_value: float | None = None
    pattern: str | None = None
    sql: str | None = None
    values: list[str | int | float | bool] = Field(default_factory=list)
    min_date: date | datetime | None = None
    max_date: date | datetime | None = None
    severity: Literal["error", "warn"] = "error"
    # New fields for extended rule types
    percentile: int | None = None
    operator: str | None = None
    lookup_query: str | None = None
    column_b: str | None = None
    expected_type: str | None = None
    threshold: float | None = None
    iqr_multiplier: float | None = None
    fence_type: Literal["inner", "outer"] = "inner"
    distribution: Literal["normal", "uniform", "exp"] | None = None
    distribution_params: dict[str, float] | None = None
    alpha: float | None = None
    bins: int | None = None
    expected_frequencies: list[float] = Field(default_factory=list)
    expected_proportion: float | None = None
    condition: str | None = None
    window: int | None = None


class PassCondition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min_row_count: int | None = None
    max_row_count: int | None = None
    max_value_mismatches: int | None = None
    max_missing_in_target: int | None = None
    max_missing_in_source: int | None = None
    require_status: list[str] = Field(default_factory=list)
    pass_sql: str | None = None
    pass_sql_mode: Literal["rows_mean_pass", "rows_mean_fail"] = "rows_mean_pass"


class StepCondition(BaseModel):
    require_status: list[str] = Field(default_factory=lambda: ["PASSED"])
    max_mismatch_count: int | None = None
    min_row_count: int | None = None
    max_row_count: int | None = None
    max_value_mismatches: int | None = None
    max_missing_in_target: int | None = None
    max_missing_in_source: int | None = None


class SequenceStep(BaseModel):
    job_name: str
    hold_after: bool = False
    condition: StepCondition | None = None
    wait_seconds: int = Field(default=0, ge=0)


# ---------------------------------------------------------------------------
# Saved execution sequences
# ---------------------------------------------------------------------------

class SequenceStageStep(BaseModel):
    """A step as written inside a stage, where the stage supplies the edges."""
    model_config = ConfigDict(extra="forbid")

    step_id: str = Field(min_length=1, max_length=255)
    job_name: str = Field(min_length=1)
    trigger_rule: Literal["all_success", "all_done", "any_success", "all_failed"] = "all_success"
    hold_after: bool = False
    condition: StepCondition | None = None
    wait_seconds: int = Field(default=0, ge=0)
    max_retries: int | None = Field(default=None, ge=0, le=10)
    retry_delay_seconds: float | None = Field(default=None, ge=0)
    on_failure: Literal["stop", "continue", "skip_downstream"] = "skip_downstream"


class SequenceStepRef(SequenceStageStep):
    """A step inside a saved sequence.

    step_id is separate from job_name because a DAG may run the same job more
    than once (a reconciliation before a load and again after it), so job_name
    cannot anchor a dependency edge.
    """
    depends_on: list[str] = Field(default_factory=list)


class SequenceStage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["serial", "parallel"]
    steps: list[SequenceStageStep] = Field(min_length=1)


class SequenceFlowInput(BaseModel):
    """The ways a caller can describe a sequence's steps.

    Stages and flow_mode are compiled to depends_on before anything is stored.
    """
    steps: list[SequenceStepRef] = Field(default_factory=list)
    stages: list[SequenceStage] | None = None
    flow_mode: Literal["serial", "parallel"] | None = None

    @model_validator(mode="after")
    def check_flow_input(self) -> "SequenceFlowInput":
        if self.stages is not None:
            if self.steps or self.flow_mode:
                raise ValueError("Provide either stages or steps/flow_mode, not both")
            if not self.stages:
                raise ValueError("stages must contain at least one stage")
        if self.flow_mode and any(step.depends_on for step in self.steps):
            raise ValueError("depends_on cannot be combined with flow_mode")
        return self


class TimeWindow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    end: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")


class RequireRunSuccess(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_name: str = Field(min_length=1)
    within_hours: int = Field(gt=0)


class SequencePrecondition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    time_window: TimeWindow | None = None
    weekdays: list[int] | None = None
    require_run_success: RequireRunSuccess | None = None

    @field_validator("weekdays")
    @classmethod
    def check_weekdays(cls, v: list[int] | None) -> list[int] | None:
        if v is not None and any(d < 0 or d > 6 for d in v):
            raise ValueError("weekdays entries must be between 0 (Monday) and 6 (Sunday)")
        return v


class SequenceDefaults(BaseModel):
    """Optional defaults a caller may override. A sequence is env-agnostic."""
    model_config = ConfigDict(extra="forbid")

    source_env: str | None = None
    target_env: str | None = None
    config_id: int | None = None
    run_settings: dict[str, Any] = Field(default_factory=dict)


class SequenceRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sequence_id: int
    sequence_version: int | None = None   # None resolves to the latest version


class SequenceLaunchRequest(BaseModel):
    source_env: str | None = None       # None = fall back to SequenceDefaults.source_env
    target_env: str | None = None       # None = fall back to SequenceDefaults.target_env
    source_connection: str | None = None
    target_connection: str | None = None
    config_id: int | None = None        # None = fall back to SequenceDefaults.config_id
    config_data: dict[str, Any] = Field(default_factory=dict)
    version: int | None = None          # pin a sequence_version; None = latest
    ci_context: dict[str, Any] | None = None
    variable_overrides: dict[str, str] = Field(default_factory=dict)
    max_workers: int | None = Field(default=None, ge=1)   # overrides the sequence default for this run


class BatchOptions(BaseModel):
    variable_name: str = Field(min_length=1)
    start_value: date
    iterations: int = Field(ge=1, le=200)
    step_days: int = Field(default=1, ge=1)
    weekend_policy: Literal["skip", "shift", "ignore"] = "skip"
    stop_on_failure: bool = False


class SequenceBatchLaunchRequest(SequenceLaunchRequest):
    batch: BatchOptions


class SequenceValidationIssue(BaseModel):
    step_id: str | None = None
    field: str
    message: str


class ExecutionSequenceVersionOut(BaseModel):
    version_number: int
    steps: list[SequenceStepRef]
    preconditions: SequencePrecondition | None = None
    defaults: SequenceDefaults = Field(default_factory=SequenceDefaults)
    created_at: datetime
    flow_mode: Literal["serial", "parallel", "custom"] = "custom"
    stages: list[SequenceStage] | None = None


class ExecutionSequenceCreate(SequenceFlowInput):
    name: str = Field(min_length=1)
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    preconditions: SequencePrecondition | None = None
    defaults: SequenceDefaults = Field(default_factory=SequenceDefaults)


class ExecutionSequenceUpdate(BaseModel):
    """Metadata only. Steps change by creating a new version."""
    name: str | None = None
    description: str | None = None
    tags: list[str] | None = None
    archived: bool | None = None


class ExecutionSequenceVersionCreate(SequenceFlowInput):
    preconditions: SequencePrecondition | None = None
    defaults: SequenceDefaults | None = None


class ExecutionSequenceOut(BaseModel):
    id: int
    name: str
    description: str
    tags: list[str]
    archived: bool
    latest_version: int
    step_count: int
    created_at: datetime
    updated_at: datetime


class ExecutionSequenceDetailOut(ExecutionSequenceOut):
    versions: list[ExecutionSequenceVersionOut]


class SequenceValidateRequest(SequenceFlowInput):
    preconditions: SequencePrecondition | None = None


class SequenceValidateResponse(BaseModel):
    ok: bool
    errors: list[SequenceValidationIssue] = Field(default_factory=list)
    order: list[str] = Field(default_factory=list)
    steps: list[SequenceStepRef] = Field(default_factory=list)
    flow_mode: Literal["serial", "parallel", "custom"] = "custom"
    stages: list[SequenceStage] | None = None


class SequenceUsageRef(BaseModel):
    id: int
    name: str
    version: int | None = None


class SequenceUsageOut(BaseModel):
    selections: list[SequenceUsageRef] = Field(default_factory=list)
    schedules: list[SequenceUsageRef] = Field(default_factory=list)


class RunStepOut(BaseModel):
    id: int
    run_id: str
    job_name: str
    step_index: int
    status: str
    hold_after: bool
    condition: dict[str, Any] | None = None
    wait_seconds: int
    step_id: str | None = None
    depends_on: list[str] = Field(default_factory=list)
    trigger_rule: str = "all_success"
    attempt: int = 0
    max_retries: int | None = None
    on_failure: str = "skip_downstream"
    held_at: datetime | None = None
    released_at: datetime | None = None
    released_by: str | None = None
    release_note: str | None = None
    release_action: str | None = None
    carried_over: bool = False
    started_at: datetime | None = None
    finished_at: datetime | None = None

    model_config = {"from_attributes": True}


class RunStepReleaseRequest(BaseModel):
    action: Literal["approve", "skip", "cancel"]
    note: str = Field(min_length=1)
    released_by: str = Field(min_length=1)


class RunStepMarkPassedRequest(BaseModel):
    """Operator attests a FAILED/ERROR step actually passed in the source
    system (e.g. its status poll timed out), so the run continues without
    re-running it."""
    note: str = Field(min_length=1, max_length=1000)
    released_by: str = Field(min_length=1)

    @field_validator("note", "released_by")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value


class RunTrigger(BaseModel):
    source_env: str
    # Optional: single-environment job types (file_transfer, file_watcher, ...)
    # run without one. trigger_run calls validate_env_requirements, which
    # rejects a blank target_env for job types that compare two environments.
    target_env: str = ""
    source_connection: str | None = None
    target_connection: str | None = None
    job_names: list[str] = Field(default_factory=list)
    job_sequence: list[str | SequenceStep] = Field(default_factory=list)
    config_id: int | None = None
    config_data: dict[str, Any] = Field(default_factory=dict)
    run_settings: RunSettings = Field(default_factory=RunSettings)
    variable_overrides: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def normalize_job_sequence(self) -> "RunTrigger":
        if not self.job_sequence and self.job_names:
            self.job_sequence = list(self.job_names)
        coerced: list[SequenceStep] = []
        for item in self.job_sequence:
            if isinstance(item, str):
                coerced.append(SequenceStep(job_name=item))
            elif isinstance(item, dict):
                coerced.append(SequenceStep(**item))
            else:
                coerced.append(item)
        self.job_sequence = coerced
        return self


class RunRestartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Also run passed steps that follow a step running again. Off by default,
    # because it repeats their side effects.
    rerun_downstream: bool = False


class RunStatusOut(BaseModel):
    run_id: str
    # Human-readable handle derived from the run ("file compare · dev → prod ·
    # 00a638ef"). Computed server-side so the UI and the downloadable HTML report
    # cannot drift -- see api/services/run_label.py.
    label: str = ""
    # Download/report name stem ("nightly_recon_2026-08-28_14-30-05"). Computed
    # the same way as label; export_filename() in difference_export.py appends
    # a short run id on top of this for the actual download filename.
    report_name: str = ""
    status: str
    source_env: str | None = None
    target_env: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    total_tests: int = 0
    passed: int = 0
    failed: int = 0
    slow: int = 0
    error: int = 0
    run_type: str = "reconciliation"
    pair_id: str | None = None
    # True when the run kept exactly one tabular data artifact, so it can be
    # row-diffed against a file in the Compare tab rather than only stat-compared.
    has_data_artifact: bool = False
    ci_context: dict[str, Any] | None = None
    target_type: Literal["selection", "sequence"] | None = None
    target_name: str | None = None
    restarted_from_run_id: str | None = None
    compared_as: Literal["printed"] | None = None

    model_config = {"from_attributes": True}


class JobRunSummaryOut(BaseModel):
    run_id: str
    status: str
    started_at: datetime | None = None
    completed_at: datetime | None = None
    # NOTE: unlike RunStatusOut.has_data_artifact above, this is just raw,
    # job-scoped truthiness of this TestResult's data_artifact_path column --
    # it does NOT verify "exactly one tabular artifact for the run" or that
    # the file still resolves on disk (see run_has_row_diffable_artifact).
    # A swept or non-tabular artifact still reads as True here.
    has_data_artifact: bool = False

    model_config = {"from_attributes": True}


class TestSuiteTrigger(BaseModel):
    pytest_args: list[str] = []


class ExecutionProgressOut(BaseModel):
    run_id: str
    status: str
    total_tests: int = 0
    completed_tests: int = 0
    current_job: str | None = None
    percent_complete: int = Field(default=0, ge=0, le=100)


class GeneratedArtifactOut(BaseModel):
    name: str
    artifact_type: Literal["metrics", "log", "report", "other"] = "other"
    path: str
    created_at: datetime | None = None


class HealthCheckOut(BaseModel):
    component: str
    healthy: bool
    message: str


class HealthCheckRequest(BaseModel):
    environments: dict[str, dict[str, Any]] = Field(default_factory=dict)


class ColumnMismatchStatOut(BaseModel):
    column: str
    mismatch_count: int
    compared_rows: int
    match_pct: float | None = None


class FilePairSummaryOut(BaseModel):
    key: dict[str, Any] = Field(default_factory=dict)
    status: str
    error: str | None = None
    source_files: list[str] = Field(default_factory=list)
    target_files: list[str] = Field(default_factory=list)
    source_row_count: int = 0
    target_row_count: int = 0
    matched_count: int = 0
    missing_in_target_count: int = 0
    missing_in_source_count: int = 0
    value_mismatch_count: int = 0


class UnmatchedFileGroupOut(BaseModel):
    key: dict[str, Any] = Field(default_factory=dict)
    files: list[str] = Field(default_factory=list)


class TestResultOut(BaseModel):
    id: int
    query_name: str
    status: str
    effective_status: str
    duration_seconds: float
    source_row_count: int
    target_row_count: int
    value_mismatch_count: int
    missing_in_target_count: int
    missing_in_source_count: int
    error_message: str | None = None
    executed_at: datetime | None = None
    source_file_name: str | None = None
    target_file_name: str | None = None
    override_reason: str | None = None
    overridden_by: str | None = None
    override_at: datetime | None = None
    sample_rows: list[dict] | None = None
    segment_summary: dict | None = None
    mismatch_summary: dict[str, Any] | None = None
    schema_diff: dict[str, Any] | None = None
    file_pairs: list[FilePairSummaryOut] = Field(default_factory=list)
    unmatched_sources: list[UnmatchedFileGroupOut] = Field(default_factory=list)
    unmatched_targets: list[UnmatchedFileGroupOut] = Field(default_factory=list)
    column_stats: list[ColumnMismatchStatOut] = Field(default_factory=list)
    carried_over: bool = False

    model_config = {"from_attributes": True}


class MismatchOut(BaseModel):
    id: int
    column_name: str | None = None
    key_values: dict | None = None
    source_value: str | None = None
    target_value: str | None = None
    mismatch_type: str | None = None
    delta: float | None = None
    relative_delta: float | None = None
    accepted: bool = False
    accepted_note: str | None = None
    accepted_at: datetime | None = None
    accepted_by: str | None = None
    rejected: bool = False
    rejected_note: str | None = None
    rejected_at: datetime | None = None
    rejected_by: str | None = None

    model_config = {"from_attributes": True}


class MismatchTypeFilter(str, Enum):
    value_diff = "value_diff"
    rule_violation = "rule_violation"
    missing_in_target = "missing_in_target"
    missing_in_source = "missing_in_source"


class MismatchStatusFilter(str, Enum):
    pending = "pending"
    accepted = "accepted"
    rejected = "rejected"


class MismatchSortField(str, Enum):
    id = "id"
    column = "column"
    mismatch_type = "mismatch_type"


class MismatchColumnInsight(BaseModel):
    column: str
    count: int


class MismatchTestInsight(BaseModel):
    result_id: int
    query_name: str
    total_issues: int
    stored_rows: int
    stored_complete: bool


class RunMismatchInsightsOut(BaseModel):
    run_id: str
    top_columns: list[MismatchColumnInsight] = Field(default_factory=list, description="Top 10 columns by mismatch count, descending")
    type_totals: dict[str, int] = Field(default_factory=dict)
    accepted_count: int = 0
    open_count: int = 0
    tests: list[MismatchTestInsight] = Field(default_factory=list)


class DrilldownRequest(BaseModel):
    segment_column: str = Field(min_length=1)


class DrilldownRow(BaseModel):
    value: str
    source_count: int
    target_count: int
    delta: int


class DrilldownOut(BaseModel):
    segment_column: str
    job_name: str
    rows: list[DrilldownRow]


class RunDetailOut(RunStatusOut):
    config_snapshot: dict | None = None
    file_name_a: str | None = None
    file_name_b: str | None = None
    results: list[TestResultOut] = []


class JobOut(BaseModel):
    name: str
    description: str = ""
    tags: list[str] = []


def _job_file_value(params: dict[str, Any], prefix: str, suffix: str) -> Any:
    side = "a" if prefix == "source" else "b"
    return params.get(f"{prefix}_file_{suffix}") or params.get(f"file_{side}_{suffix}")


def _has_job_file_source(params: dict[str, Any], prefix: str) -> bool:
    return bool(
        _job_file_value(params, prefix, "path")
        or _job_file_value(params, prefix, "content_b64")
    )


def _validate_job_file_source(params: dict[str, Any], prefix: str) -> None:
    if _job_file_value(params, prefix, "content_b64") and not _job_file_value(params, prefix, "name"):
        raise ValueError(f"{prefix} file uploads require a file name for format detection")


class JobDefinition(BaseModel):
    name: str = Field(min_length=1)
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    job_type: Literal[
        "reconciliation", "health_check", "bo_report", "automic_job", "dbt_artifact",
        "freshness", "cross_job_assertion", "schema_snapshot", "profile", "api_reconciliation",
        "bo_job", "ds_job", "s3_row_count", "s3_format_validation", "s3_partition_check",
        "gcs_row_count", "gcs_format_validation", "gcs_partition_check",
        "bigquery_query",
        "aws_glue_catalog_compare", "aws_glue_job_run", "aws_athena_query", "airflow_dag_run", "compare",
        "file_watcher", "file_transfer",
    ] = "reconciliation"
    query: str = ""
    key_columns: list[str] = Field(default_factory=list)
    exclude_columns: list[str] = Field(default_factory=list)
    source_env: str | None = None
    target_env: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True
    rules: list[DQRule] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    pass_condition: PassCondition | None = None
    pass_rules: list[str] = Field(default_factory=list, description="Names of the attached pass rules, in order")

    @field_validator("pass_rules")
    @classmethod
    def _clean_pass_rules(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(name.strip() for name in value if name.strip()))

    @model_validator(mode="after")
    def validate_reconciliation_contract(self) -> "JobDefinition":
        if self.job_type == "bo_report":
            if not self.params.get("report_id"):
                raise ValueError("bo_report jobs require 'report_id' in params")
        elif self.job_type == "api_reconciliation":
            if not self.params.get("source_api_endpoint"):
                raise ValueError("api_reconciliation jobs require 'source_api_endpoint' in params")
            if not self.key_columns:
                raise ValueError("api_reconciliation jobs require key_columns")
        elif self.job_type == "automic_job":
            if not self.params.get("job_name") and not self.params.get("run_id"):
                raise ValueError("automic_job jobs require 'job_name' or 'run_id' in params")
        elif self.job_type == "bo_job":
            if not self.params.get("object_id"):
                raise ValueError("bo_job jobs require 'object_id' in params")
        elif self.job_type == "ds_job":
            if not self.params.get("job_name"):
                raise ValueError("ds_job jobs require 'job_name' in params")
        elif self.job_type in ("s3_row_count", "s3_format_validation", "gcs_row_count", "gcs_format_validation"):
            if not (self.params.get("config_id") or self.params.get("config")):
                raise ValueError(f"{self.job_type} jobs require 'config_id' or 'config' in params")
            for field in ("bucket", "key", "fmt"):
                if not self.params.get(field):
                    raise ValueError(f"{self.job_type} jobs require '{field}' in params")
        elif self.job_type in ("s3_partition_check", "gcs_partition_check"):
            if not (self.params.get("config_id") or self.params.get("config")):
                raise ValueError(f"{self.job_type} jobs require 'config_id' or 'config' in params")
            for field in ("bucket", "prefix"):
                if not self.params.get(field):
                    raise ValueError(f"{self.job_type} jobs require '{field}' in params")
        elif self.job_type == "aws_glue_catalog_compare":
            if not (self.params.get("config_id") or self.params.get("config")):
                raise ValueError("aws_glue_catalog_compare jobs require 'config_id' or 'config' in params")
            for field in ("source_database", "source_table", "target_database", "target_table"):
                if not self.params.get(field):
                    raise ValueError(f"aws_glue_catalog_compare jobs require '{field}' in params")
        elif self.job_type == "aws_glue_job_run":
            if not (self.params.get("config_id") or self.params.get("config")):
                raise ValueError("aws_glue_job_run jobs require 'config_id' or 'config' in params")
            if not self.params.get("job_name"):
                raise ValueError("aws_glue_job_run jobs require 'job_name' in params")
        elif self.job_type == "aws_athena_query":
            if not (self.params.get("config_id") or self.params.get("config")):
                raise ValueError("aws_athena_query jobs require 'config_id' or 'config' in params")
            for field in ("query", "output_location"):
                if not self.params.get(field):
                    raise ValueError(f"aws_athena_query jobs require '{field}' in params")
        elif self.job_type == "bigquery_query":
            if not (self.params.get("config_id") or self.params.get("config")):
                raise ValueError("bigquery_query jobs require 'config_id' or 'config' in params")
            if not self.params.get("query"):
                raise ValueError("bigquery_query jobs require 'query' in params")
        elif self.job_type == "airflow_dag_run":
            if not (self.params.get("config_id") or self.params.get("config")):
                raise ValueError("airflow_dag_run jobs require 'config_id' or 'config' in params")
            if not self.params.get("dag_id"):
                raise ValueError("airflow_dag_run jobs require 'dag_id' in params")
        elif self.job_type == "dbt_artifact":
            if not self.params.get("run_results_path"):
                raise ValueError("dbt_artifact jobs require 'run_results_path' in params")
        elif self.job_type == "reconciliation":
            source_mode = self.params.get("source_mode")
            if self.params.get("comparison_profile") is not None and source_mode != "multi_file":
                raise ValueError("params.comparison_profile is only supported for multi_file reconciliation jobs")
            if source_mode == "bo_live":
                if not self.params.get("report_id"):
                    raise ValueError("bo_live reconciliation jobs require 'report_id' in params")
                # 'bo_report_id' names one tab of the document. Omitting it is
                # SAP's whole-document export — every tab as one table — not an
                # incomplete job, so it is deliberately not required here.
                _validate_job_file_source(self.params, "target")
                if not _has_job_file_source(self.params, "target"):
                    raise ValueError("bo_live reconciliation jobs require a target file")
                # key_columns is optional: RunExecutor infers a shared ID column,
                # or falls back to positional row matching.
            elif source_mode == "multi_file":
                from etl_framework.reconciliation.file_mapping import FileMappingSpec
                FileMappingSpec.from_params(self.params)
                from etl_framework.reconciliation.profile import ComparisonProfile
                ComparisonProfile.from_params(self.params)
            elif (
                source_mode == "files"
                or _has_job_file_source(self.params, "source")
                or _has_job_file_source(self.params, "target")
            ):
                _validate_job_file_source(self.params, "source")
                _validate_job_file_source(self.params, "target")
                if not _has_job_file_source(self.params, "source") or not _has_job_file_source(self.params, "target"):
                    raise ValueError("file-backed reconciliation jobs require source and target files")
                # key_columns is optional for file-backed jobs: RunExecutor infers a
                # shared ID column, or falls back to positional row matching.
            else:
                if not self.query.strip():
                    raise ValueError("reconciliation jobs require a query")
                if not self.key_columns:
                    raise ValueError("reconciliation jobs require key_columns")
        elif self.job_type == "compare":
            compare_type = self.params.get("compare_type")
            if compare_type not in ("bo", "recon_file", "matrix", "sql"):
                raise ValueError(
                    "compare jobs require params.compare_type of 'bo', 'recon_file', 'matrix', or 'sql'"
                )
            request = self.params.get("request")
            if not isinstance(request, dict):
                raise ValueError(
                    "compare jobs require params.request holding the compare request body"
                )
            if compare_type == "bo":
                parsed_bo = BOCompareRequest.model_validate(request)
                for side, src in (("A", parsed_bo.source_a), ("B", parsed_bo.source_b)):
                    if src.source_type in ("upload", "run"):
                        raise ValueError(
                            f"compare job Source {side} uses a "
                            f"{'past run' if src.source_type == 'run' else 'file upload'}, "
                            "which cannot be re-run on a schedule - use a live, path, or api source"
                        )
                    if src.source_type == "live" and not (src.doc_id or parsed_bo.doc_id):
                        raise ValueError(
                            f"compare job Source {side} live source requires doc_id"
                        )
            elif compare_type == "recon_file":
                parsed_file = ReconFileCompareRequest.model_validate(request)
                for side, stored, content in (
                    ("A", parsed_file.stored_run_id, parsed_file.file_a_content_b64),
                    ("B", parsed_file.stored_run_id_b, parsed_file.file_b_content_b64),
                ):
                    if stored or content:
                        raise ValueError(
                            f"compare job Source {side} uses a "
                            f"{'stored run' if stored else 'file upload'}, "
                            "which cannot be re-run on a schedule - use a file path"
                        )
            elif compare_type == "sql":
                from etl_framework.db.sql_utils import is_read_only_sql

                parsed_sql = SQLCompareRequest.model_validate(request)
                for side, query in (("A", parsed_sql.query_a), ("B", parsed_sql.query_b)):
                    if not is_read_only_sql(query):
                        raise ValueError(
                            f"compare job Source {side} query must be a single read-only SELECT or WITH query"
                        )
            else:
                parsed_matrix = MatrixCompareRequest.model_validate(request)
                for side, src in (("A", parsed_matrix.source_a), ("B", parsed_matrix.source_b)):
                    if src.source_type == "file" and src.file_b64 and not src.file_path:
                        raise ValueError(
                            f"compare job Source {side} is an upload, "
                            "which cannot be re-run on a schedule - use a file path or another repeatable source"
                        )
        elif self.job_type == "freshness":
            if not self.params.get("timestamp_column"):
                raise ValueError("freshness jobs require 'timestamp_column' in params")
            _validate_job_file_source(self.params, "source")
            if not self.query.strip() and not _has_job_file_source(self.params, "source"):
                raise ValueError("freshness jobs require a query or source file")
        elif self.job_type == "cross_job_assertion":
            if not self.params.get("source_job") or not self.params.get("target_job"):
                raise ValueError("cross_job_assertion requires 'source_job' and 'target_job' in params")
        elif self.job_type in ("schema_snapshot", "profile"):
            _validate_job_file_source(self.params, "source")
            if not self.query.strip() and not _has_job_file_source(self.params, "source"):
                raise ValueError(f"{self.job_type} jobs require a query or source file")
        elif self.job_type == "file_watcher":
            location = self.params.get("location")
            if not isinstance(location, dict):
                raise ValueError("file_watcher jobs require a 'location' object in params")
            kind = location.get("kind")
            if kind not in ("local", "s3", "sftp", "scp", "smb", "crushftp", "gcs"):
                raise ValueError("file_watcher location.kind must be 'local', 's3', 'sftp', 'scp', 'smb', 'crushftp', or 'gcs'")
            if not location.get("root") or not location.get("pattern"):
                raise ValueError("file_watcher location requires 'root' and 'pattern'")
            if kind in ("s3", "sftp", "scp", "smb", "crushftp", "gcs") and not location.get("credentials_ref"):
                raise ValueError(f"file_watcher location.kind '{kind}' requires 'credentials_ref'")
            max_tries = self.params.get("max_tries")
            window_end = self.params.get("window_end")
            if max_tries is None and not window_end:
                raise ValueError(
                    "file_watcher jobs require 'max_tries' and/or 'window_end' -- "
                    "an unbounded watch is not allowed"
                )
            if max_tries is not None and (
                not isinstance(max_tries, int) or isinstance(max_tries, bool) or max_tries < 1
            ):
                raise ValueError("file_watcher max_tries must be a positive integer")
            poll_interval = self.params.get("poll_interval_seconds")
            if poll_interval is not None:
                try:
                    positive_poll_interval = float(poll_interval) > 0
                except (TypeError, ValueError):
                    positive_poll_interval = False
                if not positive_poll_interval:
                    raise ValueError("file_watcher poll_interval_seconds must be a positive number")
            content_match = self.params.get("content_match")
            if content_match is not None and (
                not isinstance(content_match, dict) or not content_match.get("text")
            ):
                raise ValueError("file_watcher content_match, if given, requires a 'text' field")
        elif self.job_type == "file_transfer":
            from etl_framework.reconciliation.file_transfer_spec import file_transfer_param_errors

            errors = file_transfer_param_errors(self.params)
            if errors:
                raise ValueError(errors[0][1])
        if self.job_type == "compare":
            request = self.params.get("request") or {}
            self.key_columns = list(request.get("key_columns") or [])
            self.exclude_columns = list(request.get("exclude_columns") or [])
        return self


# ---------------------------------------------------------------------------
# Job Selections
# ---------------------------------------------------------------------------

class JobSelectionVersionOut(BaseModel):
    version_number: int
    job_sequence: list[str | SequenceStep]
    run_settings: RunSettings
    config_id: int | None = None
    sequence_ref: SequenceRef | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class JobSelectionCreate(BaseModel):
    name: str = Field(min_length=1)
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    job_sequence: list[str | SequenceStep] = Field(default_factory=list)
    run_settings: RunSettings = Field(default_factory=RunSettings)
    config_id: int | None = None
    sequence_ref: SequenceRef | None = None

    @model_validator(mode="after")
    def check_one_source(self) -> "JobSelectionCreate":
        if self.sequence_ref is not None and self.job_sequence:
            raise ValueError(
                "Provide either job_sequence or sequence_ref, not both"
            )
        return self


class JobSelectionUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    tags: list[str] | None = None
    job_sequence: list[str | SequenceStep] | None = None
    run_settings: RunSettings | None = None
    config_id: int | None = None
    sequence_ref: SequenceRef | None = None

    @model_validator(mode="after")
    def check_one_source(self) -> "JobSelectionUpdate":
        if self.sequence_ref is not None and self.job_sequence:
            raise ValueError(
                "Provide either job_sequence or sequence_ref, not both"
            )
        return self


class JobSelectionOut(BaseModel):
    id: int
    name: str
    description: str
    tags: list[str]
    archived: bool
    latest_version: int
    job_count: int
    created_at: datetime
    updated_at: datetime


class JobSelectionDetailOut(JobSelectionOut):
    versions: list[JobSelectionVersionOut]


class JobSelectionLaunchRequest(BaseModel):
    source_env: str
    target_env: str = ""
    source_connection: str | None = None
    target_connection: str | None = None
    config_id: int | None = None
    config_data: dict[str, Any] = Field(default_factory=dict)
    version: int | None = None
    ci_context: dict[str, Any] | None = None
    variable_overrides: dict[str, str] = Field(default_factory=dict)


class JobSelectionBatchLaunchRequest(JobSelectionLaunchRequest):
    batch: BatchOptions


class RunBatchMemberOut(BaseModel):
    run_id: str | None = None
    status: str
    started_at: datetime | None = None
    completed_at: datetime | None = None
    iteration_index: int
    business_date: str


class RunBatchOut(BaseModel):
    batch_id: str
    target_type: str
    target_id: int
    status: str
    variable_name: str
    start_value: str
    iterations: int
    step_days: int
    weekend_policy: str
    stop_on_failure: bool
    completed: int
    current_iteration: int | None = None
    current_value: str | None = None
    created_at: datetime
    completed_at: datetime | None = None
    runs: list[RunBatchMemberOut] = Field(default_factory=list)

    model_config = {"from_attributes": True}


# ---------------------------------------------------------------------------
# Adapter / SAP BO / Automic schemas
# ---------------------------------------------------------------------------

class RunProgressOut(BaseModel):
    run_id: str
    status: str
    total_tests: int = 0
    completed_tests: int = 0
    current_job: str | None = None
    percent_complete: int = Field(default=0, ge=0, le=100)
    current_step: int | None = None
    held_step: int | None = None


class StepProgressOut(BaseModel):
    state: Literal[
        "queued", "running", "over_estimate", "running_unknown", "held",
        "done", "not_recorded", "not_run", "carried_over", "interrupted",
    ]
    percent: int | None = None
    label: str


class StepTimingOut(BaseModel):
    step_id: str | None = None
    step_index: int
    job_name: str
    job_type: str | None = None
    job_family: str = "other"
    status: str
    attempt: int = 0
    started_at: str | None = None
    finished_at: str | None = None
    held_at: str | None = None
    hold_ended_at: str | None = None
    runtime_seconds: float | None = None
    estimate_seconds: float | None = None
    held_seconds: float = 0.0
    progress: StepProgressOut


class RunTimingOut(BaseModel):
    run_id: str
    status: str
    server_time: str
    started_at: str | None = None
    completed_at: str | None = None
    elapsed_seconds: float | None = None
    held_seconds: float = 0.0
    active_seconds: float | None = None
    jobs_total: int = 0
    jobs_done: int = 0
    timing_recorded: bool = False
    steps: list[StepTimingOut] = Field(default_factory=list)


class SequenceRunTimingOut(BaseModel):
    run_id: str
    status: str
    started_at: datetime | None = None
    completed_at: datetime | None = None
    elapsed_seconds: float | None = None
    held_seconds: float = 0.0
    active_seconds: float | None = None


class BODocOut(BaseModel):
    id: str
    name: str
    folder: str = ""


class BOReportOut(BaseModel):
    id: str
    name: str
    report_index: int = 0


class BODocRanOnOut(BaseModel):
    document_ids: list[str]
    supported: bool = True


class BOParamOut(BaseModel):
    id: int
    name: str = ""
    type: str = ""
    mandatory: bool = False
    default: str = ""


class BOParamAnswer(BaseModel):
    id: int
    type: str
    value: str


class BOReportDownloadRequest(BaseModel):
    format: str = "xlsx"
    parameters: list[BOParamAnswer] = []


class AdapterTestOut(BaseModel):
    ok: bool
    message: str
    latency_ms: int = 0
    # REST-API-only: the redacted request/response pair the config UI's
    # inspector renders. Optional so the SAP BO, database and AWS adapters
    # that share this schema keep emitting exactly what they emit today.
    exchange: dict | None = None


class AutomicJobStatusOut(BaseModel):
    identifier: str
    identifier_type: str
    status: str
    environment: str
    checked_at: datetime


class BOTestRequest(BaseModel):
    config_id: int


class BOLogonRequest(BaseModel):
    config_id: int
    auth_type: Literal["secEnterprise", "secWinAD", "secLDAP", "secSAPR3"] | None = None


class BOLogoffRequest(BaseModel):
    config_id: int


class BOAuthSessionOut(BaseModel):
    ok: bool
    message: str
    auth_scheme: Literal["x-sap-logontoken", "basic", "config"]
    token: str | None = None
    latency_ms: int = 0


class RestApiTestRequest(BaseModel):
    config_id: int
    endpoint_name: str


class RestApiPreviewRequest(BaseModel):
    config_id: int
    endpoint_name: str
    limit: int = 50


class AutomicLookupRequest(BaseModel):
    config_id: int
    identifier: str
    id_type: Literal["run_id", "job_name"] = "job_name"


class SAPDSTestRequest(BaseModel):
    config_id: int


class SAPDSLookupRequest(BaseModel):
    config_id: int
    identifier: str
    id_type: Literal["run_id", "job_name"] = "run_id"
    repository: str | None = None


class SAPDSJobStatusOut(BaseModel):
    identifier: str
    identifier_type: str
    repository: str
    status: str
    environment: str
    checked_at: datetime


class SAPDSJobCreateRequest(BaseModel):
    name: str
    job_name: str
    description: str | None = None
    tags: list[str] = Field(default_factory=lambda: ["ds_job"])
    repository: str | None = None
    job_params: dict[str, Any] | None = None
    poll_interval_s: float = 5.0
    timeout_s: float = 600.0



class BOJobCreateRequest(BaseModel):
    name: str
    title: str
    doc_id: str
    # One tab of the document, or "" for SAP's whole-document export.
    report_id: str = ""
    key_columns: list[str]
    format: str = "xlsx"
    # Prompt answers already collected in the Adapters tab (e.g. the date
    # prompt), carried into job.params.bo_parameters so the Job Launcher
    # editor shows them without a separate "Load from report" click.
    parameters: list[BOParamAnswer] = []


class AutomicJobCreateRequest(BaseModel):
    name: str
    job_name: str | None = None
    run_id: str | None = None

    @model_validator(mode="after")
    def validate_identifier(self) -> "AutomicJobCreateRequest":
        if not self.job_name and not self.run_id:
            raise ValueError("job_name or run_id is required")
        return self


class AutomicJobSummary(BaseModel):
    name: str
    status: str


class AutomicBulkImportRequest(BaseModel):
    config_id: int
    job_names: list[str] = Field(min_length=1)


class AutomicBulkImportResponse(BaseModel):
    imported: list[JobDefinition]
    errors: dict[str, str] = Field(default_factory=dict)


class TestCompareOut(BaseModel):
    test_name: str
    status_a: str | None = None
    status_b: str | None = None
    duration_a: float | None = None
    duration_b: float | None = None
    mismatches_a: int | None = None
    mismatches_b: int | None = None
    result_id_a: int | None = None
    result_id_b: int | None = None


class RunCompareOut(BaseModel):
    run_a: RunStatusOut
    run_b: RunStatusOut
    tests: list[TestCompareOut]
    summary: dict[str, int]


# ---------------------------------------------------------------------------
# Compare tab schemas
# ---------------------------------------------------------------------------

class PdfReadOptionsModel(BaseModel):
    table: int | str | None = None
    number_locale: Literal["en", "eu"] = "en"
    date_order: Literal["dmy", "mdy"] | None = None
    fill_down: bool = True
    table_settings: dict[str, Any] = Field(default_factory=dict)

    @field_validator("table")
    @classmethod
    def _validate_table(cls, v: int | str | None) -> int | str | None:
        if isinstance(v, int) and v < 1:
            raise ValueError("table must be >= 1")
        return v

    @field_validator("table_settings")
    @classmethod
    def _validate_table_settings(cls, v: dict[str, Any]) -> dict[str, Any]:
        bad = set(v) - ALLOWED_TABLE_SETTINGS
        if bad:
            raise ValueError(f"unsupported table_settings: {sorted(bad)}")
        return v

    def to_options(self) -> PdfReadOptions:
        return PdfReadOptions(
            table=self.table,
            number_locale=self.number_locale,
            date_order=self.date_order,
            fill_down=self.fill_down,
            table_settings=dict(self.table_settings),
        )


class BOPdfPreviewTableOut(BaseModel):
    index: int
    header: list[str]
    rows: int
    pages: list[int]
    fragments: int


class BOPdfPreviewChosenOut(BaseModel):
    index: int
    header: list[str]
    column_types: dict[str, str]
    sample_rows: list[list[Any]]
    suggested_key: str | None = None


class BOPdfPreviewPromptOut(BaseModel):
    label: str
    value: str


class BOPdfPreviewRequest(BaseModel):
    source: SourceConfig
    doc_id: str | None = None
    report_id: str | None = None


class BOPdfPreviewOut(BaseModel):
    pages: int
    tables: list[BOPdfPreviewTableOut] = Field(default_factory=list)
    chosen: BOPdfPreviewChosenOut | None = None
    choose_error: str | None = None
    prompts: list[BOPdfPreviewPromptOut] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class SourceConfig(BaseModel):
    source_type: Literal["live", "path", "upload", "api", "run"]
    config_id: int | None = None
    doc_id: str | None = None
    report_id: str | None = None
    format: Literal["csv", "xlsx", "xls", "pdf"] = "xlsx"
    pdf: PdfReadOptionsModel | None = None
    file_path: str | None = None
    file_content_b64: str | None = None
    file_name: str | None = None
    api_endpoint_name: str | None = None
    # Prompt answers for a live source, answered before the export is pulled —
    # same contract as BOReportDownloadRequest.parameters and a bo_report job's
    # params["bo_parameters"]. Without these, a prompted report exports with
    # whatever answers were last saved on the document.
    bo_parameters: list[BOParamAnswer] = Field(default_factory=list)
    # For source_type == "run": re-use a past job's own persisted pull instead
    # of fetching live/path/upload/api. job_name picks which job's TestResult
    # inside that run to read — a run may hold many jobs' results.
    run_id: str | None = None
    job_name: str | None = None

    @property
    def is_pdf(self) -> bool:
        if self.format == "pdf":
            return True
        for name in (self.file_name, self.file_path):
            if name and name.lower().endswith(".pdf"):
                return True
        return False

    @model_validator(mode="after")
    def validate_source(self) -> "SourceConfig":
        if self.source_type == "live" and self.config_id is None:
            raise ValueError("config_id required for live source")
        if self.source_type == "path" and not self.file_path:
            raise ValueError("file_path required for path source")
        if self.source_type == "upload" and not self.file_content_b64:
            raise ValueError("file_content_b64 required for upload source")
        if self.source_type == "api" and (self.config_id is None or not self.api_endpoint_name):
            raise ValueError("config_id and api_endpoint_name required for api source")
        if self.source_type == "run" and (not self.run_id or not self.job_name):
            raise ValueError("run_id and job_name required for run source")
        return self


BOPdfPreviewRequest.model_rebuild()


class AdvancedCompareOptions(BaseModel):
    """Shared advanced options for all tabular comparison endpoints."""
    float_tolerance: float = Field(default=1e-9, gt=0)
    column_tolerances: dict[str, float] = Field(default_factory=dict)
    datetime_tolerance_seconds: float = Field(default=0.0, ge=0)
    case_insensitive_columns: list[str] = Field(default_factory=list)
    whitespace_normalize_columns: list[str] = Field(default_factory=list)
    comparison_backend: Literal["pandas", "polars"] = "pandas"
    mismatch_row_limit: int = Field(default=5000, ge=1)
    sample_frac: float | None = Field(default=None, ge=0.01, le=1.0)
    parallel_columns: bool = False
    parallel_workers: int = Field(default=4, ge=1, le=32)
    # Large-table strategy (see RunSettings). Only SQL-to-SQL compares read
    # from the databases directly; other sources are already in memory, so
    # they ignore it.
    reconciliation_strategy: ReconStrategy = "in_memory"
    pushdown_buckets: int = Field(default=16384, ge=1, le=1_000_000)
    stream_batch_size: int = Field(default=100_000, ge=1_000, le=5_000_000)
    duckdb_memory_limit: str = Field(default="", pattern=DUCKDB_MEMORY_LIMIT_PATTERN)
    auto_stream_rows: int = Field(default=DEFAULT_AUTO_STREAM_ROWS, ge=0)


class BOCompareRequest(BaseModel):
    source_a: SourceConfig
    source_b: SourceConfig
    doc_id: str | None = None
    report_id: str | None = None
    key_columns: list[str] = Field(default_factory=list)
    exclude_columns: list[str] = Field(default_factory=list)
    label_a: str = "Source A"
    label_b: str = "Source B"
    pdf_rewrap: bool = True
    advanced: AdvancedCompareOptions = Field(default_factory=AdvancedCompareOptions)


class DualEnvLaunchRequest(BaseModel):
    config_id_a: int
    config_id_b: int
    source_env_a: str
    target_env_a: str
    source_env_b: str
    target_env_b: str
    job_names: list[str] = Field(default_factory=list)
    run_settings: RunSettings = Field(default_factory=RunSettings)


class DualEnvLaunchOut(BaseModel):
    pair_id: str
    run_id_a: str
    run_id_b: str


class PairSummaryOut(BaseModel):
    pair_id: str
    run_a: RunStatusOut
    run_b: RunStatusOut


class ReconFileCompareRequest(BaseModel):
    stored_run_id: str | None = None
    stored_run_id_b: str | None = None
    file_a_path: str | None = None
    file_a_content_b64: str | None = None
    file_b_path: str | None = None
    file_b_content_b64: str | None = None
    label_a: str = "Run / File A"
    label_b: str = "Production Report"
    file_a_name: str | None = None
    file_b_name: str | None = None
    key_columns: list[str] | None = None
    exclude_columns: list[str] = Field(default_factory=list)
    advanced: AdvancedCompareOptions = Field(default_factory=AdvancedCompareOptions)

    @model_validator(mode="after")
    def validate_sources(self) -> "ReconFileCompareRequest":
        sources_a = [self.stored_run_id, self.file_a_path, self.file_a_content_b64]
        sources_b = [self.stored_run_id_b, self.file_b_path, self.file_b_content_b64]
        if sum(bool(value) for value in sources_a) != 1:
            raise ValueError("Source A requires exactly one stored run, file path, or upload")
        if sum(bool(value) for value in sources_b) != 1:
            raise ValueError("Source B requires exactly one stored run, file path, or upload")
        return self


class MultiFileCompareRequest(BaseModel):
    """Ad-hoc (no saved job) multi-file reconciliation, run once from the
    Compare tab. ``file_mapping`` is the same config shape a saved
    ``multi_file`` job's ``params.file_mapping`` uses (see
    ``etl_framework.reconciliation.file_mapping.FileMappingSpec.from_params``),
    but this phase only supports ``kind: "local"`` on both sides -- see the
    Phase 7 plan doc for why.

    Alternatively, ``run_id`` + ``job_name`` re-compares the file pairs a
    saved multi_file job's run already persisted, instead of re-discovering
    files from ``file_mapping``'s source/target roots. Exactly one of
    ``file_mapping`` or ``run_id``+``job_name`` must be set.
    """
    label_a: str = "Source A"
    label_b: str = "Source B"
    key_columns: list[str] | None = None
    exclude_columns: list[str] = Field(default_factory=list)
    file_mapping: dict[str, Any] | None = None
    run_id: str | None = None
    job_name: str | None = None
    advanced: AdvancedCompareOptions = Field(default_factory=AdvancedCompareOptions)

    @model_validator(mode="after")
    def validate_source(self) -> "MultiFileCompareRequest":
        has_run_ref = bool(self.run_id or self.job_name)
        if has_run_ref and not (self.run_id and self.job_name):
            raise ValueError("run_id and job_name must both be set for a run-reference multi-file compare")
        if has_run_ref and self.file_mapping:
            raise ValueError("file_mapping and run_id/job_name are mutually exclusive")
        if not has_run_ref and not self.file_mapping:
            raise ValueError("multi-file compare requires either file_mapping or run_id + job_name")
        return self


class PreviewFileMappingRequest(BaseModel):
    """Body for POST /api/jobs/preview-file-mapping. ``file_mapping`` is the
    same config shape used inside a saved multi_file job's
    ``params.file_mapping`` (see FileMappingSpec.from_params). Local sources
    need nothing else; s3/sftp/scp sources need ``credentials_ref`` set on
    the relevant side, matching the ``name`` of a saved ``FileServerProfile``
    (see ``api/services/multi_file_remote.py``'s ``resolve_file_server_profile``)
    -- there is no separate inline-credentials path any more; profiles are
    the only way to authenticate a remote source, at preview time or launch
    time alike.
    """
    file_mapping: dict[str, Any] = Field(...)
    # Variables resolve as for a run launched with this Config (global defaults when omitted).
    config_id: int | None = None


class SQLCompareRequest(BaseModel):
    config_id_a: int
    config_id_b: int
    query_a: str
    query_b: str
    label_a: str = "Source A"
    label_b: str = "Source B"
    connection_a: str | None = None
    connection_b: str | None = None
    key_columns: list[str] = Field(default_factory=list)
    exclude_columns: list[str] = Field(default_factory=list)
    chunk_size: int = Field(default=10_000, ge=0)
    advanced: AdvancedCompareOptions = Field(default_factory=AdvancedCompareOptions)


class DataSourceSpec(BaseModel):
    model_config = ConfigDict(extra="allow")

    source_type: Literal["sql", "file", "aws_athena", "aws_glue", "gcp_bigquery", "sap_bo", "api"] | str
    config_id: int | None = None
    connection_name: str | None = None
    query_or_table: str | None = None
    file_path: str | None = None
    file_b64: str | None = None
    file_name: str | None = None
    endpoint_url: str | None = None
    http_method: str | None = "GET"
    headers: dict[str, str] | None = None
    bo_doc_id: str | None = None
    bo_report_id: str | None = None
    athena_database: str | None = None
    athena_output_location: str | None = None
    athena_workgroup: str | None = None
    glue_database: str | None = None
    glue_table: str | None = None
    maximum_bytes_billed: int | None = None


class MatrixCompareRequest(BaseModel):
    source_a: DataSourceSpec
    source_b: DataSourceSpec
    label_a: str = "Source A"
    label_b: str = "Source B"
    key_columns: list[str] = Field(default_factory=list)
    exclude_columns: list[str] = Field(default_factory=list)
    numeric_tolerance: float = 0.0
    ignore_case: bool = False
    trim_whitespace: bool = True
    comparison_backend: Literal["pandas", "polars"] = "pandas"

    def to_advanced_options(self, compare_columns: list[str]) -> AdvancedCompareOptions:
        """Matrix exposes flat scalars rather than a nested ``advanced`` object,
        so every caller that needs an AdvancedCompareOptions derives one here --
        keeping CompareService.compare_matrix and the difference-export
        recomputation from drifting apart.

        ``compare_columns`` is the union of both frames' columns: ignore_case /
        trim_whitespace are all-column switches, whereas AdvancedCompareOptions
        takes explicit column lists.
        """
        return AdvancedCompareOptions(
            float_tolerance=self.numeric_tolerance if self.numeric_tolerance > 0 else 1e-9,
            case_insensitive_columns=compare_columns if self.ignore_case else [],
            whitespace_normalize_columns=compare_columns if self.trim_whitespace else [],
            comparison_backend=self.comparison_backend,
        )


class MismatchAcceptRequest(BaseModel):
    note: str = Field(min_length=1)
    accepted_by: str | None = None


class MismatchRejectRequest(BaseModel):
    note: str = Field(min_length=1)
    rejected_by: str | None = None


class MismatchDecisionOut(BaseModel):
    id: int
    accepted: bool
    accepted_note: str | None = None
    accepted_at: datetime | None = None
    accepted_by: str | None = None
    rejected: bool = False
    rejected_note: str | None = None
    rejected_at: datetime | None = None
    rejected_by: str | None = None
    result_status_updated: bool = False


MismatchAcceptOut = MismatchDecisionOut


class DifferenceExportRequest(BaseModel):
    format: Literal["csv", "csv_grouped", "csv_split", "parquet", "json", "html"] = "csv"


class DifferenceExportStatusOut(BaseModel):
    export_id: str
    run_id: str
    format: Literal["csv", "csv_grouped", "csv_split", "parquet", "json", "html"]
    status: Literal["PENDING", "RUNNING", "COMPLETED", "FAILED"]
    row_count: int = 0
    error_message: str | None = None
    artifact_path: str | None = None
    created_at: datetime | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    recomputed_at: datetime | None = None
    metadata: dict[str, Any] | None = None


# ---------------------------------------------------------------------------
# Column Stats schemas
# ---------------------------------------------------------------------------

class ColumnStatsRequest(BaseModel):
    source_a: SourceConfig
    source_b: SourceConfig
    doc_id: str | None = None
    report_id: str | None = None
    label_a: str = "Source A"
    label_b: str = "Source B"
    query_name: str = "stats_compare"
    float_tolerance: float = Field(default=1e-9, gt=0)
    row_count_tolerance: int = Field(default=0, ge=0)


class ColumnStatsDiffOut(BaseModel):
    column: str
    metric: str
    source_value: Any
    target_value: Any
    delta: float | None = None


class ColumnStatsOut(BaseModel):
    query_name: str
    source_env: str
    target_env: str
    executed_at: datetime
    diffs: list[ColumnStatsDiffOut]
    has_diffs: bool
    diff_by_column: dict[str, list[ColumnStatsDiffOut]]


# ---------------------------------------------------------------------------
# Mismatch Diff schemas
# ---------------------------------------------------------------------------

class MismatchRecordOut(BaseModel):
    """A MismatchRecord not yet persisted to DB (no id field)."""
    column_name: str | None = None
    key_values: dict | None = None
    source_value: str | None = None
    target_value: str | None = None
    mismatch_type: str | None = None
    delta: float | None = None
    relative_delta: float | None = None


class MismatchDiffRequest(BaseModel):
    run_id_a: str
    run_id_b: str
    query_name: str | None = None
    run_a_label: str = "Run A"
    run_b_label: str = "Run B"


class MismatchDiffOut(BaseModel):
    query_name: str
    run_a_label: str
    run_b_label: str
    compared_at: datetime
    new: list[MismatchRecordOut]
    resolved: list[MismatchRecordOut]
    persistent: list[MismatchRecordOut]
    summary: dict[str, int]
    has_regressions: bool


class BulkMismatchAcceptRequest(BaseModel):
    result_ids: list[int] = Field(min_length=1)
    note: str = Field(min_length=1, max_length=1000)
    accepted_by: str | None = None


class BulkOverrideRequest(BaseModel):
    result_ids: list[int] = Field(min_length=1)
    reason: str = Field(min_length=1, max_length=4000)


class BulkDecisionOut(BaseModel):
    accepted_mismatch_count: int = 0
    result_status_updated: int = 0
    result_ids: list[int] = Field(default_factory=list)


class BulkMismatchDecisionRequest(BaseModel):
    decision: Literal["accept", "reject"]
    note: str = Field(min_length=1, max_length=1000)
    decided_by: str | None = None
    search: str | None = None
    column: str | None = None
    mismatch_type: MismatchTypeFilter | None = None
    status: MismatchStatusFilter | None = None


class BulkMismatchDecisionOut(BaseModel):
    decision: str
    matched_count: int = 0
    decided_count: int = 0
    result_status_updated: bool = False


S3FileFormat = Literal["csv", "json", "parquet", "orc"]


class S3MetadataRequest(BaseModel):
    config_id: int
    bucket: str
    key: str


class S3RowCountRequest(BaseModel):
    config_id: int
    bucket: str
    key: str
    fmt: S3FileFormat


class S3PartitionsRequest(BaseModel):
    config_id: int
    bucket: str
    prefix: str


class S3ValidateFormatRequest(BaseModel):
    config_id: int
    bucket: str
    key: str
    fmt: S3FileFormat
    expected_schema: dict[str, str] | None = None


class GcsMetadataRequest(BaseModel):
    config_id: int
    bucket: str
    key: str


class GcsRowCountRequest(BaseModel):
    config_id: int
    bucket: str
    key: str
    fmt: S3FileFormat


class GcsPartitionsRequest(BaseModel):
    config_id: int
    bucket: str
    prefix: str


class GcsValidateFormatRequest(BaseModel):
    config_id: int
    bucket: str
    key: str
    fmt: S3FileFormat
    expected_schema: dict[str, str] | None = None


class GlueConfigRequest(BaseModel):
    config_id: int


class GlueTablesRequest(BaseModel):
    config_id: int
    database: str


class GlueTableRequest(BaseModel):
    config_id: int
    database: str
    table: str


class GlueCatalogCompareRequest(BaseModel):
    config_id: int
    source_database: str
    source_table: str
    target_database: str
    target_table: str
    compare_location: bool = True
    compare_formats: bool = True
    compare_partitions: bool = True


class AthenaStartQueryRequest(BaseModel):
    config_id: int
    database: str | None = None
    query: NonEmptyStr
    output_location: NonEmptyStr
    workgroup: str | None = None


class AthenaQueryStatusRequest(BaseModel):
    config_id: int
    query_execution_id: str


class AthenaQueryResultsRequest(BaseModel):
    config_id: int
    query_execution_id: str
    max_rows: int = Field(default=100, ge=0)


class AthenaRunQueryRequest(BaseModel):
    config_id: int
    database: str | None = None
    query: NonEmptyStr
    output_location: NonEmptyStr
    workgroup: str | None = None
    poll_interval_seconds: float = Field(default=0.2, ge=0)
    max_attempts: int = Field(default=20, ge=1)
    max_rows: int = Field(default=100, ge=0)


class AthenaStartQueryOut(BaseModel):
    query_execution_id: str


class AthenaQueryStatusOut(BaseModel):
    query_execution_id: str
    state: str
    state_change_reason: str | None = None
    submission_time: datetime | None = None
    completion_time: datetime | None = None
    engine_execution_time_ms: int | None = None
    data_scanned_bytes: int | None = None


class AthenaQueryResultsOut(BaseModel):
    columns: list[str]
    rows: list[dict[str, str | None]]


class AthenaRunQueryOut(BaseModel):
    query_execution_id: str
    status: AthenaQueryStatusOut
    results: AthenaQueryResultsOut
    dq_metrics: dict[str, Any]


class ObjectMetadataOut(BaseModel):
    bucket: str
    key: str
    size_bytes: int
    last_modified: datetime
    etag: str
    storage_class: str
    content_type: str


class RowCountOut(BaseModel):
    bucket: str
    key: str
    fmt: S3FileFormat
    row_count: int
    engine: Literal["s3_select", "pyarrow_footer", "stream_scan"]


class PartitionEntryOut(BaseModel):
    values: dict[str, str]
    object_count: int
    row_count: int | None = None


class PartitionSchemeOut(BaseModel):
    columns: list[str]
    entries: list[PartitionEntryOut]


class FormatValidationOut(BaseModel):
    bucket: str
    key: str
    fmt: S3FileFormat
    parsed: bool
    schema_ok: bool | None = None
    missing_columns: list[str] = Field(default_factory=list)
    extra_columns: list[str] = Field(default_factory=list)


class GlueDatabasesOut(BaseModel):
    databases: list[str]


class GlueTablesOut(BaseModel):
    database: str
    tables: list[str]


class GlueTableOut(BaseModel):
    database: str
    table: str
    columns: list[dict[str, str]]
    partition_keys: list[dict[str, str]]
    location: str | None = None
    input_format: str | None = None
    output_format: str | None = None
    table_type: str | None = None


class GlueCatalogCompareOut(BaseModel):
    match: bool
    source: dict[str, Any]
    target: dict[str, Any]
    diff: dict[str, Any]


def _reject_bool_int(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("must be an integer, not boolean")
    return value


class BigQueryQueryRequest(BaseModel):
    config_id: int
    query: NonEmptyStr
    max_rows: int = Field(default=100, ge=0)
    maximum_bytes_billed: int | None = Field(default=None, gt=0)
    timeout_seconds: float = Field(default=300.0, gt=0)

    @field_validator("maximum_bytes_billed", "max_rows", mode="before")
    @classmethod
    def _no_bool(cls, v: Any) -> Any:
        return _reject_bool_int(v)


class BigQueryDryRunRequest(BaseModel):
    config_id: int
    query: NonEmptyStr
    maximum_bytes_billed: int | None = Field(default=None, gt=0)
    timeout_seconds: float = Field(default=300.0, gt=0)

    @field_validator("maximum_bytes_billed", mode="before")
    @classmethod
    def _no_bool(cls, v: Any) -> Any:
        return _reject_bool_int(v)


class BigQueryQueryOut(BaseModel):
    job_id: str | None = None
    state: str
    error: str | None = None
    total_bytes_processed: int | None = None
    total_bytes_billed: int | None = None
    cache_hit: bool | None = None
    columns: list[str] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    total_rows: int = 0
    rows_sampled: bool = False
    dq_metrics: dict[str, Any] = Field(default_factory=dict)


class BigQueryDryRunOut(BaseModel):
    job_id: str | None = None
    state: str
    error: str | None = None
    total_bytes_processed: int | None = None
    total_bytes_billed: int | None = None
    cache_hit: bool | None = None
    columns: list[str] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    total_rows: int = 0
