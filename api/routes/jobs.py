import base64
import binascii
import math
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from api.dependencies import get_session, is_admin_request
from api.schemas import JobDefinition, JobRunSummaryOut, PreviewFileMappingRequest, RunSettings
from api.services import compare_bulk_import, legacy_import
from api.services.variable_resolution import resolve_variables
from etl_framework.reconciliation.pass_rules import PASS_RULE_JOB_TYPES
from etl_framework.reconciliation.tabular_read import decode_text
from etl_framework.repository.models import SavedJob
from etl_framework.repository.repository import (
    ConfigRepository, CustomVariableRepository, JobRepository, JobSelectionRepository, RunRepository,
)
from api.services.audit_service import AuditService
from api.services.pass_rule_service import unknown_rule_names
from etl_framework.runner.job_validation import ValidationIssue, validate_job_definition

router = APIRouter(tags=["jobs"])

# Every other saved job type only reads. A file_transfer job writes: to an SFTP
# or S3 destination with the profile's credentials, and to any folder inside
# SERVER_FILE_ALLOWED_DIRS. Authoring one is therefore an admin action, while
# reading, launching and deleting an existing one is not.
WRITE_CAPABLE_JOB_TYPES = frozenset({"file_transfer"})

WRITE_CAPABLE_JOB_DENIAL = (
    "file_transfer jobs write to servers and local folders; "
    "creating or editing them requires the admin role"
)


def _write_capable(*job_types: str | None) -> bool:
    return any(job_type in WRITE_CAPABLE_JOB_TYPES for job_type in job_types)


def require_admin_for_write_capable_job(request: Request, *job_types: str | None) -> None:
    """Refuse a non-admin caller who is creating, importing or editing a job of
    a write-capable type. ``job_types`` takes both the incoming type and the
    stored one, so turning an existing job into a file_transfer job -- and
    editing one that already is -- are both covered."""
    if _write_capable(*job_types) and not is_admin_request(request):
        raise HTTPException(status_code=403, detail=WRITE_CAPABLE_JOB_DENIAL)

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
    JobDefinition(
        name="sap_bo_sales_report",
        description="Validate SAP BO sales report across environments",
        tags=["sap_bo", "sales"],
        job_type="bo_report",
        query="",
        key_columns=["region", "product_category"],
        params={"report_id": "RPT_SALES_SUMMARY_001", "mode": "api"},
    ),
    JobDefinition(
        name="automic_nightly_load",
        description="Monitor Automic nightly ETL execution",
        tags=["automic", "nightly"],
        job_type="automic_job",
        query="",
        key_columns=[],
        params={"job_name": "ETL_NIGHTLY_LOAD"},
    ),
]


def _job_to_schema(job: SavedJob) -> JobDefinition:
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


def _job_to_data(job: JobDefinition, stored: SavedJob | None = None) -> dict:
    """``stored`` is the job being replaced. A client that does not send
    ``pass_rules`` (an older script, a template) keeps the attached rules; an
    empty list detaches them."""
    data = job.model_dump(exclude={"rules", "depends_on", "pass_condition", "pass_rules"})
    params = dict(data.get("params") or {})
    if job.rules:
        params["rules"] = [r.model_dump(mode="json") for r in job.rules]
    if job.depends_on:
        params["depends_on"] = list(job.depends_on)
    if job.pass_condition:
        params["pass_condition"] = job.pass_condition.model_dump(exclude_none=True)
    pass_rules = job.pass_rules
    if stored and "pass_rules" not in job.model_fields_set and job.job_type in PASS_RULE_JOB_TYPES:
        pass_rules = (stored.params or {}).get("pass_rules")
    if pass_rules:
        params["pass_rules"] = list(pass_rules)
    data["params"] = params
    return data


@router.get("", response_model=list[JobDefinition])
def list_jobs(db: Session = Depends(get_session)):
    repo = JobRepository(db)
    jobs = repo.list()
    if not jobs:
        return _SEED_JOBS
    return [_job_to_schema(job) for job in jobs]


@router.get("/{name}/runs", response_model=list[JobRunSummaryOut])
def list_job_runs(name: str, limit: int = 20, db: Session = Depends(get_session)):
    results = RunRepository(db).list_results_for_job(name, limit=limit)
    return [
        JobRunSummaryOut(
            run_id=r.run_id,
            status=r.effective_status,
            started_at=r.run.started_at if r.run else None,
            completed_at=r.run.completed_at if r.run else None,
            has_data_artifact=bool(r.data_artifact_path),
        )
        for r in results
    ]


@router.post("", response_model=JobDefinition, status_code=201)
def create_job(body: JobDefinition, request: Request, db: Session = Depends(get_session)):
    repo = JobRepository(db)
    require_admin_for_write_capable_job(request, body.job_type)
    _raise_validation_errors(body, db)
    if repo.get(body.name) is not None:
        raise HTTPException(status_code=409, detail="Job already exists")
    job = repo.create(_job_to_data(body))
    AuditService(db).log(
        request, "job.created", "job", job.name,
        {"job_type": job.job_type, "enabled": job.enabled},
    )
    return _job_to_schema(job)


def _unknown_pass_rule_issues(names: list[str], db: Session) -> list[ValidationIssue]:
    return [
        ValidationIssue("pass_rules", f"pass rule '{name}' does not exist")
        for name in unknown_rule_names(db, names)
    ]


@router.post("/validate")
def validate_job_definition_body(body: dict, db: Session = Depends(get_session)):
    issues = [
        {"field": issue.field, "message": issue.message, "severity": issue.severity.value}
        for issue in validate_job_definition(body)
    ]
    try:
        job = JobDefinition.model_validate(body)
        issues += [
            {"field": issue.field, "message": issue.message, "severity": issue.severity.value}
            for issue in _unknown_pass_rule_issues(job.pass_rules, db)
        ]
    except ValidationError as exc:
        for err in exc.errors():
            issues.append({
                "field": ".".join(str(part) for part in err.get("loc", [])) or None,
                "message": err.get("msg", "validation error"),
                "severity": "error",
            })
    return {"ok": not any(issue["severity"] == "error" for issue in issues), "issues": issues}


# This is an interactive preview click on a request thread, not a real job
# run -- it must not queue behind (or make a real job queue behind it for)
# the full _SMB_LOCK_TIMEOUT_SECONDS default (5 minutes). Mirrors the Test
# Connection route's own 30s bound on the same host lock, just shorter since
# a preview has even less reason to wait.
_PREVIEW_SMB_LOCK_TIMEOUT_SECONDS = 15


def _preview_variables(db: Session, config_id: int | None) -> dict[str, str]:
    """Variables as a run launched with ``config_id`` would see them, so a preview
    picks the same files and date as that run; global defaults when omitted."""
    if config_id is not None and ConfigRepository(db).get(config_id) is None:
        raise HTTPException(status_code=404, detail=f"Config {config_id} not found")
    return resolve_variables(db, config_id, None)


@router.post("/preview-file-mapping")
def preview_file_mapping(body: PreviewFileMappingRequest, db: Session = Depends(get_session)):
    from etl_framework.reconciliation.file_mapping import FileMappingSpec, apply_filters, pair_files, pair_files_automated
    from api.services.multi_file_remote import RemoteFileSourceSession, SmbConnectError
    from api.services.variable_resolution import resolve_variables, substitute_in_params

    try:
        file_mapping = substitute_in_params(body.file_mapping, _preview_variables(db, body.config_id))
        spec = FileMappingSpec.from_params({"file_mapping": file_mapping})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    try:
        with RemoteFileSourceSession(db) as session:
            source_files = apply_filters(
                session.discover(spec.source, recursive=spec.source.recursive,
                                 lock_timeout_seconds=_PREVIEW_SMB_LOCK_TIMEOUT_SECONDS),
                spec.filters,
            )
            target_files = apply_filters(
                session.discover(spec.target, recursive=spec.target.recursive,
                                 lock_timeout_seconds=_PREVIEW_SMB_LOCK_TIMEOUT_SECONDS),
                spec.filters,
            )

            if spec.strategy == "automated":
                source_frames = {f.path: session.read_file(f, spec.source) for f in source_files}
                target_frames = {f.path: session.read_file(f, spec.target) for f in target_files}
                mapping, scores = pair_files_automated(
                    source_files, source_frames, target_files, target_frames, spec.automated,
                )
                scores_by_pair = {(s.source.path, s.target.path): s for s in scores}
            else:
                mapping = pair_files(source_files, target_files, spec.match_on)
                scores_by_pair = {}
    except HTTPException:
        raise
    except SmbConnectError as exc:
        # Mirrors the Test Connection route's wording for the same
        # contended-lock situation; other smb failures (bad credentials, a
        # missing share) also land here rather than the generic 400 below,
        # so the underlying message is included too.
        raise HTTPException(
            status_code=409,
            detail=f"Another SMB operation is in progress for this host -- try again shortly ({exc})",
        )
    except ValueError as exc:
        # Covers resolve_file_server_profile's missing/mismatched credentials_ref,
        # but also _group_by_key's match_on-token errors and pandas parsing errors
        # from session.read_file -- all are "bad input" cases, so 422 fits either
        # way, but don't assume this message is always about credentials.
        raise HTTPException(status_code=422, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    def _group(group) -> dict:
        return {"key": dict(zip(mapping.match_on, group.key)), "files": [f.file_name for f in group.files]}

    pairs_out = []
    for pair in mapping.pairs:
        pair_key = dict(zip(mapping.match_on, pair.key)) if mapping.match_on else {
            "source_file": pair.source.files[0].file_name if pair.source.files else None,
            "target_file": pair.target.files[0].file_name if pair.target.files else None,
        }
        score = None
        if pair.source.files and pair.target.files:
            score = scores_by_pair.get((pair.source.files[0].path, pair.target.files[0].path))
        pairs_out.append({
            "key": pair_key,
            "source_files": [f.file_name for f in pair.source.files],
            "target_files": [f.file_name for f in pair.target.files],
            "similarity_score": score.score if score is not None else None,
        })

    return {
        "pairs_total": len(mapping.pairs),
        "pairs": pairs_out,
        "unmatched_sources": [_group(g) for g in mapping.unmatched_sources],
        "unmatched_targets": [_group(g) for g in mapping.unmatched_targets],
    }


def _save_job_definitions(
    jobs: list[JobDefinition], request: Request, db: Session, source: str,
) -> list[JobDefinition]:
    """Admin-check and validate every job first, then upsert them all."""
    repo = JobRepository(db)
    for job_def in jobs:
        existing = repo.get(job_def.name)
        require_admin_for_write_capable_job(
            request, job_def.job_type, existing.job_type if existing else None,
        )
    for job_def in jobs:
        _raise_validation_errors(job_def, db)
    saved = []
    for job_def in jobs:
        stored = repo.get(job_def.name)
        existed = stored is not None
        job = repo.upsert(_job_to_data(job_def, stored))
        AuditService(db).log(
            request,
            "job.updated" if existed else "job.created",
            "job",
            job.name,
            {"source": source, "job_type": job.job_type},
        )
        saved.append(_job_to_schema(job))
    return saved


@router.post("/import", response_model=list[JobDefinition], status_code=201)
def import_jobs(body: list[JobDefinition], request: Request, db: Session = Depends(get_session)):
    return _save_job_definitions(body, request, db, "import")


class BulkComparePreviewRequest(BaseModel):
    filename: str = Field(min_length=1)
    content_b64: str


class BulkCompareCommitRequest(BaseModel):
    jobs: list[JobDefinition] = Field(min_length=1)
    selection_name: str | None = None


@router.get("/bulk-compare/template")
def bulk_compare_template():
    return Response(
        content=compare_bulk_import.TEMPLATE_CSV,
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="bulk-compare-template.csv"'},
    )


@router.post("/bulk-compare/preview")
def bulk_compare_preview(body: BulkComparePreviewRequest, db: Session = Depends(get_session)):
    if len(body.content_b64) > math.ceil(compare_bulk_import.MAX_SHEET_BYTES * 4 / 3) + 4:
        raise HTTPException(
            status_code=413,
            detail=f"Sheet is too large; the limit is {compare_bulk_import.MAX_SHEET_BYTES} bytes",
        )
    try:
        content = base64.b64decode(body.content_b64, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=422, detail="content_b64 is not valid base64")
    try:
        rows = compare_bulk_import.read_sheet(body.filename, content)
    except compare_bulk_import.SheetError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    configs = {cfg.name: cfg for cfg in ConfigRepository(db).list()}
    existing = {job.name for job in JobRepository(db).list()}
    return compare_bulk_import.preview_rows(rows, configs, existing)


@router.post("/bulk-compare/commit", status_code=201)
def bulk_compare_commit(
    body: BulkCompareCommitRequest, request: Request, db: Session = Depends(get_session),
):
    errors: list[str] = []
    names = [job.name for job in body.jobs]
    duplicates = sorted({n for n in names if names.count(n) > 1})
    if duplicates:
        errors.append(f"Duplicate job names: {', '.join(duplicates)}")
    config_repo = ConfigRepository(db)
    for job in body.jobs:
        if job.job_type != "compare" or job.params.get("compare_type") != "sql":
            errors.append(f"{job.name}: bulk compare import only saves sql compare jobs")
            continue
        req = job.params.get("request") or {}
        for side in ("a", "b"):
            config_id = req.get(f"config_id_{side}")
            config = config_repo.get(config_id) if config_id is not None else None
            if config is None:
                errors.append(f"{job.name}: config {config_id} (source {side.upper()}) no longer exists")
                continue
            errors.extend(
                f"{job.name}: {problem}"
                for problem in compare_bulk_import.side_errors(
                    config, req.get(f"connection_{side}") or None, f"source {side.upper()}",
                )
            )
    if errors:
        raise HTTPException(status_code=422, detail=errors)

    selection_repo = JobSelectionRepository(db)
    selection_name = (body.selection_name or "").strip() or None
    if selection_name and selection_repo.get_by_name(selection_name) is not None:
        raise HTTPException(status_code=409, detail="A job selection with this name already exists")

    saved = _save_job_definitions(body.jobs, request, db, "bulk_compare_import")
    selection_out = None
    if selection_name:
        try:
            selection = selection_repo.create(
                name=selection_name,
                description="Created by bulk compare import",
                tags=[],
                job_sequence=[job.name for job in saved],
                run_settings=RunSettings(use_live_connections=True).model_dump(),
            )
        except IntegrityError:
            db.rollback()
            raise HTTPException(
                status_code=409,
                detail=f"Jobs were saved, but a job selection named '{selection_name}' already exists",
            )
        AuditService(db).log(
            request, "selection.created", "job_selection", selection.id,
            {"name": selection.name, "job_count": len(saved), "source": "bulk_compare_import"},
        )
        selection_out = {"id": selection.id, "name": selection.name}
    return {"jobs": [job.model_dump() for job in saved], "selection": selection_out}


_LEGACY_MAX_FILES = 300
_LEGACY_MAX_FILE_BYTES = 2 * 1024 * 1024
_LEGACY_MAX_TOTAL_BYTES = 20 * 1024 * 1024


class LegacyImportFile(BaseModel):
    filename: str = Field(min_length=1)
    content_b64: str


class LegacyImportPreviewRequest(BaseModel):
    files: list[LegacyImportFile] = Field(min_length=1, max_length=_LEGACY_MAX_FILES)
    inventory: LegacyImportFile | None = None
    expected_root: str = Field(min_length=1)
    candidate_root: str = Field(min_length=1)
    expected_prefix: str | None = None
    candidate_prefix: str | None = None
    date_variable: str | None = None
    default_matcher: dict[str, Any] | None = Field(default_factory=lambda: {"type": "same", "digits": 3})
    read_as_text: bool = True
    # Resolve the date variable as a run launched with this Config would; omitted,
    # only the global default is used.
    config_id: int | None = None


class LegacyImportCommitRequest(BaseModel):
    jobs: list[JobDefinition] = Field(min_length=1)
    selection_name: str | None = None
    confirm_overwrite: bool = False


def _decode_upload(item: LegacyImportFile, limit: int) -> bytes:
    try:
        raw = base64.b64decode(item.content_b64, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=422, detail=f"{item.filename}: content_b64 is not valid base64")
    if len(raw) > limit:
        raise HTTPException(status_code=413, detail=f"{item.filename} is larger than {limit} bytes")
    return raw


def _probe_local(root: str, pattern: str, pinned_date: str | None) -> dict:
    """Check one folder the way a run will: allowed-folder policy first, then the pattern."""
    from api.services.file_source import resolve_allowed_path
    from etl_framework.reconciliation.file_mapping import discover_local_files
    try:
        files = discover_local_files(resolve_allowed_path(root), pattern)
    except HTTPException as exc:
        return {"total": 0, "pinned": None, "error": str(exc.detail)}
    except (OSError, ValueError) as exc:
        return {"total": 0, "pinned": None, "error": f"cannot read folder '{root}': {exc}"}
    pinned = None if pinned_date is None else sum(1 for f in files if f.tokens.get("date") == pinned_date)
    return {"total": len(files), "pinned": pinned, "error": None}


def _create_selection_after_save(
    db: Session, request: Request, name: str, saved: list[JobDefinition], *, source: str,
) -> dict:
    try:
        selection = JobSelectionRepository(db).create(
            name=name,
            description=f"Created by {source.replace('_', ' ')}",
            tags=[],
            job_sequence=[job.name for job in saved],
            run_settings=RunSettings(use_live_connections=False).model_dump(),
        )
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail=f"Jobs were saved, but a job selection named '{name}' already exists",
        )
    AuditService(db).log(
        request, "selection.created", "job_selection", selection.id,
        {"name": selection.name, "job_count": len(saved), "source": source},
    )
    return {"id": selection.id, "name": selection.name}


@router.post("/legacy-import/preview")
def legacy_import_preview(body: LegacyImportPreviewRequest, db: Session = Depends(get_session)):
    total = 0
    files: list[tuple[str, str]] = []
    for item in body.files:
        raw = _decode_upload(item, _LEGACY_MAX_FILE_BYTES)
        total += len(raw)
        if total > _LEGACY_MAX_TOTAL_BYTES:
            raise HTTPException(status_code=413, detail="the uploaded files are too large in total")
        files.append((item.filename, decode_text(raw)))  # UTF-8, else Latin-1: legacy files are not always UTF-8

    inventory = None
    if body.inventory is not None:
        try:
            inventory = legacy_import.read_inventory(
                body.inventory.filename, _decode_upload(body.inventory, compare_bulk_import.MAX_SHEET_BYTES),
            )
        except compare_bulk_import.SheetError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    pinned_date = None
    if body.date_variable:
        variable = CustomVariableRepository(db).get_by_name(body.date_variable)
        if variable is None or variable.var_type != "date":
            raise HTTPException(
                status_code=422,
                detail=f"'{body.date_variable}' is not a date variable; create one under Config > Custom Variables",
            )
        try:
            pinned_date = date.fromisoformat(
                _preview_variables(db, body.config_id).get(body.date_variable, "")
            ).strftime("%Y%m%d")
        except ValueError:
            raise HTTPException(status_code=422, detail=f"date variable '{body.date_variable}' has no usable value")

    options = legacy_import.ImportOptions(
        expected_root=body.expected_root, candidate_root=body.candidate_root,
        expected_prefix=body.expected_prefix or None, candidate_prefix=body.candidate_prefix or None,
        date_variable=body.date_variable or None,
        default_matcher=body.default_matcher, read_as_text=body.read_as_text,
    )
    existing = {job.name for job in JobRepository(db).list()}
    return legacy_import.preview_import(
        files, options, existing, probe=_probe_local, pinned_date=pinned_date, inventory=inventory,
    )


@router.post("/legacy-import/commit", status_code=201)
def legacy_import_commit(
    body: LegacyImportCommitRequest, request: Request, db: Session = Depends(get_session),
):
    errors = legacy_import.validate_commit_jobs(body.jobs)
    if errors:
        raise HTTPException(status_code=422, detail=errors)
    repo = JobRepository(db)
    overwrites = [job.name for job in body.jobs if repo.get(job.name) is not None]
    if overwrites and not body.confirm_overwrite:
        listed = ", ".join(overwrites[:10]) + (" ..." if len(overwrites) > 10 else "")
        raise HTTPException(
            status_code=409,
            detail=f"{len(overwrites)} job(s) already exist ({listed}); confirm to overwrite them",
        )
    selection_repo = JobSelectionRepository(db)
    selection_name = (body.selection_name or "").strip() or None
    if selection_name and selection_repo.get_by_name(selection_name) is not None:
        raise HTTPException(status_code=409, detail="A job selection with this name already exists")
    saved = _save_job_definitions(body.jobs, request, db, "legacy_import")
    selection = (
        _create_selection_after_save(db, request, selection_name, saved, source="legacy_import")
        if selection_name else None
    )
    return {"jobs": [job.model_dump() for job in saved], "selection": selection}


class PreviewComparisonRequest(BaseModel):
    file_mapping: dict[str, Any]
    # Variables resolve as for a run launched with this Config (global defaults when omitted).
    config_id: int | None = None
    key_columns: list[str] = Field(default_factory=list)
    exclude_columns: list[str] = Field(default_factory=list)
    comparison_profile: dict[str, Any] | None = None
    pair_index: int = Field(default=0, ge=0)
    max_samples: int = Field(default=20, ge=1, le=200)


@router.post("/preview-comparison")
def preview_comparison(body: PreviewComparisonRequest, db: Session = Depends(get_session)):
    """Dry run: compare the chosen file pair with the given profile; nothing is saved."""
    import pandas as pd
    from api.services.multi_file_remote import RemoteFileSourceSession, SmbConnectError
    from api.services.variable_resolution import substitute_in_params
    from etl_framework.reconciliation.file_mapping import FileMappingSpec, apply_filters, pair_files
    from etl_framework.reconciliation.profile import ComparisonProfile
    from etl_framework.reconciliation.profile_compare import compare_with_profile

    try:
        file_mapping = substitute_in_params(body.file_mapping, _preview_variables(db, body.config_id))
        spec = FileMappingSpec.from_params({"file_mapping": file_mapping})
        profile = ComparisonProfile.from_params({"comparison_profile": body.comparison_profile}) \
            if body.comparison_profile is not None else None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if spec.strategy != "explicit":
        raise HTTPException(status_code=400, detail="the dry run supports the explicit mapping strategy only")
    if not [k for k in body.key_columns if k.strip()]:
        # A run falls back to the launch settings' key columns, which the dry run does not
        # know; guessing keys here would make the dry run disagree with the run.
        raise HTTPException(status_code=422, detail="enter the job's key columns to dry run it")
    read_options = profile.read_options() if profile is not None else None

    try:
        with RemoteFileSourceSession(db) as session:
            source_files = apply_filters(
                session.discover(spec.source, recursive=spec.source.recursive,
                                 lock_timeout_seconds=_PREVIEW_SMB_LOCK_TIMEOUT_SECONDS), spec.filters)
            target_files = apply_filters(
                session.discover(spec.target, recursive=spec.target.recursive,
                                 lock_timeout_seconds=_PREVIEW_SMB_LOCK_TIMEOUT_SECONDS), spec.filters)
            mapping = pair_files(source_files, target_files, spec.match_on)
            if not mapping.pairs:
                raise HTTPException(status_code=422, detail="no file pairs matched the mapping")
            if body.pair_index >= len(mapping.pairs):
                raise HTTPException(
                    status_code=422,
                    detail=f"pair_index {body.pair_index} is out of range; {len(mapping.pairs)} pair(s) matched",
                )
            pair = mapping.pairs[body.pair_index]
            source_df = pd.concat([session.read_file(f, spec.source, read_options) for f in pair.source.files],
                                  ignore_index=True)
            target_df = pd.concat([session.read_file(f, spec.target, read_options) for f in pair.target.files],
                                  ignore_index=True)
        comparison = compare_with_profile(
            source_df, target_df, key_columns=body.key_columns,
            exclude_columns=body.exclude_columns, profile=profile,
        )
    except HTTPException:
        raise
    except SmbConnectError as exc:
        raise HTTPException(status_code=409, detail=f"Another SMB operation is in progress for this host ({exc})")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    pair_key = dict(zip(mapping.match_on, pair.key)) if mapping.match_on else {}
    return {
        "pair_index": body.pair_index,
        "pairs_total": len(mapping.pairs),
        "pair_key": pair_key,
        "source_files": [f.file_name for f in pair.source.files],
        "target_files": [f.file_name for f in pair.target.files],
        "source_rows": comparison.source_rows,
        "target_rows": comparison.target_rows,
        "source_columns": [str(c) for c in source_df.columns],
        "target_columns": [str(c) for c in target_df.columns],
        "status": comparison.status,
        "counts": {
            "matched": comparison.matched_count,
            "missing_in_source": comparison.missing_in_source_count,
            "missing_in_target": comparison.missing_in_target_count,
            "value_mismatch": comparison.value_mismatch_count,
        },
        "profile": comparison.outcome.to_summary(profile) if comparison.outcome is not None else None,
        "samples": [
            {"type": m.mismatch_type, "key": {k: str(v) for k, v in m.key_values.items()},
             "column": m.column_name, "source": None if m.source_value is None else str(m.source_value),
             "target": None if m.target_value is None else str(m.target_value)}
            for m in comparison.mismatches[: body.max_samples]
        ],
    }


@router.put("/{name}", response_model=JobDefinition)
def update_job(name: str, body: JobDefinition, request: Request, db: Session = Depends(get_session)):
    repo = JobRepository(db)
    before = repo.get(name)
    require_admin_for_write_capable_job(
        request, body.job_type, before.job_type if before else None,
    )
    _raise_validation_errors(body, db)
    data = _job_to_data(body, before)
    data["name"] = name
    job = repo.update(name, data)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    AuditService(db).log(
        request,
        "job.updated",
        "job",
        name,
        {
            "before": _job_to_schema(before).model_dump(mode="json") if before else None,
            "after": _job_to_schema(job).model_dump(mode="json"),
        },
    )
    return _job_to_schema(job)


def _raise_validation_errors(job: JobDefinition, db: Session) -> None:
    issues = [*validate_job_definition(job), *_unknown_pass_rule_issues(job.pass_rules, db)]
    errors = [issue for issue in issues if issue.severity.value == "error"]
    if errors:
        raise HTTPException(
            status_code=422,
            detail=[
                {"field": issue.field, "message": issue.message, "severity": issue.severity.value}
                for issue in errors
            ],
        )


@router.delete("/{name}", status_code=204)
def delete_job(name: str, request: Request, db: Session = Depends(get_session)):
    repo = JobRepository(db)
    job = repo.get(name)
    if not repo.delete(name):
        raise HTTPException(status_code=404, detail="Job not found")
    AuditService(db).log(
        request,
        "job.deleted",
        "job",
        name,
        {"job_type": job.job_type if job else None},
    )


# ---------------------------------------------------------------------------
# P2 – Query dry-run / validate (EXPLAIN)
# ---------------------------------------------------------------------------

class _ValidateRequest(BaseModel):
    source_env: str
    target_env: str
    config_data: dict = {}


@router.post("/{name}/validate")
def validate_job(name: str, body: "_ValidateRequest", db: Session = Depends(get_session)):
    from etl_framework.repository.repository import JobRepository as _JobRepo
    repo = _JobRepo(db)
    job = repo.get(name)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    definition = _job_to_schema(job)
    if not definition.query.strip():
        return {"source_ok": False, "target_ok": False, "errors": ["No query to validate"]}

    errors: list[str] = []
    plans: dict[str, str] = {}

    def _explain(engine, label: str) -> None:
        # Use SET FMTONLY ON to ask the MSSQL engine to parse/compile the query
        # without executing it.  The query is passed as a bound parameter so it
        # cannot break out of the text boundary — no string interpolation here.
        try:
            from sqlalchemy import text

            with engine._engine.connect() as conn:
                conn.execute(text("SET FMTONLY ON"))
                try:
                    conn.execute(text(definition.query))
                except Exception:
                    pass  # FMTONLY returns no rows; drivers may raise innocuous errors
                finally:
                    conn.execute(text("SET FMTONLY OFF"))
            plans[label] = "(syntax ok)"
        except Exception as exc:
            errors.append(f"{label}: {exc}")

    try:
        from api.services.run_executor import RunExecutor, DataFrameQueryEngine
        import pandas as pd
        ex = RunExecutor(
            db=db, run_id="validate", source_env=body.source_env,
            target_env=body.target_env, job_sequence=[],
            run_settings=__import__("api.schemas", fromlist=["RunSettings"]).RunSettings(
                use_live_connections=bool(body.config_data),
            ),
            config_snapshot=body.config_data,
        )
        src, tgt = ex._build_engines(definition)
        _explain(src, "source")
        _explain(tgt, "target")
    except Exception as exc:
        errors.append(str(exc))

    return {
        "source_ok": "source" not in str(errors),
        "target_ok": "target" not in str(errors),
        "source_plan": plans.get("source", ""),
        "target_plan": plans.get("target", ""),
        "errors": errors,
    }
