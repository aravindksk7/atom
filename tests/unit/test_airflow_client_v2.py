from __future__ import annotations

import pytest
import requests

from etl_framework.airflow.client import AirflowRestClient


class _FakeResponse:
    def __init__(
        self,
        status_code: int = 200,
        json_data: dict | None = None,
        cookies: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self._json_data = json_data if json_data is not None else {}
        self.cookies = cookies or {}

    def json(self) -> dict:
        return self._json_data

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)


class _FakeSession:
    def __init__(self, responder) -> None:
        self._responder = responder
        self.calls: list[tuple[str, str, dict]] = []

    def get(self, url: str, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return self._responder("GET", url, kwargs)

    def post(self, url: str, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return self._responder("POST", url, kwargs)


class _FakeAuth:
    def __init__(self, tokens: list[str], refresh_result: bool = True) -> None:
        self._tokens = list(tokens)
        self._index = 0
        self._refresh_result = refresh_result
        self.refresh_calls = 0

    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._tokens[self._index]}"}

    def refresh(self) -> bool:
        self.refresh_calls += 1
        if not self._refresh_result:
            return False
        if self._index + 1 < len(self._tokens):
            self._index += 1
        return True


def test_trigger_dag_run_v1_payload():
    session = _FakeSession(
        lambda m, u, kw: _FakeResponse(
            200,
            {"dag_run_id": "run_1", "dag_id": "d1", "state": "queued"},
        )
    )
    client = AirflowRestClient("https://airflow.example.com", session=session, api_version="v1")
    run = client.trigger_dag_run_sync("d1", conf={"k": "v"})

    assert run.dag_run_id == "run_1"
    method, url, kwargs = session.calls[0]
    assert method == "POST"
    assert url == "https://airflow.example.com/api/v1/dags/d1/dagRuns"
    assert kwargs["json"] == {"conf": {"k": "v"}}
    assert "logical_date" not in kwargs["json"]


def test_trigger_dag_run_v2_payload():
    session = _FakeSession(
        lambda m, u, kw: _FakeResponse(
            200,
            {"dag_run_id": "run_2", "dag_id": "d1", "state": "queued", "logical_date": None},
        )
    )
    client = AirflowRestClient("https://airflow.example.com", session=session, api_version="v2")
    run = client.trigger_dag_run_sync("d1", conf={"k": "v"})

    assert run.dag_run_id == "run_2"
    method, url, kwargs = session.calls[0]
    assert method == "POST"
    assert url == "https://airflow.example.com/api/v2/dags/d1/dagRuns"
    assert kwargs["json"] == {"conf": {"k": "v"}, "logical_date": None}


def test_auto_version_200_selects_v2_and_runs_once_with_redirects_off():
    def responder(method: str, url: str, kwargs: dict):
        if url.endswith("/api/v2/version"):
            return _FakeResponse(200, {"version": "3.0.0"})
        if url.endswith("/api/v2/dags"):
            return _FakeResponse(200, {"dags": [{"dag_id": "d1", "timetable_summary": "@daily"}], "total_entries": 1})
        if url.endswith("/api/v2/dags/d1/dagRuns"):
            return _FakeResponse(200, {"dag_run_id": "r1", "dag_id": "d1", "state": "queued"})
        raise AssertionError(f"Unexpected URL: {url}")

    session = _FakeSession(responder)
    client = AirflowRestClient("https://airflow.example.com", session=session, api_version="auto")

    dags = client.list_dags_sync()
    run = client.trigger_dag_run_sync("d1")

    assert len(dags) == 1
    assert dags[0].schedule_interval == "@daily"
    assert run.dag_run_id == "r1"

    version_calls = [c for c in session.calls if c[1].endswith("/api/v2/version")]
    assert len(version_calls) == 1
    assert version_calls[0][2]["allow_redirects"] is False


def test_auto_version_404_selects_v1():
    def responder(method: str, url: str, kwargs: dict):
        if url.endswith("/api/v2/version"):
            return _FakeResponse(404, {})
        if url.endswith("/api/v1/dags"):
            return _FakeResponse(200, {"dags": [{"dag_id": "d1"}], "total_entries": 1})
        raise AssertionError(f"Unexpected URL: {url}")

    session = _FakeSession(responder)
    client = AirflowRestClient("https://airflow.example.com", session=session, api_version="auto")

    dags = client.list_dags_sync()
    assert [d.dag_id for d in dags] == ["d1"]


@pytest.mark.parametrize("status_code", [401, 403, 500, 503, 302])
def test_auto_version_non_200_404_raises_instead_of_guessing(status_code: int):
    session = _FakeSession(lambda m, u, kw: _FakeResponse(status_code, {}))
    client = AirflowRestClient("https://airflow.example.com", session=session, api_version="auto")

    with pytest.raises(requests.HTTPError):
        client.list_dags_sync()


def test_auto_version_connection_error_raises_instead_of_guessing():
    def responder(method: str, url: str, kwargs: dict):
        raise requests.ConnectionError("refused")

    session = _FakeSession(responder)
    client = AirflowRestClient("https://airflow.example.com", session=session, api_version="auto")

    with pytest.raises(requests.ConnectionError):
        client.list_dags_sync()


def test_v2_dag_uses_timetable_summary_when_schedule_interval_missing():
    session = _FakeSession(
        lambda m, u, kw: _FakeResponse(
            200,
            {
                "dags": [
                    {"dag_id": "d_absent", "timetable_summary": "0 * * * *"},
                    {"dag_id": "d_none", "schedule_interval": None, "timetable_summary": "@hourly"},
                ],
                "total_entries": 2,
            },
        )
    )
    client = AirflowRestClient("https://airflow.example.com", session=session, api_version="v2")
    dags = client.list_dags_sync()

    assert [d.schedule_interval for d in dags] == ["0 * * * *", "@hourly"]


def test_list_dags_sync_pages_all_250_entries():
    def responder(method: str, url: str, kwargs: dict):
        offset = kwargs["params"]["offset"]
        limit = kwargs["params"]["limit"]
        count = max(0, min(limit, 250 - offset))
        return _FakeResponse(
            200,
            {
                "dags": [{"dag_id": f"dag_{offset + i}"} for i in range(count)],
                "total_entries": 250,
            },
        )

    session = _FakeSession(responder)
    client = AirflowRestClient("https://airflow.example.com", session=session, api_version="v1")

    dags = client.list_dags_sync()
    assert len(dags) == 250
    assert dags[0].dag_id == "dag_0"
    assert dags[249].dag_id == "dag_249"
    assert [c[2]["params"]["offset"] for c in session.calls] == [0, 100, 200]


@pytest.mark.asyncio
async def test_list_dags_async_pages_all_and_supports_explicit_limit():
    def responder(method: str, url: str, kwargs: dict):
        offset = kwargs["params"]["offset"]
        limit = kwargs["params"]["limit"]
        count = max(0, min(limit, 250 - offset))
        return _FakeResponse(
            200,
            {
                "dags": [{"dag_id": f"dag_{offset + i}"} for i in range(count)],
                "total_entries": 250,
            },
        )

    session = _FakeSession(responder)
    client = AirflowRestClient("https://airflow.example.com", session=session, api_version="v1")

    all_dags = await client.list_dags()
    assert len(all_dags) == 250

    session.calls.clear()
    page = await client.list_dags(limit=50, offset=10)
    assert len(page) == 50
    assert page[0].dag_id == "dag_10"
    assert len(session.calls) == 1
    assert session.calls[0][2]["params"] == {"limit": 50, "offset": 10}


def test_list_dags_sync_explicit_limit_makes_one_request():
    session = _FakeSession(
        lambda m, u, kw: _FakeResponse(
            200,
            {"dags": [{"dag_id": f"dag_{i}"} for i in range(50)], "total_entries": 250},
        )
    )
    client = AirflowRestClient("https://airflow.example.com", session=session, api_version="v1")
    dags = client.list_dags_sync(limit=50, offset=10)

    assert len(dags) == 50
    assert len(session.calls) == 1
    assert session.calls[0][2]["params"] == {"limit": 50, "offset": 10}


def test_list_dags_sync_empty_page_ends_loop():
    pages = [
        {"dags": [{"dag_id": f"dag_{i}"} for i in range(100)], "total_entries": 250},
        {"dags": [{"dag_id": f"dag_{100 + i}"} for i in range(100)], "total_entries": 250},
        {"dags": [], "total_entries": 250},
    ]

    def responder(method: str, url: str, kwargs: dict):
        return _FakeResponse(200, pages.pop(0))

    session = _FakeSession(responder)
    client = AirflowRestClient("https://airflow.example.com", session=session, api_version="v1")
    dags = client.list_dags_sync()

    assert len(dags) == 200
    assert len(session.calls) == 3


def test_list_task_instances_sync_pages_all_150_entries():
    def responder(method: str, url: str, kwargs: dict):
        offset = kwargs["params"]["offset"]
        limit = kwargs["params"]["limit"]
        count = max(0, min(limit, 150 - offset))
        return _FakeResponse(
            200,
            {
                "task_instances": [
                    {"task_id": f"t_{offset + i}", "dag_id": "d1", "state": "success"}
                    for i in range(count)
                ],
                "total_entries": 150,
            },
        )

    session = _FakeSession(responder)
    client = AirflowRestClient("https://airflow.example.com", session=session, api_version="v1")
    tasks = client.list_task_instances_sync("d1", "run_1")

    assert len(tasks) == 150
    assert tasks[0].task_id == "t_0"
    assert tasks[149].task_id == "t_149"
    assert [c[2]["params"]["offset"] for c in session.calls] == [0, 100]


def test_dag_id_and_run_id_are_percent_encoded():
    def responder(method: str, url: str, kwargs: dict):
        if method == "POST":
            return _FakeResponse(200, {"dag_run_id": "run+1/2", "dag_id": "team/a b", "state": "queued"})
        if url.endswith("/taskInstances"):
            return _FakeResponse(200, {"task_instances": [], "total_entries": 0})
        return _FakeResponse(200, {"dag_run_id": "run+1/2", "dag_id": "team/a b", "state": "success"})

    session = _FakeSession(responder)
    client = AirflowRestClient("https://airflow.example.com", session=session, api_version="v2")

    client.trigger_dag_run_sync("team/a b")
    client.get_dag_run_sync("team/a b", "run+1/2")
    client.list_task_instances_sync("team/a b", "run+1/2")

    assert session.calls[0][1] == "https://airflow.example.com/api/v2/dags/team%2Fa%20b/dagRuns"
    assert session.calls[1][1] == "https://airflow.example.com/api/v2/dags/team%2Fa%20b/dagRuns/run%2B1%2F2"
    assert session.calls[2][1] == "https://airflow.example.com/api/v2/dags/team%2Fa%20b/dagRuns/run%2B1%2F2/taskInstances"


def test_one_401_refreshes_and_retries_once():
    auth = _FakeAuth(["old-tok", "new-tok"])

    def responder(method: str, url: str, kwargs: dict):
        if kwargs["headers"]["Authorization"] == "Bearer old-tok":
            return _FakeResponse(401, {})
        return _FakeResponse(200, {"dags": [{"dag_id": "d1"}], "total_entries": 1})

    session = _FakeSession(responder)
    client = AirflowRestClient("https://airflow.example.com", session=session, api_version="v1", auth=auth)

    dags = client.list_dags_sync()
    assert [d.dag_id for d in dags] == ["d1"]
    assert auth.refresh_calls == 1
    assert len(session.calls) == 2


def test_second_401_raises_without_infinite_retry():
    auth = _FakeAuth(["t1", "t2"])
    session = _FakeSession(lambda m, u, kw: _FakeResponse(401, {}))
    client = AirflowRestClient("https://airflow.example.com", session=session, api_version="v1", auth=auth)

    with pytest.raises(requests.HTTPError):
        client.list_dags_sync()

    assert auth.refresh_calls == 1
    assert len(session.calls) == 2


def test_timeout_on_trigger_is_not_retried():
    def responder(method: str, url: str, kwargs: dict):
        raise requests.Timeout("timed out")

    session = _FakeSession(responder)
    client = AirflowRestClient("https://airflow.example.com", session=session, api_version="v2")

    with pytest.raises(requests.Timeout):
        client.trigger_dag_run_sync("d1", conf={"a": 1})

    assert len(session.calls) == 1
