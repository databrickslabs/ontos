"""uc_tag_sync publishes certification and deprecation as system.certification_status
(#1835): mapping, removal tracking, missing privilege, drift and dry run.

UC is an in-memory tag store: the functions that read and write tags are patched.
"""

import importlib.util
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

_JOB_DIR = Path(__file__).resolve().parents[2] / "workflows" / "uc_tag_sync"
KEY = "system.certification_status"
TABLE = "main.sales.orders"
CERT_CFG = {
    "entity_type": "certification", "mapping": "certification_status", "enabled": True,
    "tag_key_format": KEY, "tag_value_format": "{CERTIFICATION.STATUS}",
}
NAME_CFG = {
    "entity_type": "data_product", "enabled": True,
    "tag_key_format": "ontos_product_name", "tag_value_format": "{PRODUCT.NAME}",
}


@pytest.fixture(scope="module")
def ts():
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
    spec = importlib.util.spec_from_file_location("uc_tag_sync_cert_under_test",
                                                  _JOB_DIR / "uc_tag_sync.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    yield module
    for name in added:
        sys.modules.pop(name, None)


@pytest.fixture
def uc(ts, monkeypatch):
    """In-memory UC tags: (type, fqn) -> {key: value}; ``deny`` makes writes fail."""
    store = {}
    deny = {"on": False}

    def existing(_spark, object_type, name, prefix):
        return {k: v for k, v in store.get((object_type, name), {}).items()
                if k.startswith(prefix)}

    def assign(_spark, object_type, name, key, value):
        if deny["on"]:
            raise RuntimeError("PERMISSION_DENIED: User does not have ASSIGN on /secret/path")
        store.setdefault((object_type, name), {})[key] = value

    def unassign(_spark, object_type, name, key):
        if deny["on"]:
            raise RuntimeError("PERMISSION_DENIED: nope")
        store.get((object_type, name), {}).pop(key, None)

    monkeypatch.setattr(ts, "get_existing_prefixed_tags", existing)
    monkeypatch.setattr(ts, "assign_tag", assign)
    monkeypatch.setattr(ts, "unassign_tag", unassign)
    monkeypatch.setattr(ts, "TAG_SQL_SLEEP", lambda _s: None)
    store["deny"] = deny
    return store


def _dataset(ts, fqn=TABLE, **extra):
    cat, sch, tbl = fqn.split(".")
    base = dict(contract_id=None, contract_name=None, contract_version=None,
                contract_status=None, product_id="p1", product_name="orders",
                product_version="1", product_status="active", domain_id=None,
                domain_name=None, semantic_links=[])
    base.update(extra)
    return ts.DatasetTagInfo(fqn=fqn, catalog=cat, schema=sch, table=tbl, **base)


def _run(ts, datasets, previous, *, dry_run=False, sot=False, configs=None):
    mapping = ts.CertificationMapping(source_of_truth=sot)
    ts.apply_certification_status(datasets, mapping)
    return ts.sync_tags(None, None, datasets, ts.DirectLinkInfos(),
                        configs or [CERT_CFG, NAME_CFG], ts.TagOwnership.from_configs(
                            configs or [CERT_CFG, NAME_CFG]),
                        previous=previous, dry_run=dry_run, cert_source_of_truth=sot)


# --- Mapping --------------------------------------------------------------------------

@pytest.mark.parametrize("extra, expected", [
    ({"product_certification_level": 2}, "certified"),
    ({"contract_certification_level": 1}, "certified"),
    ({"asset_certification_level": 3}, "certified"),
    ({"product_certification_level": 0}, None),
    ({}, None),
    ({"product_certification_level": 3, "product_status": "deprecated"}, "deprecated"),
    ({"product_certification_level": 3, "contract_status": "Retired"}, "deprecated"),
    ({"product_status": "retired"}, "deprecated"),
    ({"product_status": "draft", "product_certification_level": 1}, "certified"),
])
def test_default_mapping(ts, extra, expected):
    assert ts.derive_certification_status(_dataset(ts, **extra),
                                          ts.CertificationMapping()) == expected


def test_the_minimum_level_and_statuses_come_from_the_entry(ts):
    mapping = ts.CertificationMapping.from_config(
        {"min_level": "3", "deprecated_statuses": "Sunset, old", "source_of_truth": "true"})

    assert mapping == ts.CertificationMapping(3, frozenset({"sunset", "old"}), True)
    assert ts.derive_certification_status(
        _dataset(ts, product_certification_level=2), mapping) is None
    assert ts.derive_certification_status(
        _dataset(ts, product_certification_level=3), mapping) == "certified"
    assert ts.derive_certification_status(
        _dataset(ts, product_status="sunset"), mapping) == "deprecated"
    assert ts.CertificationMapping.from_config({"min_level": "x"}).min_level == 1


@pytest.mark.parametrize("raw", [[], "", " , "])
def test_an_empty_deprecated_list_turns_the_deprecation_mapping_off(ts, raw):
    mapping = ts.CertificationMapping.from_config({"deprecated_statuses": raw})

    assert mapping.deprecated_statuses == frozenset()
    assert ts.derive_certification_status(
        _dataset(ts, product_status="deprecated", product_certification_level=1),
        mapping) == "certified"


def test_an_unset_deprecated_list_keeps_the_defaults(ts):
    for config in ({}, {"deprecated_statuses": None}, None):
        assert ts.CertificationMapping.from_config(config).deprecated_statuses == frozenset(
            {"deprecated", "retired"})


def test_the_default_entry_ships_disabled_and_keeps_the_dotted_key(ts):
    workflow = yaml.safe_load((_JOB_DIR / "uc_tag_sync.yaml").read_text())
    param = next(p for p in workflow["configurable_parameters"]
                 if p["name"] == "tag_sync_configs")
    entry = next(e for e in param["default"] if e.get("mapping") == "certification_status")

    assert entry["enabled"] is False and entry["entity_type"] == "certification"
    assert ts.sanitize_tag_key(entry["tag_key_format"], system_ok=True) == KEY
    assert ts.sanitize_tag_key("a.b") == "a_b"


def test_a_certification_entry_without_enabled_is_off(ts):
    """Writing the system tag is unchecked on a workspace: an entry that does not say
    ``enabled: true`` writes nothing, owns no key and removes nothing."""
    bare = {k: v for k, v in CERT_CFG.items() if k != "enabled"}
    d = _dataset(ts, product_certification_level=1)
    ts.apply_certification_status([d], ts.CertificationMapping())

    assert ts.entry_enabled(bare) is False
    assert ts.entry_enabled({**bare, "enabled": True}) is True
    assert ts.entry_enabled({**bare, "enabled": False}) is False
    assert ts.entry_enabled({"entity_type": "data_product"}) is True
    assert ts.certification_config([bare]) is None
    assert ts.build_desired_for_dataset(d, [bare]) == {}
    assert KEY not in ts.TagOwnership.from_configs([bare]).exact
    assert ts.certification_config([{**bare, "enabled": True}]) is not None


def test_the_model_turns_a_certification_entry_without_enabled_off():
    from src.models.workflow_configurations import TagSyncConfig

    fields = {"tag_key_format": KEY, "tag_value_format": "{CERTIFICATION.STATUS}"}
    assert TagSyncConfig(entity_type="certification", **fields).enabled is False
    assert TagSyncConfig(entity_type="certification", enabled=True, **fields).enabled is True
    assert TagSyncConfig(entity_type="data_product", **fields).enabled is True


def test_only_a_certification_entry_writes_the_system_tag(ts):
    other = {"entity_type": "data_product", "enabled": True,
             "tag_key_format": KEY, "tag_value_format": "{PRODUCT.NAME}"}
    d = _dataset(ts, product_certification_level=1)
    ts.apply_certification_status([d], ts.CertificationMapping())

    assert ts.build_desired_for_dataset(d, [other]) == {
        "system_certification_status": "orders"}
    assert ts.build_desired_for_dataset(d, [CERT_CFG]) == {KEY: "certified"}
    assert KEY not in ts.TagOwnership.from_configs([other]).exact
    assert ts.sanitize_tag_key(KEY) == "system_certification_status"


def test_the_model_accepts_the_system_key_for_a_certification_entry_only():
    from src.models.workflow_configurations import TagSyncConfig

    TagSyncConfig.validate_tag_key(KEY, entity_type="certification")
    for entity_type in (None, "data_product", "asset"):
        with pytest.raises(ValueError):
            TagSyncConfig.validate_tag_key(KEY, entity_type=entity_type)


def test_levels_travel_from_the_deciding_product_and_contract_through_the_merge(ts):
    contract = _dataset(ts, contract_id="c1", contract_name="c", contract_certification_level=2,
                        product_certification_level=None)
    asset = _dataset(ts, asset_id="a1", asset_type_name="Table", asset_certification_level=3)

    [merged] = ts.merge_dataset_tag_infos([contract], [asset])

    assert merged.contract_certification_level == 2
    assert merged.asset_certification_level == 3


@pytest.mark.parametrize("levels", [(1, 3), (3, 1), (None, 3), (3, None)])
def test_two_assets_on_one_table_keep_the_higher_level(ts, levels):
    assets = [_dataset(ts, asset_id=f"a{i}", asset_type_name="Table",
                       asset_certification_level=level) for i, level in enumerate(levels)]

    [merged] = ts.merge_dataset_tag_infos([], assets)

    assert merged.asset_certification_level == 3


def test_the_status_is_a_table_tag_only_and_not_a_legacy_gate(ts):
    d = _dataset(ts, product_certification_level=1)
    ts.apply_certification_status([d], ts.CertificationMapping())

    assert ts.build_desired_for_dataset(d, [CERT_CFG]) == {KEY: "certified"}
    schema, catalog = ts.aggregate_parent_desired([d], [CERT_CFG, NAME_CFG])
    assert schema == {"main.sales": {"ontos_product_name": "orders"}}
    assert catalog == {"main": {"ontos_product_name": "orders"}}
    assert ts.legacy_cleanup_gate_prefix([CERT_CFG, NAME_CFG], "x_") == "ontos_product_name"
    assert KEY in ts.TagOwnership.from_configs([CERT_CFG]).exact


# --- Expiry ---------------------------------------------------------------------------

NOW = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)


def _rows(entity, expires_at):
    """One reader row whose ``entity`` (product / contract / asset) has level 2."""
    level = {f"{entity}_certification_level": 2,
             f"{entity}_certification_expires_at": expires_at}
    if entity == "asset":
        return "asset", [{"asset_id": "a1", "physical_name": TABLE,
                          "asset_type_name": "Table", **level}]
    return "contract", [{"object_id": "o1", "physical_name": TABLE, "contract_id": "c1",
                         "contract_name": "c", "contract_status": "active",
                         "product_id": "p1", "product_name": "orders",
                         "product_status": "active", **level}]


def _built(ts, entity, expires_at):
    source, rows = _rows(entity, expires_at)
    build = ts.build_asset_tag_infos if source == "asset" else ts.build_dataset_tag_infos
    [d] = build(rows, None, None, now=NOW)
    ts.apply_certification_status([d], ts.CertificationMapping())
    return d


@pytest.mark.parametrize("entity", ["product", "contract", "asset"])
@pytest.mark.parametrize("expires_at, expected", [
    (None, "certified"),
    (NOW + timedelta(seconds=1), "certified"),
    (NOW, None),  # at the run's start: expired
    (NOW - timedelta(days=1), None),
    ((NOW - timedelta(days=1)).replace(tzinfo=None), None),  # naive = UTC
    ((NOW - timedelta(days=1)).isoformat(), None),
    ("not a timestamp", None),
])
def test_an_expired_certification_is_not_certified(ts, entity, expires_at, expected):
    d = _built(ts, entity, expires_at)

    assert getattr(d, f"{entity}_certification_level") == (2 if expected else None)
    assert d.certification_status == expected


@pytest.mark.parametrize("entity", ["product", "contract", "asset"])
@pytest.mark.parametrize("own, inherited, expires_at, expected", [
    (None, 2, None, 2),  # certified only through inheritance
    (1, 3, None, 3),  # max(own, inherited), as in the app
    (3, 1, None, 3),
    (None, 2, NOW - timedelta(days=1), None),  # expired: not certified at all
])
def test_the_effective_level_is_max_of_own_and_inherited(ts, entity, own, inherited,
                                                          expires_at, expected):
    source, rows = _rows(entity, expires_at)
    rows[0][f"{entity}_certification_level"] = own
    rows[0][f"{entity}_inherited_certification_level"] = inherited
    build = ts.build_asset_tag_infos if source == "asset" else ts.build_dataset_tag_infos

    [d] = build(rows, None, None, now=NOW)

    assert getattr(d, f"{entity}_certification_level") == expected
    ts.apply_certification_status([d], ts.CertificationMapping())
    assert d.certification_status == ("certified" if expected else None)


def test_an_output_port_product_whose_certification_expired_is_not_certified(ts):
    row = {"physical_name": TABLE, "product_id": "p1", "product_name": "orders",
           "product_status": "active", "product_certification_level": 2,
           "product_certification_expires_at": NOW - timedelta(minutes=1)}

    [d] = ts.build_output_port_tag_infos([row], None, None, now=NOW)

    assert d.product_certification_level is None


@pytest.mark.parametrize("entity", ["product", "contract", "asset"])
def test_a_certification_that_expires_removes_the_tag_ontos_set(ts, uc, entity):
    first = _run(ts, [_built(ts, entity, NOW + timedelta(days=1))], previous={})
    assert uc[("TABLE", TABLE)][KEY] == "certified"

    second = _run(ts, [_built(ts, entity, NOW - timedelta(days=1))],
                  previous=first.delivered)

    assert KEY not in uc[("TABLE", TABLE)]
    assert second.cert_report == [f"REMOVE TABLE {TABLE} {KEY}: certified -> -"]


# --- Writes, removal tracking ---------------------------------------------------------

def test_certify_then_revoke_removes_only_what_ontos_set(ts, uc):
    d = _dataset(ts, product_certification_level=2)
    first = _run(ts, [d], previous={})

    assert uc[("TABLE", TABLE)][KEY] == "certified"
    assert first.cert_report == [f"SET TABLE {TABLE} {KEY}: - -> certified"]

    revoked = _dataset(ts)
    second = _run(ts, [revoked], previous=first.delivered)

    assert KEY not in uc[("TABLE", TABLE)]
    assert second.cert_report == [f"REMOVE TABLE {TABLE} {KEY}: certified -> -"]


def test_deprecated_wins_over_certified_and_changes_the_value(ts, uc):
    first = _run(ts, [_dataset(ts, product_certification_level=2)], previous={})
    d = _dataset(ts, product_certification_level=2, product_status="deprecated")

    second = _run(ts, [d], previous=first.delivered)

    assert uc[("TABLE", TABLE)][KEY] == "deprecated"
    assert second.cert_report == [f"CHANGE TABLE {TABLE} {KEY}: certified -> deprecated"]


def test_a_certification_made_in_unity_catalog_is_never_removed(ts, uc):
    uc[("TABLE", TABLE)] = {KEY: "certified"}
    # Ontos has no certification and never wrote the tag
    result = _run(ts, [_dataset(ts)], previous={})

    assert uc[("TABLE", TABLE)][KEY] == "certified"
    assert result.cert_report == [] and result.cert_drift == []


def test_a_table_that_lost_its_link_loses_the_tag_it_set(ts, uc):
    first = _run(ts, [_dataset(ts, product_certification_level=2)], previous={})

    gone = _run(ts, [], previous=first.delivered)

    assert KEY not in uc[("TABLE", TABLE)]
    assert gone.cert_report == [f"REMOVE TABLE {TABLE} {KEY}: certified -> -"]


# --- Drift ----------------------------------------------------------------------------

def test_a_different_value_set_in_unity_catalog_is_drift_and_left_alone(ts, uc):
    uc[("TABLE", TABLE)] = {KEY: "deprecated"}

    result = _run(ts, [_dataset(ts, product_certification_level=2)], previous={})

    assert uc[("TABLE", TABLE)][KEY] == "deprecated"
    assert result.cert_drift == [f"DRIFT TABLE {TABLE} {KEY}: deprecated -> certified"]
    assert result.cert_report == []
    assert KEY not in result.delivered["TABLE"].get(TABLE, {})


def test_a_value_changed_outside_ontos_after_ontos_set_it_is_drift(ts, uc):
    first = _run(ts, [_dataset(ts, product_certification_level=2)], previous={})
    uc[("TABLE", TABLE)][KEY] = "deprecated"

    second = _run(ts, [_dataset(ts, product_certification_level=2)], previous=first.delivered)

    assert uc[("TABLE", TABLE)][KEY] == "deprecated"
    assert len(second.cert_drift) == 1
    # The value in UC is not Ontos's: it is no longer recorded as delivered, so it is
    # never removed or overwritten later, even if it comes to equal an old record.
    assert KEY not in second.delivered["TABLE"].get(TABLE, {})
    uc[("TABLE", TABLE)][KEY] = "certified"
    third = _run(ts, [_dataset(ts)], previous=second.delivered)
    assert uc[("TABLE", TABLE)][KEY] == "certified"
    assert third.cert_report == []


def test_source_of_truth_overwrites_the_drifted_value(ts, uc):
    uc[("TABLE", TABLE)] = {KEY: "deprecated"}

    result = _run(ts, [_dataset(ts, product_certification_level=2)], previous={}, sot=True)

    assert uc[("TABLE", TABLE)][KEY] == "certified"
    assert result.cert_drift == []
    assert result.cert_report == [f"OVERWRITE TABLE {TABLE} {KEY}: deprecated -> certified"]


@pytest.mark.parametrize("sot", [True, False])
def test_source_of_truth_adopts_a_matching_value_already_in_unity_catalog(ts, uc, sot):
    uc[("TABLE", TABLE)] = {KEY: "certified"}

    first = _run(ts, [_dataset(ts, product_certification_level=2)], previous={}, sot=sot)
    assert first.cert_report == []
    second = _run(ts, [_dataset(ts)], previous=first.delivered, sot=sot)

    if sot:  # Ontos decertified it: the tag goes
        assert KEY not in uc[("TABLE", TABLE)]
        assert second.cert_report == [f"REMOVE TABLE {TABLE} {KEY}: certified -> -"]
    else:  # not Ontos's: it stays
        assert uc[("TABLE", TABLE)][KEY] == "certified"
        assert second.cert_report == []


def test_a_partial_run_says_its_drift_list_can_hold_the_jobs_own_values(ts, uc):
    first = _run(ts, [_dataset(ts, product_certification_level=2)], previous={})
    d = _dataset(ts, product_certification_level=2, product_status="deprecated")
    ts.apply_certification_status([d], ts.CertificationMapping())
    # A --limit run: the record isn't passed, so the job's own value looks like drift.
    partial = ts.sync_tags(None, None, [d], ts.DirectLinkInfos(), [CERT_CFG],
                           ts.TagOwnership.from_configs([CERT_CFG]),
                           previous=first.delivered, partial=True)

    assert len(partial.cert_drift) == 1
    lines = ts.certification_summary(partial, dry_run=False, partial=True)
    assert "--limit is set" in lines[-1] and "listed as drift" in lines[-1]
    assert not any("--limit" in line
                   for line in ts.certification_summary(partial, dry_run=False, partial=False))


def test_the_summary_lists_failed_writes_apart_from_the_changes(ts):
    result = ts.SyncResult(cert_report=["SET TABLE a.b.c system.certification_status: - -> "
                                        "certified"],
                           errors=[f"uc_cert_status_privilege_missing: TABLE a.b.d key={KEY}",
                                   "Failed to assign tag x to TABLE a.b.e: boom"])

    lines = ts.certification_summary(result, dry_run=False, partial=False)

    assert lines[0] == "Certification status: 1 change(s) were made"
    assert lines[2] == "Certification status: 1 write(s) failed (not made)"
    assert lines[3] == f"  - uc_cert_status_privilege_missing: TABLE a.b.d key={KEY}"
    assert len(lines) == 4


# --- Dry run --------------------------------------------------------------------------

def test_a_dry_run_writes_nothing_and_reports_what_a_real_run_does(ts, uc):
    uc[("TABLE", "main.sales.old")] = {}
    datasets = lambda: [_dataset(ts, product_certification_level=2),  # noqa: E731
                        _dataset(ts, fqn="main.sales.old", product_status="retired")]
    before = {k: dict(v) for k, v in uc.items() if k != "deny"}

    dry = _run(ts, datasets(), previous={}, dry_run=True)

    assert {k: v for k, v in uc.items() if k != "deny"} == before
    real = _run(ts, datasets(), previous={})
    assert dry.cert_report == real.cert_report
    assert len(real.cert_report) == 2
    assert uc[("TABLE", "main.sales.old")][KEY] == "deprecated"


# --- Missing privilege ----------------------------------------------------------------

def test_a_missing_privilege_is_reported_per_target_with_a_code_not_the_error_text(ts, uc):
    uc["deny"]["on"] = True

    result = _run(ts, [_dataset(ts, product_certification_level=2)], previous={},
                  configs=[CERT_CFG])

    assert result.errors == [f"uc_cert_status_privilege_missing: TABLE {TABLE} key={KEY}"]
    assert result.failed_objects == [f"TABLE {TABLE}"]
    assert KEY not in result.delivered["TABLE"].get(TABLE, {})


@pytest.mark.parametrize("step", ["set", "remove", "unlink"])
def test_a_failed_write_is_not_reported_as_a_change(ts, uc, step):
    first = _run(ts, [_dataset(ts, product_certification_level=2)], previous={},
                 configs=[CERT_CFG])
    uc["deny"]["on"] = True

    if step == "set":
        uc[("TABLE", TABLE)].clear()
        result = _run(ts, [_dataset(ts, product_certification_level=2)], previous={},
                      configs=[CERT_CFG])
    elif step == "remove":  # still linked, no longer certified
        result = _run(ts, [_dataset(ts)], previous=first.delivered, configs=[CERT_CFG])
    else:  # the table lost its link
        result = _run(ts, [], previous=first.delivered, configs=[CERT_CFG])

    assert result.cert_report == []
    assert [e.split(":")[0] for e in result.errors] == ["uc_cert_status_privilege_missing"]


class _SparkError(Exception):
    def __init__(self, error_class, message):
        super().__init__(message)
        self._class = error_class

    def getErrorClass(self):  # noqa: N802 - the PySpark name
        return self._class


class _SdkError(Exception):
    def __init__(self, error_code, message):
        super().__init__(message)
        self.error_code = error_code


@pytest.mark.parametrize("error, privilege", [
    (RuntimeError("PERMISSION_DENIED: User does not have ASSIGN"), True),
    (RuntimeError("[INSUFFICIENT_PERMISSIONS] Insufficient privileges"), True),
    (_SparkError("INSUFFICIENT_PERMISSIONS", "boom"), True),
    (_SdkError("PERMISSION_DENIED", "boom"), True),
    # The statement or another error naming a privilege is not a missing privilege.
    (RuntimeError("UNASSIGN TAG failed on main.sales.orders"), False),
    (RuntimeError("[INVALID_PARAMETER_VALUE] SET TAG needs ASSIGN and APPLY TAG"), False),
    (_SparkError("INTERNAL_ERROR", "PERMISSION_DENIED while ALTER TABLE ... ASSIGN"), False),
    (_SdkError("UNAUTHORIZED_LIKE", "UNAUTHORIZED"), False),
])
def test_only_a_permission_error_class_is_a_missing_privilege(ts, error, privilege):
    line = ts.system_tag_error(ts.CERT_ERROR_WRITE, "TABLE", TABLE, KEY, error)

    code = "uc_cert_status_privilege_missing" if privilege else "uc_cert_status_write_failed"
    assert line == f"{code}: TABLE {TABLE} key={KEY}"
