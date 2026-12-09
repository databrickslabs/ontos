"""Check an ODCS contract document before it is committed, without importing it.

A pre-commit hook or a pull-request pipeline in a contracts repository sends the
file; the answer says whether Ontos would accept it and whether it meets the
app's active compliance policies. Nothing is written.

The policies see the contract as they would once it is imported (the fields of
``entity_dict_builder.build_data_contract_dicts``), derived from the document:
tags, domain, owner team and its owners, description, schema and quality counts.
A rule that needs the stored contract (an LLM check) is reported as skipped.
Maturity policies (category Maturity: certification, lineage, linked terms) measure
how far an entity has come, not whether a file may be committed; they are left out.
"""
import copy
import re
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from src.common.compliance_dsl import Evaluator, evaluate_rule_on_object, parse_rule
from src.common.compliance_entities import normalize_match_type
from src.common.entity_kind import classify_import_entity
from src.common.api_errors import CodedValueError
from src.common.logging import get_logger
from src.common.odcs_api_version import checked_api_version
from src.common.odcs_validation import get_odcs_validation_errors
from src.db_models.compliance import CompliancePolicyDb
from src.utils.contract_owner_team import pop_owner_team

logger = get_logger(__name__)

SEMVER = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")
# A failed policy of these severities is reported but doesn't make the file invalid
NON_BLOCKING_SEVERITIES = {"info", "low"}
# Policies of these categories describe maturity levels, not what a new file needs
NOT_CHECKED_CATEGORIES = {"maturity"}


def _owner_team_name(document: Dict[str, Any]) -> Optional[str]:
    """The owner team the document names, as upload reads it: ``ontosOwnerTeam``, else ``owner``."""
    props = document.get("customProperties")
    if isinstance(props, dict) and props.get("ontosOwnerTeam"):
        value = props["ontosOwnerTeam"]
        return value.get("name") if isinstance(value, dict) else str(value)
    for entry in props if isinstance(props, list) else []:
        if isinstance(entry, dict) and entry.get("property") == "ontosOwnerTeam" and entry.get("value"):
            value = entry["value"]
            return value.get("name") if isinstance(value, dict) else str(value)
    return document.get("owner") if isinstance(document.get("owner"), str) else None


def _team_members(document: Dict[str, Any]) -> List[Dict[str, Any]]:
    team = document.get("team")
    members = team.get("members") if isinstance(team, dict) else team
    return [m for m in members or [] if isinstance(m, dict)]


def contract_rule_object(db: Session, document: Dict[str, Any]) -> Dict[str, Any]:
    """The contract as compliance rules would see it once imported."""
    from src.repositories.teams_repository import team_repo

    doc = copy.deepcopy(document)
    description = doc.get("description")
    if isinstance(description, str):
        description = {"purpose": description}
    description = description if isinstance(description, dict) else {}
    tags = [t for t in doc.get("tags") or [] if isinstance(t, str)]
    team_name = _owner_team_name(doc)
    owner_team_id = pop_owner_team(db, doc)
    if not owner_team_id and team_name:
        team = team_repo.get_by_name(db, name=team_name)
        owner_team_id = str(team.id) if team else None
    schema = [s for s in doc.get("schema") or [] if isinstance(s, dict)]
    quality = [q for s in schema for q in (s.get("quality") or [])]
    quality += [q for s in schema for p in (s.get("properties") or []) if isinstance(p, dict)
                for q in (p.get("quality") or [])]
    domain = doc.get("domain") if isinstance(doc.get("domain"), str) else None
    return {
        "type": "data_contract",
        "entity_type": "DataContract",
        "id": doc.get("id"),
        "name": doc.get("name"),
        "version": doc.get("version"),
        "status": doc.get("status"),
        "kind": doc.get("kind"),
        "api_version": doc.get("apiVersion"),
        "tenant": doc.get("tenant"),
        "description": description.get("purpose"),
        "description_purpose": description.get("purpose"),
        "description_usage": description.get("usage"),
        "description_limitations": description.get("limitations"),
        "has_description": bool(description.get("purpose") or description.get("usage")),
        "has_purpose": bool(description.get("purpose")),
        "tags": {t: True for t in tags},
        "tag_count": len(tags),
        "has_tags": bool(tags),
        "domain": domain,
        "domain_name": domain,
        "owner": owner_team_id,
        "owner_team_id": owner_team_id,
        "owner_team_name": team_name,
        "has_owner": bool(owner_team_id),
        "owner_emails": [m.get("username") or m.get("email") for m in _team_members(doc)
                         if "owner" in str(m.get("role") or "").lower()
                         and (m.get("username") or m.get("email"))],
        "schema_object_count": len(schema),
        "quality_check_count": len(quality),
        "has_quality_checks": bool(quality),
        "certification_level": 0,
        "is_certified": False,
        "publication_scope": "none",
        "is_published": False,
    }


def _check_policy(policy: CompliancePolicyDb, obj: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The outcome of one policy for the contract, or None when it doesn't apply."""
    outcome = {"id": policy.id, "slug": policy.slug, "name": policy.name, "severity": policy.severity}
    if "LLM_CHECK" in (policy.rule or ""):
        return {**outcome, "status": "skipped", "message": "Needs the imported contract (LLM check)"}
    try:
        parsed = parse_rule(policy.rule, source=f"policy {policy.id}")
    except ValueError as e:
        return {**outcome, "status": "error", "message": f"The rule does not parse: {e}"}
    if normalize_match_type(parsed.get("match_type") or "") not in ("", "object", normalize_match_type("data_contract")):
        return None
    where = parsed.get("where_clause")
    try:
        if where is not None and not Evaluator(obj).evaluate(where):
            return None
        passed, message = evaluate_rule_on_object(policy.rule, obj)
    except Exception:
        logger.warning("Policy %s could not be evaluated on a contract document", policy.id, exc_info=True)
        return {**outcome, "status": "error", "message": "The rule could not be evaluated on this contract"}
    if passed:
        return {**outcome, "status": "passed", "message": message}
    return {**outcome, "status": "failed",
            "message": f"{policy.failure_message}\n\nTechnical: {message}" if policy.failure_message else message}


def validate_contract_document(db: Session, document: Any) -> Dict[str, Any]:
    """Whether Ontos would import ``document`` and whether it meets the active policies.

    ``valid`` is false on an error (not a contract, an apiVersion Ontos doesn't
    support, an ODCS schema violation, a version that isn't semantic) or a failed
    policy whose severity blocks (anything but info and low).
    """
    errors: List[str] = []
    if not isinstance(document, dict) or classify_import_entity(document) != "contract":
        return {"valid": False, "errors": ["Not an ODCS data contract (expected kind: DataContract)"],
                "warnings": [], "policies": [], "contract": None}
    try:
        checked_api_version(document.get("apiVersion") or document.get("api_version") or "v3.1.0")
    except CodedValueError as e:
        errors.append(str(e))
    errors += get_odcs_validation_errors(document)
    version = str(document.get("version") or "")
    if not SEMVER.match(version):
        errors.append(f"version {version!r} is not a semantic version (MAJOR.MINOR.PATCH)")
    obj = contract_rule_object(db, document)
    warnings = []
    if obj["owner_team_name"] and not obj["owner_team_id"]:
        warnings.append(f"Team {obj['owner_team_name']!r} does not exist in Ontos")
    policies = []
    active = db.query(CompliancePolicyDb).filter(CompliancePolicyDb.is_active.is_(True)).order_by(
        CompliancePolicyDb.name).all()
    for policy in active:
        if str(policy.category or "").lower() in NOT_CHECKED_CATEGORIES:
            continue
        outcome = _check_policy(policy, obj)
        if outcome is not None:
            policies.append(outcome)
    blocking = [p for p in policies if p["status"] == "failed"
                and str(p.get("severity") or "").lower() not in NON_BLOCKING_SEVERITIES]
    return {
        "valid": not errors and not blocking,
        "errors": errors,
        "warnings": warnings,
        "policies": policies,
        "contract": {"id": document.get("id"), "name": document.get("name"), "version": version},
    }
