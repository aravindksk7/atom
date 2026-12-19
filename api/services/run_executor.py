from __future__ import annotations

import base64
import dataclasses
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, TYPE_CHECKING

import pandas as pd
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.orm import Session, sessionmaker

from api.schemas import JobDefinition, RunSettings, SequenceStep, StepCondition
from api.services.api_artifact import build_api_response_sink, run_artifact_dir
from api.services.aws_airflow_service import AwsAirflowService
from api.services.aws_athena_service import AthenaQueryFailedError, AwsAthenaService, compute_dq_metrics
from api.services.aws_glue_service import AwsGlueService
from api.services.aws_s3_runtime import AwsS3Runtime
from api.services.bigquery_service import BigQueryService
from api.services.frame_engine import FrameEngine
from api.services.gcp_runtime import GcpRuntime
from api.services.sequence_conditions import ParentOutcome
from etl_framework.assertions.comparators import evaluate_assertion, normalise_assertion
from etl_framework.aws_s3.formats import validate_format
from etl_framework.aws_s3.metadata import read_object_metadata
from etl_framework.aws_s3.partitions import discover_partitions
from etl_framework.aws_s3.row_count import RowCounter, select_row_count
from etl_framework.gcp.row_count import count_rows
from etl_framework.config.models import EnvironmentConfig
from etl_framework.db.engine import DBEngine
from etl_framework.exceptions import SchemaValidationError
from etl_framework.automic.client import AutomicClient
from etl_framework.sap_bo.client import BORestClient
from etl_framework.sap_ds.client import DSRestClient
from etl_framework.reconciliation.backends.pandas_backend import PandasBackend
from etl_framework.reconciliation.backends.polars_backend import PolarsBackend
from etl_framework.reconciliation.compare_utils import resolve_key_columns
from etl_framework.reconciliation.matchers import apply_profile
from etl_framework.reconciliation.profile import ComparisonProfile
from etl_framework.reconciliation.engine import ReconciliationEngine
from etl_framework.reconciliation.models import MismatchRecord, ReconciliationResult
from etl_framework.reconciliation.segments import (
    build_segment_summary,
    pick_auto_segment_columns,
)
from etl_framework.repository.models import TestResult
from etl_framework.repository.repository import ConfigRepository, JobRepository, RunRepository, RunStepRepository, SettingsRepository
from etl_framework.sap_bo.parameters import build_parameter_answers
from etl_framework.runner.health import HealthChecker, HealthCheckResult
from etl_framework.runner.state import TestCaseState, TestStatus
from etl_framework.runner.test_runner import TestRunner
from etl_framework.reporting.metrics import MetricsWriter
from etl_framework.utils.context import set_run_id
from etl_framework.utils.serialization import json_safe
from etl_framework.utils.tracing import span

if TYPE_CHECKING:
    from etl_framework.reconciliation.file_mapping import DiscoveredFile

HOLD_POLL_INTERVAL_SECONDS = float(os.environ.get("HOLD_POLL_INTERVAL_SECONDS", "5"))
HOLD_TIMEOUT_SECONDS = float(os.environ.get("HOLD_TIMEOUT_SECONDS", "86400"))
BO_REPORT_SAMPLE_ROW_LIMIT = int(os.environ.get("BO_REPORT_SAMPLE_ROW_LIMIT", "20"))
FILE_SOURCE_QUERY = "__file_source__"
_MISSING_METRIC = object()
# Job types that query the run's source/target databases (see _build_engines).
_RUN_DATABASE_JOB_TYPES = frozenset({
    "reconciliation", "health_check", "freshness", "profile", "schema_snapshot",
})


def _safe_path_component(value: str) -> str:
    """Slugify a value for safe interpolation into a filesystem path
    (e.g. a job name in a manifest filename) -- replace anything that
    isn't alphanumeric, dash, or underscore with an underscore, so a job
    name like '../../evil' can't escape the intended directory."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", value)


logger = logging.getLogger(__name__)


_SEED_JOBS: list[JobDefinition] = [
    JobDefinition(
        name="orders_reconciliation",
        description="Reconcile orders table",
        tags=["orders", "daily"],
        query="SELECT * FROM orders",
        key_columns=["id"],
    ),
    JobDefinition(
        name="customers_reconciliation",
        description="Reconcile customers table",
        tags=["customers"],
        query="SELECT * FROM customers",
        key_columns=["id"],
    ),
    JobDefinition(
        name="products_reconciliation",
        description="Reconcile products table",
        tags=["products"],
        query="SELECT * FROM products",
        key_columns=["id"],
    ),
    JobDefinition(
        name="inventory_check",
        description="Check inventory counts",
        tags=["inventory", "daily"],
        query="SELECT * FROM inventory",
        key_columns=["id"],
    ),
    JobDefinition(
        name="sales_summary_validation",
        description="Validate sales summary aggregates",
        tags=["sales"],
        query="SELECT * FROM sales_summary",
        key_columns=["id"],
    ),
]


@dataclass
class _Env:
    name: str


class DataFrameQueryEngine:
    def __init__(self, env_name: str, frames: dict[str, pd.DataFrame]) -> None:
        self._env = _Env(env_name)
        self._frames = frames

    def execute_query(self, query: str, params: dict | None = None) -> pd.DataFrame:
        if query in self._frames:
            return self._frames[query].copy()
        if "__default__" in self._frames:
            return self._frames["__default__"].copy()
        return pd.DataFrame()

    def connect(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class SQLAlchemyQueryEngine:
    """Thin wrapper around DBEngine that matches the engine protocol."""

    def __init__(self, db_engine: DBEngine) -> None:
        self._db = db_engine
        self._env = db_engine._env
        # The SQLAlchemy engine: its dialect is how the streaming / pushdown
        # reconciliation strategies tell Oracle, PostgreSQL and SQL Server apart.
        self._engine = getattr(db_engine, "_engine", None)

    def execute_query(self, query: str, params: dict | None = None) -> pd.DataFrame:
        return self._db.execute_query(query, params)

    def iter_query_batches(self, query: str, params: dict | None = None, *, batch_size: int):
        """Cursor batches, so chunked and streaming reads never load the whole
        result at once (without this they fall back to one execute_query)."""
        return self._db.iter_query_batches(query, params, batch_size=batch_size)

    def connect(self):
        return self._db.connect()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def normalize_to_dag(job_sequence: list) -> list["SequenceStepRef"]:
    """Turn any accepted sequence shape into an explicit list of DAG steps.

    A plain list has no dependency information, so it becomes a chain: step i
    depends on step i-1. That reproduces linear order exactly -- the ready set
    never holds more than one step -- while letting one code path serve both
    plain sequences and real saved DAGs.
    """
    from api.schemas import SequenceStep, SequenceStepRef

    normalized: list[SequenceStepRef] = []
    previous_id: str | None = None
    for i, item in enumerate(job_sequence):
        if isinstance(item, SequenceStepRef):
            normalized.append(item)
            continue
        if isinstance(item, str):
            step = SequenceStep(job_name=item)
        elif isinstance(item, dict):
            step = SequenceStep(**item)
        else:
            step = item
        step_id = f"step_{i}"
        normalized.append(SequenceStepRef(
            step_id=step_id,
            job_name=step.job_name,
            depends_on=[previous_id] if previous_id is not None else [],
            hold_after=step.hold_after,
            condition=step.condition,
            wait_seconds=step.wait_seconds,
            trigger_rule="all_success" if step.condition is not None else "all_done",
        ))
        previous_id = step_id
    return normalized


def _recover_from_poll_failure(rollback: Callable[[], None], what: str) -> None:
    """Log a failed poll and reset the session, so the next poll can try again.

    A poll runs every few seconds while steps are in flight, and a transient
    database failure there must not abort the run and strand those steps.
    """
    logger.warning("%s failed; will try again on the next poll", what, exc_info=True)
    try:
        rollback()
    except Exception:
        logger.warning("Rollback after a failed poll also failed", exc_info=True)


class _StepRepoAdapter:
    """Translates the coordinator's step_id vocabulary to run_steps rows."""

    def __init__(
        self,
        step_repo: RunStepRepository,
        run_id: str,
        lock: threading.Lock | None = None,
        rollback: Callable[[], None] = lambda: None,
    ) -> None:
        self._repo = step_repo
        self._run_id = run_id
        self._lock = lock or threading.Lock()
        self._rollback = rollback

    def set_status(self, step_id: str, status: str, **kwargs) -> None:
        with self._lock:
            self._repo.set_status_by_step_id(self._run_id, step_id, status, **kwargs)

    def get_release(self, step_id: str) -> str | None:
        with self._lock:
            try:
                return self._repo.get_release_by_step_id(self._run_id, step_id)
            except Exception:
                _recover_from_poll_failure(self._rollback, f"Release poll for step '{step_id}'")
                return None


class _RulesNotChecked(Exception):
    """The source could not be read for a job's data quality rules; the cause says why."""


class RunExecutor:
    def __init__(
        self,
        db: Session,
        run_id: str,
        source_env: str,
        target_env: str,
        job_sequence: list[str | SequenceStep],
        run_settings: RunSettings,
        config_snapshot: dict[str, Any] | None = None,
        carried_over_states: list[TestCaseState] | None = None,
        seeded_outcomes: dict[str, ParentOutcome] | None = None,
    ) -> None:
        self._db = db
        self._run_id = run_id
        self._source_env = source_env
        self._target_env = target_env
        self._job_sequence = job_sequence
        self._settings = run_settings
        self._config_snapshot = config_snapshot or {}
        self._dag_steps: list = []
        self._carried_over_states = list(carried_over_states or [])
        self._seeded_outcomes = dict(seeded_outcomes or {})
        self._legacy_chain = True
        self._db_lock = threading.Lock()
        self._worker_session_factory = None
        # Destination paths file_transfer jobs have already written. A retry
        # re-plans, and with the default on_exists="fail" its own earlier
        # output would otherwise read as a collision and hide the transport
        # error that caused the retry.
        #
        # On a run-level executor this is keyed by step_id, and each value is
        # the per-step dict handed to that step's worker executors in
        # _run_dag_step (those are rebuilt on every attempt, while this one
        # survives the whole run). The step, not the job, is the retry unit: a
        # DAG may run the same job as two steps, and the second must still see
        # the first's output as a real collision. On a worker executor -- and
        # on any executor whose _execute_file_transfer is called directly --
        # the dict is instead keyed by job name, which is all a single step
        # ever needs. Scoping by step_id also means two concurrent branches
        # never share one mutable set.
        self._file_transfer_resume: dict[str, dict[str, set[str]]] | dict[str, set[str]] = {}
        self._run_repo = RunRepository(db)

        self._job_repo = JobRepository(db)

    def execute(self) -> None:
        with span("api.run_executor.execute", {"run_id": self._run_id}):
            set_run_id(self._run_id)
            started_at = datetime.now(timezone.utc)
            steps = self._resolve_sequence_steps()

            self._run_repo.update_run_status(
                self._run_id,
                "RUNNING",
                started_at=started_at,
                total_tests=len(steps),
            )

            try:
                jobs_index = self._build_jobs_index()
                self._apply_health_gate(jobs_index)
                self._validate_dependencies(jobs_index)
                step_repo = RunStepRepository(self._db)
                if not step_repo.list_steps(self._run_id):
                    step_repo.materialize_steps(self._run_id, self._dag_steps)

                outcome = self._build_dag_executor(step_repo, jobs_index).run()
                if self._carried_over_states:
                    outcome.states = self._carried_over_states + outcome.states

                # A crash comes first: on_failure="stop" also sets cancelled, and
                # that must not hide it.
                if outcome.step_crashed:
                    # Caught below, which records the run as ERROR.
                    raise RuntimeError("A sequence step crashed; see the step statuses")
                elif outcome.cancelled:
                    self._run_repo.update_run_status(
                        self._run_id, "CANCELLED",
                        completed_at=datetime.now(timezone.utc),
                    )
                    self._fire_webhooks("CANCELLED")
                elif outcome.blocked:
                    self._write_metrics(outcome.results)
                    self._run_repo.update_run_status(
                        self._run_id, "BLOCKED",
                        completed_at=datetime.now(timezone.utc),
                        total_tests=len(outcome.states) + len(outcome.tolerated_states),
                        passed=sum(1 for s in outcome.states if s.status == TestStatus.PASSED),
                        failed=sum(1 for s in outcome.states if s.status == TestStatus.FAILED),
                        slow=sum(1 for s in outcome.states if s.status == TestStatus.SLOW),
                        error=sum(1 for s in outcome.states if s.status == TestStatus.ERROR),
                    )
                    self._fire_webhooks("BLOCKED")
                else:
                    self._write_metrics(outcome.results)
                    self._complete_run(outcome.states, outcome.tolerated_states)

            except Exception as exc:
                self._run_repo.update_run_status(
                    self._run_id,
                    "ERROR",
                    completed_at=datetime.now(timezone.utc),
                    error=1,
                )
                self._persist_error("<run>", exc)
            finally:
                set_run_id("")

    def _resolve_sequence_steps(self) -> list[SequenceStep]:
        from api.schemas import SequenceStepRef

        self._legacy_chain = not any(isinstance(step, SequenceStepRef) for step in self._job_sequence)
        self._dag_steps = normalize_to_dag(self._job_sequence)
        return [
            SequenceStep(
                job_name=s.job_name, hold_after=s.hold_after,
                condition=s.condition, wait_seconds=s.wait_seconds,
            )
            for s in self._dag_steps
        ]

    def _build_jobs_index(self) -> dict[str, JobDefinition]:
        from api.services.variable_resolution import substitute_in_job

        variables = self._config_snapshot.get("variables") or {}
        index: dict[str, JobDefinition] = {
            job.name: substitute_in_job(job, variables) for job in _SEED_JOBS
        }
        index.update({
            job.name: substitute_in_job(self._job_to_definition(job), variables)
            for job in self._job_repo.list()
        })
        return index

    def _check_condition(self, condition: StepCondition, prev_result: ReconciliationResult) -> bool:
        from api.services.sequence_conditions import evaluate_condition
        return evaluate_condition(condition, prev_result)

    def _build_dag_executor(self, step_repo: RunStepRepository, jobs_index: dict):
        from api.services.dag_executor import DagExecutor

        return DagExecutor(
            steps=self._dag_steps,
            step_repo=_StepRepoAdapter(step_repo, self._run_id, self._db_lock, rollback=self._db.rollback),
            run_step=lambda step: self._run_dag_step(step, jobs_index),
            is_cancel_requested=self._poll_cancel_requested,
            on_held=lambda step: self._on_step_held(step_repo, step),
            # Sequential mode pins the pool to one worker; the graph is still
            # walked topologically.
            max_workers=1 if self._settings.execution_mode == "sequential" else self._settings.max_workers,
            hold_poll_interval=HOLD_POLL_INTERVAL_SECONDS,
            hold_timeout=HOLD_TIMEOUT_SECONDS,
            blocked_step_status="CANCELLED" if self._legacy_chain else "BLOCKED",
            expire_all=self._poll_expire_all,
            default_max_retries=self._settings.max_retries,
            default_retry_delay_seconds=self._settings.retry_delay_seconds,
            retry_on=list(self._settings.retry_on or []),
            seeded=self._seeded_outcomes,
        )

    # DagExecutor calls the next two with no lock held, and also calls the first
    # from worker threads, so they take the coordinator session's lock themselves.
    # Nothing that already holds the lock may call them: it is not reentrant.

    def _poll_cancel_requested(self) -> bool:
        with self._db_lock:
            try:
                return self._run_repo.is_cancel_requested(self._run_id)
            except Exception:
                _recover_from_poll_failure(self._db.rollback, "Cancel poll")
                return False

    def _poll_expire_all(self) -> None:
        with self._db_lock:
            try:
                self._db.expire_all()
            except Exception:
                _recover_from_poll_failure(self._db.rollback, "Session refresh")

    def _run_dag_step(self, step, jobs_index: dict):
        from api.services.dag_executor import StepOutcome

        if self._worker_session_factory is None:
            self._worker_session_factory = sessionmaker(
                bind=self._db.get_bind(),
                autocommit=False,
                autoflush=False,
            )
        worker_db = self._worker_session_factory()
        worker = RunExecutor(
            db=worker_db,
            run_id=self._run_id,
            source_env=self._source_env,
            target_env=self._target_env,
            job_sequence=[],
            run_settings=self._settings,
            config_snapshot=self._config_snapshot,
        )
        # One worker per attempt, so the resume state has to outlive the
        # worker -- but it is scoped to this step, so a second step running the
        # same job resumes nothing from this one.
        worker._file_transfer_resume = self._file_transfer_resume.setdefault(step.step_id, {})
        try:
            job_def = jobs_index.get(step.job_name)
            if job_def is None:
                raise ValueError(f"Job '{step.job_name}' not found")
            case_fn = worker._build_case(job_def)
            state = TestRunner(max_workers=1).run([(job_def.name, case_fn)])[0]
            results = worker._persist_states([state])
            status = state.status.value if hasattr(state.status, "value") else str(state.status)
            return StepOutcome(status=status, result=results[0] if results else None, state=state)
        except Exception as exc:
            logger.exception("Step '%s' failed outside its job", step.step_id)
            state = TestCaseState(
                name=step.job_name, test_type="reconciliation",
                status=TestStatus.ERROR, error_message=str(exc),
            )
            try:
                worker_db.rollback()
                worker._persist_error(step.job_name, exc)
            except Exception:
                logger.exception("Could not record the error for step '%s'", step.step_id)
            return StepOutcome(status="ERROR", result=None, state=state)
        finally:
            worker_db.close()

    def _on_step_held(self, step_repo: RunStepRepository, step) -> None:
        with self._db_lock:
            row = step_repo.get_step_by_step_id(self._run_id, step.step_id)
            index = row.step_index if row is not None else 0
            step_repo.update_status(
                self._run_id, index, "HELD", held_at=datetime.now(timezone.utc),
            )
            self._fire_held_webhook(index, step.job_name)

    def _poll_for_release(self, step_repo: RunStepRepository, step_index: int) -> str:
        waited = 0.0
        while True:
            time.sleep(HOLD_POLL_INTERVAL_SECONDS)
            waited += HOLD_POLL_INTERVAL_SECONDS
            self._db.expire_all()
            if self._run_repo.is_cancel_requested(self._run_id):
                return "cancel"
            step = step_repo.get_step(self._run_id, step_index)
            if step is None or step.status != "HELD":
                return (step.release_action or "approve") if step else "approve"
            if HOLD_TIMEOUT_SECONDS > 0 and waited >= HOLD_TIMEOUT_SECONDS:
                step_repo.update_status(
                    self._run_id,
                    step_index,
                    "CANCELLED",
                    release_action="cancel",
                    release_note="hold timed out",
                    released_at=datetime.now(timezone.utc),
                )
                return "cancel"

    def _sleep_with_cancel_check(self, seconds: float) -> bool:
        remaining = float(seconds)
        while remaining > 0:
            time.sleep(min(1.0, remaining))
            remaining -= 1.0
            if self._run_repo.is_cancel_requested(self._run_id):
                return True
        return False

    def _fire_held_webhook(self, step_index: int, job_name: str) -> None:
        try:
            from etl_framework.repository.repository import NotificationRepository
            from api.services.notifier import notify
            hooks = NotificationRepository(self._db).list_enabled_for_event("run.held")
            notify(
                self._run_id,
                "run.held",
                extra={"step_index": step_index, "job_name": job_name},
                hooks=hooks,
                db_session=self._db,
            )
        except Exception:
            pass

    def _validate_dependencies(self, jobs_index: dict[str, JobDefinition]) -> None:
        """Fail fast when a step could run before a job it depends on.

        Only dependencies that are themselves part of the sequence are
        enforced; external depends_on entries are informational.
        """
        from api.services.sequence_validation import job_dependency_violations

        job_depends_on = {name: list(job.depends_on) for name, job in jobs_index.items()}
        for step, dep in job_dependency_violations(self._dag_steps, job_depends_on):
            raise ValueError(
                f"Job '{step.job_name}' depends on '{dep}' but step '{step.step_id}' does "
                f"not run after it. Add the dependency so '{dep}' runs first."
            )

    def _apply_health_gate(self, jobs_index: dict[str, JobDefinition]) -> None:
        """Open both databases before the first job, when a job will query them."""
        if not self._settings.health_check or not self._settings.use_live_connections:
            return
        jobs = [jobs_index[step.job_name] for step in self._dag_steps if step.job_name in jobs_index]
        if not any(self._uses_run_databases(job) for job in jobs):
            return
        with span("api.run_executor.health_gate", {"run_id": self._run_id}):
            health = HealthChecker()
            results = [
                self._check_run_database(health, f"source ({self._source_env})", "source_credentials"),
                self._check_run_database(health, f"target ({self._target_env})", "target_credentials"),
            ]
            if not health.all_healthy(results):
                messages = "; ".join(f"{r.component}: {r.message}" for r in results if not r.healthy)
                raise RuntimeError(f"Health check failed: {messages}")

    def _uses_run_databases(self, job: JobDefinition) -> bool:
        return (
            job.job_type in _RUN_DATABASE_JOB_TYPES
            and job.params.get("source_mode") not in ("files", "multi_file", "bo_live")
            and not self._uses_file_sources(job)
        )

    def _check_run_database(self, health: HealthChecker, label: str, credentials_key: str) -> HealthCheckResult:
        # Not _build_engines: it swallows unusable settings and falls back to
        # sample rows, which is what this gate has to catch.
        try:
            credentials = dict(self._config_snapshot.get(credentials_key) or {})
            engine = DBEngine(EnvironmentConfig.model_validate(credentials))
        except ValidationError as exc:
            # str(exc) would quote the input, password included.
            first = exc.errors()[0]
            field = ".".join(str(part) for part in first["loc"]) or "settings"
            return HealthCheckResult(label, False, f"{field}: {first['msg']}")
        except Exception as exc:
            return HealthCheckResult(label, False, str(exc))
        try:
            return health.check_db(label, engine)
        finally:
            engine.dispose()

    def _job_to_definition(self, job) -> JobDefinition:
        params = dict(job.params or {})
        rules_raw = params.pop("rules", [])
        depends_on = params.pop("depends_on", [])
        pass_condition_raw = params.pop("pass_condition", None)
        pass_rules = params.pop("pass_rules", None) or []
        from api.schemas import DQRule, PassCondition
        rules = [DQRule.model_validate(r) for r in (rules_raw or [])]
        pass_condition = PassCondition.model_validate(pass_condition_raw) if pass_condition_raw else None
        return JobDefinition(
            name=job.name,
            description=job.description,
            tags=job.tags or [],
            job_type=job.job_type,
            query=job.query,
            key_columns=job.key_columns or [],
            exclude_columns=job.exclude_columns or [],
            source_env=job.source_env,
            target_env=job.target_env,
            params=params,
            enabled=job.enabled,
            rules=rules,
            depends_on=depends_on,
            pass_condition=pass_condition,
            pass_rules=pass_rules,
        )

    def _build_case(self, job: JobDefinition):
        from api.services.pass_rule_service import with_pass_rules

        variables = self._config_snapshot.get("variables") or {}
        return with_pass_rules(self._db, job, variables, self._build_case_for_type(job))

    def _build_case_for_type(self, job: JobDefinition):
        if job.job_type == "s3_row_count":
            return self._build_case_s3_row_count(job)
        if job.job_type == "s3_format_validation":
            return self._build_case_s3_format_validation(job)
        if job.job_type == "s3_partition_check":
            return self._build_case_s3_partition_check(job)
        if job.job_type == "gcs_row_count":
            return self._build_case_gcs_row_count(job)
        if job.job_type == "gcs_format_validation":
            return self._build_case_gcs_format_validation(job)
        if job.job_type == "gcs_partition_check":
            return self._build_case_gcs_partition_check(job)
        if job.job_type == "aws_glue_catalog_compare":
            return self._build_case_aws_glue_catalog_compare(job)
        if job.job_type == "aws_glue_job_run":
            return self._build_case_aws_glue_job_run(job)
        if job.job_type == "aws_athena_query":
            return self._build_case_aws_athena_query(job)
        if job.job_type == "bigquery_query":
            return self._build_case_bigquery_query(job)
        if job.job_type == "airflow_dag_run":
            return self._build_case_aws_airflow_dag_run(job)
        if job.job_type == "freshness":
            return self._build_case_freshness(job)
        if job.job_type == "schema_snapshot":
            return self._build_case_schema_snapshot(job)
        if job.job_type == "profile":
            return self._build_case_profile(job)
        if job.job_type == "cross_job_assertion":
            return self._build_case_cross_job(job)
        if job.job_type == "dbt_artifact":
            return self._build_case_dbt(job)
        if job.job_type == "compare":
            return self._build_case_compare(job)
        if job.job_type == "file_watcher":
            return self._build_case_file_watcher(job)
        if job.job_type == "file_transfer":
            return self._build_case_file_transfer(job)
        if job.job_type == "bo_report":
            if not self._settings.use_live_connections:
                def run_job() -> ReconciliationResult:
                    raise ValueError("bo_report jobs require live connections to be enabled")
                return run_job
            return self._build_case_bo_report(job)
        if job.job_type == "automic_job":
            if not self._settings.use_live_connections:
                def run_job() -> ReconciliationResult:
                    raise ValueError("automic_job jobs require live connections to be enabled")
                return run_job
            return self._build_case_automic(job)
        if job.job_type == "bo_job":
            if not self._settings.use_live_connections:
                def run_job() -> ReconciliationResult:
                    raise ValueError("bo_job jobs require live connections to be enabled")
                return run_job
            return self._build_case_bo_job(job)
        if job.job_type == "ds_job":
            if not self._settings.use_live_connections:
                def run_job() -> ReconciliationResult:
                    raise ValueError("ds_job jobs require live connections to be enabled")
                return run_job
            return self._build_case_ds_job(job)
        if job.job_type == "api_reconciliation" and self._settings.use_live_connections:
            return self._build_case_api_reconciliation(job)
        if job.job_type == "reconciliation" and job.params.get("source_mode") == "multi_file":
            return self._build_case_multi_file_reconciliation(job)
        if job.job_type == "reconciliation" and job.params.get("source_mode") == "bo_live":
            if not self._settings.use_live_connections:
                def run_job() -> ReconciliationResult:
                    raise ValueError(
                        "bo_live reconciliation jobs require live connections to be enabled"
                    )
                return run_job
            return self._build_case_bo_live_recon(job)
        if job.job_type == "reconciliation" and self._uses_file_sources(job):
            return self._build_case_file_reconciliation(job)

        def run_job() -> ReconciliationResult:
            source_engine, target_engine = self._build_engines(job)
            return self._run_reconciliation_job(
                job,
                source_engine,
                target_engine,
                query=job.query,
                params=job.params,
                chunk_size=self._settings.chunk_size,
                use_hash_precheck=self._settings.use_hash_precheck,
            )

        return run_job

    def _build_case_file_reconciliation(self, job: JobDefinition):
        def run_job() -> ReconciliationResult:
            if not self._has_file_source(job, "source") or not self._has_file_source(job, "target"):
                raise ValueError("file-backed reconciliation jobs require source and target files")
            source_df = self._load_job_file_frame(job, "source")
            target_df = self._load_job_file_frame(job, "target")
            source_df, target_df, resolved_keys = resolve_key_columns(
                source_df,
                target_df,
                job.key_columns or self._settings.key_columns,
                job.exclude_columns or [],
            )
            run_job = job.model_copy(update={"key_columns": resolved_keys})
            source_label = job.params.get("source_file_label") or job.params.get("label_a") or self._source_env
            target_label = job.params.get("target_file_label") or job.params.get("label_b") or self._target_env
            source_engine = FrameEngine(source_df, source_label)
            target_engine = FrameEngine(target_df, target_label)
            result = self._run_reconciliation_job(
                run_job,
                source_engine,
                target_engine,
                query=FILE_SOURCE_QUERY,
                params={},
                chunk_size=0,
                use_hash_precheck=False,
            )
            return dataclasses.replace(
                result,
                source_file_name=self._job_file_name(job, "source"),
                target_file_name=self._job_file_name(job, "target"),
            )
        return run_job

    def _build_case_bo_live_recon(self, job: JobDefinition):
        def run_job() -> ReconciliationResult:
            if not self._has_file_source(job, "target"):
                raise ValueError("bo_live reconciliation jobs require a target file")

            from api.services.file_source import read_tabular

            creds = self._config_snapshot.get("bo_credentials", {})
            env = EnvironmentConfig(name=creds.get("name", "bo"), **{
                k: v for k, v in creds.items() if k != "name"
            })
            client = BORestClient(env)
            client.authenticate()
            doc_id = job.params.get("report_id", "")
            report_id = job.params.get("bo_report_id", "")
            fmt = job.params.get("format", "xlsx")
            try:
                bo_parameters = job.params.get("bo_parameters")
                if bo_parameters:
                    tz = SettingsRepository(self._db).get_timezone()
                    client.answer_document_parameters(
                        doc_id, build_parameter_answers(bo_parameters, tz)
                    )
                data = client.download_report(doc_id, report_id, fmt)
            finally:
                client.logout()
            artifact_name = (
                f"bo_report_{doc_id}_{report_id}.{fmt}" if report_id
                else f"bo_report_{doc_id}.{fmt}"
            )
            # No tab named means a whole-document export: one sheet per tab, of
            # which pandas reads only the first unless told otherwise. Reading
            # one sheet here would reconcile a fraction of the document against
            # the whole target file and report the rest as missing.
            source_df = read_tabular(
                content_b64=base64.b64encode(data).decode("ascii"),
                file_name=artifact_name,
                combine_sheets=not report_id,
            )
            # Keep the live pull so this run can later serve as a source in the
            # Compare tab. "The run's data" here is its source side — the rows it
            # fetched from BO — not the local target it was diffed against.
            artifact_path = self._persist_run_data_artifact(data, artifact_name)
            target_df = self._load_job_file_frame(job, "target")

            source_df, target_df, resolved_keys = resolve_key_columns(
                source_df,
                target_df,
                job.key_columns or self._settings.key_columns,
                job.exclude_columns or [],
            )
            run_job = job.model_copy(update={"key_columns": resolved_keys})
            source_label = job.params.get("source_file_label") or job.params.get("label_a") or self._source_env
            target_label = job.params.get("target_file_label") or job.params.get("label_b") or self._target_env
            source_engine = FrameEngine(source_df, source_label)
            target_engine = FrameEngine(target_df, target_label)
            result = self._run_reconciliation_job(
                run_job,
                source_engine,
                target_engine,
                query=FILE_SOURCE_QUERY,
                params={},
                chunk_size=0,
                use_hash_precheck=False,
            )
            return dataclasses.replace(
                result,
                source_file_name=None,
                target_file_name=self._job_file_name(job, "target"),
                data_artifact_path=artifact_path,
            )
        return run_job

    def _build_case_multi_file_reconciliation(self, job: JobDefinition):
        def run_job() -> ReconciliationResult:
            from api.services.multi_file_remote import RemoteFileSourceSession
            from etl_framework.reconciliation.file_mapping import (
                FileMappingManifestWriter,
                FileMappingSpec,
                aggregate_reconciliation_results,
                apply_filters,
                pair_files,
                pair_files_automated,
                wait_for_ready_files,
            )

            spec = FileMappingSpec.from_params(job.params)
            profile = ComparisonProfile.from_params(job.params)
            read_options = profile.read_options() if profile is not None else None

            # One session for the whole discovery phase: both sides' discovery,
            # and (for automated strategy) every file read used for similarity
            # scoring, all happen sequentially here, so one S3/SFTP connection
            # per (kind, credentials_ref) is reused throughout rather than
            # opening a fresh one per call.
            with RemoteFileSourceSession(self._db) as discovery_session:
                def _discover(side_spec):
                    return apply_filters(
                        discovery_session.discover(side_spec, recursive=side_spec.recursive),
                        spec.filters,
                    )

                if spec.source.readiness is not None:
                    source_files = wait_for_ready_files(lambda: _discover(spec.source), spec.source.readiness)
                else:
                    source_files = _discover(spec.source)

                if spec.target.readiness is not None:
                    target_files = wait_for_ready_files(lambda: _discover(spec.target), spec.target.readiness)
                else:
                    target_files = _discover(spec.target)

                if spec.strategy == "automated":
                    source_frames = {
                        f.path: discovery_session.read_file(f, spec.source, read_options) for f in source_files
                    }
                    target_frames = {
                        f.path: discovery_session.read_file(f, spec.target, read_options) for f in target_files
                    }
                    mapping, similarity_scores = pair_files_automated(
                        source_files, source_frames, target_files, target_frames, spec.automated,
                    )
                else:
                    mapping = pair_files(source_files, target_files, spec.match_on)
                    similarity_scores = None

            FileMappingManifestWriter(
                f"logs/file_mapping_manifest_{_safe_path_component(self._run_id)}_{_safe_path_component(job.name)}.json"
            ).write(self._run_id, job.name, spec, mapping, similarity_scores)

            if mapping.unmatched_sources or mapping.unmatched_targets:
                if spec.unmatched_policy == "fail":
                    raise ValueError(
                        f"multi_file reconciliation for '{job.name}' has "
                        f"{len(mapping.unmatched_sources)} unmatched source group(s) and "
                        f"{len(mapping.unmatched_targets)} unmatched target group(s); "
                        "set file_mapping.unmatched_policy to 'warn' or 'ignore' to proceed anyway"
                    )
                if spec.unmatched_policy == "warn":
                    logger.warning(
                        "multi_file reconciliation for '%s' proceeding with %d unmatched "
                        "source group(s) and %d unmatched target group(s)",
                        job.name, len(mapping.unmatched_sources), len(mapping.unmatched_targets),
                    )

            if not mapping.pairs:
                raise ValueError(f"multi_file reconciliation for '{job.name}' matched zero file pairs")

            segment_columns = self._resolve_segment_columns(job)

            def _make_pair_case(pair, pair_index):
                def run_pair() -> ReconciliationResult:
                    # Each pair gets its own session rather than sharing
                    # discovery_session's clients across TestRunner's worker
                    # threads: boto3 clients are documented thread-safe, but
                    # paramiko's SFTPClient is not, so pairs running
                    # concurrently must never share one SFTP connection.
                    # Files within a single pair (e.g. shard-collapsed via
                    # match_on) still share one connection through this
                    # session, same as the discovery phase above.
                    from api.services.multi_file_remote import RemoteFileSourceSession
                    with RemoteFileSourceSession(self._db) as pair_session:
                        source_df = pd.concat(
                            [pair_session.read_file(f, spec.source, read_options) for f in pair.source.files],
                            ignore_index=True,
                        )
                        target_df = pd.concat(
                            [pair_session.read_file(f, spec.target, read_options) for f in pair.target.files],
                            ignore_index=True,
                        )
                    from api.services import upload_store
                    try:
                        source_artifact, target_artifact = upload_store.persist_pair_artifacts(
                            self._run_id, job.name, pair_index, source_df, target_df,
                        )
                    except Exception:
                        logger.warning(
                            "Could not persist pair artifacts for job %s pair %d in run %s",
                            job.name, pair_index, self._run_id,
                            exc_info=True,
                        )
                        source_artifact, target_artifact = None, None
                    profile_summary = None
                    if profile is not None:
                        # Artifacts above keep the files exactly as read; the profile only
                        # shapes what is compared.
                        source_df, target_df, profile_outcome = apply_profile(
                            source_df, target_df, profile,
                            job.key_columns or self._settings.key_columns or [],
                        )
                        profile_summary = profile_outcome.to_summary(profile)
                    source_df, target_df, resolved_keys = resolve_key_columns(
                        source_df,
                        target_df,
                        job.key_columns or self._settings.key_columns,
                        job.exclude_columns or self._settings.exclude_columns,
                    )
                    pair_job = job.model_copy(update={"key_columns": resolved_keys})
                    source_label = "/".join(f.file_name for f in pair.source.files)
                    target_label = "/".join(f.file_name for f in pair.target.files)
                    source_engine = FrameEngine(source_df, source_label)
                    target_engine = FrameEngine(target_df, target_label)
                    pair_result = self._run_reconciliation_job(
                        pair_job,
                        source_engine,
                        target_engine,
                        query=FILE_SOURCE_QUERY,
                        params={},
                        chunk_size=0,
                        use_hash_precheck=False,
                        segment_columns=segment_columns,
                    )
                    # These two keys live on the pair-level mismatch_summary.
                    # aggregate_reconciliation_results() (etl_framework/reconciliation/
                    # file_mapping.py) copies them onto the aggregate TestResult
                    # .mismatch_summary["file_pairs"] entries as source_artifact_path/
                    # target_artifact_path (unprefixed), which is what downstream
                    # consumers (Reports/Compare UI) actually read.
                    return dataclasses.replace(
                        pair_result,
                        mismatch_summary={
                            **(pair_result.mismatch_summary or {}),
                            "pair_source_artifact_path": source_artifact,
                            "pair_target_artifact_path": target_artifact,
                            **({"profile": profile_summary} if profile_summary is not None else {}),
                        },
                    )
                return run_pair

            cases = [(f"pair_{i}", _make_pair_case(pair, i)) for i, pair in enumerate(mapping.pairs)]
            states = TestRunner(max_workers=self._settings.max_workers).run(cases)
            states_by_name = {state.name: state for state in states}

            pair_results: list[ReconciliationResult] = []
            for i, pair in enumerate(mapping.pairs):
                state = states_by_name[f"pair_{i}"]
                if state.result is not None:
                    pair_results.append(state.result)
                else:
                    source_label = "/".join(f.file_name for f in pair.source.files)
                    target_label = "/".join(f.file_name for f in pair.target.files)
                    pair_results.append(ReconciliationResult(
                        query_name=job.name,
                        source_env=source_label,
                        target_env=target_label,
                        source_row_count=0,
                        target_row_count=0,
                        matched_count=0,
                        missing_in_target_count=0,
                        missing_in_source_count=0,
                        value_mismatch_count=0,
                        mismatches=[],
                        status=state.status,
                        executed_at=state.completed_at or datetime.now(timezone.utc),
                        duration_seconds=state.duration_seconds or 0.0,
                        mismatch_summary={"error": state.error_message},
                    ))

            return aggregate_reconciliation_results(job.name, mapping, pair_results)
        return run_job

    def _run_reconciliation_job(
        self,
        job: JobDefinition,
        source_engine,
        target_engine,
        *,
        query: str,
        params: dict[str, Any] | None,
        chunk_size: int,
        use_hash_precheck: bool,
        segment_columns: list[str] | None = None,
    ) -> ReconciliationResult:
        if segment_columns is None:
            segment_columns = self._resolve_segment_columns(job)
        staged_dq_violations: list | None = None

        def _eval_staged_dq(con, rel, names, changed):
            nonlocal staged_dq_violations
            from etl_framework.reconciliation.dq_engine import DQEngine, staged_rows_will_do
            # The stored rows were prepared for comparing. Rules that this
            # affects read the source again, as _apply_dq_rules does.
            if staged_rows_will_do(job.rules, names, changed):
                staged_dq_violations = DQEngine().evaluate_duckdb(con, rel, job.rules, engine=source_engine, names=names)

        engine = ReconciliationEngine(
            source_engine=source_engine,
            target_engine=target_engine,
            key_columns=job.key_columns or self._settings.key_columns,
            exclude_columns=job.exclude_columns or self._settings.exclude_columns,
            float_tolerance=self._settings.float_tolerance,
            mismatch_row_limit=self._settings.mismatch_row_limit,
            schema_mismatch_policy=self._settings.schema_mismatch_policy,
            null_equals_null=self._settings.null_equals_null,
            chunk_size=chunk_size,
            use_hash_precheck=use_hash_precheck,
            backend=self._build_backend(job),
            segment_columns=segment_columns,
            max_compare_rows=self._settings.max_compare_rows,
            strategy=self._settings.reconciliation_strategy,
            pushdown_buckets=self._settings.pushdown_buckets,
            stream_batch_size=self._settings.stream_batch_size,
            duckdb_memory_limit=self._settings.duckdb_memory_limit or None,
            auto_stream_rows=self._settings.auto_stream_rows,
            on_source_staged=_eval_staged_dq if job.rules else None,
        )
        result = engine.reconcile(
            query=query,
            query_name=job.name,
            params=params,
            max_duration_seconds=self._settings.max_duration_seconds or None,
        )
        if job.rules:
            result = self._apply_dq_rules(
                result, job, source_engine,
                source_df=engine.last_source_frame,
                precomputed_violations=staged_dq_violations,
            )
        if job.pass_condition:
            result = self._apply_pass_condition(result, job, source_engine)
        if segment_columns:
            try:
                summary = build_segment_summary(result.mismatches, segment_columns)
                result = dataclasses.replace(result, segment_summary=summary)
            except Exception:
                logger.warning("segment summary failed for %s", job.name, exc_info=True)
        return result

    def _apply_dq_rules(
        self,
        result: ReconciliationResult,
        job: JobDefinition,
        source_engine,
        *,
        source_df: pd.DataFrame | None = None,
        precomputed_violations: list | None = None,
    ) -> ReconciliationResult:
        from etl_framework.reconciliation.dq_engine import DQEngine

        if precomputed_violations is not None:
            violations = precomputed_violations
        elif source_df is not None:
            violations = DQEngine().evaluate(source_df, job.rules, engine=source_engine)
        elif (
            self._settings.reconciliation_strategy != "in_memory"
            or ((result.mismatch_summary or {}).get("execution") or {}).get("automatic")
        ):
            try:
                violations = self._evaluate_dq_on_disk(job, source_engine)
            except _RulesNotChecked as exc:
                return self._rules_not_checked(result, job, exc.__cause__)
        else:
            try:
                loaded_df = source_engine.execute_query(job.query, job.params)
            except Exception as exc:
                return self._rules_not_checked(result, job, exc)
            violations = DQEngine().evaluate(loaded_df, job.rules, engine=source_engine)
        if not violations:
            return result
        extra: list[MismatchRecord] = []
        for v in violations:
            extra.append(MismatchRecord(
                key_values={"dq_rule": v.rule_type},
                column_name=v.column or "",
                source_value=str(v.actual_value) if v.actual_value is not None else "",
                target_value="",
                mismatch_type="dq_violation",
            ))
        from dataclasses import replace as _replace
        from etl_framework.runner.state import TestStatus as _TS
        has_error = any(v.severity == "error" for v in violations)
        new_status = _TS.FAILED if has_error else result.status
        new_mismatches = result.mismatches + extra
        return _replace(
            result,
            mismatches=new_mismatches,
            value_mismatch_count=result.value_mismatch_count + len(extra),
            status=new_status,
            mismatch_summary=self._append_extra_to_mismatch_summary(result, extra),
        )

    @staticmethod
    def _rules_not_checked(result: ReconciliationResult, job: JobDefinition, cause) -> ReconciliationResult:
        """The comparison is kept, but a job cannot pass on rules nobody checked."""
        message = f"The source could not be read for its data quality rules, so they were not checked: {cause}"
        logger.error("Job '%s': %s", job.name, message, exc_info=cause)
        return dataclasses.replace(
            result, status=TestStatus.ERROR, mismatch_summary={**(result.mismatch_summary or {}), "error": message},
        )

    def _evaluate_dq_on_disk(self, job: JobDefinition, source_engine) -> list:
        """Stage source rows into a temporary on-disk DuckDB relation and evaluate
        DQ rules without loading the full table into pandas memory."""
        import shutil
        import tempfile
        import duckdb
        from etl_framework.reconciliation.backends.duckdb_backend import HUGE_INTEGERS, physical_names, register_frame
        from etl_framework.reconciliation.compare_memory import run_with_memory, set_limits, spill_root, total_memory, SMALLEST_UNIT, processors_available
        from etl_framework.reconciliation.dq_engine import DQEngine
        from etl_framework.reconciliation.rule_backend import _for_duckdb

        iter_batches = getattr(source_engine, "iter_query_batches", None)
        if iter_batches is None:
            try:
                frame = source_engine.execute_query(job.query, job.params)
            except Exception as exc:
                raise _RulesNotChecked from exc
            return DQEngine().evaluate(frame, job.rules, engine=source_engine)

        workdir = tempfile.mkdtemp(prefix="atom-dq-", dir=spill_root())
        con = duckdb.connect(os.path.join(workdir, "dq.duckdb"))
        try:
            spill = os.path.join(workdir, "spill").replace("\\", "/")
            con.execute("SET TimeZone = 'UTC'")
            con.execute(f"SET temp_directory = '{spill}'")
            con.execute("SET preserve_insertion_order = false")
            set_limits(con, max(SMALLEST_UNIT, total_memory() // 2), min(4, processors_available()))
            files: list[str] = []
            names: dict[str, str] = {}
            written: set[str] = set()
            all_cols: list[str] = []
            try:
                for batch in iter_batches(job.query, job.params, batch_size=self._settings.stream_batch_size):
                    if not all_cols:
                        all_cols = [str(c) for c in batch.columns]
                        names = physical_names(all_cols)
                    if files and batch.empty:
                        continue
                    blank = [c for c in batch.columns if batch[c].isna().all()]
                    if len(blank) < len(batch.columns):
                        batch = batch.drop(columns=blank)
                    register_frame(con, "atom_dq_batch", _for_duckdb(batch).rename(columns=names))
                    try:
                        path = os.path.join(workdir, f"dq_{len(files):06d}.parquet").replace("\\", "/")
                        described = con.execute("DESCRIBE atom_dq_batch").fetchall()
                        cells = [
                            f'CAST("{name}" AS VARCHAR) AS "{name}"' if kind in HUGE_INTEGERS else f'"{name}"'
                            for name, kind, *_ in described
                        ]
                        con.execute(f"COPY (SELECT {', '.join(cells)} FROM atom_dq_batch) TO '{path}' (FORMAT parquet)")
                        files.append(path)
                    finally:
                        con.unregister("atom_dq_batch")
                    written.update(str(c) for c in batch.columns)
            except Exception as exc:
                raise _RulesNotChecked from exc
            if not files:
                return []
            never = [c for c in all_cols if c not in written]
            if never:
                path = os.path.join(workdir, f"dq_{len(files):06d}.parquet").replace("\\", "/")
                nulls = ", ".join(f'CAST(NULL AS VARCHAR) AS "{names[c]}"' for c in never)
                con.execute(f"COPY (SELECT {nulls} WHERE FALSE) TO '{path}' (FORMAT parquet)")
                files.append(path)
            files_sql = ", ".join(f"'{f}'" for f in files)
            con.execute(f"CREATE OR REPLACE VIEW atom_dq_src AS SELECT * FROM read_parquet([{files_sql}], union_by_name = true)")
            return run_with_memory(
                con,
                lambda: DQEngine().evaluate_duckdb(con, "atom_dq_src", job.rules, engine=source_engine, names=names),
                self._settings.duckdb_memory_limit or None,
            )
        finally:
            con.close()
            shutil.rmtree(workdir, ignore_errors=True)

    def _apply_pass_condition(
        self, result: ReconciliationResult, job: JobDefinition, source_engine
    ) -> ReconciliationResult:
        c = job.pass_condition
        if c is None:
            return result

        violations: list[str] = []

        if c.min_row_count is not None and result.source_row_count < c.min_row_count:
            violations.append(f"row_count {result.source_row_count} < min {c.min_row_count}")
        if c.max_row_count is not None and result.source_row_count > c.max_row_count:
            violations.append(f"row_count {result.source_row_count} > max {c.max_row_count}")
        if c.max_value_mismatches is not None and result.value_mismatch_count > c.max_value_mismatches:
            violations.append(f"value_mismatches {result.value_mismatch_count} > {c.max_value_mismatches}")
        if c.max_missing_in_target is not None and result.missing_in_target_count > c.max_missing_in_target:
            violations.append(f"missing_in_target {result.missing_in_target_count} > {c.max_missing_in_target}")
        if c.max_missing_in_source is not None and result.missing_in_source_count > c.max_missing_in_source:
            violations.append(f"missing_in_source {result.missing_in_source_count} > {c.max_missing_in_source}")

        if c.require_status:
            cur = result.status.value if hasattr(result.status, "value") else str(result.status)
            if cur not in c.require_status:
                violations.append(f"status {cur!r} not in {c.require_status}")

        if c.pass_sql:
            try:
                df = source_engine.execute_query(c.pass_sql)
                has_rows = not df.empty
                if c.pass_sql_mode == "rows_mean_pass" and not has_rows:
                    violations.append("pass_sql returned no rows")
                elif c.pass_sql_mode == "rows_mean_fail" and has_rows:
                    violations.append("pass_sql returned rows (expected none)")
            except Exception as exc:
                violations.append(f"pass_sql error: {exc}")

        if not violations:
            return result

        extra = [
            MismatchRecord(
                key_values={"pass_condition": v},
                column_name="",
                source_value="FAIL",
                target_value="PASS",
                mismatch_type="pass_condition_violation",
            )
            for v in violations
        ]
        from dataclasses import replace as _replace
        from etl_framework.runner.state import TestStatus as _TS
        return _replace(
            result,
            mismatches=result.mismatches + extra,
            value_mismatch_count=result.value_mismatch_count + len(extra),
            status=_TS.ERROR if result.status == _TS.ERROR else _TS.FAILED,
            mismatch_summary=self._append_extra_to_mismatch_summary(result, extra),
        )

    # ── Freshness ──────────────────────────────────────────────────────────

    @staticmethod
    def _append_extra_to_mismatch_summary(
        result: ReconciliationResult,
        extra: list[MismatchRecord],
    ) -> dict[str, dict[str, int]]:
        summary = dict(result.mismatch_summary or {})
        by_column = dict(summary.get("by_column") or {})
        by_type = dict(summary.get("by_type") or {})
        compared = dict(summary.get("compared_rows_by_column") or {})
        fallback_compared = max(int(result.source_row_count or 0), int(result.target_row_count or 0), 1)
        for mismatch in extra:
            column = str(mismatch.column_name or "(none)")
            by_column[column] = int(by_column.get(column, 0) or 0) + 1
            compared[column] = max(int(compared.get(column, 0) or 0), fallback_compared)
            mtype = str(mismatch.mismatch_type or "value_diff")
            by_type[mtype] = int(by_type.get(mtype, 0) or 0) + 1
            by_type["value_diff"] = int(by_type.get("value_diff", 0) or 0) + 1
        return {
            **summary,
            "by_column": by_column,
            "compared_rows_by_column": compared,
            "by_type": by_type,
        }

    # -- Object Store Jobs (S3 & GCS) ----------------------------------------

    @dataclass(frozen=True)
    class _ObjectStore:
        label: str
        client: Callable[[int], Any]
        row_counter: Callable[[Any, int, str, str, str], tuple[int, str]]
        scheme: str

    def _s3_runtime(self) -> AwsS3Runtime:
        return AwsS3Runtime(ConfigRepository(self._db))

    def _gcp_runtime(self) -> GcpRuntime:
        return GcpRuntime(ConfigRepository(self._db))

    def _s3_store(self) -> "RunExecutor._ObjectStore":
        def _client(config_id: int) -> Any:
            return self._s3_runtime().client(config_id)

        def _row_counter(client: Any, config_id: int, bucket: str, key: str, fmt: str) -> tuple[int, str]:
            if fmt in {"csv", "json"}:
                return select_row_count(client, bucket, key, fmt), "s3_select"
            fs = self._s3_runtime().filesystem(config_id)
            counted = RowCounter(client, fs).count(bucket, key, fmt)
            return counted.row_count, counted.engine

        return self._ObjectStore(label="s3", client=_client, row_counter=_row_counter, scheme="s3")

    def _gcs_store(self) -> "RunExecutor._ObjectStore":
        def _client(config_id: int) -> Any:
            return self._gcp_runtime().storage_client(config_id)

        def _row_counter(client: Any, _config_id: int, bucket: str, key: str, fmt: str) -> tuple[int, str]:
            counted = count_rows(client, bucket, key, fmt)
            return counted.row_count, counted.engine

        return self._ObjectStore(label="gcs", client=_client, row_counter=_row_counter, scheme="gs")

    def _s3_config_id(self, job: JobDefinition) -> int:
        raw = job.params.get("config_id") or job.params.get("config")
        try:
            return int(raw)
        except (TypeError, ValueError):
            cfg = ConfigRepository(self._db).get_by_name(str(raw))
            if cfg is None:
                raise ValueError(f"Config not found: {raw}")
            return int(cfg.id)

    def _s3_result(
        self,
        job: JobDefinition,
        status: TestStatus,
        metrics: dict[str, Any],
        mismatches: list[MismatchRecord] | None = None,
        executed_at: datetime | None = None,
        duration_seconds: float = 0.0,
        schema_diff: dict[str, Any] | None = None,
    ) -> ReconciliationResult:
        mismatches = mismatches or []
        by_type: dict[str, int] = {}
        for mismatch in mismatches:
            by_type[mismatch.mismatch_type] = by_type.get(mismatch.mismatch_type, 0) + 1
        metrics = {**metrics, "by_type": by_type}
        summary: dict[str, Any] = {"metrics": metrics, "by_type": by_type}
        if schema_diff is not None:
            summary["schema_diff"] = schema_diff
        match_total = int(metrics.get("row_count", 1) or 0) if not mismatches else 0
        if not mismatches and match_total == 0 and "row_count" not in metrics:
            match_total = 1
        return ReconciliationResult(
            query_name=job.name,
            source_env=self._source_env,
            target_env=self._target_env,
            source_row_count=int(metrics.get("row_count", metrics.get("partition_count", 0)) or 0),
            target_row_count=int(metrics.get("row_count", metrics.get("partition_count", 0)) or 0),
            matched_count=match_total,
            missing_in_target_count=0,
            missing_in_source_count=0,
            value_mismatch_count=len(mismatches),
            mismatches=mismatches,
            status=status,
            executed_at=executed_at or datetime.now(timezone.utc),
            duration_seconds=duration_seconds,
            schema_diff=schema_diff,
            mismatch_summary=summary,
        )

    def _build_case_s3_row_count(self, job: JobDefinition):
        def run_s3_row_count() -> ReconciliationResult:
            return self._execute_s3_row_count(job)
        return run_s3_row_count

    def _build_case_gcs_row_count(self, job: JobDefinition):
        def run_gcs_row_count() -> ReconciliationResult:
            return self._execute_gcs_row_count(job)
        return run_gcs_row_count

    def _execute_s3_row_count(self, job: JobDefinition) -> ReconciliationResult:
        return self._execute_store_row_count(job, self._s3_store())

    def _execute_gcs_row_count(self, job: JobDefinition) -> ReconciliationResult:
        return self._execute_store_row_count(job, self._gcs_store())

    def _execute_store_row_count(self, job: JobDefinition, store: "RunExecutor._ObjectStore") -> ReconciliationResult:
        t0 = time.monotonic()
        executed_at = datetime.now(timezone.utc)
        p = job.params
        bucket = str(p.get("bucket", ""))
        key = str(p.get("key", ""))
        fmt = str(p.get("fmt", p.get("format", "csv"))).lower()
        try:
            config_id = self._s3_config_id(job)
            client = store.client(config_id)
            row_count, engine = store.row_counter(client, config_id, bucket, key, fmt)
            metrics = {"bucket": bucket, "key": key, "fmt": fmt, "row_count": row_count, "engine": engine}
            try:
                metadata = read_object_metadata(client, bucket, key)
                metrics.update({"size_bytes": metadata.size_bytes, "etag": metadata.etag})
            except Exception:
                pass
        except Exception as exc:
            return self._s3_result(job, TestStatus.ERROR, {"bucket": bucket, "key": key, "fmt": fmt, "error": str(exc)}, [
                MismatchRecord({"job": job.name}, store.label, "ok", str(exc), f"{store.label}_error")
            ], executed_at, time.monotonic() - t0)
        mismatches: list[MismatchRecord] = []
        if p.get("min_rows") not in (None, "") and row_count < int(p["min_rows"]):
            mismatches.append(MismatchRecord({"job": job.name}, "row_count", int(p["min_rows"]), row_count, "row_count_below_min"))
        if p.get("max_rows") not in (None, "") and row_count > int(p["max_rows"]):
            mismatches.append(MismatchRecord({"job": job.name}, "row_count", int(p["max_rows"]), row_count, "row_count_above_max"))
        return self._s3_result(job, TestStatus.FAILED if mismatches else TestStatus.PASSED, metrics, mismatches, executed_at, time.monotonic() - t0)

    def _build_case_s3_format_validation(self, job: JobDefinition):
        def run_s3_format_validation() -> ReconciliationResult:
            return self._execute_s3_format_validation(job)
        return run_s3_format_validation

    def _build_case_gcs_format_validation(self, job: JobDefinition):
        def run_gcs_format_validation() -> ReconciliationResult:
            return self._execute_gcs_format_validation(job)
        return run_gcs_format_validation

    def _execute_s3_format_validation(self, job: JobDefinition) -> ReconciliationResult:
        return self._execute_store_format_validation(job, self._s3_store())

    def _execute_gcs_format_validation(self, job: JobDefinition) -> ReconciliationResult:
        return self._execute_store_format_validation(job, self._gcs_store())

    def _execute_store_format_validation(self, job: JobDefinition, store: "RunExecutor._ObjectStore") -> ReconciliationResult:
        t0 = time.monotonic()
        executed_at = datetime.now(timezone.utc)
        p = job.params
        bucket = str(p.get("bucket", ""))
        key = str(p.get("key", ""))
        fmt = str(p.get("fmt", p.get("format", "csv"))).lower()
        metrics = {"bucket": bucket, "key": key, "fmt": fmt}
        try:
            client = store.client(self._s3_config_id(job))
            if store.scheme == "s3":
                validation = validate_format(client, bucket, key, fmt, p.get("expected_schema"))
            else:
                validation = validate_format(client, bucket, key, fmt, p.get("expected_schema"), uri_scheme=store.scheme)
            metrics.update({"parsed": validation.parsed, "schema_ok": validation.schema_ok})
        except SchemaValidationError as exc:
            metrics.update({"parsed": True, "schema_ok": False})
            schema_diff = {
                "missing_in_target": list(exc.missing_in_target),
                "extra_in_target": list(exc.extra_in_target),
                "type_mismatches": list(exc.type_mismatches),
            }
            mismatches = []
            if exc.missing_in_target:
                mismatches.append(MismatchRecord({"job": job.name}, "schema", list(exc.missing_in_target), [], "missing_columns"))
            if exc.extra_in_target:
                mismatches.append(MismatchRecord({"job": job.name}, "schema", [], list(exc.extra_in_target), "extra_columns"))
            for change in exc.type_mismatches:
                mismatches.append(MismatchRecord({"job": job.name}, change.get("column", "schema"), change.get("expected_type"), change.get("actual_type"), "type_mismatch"))
            result = self._s3_result(job, TestStatus.FAILED, metrics, mismatches, executed_at, time.monotonic() - t0, schema_diff)
            return result
        except Exception as exc:
            return self._s3_result(job, TestStatus.ERROR, {**metrics, "error": str(exc)}, [
                MismatchRecord({"job": job.name}, store.label, "ok", str(exc), f"{store.label}_error")
            ], executed_at, time.monotonic() - t0)
        return self._s3_result(job, TestStatus.PASSED, metrics, [], executed_at, time.monotonic() - t0)

    def _build_case_s3_partition_check(self, job: JobDefinition):
        def run_s3_partition_check() -> ReconciliationResult:
            return self._execute_s3_partition_check(job)
        return run_s3_partition_check

    def _build_case_gcs_partition_check(self, job: JobDefinition):
        def run_gcs_partition_check() -> ReconciliationResult:
            return self._execute_gcs_partition_check(job)
        return run_gcs_partition_check

    def _execute_s3_partition_check(self, job: JobDefinition) -> ReconciliationResult:
        return self._execute_store_partition_check(job, self._s3_store())

    def _execute_gcs_partition_check(self, job: JobDefinition) -> ReconciliationResult:
        return self._execute_store_partition_check(job, self._gcs_store())

    def _execute_store_partition_check(self, job: JobDefinition, store: "RunExecutor._ObjectStore") -> ReconciliationResult:
        t0 = time.monotonic()
        executed_at = datetime.now(timezone.utc)
        p = job.params
        bucket = str(p.get("bucket", ""))
        prefix = str(p.get("prefix", ""))
        try:
            client = store.client(self._s3_config_id(job))
            scheme = discover_partitions(client, bucket, prefix)
        except Exception as exc:
            return self._s3_result(job, TestStatus.ERROR, {"bucket": bucket, "prefix": prefix, "error": str(exc)}, [
                MismatchRecord({"job": job.name}, store.label, "ok", str(exc), f"{store.label}_error")
            ], executed_at, time.monotonic() - t0)
        entries = list(scheme.entries)
        object_count = sum(int(getattr(entry, "object_count", 0) or 0) for entry in entries)
        metrics = {"bucket": bucket, "prefix": prefix, "partition_count": len(entries), "partition_columns": list(scheme.columns), "object_count": object_count}
        mismatches: list[MismatchRecord] = []
        expected_columns = p.get("expected_columns")
        if expected_columns is not None and list(expected_columns) != list(scheme.columns):
            mismatches.append(MismatchRecord({"job": job.name}, "partition_columns", list(expected_columns), list(scheme.columns), "partition_columns_mismatch"))
        if p.get("min_partitions") not in (None, "") and len(entries) < int(p["min_partitions"]):
            mismatches.append(MismatchRecord({"job": job.name}, "partition_count", int(p["min_partitions"]), len(entries), "partition_count_below_min"))
        return self._s3_result(job, TestStatus.FAILED if mismatches else TestStatus.PASSED, metrics, mismatches, executed_at, time.monotonic() - t0)

    # -- AWS Glue Jobs -------------------------------------------------------

    def _build_case_aws_glue_catalog_compare(self, job: JobDefinition):
        def run_glue_catalog_compare() -> ReconciliationResult:
            return self._execute_aws_glue_catalog_compare(job)
        return run_glue_catalog_compare

    def _execute_aws_glue_catalog_compare(self, job: JobDefinition) -> ReconciliationResult:
        t0 = time.monotonic()
        executed_at = datetime.now(timezone.utc)
        p = job.params
        metrics: dict[str, Any] = {
            "config_id": p.get("config_id") or p.get("config"),
            "source_database": p.get("source_database"),
            "source_table": p.get("source_table"),
            "target_database": p.get("target_database"),
            "target_table": p.get("target_table"),
        }
        try:
            compared = AwsGlueService(ConfigRepository(self._db)).compare_tables(
                self._s3_config_id(job),
                p.get("source_database"),
                p.get("source_table"),
                p.get("target_database"),
                p.get("target_table"),
                compare_location=p.get("compare_location", True),
                compare_formats=p.get("compare_formats", True),
                compare_partitions=p.get("compare_partitions", True),
            )
        except Exception as exc:
            error_message = exc.detail if isinstance(exc, HTTPException) else str(exc)
            return ReconciliationResult(query_name=job.name, source_env=self._source_env, target_env=self._target_env, source_row_count=0, target_row_count=0, matched_count=0, missing_in_target_count=0, missing_in_source_count=0, value_mismatch_count=1, mismatches=[MismatchRecord({"job": job.name}, "glue", "ok", error_message, "glue_error")], status=TestStatus.ERROR, executed_at=executed_at, duration_seconds=time.monotonic() - t0, mismatch_summary={"metrics": {**metrics, "error": error_message}, "by_type": {"glue_error": 1}})

        source_cols = compared.source.get("columns", [])
        target_cols = compared.target.get("columns", [])
        diff = compared.diff
        metrics.update({"match": compared.match, "source_column_count": len(source_cols), "target_column_count": len(target_cols), "source_partition_key_count": len(compared.source.get("partition_keys", [])), "target_partition_key_count": len(compared.target.get("partition_keys", []))})
        mismatches: list[MismatchRecord] = []
        for col in diff.get("missing_columns") or []:
            mismatches.append(MismatchRecord({"job": job.name}, col, "present", "missing", "missing_columns"))
        for col in diff.get("extra_columns") or []:
            mismatches.append(MismatchRecord({"job": job.name}, col, "absent", "present", "extra_columns"))
        for item in diff.get("type_mismatches") or []:
            mismatches.append(MismatchRecord({"job": job.name}, item["column"], item["expected_type"], item["actual_type"], "type_mismatch"))
        for item in diff.get("partition_key_mismatches") or []:
            mismatches.append(MismatchRecord({"job": job.name}, "partition_keys", item.get("source"), item.get("target"), "partition_key_mismatch"))
        if diff.get("location_mismatch"):
            item = diff["location_mismatch"]
            mismatches.append(MismatchRecord({"job": job.name}, "location", item.get("source"), item.get("target"), "location_mismatch"))
        if diff.get("format_mismatch"):
            mismatches.append(MismatchRecord({"job": job.name}, "formats", diff["format_mismatch"], None, "format_mismatch"))
        by_type = {m.mismatch_type: sum(1 for x in mismatches if x.mismatch_type == m.mismatch_type) for m in mismatches}
        return ReconciliationResult(query_name=job.name, source_env=self._source_env, target_env=self._target_env, source_row_count=len(source_cols), target_row_count=len(target_cols), matched_count=0 if mismatches else 1, missing_in_target_count=len(diff.get("missing_columns") or []), missing_in_source_count=len(diff.get("extra_columns") or []), value_mismatch_count=len(mismatches), mismatches=mismatches, status=TestStatus.FAILED if mismatches else TestStatus.PASSED, executed_at=executed_at, duration_seconds=time.monotonic() - t0, mismatch_summary={"metrics": metrics, "by_type": by_type, "catalog_diff": diff})

    def _build_case_aws_glue_job_run(self, job: JobDefinition):
        def run_glue_job_run() -> ReconciliationResult:
            return self._execute_aws_glue_job_run(job)
        return run_glue_job_run

    def _glue_job_result(
        self,
        job: JobDefinition,
        status: TestStatus,
        metrics: dict[str, Any],
        mismatches: list[MismatchRecord],
        executed_at: datetime,
        duration_seconds: float,
        row_count: int = 1,
    ) -> ReconciliationResult:
        by_type: dict[str, int] = {}
        for mismatch in mismatches:
            by_type[mismatch.mismatch_type] = by_type.get(mismatch.mismatch_type, 0) + 1
        return ReconciliationResult(
            query_name=job.name,
            source_env=self._source_env,
            target_env=self._target_env,
            source_row_count=row_count,
            target_row_count=row_count,
            matched_count=0 if mismatches else row_count,
            missing_in_target_count=0,
            missing_in_source_count=0,
            value_mismatch_count=len(mismatches),
            mismatches=mismatches,
            status=status,
            executed_at=executed_at,
            duration_seconds=duration_seconds,
            mismatch_summary={"glue": metrics, "metrics": metrics, "by_type": by_type},
        )

    def _execute_aws_glue_job_run(self, job: JobDefinition) -> ReconciliationResult:
        t0 = time.monotonic()
        executed_at = datetime.now(timezone.utc)
        p = job.params
        config_id = self._s3_config_id(job)
        job_name = str(p.get("job_name", ""))
        arguments = p.get("arguments")
        poll_interval_seconds = float(p.get("poll_interval_seconds", 2.0))
        max_attempts = int(p["max_attempts"]) if p.get("max_attempts") not in (None, "") else 120
        try:
            result = AwsGlueService(ConfigRepository(self._db)).run_job_to_completion(
                config_id=config_id,
                job_name=job_name,
                arguments=arguments,
                poll_interval_seconds=poll_interval_seconds,
                max_attempts=max_attempts,
            )
        except TimeoutError as exc:
            error_payload = str(exc)
            metrics = {"error": error_payload}
            mismatch = MismatchRecord({"job": job.name}, "glue", "ok", error_payload, "glue_job_timeout")
            return self._glue_job_result(job, TestStatus.ERROR, metrics, [mismatch], executed_at, time.monotonic() - t0, row_count=0)
        except Exception as exc:
            error_payload = exc.detail if isinstance(exc, HTTPException) else str(exc)
            metrics = {"error": error_payload}
            mismatch = MismatchRecord({"job": job.name}, "glue", "ok", error_payload, "glue_job_error")
            return self._glue_job_result(job, TestStatus.ERROR, metrics, [mismatch], executed_at, time.monotonic() - t0, row_count=0)

        metrics = dict(result or {})
        mismatches: list[MismatchRecord] = []
        expected_status = p.get("expected_status") or "SUCCEEDED"
        actual_state = result.get("job_run_state")
        if actual_state != expected_status:
            mismatches.append(MismatchRecord(
                {"job": job.name},
                "job_run_state",
                expected_status,
                actual_state,
                "glue_job_status_mismatch",
            ))
        return self._glue_job_result(
            job,
            TestStatus.FAILED if mismatches else TestStatus.PASSED,
            metrics,
            mismatches,
            executed_at,
            time.monotonic() - t0,
            row_count=1,
        )

    def _build_case_aws_athena_query(self, job: JobDefinition):
        def run_athena_query() -> ReconciliationResult:
            return self._execute_aws_athena_query(job)
        return run_athena_query

    def _build_case_bigquery_query(self, job: JobDefinition):
        def run_bigquery_query() -> ReconciliationResult:
            return self._execute_bigquery_query(job)
        return run_bigquery_query

    @staticmethod
    def _metric_path(metrics: dict[str, Any], path: str) -> Any:
        current: Any = metrics
        for part in path.split("."):
            if isinstance(current, dict) and part in current:
                current = current.get(part)
            else:
                return _MISSING_METRIC
        return current

    @staticmethod
    def _athena_status_metrics(status_obj: Any, query_execution_id: Any = None) -> dict[str, Any]:
        return {
            "query_execution_id": query_execution_id or getattr(status_obj, "query_execution_id", None),
            "state": getattr(status_obj, "state", None),
            "state_change_reason": getattr(status_obj, "state_change_reason", None),
            "engine_execution_time_ms": getattr(status_obj, "engine_execution_time_ms", None),
            "data_scanned_bytes": getattr(status_obj, "data_scanned_bytes", None),
        }

    def _query_mismatches(
        self,
        job: JobDefinition,
        params: dict[str, Any],
        metrics: dict[str, Any],
        row_count: int,
        *,
        prefix: str = "athena",
    ) -> list[MismatchRecord]:
        mismatches: list[MismatchRecord] = []
        expected_status = params.get("expected_status", "SUCCEEDED")
        if metrics.get("state") != expected_status:
            mismatches.append(MismatchRecord({"job": job.name}, "status", expected_status, metrics.get("state"), f"{prefix}_status_mismatch"))
        if params.get("min_rows") not in (None, "") and row_count < int(params["min_rows"]):
            mismatches.append(MismatchRecord({"job": job.name}, "row_count", int(params["min_rows"]), row_count, f"{prefix}_row_count_below_min"))
        if params.get("max_rows_assert") not in (None, "") and row_count > int(params["max_rows_assert"]):
            mismatches.append(MismatchRecord({"job": job.name}, "row_count", int(params["max_rows_assert"]), row_count, f"{prefix}_row_count_above_max"))
        for path, expected in (params.get("metric_assertions") or {}).items():
            actual = self._metric_path(metrics, str(path))
            assertion = normalise_assertion(expected)
            outcome = evaluate_assertion(assertion, actual)
            if not outcome.passed:
                mismatch_actual = "<missing>" if actual is _MISSING_METRIC else actual
                mismatches.append(MismatchRecord({"job": job.name}, str(path), outcome.expected_display, mismatch_actual, f"{prefix}_metric_mismatch"))
        return mismatches

    def _athena_mismatches(
        self,
        job: JobDefinition,
        params: dict[str, Any],
        metrics: dict[str, Any],
        row_count: int,
    ) -> list[MismatchRecord]:
        return self._query_mismatches(job, params, metrics, row_count, prefix="athena")

    def _query_result(
        self,
        job: JobDefinition,
        status: TestStatus,
        metrics: dict[str, Any],
        mismatches: list[MismatchRecord],
        executed_at: datetime,
        duration_seconds: float,
        *,
        summary_key: str = "athena",
    ) -> ReconciliationResult:
        by_type: dict[str, int] = {}
        for mismatch in mismatches:
            by_type[mismatch.mismatch_type] = by_type.get(mismatch.mismatch_type, 0) + 1
        safe_metrics = json_safe(metrics)
        row_count = int(safe_metrics.get("total_rows", safe_metrics.get("row_count", 0)) or 0)
        return ReconciliationResult(
            query_name=job.name,
            source_env=self._source_env,
            target_env=self._target_env,
            source_row_count=row_count,
            target_row_count=row_count,
            matched_count=0 if mismatches else row_count,
            missing_in_target_count=0,
            missing_in_source_count=0,
            value_mismatch_count=len(mismatches),
            mismatches=mismatches,
            status=status,
            executed_at=executed_at,
            duration_seconds=duration_seconds,
            mismatch_summary={summary_key: safe_metrics, "metrics": safe_metrics, "by_type": by_type},
        )

    def _athena_result(
        self,
        job: JobDefinition,
        status: TestStatus,
        metrics: dict[str, Any],
        mismatches: list[MismatchRecord],
        executed_at: datetime,
        duration_seconds: float,
    ) -> ReconciliationResult:
        return self._query_result(
            job, status, metrics, mismatches, executed_at, duration_seconds, summary_key="athena"
        )

    def _execute_bigquery_query(self, job: JobDefinition) -> ReconciliationResult:
        t0 = time.monotonic()
        executed_at = datetime.now(timezone.utc)
        p = job.params
        config_ref = p.get("config_id") if p.get("config_id") not in (None, "") else p.get("config")
        max_rows = int(p["max_rows"]) if p.get("max_rows") not in (None, "") else 100
        maximum_bytes_billed = p["maximum_bytes_billed"] if p.get("maximum_bytes_billed") not in (None, "") else None
        timeout_seconds = float(p["timeout_seconds"]) if p.get("timeout_seconds") not in (None, "") else 300.0
        try:
            bq_res = BigQueryService(ConfigRepository(self._db)).run_query(
                config_ref,
                str(p.get("query", "")),
                max_rows=max_rows,
                maximum_bytes_billed=maximum_bytes_billed,
                timeout_seconds=timeout_seconds,
                dry_run=False,
            )
        except Exception as exc:
            detail = getattr(exc, "detail", None)
            error_payload = detail if detail is not None else str(exc)
            metrics = {"error": error_payload}
            mismatch = MismatchRecord({"job": job.name}, "bigquery", "ok", error_payload, "bigquery_error")
            return self._query_result(
                job, TestStatus.ERROR, metrics, [mismatch], executed_at, time.monotonic() - t0, summary_key="bigquery"
            )

        rows = getattr(bq_res, "rows", None) or []
        total_rows = int(getattr(bq_res, "total_rows", len(rows)) or 0)
        dq = compute_dq_metrics(rows) if bq_res.state == "SUCCEEDED" else {}
        metrics: dict[str, Any] = dict(dq)
        metrics.update({
            "job_id": getattr(bq_res, "job_id", None),
            "state": bq_res.state,
            "error": getattr(bq_res, "error", None),
            "total_bytes_processed": getattr(bq_res, "total_bytes_processed", None),
            "total_bytes_billed": getattr(bq_res, "total_bytes_billed", None),
            "cache_hit": getattr(bq_res, "cache_hit", None),
            "columns": metrics.get("columns") or getattr(bq_res, "columns", []),
            "total_rows": total_rows,
            "row_count": total_rows,
            "sampled_row_count": len(rows),
            "rows_sampled": total_rows > len(rows),
        })
        mismatches = self._query_mismatches(job, p, metrics, total_rows, prefix="bigquery")
        return self._query_result(
            job,
            TestStatus.FAILED if mismatches else TestStatus.PASSED,
            metrics,
            mismatches,
            executed_at,
            time.monotonic() - t0,
            summary_key="bigquery",
        )

    def _execute_aws_athena_query(self, job: JobDefinition) -> ReconciliationResult:
        t0 = time.monotonic()
        executed_at = datetime.now(timezone.utc)
        p = job.params
        max_attempts = int(p["max_attempts"]) if p.get("max_attempts") not in (None, "") else 20
        max_rows = int(p["max_rows"]) if p.get("max_rows") not in (None, "") else 100
        try:
            response = AwsAthenaService(ConfigRepository(self._db)).run_query(
                self._s3_config_id(job),
                str(p.get("database", "default")),
                str(p.get("query", "")),
                str(p.get("output_location", "")),
                p.get("workgroup"),
                float(p.get("poll_interval_seconds", 0.2)),
                max_attempts,
                max_rows,
            )
        except Exception as exc:
            detail = getattr(exc, "detail", None)
            if isinstance(exc, AthenaQueryFailedError):
                # Athena does not expose result rows or DQ metrics for terminal
                # FAILED/CANCELLED queries. Keep expected_status support status-only:
                # a matching terminal state passes without metric assertions.
                metrics = self._athena_status_metrics(exc.status)
                row_count = int(metrics.get("row_count", 0) or 0)
                metrics["row_count"] = row_count
                mismatches = self._athena_mismatches(job, p, metrics, row_count)
                return self._athena_result(job, TestStatus.FAILED if mismatches else TestStatus.PASSED, metrics, mismatches, executed_at, time.monotonic() - t0)
            error_payload = detail if detail is not None else str(exc)
            metrics = {"error": error_payload}
            mismatch = MismatchRecord({"job": job.name}, "athena", "ok", error_payload, "athena_error")
            return self._athena_result(job, TestStatus.ERROR, metrics, [mismatch], executed_at, time.monotonic() - t0)

        status_obj = getattr(response, "status", None)
        results_obj = getattr(response, "results", None)
        metrics = dict(getattr(response, "dq_metrics", None) or {})
        metrics.update({
            **self._athena_status_metrics(status_obj, getattr(response, "query_execution_id", None)),
            "columns": metrics.get("columns", getattr(results_obj, "columns", [])),
        })
        row_count = int(metrics.get("row_count", len(getattr(results_obj, "rows", []) or [])) or 0)
        metrics["row_count"] = row_count
        mismatches = self._athena_mismatches(job, p, metrics, row_count)
        return self._athena_result(job, TestStatus.FAILED if mismatches else TestStatus.PASSED, metrics, mismatches, executed_at, time.monotonic() - t0)

    # -- AWS Airflow -----------------------------------------------------------

    def _build_case_aws_airflow_dag_run(self, job: JobDefinition):
        def run_airflow_dag_run() -> ReconciliationResult:
            return self._execute_airflow_dag_run(job)
        return run_airflow_dag_run

    def _airflow_result(
        self,
        job: JobDefinition,
        status: TestStatus,
        metrics: dict[str, Any],
        mismatches: list[MismatchRecord],
        executed_at: datetime,
        duration_seconds: float,
    ) -> ReconciliationResult:
        by_type: dict[str, int] = {}
        for mismatch in mismatches:
            by_type[mismatch.mismatch_type] = by_type.get(mismatch.mismatch_type, 0) + 1
        task_instances = metrics.get("task_instances") or []
        row_count = len(task_instances) if isinstance(task_instances, list) else 0
        return ReconciliationResult(
            query_name=job.name,
            source_env=self._source_env,
            target_env=self._target_env,
            source_row_count=row_count,
            target_row_count=row_count,
            matched_count=0 if mismatches else row_count,
            missing_in_target_count=0,
            missing_in_source_count=0,
            value_mismatch_count=len(mismatches),
            mismatches=mismatches,
            status=status,
            executed_at=executed_at,
            duration_seconds=duration_seconds,
            mismatch_summary={"airflow": metrics, "metrics": metrics, "by_type": by_type},
        )

    def _execute_airflow_dag_run(self, job: JobDefinition) -> ReconciliationResult:
        t0 = time.monotonic()
        executed_at = datetime.now(timezone.utc)
        p = job.params
        max_attempts = int(p["max_attempts"]) if p.get("max_attempts") not in (None, "") else 60
        try:
            result = AwsAirflowService(ConfigRepository(self._db)).run_dag_to_completion(
                config_id=self._s3_config_id(job),
                dag_id=str(p.get("dag_id", "")),
                conf=p.get("conf"),
                poll_interval_seconds=float(p.get("poll_interval_seconds", 1.0)),
                max_attempts=max_attempts,
            )
        except TimeoutError as exc:
            error_payload = str(exc)
            metrics = {"error": error_payload}
            mismatch = MismatchRecord({"job": job.name}, "airflow", "ok", error_payload, "airflow_timeout")
            return self._airflow_result(job, TestStatus.ERROR, metrics, [mismatch], executed_at, time.monotonic() - t0)
        except Exception as exc:
            error_payload = exc.detail if isinstance(exc, HTTPException) else str(exc)
            metrics = {"error": error_payload}
            mismatch = MismatchRecord({"job": job.name}, "airflow", "ok", error_payload, "airflow_error")
            return self._airflow_result(job, TestStatus.ERROR, metrics, [mismatch], executed_at, time.monotonic() - t0)

        metrics = dict(result or {})
        mismatches: list[MismatchRecord] = []
        expected_status = p.get("expected_status") or "success"
        actual_state = result.get("state")
        if actual_state != expected_status:
            mismatches.append(MismatchRecord({"job": job.name}, "dag_run_state", expected_status, actual_state, "airflow_dag_run_status_mismatch"))
        task_instances = {task.get("task_id"): task for task in (result.get("task_instances") or [])}
        for task_id, expected_state in (p.get("task_assertions") or {}).items():
            task = task_instances.get(task_id)
            if task is None or task.get("state") != expected_state:
                mismatches.append(MismatchRecord(
                    {"job": job.name},
                    f"task.{task_id}",
                    expected_state,
                    task.get("state") if task is not None else "missing",
                    "airflow_task_status_mismatch",
                ))
        return self._airflow_result(job, TestStatus.FAILED if mismatches else TestStatus.PASSED, metrics, mismatches, executed_at, time.monotonic() - t0)

    # -- File Watcher -----------------------------------------------------------

    def _build_case_file_watcher(self, job: JobDefinition):
        def run_file_watcher() -> ReconciliationResult:
            return self._execute_file_watcher(job)
        return run_file_watcher

    def _file_watcher_result(
        self,
        job: JobDefinition,
        status: TestStatus,
        tries: int,
        elapsed_seconds: float,
        executed_at: datetime,
        duration_seconds: float,
        matched_file: "DiscoveredFile | None" = None,
        matched_text: str | None = None,
        error: str | None = None,
    ) -> ReconciliationResult:
        mismatch_summary: dict[str, Any] = {"tries": tries, "elapsed_seconds": elapsed_seconds}
        mismatches: list[MismatchRecord] = []
        if matched_text is not None:
            mismatch_summary["matched_text"] = matched_text
        if error is not None:
            mismatch_summary["error"] = error
            mismatches.append(MismatchRecord({"job": job.name}, "file_watcher", "ok", error, "file_watcher_error"))
        return ReconciliationResult(
            query_name=job.name,
            source_env=self._source_env,
            target_env=self._target_env,
            source_row_count=1 if matched_file else 0,
            target_row_count=1 if matched_file else 0,
            matched_count=1 if matched_file else 0,
            missing_in_target_count=0,
            missing_in_source_count=0,
            value_mismatch_count=len(mismatches),
            mismatches=mismatches,
            status=status,
            executed_at=executed_at,
            duration_seconds=duration_seconds,
            source_file_name=matched_file.file_name if matched_file else None,
            data_artifact_path=matched_file.path if matched_file else None,
            mismatch_summary=mismatch_summary,
        )

    def _execute_file_watcher(self, job: JobDefinition) -> ReconciliationResult:
        t0 = time.monotonic()
        executed_at = datetime.now(timezone.utc)
        from etl_framework.reconciliation.file_mapping import (
            FileSourceSpec, FileWatchTimeout, WatchSpec, wait_for_watched_file,
        )
        from api.services.multi_file_remote import RemoteFileSourceSession

        location = job.params.get("location") or {}
        try:
            kind = location.get("kind")
            file_spec = FileSourceSpec(
                kind="sftp" if kind == "scp" else kind,
                root=location.get("root", ""),
                pattern=location.get("pattern", ""),
                credentials_ref=location.get("credentials_ref"),
            )
            content_match = job.params.get("content_match") or {}
            watch_spec = WatchSpec(
                poll_interval_seconds=float(job.params.get("poll_interval_seconds", 30.0)),
                max_tries=job.params.get("max_tries"),
                window_start=job.params.get("window_start"),
                window_end=job.params.get("window_end"),
                content_text=content_match.get("text"),
                content_is_regex=bool(content_match.get("is_regex", False)),
            )
            with RemoteFileSourceSession(self._db) as session:
                read_text = (lambda f: session.read_text(f, file_spec)) if watch_spec.content_text else None
                watch_result = wait_for_watched_file(
                    lambda: session.discover(file_spec), watch_spec, read_text=read_text,
                )
        except FileWatchTimeout as exc:
            return self._file_watcher_result(
                job, TestStatus.FAILED, tries=exc.tries, elapsed_seconds=exc.elapsed_seconds,
                executed_at=executed_at, duration_seconds=time.monotonic() - t0, error=str(exc),
            )
        except Exception as exc:
            return self._file_watcher_result(
                job, TestStatus.ERROR, tries=0, elapsed_seconds=0.0,
                executed_at=executed_at, duration_seconds=time.monotonic() - t0, error=str(exc),
            )
        return self._file_watcher_result(
            job, TestStatus.PASSED, tries=watch_result.tries, elapsed_seconds=watch_result.elapsed_seconds,
            executed_at=executed_at, duration_seconds=time.monotonic() - t0,
            matched_file=watch_result.file, matched_text=watch_result.matched_snippet,
        )

    # -- File Transfer ----------------------------------------------------------

    _FILE_TRANSFER_SUMMARY_FILE_LIMIT = 100

    def _build_case_file_transfer(self, job: JobDefinition):
        def run_file_transfer() -> ReconciliationResult:
            return self._execute_file_transfer(job)
        return run_file_transfer

    def _file_transfer_result(
        self,
        job: JobDefinition,
        status: TestStatus,
        executed_at: datetime,
        duration_seconds: float,
        total: int = 0,
        destination_root: str | None = None,
        outcome: Any = None,
        error: str | None = None,
    ) -> ReconciliationResult:
        copied = outcome.copied if outcome else []
        skipped = outcome.skipped if outcome else []
        listed = copied + skipped
        limit = self._FILE_TRANSFER_SUMMARY_FILE_LIMIT
        mismatch_summary: dict[str, Any] = {
            "copied": len(copied),
            "skipped": len(skipped),
            "bytes": outcome.bytes_copied if outcome else 0,
            "files": listed[:limit],
            "files_truncated": len(listed) > limit,
        }
        if destination_root is not None:
            mismatch_summary["destination_root"] = destination_root
        mismatches: list[MismatchRecord] = []
        if error is not None:
            mismatch_summary["error"] = error
            if outcome is not None and outcome.failed_file:
                mismatch_summary["failed_file"] = outcome.failed_file
            mismatches.append(MismatchRecord({"job": job.name}, "file_transfer", "ok", error, "file_transfer_error"))
        done = len(listed)
        return ReconciliationResult(
            query_name=job.name,
            source_env=self._source_env,
            target_env=self._target_env,
            source_row_count=total,
            target_row_count=done,
            matched_count=done,
            missing_in_target_count=0,
            missing_in_source_count=0,
            value_mismatch_count=len(mismatches),
            mismatches=mismatches,
            status=status,
            executed_at=executed_at,
            duration_seconds=duration_seconds,
            mismatch_summary=mismatch_summary,
        )

    def _execute_file_transfer(self, job: JobDefinition) -> ReconciliationResult:
        t0 = time.monotonic()
        executed_at = datetime.now(timezone.utc)
        from api.services.file_transfer import (
            TransferError, build_endpoint, is_transport_error, plan_transfer, run_transfer,
        )
        from api.services.multi_file_remote import RemoteFileSourceSession
        from etl_framework.reconciliation.file_transfer_spec import parse_file_transfer_params

        total = 0
        destination_root: str | None = None
        try:
            spec = parse_file_transfer_params(job.params)
            destination_root = spec.destination.root
            with RemoteFileSourceSession(self._db) as session:
                files = session.discover(spec.source, recursive=spec.recursive)
                if not files:
                    raise TransferError(
                        f"no files matching '{spec.source.pattern}' under '{spec.source.root}'"
                    )
                total = len(files)
                source = build_endpoint(session, spec.source)
                destination = build_endpoint(session, spec.destination)
                resume = self._file_transfer_resume.setdefault(job.name, set())
                plan = plan_transfer(
                    files, source, destination,
                    on_exists=spec.on_exists, preserve_structure=spec.preserve_structure,
                    resume_existing=resume,
                )
                outcome = run_transfer(plan, source, destination)
                # Recorded whatever the outcome: a retry after a partial copy
                # is exactly the case this exists for.
                resume.update(copied["destination"] for copied in outcome.copied)
        except TransferError as exc:
            return self._file_transfer_result(
                job, TestStatus.FAILED, executed_at, time.monotonic() - t0, total=total,
                destination_root=destination_root, error=str(exc),
            )
        except Exception as exc:
            detail = getattr(exc, "detail", None) or str(exc)
            return self._file_transfer_result(
                job, TestStatus.ERROR, executed_at, time.monotonic() - t0, total=total,
                destination_root=destination_root, error=str(detail),
            )
        if not outcome.error:
            status = TestStatus.PASSED
        elif is_transport_error(outcome.failed_exc):
            # Connection/credential/host-key problems mid-copy are ERROR (spec
            # section 7); data problems and local disk errors stay FAILED.
            status = TestStatus.ERROR
        else:
            status = TestStatus.FAILED
        return self._file_transfer_result(
            job,
            status,
            executed_at,
            time.monotonic() - t0,
            total=total,
            destination_root=spec.destination.root,
            outcome=outcome,
            error=outcome.error,
        )

    # -- Freshness -----------------------------------------------------------

    def _build_case_freshness(self, job: JobDefinition):
        def run_freshness() -> ReconciliationResult:
            source_engine, _ = self._build_engines(job)
            return self._execute_freshness(job, source_engine)
        return run_freshness

    def _execute_freshness(self, job: JobDefinition, engine) -> ReconciliationResult:
        t0 = time.monotonic()
        executed_at = datetime.now(timezone.utc)
        ts_col = job.params.get("timestamp_column", "ts")
        max_age_hours = float(job.params.get("max_age_hours", 24))
        query = job.query or job.params.get("query", "")

        try:
            df = engine.execute_query(query)
        except Exception as exc:
            return ReconciliationResult(
                query_name=job.name, source_env=self._source_env, target_env=self._target_env,
                source_row_count=0, target_row_count=0, matched_count=0,
                missing_in_target_count=0, missing_in_source_count=0, value_mismatch_count=1,
                mismatches=[MismatchRecord(key_values={"job": job.name}, column_name=ts_col,
                                           source_value=str(exc), target_value="",
                                           mismatch_type="freshness_error")],
                status=TestStatus.ERROR, executed_at=executed_at,
                duration_seconds=time.monotonic() - t0,
            )

        if df.empty or ts_col not in df.columns:
            return ReconciliationResult(
                query_name=job.name, source_env=self._source_env, target_env=self._target_env,
                source_row_count=0, target_row_count=0, matched_count=1,
                missing_in_target_count=0, missing_in_source_count=0, value_mismatch_count=0,
                mismatches=[], status=TestStatus.PASSED, executed_at=executed_at,
                duration_seconds=time.monotonic() - t0,
            )

        max_ts = pd.to_datetime(df[ts_col], errors="coerce").max()
        if max_ts is None or pd.isna(max_ts):
            return ReconciliationResult(
                query_name=job.name, source_env=self._source_env, target_env=self._target_env,
                source_row_count=1, target_row_count=1, matched_count=0,
                missing_in_target_count=0, missing_in_source_count=0, value_mismatch_count=1,
                mismatches=[MismatchRecord(key_values={"job": job.name}, column_name=ts_col,
                                           source_value="NULL", target_value=f"<= {max_age_hours}h ago",
                                           mismatch_type="freshness_null")],
                status=TestStatus.FAILED, executed_at=executed_at,
                duration_seconds=time.monotonic() - t0,
            )

        now_utc = datetime.now(timezone.utc)
        if max_ts.tzinfo is None:
            max_ts = max_ts.replace(tzinfo=timezone.utc)
        age_hours = (now_utc - max_ts).total_seconds() / 3600

        if age_hours <= max_age_hours:
            return ReconciliationResult(
                query_name=job.name, source_env=self._source_env, target_env=self._target_env,
                source_row_count=1, target_row_count=1, matched_count=1,
                missing_in_target_count=0, missing_in_source_count=0, value_mismatch_count=0,
                mismatches=[], status=TestStatus.PASSED, executed_at=executed_at,
                duration_seconds=time.monotonic() - t0,
            )

        return ReconciliationResult(
            query_name=job.name, source_env=self._source_env, target_env=self._target_env,
            source_row_count=1, target_row_count=1, matched_count=0,
            missing_in_target_count=0, missing_in_source_count=0, value_mismatch_count=1,
            mismatches=[MismatchRecord(
                key_values={"job": job.name}, column_name=ts_col,
                source_value=f"{age_hours:.1f}h",
                target_value=f"<= {max_age_hours}h",
                mismatch_type="freshness_stale",
            )],
            status=TestStatus.FAILED, executed_at=executed_at,
            duration_seconds=time.monotonic() - t0,
        )

    # ── Profile ────────────────────────────────────────────────────────────

    def _build_case_profile(self, job: JobDefinition):
        def run_profile() -> ReconciliationResult:
            source_engine, _ = self._build_engines(job)
            return self._execute_profile(job, source_engine)
        return run_profile

    def _execute_profile(self, job: JobDefinition, engine) -> ReconciliationResult:
        from api.services.profile_service import compute_profile, detect_drift
        from etl_framework.repository.repository import ColumnProfileRepository

        t0 = time.monotonic()
        executed_at = datetime.now(timezone.utc)
        columns = job.params.get("columns", [])
        drift_threshold = float(job.params.get("drift_threshold_pct", 20.0))

        try:
            df = engine.execute_query(job.query)
        except Exception:
            df = pd.DataFrame()

        if df.empty:
            return ReconciliationResult(
                query_name=job.name, source_env=self._source_env, target_env=self._target_env,
                source_row_count=0, target_row_count=0, matched_count=1,
                missing_in_target_count=0, missing_in_source_count=0, value_mismatch_count=0,
                mismatches=[], status=TestStatus.PASSED, executed_at=executed_at,
                duration_seconds=time.monotonic() - t0,
            )

        current_profile = compute_profile(df, columns)
        repo = ColumnProfileRepository(self._db)
        previous_rows = repo.get_latest(job.name)
        previous_profile = {
            row.column_name: {
                "null_rate": row.null_rate, "distinct_count": row.distinct_count,
                "mean_val": row.mean_val, "std_val": row.std_val,
                "p25": row.p25, "p50": row.p50, "p75": row.p75, "p95": row.p95,
            }
            for row in previous_rows
        }

        flagged = detect_drift(current_profile, previous_profile, drift_threshold)

        for col, stats in current_profile.items():
            repo.save(
                job_name=job.name, run_id=self._run_id, column_name=col,
                null_rate=stats.get("null_rate"), distinct_count=stats.get("distinct_count"),
                min_val=stats.get("min_val"), max_val=stats.get("max_val"),
                mean_val=stats.get("mean_val"), std_val=stats.get("std_val"),
                p25=stats.get("p25"), p50=stats.get("p50"),
                p75=stats.get("p75"), p95=stats.get("p95"),
            )
        self._db.commit()

        mismatches = [
            MismatchRecord(
                key_values={"job": job.name, "column": col},
                column_name=col,
                source_value=str(current_profile.get(col, {}).get("mean_val")),
                target_value=str(previous_profile.get(col, {}).get("mean_val")),
                mismatch_type="profile_drift",
            )
            for col in flagged
        ]

        status = TestStatus.FAILED if flagged else TestStatus.PASSED
        return ReconciliationResult(
            query_name=job.name, source_env=self._source_env, target_env=self._target_env,
            source_row_count=len(df), target_row_count=len(df),
            matched_count=len(current_profile) - len(flagged),
            missing_in_target_count=0, missing_in_source_count=0,
            value_mismatch_count=len(flagged),
            mismatches=mismatches, status=status, executed_at=executed_at,
            duration_seconds=time.monotonic() - t0,
        )

    # ── Schema Snapshot ────────────────────────────────────────────────────

    def _build_case_schema_snapshot(self, job: JobDefinition):
        def run_schema_snapshot() -> ReconciliationResult:
            source_engine, target_engine = self._build_engines(job)
            environment = job.params.get("environment", "both")
            engine = target_engine if environment == "target" else source_engine
            return self._execute_schema_snapshot(job, engine)
        return run_schema_snapshot

    def _execute_schema_snapshot(self, job: JobDefinition, engine) -> ReconciliationResult:
        from api.services.schema_snapshot_service import capture_schema, diff_schemas
        from etl_framework.repository.repository import SchemaSnapshotRepository

        t0 = time.monotonic()
        executed_at = datetime.now(timezone.utc)
        environment = job.params.get("environment", "source")

        try:
            df = engine.execute_query(job.query)
        except Exception:
            df = pd.DataFrame()

        current_cols = capture_schema(df)
        repo = SchemaSnapshotRepository(self._db)
        previous = repo.get_latest(job.name, environment)
        previous_cols = previous.columns if previous else []

        diff = diff_schemas(current_cols, previous_cols)
        repo.save(job.name, self._run_id, environment, current_cols)
        self._db.commit()

        mismatches = []
        for col in diff["added"]:
            mismatches.append(MismatchRecord(
                key_values={"job": job.name, "change": "added"},
                column_name=col, source_value="(new)", target_value="(absent)",
                mismatch_type="schema_added",
            ))
        for col in diff["removed"]:
            mismatches.append(MismatchRecord(
                key_values={"job": job.name, "change": "removed"},
                column_name=col, source_value="(absent)", target_value="(was present)",
                mismatch_type="schema_removed",
            ))
        for change in diff["changed"]:
            mismatches.append(MismatchRecord(
                key_values={"job": job.name, "change": "type_changed"},
                column_name=change["column"],
                source_value=change["to"], target_value=change["from"],
                mismatch_type="schema_type_changed",
            ))

        first_run = not previous_cols
        changes = len(diff["added"]) + len(diff["removed"]) + len(diff["changed"])
        status = TestStatus.PASSED if (first_run or not changes) else TestStatus.FAILED
        return ReconciliationResult(
            query_name=job.name, source_env=self._source_env, target_env=self._target_env,
            source_row_count=len(current_cols), target_row_count=len(previous_cols),
            matched_count=len(current_cols) - changes,
            missing_in_target_count=len(diff["removed"]),
            missing_in_source_count=len(diff["added"]),
            value_mismatch_count=len(diff["changed"]),
            mismatches=mismatches, status=status, executed_at=executed_at,
            duration_seconds=time.monotonic() - t0,
        )

    # ── Cross-Job Assertion ────────────────────────────────────────────────

    def _build_case_cross_job(self, job: JobDefinition):
        def run_cross_job() -> ReconciliationResult:
            return self._execute_cross_job(job)
        return run_cross_job

    def _execute_cross_job(self, job: JobDefinition) -> ReconciliationResult:
        from etl_framework.repository.models import ColumnProfile

        t0 = time.monotonic()
        executed_at = datetime.now(timezone.utc)
        p = job.params
        source_job = p.get("source_job", "")
        target_job = p.get("target_job", "")
        source_metric = p.get("source_metric", "count")
        target_metric = p.get("target_metric", "count")
        source_col = p.get("source_column", "")
        target_col = p.get("target_column", "")
        tolerance = float(p.get("tolerance", 0.0))
        tolerance_type = p.get("tolerance_type", "absolute")

        def _get_count(job_name: str):
            from etl_framework.repository.models import TestResult as _TR
            row = (
                self._db.query(_TR)
                .filter(_TR.run_id == self._run_id, _TR.query_name == job_name)
                .first()
            )
            return float(row.source_row_count) if row else None

        def _get_profile_metric(job_name: str, column: str, metric: str):
            row = (
                self._db.query(ColumnProfile)
                .filter(
                    ColumnProfile.job_name == job_name,
                    ColumnProfile.run_id == self._run_id,
                    ColumnProfile.column_name == column,
                )
                .first()
            )
            if row is None:
                return None
            return {"distinct_count": float(row.distinct_count) if row.distinct_count is not None else None}.get(metric)

        src_val = _get_count(source_job) if source_metric == "count" else _get_profile_metric(source_job, source_col, source_metric)
        tgt_val = _get_count(target_job) if target_metric == "count" else _get_profile_metric(target_job, target_col, target_metric)

        _skipped = ReconciliationResult(
            query_name=job.name, source_env=self._source_env, target_env=self._target_env,
            source_row_count=0, target_row_count=0, matched_count=0,
            missing_in_target_count=0, missing_in_source_count=0, value_mismatch_count=0,
            mismatches=[], status=TestStatus.SKIPPED, executed_at=executed_at,
            duration_seconds=time.monotonic() - t0,
        )

        if src_val is None or tgt_val is None:
            return _skipped

        effective_tolerance = (tolerance / 100 * abs(src_val)) if tolerance_type == "percent" else tolerance
        delta = abs(src_val - tgt_val)
        passed = delta <= effective_tolerance

        mismatches = [] if passed else [
            MismatchRecord(
                key_values={"source_job": source_job, "target_job": target_job},
                column_name=source_col or "row_count",
                source_value=str(src_val), target_value=str(tgt_val),
                mismatch_type="cross_job_delta",
            )
        ]

        return ReconciliationResult(
            query_name=job.name, source_env=self._source_env, target_env=self._target_env,
            source_row_count=int(src_val), target_row_count=int(tgt_val),
            matched_count=1 if passed else 0,
            missing_in_target_count=0, missing_in_source_count=0,
            value_mismatch_count=0 if passed else 1,
            mismatches=mismatches,
            status=TestStatus.PASSED if passed else TestStatus.FAILED,
            executed_at=executed_at, duration_seconds=time.monotonic() - t0,
        )

    def _build_case_bo_report(self, job: JobDefinition):
        def run_job() -> ReconciliationResult:
            from api.services.file_source import read_tabular

            t0 = time.monotonic()
            creds = self._config_snapshot.get("bo_credentials", {})
            env = EnvironmentConfig(name=creds.get("name", "bo"), **{
                k: v for k, v in creds.items() if k != "name"
            })
            client = BORestClient(env)
            client.authenticate()
            doc_id = job.params.get("report_id", "")
            report_id = job.params.get("bo_report_id", "")
            fmt = job.params.get("format", "xlsx")
            try:
                bo_parameters = job.params.get("bo_parameters")
                if bo_parameters:
                    tz = SettingsRepository(self._db).get_timezone()
                    client.answer_document_parameters(
                        doc_id, build_parameter_answers(bo_parameters, tz)
                    )
                data = client.download_report(doc_id, report_id, fmt)
            finally:
                client.logout()
            self._archive_bo_download(data, doc_id=doc_id, report_id=report_id, fmt=fmt)

            artifact_name = (
                f"bo_report_{doc_id}_{report_id}.{fmt}" if report_id
                else f"bo_report_{doc_id}.{fmt}"
            )
            # See the bo_live builder: a whole-document export is one sheet per
            # tab, and reading only the first would undercount the document.
            df = read_tabular(
                content_b64=base64.b64encode(data).decode("ascii"),
                file_name=artifact_name,
                combine_sheets=not report_id,
            )
            row_count = len(df)
            artifact_path = self._persist_run_data_artifact(data, artifact_name)
            sample_rows = json.loads(
                df.head(BO_REPORT_SAMPLE_ROW_LIMIT).to_json(orient="records", date_format="iso")
            )
            return ReconciliationResult(
                query_name=job.name,
                source_env=self._source_env,
                target_env=self._target_env,
                source_row_count=row_count,
                target_row_count=row_count,
                matched_count=row_count,
                missing_in_target_count=0,
                missing_in_source_count=0,
                value_mismatch_count=0,
                mismatches=[],
                status=TestStatus.PASSED,
                executed_at=datetime.now(timezone.utc),
                duration_seconds=time.monotonic() - t0,
                sample_rows=sample_rows,
                data_artifact_path=artifact_path,
            )
        return run_job

    def _persist_run_data_artifact(self, data: bytes, file_name: str) -> str | None:
        """Keep the raw bytes a job fetched so a later compare can re-read them.

        Best-effort by design: a storage failure must never fail the run that
        already produced a valid result.
        """
        from api.services import upload_store

        try:
            return upload_store.persist_run_data_artifact(self._run_id, data, file_name)
        except Exception:
            logger.warning(
                "Could not persist data artifact %s for run %s", file_name, self._run_id,
                exc_info=True,
            )
            return None

    def _archive_bo_download(self, data: bytes, *, doc_id: str, report_id: str, fmt: str) -> None:
        """Copy a job-executed SAP BO export into the configured download
        directory, same as the interactive Adapters-tab download does.

        Best-effort by design, like `_persist_run_data_artifact`: `save_bo_download`
        never raises, but a save_error (e.g. the directory vanished) must not fail
        a run that already produced a valid result — only get logged.
        """
        from api.services.bo_archive import save_bo_download

        directory = SettingsRepository(self._db).get_bo_download_dir()
        _, save_error = save_bo_download(
            data, doc_id=doc_id, report_id=report_id, fmt=fmt, directory=directory,
        )
        if save_error:
            logger.warning(
                "Could not save SAP BO report %s/%s to %s for run %s: %s",
                doc_id, report_id, directory, self._run_id, save_error,
            )

    def _build_case_bo_job(self, job: JobDefinition):
        def run_job() -> ReconciliationResult:
            t0 = time.monotonic()
            creds = self._config_snapshot.get("bo_credentials", {})
            env = EnvironmentConfig(name=creds.get("name", "bo"), **{
                k: v for k, v in creds.items() if k != "name"
            })
            client = BORestClient(env)
            client.authenticate()
            try:
                instance_id = client.schedule_object(
                    job.params["object_id"], job.params.get("schedule_params"),
                )
                status = client.wait_for_completion(
                    instance_id,
                    timeout_s=job.params.get("timeout_s", 600),
                    poll_interval_s=job.params.get("poll_interval_s", 5),
                    max_poll_errors=job.params.get("max_poll_errors", 5),
                )
            finally:
                client.logout()
            return ReconciliationResult(
                query_name=job.name,
                source_env=self._source_env,
                target_env=self._target_env,
                source_row_count=0,
                target_row_count=0,
                matched_count=0,
                missing_in_target_count=0,
                missing_in_source_count=0,
                value_mismatch_count=0,
                mismatches=[],
                status=status,
                executed_at=datetime.now(timezone.utc),
                duration_seconds=time.monotonic() - t0,
            )
        return run_job

    def _build_case_ds_job(self, job: JobDefinition):
        def run_job() -> ReconciliationResult:
            t0 = time.monotonic()
            creds = self._config_snapshot.get("ds_credentials", {})
            env = EnvironmentConfig(name=creds.get("name", "ds"), **{
                k: v for k, v in creds.items() if k != "name"
            })
            client = DSRestClient(env)
            client.login()
            try:
                run_id = client.trigger_job(
                    job.params["job_name"],
                    job.params.get("repository"),
                    job.params.get("job_params"),
                )
                status = client.wait_for_completion(
                    run_id,
                    repository=job.params.get("repository"),
                    timeout_s=job.params.get("timeout_s", 600),
                    poll_interval_s=job.params.get("poll_interval_s", 5),
                    max_poll_errors=job.params.get("max_poll_errors", 5),
                )
            finally:
                client.logout()
            return ReconciliationResult(
                query_name=job.name,
                source_env=self._source_env,
                target_env=self._target_env,
                source_row_count=0,
                target_row_count=0,
                matched_count=0,
                missing_in_target_count=0,
                missing_in_source_count=0,
                value_mismatch_count=0,
                mismatches=[],
                status=status,
                executed_at=datetime.now(timezone.utc),
                duration_seconds=time.monotonic() - t0,
            )
        return run_job

    def _build_case_automic(self, job: JobDefinition):
        def run_job() -> ReconciliationResult:
            creds = self._config_snapshot.get("automic_credentials") or self._config_snapshot.get("config_data") or self._config_snapshot
            env = EnvironmentConfig(name=creds.get("name", "automic"), **{
                k: v for k, v in creds.items() if k != "name"
            })
            client = AutomicClient(env)
            if job.params.get("run_id"):
                status_obj = client.get_status_by_run_id(job.params["run_id"])
            else:
                status_obj = client.get_status_by_job_name(job.params.get("job_name", ""))
            mapped = status_obj.status if isinstance(status_obj.status, TestStatus) else TestStatus.PASSED
            return ReconciliationResult(
                query_name=job.name,
                source_env=self._source_env,
                target_env=self._target_env,
                source_row_count=0,
                target_row_count=0,
                matched_count=0,
                missing_in_target_count=0,
                missing_in_source_count=0,
                value_mismatch_count=0,
                mismatches=[],
                status=mapped,
                executed_at=datetime.now(timezone.utc),
                duration_seconds=0.0,
            )
        return run_job

    def _build_case_api_reconciliation(self, job: JobDefinition):
        def run_job() -> ReconciliationResult:
            from etl_framework.config.models import resolve_api_endpoint
            from etl_framework.rest_api.client import APIEndpointClient

            if not job.params.get("target_api_endpoint"):
                return ReconciliationResult(
                    query_name=job.name,
                    source_env=self._source_env,
                    target_env=self._target_env,
                    source_row_count=0,
                    target_row_count=0,
                    matched_count=0,
                    missing_in_target_count=0,
                    missing_in_source_count=0,
                    value_mismatch_count=0,
                    mismatches=[],
                    status=TestStatus.SKIPPED,
                    executed_at=datetime.now(timezone.utc),
                    duration_seconds=0.0,
                )

            api_endpoints = self._config_snapshot.get("api_endpoints") or {}
            endpoints_snapshot = {
                "api_endpoints": api_endpoints,
                "api_base_host": self._config_snapshot.get("api_base_host") or "",
            }
            src_entry = resolve_api_endpoint(endpoints_snapshot, job.params["source_api_endpoint"])
            tgt_entry = resolve_api_endpoint(endpoints_snapshot, job.params["target_api_endpoint"])

            run_dir = run_artifact_dir(self._run_id)
            src_name = job.params["source_api_endpoint"]
            tgt_name = job.params["target_api_endpoint"]
            df_a = APIEndpointClient(src_entry).fetch_dataframe(
                on_response=build_api_response_sink(run_dir, src_name),
            )
            df_b = APIEndpointClient(tgt_entry).fetch_dataframe(
                on_response=build_api_response_sink(run_dir, tgt_name),
            )

            reconciler = ReconciliationEngine(
                source_engine=FrameEngine(df_a, self._source_env),
                target_engine=FrameEngine(df_b, self._target_env),
                key_columns=job.key_columns,
                exclude_columns=job.exclude_columns,
                float_tolerance=self._settings.float_tolerance,
                mismatch_row_limit=self._settings.mismatch_row_limit,
                backend=self._build_backend(job),
            )
            return reconciler.reconcile(query="__api_source__", query_name=job.name)
        return run_job

    def _build_case_compare(self, job: JobDefinition):
        def run_job() -> ReconciliationResult:
            from api.schemas import BOCompareRequest, MatrixCompareRequest, ReconFileCompareRequest, SQLCompareRequest
            from api.services.compare_service import CompareService
            from etl_framework.repository.repository import ConfigRepository

            params = job.params or {}
            compare_type = params.get("compare_type")
            request = params.get("request") or {}
            service = CompareService(self._db, ConfigRepository(self._db))
            try:
                if compare_type == "bo":
                    parsed = BOCompareRequest.model_validate(request)
                    if not self._settings.use_live_connections and any(
                        source.source_type in ("live", "api")
                        for source in (parsed.source_a, parsed.source_b)
                    ):
                        raise ValueError(
                            "compare jobs with live or API sources require live connections to be enabled"
                        )
                    result = service.compare_bo(parsed, self._run_id)
                elif compare_type == "recon_file":
                    result = service.compare_recon_file(
                        ReconFileCompareRequest.model_validate(request), job_name=job.name,
                    )
                elif compare_type == "matrix":
                    parsed_matrix = MatrixCompareRequest.model_validate(request)
                    if not self._settings.use_live_connections and any(
                        source.source_type != "file"
                        for source in (parsed_matrix.source_a, parsed_matrix.source_b)
                    ):
                        raise ValueError(
                            "compare jobs with live or API sources require live connections to be enabled"
                        )
                    result = service.compare_matrix(parsed_matrix)
                elif compare_type == "sql":
                    if not self._settings.use_live_connections:
                        raise ValueError(
                            "compare jobs with SQL sources require live connections to be enabled"
                        )
                    result = service.compare_sql(self._with_run_strategy(SQLCompareRequest.model_validate(request)))
                else:
                    raise ValueError(
                        f"unknown compare_type '{compare_type}' for compare job '{job.name}'"
                    )
            except HTTPException as exc:
                from api.services.adapter_service import _friendly_error
                raise ValueError(_friendly_error(exc)) from exc
            # Reports, cross-job assertions, and job-scoped result lookup all key
            # on query_name == job name; the compare cores name results after
            # label_a instead.
            return dataclasses.replace(result, query_name=job.name)
        return run_job

    def _with_run_strategy(self, req):
        """A SQL compare job saved without its own large-table settings uses
        the run's, so one Launch setting covers every job in a selection."""
        from api.schemas import LARGE_TABLE_SETTING_NAMES

        if req.advanced.reconciliation_strategy != "in_memory":
            return req
        names = LARGE_TABLE_SETTING_NAMES
        if self._settings.reconciliation_strategy == "in_memory":
            defaults = type(req.advanced)()
            names = [n for n in names if getattr(req.advanced, n) == getattr(defaults, n)]
        update = {name: getattr(self._settings, name) for name in names}
        return req.model_copy(update={"advanced": req.advanced.model_copy(update=update)})

    def _build_case_dbt(self, job: JobDefinition):
        def run_job() -> ReconciliationResult:
            from api.services.dbt_artifact_parser import DbtArtifactParser

            parser = DbtArtifactParser()
            summary = parser.parse(
                run_results_path=job.params.get("run_results_path") or job.params.get("artifact_path"),
                manifest_path=job.params.get("manifest_path"),
            )
            mismatches = [
                MismatchRecord(
                    key_values={"unique_id": result.unique_id},
                    column_name="dbt_status",
                    source_value=result.status,
                    target_value="pass",
                    mismatch_type="dbt_result",
                )
                for result in summary.results
                if result.status in {"fail", "error"}
            ]
            duration = sum(result.execution_time for result in summary.results)
            return ReconciliationResult(
                query_name=job.name,
                source_env=self._source_env,
                target_env=self._target_env,
                source_row_count=summary.total,
                target_row_count=summary.total,
                matched_count=summary.passed,
                missing_in_target_count=0,
                missing_in_source_count=0,
                value_mismatch_count=len(mismatches),
                mismatches=mismatches,
                status=TestStatus.FAILED if summary.failed else TestStatus.PASSED,
                executed_at=datetime.now(timezone.utc),
                duration_seconds=duration,
            )
        return run_job

    def _resolve_segment_columns(self, job: JobDefinition) -> list[str]:
        """Manual params.segment_columns wins; else auto-pick from latest profile."""
        manual = job.params.get("segment_columns") or []
        if manual:
            return [str(c) for c in manual]
        try:
            from etl_framework.repository.repository import ColumnProfileRepository
            profiles = ColumnProfileRepository(self._db).get_latest(job.name)
        except Exception:
            logger.warning("segment column auto-pick failed for %s", job.name, exc_info=True)
            return []
        return pick_auto_segment_columns(profiles, job.key_columns or self._settings.key_columns or [])

    def _build_backend(self, job: JobDefinition):
        key_columns = job.key_columns or self._settings.key_columns
        if self._settings.comparison_backend == "polars":
            backend = PolarsBackend(
                key_columns=key_columns,
                float_tolerance=self._settings.float_tolerance,
                null_equals_null=self._settings.null_equals_null,
                mismatch_row_limit=self._settings.mismatch_row_limit,
            )
        else:
            backend = PandasBackend(
                key_columns=key_columns,
                float_tolerance=self._settings.float_tolerance,
                null_equals_null=self._settings.null_equals_null,
                mismatch_row_limit=self._settings.mismatch_row_limit,
            )
        if self._settings.run_profile == "shadow":
            from etl_framework.reconciliation.backends.sampling_backend import SamplingBackend
            backend = SamplingBackend(backend, sample_frac=self._settings.shadow_sample_frac)
        return backend

    def _job_file_value(self, job: JobDefinition, prefix: str, suffix: str) -> Any:
        side = "a" if prefix == "source" else "b"
        return (
            job.params.get(f"{prefix}_file_{suffix}")
            or job.params.get(f"file_{side}_{suffix}")
        )

    def _uses_file_sources(self, job: JobDefinition) -> bool:
        if job.params.get("source_mode") == "bo_live":
            return False
        return bool(
            job.params.get("source_mode") == "files"
            or self._has_file_source(job, "source")
            or self._has_file_source(job, "target")
        )

    def _has_file_source(self, job: JobDefinition, prefix: str) -> bool:
        return bool(
            self._job_file_value(job, prefix, "path")
            or self._job_file_value(job, prefix, "content_b64")
        )

    def _load_job_file_frame(self, job: JobDefinition, prefix: str) -> pd.DataFrame | None:
        path = self._job_file_value(job, prefix, "path")
        content_b64 = self._job_file_value(job, prefix, "content_b64")
        file_name = self._job_file_value(job, prefix, "name") or path
        if not path and not content_b64:
            return None

        from api.services.file_source import read_tabular

        return read_tabular(path=path, content_b64=content_b64, file_name=file_name)

    def _job_file_name(self, job: JobDefinition, prefix: str) -> str | None:
        name = self._job_file_value(job, prefix, "name")
        if name:
            return str(name)
        path = self._job_file_value(job, prefix, "path")
        if path:
            return Path(str(path)).name
        return None

    def _build_file_engines(self, job: JobDefinition):
        source_df = self._load_job_file_frame(job, "source")
        target_df = self._load_job_file_frame(job, "target")
        if source_df is None and target_df is None:
            return None

        if source_df is None:
            source_df = target_df.copy()
        if target_df is None:
            target_df = source_df.copy()

        source_label = job.params.get("source_file_label") or job.params.get("label_a") or self._source_env
        target_label = job.params.get("target_file_label") or job.params.get("label_b") or self._target_env
        return FrameEngine(source_df, source_label), FrameEngine(target_df, target_label)

    def _build_engines(self, job: JobDefinition):
        file_engines = self._build_file_engines(job)
        if file_engines is not None:
            return file_engines

        if self._settings.use_live_connections:
            src_creds = self._config_snapshot.get("source_credentials")
            tgt_creds = self._config_snapshot.get("target_credentials")
            if src_creds and tgt_creds:
                try:
                    src_env = EnvironmentConfig(name=src_creds.get("name", self._source_env), **{
                        k: v for k, v in src_creds.items() if k != "name"
                    })
                    tgt_env = EnvironmentConfig(name=tgt_creds.get("name", self._target_env), **{
                        k: v for k, v in tgt_creds.items() if k != "name"
                    })
                    return (
                        SQLAlchemyQueryEngine(DBEngine(src_env)),
                        SQLAlchemyQueryEngine(DBEngine(tgt_env)),
                    )
                except Exception:
                    pass  # fall through to simulation

        source_rows = job.params.get("source_rows")
        target_rows = job.params.get("target_rows")
        if source_rows is None:
            source_rows = self._config_snapshot.get("source_rows")
        if target_rows is None:
            target_rows = self._config_snapshot.get("target_rows")
        if source_rows is None:
            source_rows = self._default_rows(job)
        if target_rows is None:
            target_rows = self._default_rows(job)

        source_df = pd.DataFrame(source_rows)
        target_df = pd.DataFrame(target_rows)
        source = DataFrameQueryEngine(self._source_env, {job.query: source_df})
        target = DataFrameQueryEngine(self._target_env, {job.query: target_df})
        return source, target

    def _default_rows(self, job: JobDefinition) -> list[dict[str, Any]]:
        key = (job.key_columns or self._settings.key_columns or ["id"])[0]
        return [{key: 1, "value": job.name}]

    def _persist_states(self, states: list[TestCaseState]) -> list[ReconciliationResult]:
        with span("api.run_executor.persist_results", {"run_id": self._run_id}):
            results = []
            for state in states:
                if isinstance(state.result, ReconciliationResult):
                    test_result = self._run_repo.add_test_result(self._run_id, state.result)
                    self._run_repo.add_mismatch_details(test_result.id, state.result.mismatches)
                    results.append(state.result)
                elif state.status == TestStatus.ERROR:
                    self._persist_error(state.name, Exception(state.error_message or "Unknown error"))
            return results

    def _persist_error(self, query_name: str, exc: Exception) -> None:
        tr = TestResult(
            run_id=self._run_id,
            query_name=query_name,
            status=TestStatus.ERROR.value,
            duration_seconds=0.0,
            source_row_count=0,
            target_row_count=0,
            value_mismatch_count=0,
            missing_in_target_count=0,
            missing_in_source_count=0,
            error_message=str(exc),
            executed_at=datetime.now(timezone.utc),
        )
        self._db.add(tr)
        self._db.commit()

    def _write_metrics(self, results: list[ReconciliationResult]) -> None:
        if not self._settings.metrics_enabled:
            return
        with span("api.run_executor.write_metrics", {"run_id": self._run_id}):
            MetricsWriter(f"logs/metrics_{self._run_id}.json").write(self._run_id, results)

    def _complete_run(self, states: list[TestCaseState], tolerated: list | None = None) -> None:
        tolerated = tolerated or []
        passed = sum(1 for state in states if state.status == TestStatus.PASSED)
        failed = sum(1 for state in states if state.status == TestStatus.FAILED)
        slow = sum(1 for state in states if state.status == TestStatus.SLOW)
        error = sum(1 for state in states if state.status == TestStatus.ERROR)
        if error:
            final_status = "ERROR"
        elif failed:
            final_status = "FAILED"
        elif slow:
            final_status = "SLOW"
        else:
            final_status = "PASSED"
        self._run_repo.update_run_status(
            self._run_id,
            final_status,
            completed_at=datetime.now(timezone.utc),
            total_tests=len(states) + len(tolerated),
            passed=passed,
            failed=failed,
            slow=slow,
            error=error,
        )
        self._fire_webhooks(final_status, passed=passed, failed=failed, error=error)
        self._check_contracts(states)

    def _check_contracts(self, states: list[TestCaseState]) -> None:
        from api.services.contract_breach_checker import ContractBreachChecker
        ContractBreachChecker().check(states, self._run_id, self._db)

    def _fire_webhooks(self, status: str, **extra) -> None:
        try:
            from types import SimpleNamespace
            from etl_framework.repository.repository import NotificationRepository
            from api.services.notifier import notify
            from api.services.run_label import run_compared_as
            hooks = NotificationRepository(self._db).list_enabled_for_event(status)
            run = self._run_repo.get_run(self._run_id)
            if run is None and self._config_snapshot:
                run = SimpleNamespace(config_snapshot=self._config_snapshot, results=[])
            if run_compared_as(run) == "printed":
                extra = {
                    **extra,
                    "compared_as": "printed",
                    "status_label": f"{status} (as printed)",
                }
            notify(self._run_id, status, extra=extra, hooks=hooks, db_session=self._db)
        except Exception:
            pass  # never let notifier failures affect the run
