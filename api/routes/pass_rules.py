"""Pass rules: expected differences that count as pass while the rule is on."""
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from api.dependencies import get_session
from api.schemas import (
    PassRuleCreate, PassRuleDefinitionIn, PassRuleOut, PassRuleTryRequest, PassRuleUpdate,
)
from api.services.audit_service import AuditService
from api.services.pass_rule_service import (
    jobs_using_rules, resolve_definition, rule_inputs, try_rule, validation_message,
)
from api.services.variable_resolution import resolve_variables
from etl_framework.reconciliation.pass_rules import PassRuleDefinition
from etl_framework.repository.repository import PassRuleRepository

router = APIRouter(tags=["pass-rules"])


def _parse(definition: dict) -> PassRuleDefinition:
    try:
        return PassRuleDefinition.model_validate(definition)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=validation_message(exc)) from exc


def _to_out(rule, jobs: list[str]) -> PassRuleOut:
    try:
        summary = PassRuleDefinition.model_validate(rule.definition).describe()
    except ValidationError as exc:  # stored by another version; still listed so it can be fixed
        summary = f"Not valid: {validation_message(exc)}"
    return PassRuleOut(
        id=rule.id, name=rule.name, description=rule.description, enabled=rule.enabled,
        definition=rule.definition, summary=summary, jobs=jobs,
        created_at=rule.created_at, updated_at=rule.updated_at,
    )


def _get(db: Session, rule_id: int):
    rule = PassRuleRepository(db).get(rule_id)
    if rule is None:
        raise HTTPException(status_code=404, detail="Pass rule not found")
    return rule


@router.get("", response_model=list[PassRuleOut])
def list_pass_rules(db: Session = Depends(get_session)):
    used = jobs_using_rules(db)
    return [_to_out(rule, used.get(rule.name, [])) for rule in PassRuleRepository(db).list()]


@router.post("", response_model=PassRuleOut, status_code=201)
def create_pass_rule(body: PassRuleCreate, request: Request, db: Session = Depends(get_session)):
    repo = PassRuleRepository(db)
    conflict = HTTPException(status_code=409, detail=f"A pass rule named '{body.name}' already exists")
    definition = _parse(body.definition).model_dump(mode="json", exclude_none=True)
    if repo.get_by_name(body.name) is not None:
        raise conflict
    try:
        rule = repo.create(
            name=body.name, description=body.description, enabled=body.enabled, definition=definition,
        )
    except IntegrityError:
        db.rollback()
        raise conflict
    AuditService(db).log(request, "pass_rule.created", "pass_rule", rule.id,
                         {"name": rule.name, "enabled": rule.enabled, "definition": definition})
    return _to_out(rule, jobs_using_rules(db).get(rule.name, []))


@router.post("/validate")
def validate_pass_rule(body: PassRuleDefinitionIn):
    """Check a definition without saving it; ``inputs`` are the cells to fill in for a try."""
    try:
        definition = PassRuleDefinition.model_validate(body.definition)
    except ValidationError as exc:
        return {"ok": False, "error": validation_message(exc), "summary": None, "inputs": []}
    return {"ok": True, "error": None, "summary": definition.describe(), "inputs": rule_inputs(definition)}


@router.post("/try")
def try_pass_rule(body: PassRuleTryRequest, db: Session = Depends(get_session)):
    """Apply a definition to one pair of rows. Variables take their default values."""
    _parse(body.definition)
    try:
        definition = resolve_definition(body.definition, resolve_variables(db, None, None), "rule")
        return try_rule(definition, body.source, body.target)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/{rule_id}", response_model=PassRuleOut)
def get_pass_rule(rule_id: int, db: Session = Depends(get_session)):
    rule = _get(db, rule_id)
    return _to_out(rule, jobs_using_rules(db).get(rule.name, []))


@router.put("/{rule_id}", response_model=PassRuleOut)
def update_pass_rule(rule_id: int, body: PassRuleUpdate, request: Request, db: Session = Depends(get_session)):
    rule = _get(db, rule_id)
    before = {"enabled": rule.enabled, "definition": rule.definition}
    changes = body.model_dump(exclude_unset=True, exclude_none=True)
    if "definition" in changes:
        changes["definition"] = _parse(changes["definition"]).model_dump(mode="json", exclude_none=True)
    rule = PassRuleRepository(db).update(rule_id, **changes)
    AuditService(db).log(request, "pass_rule.updated", "pass_rule", rule.id, {
        "name": rule.name, "before": before, "after": {"enabled": rule.enabled, "definition": rule.definition},
    })
    return _to_out(rule, jobs_using_rules(db).get(rule.name, []))


@router.delete("/{rule_id}", status_code=204)
def delete_pass_rule(rule_id: int, request: Request, db: Session = Depends(get_session)):
    rule = _get(db, rule_id)
    name, jobs = rule.name, jobs_using_rules(db).get(rule.name, [])
    if jobs:
        raise HTTPException(
            status_code=409,
            detail=f"'{name}' is attached to {len(jobs)} job(s): {', '.join(jobs)}. "
                   "Detach it there first, or turn the rule off.",
        )
    PassRuleRepository(db).delete(rule_id)
    AuditService(db).log(request, "pass_rule.deleted", "pass_rule", rule_id, {"name": name})
