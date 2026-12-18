from __future__ import annotations
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
import os

from etl_framework.repository.database import init_db
from etl_framework.utils.logging import configure_logging
from etl_framework.utils.tracing import configure_tracing
from api.routes import configs, runs, jobs, health as health_routes, adapters, compare as compare_routes
from api.routes import variables as variables_routes
from api.routes import pass_rules as pass_rules_routes
from api.routes import aws_s3 as aws_s3_routes
from api.routes import gcp_storage as gcp_storage_routes
from api.routes import gcp_bigquery as gcp_bigquery_routes
from api.routes import aws_glue as aws_glue_routes
from api.routes import aws_athena as aws_athena_routes
from api.routes import aws_airflow as aws_airflow_routes
from api.routes import selections as selections_routes
from api.routes import sequences as sequences_routes
from api.routes import auth as auth_routes
from api.routes import audit as audit_routes
from api.routes import tokens, notifications, schedules, lineage as lineage_routes
from api.routes import settings as settings_routes
from api.routes import profiles as profiles_routes, schema_snapshots as schema_snapshot_routes
from api.routes import contracts as contracts_routes
from api.routes import logs as logs_routes
from api.routes import coverage as coverage_routes
from api.routes import gates as gates_routes
from api.routes import expectations as expectations_routes
from api.routes import scheduler_reports as scheduler_reports_routes
from api.routes import run_batches as run_batches_routes
from api.routes import file_servers as file_servers_routes
from api.routes import bundle as bundle_routes
from api.routes import ci_kit as ci_kit_routes
from api.middleware.auth import BearerTokenMiddleware

app = FastAPI(
    title="ETL Framework API",
    description="Manage, configure, run, and monitor ETL reconciliation tests",
    version="2.0.0",
)

# CORS must be registered BEFORE auth middleware: Starlette applies middleware LIFO,
# so CORSMiddleware runs outermost and handles OPTIONS preflights before BearerTokenMiddleware sees them.
_cors_origins = [
    o.strip()
    for o in os.getenv("CORS_ORIGINS", "http://localhost:5173,http://localhost:8000").split(",")
    if o.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Accept", "X-Requested-With", "X-SAP-LogonToken"],
    expose_headers=["X-Total-Count", "X-Stored-Complete", "X-Saved-Path", "X-Save-Error"],
)
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.add_middleware(BearerTokenMiddleware)

app.include_router(configs.router, prefix="/api/configs")
app.include_router(variables_routes.router, prefix="/api/variables")
app.include_router(pass_rules_routes.router, prefix="/api/pass-rules")
app.include_router(runs.router, prefix="/api/runs")
app.include_router(jobs.router, prefix="/api/jobs")
app.include_router(health_routes.router, prefix="/api/health")
app.include_router(adapters.router, prefix="/api/adapters")
app.include_router(aws_s3_routes.router, prefix="/api/aws/s3")
app.include_router(gcp_storage_routes.router, prefix="/api/gcp/storage")
app.include_router(gcp_bigquery_routes.router, prefix="/api/gcp/bigquery")
app.include_router(aws_glue_routes.router, prefix="/api/aws/glue")
app.include_router(aws_athena_routes.router, prefix="/api/aws/athena")
app.include_router(aws_airflow_routes.router, prefix="/api/aws/airflow")
app.include_router(compare_routes.router, prefix="/api/compare")
app.include_router(auth_routes.router)
app.include_router(audit_routes.router, prefix="/api/audit")
app.include_router(tokens.router, prefix="/api/tokens")
app.include_router(notifications.router, prefix="/api/notifications")
app.include_router(schedules.router, prefix="/api/schedules")
app.include_router(settings_routes.router, prefix="/api/settings")
app.include_router(lineage_routes.router)
app.include_router(profiles_routes.router, prefix="/api")
app.include_router(schema_snapshot_routes.router, prefix="/api")
app.include_router(contracts_routes.router, prefix="/api/contracts")
app.include_router(logs_routes.router, prefix="/api/logs")
app.include_router(selections_routes.router, prefix="/api/selections")
app.include_router(sequences_routes.router, prefix="/api/sequences")
app.include_router(coverage_routes.router, prefix="/api/coverage")
app.include_router(gates_routes.router, prefix="/api/gates")
app.include_router(expectations_routes.router)
app.include_router(scheduler_reports_routes.router, prefix="/api/scheduler-reports")
app.include_router(run_batches_routes.router, prefix="/api/run-batches")
app.include_router(file_servers_routes.router, prefix="/api/file-servers")
app.include_router(bundle_routes.router, prefix="/api/bundle")
app.include_router(ci_kit_routes.router, prefix="/api/ci")


@app.get("/api/health")
def health():
    return {"status": "ok", "version": "2.0.0"}


@app.on_event("startup")
def on_startup():
    configure_logging()
    configure_tracing(enabled=False)
    init_db()
    from etl_framework.repository.database import SessionLocal
    from etl_framework.repository.repository import SettingsRepository
    from api.services.upload_store import cleanup_expired_uploads
    db = SessionLocal()
    try:
        cleanup_expired_uploads(SettingsRepository(db).get_upload_retention_days())
    finally:
        db.close()
    from api.services import scheduler as _sched
    _sched.start()


@app.on_event("shutdown")
def on_shutdown():
    from api.services import scheduler as _sched
    _sched.stop()


class _RevalidatedStaticFiles(StaticFiles):
    """Frontend files whose browser copy is checked on every load.

    The page loads its scripts by unversioned URLs, so without this a browser may
    keep running an old copy after an upgrade until its own cache guess expires.
    "no-cache" still lets it reuse the copy when the ETag matches (a 304).
    """

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


# Serve frontend static files if the folder exists
_frontend_dir = os.path.join(os.path.dirname(__file__), "..", "frontend")
if os.path.isdir(_frontend_dir):
    app.mount("/", _RevalidatedStaticFiles(directory=_frontend_dir, html=True), name="static")
