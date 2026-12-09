"""One Atom job per job type, each backed by a real (or emulated) system in
docker-compose.gitlab-live.yml, for running every job type through a GitLab
runner pipeline.

Every job here is designed to PASS: the pipeline proves each job type can be
launched from GitLab CI, runs against its system, and gates/reports correctly.
Failure gating is covered separately by run_gitlab_live.py's gate jobs.

SEED_SCRIPT runs inside the Atom container (it has psycopg, boto3, pyarrow and
network access to every service by name) before any job is created.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time

PG = {"db_type": "postgresql", "db_host": "postgres", "db_port": 5432, "db_name": "atom_live",
      "db_user": "atom", "db_password": "Atom_Test_12345", "db_driver": ""}
BUCKET = "gl-live"
GLUE_DB = "gl_raw"


def config_data(env: str) -> dict:
    """One Config per environment; dev and qa point at the same systems."""
    return {
        **PG,
        # SAP BO / SAP DS mocks (self-signed TLS)
        "bo_url": "https://sapbo:8443", "bo_user": "administrator", "bo_password": "Password1",
        "bo_verify_ssl": False,
        "ds_url": "https://sapds:8444", "ds_user": "administrator", "ds_password": "Password1",
        "ds_cms_system": "mock-cms", "ds_verify_ssl": False,
        # Automic mock
        "automic_url": "http://api-mock:8090", "automic_user": "automic", "automic_password": "automic",
        # AWS emulator
        "aws_region": "us-east-1", "aws_access_key_id": "test", "aws_secret_access_key": "test",
        "aws_endpoint_url": "http://floci:4566", "aws_verify_ssl": False,
        # Airflow
        "airflow_url": "http://airflow:8080", "airflow_username": "admin", "airflow_password": "admin",
        # api_reconciliation endpoints
        "api_endpoints": {
            "orders_source": {"base_url": "http://api-mock:8090/data/orders-source.json"},
            "orders_target": {"base_url": "http://api-mock:8090/data/orders-target.json"},
        },
    }


SEED_SCRIPT = r'''
import io, json, os, time, datetime as dt
import psycopg, boto3, pyarrow as pa, pyarrow.parquet as pq

# --- Postgres: two identical tables + a freshness column -----------------
for _ in range(60):
    try:
        conn = psycopg.connect("host=postgres dbname=atom_live user=atom password=Atom_Test_12345", autocommit=True)
        break
    except Exception:
        time.sleep(2)
cur = conn.cursor()
for t in ("gl_orders_src", "gl_orders_tgt"):
    cur.execute(f"DROP TABLE IF EXISTS {t}")
    cur.execute(f"CREATE TABLE {t} (id int primary key, sku text, amount numeric(10,2), loaded_at timestamptz)")
    cur.execute(f"INSERT INTO {t} VALUES (1,'A100',25.50,now()),(2,'B200',50.00,now()),(3,'C300',75.00,now())")

# --- Files the jobs read ----------------------------------------------------
os.makedirs("/gl-work/dbt", exist_ok=True)
os.makedirs("/gl-work/watch", exist_ok=True)
os.makedirs("/gl-work/transfer-out", exist_ok=True)
json.dump({
    "metadata": {"dbt_schema_version": "https://schemas.getdbt.com/dbt/run-results/v5.json",
                 "generated_at": dt.datetime.now(dt.timezone.utc).isoformat()},
    "results": [
        {"unique_id": "model.shop.orders", "status": "success", "execution_time": 1.2,
         "message": "SELECT 3", "failures": None, "adapter_response": {"rows_affected": 3}},
        {"unique_id": "test.shop.not_null_orders_id", "status": "pass", "execution_time": 0.3,
         "message": None, "failures": 0, "adapter_response": {}},
    ],
    "elapsed_time": 1.5, "args": {},
}, open("/gl-work/dbt/run_results.json", "w"))
open("/gl-work/watch/ready_orders.csv", "w").write("id,amount\n1,25.5\n")

# --- floci: S3 objects, Glue catalog, Athena output, Glue job -------------
creds = dict(endpoint_url="http://floci:4566", region_name="us-east-1",
             aws_access_key_id="test", aws_secret_access_key="test")
s3 = boto3.client("s3", **creds)
glue = boto3.client("glue", **creds)
for _ in range(60):
    try:
        s3.list_buckets(); break
    except Exception:
        time.sleep(2)
if BUCKET not in {b["Name"] for b in s3.list_buckets().get("Buckets", [])}:
    s3.create_bucket(Bucket=BUCKET)
csv_body = b"id,sku,amount\n1,A100,25.5\n2,B200,50.0\n3,C300,75.0\n"
s3.put_object(Bucket=BUCKET, Key="raw/orders/order_date=2026-12-01/part-0.csv", Body=csv_body)
s3.put_object(Bucket=BUCKET, Key="raw/orders/order_date=2026-12-02/part-0.csv", Body=csv_body)
# Athena (floci) reads flat objects under a table location, not hive partition dirs.
s3.put_object(Bucket=BUCKET, Key="flat/orders/part-0.csv",
              Body=b"id,sku,amount,order_date\n1,A100,25.5,2026-12-01\n2,B200,50.0,2026-12-01\n3,C300,75.0,2026-12-02\n")
buf = io.BytesIO()
pq.write_table(pa.table({"id": [1, 2, 3], "sku": ["A100", "B200", "C300"], "amount": [25.5, 50.0, 75.0]}), buf)
s3.put_object(Bucket=BUCKET, Key="parquet/orders.parquet", Body=buf.getvalue())
s3.put_object(Bucket=BUCKET, Key="athena-output/.keep", Body=b"")
try:
    glue.get_database(Name=GLUE_DB)
except glue.exceptions.EntityNotFoundException:
    glue.create_database(DatabaseInput={"Name": GLUE_DB})
cols = [{"Name": "id", "Type": "int"}, {"Name": "sku", "Type": "string"}, {"Name": "amount", "Type": "double"}]
for name, location in (("orders", "raw/orders/"), ("orders_copy", "raw/orders/"),
                       ("orders_flat", "flat/orders/")):
    try:
        glue.delete_table(DatabaseName=GLUE_DB, Name=name)
    except glue.exceptions.EntityNotFoundException:
        pass
    glue.create_table(DatabaseName=GLUE_DB, TableInput={
        "Name": name, "TableType": "EXTERNAL_TABLE",
        # floci's Athena returns no rows for partitioned tables, so the flat
        # table Athena queries has none.
        "PartitionKeys": [] if name == "orders_flat" else [{"Name": "order_date", "Type": "string"}],
        "Parameters": {"classification": "csv", "skip.header.line.count": "1"},
        "StorageDescriptor": {
            "Columns": cols, "Location": f"s3://{BUCKET}/{location}",
            "InputFormat": "org.apache.hadoop.mapred.TextInputFormat",
            "OutputFormat": "org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat",
            "SerdeInfo": {"SerializationLibrary": "org.apache.hadoop.hive.serde2.lazy.LazySimpleSerDe",
                          "Parameters": {"field.delim": ",", "skip.header.line.count": "1"}},
        },
    })
try:
    glue.create_job(Name="gl-live-etl", Role="arn:aws:iam::000000000000:role/glue",
                    Command={"Name": "glueetl", "ScriptLocation": f"s3://{BUCKET}/scripts/etl.py"})
except Exception as exc:
    print("glue create_job:", type(exc).__name__, exc)

# --- Airflow: wait for the seeded DAG ---------------------------------------
import requests
for _ in range(90):
    try:
        r = requests.get("http://airflow:8080/api/v1/dags", auth=("admin", "admin"), timeout=3)
        if r.ok and any(d["dag_id"] == "etl_orders_daily" for d in r.json().get("dags", [])):
            break
    except Exception:
        pass
    time.sleep(2)
else:
    print("airflow: etl_orders_daily not visible")
print("seed ok")
'''
SEED_SCRIPT = f"BUCKET = {BUCKET!r}\nGLUE_DB = {GLUE_DB!r}\n" + SEED_SCRIPT

FILES = "/data"


def jobs() -> list[dict]:
    """name, payload, dual (needs target_env), live (needs use_live_connections),
    extra_steps (jobs that must run first in the same selection)."""
    J = []

    def add(name, payload, *, dual=False, live=False, before=()):
        payload = {"name": name, **payload}
        J.append({"name": name, "job_type": payload["job_type"], "payload": payload,
                  "dual": dual, "live": live, "before": list(before)})

    add("gl-recon-files", {"job_type": "reconciliation", "key_columns": ["id"], "params": {
        "source_mode": "files", "source_file_path": f"{FILES}/gate_ok_source.csv",
        "target_file_path": f"{FILES}/gate_ok_target.csv"}}, dual=True)
    add("gl-recon-db", {"job_type": "reconciliation", "key_columns": ["id"],
                        "query": "SELECT id, sku, amount FROM gl_orders_src ORDER BY id"}, dual=True)
    add("gl-recon-multi-file", {"job_type": "reconciliation", "key_columns": ["id"], "params": {
        "source_mode": "multi_file", "file_mapping": {
            "strategy": "explicit", "match_on": ["region"],
            "source": {"kind": "local", "root": f"{FILES}/multi_source", "pattern": "sales_{region}.csv"},
            "target": {"kind": "local", "root": f"{FILES}/multi_source", "pattern": "sales_{region}.csv"},
        }}}, dual=True)
    add("gl-health-check", {"job_type": "health_check", "key_columns": ["id"],
                            "query": "SELECT id FROM gl_orders_src"}, dual=True)
    add("gl-compare-recon-file", {"job_type": "compare", "params": {
        "compare_type": "recon_file", "request": {
            "file_a_path": f"{FILES}/gate_ok_source.csv", "file_b_path": f"{FILES}/gate_ok_target.csv",
            "key_columns": ["id"]}}}, dual=True)
    add("gl-compare-sql", {"job_type": "compare", "params": {
        "compare_type": "sql", "request": {
            "query_a": "SELECT id, sku, amount FROM gl_orders_src",
            "query_b": "SELECT id, sku, amount FROM gl_orders_tgt", "key_columns": ["id"],
            "config_id_a": "__CONFIG_ID__", "config_id_b": "__CONFIG_ID__"}}}, dual=True, live=True)
    add("gl-profile", {"job_type": "profile", "params": {
        "source_file_path": f"{FILES}/gate_ok_source.csv"}})
    add("gl-schema-snapshot", {"job_type": "schema_snapshot", "params": {
        "source_file_path": f"{FILES}/gate_ok_source.csv"}})
    add("gl-freshness", {"job_type": "freshness", "query": "SELECT loaded_at FROM gl_orders_src",
                         "params": {"timestamp_column": "loaded_at", "max_age_hours": 24}})
    add("gl-cross-job", {"job_type": "cross_job_assertion", "params": {
        "source_job": "gl-recon-files", "target_job": "gl-recon-files",
        "source_metric": "count", "target_metric": "count"}}, dual=True, before=["gl-recon-files"])
    add("gl-dbt-artifact", {"job_type": "dbt_artifact", "params": {
        "run_results_path": "/gl-work/dbt/run_results.json"}})
    add("gl-file-watcher", {"job_type": "file_watcher", "params": {
        "location": {"kind": "local", "root": "/gl-work/watch", "pattern": "ready_*.csv"},
        "max_tries": 2, "poll_interval_seconds": 1}})
    add("gl-file-transfer", {"job_type": "file_transfer", "params": {
        "source": {"kind": "local", "root": f"{FILES}/multi_source", "pattern": "sales_{region}.csv"},
        "destination": {"kind": "sftp", "root": "/upload", "credentials_ref": "gl-sftp"},
        "on_exists": "overwrite"}})
    add("gl-api-recon", {"job_type": "api_reconciliation", "key_columns": ["order_id"], "params": {
        "source_api_endpoint": "orders_source", "target_api_endpoint": "orders_target"}},
        dual=True, live=True)
    add("gl-bo-report", {"job_type": "bo_report", "params": {
        "report_id": "1001", "bo_report_id": "rpt-sales", "format": "csv"}}, live=True)
    add("gl-bo-job", {"job_type": "bo_job", "params": {
        "object_id": "3001", "poll_interval_s": 1, "timeout_s": 60}}, live=True)
    add("gl-ds-job", {"job_type": "ds_job", "params": {
        "job_name": "DS_NIGHTLY_LOAD", "repository": "mock-repo", "poll_interval_s": 1, "timeout_s": 60}},
        live=True)
    add("gl-automic-job", {"job_type": "automic_job", "params": {"job_name": "JOBS.NIGHTLY_LOAD"}}, live=True)
    add("gl-s3-row-count", {"job_type": "s3_row_count", "params": {
        "config_id": "__CONFIG_ID__", "bucket": BUCKET, "key": "parquet/orders.parquet", "fmt": "parquet",
        "min_rows": 3}})
    add("gl-s3-format", {"job_type": "s3_format_validation", "params": {
        "config_id": "__CONFIG_ID__", "bucket": BUCKET, "key": "parquet/orders.parquet", "fmt": "parquet"}})
    add("gl-s3-partitions", {"job_type": "s3_partition_check", "params": {
        "config_id": "__CONFIG_ID__", "bucket": BUCKET, "prefix": "raw/orders/", "min_partitions": 2}})
    add("gl-glue-compare", {"job_type": "aws_glue_catalog_compare", "params": {
        "config_id": "__CONFIG_ID__", "source_database": GLUE_DB, "source_table": "orders",
        "target_database": GLUE_DB, "target_table": "orders_copy"}})
    add("gl-glue-job-run", {"job_type": "aws_glue_job_run", "params": {
        "config_id": "__CONFIG_ID__", "job_name": "gl-live-etl", "poll_interval_seconds": 1,
        "max_attempts": 60}})
    add("gl-athena", {"job_type": "aws_athena_query", "params": {
        "config_id": "__CONFIG_ID__", "database": GLUE_DB, "query": "select id, sku, amount from orders_flat",
        "output_location": f"s3://{BUCKET}/athena-output/", "poll_interval_seconds": 1, "min_rows": 1}})
    add("gl-airflow-dag", {"job_type": "airflow_dag_run", "params": {
        "config_id": "__CONFIG_ID__", "dag_id": "etl_orders_daily", "poll_interval_seconds": 2,
        "max_attempts": 150}})
    return J


FILE_SERVERS = [
    {"name": "gl-sftp", "kind": "sftp", "host": "sftp", "port": 22, "username": "e2euser",
     "auth_method": "password", "password": "e2epass"},
]


# --------------------------------------------------------------------------- seeding

def seed_catalog(admin, *, exec_in_atom) -> dict:
    """Seed systems + Atom objects for every catalogue job.

    admin(method, path, body=...) is an authenticated Atom API caller;
    exec_in_atom(python_source) runs code inside the Atom container.
    Returns {job_name: selection_id} plus "config_ids".
    """
    out = exec_in_atom(SEED_SCRIPT)
    if "seed ok" not in out:
        raise RuntimeError(f"seed script failed: {out[-800:]}")
    config_ids = {}
    for env in ("dev", "qa"):
        cfg = admin("POST", "/api/configs", body={
            "name": f"gl-live-{env}", "env_name": env, "config_data": config_data(env)})
        config_ids[env] = cfg["id"]
    for fs in FILE_SERVERS:
        prof = admin("POST", "/api/file-servers", body=fs)
        # Pin the SFTP host key (what "Test Connection" + accept does in the UI).
        res = admin("POST", f"/api/file-servers/{prof['id']}/test", body={"accept_fingerprint": True})
        if res.get("status") != "ok":
            raise RuntimeError(f"file server {fs['name']} test failed: {res}")
    selections, errors = {}, {}
    for j in jobs():
        payload = json.loads(json.dumps(j["payload"]).replace('"__CONFIG_ID__"', str(config_ids["dev"])))
        try:
            admin("POST", "/api/jobs", body=payload)
        except RuntimeError as exc:
            errors[j["name"]] = str(exc)
            continue
        selections[j["name"]] = admin("POST", "/api/selections", body={
            "name": f"sel-{j['name']}", "job_sequence": [*j["before"], j["name"]],
            "config_id": config_ids["dev"],
            "run_settings": {"use_live_connections": True} if j["live"] else {},
        })["id"]
    return {"selections": selections, "config_ids": config_ids, "errors": errors}


def probe(timeout: float = 300) -> int:
    """Launch every catalogue selection straight through the API (no GitLab)
    against a running stack; print verdicts. For iterating on payloads."""
    import run_gitlab_live as h
    admin = h.Atom()
    st, data = admin.soft("POST", "/api/tokens", body={"name": f"probe-{int(time.time())}"})
    if st != 201:
        raise SystemExit(f"bootstrap token failed ({st}): {data} -- pass ATOM_ADMIN_TOKEN?")
    admin = h.Atom(data["raw_token"])
    seeded = seed_catalog(admin, exec_in_atom=exec_in_atom)
    for name, err in seeded["errors"].items():
        print(f"BAD {name:<24} create: {err[:700]}")
    by_name = {j["name"]: j for j in jobs()}
    runs = {}
    for name, sid in seeded["selections"].items():
        body = {"source_env": "dev"}
        if by_name[name]["dual"]:
            body["target_env"] = "qa"
        try:
            runs[name] = admin("POST", f"/api/selections/{sid}/launch", body=body)["run_id"]
        except RuntimeError as exc:
            seeded["errors"][name] = str(exc)
            print(f"BAD {name:<24} launch: {str(exc)[:700]}")
    bad = 0
    deadline = time.time() + timeout
    for name, rid in runs.items():
        while True:
            s = admin("GET", f"/api/runs/{rid}/status")
            if s.get("status") not in ("PENDING", "RUNNING", "QUEUED") or time.time() > deadline:
                break
            time.sleep(2)
        ok = s.get("status") == "PASSED"
        bad += not ok
        print(f"{'ok ' if ok else 'BAD'} {name:<24} {s.get('status')}  {str(s.get('error') or '')[:300]}")
        if not ok:
            for r in (admin("GET", f"/api/runs/{rid}").get("results") or [])[:3]:
                print("     ", json.dumps(r, default=str)[:600])
    return bad + len(seeded["errors"])


def exec_in_atom(source: str) -> str:
    proc = subprocess.run(["docker", "exec", "-i", "atom-gitlab-live-atom", "python", "-"],
                          input=source, capture_output=True, text=True, timeout=600)
    return proc.stdout + proc.stderr


if __name__ == "__main__":
    sys.exit(1 if probe() else 0)
