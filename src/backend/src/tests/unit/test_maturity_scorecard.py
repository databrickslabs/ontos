"""The maturity scorecard of table and view assets (``controller/maturity_scorecard``)."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

from unittest.mock import MagicMock

import pytest

from src.controller import maturity_scorecard as sc
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.business_owners import BusinessOwnerDb
from src.db_models.business_roles import BusinessRoleDb
from src.db_models.data_domains import DataDomain
from src.db_models.domain_associations import EntityDomainAssociationDb
from src.db_models.maturity import MaturitySnapshotDb
from src.repositories.maturity_repository import maturity_repo

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def _gates(*specs):
    """specs: (level_order, name, passed[, required[, evaluated]])"""
    out = []
    for spec in specs:
        order, name, passed = spec[:3]
        gate = {"level_order": order, "level_name": f"L{order}", "policy_id": f"p-{name}",
                "policy_name": name, "required": spec[3] if len(spec) > 3 else True,
                "passed": passed}
        if len(spec) > 4 and spec[4] is False:
            gate["evaluated"] = False
        out.append(gate)
    return json.dumps(out)


@pytest.fixture
def env(db_session):
    db = db_session
    kinds = {n: AssetTypeDb(name=n, category="data") for n in ("Table", "View", "Dashboard")}
    db.add_all(kinds.values())
    maturity_repo.create(db, name="One", level_order=1, entity_type="Asset", color="blue")
    maturity_repo.create(db, name="Two", level_order=2, entity_type="Asset")
    db.flush()

    def asset(name, location, kind="Table"):
        row = AssetDb(name=name, asset_type_id=kinds[kind].id, platform="databricks",
                      location=location, status="active")
        db.add(row)
        db.flush()
        return row

    def snap(row, order, *, gates=None, minutes_ago=0, total_levels=2, snap_id=None):
        db.add(MaturitySnapshotDb(
            id=snap_id or uuid.uuid4(), entity_type="Asset", entity_id=str(row.id),
            achieved_level_order=order, achieved_level_name=None if order is None else f"L{order}",
            total_levels=total_levels, gate_results_json=gates,
            evaluated_at=NOW - timedelta(minutes=minutes_ago),
        ))
        db.flush()

    return db, asset, snap


def _card(db, flt, **kwargs):
    """The scorecard of a user who reads every UC table."""
    kwargs.setdefault("get_workspace_client", MagicMock)
    kwargs.setdefault("user_key", "")
    return sc.build_scorecard(db, flt, **kwargs)


@pytest.fixture(autouse=True)
def _fresh_uc_read_cache():
    sc._read_cache.clear()
    yield
    sc._read_cache.clear()


def _by_order(card):
    return {lv.level_order: lv.count for lv in card.levels}


def test_counts_levels_below_first_and_never_evaluated_apart(env):
    db, asset, snap = env
    snap(asset("a", "cat.s1.a"), 2)
    snap(asset("b", "cat.s1.b"), 1)
    snap(asset("c", "cat.s1.c"), None)
    asset("d", "cat.s1.d")  # never evaluated
    snap(asset("e", "cat.s1.e"), None, total_levels=0)  # taken with no levels: not evaluated
    asset("board", "cat.s1.board", kind="Dashboard")  # not a table or view

    card = _card(db, sc.normalize_filter())

    assert (card.total, card.evaluated) == (5, 3)
    assert (card.never_evaluated, card.below_first_level) == (2, 1)
    assert card.at_or_above_first_level == 2
    assert card.pct_at_or_above_first_level == 40.0
    assert _by_order(card) == {1: 1, 2: 1}
    assert [lv.name for lv in card.levels] == ["One", "Two"]


def test_the_latest_snapshot_wins_and_a_tie_goes_to_the_highest_id(env):
    db, asset, snap = env
    older = asset("older", "cat.s1.older")
    snap(older, 2, minutes_ago=10)
    snap(older, None, minutes_ago=1)  # newer: no level
    tie = asset("tie", "cat.s1.tie")
    snap(tie, 1, snap_id=uuid.UUID(int=1))
    snap(tie, 2, snap_id=uuid.UUID(int=2))  # same time, higher id

    card = _card(db, sc.normalize_filter())

    assert (card.below_first_level, _by_order(card)) == (1, {1: 0, 2: 1})


def test_groups_by_catalog_and_schema(env):
    db, asset, snap = env
    snap(asset("a", "Cat.s1.a"), 1)
    snap(asset("b", "cat.s2.b"), None)
    asset("c", "other.s1.c")
    asset("nowhere", None)

    by_catalog = {g.key: g for g in _card(
        db, sc.normalize_filter(), group_by="catalog").groups}
    by_schema = {g.key: g for g in _card(
        db, sc.normalize_filter(), group_by="schema").groups}

    assert set(by_catalog) == {"cat", "other", None}
    assert (by_catalog["cat"].total, by_catalog["cat"].at_or_above_first_level) == (2, 1)
    assert set(by_schema) == {"cat.s1", "cat.s2", "other.s1", None}
    assert by_schema["cat.s2"].below_first_level == 1


def test_an_asset_with_two_domains_counts_in_each_group_and_once_in_the_total(env):
    db, asset, snap = env
    finance = DataDomain(id="d-fin", name="Finance", created_by="t")
    sales = DataDomain(id="d-sal", name="Sales", created_by="t")
    db.add_all([finance, sales])
    db.flush()
    both = asset("both", "cat.s1.both")
    snap(both, 1)
    only = asset("only", "cat.s1.only")
    asset("none", "cat.s1.none")
    for row, dom in [(both, finance), (both, sales), (only, finance)]:
        db.add(EntityDomainAssociationDb(domain_id=dom.id, entity_type="asset",
                                         entity_id=str(row.id)))
    db.flush()

    card = _card(db, sc.normalize_filter(), group_by="domain")

    groups = {g.key: g for g in card.groups}
    assert card.total == 3
    assert (groups["d-fin"].total, groups["d-sal"].total, groups[None].total) == (2, 1, 1)
    assert groups["d-fin"].label == "Finance"
    filtered = _card(db, sc.normalize_filter(domain="d-sal"))
    assert filtered.total == 1


def test_filters_by_catalog_schema_owner_and_type(env):
    db, asset, snap = env
    role = BusinessRoleDb(name=f"Owner-{uuid.uuid4().hex[:6]}")
    db.add(role)
    db.flush()
    mine = asset("mine", "cat.s1.mine", kind="View")
    asset("theirs", "cat.s2.theirs")
    for row, email, active in [(mine, "me@x.com", True), (mine, "old@x.com", False)]:
        db.add(BusinessOwnerDb(object_type="asset", object_id=str(row.id), role_id=role.id,
                               user_email=email, is_active=active))
    db.flush()

    assert _card(db, sc.normalize_filter(catalog="cat", schema_name="s2")).total == 1
    assert _card(db, sc.normalize_filter(owner="me@x.com")).total == 1
    assert _card(db, sc.normalize_filter(owner="old@x.com")).total == 0
    assert _card(db, sc.normalize_filter(asset_type="view")).total == 1


def test_a_user_counts_only_the_assets_they_may_read(env):
    db, asset, snap = env
    visible = asset("visible", "cat.s1.v")
    snap(visible, 1)
    snap(asset("hidden", "cat.s1.h"), 1)

    card = _card(db, sc.normalize_filter(), restrict_ids={str(visible.id)})
    nothing = _card(db, sc.normalize_filter(), restrict_ids=set(),
                                 group_by="catalog")

    assert card.total == 1
    assert (nothing.total, nothing.groups, nothing.top_failing_gates) == (0, [], [])
    assert nothing.pct_at_or_above_first_level is None


def test_top_failing_gates_count_only_the_next_levels_required_gates(env):
    db, asset, snap = env
    # Reached nothing: next level is 1. Fails "owner"; "tags" is optional.
    for n in range(2):
        snap(asset(f"n{n}", f"cat.s1.n{n}"), None, gates=_gates(
            (1, "owner", False), (1, "tags", False, False), (2, "desc", False)))
    # Reached 1: next level is 2; level 1's passed gate, level 2 "desc" fails.
    snap(asset("r", "cat.s1.r"), 1, gates=_gates((1, "owner", True), (2, "desc", False)))
    # Reached 1 and the table couldn't be read: "desc" not evaluated, neither failed nor passed.
    snap(asset("u", "cat.s1.u"), 1,
         gates=_gates((1, "owner", True), (2, "desc", False, True, False)))
    # Reached the top level: nothing above.
    snap(asset("top", "cat.s1.top"), 2, gates=_gates((1, "owner", True), (2, "desc", True)))

    gates = _card(db, sc.normalize_filter()).top_failing_gates

    assert [(g.name, g.level_order, g.failing_assets, g.not_evaluated_assets)
            for g in gates] == [("owner", 1, 2, 0), ("desc", 2, 1, 1)]


def test_a_bad_filter_raises_a_coded_error(env):
    db, _asset, _snap = env
    with pytest.raises(sc.ScorecardParamError) as err:
        sc.normalize_filter(schema_name="s1")
    assert err.value.code == "maturity_scorecard_param_invalid"
    with pytest.raises(sc.ScorecardParamError):
        sc.normalize_filter(asset_type="dashboard")
    with pytest.raises(sc.ScorecardParamError):
        sc.validate_group_by("owner")


def test_the_csv_has_one_row_per_group_and_guards_formulas(env):
    db, asset, snap = env
    snap(asset("a", "cat.s1.a"), 1)
    asset("b", "=cmd.s1.b")

    text = sc.breakdown_csv(_card(db, sc.normalize_filter(), group_by="catalog"))

    lines = text.strip().split("\r\n")
    assert lines[0] == ("group_by,key,label,total,never_evaluated,below_first_level,One,Two,"
                        "at_or_above_first_level,pct_at_or_above_first_level")
    assert "catalog,cat,cat,1,0,0,1,0,1,100.0" in lines
    assert any(line.startswith("catalog,'=cmd,") for line in lines)


# --- a snapshot is counted only for a user who reads its UC table ---------------------

def _ws_reading(*readable):
    """A workspace client that reads only the given UC tables."""
    from databricks.sdk.errors import PermissionDenied

    ws = MagicMock()

    def get(full_name):
        if full_name not in readable:
            raise PermissionDenied(f"no SELECT on {full_name}")
        return MagicMock()

    ws.tables.get.side_effect = get
    return ws


def _two_assets(env):
    db, asset, snap = env
    for name, order in (("a", 2), ("b", 2)):
        row = asset(name, f"cat.s1.{name}")
        snap(row, order, gates=_gates((2, "Docs", True), (1, "Desc", True)))
    low = asset("c", "cat.s1.c")
    snap(low, 1, gates=_gates((1, "Desc", True), (2, "Docs", False)))
    return db


def test_assets_the_user_cannot_read_in_uc_add_no_level_and_no_gate(env):
    db = _two_assets(env)
    ws = _ws_reading("cat.s1.a")

    card = _card(db, sc.normalize_filter(), get_workspace_client=lambda: ws)

    # b and c stay in the total, as never evaluated: what a user without a snapshot sees
    assert (card.total, card.evaluated, card.never_evaluated) == (3, 1, 2)
    assert _by_order(card) == {1: 0, 2: 1}
    assert card.top_failing_gates == []


def test_a_user_who_reads_every_table_sees_every_level_and_gate(env):
    db = _two_assets(env)
    ws = _ws_reading("cat.s1.a", "cat.s1.b", "cat.s1.c")

    card = _card(db, sc.normalize_filter(), get_workspace_client=lambda: ws)

    assert (card.total, card.evaluated, card.never_evaluated) == (3, 3, 0)
    assert _by_order(card) == {1: 1, 2: 2}
    assert [(g.name, g.failing_assets) for g in card.top_failing_gates] == [("Docs", 1)]


def test_the_groups_count_only_the_snapshots_the_user_may_read(env):
    db = _two_assets(env)

    card = _card(db, sc.normalize_filter(), group_by="schema",
                 get_workspace_client=lambda: _ws_reading("cat.s1.c"))

    group = card.groups[0]
    assert (group.total, group.evaluated, group.never_evaluated) == (3, 1, 2)
    assert card.top_failing_gates[0].failing_assets == 1


def test_a_snapshot_is_gated_by_the_table_it_was_evaluated_against(env):
    db, asset, snap = env
    row = asset("moved", "cat.s1.new")
    table_gate = [{"level_order": 1, "policy_id": "p", "policy_name": "Desc",
                   "passed": True, "uc_table_name": "cat.s1.old"}]
    snap(row, 1, gates=json.dumps(table_gate))

    # Reads the table the asset points to now, not the one the snapshot came from
    new_only = _card(db, sc.normalize_filter(),
                     get_workspace_client=lambda: _ws_reading("cat.s1.new"))
    old_too = _card(db, sc.normalize_filter(),
                    get_workspace_client=lambda: _ws_reading("cat.s1.old"))

    assert new_only.evaluated == 0
    assert old_too.evaluated == 1


def test_unreadable_gate_results_hide_the_snapshot(env):
    db, asset, snap = env
    snap(asset("bad", "cat.s1.bad"), 1, gates="{not json")

    card = _card(db, sc.normalize_filter())

    assert (card.total, card.evaluated) == (1, 0)


def test_a_uc_lookup_error_or_a_missing_client_fails_closed(env):
    db = _two_assets(env)
    broken = MagicMock()
    broken.tables.get.side_effect = RuntimeError("UC is down")

    def no_client():
        raise RuntimeError("client could not be built")

    for factory in (lambda: broken, no_client, lambda: None):
        card = _card(db, sc.normalize_filter(), get_workspace_client=factory)

        assert (card.total, card.evaluated) == (3, 0)
        assert card.top_failing_gates == []


def test_each_uc_table_is_read_once_per_scorecard(env):
    db, asset, snap = env
    for i in range(5):
        snap(asset(f"t{i}", "cat.s1.same"), 1, gates=_gates((1, "Desc", True)))
    ws = _ws_reading("cat.s1.same")

    card = _card(db, sc.normalize_filter(), get_workspace_client=lambda: ws)

    assert card.evaluated == 5
    assert ws.tables.get.call_count == 1


def test_a_second_scorecard_of_the_same_user_does_not_read_uc_again(env):
    db = _two_assets(env)
    ws = _ws_reading("cat.s1.a")
    kwargs = dict(get_workspace_client=lambda: ws, user_key="ann@x.com")

    first = _card(db, sc.normalize_filter(), **kwargs)
    reads = ws.tables.get.call_count
    second = _card(db, sc.normalize_filter(), group_by="schema", **kwargs)

    assert reads == 3  # one per distinct table, the refused ones too
    assert ws.tables.get.call_count == reads
    assert (second.total, second.evaluated) == (first.total, first.evaluated) == (3, 1)


def test_another_user_reads_uc_with_their_own_client(env):
    db = _two_assets(env)
    ann, bob = _ws_reading("cat.s1.a"), _ws_reading("cat.s1.b", "cat.s1.c")

    _card(db, sc.normalize_filter(), get_workspace_client=lambda: ann, user_key="ann")
    card = _card(db, sc.normalize_filter(), get_workspace_client=lambda: bob, user_key="bob")

    assert bob.tables.get.call_count == 3
    assert (card.evaluated, _by_order(card)) == (2, {1: 1, 2: 1})


def test_a_cached_answer_expires(env, monkeypatch):
    db = _two_assets(env)
    ws = _ws_reading("cat.s1.a")
    kwargs = dict(get_workspace_client=lambda: ws, user_key="ann")
    _card(db, sc.normalize_filter(), **kwargs)
    now = sc.time.monotonic()
    monkeypatch.setattr(sc.time, "monotonic", lambda: now + sc.UC_READ_TTL_SECONDS + 1)

    _card(db, sc.normalize_filter(), **kwargs)

    assert ws.tables.get.call_count == 6


def test_no_client_is_never_cached(env):
    db = _two_assets(env)
    ws = _ws_reading("cat.s1.a")

    def no_client():
        raise RuntimeError("down")

    assert _card(db, sc.normalize_filter(), get_workspace_client=no_client,
                 user_key="ann").evaluated == 0
    assert _card(db, sc.normalize_filter(), get_workspace_client=lambda: ws,
                 user_key="ann").evaluated == 1


def test_the_snapshot_queries_are_limited_to_the_population(env):
    from sqlalchemy import event

    db, asset, snap = env
    mine = asset("mine", "cat.s1.mine")
    snap(mine, 1, gates=_gates((1, "Desc", True)))
    other = asset("other", "cat.s2.other")
    snap(other, 1, gates=_gates((1, "Desc", True)))
    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if "maturity_snapshots" in statement:
            statements.append((statement, parameters))

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", capture)
    try:
        card = _card(db, sc.normalize_filter(catalog="cat", schema_name="s1"))
    finally:
        event.remove(engine, "before_cursor_execute", capture)

    assert card.total == 1
    assert len(statements) == 2  # levels and gate results
    for statement, parameters in statements:
        assert "entity_id IN" in statement
        assert str(mine.id) in repr(parameters)
        assert str(other.id) not in repr(parameters)
