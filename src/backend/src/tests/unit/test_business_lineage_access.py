"""Lineage read gates (routes/business_lineage_routes.py) — the predicates the
lineage walk applies to every product and contract it adds (PR #973 review)."""

from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from src.controller.model_lineage import LineageAccess
from src.db_models.data_contracts import DataContractDb
from src.models.users import UserInfo
from src.routes import business_lineage_routes as routes

ME = "Me@Example.com"


def _user(email=ME, groups=None):
    return UserInfo(email=email, username=email, user=email, ip=None, groups=groups or [])


def _contract(db_session, *, status="active", draft_owner=None, family=None, team=None,
              created_by=None):
    c = DataContractDb(
        id=str(uuid4()), name=f"c-{uuid4().hex[:6]}", version="1.0.0",
        version_family_id=family or str(uuid4()), status=status,
        draft_owner_id=draft_owner, owner_team_id=team, created_by=created_by,
    )
    db_session.add(c)
    db_session.flush()
    return c


@pytest.fixture
def no_teams(monkeypatch):
    from src.controller import teams_manager as tm
    monkeypatch.setattr(tm.teams_manager, "get_teams_for_user", lambda db, email, groups: [])


def _access(db_session, admin=False, user=None):
    return routes.build_lineage_access(SimpleNamespace(), db_session, user or _user(), admin)


def test_published_contract_is_readable(db_session, no_teams):
    assert _access(db_session).can_read_contract(_contract(db_session, status="active"))
    assert _access(db_session).can_read_contract(_contract(db_session, status="deprecated"))


def test_published_contract_stamped_by_another_user_is_readable(db_session, no_teams):
    """The stamp hides a personal draft only (#1372): a published row is published."""
    for status in ("active", "deprecated"):
        row = _contract(db_session, status=status, draft_owner="someone-else@example.com")
        assert _access(db_session).can_read_contract(row), status


def test_other_users_personal_draft_is_hidden(db_session, no_teams):
    row = _contract(db_session, status="draft", draft_owner="someone-else@example.com")
    assert not _access(db_session).can_read_contract(row)


def test_other_users_personal_draft_is_hidden_from_the_owning_team(db_session, monkeypatch):
    from src.controller import teams_manager as tm
    monkeypatch.setattr(tm.teams_manager, "get_teams_for_user",
                        lambda db, email, groups: [SimpleNamespace(id="team-1")])
    row = _contract(db_session, status="draft", draft_owner="someone-else@example.com", team="team-1")
    assert not _access(db_session).can_read_contract(row)


def test_stamped_in_flight_contract_follows_the_family_rule(db_session, monkeypatch):
    """A ``proposed`` row stamped by another user is read like any unpublished row."""
    from src.controller import teams_manager as tm
    monkeypatch.setattr(tm.teams_manager, "get_teams_for_user",
                        lambda db, email, groups: [SimpleNamespace(id="team-1")])
    mine = _contract(db_session, status="proposed", draft_owner="someone-else@example.com", team="team-1")
    other = _contract(db_session, status="proposed", draft_owner="someone-else@example.com", team="team-2")
    access = _access(db_session)
    assert access.can_read_contract(mine)
    assert not access.can_read_contract(other)


def test_lineage_agrees_with_the_contract_read_by_id(db_session, monkeypatch):
    """Every combination, compared with ``DataContractsManager.can_read_contract``."""
    from src.controller import teams_manager as tm
    from src.controller.data_contracts_manager import DataContractsManager
    monkeypatch.setattr(tm.teams_manager, "get_teams_for_user",
                        lambda db, email, groups: [SimpleNamespace(id="team-1")])
    manager = DataContractsManager.__new__(DataContractsManager)
    rows = [
        _contract(db_session, status=status, draft_owner=owner, team=team, created_by=creator)
        for status in ("draft", "proposed", "approved", "active", "deprecated", "retired")
        for owner in (None, ME, "someone-else@example.com")
        for team in (None, "team-1", "team-2")
        for creator in (None, ME, "someone-else@example.com")
    ]
    access = _access(db_session)
    for row in rows:
        expected = manager.can_read_contract(
            db_session, row, is_admin=False, caller_email=ME, caller_team_ids={"team-1"},
            caller_username=ME,
        )
        assert access.can_read_contract(row) is expected, (
            row.status, row.draft_owner_id, row.owner_team_id, row.created_by)


def test_the_creator_reads_an_unpublished_contract_without_a_team(db_session, no_teams):
    assert _access(db_session).can_read_contract(
        _contract(db_session, status="proposed", created_by="me@example.com"))
    assert not _access(db_session).can_read_contract(
        _contract(db_session, status="proposed", created_by="someone-else@example.com"))
    assert not _access(db_session).can_read_contract(
        _contract(db_session, status="proposed", created_by=ME, team="team-9"))


def test_own_personal_draft_matches_case_insensitively(db_session, no_teams):
    row = _contract(db_session, status="draft", draft_owner="me@example.com")
    assert _access(db_session).can_read_contract(row)


def test_unpublished_contract_hidden_from_consumers(db_session, no_teams):
    for status in ("draft", "proposed", "under_review", "approved", "retired"):
        assert not _access(db_session).can_read_contract(_contract(db_session, status=status)), status


def test_elevated_via_family_ownership_or_team(db_session, monkeypatch):
    family = str(uuid4())
    _contract(db_session, status="active", draft_owner=None, family=family)
    owned_elsewhere = _contract(db_session, status="draft", family=str(uuid4()))
    _contract(db_session, status="active", draft_owner="me@example.com", family=owned_elsewhere.version_family_id)

    from src.controller import teams_manager as tm
    monkeypatch.setattr(tm.teams_manager, "get_teams_for_user",
                        lambda db, email, groups: [SimpleNamespace(id="team-1")])
    team_draft = _contract(db_session, status="proposed", team="team-1")
    other_team_draft = _contract(db_session, status="proposed", team="team-2")

    access = _access(db_session)
    assert access.can_read_contract(owned_elsewhere)  # caller authored a version in the family
    assert access.can_read_contract(team_draft)
    assert not access.can_read_contract(other_team_draft)


def test_admin_sees_everything(db_session, no_teams):
    row = _contract(db_session, status="draft", draft_owner="someone-else@example.com")
    assert _access(db_session, admin=True).can_read_contract(row)


def test_product_gate_delegates_to_product_route(db_session, monkeypatch):
    from src.routes import data_product_routes
    seen = []
    monkeypatch.setattr(data_product_routes, "_caller_can_read_product",
                        lambda request, db, user, manager, row: seen.append(row) or False)
    row = SimpleNamespace(id="p1")
    assert _access(db_session).can_read_product(row) is False
    assert seen == [row]


@pytest.mark.asyncio
async def test_feature_admin_check_fails_closed(monkeypatch):
    import src.common.authorization as authz

    async def boom(**kwargs):
        raise RuntimeError("auth down")

    monkeypatch.setattr(authz, "is_user_feature_admin", boom)
    assert await routes.contracts_feature_admin(SimpleNamespace(), _user()) is False


@pytest.mark.parametrize("route", ["get_business_lineage", "get_impact_analysis"])
def test_routes_always_pass_access(db_session, route):
    manager = MagicMock()
    fn = getattr(routes, route)
    kwargs = dict(entity_type="DataProduct", entity_id="p1", request=SimpleNamespace(), db=db_session,
                  current_user=_user(), contracts_admin=False, max_depth=2, manager=manager)
    if route == "get_business_lineage":
        kwargs["direction"] = None
    fn(**kwargs)
    access = manager.get_business_lineage.call_args.kwargs["access"]
    assert isinstance(access, LineageAccess)


def test_a_padded_draft_stamp_is_the_callers_as_in_the_manager(db_session, no_teams):
    """Trimmed as ``DataContractsManager._owns_draft`` does (Isaac review)."""
    row = _contract(db_session, status="draft", draft_owner=f"  {ME.upper()} ")
    assert _access(db_session).can_read_contract(row)


def test_lineage_and_the_manager_share_the_creator_rule(db_session, no_teams, monkeypatch):
    """Lineage asks ``DataContractsManager._creator_reads``: no second copy of the rule."""
    from src.controller.data_contracts_manager import DataContractsManager

    calls = []
    real = DataContractsManager._creator_reads

    def _spy(row, identities):
        calls.append(identities)
        return real(row, identities)

    monkeypatch.setattr(DataContractsManager, "_creator_reads", staticmethod(_spy))
    row = _contract(db_session, status="proposed", created_by="me@example.com")
    assert _access(db_session).can_read_contract(row)
    assert calls == [{"me@example.com"}]


def test_the_system_stamp_opens_no_lineage_contract(db_session, no_teams):
    row = _contract(db_session, status="proposed", created_by="system")
    assert not _access(db_session, user=_user(email="system")).can_read_contract(row)
