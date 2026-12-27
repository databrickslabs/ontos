"""uc_tag_sync marks tables with the presence tag of each native UC domain (#600, #2033).

A native UC domain tags its members with a governed tag named after the domain's
tag_key and an empty value: ``SET TAGS ('Sales')``. Covers the tag without a value
(desired state, SQL text, reconcile equality and removal), the opt-in
``data_domain`` entry with the ``uc_domain_presence`` mapping (linked domains only,
several domains, exact key, invalid names) and that existing configs are unchanged.
"""

import importlib.util
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml

_JOB_DIR = Path(__file__).resolve().parents[2] / "workflows" / "uc_tag_sync"
TABLE = "main.sales.orders"
PRESENCE_CFG = {
    "entity_type": "data_domain", "mapping": "uc_domain_presence", "enabled": True,
    "tag_key_format": "", "tag_value_format": "",
}
DOMAIN_CFG = {
    "entity_type": "data_domain", "enabled": True,
    "tag_key_format": "ontos_data_domain_name", "tag_value_format": "{DOMAIN.NAME}",
}


@pytest.fixture(scope="module")
def tag_sync():
    """Load the job script by path; pyspark is stubbed when missing."""
    added = []
    if "pyspark.sql" not in sys.modules:
        try:
            import pyspark.sql  # noqa: F401
        except ImportError:
            pyspark = types.ModuleType("pyspark")
            pyspark_sql = types.ModuleType("pyspark.sql")
            pyspark_sql.SparkSession = object
            pyspark.sql = pyspark_sql
            sys.modules["pyspark"] = pyspark
            sys.modules["pyspark.sql"] = pyspark_sql
            added = ["pyspark", "pyspark.sql"]
    spec = importlib.util.spec_from_file_location("uc_tag_sync_uc_domain_under_test",
                                                  _JOB_DIR / "uc_tag_sync.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    yield module
    for name in added:
        sys.modules.pop(name, None)


def _dataset(tag_sync, domain="Sales", additional=(), linked=None, fqn=TABLE):
    cat, sch, tbl = fqn.split(".")
    d = tag_sync.DatasetTagInfo(
        fqn=fqn, catalog=cat, schema=sch, table=tbl,
        contract_id=None, contract_name=None, contract_version=None, contract_status=None,
        product_id=None, product_name=None, product_version=None, product_status=None,
        domain_id="d-1" if domain else None, domain_name=domain, semantic_links=[],
        additional_domain_names=list(additional),
    )
    tag_sync.mark_uc_linked_domains(
        [d], {domain, *additional} if linked is None else set(linked))
    return d


# --- assign_tag -----------------------------------------------------------------------


def _sql_of(tag_sync, value, key="Sales"):
    spark = MagicMock()
    tag_sync.assign_tag(spark, "TABLE", TABLE, key, value)
    return spark.sql.call_args.args[0]


def test_a_presence_tag_is_set_with_the_key_only(tag_sync):
    assert _sql_of(tag_sync, None) == f"ALTER TABLE {TABLE} SET TAGS ('Sales')"


def test_a_valued_tag_keeps_the_key_equals_value_form(tag_sync):
    assert _sql_of(tag_sync, "it's") == f"ALTER TABLE {TABLE} SET TAGS ('Sales' = 'it''s')"
    assert _sql_of(tag_sync, "") == f"ALTER TABLE {TABLE} SET TAGS ('Sales' = '')"


def test_a_quote_in_a_key_is_escaped_in_both_forms(tag_sync):
    assert _sql_of(tag_sync, None, key="a'b").endswith("SET TAGS ('a''b')")
    assert _sql_of(tag_sync, "v", key="a'b").endswith("SET TAGS ('a''b' = 'v')")


# --- reconcile_tags -------------------------------------------------------------------


@pytest.fixture
def uc(tag_sync, monkeypatch):
    env = SimpleNamespace(existing={}, assigned=[], unassigned=[])
    monkeypatch.setattr(tag_sync, "get_existing_prefixed_tags",
                        lambda *_a: dict(env.existing))
    monkeypatch.setattr(tag_sync, "ensure_tag_key", lambda _ws, _k: None)
    monkeypatch.setattr(
        tag_sync, "assign_tag", lambda _s, _t, _n, k, v: env.assigned.append((k, v)))
    monkeypatch.setattr(
        tag_sync, "unassign_tag", lambda _s, _t, _n, k: env.unassigned.append(k))
    return env


def _reconcile(tag_sync, desired, **kwargs):
    return tag_sync.reconcile_tags(
        MagicMock(), MagicMock(), "TABLE", TABLE, desired,
        tag_sync.TagOwnership(), **kwargs)


def test_a_missing_presence_tag_is_assigned_without_a_value(tag_sync, uc):
    updated, removed, errors = _reconcile(tag_sync, {"Sales": None})
    assert (updated, removed, errors) == (1, 0, [])
    assert uc.assigned == [("Sales", None)]


def test_an_existing_empty_value_equals_a_presence_tag(tag_sync, uc):
    for stored in ("", None):
        uc.existing = {"Sales": stored}
        uc.assigned.clear()
        assert _reconcile(tag_sync, {"Sales": None}) == (0, 0, [])
        assert uc.assigned == []


def test_a_presence_tag_replaces_a_tag_with_a_value(tag_sync, uc):
    uc.existing = {"Sales": "true"}
    assert _reconcile(tag_sync, {"Sales": None})[0] == 1
    assert uc.assigned == [("Sales", None)]


def test_a_valued_tag_is_not_equal_to_an_empty_one(tag_sync, uc):
    uc.existing = {"k": ""}
    assert _reconcile(tag_sync, {"k": "v"})[0] == 1


def test_a_recorded_presence_tag_is_removed_when_no_longer_desired(tag_sync, uc):
    uc.existing = {"Sales": "", "Other": "x"}
    delivered = {}
    _updated, removed, _errors = _reconcile(
        tag_sync, {}, previously_delivered={"Sales": None}, delivered=delivered)
    assert removed == 1
    assert uc.unassigned == ["Sales"]
    assert delivered == {}


def test_a_presence_tag_the_job_did_not_record_stays(tag_sync, uc):
    uc.existing = {"Sales": ""}
    _reconcile(tag_sync, {}, previously_delivered={})
    assert uc.unassigned == []


def test_a_recorded_presence_tag_stays_recorded_when_unchanged(tag_sync, uc):
    uc.existing = {"Sales": ""}
    delivered = {}
    assert _reconcile(
        tag_sync, {"Sales": None}, previously_delivered={"Sales": None},
        delivered=delivered) == (0, 0, [])
    assert delivered == {"Sales": None}


def test_a_failed_presence_assignment_is_reported_without_a_value(tag_sync, uc, monkeypatch):
    def boom(*_a):
        raise ValueError("denied")
    monkeypatch.setattr(tag_sync, "assign_tag", boom)
    _updated, _removed, errors = _reconcile(tag_sync, {"Sales": None})
    assert errors == [f"Failed to assign tag Sales to TABLE {TABLE}: denied"]


# --- build_desired_for_dataset --------------------------------------------------------


def test_each_linked_domain_gets_its_own_presence_key(tag_sync):
    d = _dataset(tag_sync, "Sales", additional=["Finance", "Marketing"])
    assert tag_sync.build_desired_for_dataset(d, [PRESENCE_CFG]) == {
        "Finance": None, "Marketing": None, "Sales": None}


def test_only_domains_linked_to_uc_are_tagged(tag_sync):
    d = _dataset(tag_sync, "Sales", additional=["Finance"], linked=["Finance"])
    assert tag_sync.build_desired_for_dataset(d, [PRESENCE_CFG]) == {"Finance": None}
    d = _dataset(tag_sync, "Sales", linked=[])
    assert tag_sync.build_desired_for_dataset(d, [PRESENCE_CFG]) == {}


def test_a_dataset_without_domains_gets_no_presence_tag(tag_sync):
    d = _dataset(tag_sync, None)
    assert tag_sync.build_desired_for_dataset(d, [PRESENCE_CFG]) == {}


def test_the_key_is_the_exact_name_not_a_sanitized_one(tag_sync):
    d = _dataset(tag_sync, "Sales Europe", additional=["Core_Data"])
    desired = tag_sync.build_desired_for_dataset(d, [PRESENCE_CFG])
    assert set(desired) == {"Sales Europe", "Core_Data"}
    assert tag_sync.sanitize_tag_key("Sales Europe") == "Sales Europe"


@pytest.mark.parametrize("name", [
    "Sales-EU", "a.b", "a,b", "a:b", "a/b", "a=b", "a`b", "it's", "a\\b", " Sales",
    "Sales ", "a\nb", "x" * 256,
])
def test_a_name_that_cannot_be_a_tag_key_is_skipped_not_rewritten(tag_sync, name):
    assert not tag_sync.is_valid_uc_tag_key(name)
    d = _dataset(tag_sync, name, additional=["Finance"])
    assert tag_sync.build_desired_for_dataset(d, [PRESENCE_CFG]) == {"Finance": None}
    assert tag_sync.invalid_uc_domain_keys([d]) == [name]


def test_an_unlinked_invalid_name_is_not_reported(tag_sync):
    d = _dataset(tag_sync, "Sales-EU", linked=[])
    assert tag_sync.invalid_uc_domain_keys([d]) == []


def test_the_entry_is_opt_in(tag_sync):
    assert tag_sync.uc_domain_presence_configured([PRESENCE_CFG])
    assert not tag_sync.uc_domain_presence_configured([{**PRESENCE_CFG, "enabled": False}])
    assert not tag_sync.uc_domain_presence_configured([DOMAIN_CFG])
    d = _dataset(tag_sync)
    assert tag_sync.build_desired_for_dataset(d, [{**PRESENCE_CFG, "enabled": False}]) == {}


def test_the_presence_entry_does_not_change_the_data_domain_tag(tag_sync):
    d = _dataset(tag_sync, "Sales", additional=["Finance"])
    before = tag_sync.build_desired_for_dataset(d, [DOMAIN_CFG])
    assert before == {
        "ontos_data_domain_name": "Sales", "ontos_data_domain_name_1": "Finance"}
    both = tag_sync.build_desired_for_dataset(d, [DOMAIN_CFG, PRESENCE_CFG])
    assert both == {**before, "Sales": None, "Finance": None}


def test_a_data_domain_entry_without_a_value_format_is_still_dropped(tag_sync):
    d = _dataset(tag_sync, "Sales")
    cfg = {**DOMAIN_CFG, "tag_value_format": ""}
    assert tag_sync.build_desired_for_dataset(d, [cfg]) == {}


def test_valued_configs_build_the_same_tags_as_before(tag_sync):
    d = _dataset(tag_sync, "Sales", linked=[])
    d.contract_name = "c1"
    cfgs = [DOMAIN_CFG, {
        "entity_type": "data_contract", "enabled": True,
        "tag_key_format": "ontos_contract_name", "tag_value_format": "{CONTRACT.NAME}"}]
    assert tag_sync.build_desired_for_dataset(d, cfgs) == {
        "ontos_data_domain_name": "Sales", "ontos_contract_name": "c1"}


# --- Parents, ownership, reading ------------------------------------------------------


def test_presence_tags_are_not_aggregated_to_schemas_and_catalogs(tag_sync):
    d = _dataset(tag_sync, "Sales")
    schemas, catalogs = tag_sync.aggregate_parent_desired([d], [DOMAIN_CFG, PRESENCE_CFG])
    assert schemas == {"main.sales": {"ontos_data_domain_name": "Sales"}}
    assert catalogs == {"main": {"ontos_data_domain_name": "Sales"}}


def test_the_presence_entry_claims_no_tag_key_by_name(tag_sync):
    ownership = tag_sync.TagOwnership.from_configs([PRESENCE_CFG])
    assert ownership.exact == frozenset()
    assert tag_sync.duplicate_tag_keys([PRESENCE_CFG, PRESENCE_CFG]) == {}


def test_linked_domain_names_are_read_from_uc_domain_id(tag_sync):
    conn = MagicMock()
    conn.execute.return_value = [("Sales",), ("Finance",), (None,)]
    engine = MagicMock()
    engine.connect.return_value.__enter__.return_value = conn
    assert tag_sync.read_uc_linked_domain_names(engine) == {"Sales", "Finance"}
    assert "uc_domain_id IS NOT NULL" in str(conn.execute.call_args.args[0])


def test_a_linked_uc_root_under_an_ontos_parent_keeps_its_presence_tag(tag_sync):
    # Export with an anchor (and import under a target root) links UC root domains whose
    # Ontos parent_id is set. They must still be read as linked: a tag whose link is gone
    # counts as lost, and the job removes it from the domain's tables.
    from sqlalchemy import create_engine, text

    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE data_domains (id TEXT, name TEXT, parent_id TEXT, uc_domain_id TEXT)"
        ))
        conn.execute(text(
            "INSERT INTO data_domains VALUES "
            "('a', 'Anchor', NULL, NULL), ('1', 'Finance', 'a', 'uc-1'), "
            "('2', 'Sales', NULL, 'uc-2'), ('3', 'Unlinked', 'a', NULL), "
            "('4', 'Blank', NULL, '')"
        ))

    linked = tag_sync.read_uc_linked_domain_names(engine)

    assert linked == {"Finance", "Sales"}
    tables = [_dataset(tag_sync, domain="Finance", additional=("Sales", "Unlinked"))]
    tag_sync.mark_uc_linked_domains(tables, linked)
    assert tag_sync.uc_domain_tag_keys(tables[0]) == ["Finance", "Sales"]


def test_the_yaml_default_is_a_disabled_data_domain_mapping():
    workflow = yaml.safe_load((_JOB_DIR / "uc_tag_sync.yaml").read_text())
    param = next(p for p in workflow["configurable_parameters"]
                 if p["name"] == "tag_sync_configs")
    entries = [e for e in param["default"] if e.get("mapping") == "uc_domain_presence"]
    assert len(entries) == 1
    assert entries[0]["entity_type"] == "data_domain"
    assert entries[0]["enabled"] is False
    main = [e for e in param["default"]
            if e["entity_type"] == "data_domain" and not e.get("mapping")]
    assert [e["tag_key_format"] for e in main] == ["ontos_data_domain_name"]
