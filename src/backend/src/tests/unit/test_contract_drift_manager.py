"""Unit tests for contract drift detection and adoption (nebw #2).

Exercises ContractDriftManager against the in-memory DB using the real
DataContractsManager for ODCS build / compare / clone / schema-replace.
"""
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from src.controller.data_contracts_manager import DataContractsManager
from src.controller.contract_drift_manager import ContractDriftManager, DriftAdoptionMode
from src.common.errors import ConflictError
from src.db_models.data_contracts import DataContractDb, SchemaObjectDb, SchemaPropertyDb


def _contracts_manager():
    return DataContractsManager(data_dir=Path("/tmp"))


@pytest.fixture(autouse=True)
def _isolate_committed_contracts(db_session: Session):
    """Purge contracts after each test.

    Adoption exercises ``clone_contract_for_new_version`` / ``apply_schema_drift``,
    which call ``db.commit()`` internally. That commits the shared in-memory
    connection's outer transaction, so the session-fixture's rollback no longer
    undoes rows created here — they would otherwise leak into later tests in the
    same process. Explicitly remove them (schema objects/properties cascade).
    """
    yield
    # SQLite bulk DELETE does not honor FK cascade, so purge children first.
    from src.db_models.data_contracts import (
        DataQualityCheckDb,
        SchemaPropertyRelationshipDb,
        SchemaObjectRelationshipDb,
    )
    from src.db_models.data_asset_reviews import DataAssetReviewRequestDb, ReviewedAssetDb
    try:
        db_session.rollback()
        for model in (
            ReviewedAssetDb,
            DataAssetReviewRequestDb,
            DataQualityCheckDb,
            SchemaPropertyRelationshipDb,
            SchemaObjectRelationshipDb,
            SchemaPropertyDb,
            SchemaObjectDb,
            DataContractDb,
        ):
            db_session.query(model).delete(synchronize_session=False)
        db_session.commit()
    except Exception:
        db_session.rollback()


def _col(name, data_type="string", nullable=True):
    return SimpleNamespace(
        name=name, data_type=data_type, logical_type=data_type, nullable=nullable
    )


def _schema_info(columns, primary_key=None):
    return SimpleNamespace(columns=columns, primary_key=primary_key or [], foreign_keys=[])


def _make_contract(db_session: Session, status: str = "active", extra_objects=None):
    """A 1.0.0 contract with an 'orders' table: id (required), amount."""
    cm = _contracts_manager()
    cid = str(uuid.uuid4())
    db_session.add(DataContractDb(id=cid, name="orders", version="1.0.0", status=status))
    db_session.commit()
    cm._create_schema_objects(db_session, cid, [
        {
            "name": "orders",
            "properties": [
                {"name": "id", "logicalType": "string", "required": True,
                 "primaryKey": True, "primaryKeyPosition": 0},
                {"name": "amount", "logicalType": "number", "required": False,
                 "description": "Order total", "classification": "confidential"},
            ],
        }
    ] + list(extra_objects or []))
    db_session.commit()
    return cid


@pytest.fixture
def contract_with_schema(db_session: Session):
    return _make_contract(db_session)


@pytest.fixture
def draft_contract(db_session: Session):
    return _make_contract(db_session, status="draft")


class TestDriftDetection:
    def test_no_drift_when_schema_matches(self, db_session, contract_with_schema):
        cm = _contracts_manager()
        drift = ContractDriftManager(cm)
        # Same columns as the contract -> no drift.
        si = _schema_info(
            [_col("id", "string", nullable=False), _col("amount", "number")],
            primary_key=["id"],
        )
        result = drift.analyze_contract_drift(db_session, contract_with_schema, si)
        assert result["version_bump"] == "none"

    def test_added_optional_column_is_minor(self, db_session, contract_with_schema):
        cm = _contracts_manager()
        drift = ContractDriftManager(cm)
        si = _schema_info(
            [_col("id", "string", nullable=False), _col("amount", "number"),
             _col("currency", "string", nullable=True)],
            primary_key=["id"],
        )
        result = drift.analyze_contract_drift(db_session, contract_with_schema, si)
        assert result["version_bump"] == "minor"

    def test_removed_required_column_is_breaking(self, db_session, contract_with_schema):
        cm = _contracts_manager()
        drift = ContractDriftManager(cm)
        # Drop the required 'id' -> breaking.
        si = _schema_info([_col("amount", "number")])
        result = drift.analyze_contract_drift(db_session, contract_with_schema, si)
        assert result["version_bump"] == "major"


class TestDriftAdoption:
    def test_new_version_adoption_bumps_and_applies_schema(self, db_session, contract_with_schema):
        cm = _contracts_manager()
        drift = ContractDriftManager(cm)
        si = _schema_info(
            [_col("id", "string", nullable=False), _col("amount", "number"),
             _col("currency", "string")],
            primary_key=["id"],
        )
        out = drift.adopt_drift(
            db_session, contract_with_schema, si,
            mode=DriftAdoptionMode.NEW_VERSION, current_user="tester",
        )
        db_session.commit()
        assert out["version_bump"] == "minor"
        assert out["new_version"] == "1.1.0"
        assert out["contract_id"] != contract_with_schema
        # New contract carries the drifted column set.
        new_props = (
            db_session.query(SchemaPropertyDb)
            .join(SchemaObjectDb, SchemaPropertyDb.object_id == SchemaObjectDb.id)
            .filter(SchemaObjectDb.contract_id == out["contract_id"]).all()
        )
        assert {p.name for p in new_props} == {"id", "amount", "currency"}

    def test_in_place_adoption_for_non_breaking(self, db_session, draft_contract):
        contract_with_schema = draft_contract
        cm = _contracts_manager()
        drift = ContractDriftManager(cm)
        si = _schema_info(
            [_col("id", "string", nullable=False), _col("amount", "number"),
             _col("currency", "string")],
            primary_key=["id"],
        )
        out = drift.adopt_drift(
            db_session, contract_with_schema, si,
            mode=DriftAdoptionMode.IN_PLACE, current_user="tester",
        )
        db_session.commit()
        assert out["contract_id"] == contract_with_schema
        assert out["new_version"] == "1.1.0"
        props = (
            db_session.query(SchemaPropertyDb)
            .join(SchemaObjectDb, SchemaPropertyDb.object_id == SchemaObjectDb.id)
            .filter(SchemaObjectDb.contract_id == contract_with_schema).all()
        )
        assert {p.name for p in props} == {"id", "amount", "currency"}

    def test_in_place_rejected_for_breaking(self, db_session, contract_with_schema):
        cm = _contracts_manager()
        drift = ContractDriftManager(cm)
        si = _schema_info([_col("amount", "number")])  # drops required id -> breaking
        with pytest.raises(ConflictError):
            drift.adopt_drift(
                db_session, contract_with_schema, si,
                mode=DriftAdoptionMode.IN_PLACE, current_user="tester",
            )

    def test_bump_override_cannot_weaken_severity(self, db_session, contract_with_schema):
        cm = _contracts_manager()
        drift = ContractDriftManager(cm)
        si = _schema_info([_col("amount", "number")])  # breaking -> requires major
        with pytest.raises(ConflictError):
            drift.adopt_drift(
                db_session, contract_with_schema, si,
                mode=DriftAdoptionMode.NEW_VERSION, bump_override="patch",
                current_user="tester",
            )

    def test_no_drift_adoption_raises(self, db_session, contract_with_schema):
        cm = _contracts_manager()
        drift = ContractDriftManager(cm)
        si = _schema_info(
            [_col("id", "string", nullable=False), _col("amount", "number")],
            primary_key=["id"],
        )
        with pytest.raises(ConflictError):
            drift.adopt_drift(
                db_session, contract_with_schema, si,
                mode=DriftAdoptionMode.NEW_VERSION, current_user="tester",
            )


class _FakeReviewsManager:
    """Minimal stand-in for DataAssetReviewManager.create_review_request.

    Persists a real review + reviewed asset so dedup can query the DB.
    """
    def __init__(self, db):
        self._db = db
        self.created = []

    def create_review_request(self, request, db=None):
        import uuid as _uuid
        from src.db_models.data_asset_reviews import DataAssetReviewRequestDb, ReviewedAssetDb
        session = db or self._db
        rid = str(_uuid.uuid4())
        req = DataAssetReviewRequestDb(
            id=rid, requester_email=request.requester_email,
            reviewer_email=request.reviewer_email, title=request.title,
            status="queued", notes=request.notes,
        )
        session.add(req)
        session.flush()
        for fqn in request.asset_fqns:
            session.add(ReviewedAssetDb(
                id=str(_uuid.uuid4()), review_request_id=rid,
                asset_fqn=fqn, asset_type="data_contract", status="pending",
            ))
        session.flush()
        self.created.append(rid)
        return SimpleNamespace(id=rid)


class TestDriftReviewCreation:
    def test_creates_review_for_drift(self, db_session, contract_with_schema):
        cm = _contracts_manager()
        reviews = _FakeReviewsManager(db_session)
        drift = ContractDriftManager(cm, asset_reviews_manager=reviews)
        analysis = {"version_bump": "minor", "summary": "Added column", "new_features": ["Added optional field: orders.currency"]}
        rid = drift.create_drift_review(
            db_session, contract_with_schema, "main.sales.orders", analysis,
            reviewer_email="steward@example.com", requester_email="system@example.com",
        )["review_id"]
        assert rid is not None
        assert reviews.created == [rid]

    def test_dedupes_open_review(self, db_session, contract_with_schema):
        cm = _contracts_manager()
        reviews = _FakeReviewsManager(db_session)
        drift = ContractDriftManager(cm, asset_reviews_manager=reviews)
        analysis = {"version_bump": "minor", "summary": "Added column"}
        first = drift.create_drift_review(
            db_session, contract_with_schema, "main.sales.orders", analysis,
            reviewer_email="steward@example.com", requester_email="system@example.com",
        )["review_id"]
        second = drift.create_drift_review(
            db_session, contract_with_schema, "main.sales.orders", analysis,
            reviewer_email="steward@example.com", requester_email="system@example.com",
        )
        assert first is not None
        assert second["review_id"] is None  # deduped against the open review
        assert second["reason"]
        assert reviews.created == [first]

    def test_no_reviews_manager_returns_none(self, db_session, contract_with_schema):
        cm = _contracts_manager()
        drift = ContractDriftManager(cm)  # no reviews manager
        rid = drift.create_drift_review(
            db_session, contract_with_schema, "main.sales.orders",
            {"version_bump": "minor"},
            reviewer_email="s@example.com", requester_email="sys@example.com",
        )["review_id"]
        assert rid is None


def _props(db_session, contract_id):
    return {
        p.name: p
        for p in db_session.query(SchemaPropertyDb)
        .join(SchemaObjectDb, SchemaPropertyDb.object_id == SchemaObjectDb.id)
        .filter(SchemaObjectDb.contract_id == contract_id)
        .all()
    }


_ADDED_CURRENCY = _schema_info(
    [_col("id", "string", nullable=False), _col("amount", "number"), _col("currency", "string")],
    primary_key=["id"],
)


class TestDriftKeepsCuratedSchema:
    def test_in_place_refused_past_draft(self, db_session, contract_with_schema):
        drift = ContractDriftManager(_contracts_manager())
        with pytest.raises(ConflictError, match="versioned"):
            drift.adopt_drift(
                db_session, contract_with_schema, _ADDED_CURRENCY, mode=DriftAdoptionMode.IN_PLACE
            )

    def test_in_place_keeps_property_rows_and_curated_fields(self, db_session, draft_contract):
        before = _props(db_session, draft_contract)
        drift = ContractDriftManager(_contracts_manager())
        drift.adopt_drift(db_session, draft_contract, _ADDED_CURRENCY, mode=DriftAdoptionMode.IN_PLACE)
        db_session.commit()
        after = _props(db_session, draft_contract)
        assert set(after) == {"id", "amount", "currency"}
        assert after["amount"].id == before["amount"].id
        assert after["amount"].description == "Order total"
        assert after["amount"].classification == "confidential"

    def test_new_version_keeps_curated_fields(self, db_session, contract_with_schema):
        drift = ContractDriftManager(_contracts_manager())
        out = drift.adopt_drift(
            db_session, contract_with_schema, _ADDED_CURRENCY, mode=DriftAdoptionMode.NEW_VERSION
        )
        db_session.commit()
        props = _props(db_session, out["contract_id"])
        assert set(props) == {"id", "amount", "currency"}
        assert props["amount"].description == "Order total"

    def test_curated_fields_are_not_reported_as_drift(self, db_session, contract_with_schema):
        drift = ContractDriftManager(_contracts_manager())
        same = _schema_info(
            [_col("id", "string", nullable=False), _col("amount", "number")], primary_key=["id"]
        )
        assert drift.analyze_contract_drift(db_session, contract_with_schema, same)["version_bump"] == "none"

    def test_other_schema_objects_are_left_alone(self, db_session):
        cid = _make_contract(db_session, status="draft", extra_objects=[
            {"name": "customers", "properties": [{"name": "cid", "logicalType": "string", "required": True}]},
        ])
        drift = ContractDriftManager(_contracts_manager())
        analysis = drift.analyze_contract_drift(
            db_session, cid, _ADDED_CURRENCY, asset_fqn="main.sales.orders"
        )
        assert analysis["version_bump"] == "minor"
        drift.adopt_drift(
            db_session, cid, _ADDED_CURRENCY, mode=DriftAdoptionMode.IN_PLACE, asset_fqn="main.sales.orders"
        )
        db_session.commit()
        assert {"cid", "id", "amount", "currency"} == set(_props(db_session, cid))

    def test_finds_asset_linked_by_entity_relationship(self, db_session, contract_with_schema):
        from src.db_models.entity_relationships import EntityRelationshipDb
        from src.db_models.assets import AssetDb, AssetTypeDb

        asset_type = db_session.query(AssetTypeDb).filter(AssetTypeDb.name == "Table").first()
        if not asset_type:
            asset_type = AssetTypeDb(name="Table")
            db_session.add(asset_type)
            db_session.flush()
        asset = AssetDb(name="orders", asset_type_id=asset_type.id, platform="databricks",
                        location=f"main.sales.orders_{uuid.uuid4().hex[:6]}")
        db_session.add(asset)
        db_session.flush()
        db_session.add(EntityRelationshipDb(
            source_type="Table", source_id=str(asset.id),
            target_type="DataContract", target_id=contract_with_schema,
            relationship_type="implementsContract",
        ))
        db_session.flush()
        drift = ContractDriftManager(_contracts_manager())
        assert drift.find_linked_asset_fqn(db_session, contract_with_schema) == asset.location


def _uc_col(name, uc_type, nullable=True):
    """A column as the Databricks connector reports it (UC type names)."""
    return SimpleNamespace(name=name, data_type=uc_type.lower(), logical_type=uc_type, nullable=nullable)


class TestDriftReviewFollowUps:
    def test_uc_type_names_are_not_drift(self, db_session, contract_with_schema):
        drift = ContractDriftManager(_contracts_manager())
        si = _schema_info(
            [_uc_col("id", "STRING", nullable=False), _uc_col("amount", "DOUBLE")], primary_key=["id"]
        )
        assert drift.analyze_contract_drift(db_session, contract_with_schema, si)["version_bump"] == "none"

    def test_unmatched_fqn_is_refused_not_guessed(self, db_session):
        cid = _make_contract(db_session, status="draft", extra_objects=[
            {"name": "customers", "properties": [{"name": "cid", "logicalType": "string", "required": True}]},
        ])
        drift = ContractDriftManager(_contracts_manager())
        with pytest.raises(ConflictError, match="matches"):
            drift.adopt_drift(db_session, cid, _ADDED_CURRENCY, mode=DriftAdoptionMode.IN_PLACE,
                              asset_fqn="main.sales.order_lines")
        assert set(_props(db_session, cid)) == {"cid", "id", "amount"}

    def test_several_objects_without_fqn_are_refused(self, db_session):
        cid = _make_contract(db_session, extra_objects=[
            {"name": "customers", "properties": [{"name": "cid", "logicalType": "string"}]},
        ])
        drift = ContractDriftManager(_contracts_manager())
        with pytest.raises(ConflictError, match="several"):
            drift.analyze_contract_drift(db_session, cid, _ADDED_CURRENCY)

    def test_physical_type_change_is_drift(self, db_session, contract_with_schema):
        drift = ContractDriftManager(_contracts_manager())
        first = _schema_info([_col("id", "string", nullable=False), _uc_col("amount", "INT")], primary_key=["id"])
        drift.adopt_drift(db_session, contract_with_schema, first, mode=DriftAdoptionMode.NEW_VERSION)
        db_session.commit()
        props = _props(db_session, contract_with_schema)
        props["amount"].physical_type = "int"
        props["amount"].logical_type = "integer"
        db_session.commit()
        widened = _schema_info([_col("id", "string", nullable=False), _uc_col("amount", "BIGINT")], primary_key=["id"])
        analysis = drift.analyze_contract_drift(db_session, contract_with_schema, widened)
        assert analysis["version_bump"] != "none"
        assert any("Physical type" in f for f in analysis["fixes"])

    def test_curated_primary_key_kept_when_catalog_has_none(self, db_session, draft_contract):
        drift = ContractDriftManager(_contracts_manager())
        no_pk = _schema_info(
            [_col("id", "string", nullable=False), _col("amount", "number"), _col("currency", "string")]
        )
        drift.adopt_drift(db_session, draft_contract, no_pk, mode=DriftAdoptionMode.IN_PLACE)
        db_session.commit()
        assert _props(db_session, draft_contract)["id"].primary_key is True

    def test_catalog_primary_key_positions_are_one_based(self, db_session, draft_contract):
        drift = ContractDriftManager(_contracts_manager())
        drift.adopt_drift(db_session, draft_contract, _ADDED_CURRENCY, mode=DriftAdoptionMode.IN_PLACE)
        db_session.commit()
        assert _props(db_session, draft_contract)["id"].primary_key_position == 1

    def test_failed_new_version_discards_the_clone(self, db_session, contract_with_schema, monkeypatch):
        cm = _contracts_manager()
        drift = ContractDriftManager(cm)

        def boom(*a, **k):
            raise ValueError("apply failed")

        monkeypatch.setattr(cm, "apply_schema_drift", boom)
        # A real rollback here would also undo the fixture's rows (shared test
        # transaction); keep it out so the clone's removal itself is checked.
        monkeypatch.setattr(db_session, "rollback", lambda: None)
        with pytest.raises(ValueError):
            drift.adopt_drift(db_session, contract_with_schema, _ADDED_CURRENCY, mode=DriftAdoptionMode.NEW_VERSION)
        versions = db_session.query(DataContractDb).filter(DataContractDb.name == "orders").all()
        assert [c.version for c in versions] == ["1.0.0"]

    def test_other_open_reviews_do_not_suppress_drift_review(self, db_session, contract_with_schema):
        from src.db_models.data_asset_reviews import DataAssetReviewRequestDb, ReviewedAssetDb

        rid = str(uuid.uuid4())
        db_session.add(DataAssetReviewRequestDb(
            id=rid, requester_email="a@example.com", reviewer_email="b@example.com",
            title="Certification: main.sales.orders", status="queued",
        ))
        db_session.flush()
        db_session.add(ReviewedAssetDb(
            id=str(uuid.uuid4()), review_request_id=rid, asset_fqn="main.sales.orders",
            asset_type="table", status="pending",
        ))
        db_session.flush()
        reviews = _FakeReviewsManager(db_session)
        drift = ContractDriftManager(_contracts_manager(), asset_reviews_manager=reviews)
        out = drift.create_drift_review(
            db_session, contract_with_schema, "main.sales.orders", {"version_bump": "minor"},
            reviewer_email="steward@example.com", requester_email="system@example.com",
        )
        assert out["review_id"] is not None

    def test_long_fqn_title_fits(self, db_session, contract_with_schema):
        reviews = _FakeReviewsManager(db_session)
        drift = ContractDriftManager(_contracts_manager(), asset_reviews_manager=reviews)
        out = drift.create_drift_review(
            db_session, contract_with_schema, "c." + "x" * 300, {"version_bump": "minor"},
            reviewer_email="steward@example.com", requester_email="system@example.com",
        )
        assert out["review_id"] is not None
