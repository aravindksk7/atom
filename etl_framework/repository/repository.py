from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Literal
from sqlalchemy import String, case, cast, func, insert, or_
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.orm.attributes import set_committed_value
from etl_framework.reconciliation.models import MismatchRecord, ReconciliationResult
from etl_framework.repository.database import sequence_id_from_snapshot
from etl_framework.repository.query_utils import apply_pagination
from etl_framework.utils.serialization import json_safe
from etl_framework.repository.models import (
    SavedConfig, SavedJob, TestRun, TestResult, MismatchDetail,
    ApiToken, NotificationHook, NotificationDelivery, ScheduledRun, JobLineageEdge, AuditEvent,
    RunStep, JobSelection, JobSelectionVersion, AppSettings, TERMINAL_STATUSES,
    SchedulerTelemetryEvent, CustomVariable, PassRule,
    RunBatch, FileServerProfile,
)


_UNSET = object()  # distinguishes "config_id kwarg omitted" from "config_id=None"


@dataclass(frozen=True)
class ResolvedFileServerProfile:
    id: int
    name: str
    kind: str
    host: str | None
    port: int
    username: str | None
    auth_method: str | None
    password: str | None = field(repr=False)
    private_key: str | None = field(repr=False)
    key_passphrase: str | None = field(repr=False)
    host_key_fingerprint: str | None
    aws_access_key_id: str | None
    aws_secret_access_key: str | None = field(repr=False)
    aws_session_token: str | None = field(repr=False)
    region_name: str | None
    endpoint_url: str | None
    protocol: str | None = None
    api_key_header: str | None = None
    api_key: str | None = field(default=None, repr=False)
    tls_ca_bundle: str | None = None
    gcp_credentials_json: str | None = field(default=None, repr=False)
    gcp_project: str | None = None
    gcp_impersonate_service_account: str | None = None


def ci_context_present_filter():
    return (
        TestRun.ci_context.isnot(None),
        cast(TestRun.ci_context, String) != "null",
    )


def infer_run_target_type(selection_id, snapshot, existing_selection_id):
    config_snapshot = snapshot if isinstance(snapshot, dict) else {}
    sequence = config_snapshot.get("sequence")
    name = sequence.get("name") if isinstance(sequence, dict) else None
    if isinstance(name, str) and name.strip():
        return "sequence"
    if selection_id is not None and existing_selection_id is not None:
        return "selection"
    return None


def run_target_predicates():
    sequence_value = TestRun.config_snapshot["sequence"]["name"]
    sequence_name = sequence_value.as_string()
    valid_sequence = (
        sequence_name.isnot(None)
        & (func.trim(sequence_name) != "")
        & cast(sequence_value, String).like('"%"')
    )
    valid_selection = ~valid_sequence & JobSelection.id.isnot(None)
    return valid_selection, valid_sequence


def _transform_secret_fields(data: dict, transform) -> dict:
    """Apply `transform` to every credential field (top-level, plus nested
    per-connection/per-endpoint overrides) in a config_data dict. Used to
    encrypt on write and decrypt on read at the ConfigRepository boundary, so
    every existing caller of cfg.config_json keeps seeing plaintext."""
    from etl_framework.config.models import SECRET_FIELDS

    def _transform_entry(entry: dict) -> dict:
        return {
            k: (transform(v) if k in SECRET_FIELDS and isinstance(v, str) and v else v)
            for k, v in entry.items()
        }

    result = _transform_entry(data)
    for group_key in ("connections", "api_endpoints"):
        group = data.get(group_key)
        if isinstance(group, dict):
            result[group_key] = {
                name: (_transform_entry(entry) if isinstance(entry, dict) else entry)
                for name, entry in group.items()
            }
    return result


class ConfigRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def _encrypt(self, config_data: dict) -> dict:
        from api.services.secret_store import encrypt_secret
        return _transform_secret_fields(config_data, encrypt_secret)

    def _decrypt(self, cfg: SavedConfig | None) -> SavedConfig | None:
        if cfg is not None and cfg.config_json:
            from api.services.secret_store import decrypt_secret
            decrypted = _transform_secret_fields(cfg.config_json, decrypt_secret)
            # set_committed_value (not a plain attribute assignment) rebases
            # SQLAlchemy's dirty-tracking baseline to this decrypted dict
            # instead of marking it a pending change. A plain `cfg.config_json
            # = decrypted` would flag the attribute dirty, and the *very next*
            # query on this session — even an unrelated read — autoflushes by
            # default, silently overwriting the encrypted DB column with this
            # decrypted plaintext.
            set_committed_value(cfg, "config_json", decrypted)
        return cfg

    def create(self, name: str, env_name: str, config_data: dict) -> SavedConfig:
        cfg = SavedConfig(name=name, env_name=env_name, config_json=self._encrypt(config_data))
        self._db.add(cfg)
        self._db.commit()
        self._db.refresh(cfg)
        return self._decrypt(cfg)

    def get(self, config_id: int) -> SavedConfig | None:
        return self._decrypt(self._db.get(SavedConfig, config_id))

    def get_by_name(self, name: str) -> SavedConfig | None:
        return self._decrypt(self._db.query(SavedConfig).filter(SavedConfig.name == name).first())

    def list(self) -> list[SavedConfig]:
        return [
            self._decrypt(cfg)
            for cfg in self._db.query(SavedConfig).order_by(SavedConfig.name).all()
        ]

    def update(self, config_id: int, **kwargs) -> SavedConfig | None:
        # Fetch the raw (still-encrypted) row directly rather than via self.get(),
        # so that an update touching only name/env_name (no config_data) can't
        # accidentally commit a previously decrypted-in-place config_json back
        # over the encrypted column.
        cfg = self._db.get(SavedConfig, config_id)
        if cfg is None:
            return None
        if "config_data" in kwargs:
            cfg.config_json = self._encrypt(kwargs["config_data"])
        if "name" in kwargs:
            cfg.name = kwargs["name"]
        if "env_name" in kwargs:
            cfg.env_name = kwargs["env_name"]
        cfg.updated_at = datetime.now(timezone.utc)
        self._db.commit()
        self._db.refresh(cfg)
        return self._decrypt(cfg)

    def delete(self, config_id: int) -> bool:
        cfg = self.get(config_id)
        if cfg is None:
            return False
        self._db.delete(cfg)
        self._db.commit()
        return True


class CustomVariableRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def create(self, name: str, var_type: str, default_value: str | None, description: str) -> CustomVariable:
        var = CustomVariable(name=name, var_type=var_type, default_value=default_value, description=description)
        self._db.add(var)
        self._db.commit()
        self._db.refresh(var)
        return var

    def get(self, variable_id: int) -> CustomVariable | None:
        return self._db.get(CustomVariable, variable_id)

    def get_by_name(self, name: str) -> CustomVariable | None:
        return self._db.query(CustomVariable).filter(CustomVariable.name == name).first()

    def list(self) -> list[CustomVariable]:
        return self._db.query(CustomVariable).order_by(CustomVariable.name).all()

    def update(self, variable_id: int, **kwargs) -> CustomVariable | None:
        var = self._db.get(CustomVariable, variable_id)
        if var is None:
            return None
        for field in ("var_type", "default_value", "description"):
            if field in kwargs:
                setattr(var, field, kwargs[field])
        var.updated_at = datetime.now(timezone.utc)
        self._db.commit()
        self._db.refresh(var)
        return var

    def delete(self, variable_id: int) -> bool:
        var = self.get(variable_id)
        if var is None:
            return False
        self._db.delete(var)
        self._db.commit()
        return True


class PassRuleRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def create(self, name: str, definition: dict, description: str = "", enabled: bool = True) -> PassRule:
        rule = PassRule(name=name, description=description, enabled=enabled, definition=definition)
        self._db.add(rule)
        self._db.commit()
        self._db.refresh(rule)
        return rule

    def get(self, rule_id: int) -> PassRule | None:
        return self._db.get(PassRule, rule_id)

    def get_by_name(self, name: str) -> PassRule | None:
        return self._db.query(PassRule).filter(PassRule.name == name).first()

    def list(self) -> list[PassRule]:
        return self._db.query(PassRule).order_by(PassRule.name).all()

    def update(self, rule_id: int, **kwargs) -> PassRule | None:
        rule = self.get(rule_id)
        if rule is None:
            return None
        for field in ("description", "enabled", "definition"):
            if field in kwargs:
                setattr(rule, field, kwargs[field])
        rule.updated_at = datetime.now(timezone.utc)
        self._db.commit()
        self._db.refresh(rule)
        return rule

    def delete(self, rule_id: int) -> bool:
        rule = self.get(rule_id)
        if rule is None:
            return False
        self._db.delete(rule)
        self._db.commit()
        return True


class JobRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def create(self, job_data: dict) -> SavedJob:
        job = SavedJob(**job_data)
        self._db.add(job)
        self._db.commit()
        self._db.refresh(job)
        return job

    def get(self, name: str) -> SavedJob | None:
        return self._db.query(SavedJob).filter(SavedJob.name == name).first()

    def list(self) -> list[SavedJob]:
        return self._db.query(SavedJob).order_by(SavedJob.name).all()

    def update(self, name: str, job_data: dict) -> SavedJob | None:
        job = self.get(name)
        if job is None:
            return None
        for key, value in job_data.items():
            setattr(job, key, value)
        job.updated_at = datetime.now(timezone.utc)
        self._db.commit()
        self._db.refresh(job)
        self._sync_lineage_edges(job)
        return job

    def upsert(self, job_data: dict) -> SavedJob:
        existing = self.get(job_data["name"])
        if existing is None:
            result = self.create(job_data)
        else:
            updated = self.update(existing.name, job_data)
            assert updated is not None
            result = updated
        self._sync_lineage_edges(result)
        return result

    def _sync_lineage_edges(self, job: SavedJob) -> None:
        params = job.params or {}
        depends_on: list[str] = params.get("depends_on", [])
        self._db.query(JobLineageEdge).filter_by(downstream_job=job.name).delete()
        for upstream in depends_on:
            self._db.add(JobLineageEdge(upstream_job=upstream, downstream_job=job.name))
        self._db.commit()

    def delete(self, name: str) -> bool:
        job = self.get(name)
        if job is None:
            return False
        self._db.delete(job)
        self._db.commit()
        return True


class JobSelectionRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def create(
        self, name: str, description: str, tags: list[str],
        job_sequence: list, run_settings: dict, config_id: int | None = None,
        sequence_ref: dict | None = None,
    ) -> JobSelection:
        selection = JobSelection(name=name, description=description, tags=tags or [])
        self._db.add(selection)
        self._db.flush()
        self._db.add(JobSelectionVersion(
            selection_id=selection.id, version_number=1,
            job_sequence=job_sequence or [], run_settings_json=run_settings or {},
            config_id=config_id, sequence_ref=sequence_ref,
        ))
        self._db.commit()
        self._db.refresh(selection)
        return selection

    def get(self, selection_id: int) -> JobSelection | None:
        return self._db.get(JobSelection, selection_id)

    def get_by_name(self, name: str) -> JobSelection | None:
        return self._db.query(JobSelection).filter_by(name=name).first()

    def list(self, include_archived: bool = False) -> list[JobSelection]:
        q = self._db.query(JobSelection)
        if not include_archived:
            q = q.filter(JobSelection.archived.is_(False))
        return q.order_by(JobSelection.name).all()

    def latest_version(self, selection_id: int) -> JobSelectionVersion | None:
        return (
            self._db.query(JobSelectionVersion)
            .filter_by(selection_id=selection_id)
            .order_by(JobSelectionVersion.version_number.desc())
            .first()
        )

    def get_version(self, selection_id: int, version_number: int) -> JobSelectionVersion | None:
        return (
            self._db.query(JobSelectionVersion)
            .filter_by(selection_id=selection_id, version_number=version_number)
            .first()
        )

    def update_metadata(
        self, selection_id: int, name: str | None = None,
        description: str | None = None, tags: list[str] | None = None,
    ) -> JobSelection | None:
        selection = self.get(selection_id)
        if selection is None:
            return None
        if name is not None:
            selection.name = name
        if description is not None:
            selection.description = description
        if tags is not None:
            selection.tags = tags
        selection.updated_at = datetime.now(timezone.utc)
        self._db.commit()
        self._db.refresh(selection)
        return selection

    def create_new_version(
        self, selection_id: int, job_sequence: list | None, run_settings: dict | None,
        config_id: int | None = _UNSET, sequence_ref: dict | None = _UNSET,
    ) -> JobSelectionVersion | None:
        selection = self.get(selection_id)
        if selection is None:
            return None
        current = self.latest_version(selection_id)
        version = JobSelectionVersion(
            selection_id=selection_id,
            version_number=(current.version_number + 1 if current else 1),
            job_sequence=(
                job_sequence if job_sequence is not None
                else (current.job_sequence if current else [])
            ),
            run_settings_json=(
                run_settings if run_settings is not None
                else (current.run_settings_json if current else {})
            ),
            config_id=(
                config_id if config_id is not _UNSET
                else (current.config_id if current else None)
            ),
            sequence_ref=(
                sequence_ref if sequence_ref is not _UNSET
                else (current.sequence_ref if current else None)
            ),
        )
        self._db.add(version)
        selection.updated_at = datetime.now(timezone.utc)
        self._db.commit()
        self._db.refresh(version)
        return version

    def active_schedule_count(self, selection_id: int) -> int:
        return (
            self._db.query(ScheduledRun)
            .filter(ScheduledRun.selection_id == selection_id, ScheduledRun.enabled.is_(True))
            .count()
        )

    def archive_or_raise(self, selection_id: int) -> JobSelection | None:
        selection = self.get(selection_id)
        if selection is None:
            return None
        if self.active_schedule_count(selection_id) > 0:
            raise ValueError("Cannot archive: an enabled schedule still references this selection")
        selection.archived = True
        self._db.commit()
        self._db.refresh(selection)
        return selection

    def runs_for_selection(self, selection_id: int, limit: int = 100) -> list[TestRun]:
        return (
            self._db.query(TestRun)
            .options(selectinload(TestRun.results))
            .filter(TestRun.selection_id == selection_id)
            .order_by(TestRun.id.desc())
            .limit(limit)
            .all()
        )

    def names_by_ids(self, ids: list[int]) -> dict[int, str]:
        if not ids:
            return {}
        rows = self._db.query(JobSelection.id, JobSelection.name).filter(JobSelection.id.in_(ids)).all()
        return dict(rows)


class RunRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def create_run(
        self,
        run_id: str,
        source_env: str,
        target_env: str,
        config_snapshot: dict | None = None,
        run_type: str = "reconciliation",
        pair_id: str | None = None,
        selection_id: int | None = None,
        selection_version: int | None = None,
        ci_context: dict | None = None,
        run_batch_id: str | None = None,
        restarted_from_run_id: str | None = None,
    ) -> TestRun:
        run = TestRun(
            run_id=run_id,
            status="PENDING",
            source_env=source_env,
            target_env=target_env,
            config_snapshot=config_snapshot,
            run_type=run_type,
            pair_id=pair_id,
            selection_id=selection_id,
            selection_version=selection_version,
            ci_context=ci_context,
            run_batch_id=run_batch_id,
            restarted_from_run_id=restarted_from_run_id,
            sequence_id=sequence_id_from_snapshot(config_snapshot),
        )
        self._db.add(run)
        self._db.commit()
        self._db.refresh(run)
        return run

    def get_run(self, run_id: str) -> TestRun | None:
        return self._db.query(TestRun).filter(TestRun.run_id == run_id).first()

    def list_runs_for_sequence(
        self, sequence_id: int, limit: int = 20, offset: int = 0
    ) -> list[TestRun]:
        # The caller reads only the hold columns of each run's steps.
        return (
            self._db.query(TestRun)
            .options(selectinload(TestRun.steps).load_only(RunStep.held_at, RunStep.released_at))
            .filter(TestRun.sequence_id == sequence_id)
            .order_by(TestRun.id.desc())
            .offset(offset)
            .limit(limit)
            .all()
        )

    def find_restart_for_run(self, original_run_id: str) -> TestRun | None:
        return (
            self._db.query(TestRun)
            .filter(TestRun.restarted_from_run_id == original_run_id)
            .order_by(TestRun.id.desc())
            .first()
        )

    def list_runs(
        self,
        limit: int = 50,
        offset: int = 0,
        status: str | None = None,
        run_type: str | None = None,
        ci_only: bool = False,
        days: int | None = None,
        target_type: Literal["selection", "sequence"] | None = None,
    ) -> list[TestRun]:
        q = self._db.query(TestRun)
        if status:
            q = q.filter(TestRun.status == status)
        if run_type:
            q = q.filter(TestRun.run_type == run_type)
        if ci_only:
            q = q.filter(*ci_context_present_filter())
        if days is not None:
            q = q.filter(TestRun.started_at >= datetime.now(timezone.utc) - timedelta(days=days))
        if target_type:
            selection_target, sequence_target = run_target_predicates()
            target_predicate = sequence_target if target_type == "sequence" else selection_target
            q = q.outerjoin(JobSelection, TestRun.selection_id == JobSelection.id).filter(target_predicate)
        return apply_pagination(q.order_by(TestRun.id.desc()), limit, offset).all()

    def has_active_run_for_selection(self, selection_id: int) -> bool:
        return (
            self._db.query(TestRun.id)
            .filter(
                TestRun.selection_id == selection_id,
                TestRun.status.in_(["PENDING", "RUNNING"]),
            )
            .first()
            is not None
        )

    def update_run_status(self, run_id: str, status: str, **kwargs) -> TestRun | None:
        run = self.get_run(run_id)
        if run is None:
            return None
        run.status = status
        for key in ("started_at", "completed_at", "total_tests",
                    "passed", "failed", "slow", "error"):
            if key in kwargs:
                setattr(run, key, kwargs[key])
        self._db.commit()
        self._db.refresh(run)
        return run

    def request_cancel(self, run_id: str) -> bool:
        """Signal cancellation. Returns False if run not found or already terminal."""
        run = self.get_run(run_id)
        if run is None or run.status in TERMINAL_STATUSES:
            return False
        run.cancel_requested = True
        self._db.commit()
        return True

    def set_run_batch_id(self, run_id: str, batch_id: str) -> TestRun | None:
        run = self.get_run(run_id)
        if run is None:
            return None
        run.run_batch_id = batch_id
        self._db.commit()
        self._db.refresh(run)
        return run

    def is_cancel_requested(self, run_id: str) -> bool:
        """Re-fetch from DB (bypass identity-map cache) and return cancel flag."""
        self._db.expire_all()
        run = self.get_run(run_id)
        return bool(run and run.cancel_requested)

    def add_test_result(self, run_id: str, result: ReconciliationResult) -> TestResult:
        status_val = result.status.value if hasattr(result.status, "value") else str(result.status)
        tr = TestResult(
            run_id=run_id,
            query_name=result.query_name,
            status=status_val,
            duration_seconds=result.duration_seconds,
            source_row_count=result.source_row_count,
            target_row_count=result.target_row_count,
            value_mismatch_count=result.value_mismatch_count,
            missing_in_target_count=result.missing_in_target_count,
            missing_in_source_count=result.missing_in_source_count,
            executed_at=result.executed_at,
            source_file_name=result.source_file_name,
            target_file_name=result.target_file_name,
            sample_rows=result.sample_rows,
            segment_summary=result.segment_summary,
            mismatch_summary=result.mismatch_summary,
            schema_diff=result.schema_diff,
            data_artifact_path=result.data_artifact_path,
            error_message=(result.mismatch_summary or {}).get("error") if status_val == "ERROR" else None,
        )
        self._db.add(tr)
        self._db.commit()
        self._db.refresh(tr)
        return tr

    def get_result_for_job(self, run_id: str, job_name: str) -> TestResult | None:
        return (
            self._db.query(TestResult)
            .filter(TestResult.run_id == run_id, TestResult.query_name == job_name)
            .first()
        )

    def list_results_for_job(self, job_name: str, limit: int = 20, offset: int = 0) -> list[TestResult]:
        return (
            self._db.query(TestResult)
            .join(TestRun, TestResult.run_id == TestRun.run_id)
            .filter(TestResult.query_name == job_name)
            .order_by(TestRun.id.desc())
            .limit(limit)
            .offset(offset)
            .all()
        )

    def add_mismatch_details(
        self, test_result_id: int, mismatches: list[MismatchRecord]
    ) -> None:
        if not mismatches:
            return
        self._db.execute(
            insert(MismatchDetail),
            [
                {
                    "test_result_id": test_result_id,
                    "key_values": json_safe(m.key_values),
                    "column_name": m.column_name,
                    "source_value": str(m.source_value) if m.source_value is not None else None,
                    "target_value": str(m.target_value) if m.target_value is not None else None,
                    "mismatch_type": m.mismatch_type,
                    "delta": m.delta,
                    "relative_delta": m.relative_delta,
                }
                for m in mismatches
            ],
        )
        self._db.commit()

    def count_completed_results(self, run_id: str) -> int:
        return (
            self._db.query(TestResult)
            .filter(
                TestResult.run_id == run_id,
                TestResult.status.notin_(["PENDING", "RUNNING"]),
            )
            .count()
        )

    def get_current_job(self, run_id: str) -> str | None:
        result = (
            self._db.query(TestResult.query_name)
            .filter(TestResult.run_id == run_id, TestResult.status == "RUNNING")
            .order_by(TestResult.id.desc())
            .first()
        )
        return result[0] if result else None

    def _mismatch_base_query(self, result_id: int):
        return self._db.query(MismatchDetail).filter(MismatchDetail.test_result_id == result_id)

    def _apply_mismatch_filters(
        self,
        query,
        *,
        search: str | None = None,
        column: str | None = None,
        mismatch_type: str | None = None,
        accepted: bool | None = None,
        rejected: bool | None = None,
        status: str | None = None,
    ):
        if status is not None:
            if status == "pending":
                accepted, rejected = False, False
            elif status == "accepted":
                accepted, rejected = True, None
            elif status == "rejected":
                accepted, rejected = None, True
        if column == "<row>":
            # Column stats report whole missing rows under this name, but a stored
            # missing row has no column of its own.
            query = query.filter(or_(MismatchDetail.column_name.is_(None), MismatchDetail.column_name == ""))
        elif column:
            query = query.filter(MismatchDetail.column_name == column)
        if mismatch_type:
            query = query.filter(MismatchDetail.mismatch_type == mismatch_type)
        if accepted is not None:
            query = query.filter(MismatchDetail.accepted == accepted)
        if rejected is not None:
            query = query.filter(MismatchDetail.rejected == rejected)
        if search:
            like = f"%{search.lower()}%"
            query = query.filter(or_(
                func.lower(MismatchDetail.column_name).like(like),
                func.lower(MismatchDetail.source_value).like(like),
                func.lower(MismatchDetail.target_value).like(like),
                func.lower(cast(MismatchDetail.key_values, String)).like(like),
            ))
        return query

    def list_mismatches(
        self,
        result_id: int,
        limit: int = 100,
        offset: int = 0,
        search: str | None = None,
        column: str | None = None,
        mismatch_type: str | None = None,
        accepted: bool | None = None,
        rejected: bool | None = None,
        status: str | None = None,
        sort: str = "id",
    ) -> list[MismatchDetail]:
        query = self._apply_mismatch_filters(
            self._mismatch_base_query(result_id),
            search=search, column=column, mismatch_type=mismatch_type,
            accepted=accepted, rejected=rejected, status=status,
        )
        if sort == "column":
            order = (MismatchDetail.column_name, MismatchDetail.id)
        elif sort == "mismatch_type":
            order = (MismatchDetail.mismatch_type, MismatchDetail.id)
        else:
            mismatch_order = case(
                (MismatchDetail.mismatch_type == "missing_in_target", 0),
                (MismatchDetail.mismatch_type == "missing_in_source", 1),
                else_=2,
            )
            order = (mismatch_order, MismatchDetail.id)
        return apply_pagination(query.order_by(*order), limit, offset, maximum=100_000).all()

    def count_mismatches(
        self,
        result_id: int,
        search: str | None = None,
        column: str | None = None,
        mismatch_type: str | None = None,
        accepted: bool | None = None,
        rejected: bool | None = None,
        status: str | None = None,
    ) -> int:
        query = self._apply_mismatch_filters(
            self._db.query(func.count(MismatchDetail.id)).filter(MismatchDetail.test_result_id == result_id),
            search=search, column=column, mismatch_type=mismatch_type,
            accepted=accepted, rejected=rejected, status=status,
        )
        return int(query.scalar() or 0)

    def accept_mismatch(
        self,
        mismatch_id: int,
        note: str,
        accepted_by: str | None,
    ) -> tuple[MismatchDetail, bool]:
        md = self._db.get(MismatchDetail, mismatch_id)
        if md is None:
            raise ValueError(f"MismatchDetail {mismatch_id} not found")
        md.accepted = True
        md.accepted_note = note
        md.accepted_at = datetime.now(timezone.utc)
        md.accepted_by = accepted_by
        md.rejected = False
        md.rejected_note = None
        md.rejected_at = None
        md.rejected_by = None
        self._db.commit()
        self._db.refresh(md)

        unaccepted = (
            self._db.query(MismatchDetail)
            .filter(
                MismatchDetail.test_result_id == md.test_result_id,
                MismatchDetail.accepted == False,  # noqa: E712
            )
            .count()
        )
        status_changed = False
        if unaccepted == 0:
            tr = self._db.get(TestResult, md.test_result_id)
            if tr and tr.status != "PASSED":
                tr.status = "PASSED"
                run = self.get_run(tr.run_id)
                if run:
                    run.passed = max(0, (run.passed or 0) + 1)
                    run.failed = max(0, (run.failed or 0) - 1)
                self._db.commit()
                status_changed = True
        return md, status_changed

    def reject_mismatch(
        self,
        mismatch_id: int,
        note: str,
        rejected_by: str | None,
    ) -> tuple[MismatchDetail, bool]:
        md = self._db.get(MismatchDetail, mismatch_id)
        if md is None:
            raise ValueError(f"MismatchDetail {mismatch_id} not found")
        md.rejected = True
        md.rejected_note = note
        md.rejected_at = datetime.now(timezone.utc)
        md.rejected_by = rejected_by
        md.accepted = False
        md.accepted_note = None
        md.accepted_at = None
        md.accepted_by = None
        self._db.commit()
        self._db.refresh(md)
        return md, False

    def bulk_accept_mismatches(
        self,
        result_ids: list[int],
        note: str,
        accepted_by: str | None,
    ) -> dict:
        unaccepted = (
            self._db.query(MismatchDetail)
            .filter(
                MismatchDetail.test_result_id.in_(result_ids),
                MismatchDetail.accepted == False,  # noqa: E712
            )
            .all()
        )
        accepted_ids = []
        for md in unaccepted:
            md.accepted = True
            md.accepted_note = note
            md.accepted_at = datetime.now(timezone.utc)
            md.accepted_by = accepted_by
            accepted_ids.append(md.id)

        self._db.commit()

        status_updated = 0
        for result_id in {md.test_result_id for md in unaccepted}:
            remaining = (
                self._db.query(MismatchDetail)
                .filter(
                    MismatchDetail.test_result_id == result_id,
                    MismatchDetail.accepted == False,  # noqa: E712
                )
                .count()
            )
            if remaining == 0:
                tr = self._db.get(TestResult, result_id)
                if tr and tr.status != "PASSED":
                    tr.status = "PASSED"
                    run = self.get_run(tr.run_id)
                    if run:
                        run.passed = max(0, (run.passed or 0) + 1)
                        run.failed = max(0, (run.failed or 0) - 1)
                    status_updated += 1
        if status_updated > 0:
            self._db.commit()

        return {
            "accepted_mismatch_count": len(accepted_ids),
            "result_status_updated": status_updated,
            "result_ids": list({md.test_result_id for md in unaccepted}),
            "accepted_ids": accepted_ids,
        }

    def bulk_decide_mismatches(
        self,
        result_id: int,
        decision: str,
        note: str,
        decided_by: str | None,
        *,
        search: str | None = None,
        column: str | None = None,
        mismatch_type: str | None = None,
        status: str | None = None,
    ) -> dict:
        matched = self._apply_mismatch_filters(
            self._mismatch_base_query(result_id),
            search=search, column=column, mismatch_type=mismatch_type, status=status,
        ).all()
        matched_count = len(matched)

        if decision == "accept":
            targets = [md for md in matched if not md.accepted]
        else:
            targets = [md for md in matched if not md.rejected]

        now = datetime.now(timezone.utc)
        for md in targets:
            if decision == "accept":
                md.accepted = True
                md.accepted_note = note
                md.accepted_at = now
                md.accepted_by = decided_by
                md.rejected = False
                md.rejected_note = None
                md.rejected_at = None
                md.rejected_by = None
            else:
                md.rejected = True
                md.rejected_note = note
                md.rejected_at = now
                md.rejected_by = decided_by
                md.accepted = False
                md.accepted_note = None
                md.accepted_at = None
                md.accepted_by = None
        self._db.commit()

        result_status_updated = False
        if decision == "accept" and targets:
            remaining = (
                self._db.query(MismatchDetail)
                .filter(
                    MismatchDetail.test_result_id == result_id,
                    MismatchDetail.accepted == False,  # noqa: E712
                )
                .count()
            )
            if remaining == 0:
                tr = self._db.get(TestResult, result_id)
                if tr and tr.status != "PASSED":
                    tr.status = "PASSED"
                    run = self.get_run(tr.run_id)
                    if run:
                        run.passed = max(0, (run.passed or 0) + 1)
                        run.failed = max(0, (run.failed or 0) - 1)
                    self._db.commit()
                    result_status_updated = True

        return {
            "decision": decision,
            "matched_count": matched_count,
            "decided_count": len(targets),
            "result_status_updated": result_status_updated,
        }

    def count_unaccepted_mismatches(self, result_id: int) -> int:
        return (
            self._db.query(MismatchDetail)
            .filter(
                MismatchDetail.test_result_id == result_id,
                MismatchDetail.accepted == False,  # noqa: E712
            )
            .count()
        )

    def get_pair_runs(self, pair_id: str) -> list[TestRun]:
        return (
            self._db.query(TestRun)
            .filter(TestRun.pair_id == pair_id)
            .all()
        )

    def delete_run(self, run_id: str) -> bool:
        run = self.get_run(run_id)
        if run is None:
            return False
        self._db.delete(run)
        self._db.commit()
        return True

    def list_pairs(self) -> list[str]:
        rows = (
            self._db.query(TestRun.pair_id)
            .filter(TestRun.pair_id.isnot(None))
            .distinct()
            .all()
        )
        return [r[0] for r in rows]

    def set_baseline(self, run_id: str) -> TestRun | None:
        run = self.get_run(run_id)
        if run is None:
            return None
        self._db.query(TestRun).filter_by(
            source_env=run.source_env, target_env=run.target_env
        ).update({"is_baseline": False})
        run.is_baseline = True
        self._db.commit()
        self._db.refresh(run)
        return run

    def get_baseline(self, source_env: str, target_env: str) -> TestRun | None:
        return (
            self._db.query(TestRun)
            .filter_by(source_env=source_env, target_env=target_env, is_baseline=True)
            .first()
        )

    def mismatch_distribution(
        self, result_id: int, top_n: int = 10
    ) -> list[dict]:
        from sqlalchemy import func
        rows = (
            self._db.query(
                MismatchDetail.column_name,
                MismatchDetail.source_value,
                MismatchDetail.target_value,
                func.count(MismatchDetail.id).label("count"),
            )
            .filter(MismatchDetail.test_result_id == result_id)
            .group_by(
                MismatchDetail.column_name,
                MismatchDetail.source_value,
                MismatchDetail.target_value,
            )
            .order_by(func.count(MismatchDetail.id).desc())
            .limit(top_n)
            .all()
        )
        return [
            {"column": r.column_name, "source": r.source_value, "target": r.target_value, "count": r.count}
            for r in rows
        ]


# ---------------------------------------------------------------------------
# P0 — Auth: API token repository
# ---------------------------------------------------------------------------


class RunBatchRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def create(
        self,
        *,
        batch_id: str,
        target_type: str,
        target_id: int,
        variable_name: str,
        start_value: str,
        iterations: int,
        step_days: int,
        weekend_policy: str,
        stop_on_failure: bool = False,
    ) -> RunBatch:
        batch = RunBatch(
            batch_id=batch_id,
            target_type=target_type,
            target_id=target_id,
            variable_name=variable_name,
            start_value=start_value,
            iterations=iterations,
            step_days=step_days,
            weekend_policy=weekend_policy,
            stop_on_failure=stop_on_failure,
        )
        self._db.add(batch)
        self._db.commit()
        self._db.refresh(batch)
        return batch

    def get(self, batch_id: str) -> RunBatch | None:
        return self._db.query(RunBatch).filter(RunBatch.batch_id == batch_id).first()

    def stop(self, batch_id: str) -> RunBatch | None:
        batch = self.get(batch_id)
        if batch is None:
            return None
        if batch.status not in {"COMPLETED", "STOPPED", "FAILED"}:
            batch.status = "STOPPED"
            batch.completed_at = datetime.now(timezone.utc)
        self._db.commit()
        self._db.refresh(batch)
        return batch

    def increment_completed(self, batch_id: str) -> RunBatch | None:
        batch = self.get(batch_id)
        if batch is None:
            return None
        batch.completed = (batch.completed or 0) + 1
        self._db.commit()
        self._db.refresh(batch)
        return batch

    def complete(self, batch_id: str, status: str = "COMPLETED") -> RunBatch | None:
        batch = self.get(batch_id)
        if batch is None:
            return None
        batch.status = status
        batch.completed_at = datetime.now(timezone.utc)
        self._db.commit()
        self._db.refresh(batch)
        return batch

    def set_current(self, batch_id: str, iteration: int, value: str) -> RunBatch | None:
        batch = self.get(batch_id)
        if batch is None:
            return None
        batch.current_iteration = iteration
        batch.current_value = value
        self._db.commit()
        self._db.refresh(batch)
        return batch

    def member_runs(self, batch_id: str) -> list[TestRun]:
        return (
            self._db.query(TestRun)
            .filter(TestRun.run_batch_id == batch_id)
            .order_by(TestRun.id)
            .all()
        )


_FILE_SERVER_SECRET_FIELDS = frozenset({
    "password", "private_key", "key_passphrase", "aws_secret_access_key", "aws_session_token", "api_key",
    "gcp_credentials_json",
})


class FileServerProfileRepository:
    """CRUD + encrypt-at-rest for FileServerProfile. Kept separate from
    ConfigRepository's `_transform_secret_fields` (which walks a JSON blob
    keyed by the shared SECRET_FIELDS set) because this is a plain table with
    its own explicit field list -- a generic name like `password` here would
    otherwise collide with unrelated uses of SECRET_FIELDS elsewhere."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def _encrypt_fields(self, data: dict) -> dict:
        from api.services.secret_store import encrypt_secret
        return {
            k: (encrypt_secret(v) if k in _FILE_SERVER_SECRET_FIELDS and isinstance(v, str) and v else v)
            for k, v in data.items()
        }

    def create(self, data: dict) -> FileServerProfile:
        profile = FileServerProfile(**self._encrypt_fields(data))
        self._db.add(profile)
        self._db.commit()
        self._db.refresh(profile)
        return profile

    def list(self) -> list[FileServerProfile]:
        return self._db.query(FileServerProfile).order_by(FileServerProfile.name).all()

    def get(self, profile_id: int) -> FileServerProfile | None:
        return self._db.get(FileServerProfile, profile_id)

    def get_by_name(self, name: str) -> FileServerProfile | None:
        """Plain, undecrypted lookup for existence checks (e.g. duplicate-name
        validation on create) -- callers that need the resolved secrets should
        use get_decrypted_by_name instead."""
        return self._db.query(FileServerProfile).filter(FileServerProfile.name == name).first()

    def update(self, profile_id: int, data: dict) -> FileServerProfile | None:
        profile = self._db.get(FileServerProfile, profile_id)
        if profile is None:
            return None
        for key, value in self._encrypt_fields(data).items():
            setattr(profile, key, value)
        profile.updated_at = datetime.now(timezone.utc)
        self._db.commit()
        self._db.refresh(profile)
        return profile

    def delete(self, profile_id: int) -> bool:
        profile = self._db.get(FileServerProfile, profile_id)
        if profile is None:
            return False
        self._db.delete(profile)
        self._db.commit()
        return True

    def get_decrypted_by_name(self, name: str) -> "ResolvedFileServerProfile | None":
        profile = self._db.query(FileServerProfile).filter(FileServerProfile.name == name).first()
        if profile is None:
            return None
        from api.services.secret_store import decrypt_secret
        return ResolvedFileServerProfile(
            id=profile.id, name=profile.name, kind=profile.kind,
            host=profile.host, port=profile.port, username=profile.username,
            auth_method=profile.auth_method,
            password=decrypt_secret(profile.password) if profile.password else None,
            private_key=decrypt_secret(profile.private_key) if profile.private_key else None,
            key_passphrase=decrypt_secret(profile.key_passphrase) if profile.key_passphrase else None,
            host_key_fingerprint=profile.host_key_fingerprint,
            aws_access_key_id=profile.aws_access_key_id,
            aws_secret_access_key=decrypt_secret(profile.aws_secret_access_key) if profile.aws_secret_access_key else None,
            aws_session_token=decrypt_secret(profile.aws_session_token) if profile.aws_session_token else None,
            region_name=profile.region_name,
            endpoint_url=profile.endpoint_url,
            protocol=profile.protocol,
            api_key_header=profile.api_key_header,
            api_key=decrypt_secret(profile.api_key) if profile.api_key else None,
            tls_ca_bundle=profile.tls_ca_bundle,
            gcp_credentials_json=decrypt_secret(profile.gcp_credentials_json) if profile.gcp_credentials_json else None,
            gcp_project=profile.gcp_project,
            gcp_impersonate_service_account=profile.gcp_impersonate_service_account,
        )


import hashlib
import hmac as _hmac
import os
import secrets as _secrets

_TOKEN_MAX_TTL_DAYS = 730  # hard cap: no token lives longer than 2 years

# HMAC key bound to this server installation.  Set TOKEN_HMAC_SECRET in the
# environment to a long random value (e.g. `openssl rand -hex 32`).
# Without it, a DB-only compromise would let an attacker verify token hashes;
# with it, the attacker also needs this secret.
_HMAC_SECRET: bytes = os.environ.get("TOKEN_HMAC_SECRET", "").encode() or b""


class TokenRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    @staticmethod
    def _hash(raw: str) -> str:
        """Return HMAC-SHA256 when TOKEN_HMAC_SECRET is set, else plain SHA-256."""
        if _HMAC_SECRET:
            return _hmac.new(_HMAC_SECRET, raw.encode(), hashlib.sha256).hexdigest()
        return hashlib.sha256(raw.encode()).hexdigest()

    def create(self, name: str, expires_at: datetime | None = None, is_admin: bool = False,
               role: str = "full") -> tuple[str, ApiToken]:
        if expires_at is not None:
            cap = datetime.now(timezone.utc) + timedelta(days=_TOKEN_MAX_TTL_DAYS)
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if expires_at > cap:
                expires_at = cap
        raw = "etl_" + _secrets.token_hex(32)
        token = ApiToken(
            token_hash=self._hash(raw),
            name=name,
            expires_at=expires_at,
            is_admin=is_admin,
            token_hint=raw[-8:],
            role=role,
        )
        self._db.add(token)
        self._db.commit()
        self._db.refresh(token)
        return raw, token

    def verify(self, raw: str) -> ApiToken | None:
        h = self._hash(raw)
        token = self._db.query(ApiToken).filter_by(token_hash=h, enabled=True).first()

        # Migration path: if TOKEN_HMAC_SECRET is set but the stored hash is the
        # old plain-SHA256 value, re-hash and update the row transparently.
        if token is None and _HMAC_SECRET:
            legacy_h = hashlib.sha256(raw.encode()).hexdigest()
            token = self._db.query(ApiToken).filter_by(token_hash=legacy_h, enabled=True).first()
            if token is not None:
                token.token_hash = h  # upgrade to HMAC hash
                self._db.commit()

        if token is None:
            return None
        exp = token.expires_at
        if exp:
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            if exp < datetime.now(timezone.utc):
                return None
        token.last_used_at = datetime.now(timezone.utc)
        self._db.commit()
        return token

    def list(self) -> list[ApiToken]:
        return self._db.query(ApiToken).order_by(ApiToken.created_at.desc()).all()

    def revoke(self, token_id: int) -> str | None:
        token = self._db.get(ApiToken, token_id)
        if token is None:
            return None
        token_hash = token.token_hash
        token.enabled = False
        self._db.commit()
        return token_hash

    def count(self) -> int:
        return self._db.query(ApiToken).count()


# ---------------------------------------------------------------------------
# P0 — Alerting: notification hook repository
# ---------------------------------------------------------------------------

class NotificationRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def create(self, name: str, url: str, events: list[str],
               secret: str | None = None, channel: str = "generic",
               subject_template: str | None = None, body_template: str | None = None) -> NotificationHook:
        from api.services.secret_store import encrypt_secret
        stored_secret = encrypt_secret(secret) if secret else secret
        hook = NotificationHook(name=name, url=url, events=events, secret=stored_secret, channel=channel,
                                 subject_template=subject_template or None, body_template=body_template or None)
        self._db.add(hook)
        self._db.commit()
        self._db.refresh(hook)
        return hook

    def list(self) -> list[NotificationHook]:
        return self._db.query(NotificationHook).order_by(NotificationHook.id).all()

    def get(self, hook_id: int) -> NotificationHook | None:
        return self._db.get(NotificationHook, hook_id)

    def delete(self, hook_id: int) -> bool:
        hook = self._db.get(NotificationHook, hook_id)
        if hook is None:
            return False
        self._db.delete(hook)
        self._db.commit()
        return True

    def update(self, hook_id: int, enabled: bool | None = None,
               events: list[str] | None = None, subject_template: str | None = None,
               body_template: str | None = None) -> NotificationHook | None:
        hook = self._db.get(NotificationHook, hook_id)
        if hook is None:
            return None
        if enabled is not None:
            hook.enabled = enabled
        if events is not None:
            hook.events = events
        if subject_template is not None:
            hook.subject_template = subject_template or None
        if body_template is not None:
            hook.body_template = body_template or None
        self._db.commit()
        self._db.refresh(hook)
        return hook

    def list_enabled_for_event(self, event: str) -> list[NotificationHook]:
        return (
            self._db.query(NotificationHook)
            .filter(NotificationHook.enabled.is_(True))
            .all()
        )


# ---------------------------------------------------------------------------
# P0 — Alerting: notification delivery repository
# ---------------------------------------------------------------------------

class NotificationDeliveryRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def create_delivery_attempt(
        self,
        hook_id: int,
        run_id: str,
        event: str,
        status: str = "pending",
        error_message: str | None = None,
        response_status_code: int | None = None,
        response_body: str | None = None
    ) -> NotificationDelivery:
        delivery = NotificationDelivery(
            hook_id=hook_id,
            run_id=run_id,
            event=event,
            status=status,
            attempt_count=1,
            last_attempt_at=datetime.now(timezone.utc),
            error_message=error_message,
            response_status_code=response_status_code,
            response_body=response_body
        )
        self._db.add(delivery)
        self._db.commit()
        self._db.refresh(delivery)
        return delivery

    def update_delivery_status(
        self,
        delivery_id: int,
        status: str,
        error_message: str | None = None,
        response_status_code: int | None = None,
        response_body: str | None = None
    ) -> NotificationDelivery | None:
        delivery = self._db.get(NotificationDelivery, delivery_id)
        if delivery is None:
            return None

        delivery.status = status
        delivery.last_attempt_at = datetime.now(timezone.utc)
        if status == "success":
            delivery.delivered_at = datetime.now(timezone.utc)

        if error_message is not None:
            delivery.error_message = error_message
        if response_status_code is not None:
            delivery.response_status_code = response_status_code
        if response_body is not None:
            delivery.response_body = response_body

        self._db.commit()
        self._db.refresh(delivery)
        return delivery

    def list_deliveries_for_run(
        self,
        run_id: str,
        limit: int = 50,
        offset: int = 0
    ) -> list[NotificationDelivery]:
        return (
            self._db.query(NotificationDelivery)
            .filter(NotificationDelivery.run_id == run_id)
            .order_by(NotificationDelivery.id.desc())
            .offset(offset)
            .limit(limit)
            .all()
        )

    def list_deliveries_for_hook(
        self,
        hook_id: int,
        limit: int = 50,
        offset: int = 0
    ) -> list[NotificationDelivery]:
        return (
            self._db.query(NotificationDelivery)
            .filter(NotificationDelivery.hook_id == hook_id)
            .order_by(NotificationDelivery.id.desc())
            .offset(offset)
            .limit(limit)
            .all()
        )

    def get_latest_delivery(
        self,
        hook_id: int,
        run_id: str,
        event: str
    ) -> NotificationDelivery | None:
        return (
            self._db.query(NotificationDelivery)
            .filter(
                NotificationDelivery.hook_id == hook_id,
                NotificationDelivery.run_id == run_id,
                NotificationDelivery.event == event
            )
            .order_by(NotificationDelivery.id.desc())
            .first()
        )


# ---------------------------------------------------------------------------
# P0 — Scheduling: schedule repository
# ---------------------------------------------------------------------------

class ScheduleRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def create(self, data: dict) -> ScheduledRun:
        sched = ScheduledRun(**{k: v for k, v in data.items()
                                if hasattr(ScheduledRun, k)})
        self._db.add(sched)
        self._db.commit()
        self._db.refresh(sched)
        return sched

    def get(self, schedule_id: int) -> ScheduledRun | None:
        return self._db.get(ScheduledRun, schedule_id)

    def get_by_name(self, name: str) -> ScheduledRun | None:
        return self._db.query(ScheduledRun).filter_by(name=name).first()

    def list(self) -> list[ScheduledRun]:
        return self._db.query(ScheduledRun).order_by(ScheduledRun.name).all()

    def list_enabled(self) -> list[ScheduledRun]:
        return self._db.query(ScheduledRun).filter_by(enabled=True).all()

    def update(self, schedule_id: int, data: dict) -> ScheduledRun | None:
        sched = self._db.get(ScheduledRun, schedule_id)
        if sched is None:
            return None
        for k, v in data.items():
            if hasattr(sched, k):
                setattr(sched, k, v)
        self._db.commit()
        self._db.refresh(sched)
        return sched

    def delete(self, schedule_id: int) -> bool:
        sched = self._db.get(ScheduledRun, schedule_id)
        if sched is None:
            return False
        self._db.delete(sched)
        self._db.commit()
        return True

    def touch(self, schedule_id: int, last_run_at: datetime,
              next_run_at: datetime | None = None) -> None:
        sched = self._db.get(ScheduledRun, schedule_id)
        if sched:
            sched.last_run_at = last_run_at
            if next_run_at:
                sched.next_run_at = next_run_at
            self._db.commit()

    def advance_batch_cursor(
        self,
        schedule_id: int,
        next_value: str,
        *,
        increment_firings: bool,
        disable_if_complete: bool = True,
        expected_current_value: str | None = None,
    ) -> ScheduledRun | None:
        """`expected_current_value`, when given, makes this a compare-and-swap:
        the cursor only advances if `batch_next_value` still matches what the
        caller read before computing `next_value`. A manual "run now" racing a
        cron firing (or another run-now) for the same schedule_id -- the one
        case not already serialized by APScheduler's max_instances=1 -- then
        loses the race harmlessly (no-op, logged by the caller) instead of
        silently clobbering the other firing's advance."""
        sched = self._db.get(ScheduledRun, schedule_id)
        if sched is None:
            return None
        if expected_current_value is not None and sched.batch_next_value != expected_current_value:
            return None
        sched.batch_next_value = next_value
        if increment_firings:
            sched.firings_completed = (sched.firings_completed or 0) + 1
        if (
            disable_if_complete
            and sched.batch_max_firings is not None
            and (sched.firings_completed or 0) >= sched.batch_max_firings
        ):
            sched.enabled = False
        self._db.commit()
        self._db.refresh(sched)
        return sched


@dataclass(frozen=True)
class SchedulerTelemetryQuery:
    from_dt: datetime | None = None
    to_dt: datetime | None = None
    schedule_id: int | None = None
    job: str | None = None
    status: str | None = None
    exit_code: int | None = None


class SchedulerTelemetryRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def record_event(
        self,
        *,
        schedule_id: int | None,
        schedule_name: str,
        event_state: str,
        status: str,
        job_name: str | None = None,
        selection_id: int | None = None,
        selection_version: int | None = None,
        run_id: str | None = None,
        exit_code: int | None = None,
        started_at: datetime | None = None,
        finished_at: datetime | None = None,
        duration_ms: int | None = None,
        error_summary: str | None = None,
        metadata_json: dict | None = None,
        created_at: datetime | None = None,
    ) -> SchedulerTelemetryEvent:
        event = SchedulerTelemetryEvent(
            schedule_id=schedule_id,
            schedule_name=schedule_name,
            job_name=job_name,
            selection_id=selection_id,
            selection_version=selection_version,
            run_id=run_id,
            event_state=event_state.lower(),
            status=status.upper(),
            exit_code=exit_code,
            started_at=started_at,
            finished_at=finished_at,
            duration_ms=duration_ms,
            error_summary=error_summary,
            metadata_json=metadata_json or {},
            created_at=created_at or datetime.now(timezone.utc),
        )
        self._db.add(event)
        self._db.commit()
        self._db.refresh(event)
        return event

    def query_events(self, filters: SchedulerTelemetryQuery | None = None) -> list[SchedulerTelemetryEvent]:
        filters = filters or SchedulerTelemetryQuery()
        q = self._db.query(SchedulerTelemetryEvent)
        if filters.from_dt is not None:
            q = q.filter(SchedulerTelemetryEvent.created_at >= filters.from_dt)
        if filters.to_dt is not None:
            q = q.filter(SchedulerTelemetryEvent.created_at <= filters.to_dt)
        if filters.schedule_id is not None:
            q = q.filter(SchedulerTelemetryEvent.schedule_id == filters.schedule_id)
        if filters.job:
            pattern = f"%{filters.job.lower()}%"
            q = q.filter(or_(
                func.lower(SchedulerTelemetryEvent.schedule_name).like(pattern),
                func.lower(SchedulerTelemetryEvent.job_name).like(pattern),
            ))
        if filters.status:
            q = q.filter(SchedulerTelemetryEvent.status == filters.status.upper())
        if filters.exit_code is not None:
            q = q.filter(SchedulerTelemetryEvent.exit_code == filters.exit_code)
        return q.order_by(SchedulerTelemetryEvent.created_at.asc(), SchedulerTelemetryEvent.id.asc()).all()

    def latest_by_schedule(self) -> dict[int, SchedulerTelemetryEvent]:
        rows = self._db.query(SchedulerTelemetryEvent).order_by(
            SchedulerTelemetryEvent.schedule_id.asc(),
            SchedulerTelemetryEvent.created_at.desc(),
            SchedulerTelemetryEvent.id.desc(),
        ).all()
        latest: dict[int, SchedulerTelemetryEvent] = {}
        for row in rows:
            if row.schedule_id is not None and row.schedule_id not in latest:
                latest[row.schedule_id] = row
        return latest

    def prune_older_than(self, cutoff: datetime) -> int:
        deleted = self._db.query(SchedulerTelemetryEvent).filter(
            SchedulerTelemetryEvent.created_at < cutoff
        ).delete(synchronize_session=False)
        self._db.commit()
        return int(deleted or 0)


# ---------------------------------------------------------------------------
# P3 — Job Lineage repository
# ---------------------------------------------------------------------------

class LineageRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def job_graph(self) -> dict:
        jobs = self._db.query(SavedJob).all()
        edges = self._db.query(JobLineageEdge).all()
        nodes = [{"name": j.name, "job_type": j.job_type} for j in jobs]
        edge_list = [
            {"from": e.upstream_job, "to": e.downstream_job, "type": e.edge_type}
            for e in edges
        ]
        return {"nodes": nodes, "edges": edge_list}

    def get_upstream(self, job_name: str) -> list[str]:
        rows = (
            self._db.query(JobLineageEdge.upstream_job)
            .filter_by(downstream_job=job_name)
            .all()
        )
        return [r[0] for r in rows]

    def get_downstream(self, job_name: str) -> list[str]:
        rows = (
            self._db.query(JobLineageEdge.downstream_job)
            .filter_by(upstream_job=job_name)
            .all()
        )
        return [r[0] for r in rows]


class AuditRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def log(
        self,
        actor: str | None,
        action: str,
        resource_type: str,
        resource_id: str | None = None,
        diff: dict | None = None,
    ) -> AuditEvent:
        event = AuditEvent(
            actor=actor,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            diff=diff,
        )
        self._db.add(event)
        self._db.commit()
        self._db.refresh(event)
        return event

    def list(
        self,
        resource_type: str | None = None,
        resource_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[AuditEvent]:
        q = self._db.query(AuditEvent)
        if resource_type:
            q = q.filter(AuditEvent.resource_type == resource_type)
        if resource_id:
            q = q.filter(AuditEvent.resource_id == resource_id)
        q = q.order_by(AuditEvent.created_at.desc())
        return apply_pagination(q, limit, offset).all()


class RunStepRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def materialize_steps(self, run_id: str, steps: list) -> list[RunStep]:
        rows: list[RunStep] = []
        for i, step in enumerate(steps):
            cond = step.condition.model_dump() if step.condition is not None else None
            row = RunStep(
                run_id=run_id,
                job_name=step.job_name,
                step_index=i,
                status="PENDING",
                hold_after=step.hold_after,
                condition=cond,
                wait_seconds=step.wait_seconds,
                # DAG fields are absent on plain SequenceStep, which is still a
                # valid input shape -- fall back to chain-equivalent defaults.
                step_id=getattr(step, "step_id", None),
                depends_on=list(getattr(step, "depends_on", []) or []),
                trigger_rule=getattr(step, "trigger_rule", "all_success"),
                max_retries=getattr(step, "max_retries", None),
                on_failure=getattr(step, "on_failure", "skip_downstream"),
            )
            self._db.add(row)
            rows.append(row)
        self._db.commit()
        for row in rows:
            self._db.refresh(row)
        return rows

    def get_step(self, run_id: str, step_index: int) -> RunStep | None:
        return (
            self._db.query(RunStep)
            .filter(RunStep.run_id == run_id, RunStep.step_index == step_index)
            .first()
        )

    def get_step_by_step_id(self, run_id: str, step_id: str) -> RunStep | None:
        return (
            self._db.query(RunStep)
            .filter(RunStep.run_id == run_id, RunStep.step_id == step_id)
            .first()
        )

    def set_status_by_step_id(self, run_id: str, step_id: str, status: str, **kwargs) -> RunStep | None:
        step = self.get_step_by_step_id(run_id, step_id)
        if step is None:
            return None
        return self.update_status(run_id, step.step_index, status, **kwargs)

    def get_release_by_step_id(self, run_id: str, step_id: str) -> str | None:
        """The release action for a held step, or None while it is still held."""
        step = self.get_step_by_step_id(run_id, step_id)
        if step is None:
            return "approve"
        if step.status == "HELD":
            return None
        return step.release_action or "approve"

    def list_steps(self, run_id: str) -> list[RunStep]:
        return (
            self._db.query(RunStep)
            .filter(RunStep.run_id == run_id)
            .order_by(RunStep.step_index)
            .all()
        )

    def update_status(
        self, run_id: str, step_index: int, status: str, **kwargs
    ) -> RunStep | None:
        step = self.get_step(run_id, step_index)
        if step is None:
            return None
        now = datetime.now(timezone.utc)
        if status == "RUNNING" and step.started_at is None:
            step.started_at = now
        if step.status == "RUNNING" and status != "RUNNING" and step.finished_at is None:
            step.finished_at = now
        step.status = status
        for k, v in kwargs.items():
            setattr(step, k, v)
        self._db.commit()
        self._db.refresh(step)
        return step

    def release_step(
        self,
        run_id: str,
        step_index: int,
        action: str,
        note: str,
        released_by: str,
    ) -> RunStep | None:
        step = self.get_step(run_id, step_index)
        if step is None or step.status != "HELD":
            return None
        _status_map = {"approve": "APPROVED", "skip": "SKIPPED", "cancel": "CANCELLED"}
        step.status = _status_map.get(action.lower(), action.upper())
        step.release_action = action
        step.release_note = note
        step.released_by = released_by
        step.released_at = datetime.now(timezone.utc)
        self._db.commit()
        self._db.refresh(step)
        return step

    def cancel_remaining(self, run_id: str, from_index: int) -> None:
        (
            self._db.query(RunStep)
            .filter(
                RunStep.run_id == run_id,
                RunStep.step_index >= from_index,
                RunStep.status == "PENDING",
            )
            .update({"status": "CANCELLED"})
        )
        self._db.commit()


class ColumnProfileRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def save(
        self, job_name: str, run_id: str | None, column_name: str,
        null_rate: float | None, distinct_count: int | None,
        min_val: str | None, max_val: str | None,
        mean_val: float | None, std_val: float | None,
        p25: float | None, p50: float | None, p75: float | None, p95: float | None,
    ) -> None:
        from etl_framework.repository.models import ColumnProfile
        row = ColumnProfile(
            job_name=job_name, run_id=run_id, column_name=column_name,
            null_rate=null_rate, distinct_count=distinct_count,
            min_val=min_val, max_val=max_val,
            mean_val=mean_val, std_val=std_val,
            p25=p25, p50=p50, p75=p75, p95=p95,
            captured_at=datetime.now(timezone.utc),
        )
        self._db.add(row)

    def get_latest(self, job_name: str) -> list:
        from etl_framework.repository.models import ColumnProfile
        from sqlalchemy import func
        max_captured = (
            self._db.query(
                ColumnProfile.column_name,
                func.max(ColumnProfile.captured_at).label("max_captured"),
            )
            .filter(ColumnProfile.job_name == job_name)
            .group_by(ColumnProfile.column_name)
            .subquery()
        )
        return (
            self._db.query(ColumnProfile)
            .join(
                max_captured,
                (ColumnProfile.column_name == max_captured.c.column_name)
                & (ColumnProfile.captured_at == max_captured.c.max_captured),
            )
            .filter(ColumnProfile.job_name == job_name)
            .all()
        )

    def get_history(self, job_name: str, column_name: str) -> list:
        from etl_framework.repository.models import ColumnProfile
        return (
            self._db.query(ColumnProfile)
            .filter(
                ColumnProfile.job_name == job_name,
                ColumnProfile.column_name == column_name,
            )
            .order_by(ColumnProfile.captured_at.asc())
            .all()
        )

    def get_latest_for_run(self, job_name: str, run_id: str) -> list:
        from etl_framework.repository.models import ColumnProfile
        return (
            self._db.query(ColumnProfile)
            .filter(ColumnProfile.job_name == job_name, ColumnProfile.run_id == run_id)
            .all()
        )


class SchemaSnapshotRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def save(self, job_name: str, run_id: str | None, environment: str, columns: list[dict]) -> None:
        from etl_framework.repository.models import SchemaSnapshot
        row = SchemaSnapshot(
            job_name=job_name, run_id=run_id, environment=environment,
            columns=columns, captured_at=datetime.now(timezone.utc),
        )
        self._db.add(row)

    def get_latest(self, job_name: str, environment: str):
        from etl_framework.repository.models import SchemaSnapshot
        return (
            self._db.query(SchemaSnapshot)
            .filter(SchemaSnapshot.job_name == job_name, SchemaSnapshot.environment == environment)
            .order_by(SchemaSnapshot.captured_at.desc())
            .first()
        )

    def get_history(self, job_name: str, environment: str) -> list:
        from etl_framework.repository.models import SchemaSnapshot
        return (
            self._db.query(SchemaSnapshot)
            .filter(SchemaSnapshot.job_name == job_name, SchemaSnapshot.environment == environment)
            .order_by(SchemaSnapshot.captured_at.asc())
            .all()
        )


# ---------------------------------------------------------------------------
# App-wide settings repository
# ---------------------------------------------------------------------------

class SettingsRepository:
    """Single-row app-wide settings (id=1)."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def _get_or_create(self) -> AppSettings:
        row = self._db.get(AppSettings, 1)
        if row is None:
            row = AppSettings(id=1, timezone="UTC", upload_retention_days=30)
            self._db.add(row)
            self._db.commit()
            self._db.refresh(row)
        return row

    def get_timezone(self) -> str:
        return self._get_or_create().timezone

    def get_upload_retention_days(self) -> int:
        return int(self._get_or_create().upload_retention_days or 30)

    def get_bo_download_dir(self) -> str:
        return self._get_or_create().bo_download_dir or ""

    def set_bo_download_dir(self, path: str) -> AppSettings:
        """Empty disables the feature. Anything else must be a writable
        directory that exists right now.

        Validating here catches a typo where the user can act on it. It cannot
        be the only check — a network share can be reachable at save and gone
        at download — so bo_archive still treats every write as fallible.
        """
        cleaned = (path or "").strip()
        if cleaned:
            candidate = Path(cleaned)
            if not candidate.is_absolute():
                raise ValueError(
                    f"Download directory must be an absolute path such as "
                    f"C:\\reports or \\\\server\\share\\reports: {cleaned}")
            if not candidate.exists():
                raise ValueError(f"Download directory does not exist: {cleaned}")
            if not candidate.is_dir():
                raise ValueError(f"Download directory is not a directory: {cleaned}")
            # Advisory on Windows; download-time failure is the real check.
            if not os.access(candidate, os.W_OK):
                raise ValueError(f"Download directory is not writable: {cleaned}")
        row = self._get_or_create()
        row.bo_download_dir = str(candidate) if cleaned else ""
        row.updated_at = datetime.now(timezone.utc)
        self._db.commit()
        self._db.refresh(row)
        return row

    def set_timezone(self, tz_name: str) -> AppSettings:
        from zoneinfo import ZoneInfo
        try:
            ZoneInfo(tz_name)
        except Exception as exc:
            raise ValueError(f"Unknown timezone: {tz_name}") from exc
        row = self._get_or_create()
        row.timezone = tz_name
        row.updated_at = datetime.now(timezone.utc)
        self._db.commit()
        self._db.refresh(row)
        return row

    def set_upload_retention_days(self, days: int) -> AppSettings:
        if days < 1:
            raise ValueError("upload_retention_days must be at least 1")
        row = self._get_or_create()
        row.upload_retention_days = int(days)
        row.updated_at = datetime.now(timezone.utc)
        self._db.commit()
        self._db.refresh(row)
        return row

    def get_smtp_config(self) -> dict:
        """Decrypted SMTP settings for delivery. Never expose smtp_password from this dict."""
        from api.services.secret_store import decrypt_secret
        row = self._get_or_create()
        return {
            "host": row.smtp_host or "",
            "port": int(row.smtp_port or 587),
            "from_addr": row.smtp_from or "",
            "user": row.smtp_user or "",
            "password": decrypt_secret(row.smtp_password) if row.smtp_password else "",
            "use_tls": bool(row.smtp_use_tls),
        }

    def set_smtp_config(self, host: str | None = None, port: int | None = None,
                         from_addr: str | None = None, user: str | None = None,
                         password: str | None = None, use_tls: bool | None = None) -> AppSettings:
        from api.services.secret_store import encrypt_secret
        row = self._get_or_create()
        if host is not None:
            row.smtp_host = host.strip()
        if port is not None:
            if not (1 <= port <= 65535):
                raise ValueError("smtp_port must be between 1 and 65535")
            row.smtp_port = port
        if from_addr is not None:
            row.smtp_from = from_addr.strip()
        if user is not None:
            row.smtp_user = user.strip()
        if password is not None:
            row.smtp_password = encrypt_secret(password) if password else ""
        if use_tls is not None:
            row.smtp_use_tls = use_tls
        row.updated_at = datetime.now(timezone.utc)
        self._db.commit()
        self._db.refresh(row)
        return row
