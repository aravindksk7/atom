from __future__ import annotations

import asyncio
from typing import Any, Literal
from urllib.parse import quote

import requests

from .auth import AirflowAuth, is_composer_url
from .models import AirflowDag, AirflowDagRun, AirflowTaskInstance

_DEFAULT_PAGE_SIZE = 100
_COMPOSER_403_GUIDANCE = "Check the account's Airflow role and its Composer IAM role."


class AirflowRestClient:
    def __init__(
        self,
        base_url: str,
        username: str | None = None,
        password: str | None = None,
        token: str | None = None,
        timeout: float = 30.0,
        session: requests.Session | None = None,
        *,
        api_version: Literal["v1", "v2", "auto"] = "v1",
        auth: AirflowAuth | None = None,
        allow_redirects: bool | None = None,
        is_composer: bool = False,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.token = token
        self.timeout = timeout
        self._session = session or requests.Session()
        self._requested_api_version = api_version
        self._resolved_api_version: Literal["v1", "v2"] | None = (
            api_version if api_version in ("v1", "v2") else None
        )
        self._auth_provider = auth
        self._allow_redirects = allow_redirects
        self._is_composer = is_composer or is_composer_url(self.base_url)

    def __repr__(self) -> str:
        ver = self._resolved_api_version or self._requested_api_version
        return f"AirflowRestClient(base_url={self.base_url!r}, api_version={ver!r})"

    def _get_headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self._auth_provider is not None:
            headers.update(self._auth_provider.headers())
        elif self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _get_auth(self) -> tuple[str, str] | None:
        if self._auth_provider is not None:
            return None
        if self.username and self.password:
            return (self.username, self.password)
        return None

    @staticmethod
    def _status_code(resp: Any) -> int | None:
        status = getattr(resp, "status_code", None)
        return status if isinstance(status, int) else None

    def _raise_for_response(self, resp: Any, url: str) -> None:
        status = self._status_code(resp)
        if status == 403 and self._is_composer:
            try:
                resp.raise_for_status()
            except Exception as exc:
                raise requests.HTTPError(
                    f"{exc}. {_COMPOSER_403_GUIDANCE}", response=resp
                ) from exc
            raise requests.HTTPError(
                f"403 Forbidden for {url}. {_COMPOSER_403_GUIDANCE}", response=resp
            )
        resp.raise_for_status()
        if status is not None and status >= 400:
            raise requests.HTTPError(f"HTTP {status} error for {url}", response=resp)

    def _request(
        self,
        method: Literal["GET", "POST"],
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        allow_redirects: bool | None = None,
        raise_on_status: bool = True,
    ) -> Any:
        effective_redirects = (
            allow_redirects if allow_redirects is not None else self._allow_redirects
        )
        caller = self._session.get if method == "GET" else self._session.post

        def _send() -> Any:
            call_kwargs: dict[str, Any] = {
                "headers": self._get_headers(),
                "auth": self._get_auth(),
                "timeout": self.timeout,
            }
            if params is not None:
                call_kwargs["params"] = params
            if json is not None:
                call_kwargs["json"] = json
            if effective_redirects is not None:
                call_kwargs["allow_redirects"] = effective_redirects
            return caller(url, **call_kwargs)

        resp = _send()
        status = self._status_code(resp)
        if status == 401 and self._auth_provider is not None:
            if self._auth_provider.refresh():
                resp = _send()
                status = self._status_code(resp)

        if raise_on_status:
            if status is not None and 300 <= status < 400 and effective_redirects is False:
                raise requests.HTTPError(
                    f"Unexpected redirect (status {status}) for {url}", response=resp
                )
            self._raise_for_response(resp, url)
        return resp

    def _resolve_api_version(self) -> Literal["v1", "v2"]:
        if self._resolved_api_version is not None:
            return self._resolved_api_version

        version_url = f"{self.base_url}/api/v2/version"
        resp = self._request(
            "GET",
            version_url,
            allow_redirects=False,
            raise_on_status=False,
        )
        status = self._status_code(resp)
        if status == 200:
            self._resolved_api_version = "v2"
            return "v2"
        if status == 404:
            self._resolved_api_version = "v1"
            return "v1"
        if status is not None and 300 <= status < 400:
            raise requests.HTTPError(
                f"Unexpected redirect (status {status}) detecting Airflow API version",
                response=resp,
            )
        self._raise_for_response(resp, version_url)
        raise RuntimeError(
            f"Unexpected response status {status!r} detecting Airflow API version"
        )

    @staticmethod
    def _parse_dag(d: dict[str, Any]) -> AirflowDag:
        sched = d.get("schedule_interval")
        if sched is None or sched == "":
            sched = d.get("timetable_summary")
        sched_str = (
            sched.get("value")
            if isinstance(sched, dict)
            else (str(sched) if sched else None)
        )
        return AirflowDag(
            dag_id=d["dag_id"],
            description=d.get("description"),
            is_paused=bool(d.get("is_paused", False)),
            schedule_interval=sched_str,
        )

    @staticmethod
    def _parse_dag_run(d: dict[str, Any]) -> AirflowDagRun:
        return AirflowDagRun(
            dag_run_id=d["dag_run_id"],
            dag_id=d["dag_id"],
            state=d.get("state") or "unknown",
            logical_date=d.get("logical_date") or d.get("execution_date"),
            conf=d.get("conf") if isinstance(d.get("conf"), dict) else {},
            start_date=d.get("start_date"),
            end_date=d.get("end_date"),
        )

    @staticmethod
    def _parse_task_instance(t: dict[str, Any]) -> AirflowTaskInstance:
        return AirflowTaskInstance(
            task_id=t["task_id"],
            dag_id=t["dag_id"],
            state=t.get("state") or "unknown",
            start_date=t.get("start_date"),
            end_date=t.get("end_date"),
            duration=float(t["duration"]) if t.get("duration") is not None else None,
        )

    def _paginate(
        self,
        url: str,
        items_key: str,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        if limit is not None:
            resp = self._request("GET", url, params={"limit": limit, "offset": offset})
            data = resp.json()
            return list(data.get(items_key) or [])

        collected: list[dict[str, Any]] = []
        current_offset = offset
        while True:
            resp = self._request(
                "GET",
                url,
                params={"limit": _DEFAULT_PAGE_SIZE, "offset": current_offset},
            )
            data = resp.json()
            batch = data.get(items_key) or []
            if not batch:
                break
            collected.extend(batch)
            current_offset += len(batch)
            total_entries = data.get("total_entries")
            if total_entries is not None:
                if current_offset >= int(total_entries):
                    break
            elif len(batch) < _DEFAULT_PAGE_SIZE:
                break
        return collected

    def list_dags_sync(
        self, limit: int | None = None, offset: int = 0
    ) -> list[AirflowDag]:
        ver = self._resolve_api_version()
        url = f"{self.base_url}/api/{ver}/dags"
        raw_dags = self._paginate(url, "dags", limit=limit, offset=offset)
        return [self._parse_dag(d) for d in raw_dags]

    def trigger_dag_run_sync(
        self, dag_id: str, conf: dict[str, Any] | None = None
    ) -> AirflowDagRun:
        ver = self._resolve_api_version()
        encoded_dag_id = quote(dag_id, safe="")
        url = f"{self.base_url}/api/{ver}/dags/{encoded_dag_id}/dagRuns"
        payload: dict[str, Any] = {"conf": conf or {}}
        if ver == "v2":
            payload["logical_date"] = None
        resp = self._request("POST", url, json=payload)
        return self._parse_dag_run(resp.json())

    def get_dag_run_sync(self, dag_id: str, dag_run_id: str) -> AirflowDagRun:
        ver = self._resolve_api_version()
        encoded_dag_id = quote(dag_id, safe="")
        encoded_run_id = quote(dag_run_id, safe="")
        url = f"{self.base_url}/api/{ver}/dags/{encoded_dag_id}/dagRuns/{encoded_run_id}"
        resp = self._request("GET", url)
        return self._parse_dag_run(resp.json())

    def list_task_instances_sync(
        self, dag_id: str, dag_run_id: str
    ) -> list[AirflowTaskInstance]:
        ver = self._resolve_api_version()
        encoded_dag_id = quote(dag_id, safe="")
        encoded_run_id = quote(dag_run_id, safe="")
        url = f"{self.base_url}/api/{ver}/dags/{encoded_dag_id}/dagRuns/{encoded_run_id}/taskInstances"
        raw_tasks = self._paginate(url, "task_instances")
        return [self._parse_task_instance(t) for t in raw_tasks]

    async def list_dags(
        self, limit: int | None = None, offset: int = 0
    ) -> list[AirflowDag]:
        return await asyncio.to_thread(self.list_dags_sync, limit, offset)

    async def trigger_dag_run(
        self, dag_id: str, conf: dict[str, Any] | None = None
    ) -> AirflowDagRun:
        return await asyncio.to_thread(self.trigger_dag_run_sync, dag_id, conf)

    async def get_dag_run(self, dag_id: str, dag_run_id: str) -> AirflowDagRun:
        return await asyncio.to_thread(self.get_dag_run_sync, dag_id, dag_run_id)

    async def list_task_instances(
        self, dag_id: str, dag_run_id: str
    ) -> list[AirflowTaskInstance]:
        return await asyncio.to_thread(self.list_task_instances_sync, dag_id, dag_run_id)
