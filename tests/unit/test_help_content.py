"""The in-app Help must cover the screens, and its examples must be real.

The lists come from the screens themselves, so a new tab, job type, DQ rule or
pass-rule check without a word in Help fails here.
"""
import json
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import pytest
from pydantic import TypeAdapter, ValidationError

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend"
BASE = "$ATOM_API_URL"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def _read(name: str) -> str:
    return (FRONTEND / name).read_text(encoding="utf-8")


def _options(html: str, model: str) -> list[str]:
    """Labels of the <select> bound to ``model``."""
    select = re.search(rf'<select[^>]*x-model="{re.escape(model)}".*?</select>', html, re.S)
    assert select, f"no select for {model}"
    return [
        label.strip().replace("&amp;", "&")
        for label in re.findall(r"<option[^>]*>([^<]+)</option>", select.group(0))
    ]


@pytest.fixture(scope="module")
def steps() -> list[dict]:
    script = (
        "const w={};require('vm').runInNewContext("
        "require('fs').readFileSync('help-content.js','utf8'),{window:w});"
        "process.stdout.write(JSON.stringify(w.ETL_HELP.sections.flatMap(s=>s.steps)))"
    )
    proc = subprocess.run(
        [shutil.which("node"), "-e", script],
        capture_output=True, cwd=str(FRONTEND), timeout=60,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    return json.loads(proc.stdout.decode("utf-8"))


@pytest.fixture(scope="module")
def help_text(steps) -> str:
    return json.dumps(steps, ensure_ascii=False).lower()


def _missing(words, text) -> list[str]:
    return [w for w in words if not re.search(rf"(?<![\w]){re.escape(w.lower())}(?![\w])", text)]


def test_step_titles_are_unique_and_steps_complete(steps):
    titles = [s["title"] for s in steps]
    assert sorted(titles) == sorted(set(titles))
    incomplete = [
        s["title"] for s in steps
        if not (s.get("text") and s.get("where") and s.get("when")
                and s.get("uiMockup", {}).get("elements") and s.get("cli", {}).get("command"))
    ]
    assert incomplete == []


def test_every_navigation_tab_is_explained(help_text):
    tabs = re.findall(r"\{ id: '[\w-]+', *label: '([^']+)', *group:", _read("app.js"))
    assert len(tabs) > 15
    assert _missing(tabs, help_text) == []


def test_every_job_type_is_explained(help_text):
    from api.schemas import JobDefinition

    types = set(JobDefinition.model_fields["job_type"].annotation.__args__)
    types.remove("health_check")  # accepted by the API only; no screen offers it
    assert _missing(sorted(types), help_text) == []


def test_every_dq_rule_is_explained(help_text):
    html = _read("partials/tab-launch.html")
    rules = [r for r in _options(html, "rule.type") if r]
    assert len(rules) > 20
    assert _missing(rules, help_text) == []


def test_every_compare_sub_tab_is_explained(help_text):
    tabs = re.findall(
        r'data-testid="compare-subtab-\w+"[^>]*>([^<]+)</button>', _read("partials/tab-compare.html")
    )
    assert len(tabs) == 7
    assert _missing(tabs, help_text) == []


def test_every_pass_rule_check_is_explained(help_text):
    from typing import get_args

    labels = {
        "date": "Date or time", "mask": "Masked value", "same_text": "Same text after clean-up",
        "number": "Same number", "percent": "Number within a percentage", "value_map": "Mapped values",
        "equivalent_values": "Equivalent values", "both_present": "Both sides have a value",
        "formula": "Formula", "always": "Always pass",
    }
    from etl_framework.reconciliation.pass_rules import PassRuleDefinition

    def literals(annotation):
        found = set()
        for arg in get_args(annotation):
            fields = getattr(arg, "model_fields", None)
            found |= set(get_args(fields["type"].annotation)) if fields else literals(arg)
        return found

    assert literals(PassRuleDefinition.model_fields["check"].annotation) == set(labels)
    assert _missing(labels.values(), help_text) == []


def _curl_calls(command: str):
    """(method, url, body) for each curl in a shell line, read as a shell reads it."""
    call: list[str] = []
    calls = [call]
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|")
    lexer.whitespace_split = True
    for token in lexer:
        if re.fullmatch(r"[;&|]+", token):
            call = []
            calls.append(call)
        else:
            call.append(token)
    for words in calls:
        if not words or words[0] != "curl":
            continue
        method = words[words.index("-X") + 1] if "-X" in words else None
        body = words[words.index("-d") + 1] if "-d" in words else None
        url = next(w for w in words if w.startswith((BASE, "http")))
        yield method or ("POST" if body else "GET"), url, body


def _body_models() -> dict[str, type]:
    """Request models by name, as the OpenAPI document names them."""
    import importlib
    import pkgutil

    import api.routes

    models = {}
    for info in pkgutil.iter_modules(api.routes.__path__):
        router = getattr(importlib.import_module(f"api.routes.{info.name}"), "router", None)
        for route in getattr(router, "routes", []):
            for param in getattr(getattr(route, "dependant", None), "body_params", []):
                annotation = param.field_info.annotation
                models[getattr(annotation, "__name__", str(annotation))] = annotation
    return models


def _operation(spec: dict, method: str, path: str) -> dict | None:
    """The documented operation for a concrete path; fixed paths win over {parameters}."""
    for template in sorted(spec["paths"], key=lambda t: t.count("{")):
        pattern = re.sub(r"\\{[^}]+\\}", "[^/]+", re.escape(template))
        if re.fullmatch(pattern, path) and method.lower() in spec["paths"][template]:
            return spec["paths"][template][method.lower()]
    return None


def test_secrets_in_examples_are_expanded_by_the_shell(steps):
    quoted = [s["title"] for s in steps if re.search(r"'[^'\"]*\$ATOM_API", s["cli"]["command"])]
    assert quoted == [], "a shell does not expand variables in single quotes"


def test_api_examples_match_the_api(steps):
    from api.main import app
    from etl_framework.reconciliation.pass_rules import PassRuleDefinition

    spec, models = app.openapi(), _body_models()
    problems, calls, bodies = [], 0, 0
    for step in steps:
        for method, url, body in _curl_calls(step["cli"]["command"]):
            calls += 1
            parts = urlsplit(url.replace(BASE, ""))
            operation = _operation(spec, method, parts.path)
            if operation is None:
                problems.append(f"{step['title']}: no route {method} {parts.path}")
                continue
            known = {p["name"] for p in operation.get("parameters", []) if p["in"] == "query"}
            unknown = {k for k, _ in parse_qsl(parts.query, keep_blank_values=True)} - known
            if unknown:
                problems.append(f"{step['title']}: unknown query {sorted(unknown)}")
            if not body or body.startswith("@") or re.search(r"<[^>]+>", body):
                continue  # a file, or a template with <placeholders>
            content = operation.get("requestBody", {}).get("content", {})
            ref = content.get("application/json", {}).get("schema", {}).get("$ref", "")
            model = models.get(ref.rsplit("/", 1)[-1])
            if model is None:
                continue
            bodies += 1
            try:
                value = json.loads(body)
                TypeAdapter(model).validate_python(value)
            except (ValueError, ValidationError) as exc:
                problems.append(f"{step['title']}: {exc}")
                continue
            if parts.path.startswith("/api/pass-rules"):
                PassRuleDefinition.model_validate(value["definition"])
            extra = set(value) - {f.alias or n for n, f in model.model_fields.items()}
            if extra:
                problems.append(f"{step['title']}: unknown fields {sorted(extra)}")
    assert problems == []
    assert calls > 50 and bodies > 20
