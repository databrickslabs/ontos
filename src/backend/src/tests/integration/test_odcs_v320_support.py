"""ODCS v3.2.0 support: version-aware export/round-trip + in-app upgrade.

These tests exercise the manager layer directly against the (SQLite) test
session, so they do not depend on the HTTP/audit app-state wiring. They prove:

- A: v3.2.0 constructs (context, vector logicalTypeOptions, semanticType) are
     exported and validate against the v3.2.0 schema.
- B: a contract stored at an older apiVersion exports WITHOUT any v3.2.0-only
     fields and validates against that older version's schema (no field bleed).
- C: upgrade_contract_version produces a new draft in the same version family,
     bumps the apiVersion, and preserves the v3.2.0 data.
"""
from pathlib import Path

import pytest

from src.controller.data_contracts_manager import DataContractsManager
from src.common import odcs_versions
from src.common.odcs_validation import validate_odcs_contract
from src.db_models.data_contracts import (
    DataContractDb, SchemaObjectDb, SchemaPropertyDb,
    DataContractContextDb, DataContractContextVerifiedStatementDb,
    DataContractContextConstraintDb,
)


@pytest.fixture
def manager(tmp_path, monkeypatch):
    mgr = DataContractsManager(data_dir=tmp_path)
    # Isolate from the search-index backend (not configured in unit tests).
    monkeypatch.setattr(mgr, "_update_search_index", lambda *a, **k: None)
    return mgr


def _make_contract(db, api_version="v3.2.0"):
    """Create a contract with a vector property, semanticType and context."""
    c = DataContractDb(
        name="cust", version="1.0.0", status="draft", api_version=api_version,
        kind="DataContract", version_family_id=None,
    )
    db.add(c)
    db.flush()

    so = SchemaObjectDb(contract_id=c.id, name="customers", logical_type="object")
    db.add(so)
    db.flush()

    prop = SchemaPropertyDb(
        object_id=so.id, name="embedding", logical_type="vector",
        logical_type_options_json=(
            '{"dimensions": 768, "elementType": "float32", "distanceMetric": "cosine"}'),
        semantic_type="dimension",
    )
    db.add(prop)

    # schema-object-level context
    so_ctx = DataContractContextDb(schema_object_id=so.id, instructions="Treat as PII.")
    db.add(so_ctx)
    db.flush()
    db.add(DataContractContextVerifiedStatementDb(
        context_id=so_ctx.id, question="Is it deduplicated?", answer="Yes", position=0,
    ))

    # contract-level context
    c_ctx = DataContractContextDb(contract_id=c.id, instructions="Use for churn only.")
    db.add(c_ctx)
    db.flush()
    db.add(DataContractContextConstraintDb(
        context_id=c_ctx.id, constraint="Do not join to marketing_events.", position=0,
    ))

    db.commit()
    db.refresh(c)
    return c


def test_export_v320_includes_new_constructs_and_validates(manager, db_session):
    contract = _make_contract(db_session, api_version="v3.2.0")

    odcs = manager.build_odcs_from_db(contract, db_session)

    assert odcs["apiVersion"] == "v3.2.0"
    # contract-level context
    assert odcs.get("context", {}).get("instructions") == "Use for churn only."
    assert odcs["context"]["constraints"][0]["constraint"] == "Do not join to marketing_events."
    # schema-object-level context
    schema0 = odcs["schema"][0]
    assert schema0["context"]["instructions"] == "Treat as PII."
    assert schema0["context"]["verifiedStatements"][0]["question"] == "Is it deduplicated?"
    # vector property + nested logicalTypeOptions + semanticType
    prop0 = schema0["properties"][0]
    assert prop0["logicalType"] == "vector"
    assert prop0["logicalTypeOptions"]["dimensions"] == 768
    assert prop0["semanticType"] == "dimension"

    # Requirement A: the exported document validates against the v3.2.0 schema.
    validate_odcs_contract(odcs, strict=True)


@pytest.mark.parametrize("api_version", ["v3.0.1", "v3.0.2", "v3.1.0"])
def test_downlevel_export_omits_v320_fields_and_validates(manager, db_session, api_version):
    # Build with v3.2.0 data, then store at an older apiVersion (simulates a
    # contract that must round-trip down-level).
    contract = _make_contract(db_session, api_version=api_version)

    odcs = manager.build_odcs_from_db(contract, db_session)

    assert odcs["apiVersion"] == api_version
    # Requirement B: no v3.2.0-only field bleeds into an older-version export.
    assert "context" not in odcs
    schema0 = odcs["schema"][0]
    assert "context" not in schema0
    prop0 = schema0["properties"][0]
    assert prop0["logicalType"] != "vector"        # degraded, not emitted as vector
    assert "semanticType" not in prop0
    assert "logicalTypeOptions" not in prop0        # vector options dropped down-level

    # Validates against the OLDER version's own schema.
    validate_odcs_contract(odcs, strict=True)


def test_upgrade_creates_new_draft_in_same_family_preserving_data(manager, db_session):
    source = _make_contract(db_session, api_version="v3.1.0")
    source_family = source.version_family_id

    upgraded = manager.upgrade_contract_version(
        db_session, contract_id=source.id, target_api_version="v3.2.0",
        current_user="tester", version_bump="minor",
    )

    # Requirement C: new draft, same family, lineage, bumped version + apiVersion.
    assert upgraded.id != source.id
    assert upgraded.status == "draft"
    assert upgraded.api_version == "v3.2.0"
    assert upgraded.version == "1.1.0"
    assert upgraded.version_family_id == source_family
    assert upgraded.parent_contract_id == source.id

    # v3.2.0 data preserved through the clone, and now exportable at v3.2.0.
    odcs = manager.build_odcs_from_db(upgraded, db_session)
    assert odcs["context"]["instructions"] == "Use for churn only."
    prop0 = odcs["schema"][0]["properties"][0]
    assert prop0["logicalType"] == "vector"
    assert prop0["semanticType"] == "dimension"
    assert odcs["schema"][0]["context"]["instructions"] == "Treat as PII."
    validate_odcs_contract(odcs, strict=True)


def test_validator_selects_schema_by_apiversion():
    # A vector property is only valid at v3.2.0.
    doc = {
        "id": "x", "kind": "DataContract", "apiVersion": "v3.2.0", "version": "1.0.0",
        "status": "draft", "name": "n",
        "schema": [{"name": "t", "properties": [
            {"name": "e", "logicalType": "vector", "logicalTypeOptions": {"dimensions": 3}}
        ]}],
    }
    assert validate_odcs_contract(doc, strict=False, api_version="v3.2.0") is True
    # The same doc is invalid under the v3.0.2 schema (no vector type there).
    assert validate_odcs_contract(doc, strict=False, api_version="v3.0.2") is False


def test_upgrade_rejects_non_upgrade_target(manager, db_session):
    source = _make_contract(db_session, api_version="v3.2.0")
    with pytest.raises(ValueError):
        manager.upgrade_contract_version(
            db_session, contract_id=source.id, target_api_version="v3.0.1",
            current_user="tester",
        )


def test_upgrade_avoids_version_collision_in_family(manager, db_session):
    source = _make_contract(db_session, api_version="v3.1.0")
    # A sibling already occupies the default minor-bump target (1.1.0).
    sibling = DataContractDb(
        name="cust", version="1.1.0", status="active", api_version="v3.1.0",
        kind="DataContract", version_family_id=source.version_family_id,
    )
    db_session.add(sibling)
    db_session.commit()

    upgraded = manager.upgrade_contract_version(
        db_session, contract_id=source.id, target_api_version="v3.2.0",
        current_user="tester", version_bump="minor",
    )
    # 1.1.0 is taken, so the next free patch is chosen.
    assert upgraded.version == "1.1.1"
    assert upgraded.api_version == "v3.2.0"


def test_datacontractread_surfaces_context_from_orm():
    # Requirement #2: context must round-trip back to the UI, not only to raw export.
    from src.models.data_contracts_api import context_orm_to_odcs, DataContractRead

    class _VS:
        stable_id = None; question = "Deduped?"; answer = "Yes"
        tags_json = None; authoritative_definitions_json = None; custom_properties_json = None

    class _Ctx:
        instructions = "Use for churn only."
        verified_statements = [_VS()]
        constraints = []

    odcs = context_orm_to_odcs(_Ctx())
    assert odcs["instructions"] == "Use for churn only."
    assert odcs["verifiedStatements"][0] == {"question": "Deduped?", "answer": "Yes"}

    # The read model's before-validator accepts the ORM row and the dict alike.
    read = DataContractRead(id="c", name="n", version="1.0.0", status="draft", context=_Ctx())
    assert read.context["instructions"] == "Use for churn only."
    assert context_orm_to_odcs(None) is None


def _v320_document(name):
    return {
        "id": name, "kind": "DataContract", "apiVersion": "v3.2.0", "version": "1.0.0",
        "status": "draft", "name": name,
        "schema": [{"name": "docs", "logicalType": "object", "properties": [
            {"name": "embedding", "logicalType": "vector", "semanticType": "dimension",
             "logicalTypeOptions": {"dimensions": 768, "elementType": "float32",
                                    "distanceMetric": "cosine", "normalized": True}},
            {"name": "attributes", "logicalType": "map",
             "map": {"key": {"logicalType": "string"}, "value": {"logicalType": "integer"}}},
        ]}],
    }


def test_an_import_keeps_vector_options_map_and_semantic_type(manager, db_session):
    """A v3.2.0 file's vector options, map key/value and semanticType survive the import:
    the export writes them back where ODCS has them and validates."""
    created = manager.create_from_upload(
        db=db_session, parsed_odcs=_v320_document("v320-import"), current_user="alice",
    )
    db_session.expire_all()
    odcs = manager.build_odcs_from_db(db_session.get(DataContractDb, created.id), db_session)

    embedding, attributes = odcs["schema"][0]["properties"]
    assert embedding["logicalTypeOptions"] == {
        "dimensions": 768, "elementType": "float32", "distanceMetric": "cosine", "normalized": True}
    assert embedding["semanticType"] == "dimension"
    assert attributes["map"] == {
        "key": {"logicalType": "string"}, "value": {"logicalType": "integer"}}
    assert "logicalTypeOptions" not in attributes
    validate_odcs_contract(odcs, strict=True)


def test_an_invalid_vector_option_is_not_exported_as_odcs(manager, db_session):
    """A distanceMetric outside the ODCS enum travels as an ontos.* custom property."""
    doc = _v320_document("v320-bad-metric")
    doc["schema"][0]["properties"][0]["logicalTypeOptions"]["distanceMetric"] = "jaccard"
    created = manager.create_from_upload(db=db_session, parsed_odcs=doc, current_user="alice")
    db_session.expire_all()
    odcs = manager.build_odcs_from_db(db_session.get(DataContractDb, created.id), db_session)

    embedding = odcs["schema"][0]["properties"][0]
    assert "distanceMetric" not in embedding["logicalTypeOptions"]
    assert {"property": "ontos.distanceMetric", "value": "jaccard"} in embedding["customProperties"]
    validate_odcs_contract(odcs, strict=True)


def _contract_with_context(db):
    c = DataContractDb(name="ctx", version="1.0.0", status="draft", api_version="v3.2.0",
                       kind="DataContract")
    db.add(c)
    db.flush()
    ctx = DataContractContextDb(contract_id=c.id, instructions="Use for churn only.")
    db.add(ctx)
    db.flush()
    db.add(DataContractContextConstraintDb(
        context_id=ctx.id, constraint="No PII export.", position=0))
    db.commit()
    return c


def _contract_contexts(db, contract_id):
    return (db.query(DataContractContextDb)
            .filter(DataContractContextDb.contract_id == contract_id).all())


def test_an_empty_context_clears_the_stored_one(manager, db_session):
    """The wizard sends ``context: {}`` when the user cleared every field (#850 review)."""
    c = _contract_with_context(db_session)

    manager.update_contract_with_relations(db_session, c.id, {"context": {}})

    db_session.expire_all()
    assert _contract_contexts(db_session, c.id) == []
    assert db_session.query(DataContractContextConstraintDb).count() == 0


def test_an_update_without_context_keeps_the_stored_one(manager, db_session):
    c = _contract_with_context(db_session)

    manager.update_contract_with_relations(db_session, c.id, {"description": {"usage": "x"}})

    db_session.expire_all()
    assert [x.instructions for x in _contract_contexts(db_session, c.id)] == ["Use for churn only."]


def _contract_with_schema_context(db):
    c = DataContractDb(name="sctx", version="1.0.0", status="draft", api_version="v3.2.0",
                       kind="DataContract")
    db.add(c)
    db.flush()
    so = SchemaObjectDb(contract_id=c.id, name="customers", logical_type="object")
    db.add(so)
    db.flush()
    db.add(SchemaPropertyDb(object_id=so.id, name="id", logical_type="string"))
    ctx = DataContractContextDb(schema_object_id=so.id, instructions="Treat as PII.")
    db.add(ctx)
    db.flush()
    db.add(DataContractContextConstraintDb(context_id=ctx.id, constraint="No export.", position=0))
    db.commit()
    return c


def _schema_contexts(db, contract_id):
    return (db.query(DataContractContextDb)
            .join(SchemaObjectDb, SchemaObjectDb.id == DataContractContextDb.schema_object_id)
            .filter(SchemaObjectDb.contract_id == contract_id).all())


_PROPS = [{"name": "id", "logicalType": "string"}]


def test_a_schema_object_context_is_kept_when_the_save_does_not_send_one(manager, db_session):
    c = _contract_with_schema_context(db_session)

    manager.update_contract_with_relations(
        db_session, c.id, {"schema": [{"name": "customers", "properties": _PROPS}]})

    db_session.expire_all()
    assert [x.instructions for x in _schema_contexts(db_session, c.id)] == ["Treat as PII."]


def test_an_empty_schema_object_context_clears_it(manager, db_session):
    """Isaac: ``{}`` on a schema object clears it, as at contract level."""
    c = _contract_with_schema_context(db_session)

    manager.update_contract_with_relations(
        db_session, c.id, {"schema": [{"name": "customers", "properties": _PROPS, "context": {}}]})

    db_session.expire_all()
    assert _schema_contexts(db_session, c.id) == []
    assert db_session.query(DataContractContextDb).count() == 0
    assert db_session.query(DataContractContextConstraintDb).count() == 0


def test_a_schema_object_context_sent_without_properties_is_saved(manager, db_session):
    """Isaac: the metadata-only branch (no properties) applies a sent context."""
    c = _contract_with_schema_context(db_session)

    manager.update_contract_with_relations(
        db_session, c.id,
        {"schema": [{"name": "customers", "context": {"instructions": "Mask emails."}}]})

    db_session.expire_all()
    assert [x.instructions for x in _schema_contexts(db_session, c.id)] == ["Mask emails."]
    assert db_session.query(DataContractContextConstraintDb).count() == 0


def test_a_removed_schema_object_leaves_no_context_rows(manager, db_session):
    """Isaac: the schema object's context goes with it on any engine."""
    c = _contract_with_schema_context(db_session)

    manager.update_contract_with_relations(
        db_session, c.id, {"schema": [{"name": "orders", "properties": _PROPS}]})

    db_session.expire_all()
    assert db_session.query(DataContractContextDb).count() == 0
    assert db_session.query(DataContractContextConstraintDb).count() == 0


# --- Upgrades of v3.0.x library rules (wagnercsantos's review, 2026-12-16) ---

from src.common.odcs_validation import get_odcs_validation_errors  # noqa: E402
from src.controller.data_contracts_manager import (  # noqa: E402
    ContractNotFoundError, OdcsUpgradeInvalidError, OdcsUpgradeNotNewerError,
    OdcsVersionUnsupportedError,
)
from src.db_models.data_contracts import DataQualityCheckDb  # noqa: E402
from src.utils.odcs_quality_operators import (  # noqa: E402
    LEGACY_LIBRARY_RULES, ODCS_LIBRARY_METRICS, library_metric,
)


def _contract_with_rules(db, rules, api_version="v3.0.2"):
    """A contract whose one table has a library check per rule (`mustBe: 0`)."""
    c = DataContractDb(
        name="orders", version="1.0.0", status="draft", api_version=api_version,
        kind="DataContract",
    )
    db.add(c)
    db.flush()
    so = SchemaObjectDb(contract_id=c.id, name="orders", logical_type="object")
    db.add(so)
    db.flush()
    for rule in rules:
        db.add(DataQualityCheckDb(object_id=so.id, type="library", rule=rule, must_be="0"))
    db.commit()
    db.refresh(c)
    return c


def _family(db, contract):
    family = contract.version_family_id or contract.id
    return db.query(DataContractDb).filter(DataContractDb.version_family_id == family).all()


def test_the_v32_schema_refuses_a_legacy_rule_name_as_metric():
    """The probe: `metric: nullCheck` fails v3.2.0, `metric: nullValues` passes."""
    def doc(metric):
        return {
            "id": "x", "kind": "DataContract", "apiVersion": "v3.2.0", "version": "1.0.0",
            "status": "draft", "name": "n",
            "schema": [{"name": "t", "quality": [
                {"type": "library", "metric": metric, "mustBe": 0},
            ]}],
        }

    assert get_odcs_validation_errors(doc("nullCheck"), api_version="v3.2.0")
    assert get_odcs_validation_errors(doc("nullValues"), api_version="v3.2.0") == []


def test_every_legacy_rule_name_maps_to_a_v32_metric():
    # the alias table of the quality rule model (#1101), which also has the
    # names of the Ontos demo data and of DQX check functions
    assert {"nullCheck", "nullCount", "duplicateCount", "validValues"} <= set(LEGACY_LIBRARY_RULES)
    assert set(LEGACY_LIBRARY_RULES.values()) <= set(ODCS_LIBRARY_METRICS)
    assert library_metric("nullCheck") == "nullValues"
    assert library_metric("NULLVALUES") == "nullValues"
    assert library_metric("myOwnRule") == "myOwnRule"


def test_an_upgraded_v30_contract_exports_its_rules_as_v32_metrics(manager, db_session):
    source = _contract_with_rules(db_session, list(LEGACY_LIBRARY_RULES))
    source_doc = manager.build_odcs_from_db(source, db_session, for_export=True)
    assert get_odcs_validation_errors(source_doc) == []

    upgraded = manager.upgrade_contract_version(
        db_session, contract_id=source.id, target_api_version="v3.2.0", current_user="tester",
    )

    odcs = manager.build_odcs_from_db(upgraded, db_session, for_export=True)
    assert sorted(q["metric"] for q in odcs["schema"][0]["quality"]) == sorted(
        LEGACY_LIBRARY_RULES.values())
    assert get_odcs_validation_errors(odcs, api_version="v3.2.0") == []
    # Stored as the metrics too; the source keeps its v3.0.x names
    upgraded_checks = db_session.query(DataQualityCheckDb).filter(
        DataQualityCheckDb.object_id == upgraded.schema_objects[0].id).all()
    assert {q.rule for q in upgraded_checks} == set(LEGACY_LIBRARY_RULES.values())
    assert all(q.metric == q.rule for q in upgraded_checks)
    db_session.refresh(source)
    assert sorted(q.rule for q in source.schema_objects[0].quality_checks) == sorted(
        LEGACY_LIBRARY_RULES)


def test_a_v31_export_writes_a_legacy_rule_name_as_its_metric(manager, db_session):
    """The demo contracts are v3.1.0 with `rule: nullCount` / `duplicateCount`."""
    c = _contract_with_rules(db_session, ["nullCount", "duplicateCount"], api_version="v3.1.0")

    odcs = manager.build_odcs_from_db(c, db_session, for_export=True)

    assert [q["metric"] for q in odcs["schema"][0]["quality"]] == [
        "nullValues", "duplicateValues"]
    assert get_odcs_validation_errors(odcs) == []


def test_an_upgrade_that_would_not_validate_is_refused_and_stores_nothing(
        manager, db_session, monkeypatch):
    source = _contract_with_rules(db_session, ["nullCheck", "freshnessCheck"])
    # The test session's rollback ends the test's own transaction, so the
    # refusal is checked before it: the copy was flushed, never committed
    seen = {}
    commits = []
    monkeypatch.setattr(db_session, "commit", lambda: commits.append(1))

    def rollback():
        seen["family"] = sorted(c.version for c in _family(db_session, source))

    monkeypatch.setattr(db_session, "rollback", rollback)

    with pytest.raises(OdcsUpgradeInvalidError) as refused:
        manager.upgrade_contract_version(
            db_session, contract_id=source.id, target_api_version="v3.2.0",
            current_user="tester",
        )

    assert refused.value.code == "odcs_upgrade_invalid"
    assert refused.value.params["targetVersion"] == "v3.2.0"
    assert refused.value.params["count"] >= 1
    assert "freshnessCheck" in refused.value.params["firstError"]
    assert commits == []
    assert seen["family"] == ["1.0.0", "1.1.0"]  # rolled back with the copy in it


def test_an_upgrade_commits_once(manager, db_session, monkeypatch):
    source = _contract_with_rules(db_session, ["nullCheck"])
    commits = []
    real_commit = db_session.commit
    monkeypatch.setattr(db_session, "commit", lambda: (commits.append(1), real_commit())[1])

    manager.upgrade_contract_version(
        db_session, contract_id=source.id, target_api_version="v3.2.0", current_user="tester",
    )

    assert len(commits) == 1


def test_the_upgrade_refusals_are_coded(manager, db_session):
    with pytest.raises(ContractNotFoundError) as missing:
        manager.upgrade_contract_version(
            db_session, contract_id="nope", target_api_version="v3.2.0")
    assert (missing.value.code, missing.value.params) == (
        "contract_not_found", {"contractId": "nope"})

    source = _contract_with_rules(db_session, [], api_version="v3.1.0")
    with pytest.raises(OdcsVersionUnsupportedError) as unsupported:
        manager.upgrade_contract_version(
            db_session, contract_id=source.id, target_api_version="v9.0.0")
    assert unsupported.value.params["targetVersion"] == "v9.0.0"

    with pytest.raises(OdcsUpgradeNotNewerError) as older:
        manager.upgrade_contract_version(
            db_session, contract_id=source.id, target_api_version="v3.0.2")
    assert older.value.params == {
        "targetVersion": "v3.0.2", "currentVersion": "v3.1.0", "validTargets": "v3.2.0"}


def test_the_upgrade_route_answers_coded_errors(client, db_session):
    missing = client.post("/api/data-contracts/nope/upgrade", json={"targetApiVersion": "v3.2.0"})
    assert missing.status_code == 404
    assert missing.json()["detail"]["code"] == "contract_not_found"

    source = _contract_with_rules(db_session, ["freshnessCheck"])
    no_target = client.post(f"/api/data-contracts/{source.id}/upgrade", json={})
    assert no_target.status_code == 400
    assert no_target.json()["detail"]["code"] == "odcs_upgrade_target_required"

    ok_source = _contract_with_rules(db_session, ["nullCheck"])
    ok = client.post(
        f"/api/data-contracts/{ok_source.id}/upgrade", json={"targetApiVersion": "v3.2.0"})
    assert ok.status_code == 201, ok.text
    assert ok.json()["apiVersion"] == "v3.2.0"

    # Last: its rollback ends the test's transaction
    invalid = client.post(
        f"/api/data-contracts/{source.id}/upgrade", json={"targetApiVersion": "v3.2.0"})
    assert invalid.status_code == 400
    detail = invalid.json()["detail"]
    assert detail["code"] == "odcs_upgrade_invalid"
    assert detail["params"]["targetVersion"] == "v3.2.0"



# --- The gate refuses only the errors an upgrade introduces (Lars, 2026-12-16) ---

from src.common.odcs_validation import get_odcs_validation_issues  # noqa: E402


def _demo_style_contract(db, rules=()):
    """Like the retail demo's v3.1.0 contracts: a `decimal` logical type, which
    no ODCS version allows, so its own export already fails its schema."""
    c = _contract_with_rules(db, list(rules), api_version="v3.1.0")
    db.add(SchemaPropertyDb(object_id=c.schema_objects[0].id, name="price", logical_type="decimal"))
    db.commit()
    db.refresh(c)
    return c


def test_an_error_keys_the_same_against_each_versions_schema(manager, db_session):
    """The enum message lists the allowed values of its version; the key doesn't."""
    doc = manager.build_odcs_from_db(_demo_style_contract(db_session), db_session, for_export=True)

    v31 = get_odcs_validation_issues(doc, api_version="v3.1.0")
    v32 = get_odcs_validation_issues(doc, api_version="v3.2.0")

    assert len(v31) == len(v32) == 1
    assert v31[0][0] == v32[0][0]
    assert "decimal" in v32[0][1]
    assert v31[0][1] != v32[0][1]  # v3.2.0 lists 'vector'


def test_a_demo_style_contract_with_a_preexisting_error_upgrades_with_a_warning(
        manager, db_session):
    source = _demo_style_contract(db_session, ["nullCount"])
    source_doc = manager.build_odcs_from_db(source, db_session, for_export=True)
    assert len(get_odcs_validation_errors(source_doc)) == 1

    warnings = []
    upgraded = manager.upgrade_contract_version(
        db_session, contract_id=source.id, target_api_version="v3.2.0",
        current_user="tester", warnings=warnings,
    )

    assert upgraded.api_version == "v3.2.0"
    assert upgraded.status == "draft"
    assert [w["code"] for w in warnings] == ["odcs_upgrade_preexisting_errors"]
    params = warnings[0]["params"]
    assert params["targetVersion"] == "v3.2.0"
    assert params["currentVersion"] == "v3.1.0"
    assert params["count"] == 1
    assert "decimal" in params["firstError"]


def test_an_upgrade_of_a_valid_contract_has_no_warning(manager, db_session):
    source = _contract_with_rules(db_session, ["nullCheck"])
    warnings = []

    manager.upgrade_contract_version(
        db_session, contract_id=source.id, target_api_version="v3.2.0",
        current_user="tester", warnings=warnings,
    )

    assert warnings == []


def test_an_upgrade_that_introduces_an_error_is_refused_despite_preexisting_ones(
        manager, db_session, monkeypatch):
    """`freshnessCheck` is a valid v3.0.2 rule but no v3.2.0 metric: the upgrade
    introduces that error, and only it is counted."""
    source = _contract_with_rules(db_session, ["freshnessCheck"])
    db_session.add(SchemaPropertyDb(
        object_id=source.schema_objects[0].id, name="price", logical_type="decimal"))
    db_session.commit()
    source_doc = manager.build_odcs_from_db(source, db_session, for_export=True)
    assert [e for e in get_odcs_validation_errors(source_doc) if "freshnessCheck" in e] == []
    assert any("decimal" in e for e in get_odcs_validation_errors(source_doc))
    monkeypatch.setattr(db_session, "rollback", lambda: None)

    with pytest.raises(OdcsUpgradeInvalidError) as refused:
        manager.upgrade_contract_version(
            db_session, contract_id=source.id, target_api_version="v3.2.0",
            current_user="tester",
        )

    assert refused.value.code == "odcs_upgrade_invalid"
    assert "freshnessCheck" in refused.value.params["firstError"]
    assert all("decimal" not in str(v) for v in refused.value.params.values())


def test_the_upgrade_route_answers_the_warning(client, db_session):
    source = _demo_style_contract(db_session)

    ok = client.post(
        f"/api/data-contracts/{source.id}/upgrade", json={"targetApiVersion": "v3.2.0"})

    assert ok.status_code == 201, ok.text
    body = ok.json()
    assert body["apiVersion"] == "v3.2.0"
    assert [w["code"] for w in body["upgradeWarnings"]] == ["odcs_upgrade_preexisting_errors"]
    assert body["upgradeWarnings"][0]["params"]["count"] == 1

    valid = _contract_with_rules(db_session, ["nullCheck"])
    clean = client.post(
        f"/api/data-contracts/{valid.id}/upgrade", json={"targetApiVersion": "v3.2.0"})
    assert clean.status_code == 201, clean.text
    assert clean.json()["upgradeWarnings"] == []


from src.common.odcs_validation import issues_not_in  # noqa: E402


def _doc(api_version, properties, **extra):
    return {
        "id": "x", "kind": "DataContract", "apiVersion": api_version, "version": "1.0.0",
        "status": "draft", "name": "n", **extra,
        "schema": [{"name": "t", "properties": properties}],
    }


def test_an_error_at_a_moved_column_is_not_new():
    """A column is named by its name, not its index: reordered lists match."""
    source = _doc("v3.1.0", [{"name": "price", "logicalType": "decimal"},
                             {"name": "id", "logicalType": "string"}])
    draft = _doc("v3.2.0", [{"name": "id", "logicalType": "string"},
                            {"name": "price", "logicalType": "decimal"}])

    new, kept = issues_not_in(get_odcs_validation_issues(draft, "v3.2.0"),
                              get_odcs_validation_issues(source, "v3.1.0"))

    assert new == []
    assert len(kept) == 1 and "decimal" in kept[0]


def test_a_second_copy_of_an_error_is_new():
    """Counted: one error the source had doesn't cover two in the draft."""
    source = _doc("v3.1.0", [{"name": "price", "logicalType": "decimal"}])
    draft = _doc("v3.2.0", [{"name": "price", "logicalType": "decimal"},
                            {"name": "price", "logicalType": "decimal"}])

    new, kept = issues_not_in(get_odcs_validation_issues(draft, "v3.2.0"),
                              get_odcs_validation_issues(source, "v3.1.0"))

    assert len(new) == 1 and len(kept) == 1


def test_an_unexpected_property_is_matched_by_name():
    """The message lists every unexpected property; each is its own key, so
    one more is new, and the same ones are not."""
    source = _doc("v3.1.0", [{"name": "a", "logicalType": "string", "bogus": 1}])
    same = _doc("v3.2.0", [{"name": "a", "logicalType": "string", "bogus": 1}])
    more = _doc("v3.2.0", [{"name": "a", "logicalType": "string", "bogus": 1, "other": 2}])
    baseline = get_odcs_validation_issues(source, "v3.1.0")

    assert issues_not_in(get_odcs_validation_issues(same, "v3.2.0"), baseline)[0] == []
    new, _ = issues_not_in(get_odcs_validation_issues(more, "v3.2.0"), baseline)
    assert new and all("'other'" in m for m in new)


def test_a_check_that_could_not_run_never_matches(monkeypatch):
    from src.common.odcs_validation import ODCSValidationError, get_odcs_validator

    def missing(_version):
        raise ODCSValidationError("ODCS schema file not found")

    monkeypatch.setattr(get_odcs_validator(), "_get_validator", missing)
    unvalidated = get_odcs_validation_issues(_doc("v3.2.0", []), "v3.2.0")
    assert [m for _, m in unvalidated] == ["ODCS schema file not found"]

    new, kept = issues_not_in(get_odcs_validation_issues(_doc("v3.2.0", []), "v3.2.0"),
                              unvalidated)

    assert len(new) == 1 and kept == []

_OLD_DOC_WITH_NEW_FIELDS = """
apiVersion: v3.0.2
kind: DataContract
id: 5d6a3f0e-1b7c-4c39-9a51-1f2b3c4d5e6f
name: legacy-feed
version: 1.0.0
status: draft
context:
  instructions: Use for churn only.
schema:
  - name: customers
    logicalType: object
    properties:
      - name: email
        logicalType: string
        semanticType: dimension
"""


def test_an_upload_notes_the_fields_its_older_version_does_not_export(manager, db_session):
    result = manager.create_contracts_from_files(
        db=db_session, files=[("legacy.yaml", _OLD_DOC_WITH_NEW_FIELDS, "application/yaml")],
        current_user="tester",
    )

    [item] = result.items
    assert item.status == "created", item.message
    assert item.code == "odcs_fields_not_exported"
    assert item.params == {
        "apiVersion": "v3.0.2", "fields": "context, semanticType", "latestVersion": "v3.2.0"}


def test_an_upload_of_a_version_with_the_fields_has_no_note(manager, db_session):
    doc = _OLD_DOC_WITH_NEW_FIELDS.replace("apiVersion: v3.0.2", "apiVersion: v3.2.0")

    result = manager.create_contracts_from_files(
        db=db_session, files=[("new.yaml", doc, "application/yaml")], current_user="tester",
    )

    [item] = result.items
    assert item.status == "created", item.message
    assert item.code is None


def test_unexported_features_finds_nested_vector_and_map_types():
    doc = {"apiVersion": "v3.1.0", "schema": [{"name": "t", "properties": [
        {"name": "s", "logicalType": "object", "properties": [
            {"name": "e", "logicalType": "vector"}]},
        {"name": "a", "logicalType": "array", "items": {"logicalType": "map"}},
    ]}]}
    assert odcs_versions.unexported_features(doc) == ["logicalType: vector", "logicalType: map"]
    assert odcs_versions.unexported_features({**doc, "apiVersion": "v3.2.0"}) == []
    assert odcs_versions.unexported_features(
        {k: v for k, v in doc.items() if k != "apiVersion"}) == []


# --- Isaac review of this round ---

from src.controller.data_contracts_manager import OdcsUpgradeVersionTakenError  # noqa: E402


def test_an_upgrade_reads_the_target_in_any_odcs_spelling(manager, db_session):
    source = _contract_with_rules(db_session, ["nullCheck"])

    upgraded = manager.upgrade_contract_version(
        db_session, contract_id=source.id, target_api_version="3.2.0")

    assert upgraded.api_version == "v3.2.0"


def test_an_upgrade_keeps_a_non_library_check_rule(manager, db_session):
    source = _contract_with_rules(db_session, ["nullCheck"])
    so = source.schema_objects[0]
    db_session.add(DataQualityCheckDb(
        object_id=so.id, type="sql", rule="nullCheck", query="SELECT 1", must_be="0"))
    db_session.commit()

    manager._rename_legacy_library_rules(db_session, source.id, "v3.2.0")

    rules = {q.type: q.rule for q in db_session.query(DataQualityCheckDb).filter(
        DataQualityCheckDb.object_id == so.id)}
    assert rules == {"library": "nullValues", "sql": "nullCheck"}


def test_an_upgrade_refuses_an_explicit_version_the_family_has(manager, db_session):
    source = _contract_with_rules(db_session, ["nullCheck"])

    with pytest.raises(OdcsUpgradeVersionTakenError) as taken:
        manager.upgrade_contract_version(
            db_session, contract_id=source.id, target_api_version="v3.2.0",
            new_version="1.0.0")

    assert (taken.value.code, taken.value.params) == (
        "odcs_upgrade_version_taken", {"version": "1.0.0"})


def test_an_older_version_exports_an_array_of_vectors_as_strings(manager, db_session):
    c = DataContractDb(name="arr", version="1.0.0", status="draft", api_version="v3.1.0",
                       kind="DataContract")
    db_session.add(c)
    db_session.flush()
    so = SchemaObjectDb(contract_id=c.id, name="t", logical_type="object")
    db_session.add(so)
    db_session.flush()
    db_session.add(SchemaPropertyDb(object_id=so.id, name="embs", logical_type="array",
                                    items_logical_type="vector"))
    db_session.commit()
    db_session.refresh(c)

    odcs = manager.build_odcs_from_db(c, db_session, for_export=True)

    assert odcs["schema"][0]["properties"][0]["items"] == {"logicalType": "string"}
    assert get_odcs_validation_errors(odcs) == []
