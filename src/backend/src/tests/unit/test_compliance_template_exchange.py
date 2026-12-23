"""Compliance template values in ODPS export and import.

ODPS carries a data product's values on the product, in one
``ontosComplianceValues`` custom property (reference id -> value); what an
import can't write is kept apart in ``ontosComplianceValuesUnmatched``. The
managers run on the test database; the permission checks are given or mocked.
"""
import asyncio
import json
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import yaml
from fastapi import HTTPException
from sqlalchemy.orm import Session

from src.controller import compliance_template_exchange as cte
from src.controller.compliance_templates_manager import compliance_templates_manager
from src.controller.data_products_manager import DataProductsManager
from src.db_models.compliance_templates import ComplianceTemplateValueDb
from src.db_models.data_products import DataProductDb
from src.models.compliance_templates import (
    ComplianceFieldCreate,
    ComplianceTemplateCreate,
    ComplianceValueWrite,
)

PROP = cte.COMPLIANCE_VALUES_PROPERTY
UNMATCHED = cte.UNMATCHED_VALUES_PROPERTY
IMPORTER = "importer@example.com"
CAN_READ_ALL = cte.ValuesReadAccess(values=True)


def _drop_templates(db: Session, entity_type: str) -> None:
    # SQLite ignores the partial (active-only) unique index: drop earlier templates.
    for old in compliance_templates_manager.list_templates(db, entity_type=entity_type):
        compliance_templates_manager.delete_template(db, template_id=old.id)


def _template(db: Session, entity_type: str):
    _drop_templates(db, entity_type)
    created = compliance_templates_manager.create_template(
        db,
        payload=ComplianceTemplateCreate(
            name=f"Documentation {entity_type}",
            entity_type=entity_type,
            fields=[
                ComplianceFieldCreate(
                    key="limitacoes", label="Limitações", reference_id="limitacoes",
                ),
                ComplianceFieldCreate(
                    key="refresh_hours", label="Refresh (hours)", reference_id="refresh-hours",
                    value_type="numeric", field_order=1,
                ),
            ],
        ),
        user_email="admin@example.com",
    )
    return compliance_templates_manager.set_active(db, template_id=created.id, active=True)


def _field_id(template, reference_id: str):
    return next(f.id for f in template.fields if f.reference_id == reference_id)


def _fill(db: Session, template, entity_type: str, entity_id, values: dict) -> None:
    compliance_templates_manager.replace_values(
        db, entity_type=entity_type, entity_id=str(entity_id),
        writes=[
            ComplianceValueWrite(field_id=_field_id(template, ref), value=value)
            for ref, value in values.items()
        ],
        user_email="owner@example.com",
    )


def _stored(db: Session, template, entity_type: str, entity_id) -> dict:
    db.expire_all()
    rows = db.query(ComplianceTemplateValueDb).filter_by(
        entity_type=entity_type, entity_id=str(entity_id)
    ).all()
    ref_by_id = {f.id: f.reference_id for f in template.fields}
    return {ref_by_id[r.field_id]: r.value for r in rows}


def _entry(props, name: str = PROP) -> dict | None:
    return cte.read_entry(props, name)


def _importer(values: bool = True, admin: bool = False) -> cte.ComplianceImport:
    """The importer: values read/write; owns the products it imports unless they name
    an owner team (it is then their draft owner)."""
    return cte.ComplianceImport(
        user_email=IMPORTER, can_write_values=values, is_product_admin=admin,
    )


@pytest.fixture(autouse=True)
def _commit_is_flush(db_session: Session, monkeypatch):
    """Keep the managers' commits in the test transaction, so they roll back with it."""
    monkeypatch.setattr(db_session, "commit", db_session.flush)


def _product_doc(values: dict | None, unmatched: dict | None = None) -> dict:
    doc = {
        "apiVersion": "v1.0.0", "kind": "DataProduct", "id": str(uuid.uuid4()),
        "name": f"Orders {uuid.uuid4().hex[:6]}", "version": "1.0.0", "status": "draft",
        "customProperties": [{"property": "tier", "value": "gold"}],
    }
    if values is not None:
        doc["customProperties"].append({"property": PROP, "value": values})
    if unmatched is not None:
        doc["customProperties"].append({"property": UNMATCHED, "value": unmatched})
    return doc


def _import(db: Session, doc: dict, imp):
    """Import ``doc`` as the importer (its draft owner unless it names an owner team)."""
    manager = DataProductsManager(db=db)
    result = manager.create_products_from_files(
        [("product.yaml", yaml.safe_dump(doc).encode())], user=IMPORTER, compliance_import=imp,
    )
    assert result.created == 1, result
    return manager, result


def _upload(db: Session, doc: dict, imp):
    manager, result = _import(db, doc, imp)
    return manager, result.created_ids[0]


def _notes(result) -> list:
    """The coded notes of the import's only item, as (code, params)."""
    [item] = result.items
    notes = ([{"code": item.code, "params": item.params}] if item.code else []) + (
        item.notes or []
    )
    return [(n["code"], n["params"]) for n in notes]


def _team_of_others(db: Session):
    """A team the importer isn't a member of."""
    from src.db_models.teams import TeamDb, TeamMemberDb

    team = TeamDb(
        id=str(uuid.uuid4()), name=f"Admin Team {uuid.uuid4().hex[:6]}",
        created_by="admin@example.com", updated_by="admin@example.com",
    )
    db.add(team)
    db.flush()
    db.add(TeamMemberDb(
        team_id=team.id, member_type="user", member_identifier="admin@example.com",
        added_by="admin@example.com",
    ))
    db.flush()
    return team


def _owned_by(team, values: dict) -> dict:
    doc = _product_doc(values)
    doc["customProperties"].append({"property": "ontosOwnerTeam", "value": team.name})
    return doc


def _export_product(
    manager: DataProductsManager, db: Session, product_id: str, access=CAN_READ_ALL
) -> dict:
    """``build_odps_export`` on a product stored by the import."""
    db.expire_all()
    return manager.build_odps_export(product_id, db=db, compliance_read=access)


# Import provenance the app adds on its own (not the file's, not the compliance entries)
_PROVENANCE = {"ontosOriginalId", "ontosEntityId"}


def _product_props(db: Session, product_id: str) -> dict:
    db.expire_all()
    return {
        p.property: p.value for p in db.get(DataProductDb, product_id).custom_properties
        if p.property not in _PROVENANCE
    }


class TestOdps:

    def test_import_then_export_round_trip(self, db_session):
        template = _template(db_session, "data_product")
        imp = _importer()
        manager, product_id = _upload(
            db_session, _product_doc({"limitacoes": "Só PJ", "refresh-hours": 12}), imp,
        )
        assert _stored(db_session, template, "data_product", product_id) == {
            "limitacoes": "Só PJ", "refresh-hours": 12,
        }
        assert imp.written == [{
            "entityType": "data_product", "entityId": str(product_id),
            "referenceIds": ["limitacoes", "refresh-hours"],
        }]
        assert list(_product_props(db_session, product_id)) == ["tier"]

        exported = _export_product(manager, db_session, product_id)
        assert _entry(exported["customProperties"]) == {"limitacoes": "Só PJ", "refresh-hours": 12}
        assert {"property": "tier", "value": "gold"} in exported["customProperties"]

    def test_the_file_import_writes_the_values(self, db_session):
        template = _template(db_session, "data_product")
        imp = _importer()
        manager = DataProductsManager(db=db_session)
        doc = _product_doc({"limitacoes": "Só PF", "unknown": 1})
        result = manager.create_products_from_files(
            [("product.yaml", yaml.safe_dump(doc).encode())], user=IMPORTER, compliance_import=imp,
        )
        assert result.created == 1, result
        product_id = result.created_ids[0]
        assert _stored(db_session, template, "data_product", product_id) == {"limitacoes": "Só PF"}
        assert imp.written == [{
            "entityType": "data_product", "entityId": str(product_id),
            "referenceIds": ["limitacoes"],
        }]
        assert json.loads(_product_props(db_session, product_id)[UNMATCHED]) == {"unknown": 1}
        assert _notes(result) == [
            ("compliance_values_unmatched", {"count": 1, "referenceIds": "unknown"}),
        ]
        assert result.items[0].message.startswith(
            "Imported, but 1 compliance value was not written (unknown): "
        )

    def test_a_values_note_follows_a_lifecycle_note(self, db_session):
        _template(db_session, "data_product")
        doc = {**_product_doc({"unknown": 1, "other": 2}), "status": "production"}
        _, result = _import(db_session, doc, _importer())
        [item] = result.items
        assert item.code == "imported_status_mapped"
        assert _notes(result)[1:] == [
            # In the file's order (the YAML dump sorts the keys)
            ("compliance_values_unmatched", {"count": 2, "referenceIds": "other, unknown"}),
        ]

    @pytest.mark.parametrize("access", [None, cte.ValuesReadAccess()])
    def test_export_omits_them_without_the_values_read_right(self, db_session, access):
        _template(db_session, "data_product")
        manager, product_id = _upload(
            db_session, _product_doc({"limitacoes": "x", "unknown": 1}), _importer(),
        )
        exported = _export_product(manager, db_session, product_id, access=access)
        assert _entry(exported["customProperties"]) is None
        assert _entry(exported["customProperties"], UNMATCHED) is None
        assert [
            p for p in exported["customProperties"] if p["property"] == "tier"
        ] == [{"property": "tier", "value": "gold"}]
        assert not any(
            p["property"].startswith("ontosCompliance") for p in exported["customProperties"]
        )

    def test_export_reflects_values_filled_in_the_app(self, db_session):
        template = _template(db_session, "data_product")
        manager, product_id = _upload(db_session, _product_doc(None), _importer())
        assert _entry(_export_product(manager, db_session, product_id)["customProperties"]) is None

        _fill(db_session, template, "data_product", product_id, {"limitacoes": "Revisado"})
        exported = _export_product(manager, db_session, product_id)
        assert _entry(exported["customProperties"]) == {"limitacoes": "Revisado"}

    def test_unwritten_values_are_kept_apart_and_exported_apart(self, db_session):
        template = _template(db_session, "data_product")
        manager, product_id = _upload(
            db_session,
            _product_doc({"limitacoes": "ok", "refresh-hours": "soon", "unknown": 1, "n": None}),
            _importer(),
        )
        assert _stored(db_session, template, "data_product", product_id) == {"limitacoes": "ok"}
        props = _product_props(db_session, product_id)
        assert PROP not in props
        assert json.loads(props[UNMATCHED]) == {"refresh-hours": "soon", "unknown": 1}

        exported = _export_product(manager, db_session, product_id)
        assert _entry(exported["customProperties"]) == {"limitacoes": "ok"}
        assert _entry(exported["customProperties"], UNMATCHED) == {
            "refresh-hours": "soon", "unknown": 1,
        }

    def test_a_reimported_unmatched_entry_is_never_written(self, db_session):
        template = _template(db_session, "data_product")
        _, product_id = _upload(
            db_session, _product_doc(None, unmatched={"limitacoes": "leftover"}), _importer(),
        )
        assert _stored(db_session, template, "data_product", product_id) == {}
        assert json.loads(_product_props(db_session, product_id)[UNMATCHED]) == {
            "limitacoes": "leftover",
        }

    def test_a_failed_write_keeps_the_product_and_the_values_apart(self, db_session):
        template = _template(db_session, "data_product")
        imp = _importer()
        with patch.object(cte, "apply_imported_values", side_effect=RuntimeError("boom")):
            _, product_id = _upload(db_session, _product_doc({"limitacoes": "x"}), imp)
        assert _stored(db_session, template, "data_product", product_id) == {}
        assert imp.written == []
        assert json.loads(_product_props(db_session, product_id)[UNMATCHED]) == {"limitacoes": "x"}

    def test_a_failure_after_the_product_is_stored_keeps_the_product(self, db_session):
        template = _template(db_session, "data_product")
        with patch.object(cte, "import_product_values", side_effect=RuntimeError("boom")):
            _, result = _import(db_session, _product_doc({"limitacoes": "x"}), _importer())
        product_id = result.created_ids[0]
        assert list(_product_props(db_session, product_id)) == ["tier"]
        assert _stored(db_session, template, "data_product", product_id) == {}
        assert _notes(result) == [("compliance_values_not_stored", {"count": 1})]

    def test_a_later_product_that_rolls_back_keeps_the_earlier_values(self, db_session):
        """A repository's error path rolls the whole session back: what the import
        reported as written for the earlier product must have been committed."""
        template = _template(db_session, "data_product")
        imp = _importer()
        manager = DataProductsManager(db=db_session)
        first = _product_doc({"limitacoes": "kept"})
        second = _product_doc({"limitacoes": "lost"})
        real_create = DataProductsManager.create_product

        def create(self_, product_data, *args, **kwargs):
            if product_data.get("name") == second["name"]:
                self_._db.rollback()  # the session-wide rollback of an error path
                raise RuntimeError("boom")
            return real_create(self_, product_data, *args, **kwargs)

        # The test transaction can't hold a real commit, so model one: a rollback
        # discards the template values that weren't committed before it (dropped
        # once the import is over: deleting them inside its savepoints would be undone).
        committed: set = set()
        discarded: set = set()

        def ids() -> set:
            return {r.id for r in db_session.query(ComplianceTemplateValueDb).all()}

        def commit():
            db_session.flush()
            committed.update(ids())

        def rollback():
            db_session.flush()
            discarded.update(ids() - committed)

        with patch.object(db_session, "commit", commit), \
                patch.object(db_session, "rollback", rollback), \
                patch.object(DataProductsManager, "create_product", create):
            result = manager.create_products_from_files(
                [("products.yaml", yaml.safe_dump([first, second]).encode())],
                user=IMPORTER, compliance_import=imp,
            )
        for row in db_session.query(ComplianceTemplateValueDb).all():
            if row.id in discarded:
                db_session.delete(row)
        db_session.flush()
        assert (result.created, result.failed) == (1, 1), result
        product_id = result.created_ids[0]
        assert _stored(db_session, template, "data_product", product_id) == {"limitacoes": "kept"}
        assert imp.written == [{
            "entityType": "data_product", "entityId": str(product_id),
            "referenceIds": ["limitacoes"],
        }]

    def test_without_values_rw_nothing_is_written_or_kept(self, db_session):
        template = _template(db_session, "data_product")
        _, result = _import(
            db_session, _product_doc({"limitacoes": "x"}, unmatched={"a": 1}),
            _importer(values=False),
        )
        product_id = result.created_ids[0]
        assert _stored(db_session, template, "data_product", product_id) == {}
        assert list(_product_props(db_session, product_id)) == ["tier"]
        assert _notes(result) == [("compliance_values_no_permission", {"count": 2})]

    @pytest.mark.parametrize("entry", [PROP, UNMATCHED])
    def test_an_entry_over_the_size_cap_is_ignored_with_a_note(self, db_session, entry):
        template = _template(db_session, "data_product")
        too_many = {f"k{i}": i for i in range(cte.MAX_ENTRY_KEYS + 1)}
        doc = _product_doc(None)
        doc["customProperties"].append({"property": entry, "value": too_many})
        _, result = _import(db_session, doc, _importer())
        product_id = result.created_ids[0]
        assert _stored(db_session, template, "data_product", product_id) == {}
        assert list(_product_props(db_session, product_id)) == ["tier"]
        assert _notes(result) == [
            ("compliance_values_too_large", {"maxKeys": 200, "maxKb": 64}),
        ]

    def test_values_all_written_leave_no_note(self, db_session):
        _template(db_session, "data_product")
        _, result = _import(db_session, _product_doc({"limitacoes": "x"}), _importer())
        assert _notes(result) == []
        assert result.items[0].message is None

    def test_values_of_a_product_the_importer_does_not_own_are_kept_apart(self, db_session):
        """The values route's rule (#731): a Producer whose import names another team as
        the owner writes none of its values (the same Producer's PUT gets 403)."""
        template = _template(db_session, "data_product")
        team = _team_of_others(db_session)
        imp = _importer()
        _, result = _import(db_session, _owned_by(team, {"limitacoes": "x"}), imp)
        product_id = result.created_ids[0]
        assert str(db_session.get(DataProductDb, product_id).owner_team_id) == str(team.id)
        assert _stored(db_session, template, "data_product", product_id) == {}
        assert imp.written == []
        assert json.loads(_product_props(db_session, product_id)[UNMATCHED]) == {"limitacoes": "x"}
        assert _notes(result) == [("compliance_values_not_owner", {"count": 1})]

    def test_an_admin_writes_the_values_of_another_teams_product(self, db_session):
        template = _template(db_session, "data_product")
        team = _team_of_others(db_session)
        imp = _importer(admin=True)
        _, product_id = _upload(db_session, _owned_by(team, {"limitacoes": "x"}), imp)
        assert _stored(db_session, template, "data_product", product_id) == {"limitacoes": "x"}
        assert [w["referenceIds"] for w in imp.written] == [["limitacoes"]]

    def test_an_ownership_check_that_fails_writes_nothing(self, db_session):
        template = _template(db_session, "data_product")
        imp = _importer()
        with patch(
            "src.common.product_read_rule.caller_owns_product", side_effect=RuntimeError("db"),
        ):
            _, product_id = _upload(db_session, _product_doc({"limitacoes": "x"}), imp)
        assert _stored(db_session, template, "data_product", product_id) == {}
        assert imp.written == []

    def test_the_audit_lists_only_committed_values(self, db_session):
        template = _template(db_session, "data_product")
        imp = _importer()
        manager, product_id = _upload(db_session, _product_doc(None), imp)
        entries = cte.ProductEntries(values={"limitacoes": "x"})
        with patch.object(db_session, "commit", side_effect=RuntimeError("commit")), \
                patch.object(db_session, "rollback", lambda: None):
            notes = manager._import_compliance_values(product_id, entries, imp)
        assert imp.written == []
        assert [n["code"] for n in notes] == ["compliance_values_not_stored"]
        assert manager._import_compliance_values(product_id, entries, imp) == []
        assert _stored(db_session, template, "data_product", product_id) == {"limitacoes": "x"}
        assert [w["referenceIds"] for w in imp.written] == [["limitacoes"]]

    def test_without_an_active_template_the_values_are_kept_apart(self, db_session):
        _drop_templates(db_session, "data_product")
        manager, product_id = _upload(
            db_session, _product_doc({"limitacoes": "kept"}), _importer(),
        )
        exported = _export_product(manager, db_session, product_id)
        assert _entry(exported["customProperties"], UNMATCHED) == {"limitacoes": "kept"}
        assert _entry(exported["customProperties"]) is None


class TestFileSync:
    """Git (Indirect) delivery and ``save_to_yaml`` are the system's exports: their files
    carry the values and the values kept apart, so a round trip or a restore keeps both."""

    def test_the_git_file_and_its_reimport_keep_the_values_and_the_rest(self, db_session):
        from src.file_models.data_products import DataProductFileModel

        template = _template(db_session, "data_product")
        _, product_id = _upload(
            db_session, _product_doc({"limitacoes": "x", "unknown": 1}), _importer(),
        )
        db_session.expire_all()
        document = DataProductFileModel.to_yaml_dict(db_session.get(DataProductDb, product_id))
        assert _entry(document["customProperties"]) == {"limitacoes": "x"}
        assert _entry(document["customProperties"], UNMATCHED) == {"unknown": 1}

        manager = DataProductsManager(db=db_session)
        result = manager.create_products_from_files(
            [("orders.yaml", yaml.safe_dump(document).encode())], user=IMPORTER,
            compliance_import=_importer(), on_duplicate="new",
        )
        assert result.created == 1, result
        copy_id = result.created_ids[0]
        assert copy_id != product_id
        assert _stored(db_session, template, "data_product", copy_id) == {"limitacoes": "x"}
        assert json.loads(_product_props(db_session, copy_id)[UNMATCHED]) == {"unknown": 1}

    def test_save_to_yaml_keeps_the_rest(self, db_session, tmp_path):
        _template(db_session, "data_product")
        manager, product_id = _upload(db_session, _product_doc({"unknown": 1}), _importer())
        path = tmp_path / "products.yaml"
        assert manager.save_to_yaml(str(path)) is True
        [saved] = [p for p in yaml.safe_load(path.read_text()) if p["id"] == product_id]
        props = saved.get("customProperties") or saved.get("custom_properties")
        assert _entry(props, UNMATCHED) == {"unknown": 1}


class TestDocumentHelpers:

    def test_apply_to_document(self):
        doc = {"customProperties": [
            {"property": PROP, "value": {"stale": 1}},
            {"property": UNMATCHED, "value": {"u": 1}},
            {"property": "x"},
        ]}
        cte.apply_to_document(doc, {"a": 2}, readable=True)
        assert doc["customProperties"] == [
            {"property": "x"},
            {"property": UNMATCHED, "value": {"u": 1}},
            {"property": PROP, "value": {"a": 2}},
        ]
        cte.apply_to_document(doc, None, readable=True)
        assert doc["customProperties"] == [
            {"property": "x"}, {"property": UNMATCHED, "value": {"u": 1}},
        ]
        cte.apply_to_document(doc, {"a": 2}, readable=False)
        assert doc["customProperties"] == [{"property": "x"}]
        only = {"customProperties": [{"property": PROP, "value": {"a": 1}}]}
        cte.apply_to_document(only, {}, readable=True)
        assert "customProperties" not in only

    def test_read_and_strip_the_entries(self):
        props = [
            {"property": "x", "value": 1},
            {"property": PROP, "value": {"a": 1}},
            {"property": UNMATCHED, "value": '{"b": 2}'},
        ]
        assert cte.read_entry(props) == {"a": 1}
        assert cte.read_entry(props, UNMATCHED) == {"b": 2}
        assert cte.without_entries(props) == [{"property": "x", "value": 1}]
        assert cte.read_entry({PROP: {"a": 1}, "x": 1}) == {"a": 1}
        assert cte.without_entries({PROP: {"a": 1}, UNMATCHED: {}, "x": 1}) == {"x": 1}
        assert cte.read_entry([{"property": PROP, "value": "not a mapping"}]) is None
        assert cte.read_entry(None) is None

    def test_the_entry_size_is_capped(self):
        too_many = {f"k{i}": i for i in range(cte.MAX_ENTRY_KEYS + 1)}
        too_big = {"k": "x" * cte.MAX_ENTRY_BYTES}
        assert cte.read_entry([{"property": PROP, "value": too_many}]) is None
        assert cte.read_entry([{"property": PROP, "value": too_big}]) is None
        assert cte.read_entry([{"property": PROP, "value": json.dumps(too_big)}]) is None

    def test_imported_values_skip_nulls_and_report_the_rest(self, db_session):
        template = _template(db_session, "data_product")
        written, rest = cte.apply_imported_values(
            db_session, entity_type="data_product", entity_id="p-1",
            values={
                "refresh-hours": "soon", "limitacoes": "ok", "other": 1, "nothing": None,
            },
            user_email="u@example.com",
        )
        assert written == ["limitacoes"]
        assert rest == {"refresh-hours": "soon", "other": 1}
        assert _stored(db_session, template, "data_product", "p-1") == {"limitacoes": "ok"}

    def test_an_imported_value_replaces_a_default_and_is_the_users(self, db_session):
        template = _template(db_session, "data_product")
        _fill(db_session, template, "data_product", "p-3", {"limitacoes": "template default"})
        db_session.query(ComplianceTemplateValueDb).filter_by(
            entity_type="data_product", entity_id="p-3",
        ).update({"is_default": True})
        written, _ = cte.apply_imported_values(
            db_session, entity_type="data_product", entity_id="p-3",
            values={"limitacoes": "mine"}, user_email="u@example.com",
        )
        row = db_session.query(ComplianceTemplateValueDb).filter_by(
            entity_type="data_product", entity_id="p-3",
        ).one()
        assert written == ["limitacoes"]
        assert (row.value, row.is_default) == ("mine", False)

    @pytest.mark.parametrize("bad", ["NaN", "Infinity", "1e999", float("inf")])
    def test_non_finite_numbers_are_not_written(self, db_session, bad):
        template = _template(db_session, "data_product")
        written, rest = cte.apply_imported_values(
            db_session, entity_type="data_product", entity_id="p-2",
            values={"refresh-hours": bad}, user_email="u@example.com",
        )
        assert (written, list(rest)) == ([], ["refresh-hours"])
        assert _stored(db_session, template, "data_product", "p-2") == {}


def _checker(log: list, denied: dict):
    """A ``PermissionChecker`` stand-in: records the checks, raises for ``denied``."""
    def _make(feature_id, level):
        async def _check(request, user, auth_manager):
            log.append((feature_id, level.value))
            if feature_id in denied:
                raise HTTPException(status_code=denied[feature_id])
        return _check
    return _make


_USER = SimpleNamespace(email="u@example.com", username="u")


class TestAccess:

    @pytest.mark.parametrize("denied,values", [
        ({}, True),
        ({"compliance-template-values": 403}, False),
    ])
    def test_import_needs_read_write(self, denied, values):
        log: list = []
        with patch("src.common.authorization.PermissionChecker", side_effect=_checker(log, denied)):
            imp = asyncio.run(cte.import_access(None, _USER, None))
        assert imp.can_write_values is values
        assert imp.user_email == "u@example.com"
        assert log == [("compliance-template-values", "Read/Write")]

    @pytest.mark.parametrize("denied,values", [
        ({}, True),
        ({"compliance-template-values": 403}, False),
    ])
    def test_read_needs_the_values_feature_read_only(self, denied, values):
        log: list = []
        with patch("src.common.authorization.PermissionChecker", side_effect=_checker(log, denied)):
            access = asyncio.run(cte.read_access(None, _USER, None))
        assert log == [("compliance-template-values", "Read-only")]
        assert access.may_read_product() is values

    @pytest.mark.parametrize("admin", [True, False])
    def test_import_knows_the_importer_for_the_owner_rule(self, admin):
        user = SimpleNamespace(email="u@example.com", username="u", groups=["data-producers"])
        with patch("src.common.authorization.PermissionChecker", side_effect=_checker([], {})), \
                patch("src.common.product_read_rule.is_product_read_admin", return_value=admin):
            imp = asyncio.run(cte.import_access(None, user, None))
        assert (imp.is_product_admin, imp.username, imp.groups) == (
            admin, "u", ["data-producers"],
        )

    def test_other_errors_propagate(self):
        with patch(
            "src.common.authorization.PermissionChecker",
            side_effect=_checker([], {"compliance-template-values": 500}),
        ):
            with pytest.raises(HTTPException):
                asyncio.run(cte.import_access(None, _USER, None))


class TestRoutes:
    """The routes pass the user's rights to the manager and audit what was written."""

    def test_export_passes_the_read_access(self):
        from fastapi import BackgroundTasks

        from src.routes import data_product_routes as routes

        access = cte.ValuesReadAccess(values=True)
        seen = {}

        def _build(product_id, db, compliance_read):
            seen["access"] = compliance_read
            return {"name": "Orders"}

        manager = SimpleNamespace(
            build_odps_export=_build, get_product=lambda product_id: SimpleNamespace(id=product_id),
        )

        async def _read(request, user, auth_manager):
            return access

        with patch.object(cte, "read_access", side_effect=_read), \
                patch.object(routes, "_caller_can_read_product", return_value=True):
            resp = asyncio.run(routes.export_odps(
                "p-1", request=SimpleNamespace(client=None), db=None,
                audit_manager=SimpleNamespace(log_action_background=lambda **kw: None),
                current_user=_USER, background_tasks=BackgroundTasks(), manager=manager,
                _=True, user=_USER, auth_manager=None,
            ))
        assert seen["access"] is access
        assert yaml.safe_load(resp.body) == {"name": "Orders"}

    @pytest.mark.parametrize("product", [None, SimpleNamespace(id="p-1")])
    def test_export_of_a_product_the_caller_cannot_read_answers_404(self, product):
        """The product page's read gate: an unreadable product is a missing one."""
        from fastapi import BackgroundTasks

        from src.routes import data_product_routes as routes

        def _build(*args, **kwargs):
            raise AssertionError("an unreadable product is never exported")

        manager = SimpleNamespace(build_odps_export=_build, get_product=lambda product_id: product)
        with patch.object(routes, "_caller_can_read_product", return_value=False):
            with pytest.raises(HTTPException) as caught:
                asyncio.run(routes.export_odps(
                    "p-1", request=SimpleNamespace(client=None), db=None,
                    audit_manager=SimpleNamespace(log_action_background=lambda **kw: None),
                    current_user=_USER, background_tasks=BackgroundTasks(), manager=manager,
                    _=True, user=_USER, auth_manager=None,
                ))
        assert (caught.value.status_code, caught.value.detail) == (404, "Data product not found")

    def test_upload_audits_the_values_written(self):
        from src.models.import_results import BatchImportResult
        from src.routes import data_product_routes as routes

        imp = cte.ComplianceImport(user_email="u@example.com", can_write_values=True)
        logged = {}

        def _create(files, compliance_import, **kw):
            assert compliance_import is imp
            imp.record("data_product", "p-1", ["limitacoes"])
            return BatchImportResult()

        async def _access(request, user, auth_manager):
            return imp

        manager = SimpleNamespace(create_products_from_files=_create)
        audit = SimpleNamespace(log_action=lambda **kw: logged.update(kw))

        class _File:
            filename = "p.yaml"
            content_type = "application/x-yaml"
            size = 18

            async def read(self, n=-1):
                return b"kind: DataProduct"

            async def seek(self, pos):
                return None

        request = SimpleNamespace(client=None)
        with patch.object(cte, "import_access", side_effect=_access), \
                patch.object(routes, "user_has_feature_level", return_value=False):
            asyncio.run(routes.upload_data_products(
                request, db=None, audit_manager=audit, current_user=_USER, files=[_File()],
                create_missing_domains=False, adopt_ids=False, on_duplicate="skip",
                manager=manager, auth_manager=None, _=True, user=_USER,
            ))
        assert logged["details"]["compliance_values_written"] == [
            {"entityType": "data_product", "entityId": "p-1", "referenceIds": ["limitacoes"]},
        ]


class TestUnmatchedOnProductReads:
    """The product's unmatched values are not shown by the product API to everyone."""

    def _product(self, **extra):
        from src.models.data_products import DataProduct

        return DataProduct(
            id="p-1", status="draft", name="Orders",
            customProperties=[
                {"property": "tier", "value": "gold"},
                {"property": UNMATCHED, "value": '{"limitacoes": "x"}'},
            ],
            **extra,
        )

    def test_the_api_model_hides_them_unless_asked(self):
        from src.models.data_products import SHOW_COMPLIANCE_UNMATCHED

        product = self._product()
        for dumped in (product.model_dump(), product.model_dump(mode="json", by_alias=True)):
            props = dumped.get("customProperties") or dumped.get("custom_properties")
            assert [p["property"] for p in props] == ["tier"]
        shown = product.model_dump(context={SHOW_COMPLIANCE_UNMATCHED: True})
        assert [p["property"] for p in shown["customProperties"]] == ["tier", UNMATCHED]
        # Internal code still sees them (the gated ODPS export reads them).
        assert [p.property for p in product.customProperties] == ["tier", UNMATCHED]

    @pytest.mark.parametrize("allowed", [True, False])
    def test_get_product_shows_them_only_to_a_values_reader(self, allowed):
        from src.routes import data_product_routes as routes

        product = self._product()
        manager = SimpleNamespace(get_product=lambda product_id: product)

        async def _read(request, user, auth_manager):
            return cte.ValuesReadAccess(values=allowed)

        with patch.object(cte, "read_access", side_effect=_read), \
                patch.object(routes, "_caller_can_read_product", return_value=True):
            body = asyncio.run(routes.get_data_product(
                "p-1", request=None, db=None, current_user=_USER, manager=manager, _=True,
                user=_USER, auth_manager=None,
            ))
        names = [p["property"] for p in body["customProperties"]]
        assert (UNMATCHED in names) is allowed

    def test_an_edit_keeps_them_and_a_new_version_copies_them(self, db_session):
        from src.repositories.data_products_repository import DataProductRepository

        _template(db_session, "data_product")
        manager, product_id = _upload(
            db_session, _product_doc({"unknown": 1}), _importer(),
        )
        # A repository of its own: another unit test leaves the shared one patched.
        manager._repo = DataProductRepository(DataProductDb)
        product = manager.get_product(product_id)
        # What the UI sends back: the product as the API shows it.
        update = product.model_dump(by_alias=False, exclude_none=True)
        update["customProperties"] = [{"property": "tier", "value": "platinum"}]
        manager.update_product(product_id, update)
        props = _product_props(db_session, product_id)
        assert props["tier"] == "platinum"
        assert json.loads(props[UNMATCHED]) == {"unknown": 1}

        from src.models.data_products import NewVersionRequest

        new = manager.create_new_version(product_id, NewVersionRequest(new_version="2.0.0"))
        assert json.loads(_product_props(db_session, new.id)[UNMATCHED]) == {"unknown": 1}

    @pytest.mark.parametrize("keep", [True, False])
    def test_an_edit_that_sends_them_replaces_them_only_when_allowed(self, db_session, keep):
        """The assistant and MCP tools send raw payloads: only a caller with values
        read/write (``keep_compliance_unmatched=False``) replaces the stored entry."""
        from src.repositories.data_products_repository import DataProductRepository

        _template(db_session, "data_product")
        manager, product_id = _upload(db_session, _product_doc({"unknown": 1}), _importer())
        manager._repo = DataProductRepository(DataProductDb)
        forged = {"property": UNMATCHED, "value": {"forged": 1}}
        manager.update_product(
            product_id, {"customProperties": [{"property": "tier", "value": "gold"}, forged]},
            keep_compliance_unmatched=keep,
        )
        assert json.loads(_product_props(db_session, product_id)[UNMATCHED]) == (
            {"unknown": 1} if keep else {"forged": 1}
        )

    def test_a_create_never_stores_them(self, db_session):
        manager = DataProductsManager(db=db_session)
        created = manager.create_product({
            "name": "Orders", "version": "1.0.0", "status": "draft",
            "customProperties": [
                {"property": "tier", "value": "gold"},
                {"property": UNMATCHED, "value": json.dumps({"forged": 1})},
            ],
        })
        assert list(_product_props(db_session, created.id)) == ["tier"]
