"""Merge semantics of an asset's ``properties`` on update (#1629): the helper, and the
schema check on what a merge changes."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from rdflib import ConjunctiveGraph, URIRef

from src.common.errors import ConflictError, ValidationError
from src.controller.assets_manager import AssetsManager
from src.controller.ontology_schema_manager import OntologySchemaManager
from src.db_models.assets import AssetDb, AssetTypeDb
from src.models.assets import (
    METRIC_VIEW_PROPERTY, AssetUpdate, same_instant, same_json_value, updated_public_properties,
)

TTL = Path(__file__).resolve().parents[2] / "data" / "taxonomies" / "ontos-ontology.ttl"
STORED = {"a": 1, "b": "x", METRIC_VIEW_PROPERTY: {"source": "s"}}


class TestUpdatedPublicProperties:
    def test_replace_is_the_sent_object(self):
        assert updated_public_properties({"c": 2}, STORED, "replace") == {"c": 2}

    def test_replace_with_null_is_empty(self):
        assert updated_public_properties(None, STORED, "replace") == {}

    def test_replace_keeps_a_sent_null_value(self):
        assert updated_public_properties({"a": None}, STORED, "replace") == {"a": None}

    def test_merge_sets_the_sent_keys_and_keeps_the_others(self):
        assert updated_public_properties({"b": "y", "c": 2}, STORED, "merge") == {
            "a": 1, "b": "y", "c": 2}

    def test_merge_removes_a_key_sent_as_null(self):
        assert updated_public_properties({"a": None, "zz": None}, STORED, "merge") == {"b": "x"}

    @pytest.mark.parametrize("sent", [None, {}])
    def test_merge_with_nothing_sent_is_the_stored_public_properties(self, sent):
        assert updated_public_properties(sent, STORED, "merge") == {"a": 1, "b": "x"}

    @pytest.mark.parametrize("mode", ["replace", "merge"])
    def test_internal_keys_are_never_in_the_result(self, mode):
        result = updated_public_properties({METRIC_VIEW_PROPERTY: None, "c": 1}, STORED, mode)
        assert METRIC_VIEW_PROPERTY not in result

    def test_the_stored_dict_is_not_changed(self):
        stored = {"a": 1}
        updated_public_properties({"a": None}, stored, "merge")
        assert stored == {"a": 1}


def test_same_instant_treats_naive_as_utc():
    aware = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    assert same_instant(aware.replace(tzinfo=None), aware)
    assert same_instant(aware.astimezone(timezone(timedelta(hours=2))), aware)
    assert not same_instant(aware, aware + timedelta(microseconds=1))
    assert not same_instant(aware + timedelta(milliseconds=1), aware)
    assert not same_instant(None, aware)


def test_same_instant_accepts_a_millisecond_client_timestamp():
    stored = datetime(2026, 1, 1, 12, 0, 0, 123456, tzinfo=timezone.utc)
    assert same_instant(stored, stored.replace(microsecond=123000))
    assert not same_instant(stored, stored.replace(microsecond=124000))
    assert not same_instant(stored, stored.replace(microsecond=0))


def test_same_json_value_tells_json_types_apart():
    assert same_json_value({"a": [1, {"b": True}]}, {"a": [1, {"b": True}]})
    assert not same_json_value({"a": 1}, {"a": True})
    assert not same_json_value({"a": 1}, {"a": 1.0})
    assert not same_json_value([1], [1, 2])
    assert not same_json_value({"a": 1}, {"b": 1})


@pytest.fixture(scope="module")
def osm():
    graph = ConjunctiveGraph()
    graph.get_context(URIRef(OntologySchemaManager.BASE_ONTOLOGY_CONTEXT)).parse(
        str(TTL), format="turtle")
    return OntologySchemaManager(SimpleNamespace(_graph=graph))


def _type(db, name):
    found = db.query(AssetTypeDb).filter(AssetTypeDb.name == name).first()
    if found:
        return found
    created = AssetTypeDb(name=name)
    db.add(created)
    db.flush()
    return created


def _column(db, properties):
    column = AssetDb(name="c", asset_type_id=_type(db, "Column").id, properties=properties)
    db.add(column)
    db.flush()
    return column


def _merge(db, osm, asset, properties, **kwargs):
    return AssetsManager(ontology_schema_manager=osm).update_asset(
        db, asset_id=asset.id,
        asset_in=AssetUpdate(properties=properties, properties_mode="merge", **kwargs),
        current_user_id="alice@example.com",
    )


def test_a_merged_value_is_checked_against_the_schema(db_session, osm):
    column = _column(db_session, {"data_type": "DATE"})

    with pytest.raises(ValidationError):
        _merge(db_session, osm, column, {"isPrimaryKey": "yes"})


def test_a_stored_value_the_schema_refuses_does_not_block_a_merge_of_another_key(
        db_session, osm):
    column = _column(db_session, {"isPrimaryKey": "yes"})

    updated = _merge(db_session, osm, column, {"isNullable": True})

    assert updated.properties == {"isPrimaryKey": "yes", "isNullable": True}


def test_removing_a_stored_value_the_schema_refuses_is_allowed(db_session, osm):
    column = _column(db_session, {"isPrimaryKey": "yes", "data_type": "DATE"})

    updated = _merge(db_session, osm, column, {"isPrimaryKey": None})

    assert updated.properties == {"data_type": "DATE"}


def test_a_merge_with_a_type_change_checks_every_resulting_property(db_session, osm):
    """The kept properties were never checked against the new type."""
    other = _type(db_session, "Table")
    column = _column(db_session, {"isPrimaryKey": "yes"})
    manager = AssetsManager(ontology_schema_manager=osm)
    manager._validate_properties = lambda db, type_id, props: (_ for _ in ()).throw(
        ValidationError(f"checked {sorted(props)}"))

    with pytest.raises(ValidationError, match=r"\['isNullable', 'isPrimaryKey'\]"):
        manager.update_asset(
            db_session, asset_id=column.id,
            asset_in=AssetUpdate(asset_type_id=other.id, properties={"isNullable": True},
                                 properties_mode="merge"),
            current_user_id="alice@example.com",
        )


def test_a_merge_that_changes_nothing_is_not_a_properties_change(db_session, osm, monkeypatch):
    from src.controller import assets_manager as module

    logged = []
    monkeypatch.setattr(module.change_log_manager, "log_change_with_details",
                        lambda db, **kw: logged.append(kw["details"]["changed_fields"]))
    column = _column(db_session, {"data_type": "DATE"})

    _merge(db_session, osm, column, {"data_type": "DATE"}, name="renamed")

    assert logged == [["name"]]


def test_a_stale_expected_updated_at_is_a_conflict(db_session, osm):
    column = _column(db_session, {"data_type": "DATE"})
    db_session.refresh(column)

    with pytest.raises(ConflictError):
        _merge(db_session, osm, column, {"data_type": "INT"},
               expected_updated_at=datetime(2000, 1, 1, tzinfo=timezone.utc))
    db_session.expire_all()
    assert db_session.get(AssetDb, column.id).properties == {"data_type": "DATE"}
