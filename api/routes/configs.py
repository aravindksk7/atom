import json
import os
import tempfile

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ValidationError
import yaml
from sqlalchemy.orm import Session
from api.schemas import (
    ConfigCreate,
    ConfigImportYamlRequest,
    ConfigUpdate,
    ConfigOut,
    ConfigValidationRequest,
    ConfigValidationOut,
    FrameworkErrorOut,
)
from api.dependencies import get_session
from etl_framework.config.loader import ConfigLoader
from etl_framework.config.models import ApiEndpointEntry, EnvironmentConfig, POSTGRES_DB_TYPES, SECRET_FIELDS, resolve_connection
from etl_framework.exceptions import ConfigurationError
from etl_framework.repository.repository import ConfigRepository
from etl_framework.repository.repository import CustomVariableRepository
from api.services.audit_service import AuditService

router = APIRouter(tags=["configs"])

_SENSITIVE_KEYS = SECRET_FIELDS
_MASK = "********"


def _mask_entry(entry: dict) -> dict:
    return {
        k: (_MASK if k in _SENSITIVE_KEYS and v not in (None, "") else v)
        for k, v in entry.items()
    }


def _mask(data: dict) -> dict:
    """Replace sensitive credential values with a fixed mask before returning to callers."""
    result = _mask_entry({
        k: v for k, v in data.items() if k not in ("connections", "api_endpoints")
    })
    if "connections" in data and isinstance(data["connections"], dict):
        result["connections"] = {
            conn_name: _mask_entry(entry)
            for conn_name, entry in data["connections"].items()
        }
    if "api_endpoints" in data and isinstance(data["api_endpoints"], dict):
        result["api_endpoints"] = {
            ep_name: _mask_entry(entry)
            for ep_name, entry in data["api_endpoints"].items()
        }
    return result


def _preserve_masked_secrets(incoming: dict, existing: dict | None) -> dict:
    """Keep stored secret values when the client submits the display mask."""
    if not existing:
        return incoming
    result = dict(incoming)
    for key in _SENSITIVE_KEYS:
        if result.get(key) == _MASK:
            result[key] = existing.get(key, "")

    incoming_connections = result.get("connections")
    existing_connections = existing.get("connections")
    if isinstance(incoming_connections, dict) and isinstance(existing_connections, dict):
        merged_connections = {}
        for conn_name, entry in incoming_connections.items():
            if not isinstance(entry, dict):
                merged_connections[conn_name] = entry
                continue
            merged_entry = dict(entry)
            existing_entry = existing_connections.get(conn_name, {})
            if isinstance(existing_entry, dict):
                for key in _SENSITIVE_KEYS:
                    if merged_entry.get(key) == _MASK:
                        merged_entry[key] = existing_entry.get(key, "")
            merged_connections[conn_name] = merged_entry
        result["connections"] = merged_connections

    incoming_endpoints = result.get("api_endpoints")
    existing_endpoints = existing.get("api_endpoints")
    if isinstance(incoming_endpoints, dict) and isinstance(existing_endpoints, dict):
        merged_endpoints = {}
        for ep_name, entry in incoming_endpoints.items():
            if not isinstance(entry, dict):
                merged_endpoints[ep_name] = entry
                continue
            merged_entry = dict(entry)
            existing_entry = existing_endpoints.get(ep_name, {})
            if isinstance(existing_entry, dict):
                for key in _SENSITIVE_KEYS:
                    if merged_entry.get(key) == _MASK:
                        merged_entry[key] = existing_entry.get(key, "")
            merged_endpoints[ep_name] = merged_entry
        result["api_endpoints"] = merged_endpoints
    return result


def _validate_variable_overrides(db: Session, variables) -> list[FrameworkErrorOut]:
    """Check each entry in a config's `variables` override dict against the
    matching global CustomVariable's type. A key with no matching global
    variable (deleted or never created) is inert, not an error -- see the
    design spec's rename/delete-is-inert decision. A blank value means
    "inherit the global default", also not an error."""
    if not isinstance(variables, dict) or not variables:
        return []
    from api.services.variable_types import validate_variable_value

    var_types = {v.name: v.var_type for v in CustomVariableRepository(db).list()}
    errors: list[FrameworkErrorOut] = []
    for name, value in variables.items():
        var_type = var_types.get(name)
        if var_type is None or value in (None, ""):
            continue
        try:
            validate_variable_value(str(value), var_type)
        except ValueError as exc:
            errors.append(FrameworkErrorOut(
                error_type="validation_error", message=str(exc),
                field_name=f"variables.{name}", details={},
            ))
    return errors


def _validate_byte_limit(config_data: dict) -> list[FrameworkErrorOut]:
    """Only this field: a config may be saved without the database settings
    that full validation requires."""
    if "gcp_max_bytes_billed" not in config_data:
        return []
    try:
        EnvironmentConfig(db_host="", db_password="", gcp_max_bytes_billed=config_data["gcp_max_bytes_billed"])
    except ValidationError as exc:
        return [
            FrameworkErrorOut(
                error_type="validation_error", message=f"Max bytes billed: {err['msg']}",
                field_name="gcp_max_bytes_billed", details={},
            )
            for err in exc.errors()
        ]
    return []


@router.get("", response_model=list[ConfigOut])
def list_configs(db: Session = Depends(get_session)):
    repo = ConfigRepository(db)
    cfgs = repo.list()
    default_keys = EnvironmentConfig(name="template", db_host="localhost", db_password="").model_dump(exclude={"name"})
    return [
        ConfigOut(id=c.id, name=c.name, env_name=c.env_name,
                  config_data=_mask({**default_keys, **(c.config_json or {})}),
                  created_at=c.created_at, updated_at=c.updated_at)
        for c in cfgs
    ]


@router.post("", response_model=ConfigOut, status_code=201)
def create_config(body: ConfigCreate, request: Request, db: Session = Depends(get_session)):
    errors = [*_validate_variable_overrides(db, body.config_data.get("variables")), *_validate_byte_limit(body.config_data)]
    if errors:
        raise HTTPException(status_code=422, detail=[e.model_dump() for e in errors])
    repo = ConfigRepository(db)
    cfg = repo.create(name=body.name, env_name=body.env_name, config_data=body.config_data)
    AuditService(db).log(
        request, "config.created", "config", cfg.id,
        {"name": cfg.name, "env_name": cfg.env_name},
    )
    return ConfigOut(id=cfg.id, name=cfg.name, env_name=cfg.env_name,
                     config_data=_mask(cfg.config_json or {}),
                     created_at=cfg.created_at, updated_at=cfg.updated_at)


@router.post("/validate", response_model=ConfigValidationOut)
def validate_config(body: ConfigValidationRequest):
    try:
        env_config = EnvironmentConfig.model_validate(
            {"name": body.env_name, **{k: v for k, v in body.config_data.items() if k != "connections"}}
        )
    except ValidationError as exc:
        errors = [
            FrameworkErrorOut(
                error_type="validation_error",
                message=err["msg"],
                field_name=".".join(str(part) for part in err["loc"]),
                details={"input": err.get("input")},
            )
            for err in exc.errors()
        ]
        return ConfigValidationOut(ok=False, env_name=body.env_name, errors=errors)

    connection_errors: list[FrameworkErrorOut] = []
    for conn_name in (body.config_data.get("connections") or {}):
        try:
            resolve_connection(body.config_data, conn_name, env_name=body.env_name)
        except Exception as exc:
            connection_errors.append(FrameworkErrorOut(
                error_type="validation_error",
                message=str(exc),
                field_name=f"connections.{conn_name}",
                details={},
            ))

    for ep_name, ep_data in (body.config_data.get("api_endpoints") or {}).items():
        if not isinstance(ep_data, dict):
            connection_errors.append(FrameworkErrorOut(
                error_type="validation_error",
                message=f"api_endpoints.{ep_name} must be a mapping of fields, got {type(ep_data).__name__}",
                field_name=f"api_endpoints.{ep_name}",
                details={},
            ))
            continue
        try:
            ApiEndpointEntry.model_validate({"name": ep_name, **ep_data})
        except ValidationError as exc:
            for err in exc.errors():
                connection_errors.append(FrameworkErrorOut(
                    error_type="validation_error",
                    message=err["msg"],
                    field_name=f"api_endpoints.{ep_name}." + ".".join(str(p) for p in err["loc"]),
                    details={"input": err.get("input")},
                ))

    if connection_errors:
        return ConfigValidationOut(ok=False, env_name=body.env_name, errors=connection_errors)

    return ConfigValidationOut(
        ok=True,
        env_name=body.env_name,
        config_data=_mask(env_config.model_dump(exclude={"name"})),
    )


@router.post("/import-yaml", response_model=list[ConfigOut], status_code=201)
def import_yaml_config(body: ConfigImportYamlRequest, request: Request, db: Session = Depends(get_session)):
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", suffix=".yaml", delete=False, encoding="utf-8"
        ) as tmp:
            temp_path = tmp.name
            tmp.write(body.yaml_content)
        envs = ConfigLoader().load(temp_path)
    except ConfigurationError as exc:
        raise HTTPException(
            status_code=400,
            detail={
                "error_type": type(exc).__name__,
                "message": str(exc),
                "field_name": getattr(exc, "field_name", None),
            },
        ) from exc
    except yaml.YAMLError as exc:
        raise HTTPException(
            status_code=400,
            detail={
                "error_type": type(exc).__name__,
                "message": str(exc),
                "field_name": None,
            },
        ) from exc
    finally:
        if temp_path and os.path.exists(temp_path):
            os.unlink(temp_path)

    repo = ConfigRepository(db)
    imported = []
    for env_name, env_config in envs.items():
        config_data = env_config.model_dump(exclude={"name"})
        existing = repo.get_by_name(env_name)
        if existing is None:
            cfg = repo.create(name=env_name, env_name=env_name, config_data=config_data)
        else:
            cfg = repo.update(existing.id, env_name=env_name, config_data=config_data)
        imported.append(
            ConfigOut(
                id=cfg.id,
                name=cfg.name,
                env_name=cfg.env_name,
                config_data=_mask(cfg.config_json or {}),
                created_at=cfg.created_at,
                updated_at=cfg.updated_at,
            )
        )
        AuditService(db).log(
            request,
            "config.imported" if existing is None else "config.updated",
            "config",
            cfg.id,
            {"name": cfg.name, "env_name": cfg.env_name, "source": "yaml"},
        )
    return imported


@router.get("/{config_id}", response_model=ConfigOut)
def get_config(config_id: int, db: Session = Depends(get_session)):
    repo = ConfigRepository(db)
    cfg = repo.get(config_id)
    if cfg is None:
        raise HTTPException(status_code=404, detail="Config not found")
    default_keys = EnvironmentConfig(name="template", db_host="localhost", db_password="").model_dump(exclude={"name"})
    full_data = {**default_keys, **(cfg.config_json or {})}
    return ConfigOut(id=cfg.id, name=cfg.name, env_name=cfg.env_name,
                     config_data=_mask(full_data),
                     created_at=cfg.created_at, updated_at=cfg.updated_at)


@router.put("/{config_id}", response_model=ConfigOut)
def update_config(config_id: int, body: ConfigUpdate, request: Request, db: Session = Depends(get_session)):
    if body.config_data is not None:
        errors = [*_validate_variable_overrides(db, body.config_data.get("variables")), *_validate_byte_limit(body.config_data)]
        if errors:
            raise HTTPException(status_code=422, detail=[e.model_dump() for e in errors])
    repo = ConfigRepository(db)
    before = repo.get(config_id)
    before_data = None
    if before is not None:
        before_data = {
            "name": before.name,
            "env_name": before.env_name,
            "config_data": _mask(before.config_json or {}),
        }
    kwargs = {}
    if body.config_data is not None:
        kwargs["config_data"] = _preserve_masked_secrets(
            body.config_data,
            before.config_json if before is not None else None,
        )
    if body.name is not None:
        kwargs["name"] = body.name
    if body.env_name is not None:
        kwargs["env_name"] = body.env_name
    cfg = repo.update(config_id, **kwargs)
    if cfg is None:
        raise HTTPException(status_code=404, detail="Config not found")
    AuditService(db).log(
        request,
        "config.updated",
        "config",
        cfg.id,
        {
            "before": before_data,
            "after": {"name": cfg.name, "env_name": cfg.env_name, "config_data": _mask(cfg.config_json or {})},
        },
    )
    return ConfigOut(id=cfg.id, name=cfg.name, env_name=cfg.env_name,
                     config_data=_mask(cfg.config_json or {}),
                     created_at=cfg.created_at, updated_at=cfg.updated_at)


@router.delete("/{config_id}", status_code=204)
def delete_config(config_id: int, request: Request, db: Session = Depends(get_session)):
    repo = ConfigRepository(db)
    cfg = repo.get(config_id)
    if not repo.delete(config_id):
        raise HTTPException(status_code=404, detail="Config not found")
    AuditService(db).log(
        request,
        "config.deleted",
        "config",
        config_id,
        {"name": cfg.name if cfg else None, "env_name": cfg.env_name if cfg else None},
    )


def _build_env(cfg, connection_name: str | None = None) -> EnvironmentConfig:
    return resolve_connection(
        cfg.config_json or {},
        connection_name,
        env_name=cfg.env_name or cfg.name,
    )


@router.get("/{config_id}/schema")
def get_db_schema(config_id: int, connection_name: str | None = None, db: Session = Depends(get_session)):
    """Return all tables and columns visible to this config's database credentials."""
    repo = ConfigRepository(db)
    cfg = repo.get(config_id)
    if cfg is None:
        raise HTTPException(status_code=404, detail="Config not found")
    try:
        env = _build_env(cfg, connection_name)
        db_type = getattr(env, "db_type", "mssql")
        from etl_framework.db.engine import DBEngine
        engine = DBEngine(env)

        if db_type == "oracle":
            query = (
                "SELECT OWNER AS TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME, DATA_TYPE "
                "FROM ALL_TAB_COLUMNS "
                "ORDER BY OWNER, TABLE_NAME, COLUMN_ID"
            )
        elif db_type == "netezza":
            query = (
                "SELECT SCHEMA AS TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME, DATA_TYPE "
                "FROM INFORMATION_SCHEMA.COLUMNS "
                "ORDER BY SCHEMA, TABLE_NAME, ORDINAL_POSITION"
            )
        elif db_type in POSTGRES_DB_TYPES:
            query = (
                "SELECT table_schema, table_name, column_name, data_type "
                "FROM information_schema.columns "
                "WHERE table_schema NOT IN ('pg_catalog', 'information_schema') "
                "ORDER BY table_schema, table_name, ordinal_position"
            )
        else:
            query = (
                "SELECT TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME, DATA_TYPE "
                "FROM INFORMATION_SCHEMA.COLUMNS "
                "ORDER BY TABLE_SCHEMA, TABLE_NAME, ORDINAL_POSITION"
            )

        try:
            df = engine.execute_query(query)
        except Exception:
            if db_type == "netezza":
                df = engine.execute_query(
                    "SELECT SCHEMA AS TABLE_SCHEMA, TABLENAME AS TABLE_NAME, "
                    "ATTNAME AS COLUMN_NAME, FORMAT_TYPE AS DATA_TYPE "
                    "FROM _V_SYS_COLUMNS "
                    "ORDER BY SCHEMA, TABLENAME, ATTNUM"
                )
            else:
                raise

        engine.dispose()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"DB connection failed: {exc}")

    col_map = {str(c).upper(): c for c in df.columns}
    schema_col = col_map.get("TABLE_SCHEMA", df.columns[0] if len(df.columns) > 0 else "TABLE_SCHEMA")
    table_col = col_map.get("TABLE_NAME", df.columns[1] if len(df.columns) > 1 else "TABLE_NAME")
    column_col = col_map.get("COLUMN_NAME", df.columns[2] if len(df.columns) > 2 else "COLUMN_NAME")
    type_col = col_map.get("DATA_TYPE", df.columns[3] if len(df.columns) > 3 else "DATA_TYPE")

    tables: dict[tuple, list] = {}
    for _, row in df.iterrows():
        s_val = str(row[schema_col]) if row[schema_col] is not None else ""
        t_val = str(row[table_col]) if row[table_col] is not None else ""
        c_val = str(row[column_col]) if row[column_col] is not None else ""
        ty_val = str(row[type_col]) if row[type_col] is not None else ""
        key = (s_val, t_val)
        if key not in tables:
            tables[key] = []
        tables[key].append({"name": c_val, "type": ty_val})

    return [{"schema": k[0], "table": k[1], "columns": cols} for k, cols in tables.items()]


class _PreviewRequest(BaseModel):
    query: str
    limit: int = 50
    connection_name: str | None = None


@router.post("/{config_id}/preview-query")
def preview_query(config_id: int, body: _PreviewRequest, db: Session = Depends(get_session)):
    """Execute a SQL query against this config's database and return the first N rows."""
    repo = ConfigRepository(db)
    cfg = repo.get(config_id)
    if cfg is None:
        raise HTTPException(status_code=404, detail="Config not found")

    limit = max(1, min(200, body.limit))
    try:
        env = _build_env(cfg, body.connection_name)
        db_type = getattr(env, "db_type", "mssql")
        if db_type == "oracle":
            safe_sql = f"SELECT * FROM ({body.query}) FETCH FIRST {limit} ROWS ONLY"
        elif db_type == "netezza" or db_type in POSTGRES_DB_TYPES:
            safe_sql = f"SELECT * FROM ({body.query}) AS _preview LIMIT {limit}"
        else:
            safe_sql = f"SELECT TOP {limit} * FROM ({body.query}) AS _preview"

        from etl_framework.db.engine import DBEngine
        engine = DBEngine(env)
        df = engine.execute_query(safe_sql)
        engine.dispose()
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Query failed: {exc}")

    rows = json.loads(df.to_json(orient="values", date_format="iso"))
    return {"columns": list(df.columns), "rows": rows}
