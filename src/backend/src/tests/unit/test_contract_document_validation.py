"""Checking a contract file before it is committed (POST /api/data-contracts/validate).

The file is checked as an upload would take it and against the active compliance
policies for data contracts, seen as the contract would be once imported. A
blocking failure makes it invalid; nothing is written.
"""
import uuid

from sqlalchemy.orm import Session

from src.controller.contract_validation import validate_contract_document
from src.db_models.compliance import CompliancePolicyDb
from src.db_models.data_contracts import DataContractDb
from src.db_models.teams import TeamDb


def _doc(**extra):
    return {"apiVersion": "v3.1.0", "kind": "DataContract", "id": "urn:contracts:sell-out",
            "name": "sell_out", "version": "1.0.0", "status": "draft",
            "description": {"purpose": "Sell-out volumes per outlet"}, **extra}


def _policy(db, rule, severity="high", active=True, name=None):
    db.add(CompliancePolicyDb(id=str(uuid.uuid4()), name=name or rule[:40], rule=rule,
                              severity=severity, is_active=active))
    db.flush()


def test_a_contract_meeting_the_policies_is_valid(db_session: Session):
    _policy(db_session, "MATCH (c:data_contract) ASSERT c.name MATCHES '^[a-z][a-z0-9_]*$'")
    _policy(db_session, "MATCH (c:data_contract) ASSERT HAS_TAG('sales')")

    out = validate_contract_document(db_session, _doc(tags=["sales"]))

    assert out["valid"] and out["errors"] == []
    assert [p["status"] for p in out["policies"]] == ["passed", "passed"]


def test_a_failed_blocking_policy_makes_it_invalid_with_the_policy_message(db_session: Session):
    db_session.add(CompliancePolicyDb(id=str(uuid.uuid4()), name="Owner required", severity="critical",
                                      rule="MATCH (c:data_contract) ASSERT c.has_owner = true",
                                      failure_message="Every contract needs an owner team"))
    db_session.flush()

    out = validate_contract_document(db_session, _doc())

    assert not out["valid"]
    (policy,) = out["policies"]
    assert policy["status"] == "failed" and policy["message"].startswith("Every contract needs an owner team")


def test_an_existing_team_is_the_owner(db_session: Session):
    db_session.add(TeamDb(id=str(uuid.uuid4()), name="sales-data", created_by="t", updated_by="t"))
    _policy(db_session, "MATCH (c:data_contract) ASSERT c.has_owner = true")

    assert validate_contract_document(db_session, _doc(
        customProperties=[{"property": "ontosOwnerTeam", "value": "sales-data"}]))["valid"]
    # owner (upload's legacy spelling) names the team too, though the ODCS schema doesn't know it
    legacy = validate_contract_document(db_session, _doc(owner="sales-data"))
    assert [p["status"] for p in legacy["policies"]] == ["passed"]
    assert any("'owner' was unexpected" in e for e in legacy["errors"])
    # team.name lists the members' team; upload doesn't take it as the owner team
    assert not validate_contract_document(db_session, _doc(team={"name": "sales-data"}))["valid"]
    unknown = validate_contract_document(db_session, _doc(owner="nobody"))
    assert not unknown["valid"] and unknown["warnings"] == ["Team 'nobody' does not exist in Ontos"]


def test_low_severity_inactive_and_other_entity_policies_dont_block(db_session: Session):
    _policy(db_session, "MATCH (c:data_contract) ASSERT HAS_TAG('nice-to-have')", severity="low")
    _policy(db_session, "MATCH (c:data_contract) ASSERT HAS_TAG('never')", active=False)
    _policy(db_session, "MATCH (p:data_product) ASSERT HAS_TAG('never')")
    _policy(db_session, "MATCH (c:data_contract) WHERE HAS_TAG('pii') ASSERT c.has_owner = true")

    out = validate_contract_document(db_session, _doc())

    assert out["valid"]
    assert [(p["severity"], p["status"]) for p in out["policies"]] == [("low", "failed")]


def test_upload_level_errors(db_session: Session):
    out = validate_contract_document(db_session, _doc(apiVersion="v9.9.9", version="next"))

    assert not out["valid"]
    assert any("9.9.9" in e for e in out["errors"])
    assert "version 'next' is not a semantic version (MAJOR.MINOR.PATCH)" in out["errors"]
    assert not validate_contract_document(db_session, {"kind": "DataProduct", "name": "x"})["valid"]


def test_nothing_is_written(db_session: Session):
    before = db_session.query(DataContractDb).count()

    validate_contract_document(db_session, _doc())

    assert db_session.query(DataContractDb).count() == before


def test_maturity_policies_are_not_checked_at_commit(db_session: Session):
    db_session.add(CompliancePolicyDb(id=str(uuid.uuid4()), name="[Maturity L5] Entity is certified",
                                      category="Maturity", severity="high",
                                      rule="ASSERT obj.effective_certification >= 1"))
    db_session.flush()

    out = validate_contract_document(db_session, _doc())

    assert out["valid"] and out["policies"] == []
