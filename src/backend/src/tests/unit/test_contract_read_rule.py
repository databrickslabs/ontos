"""The contract read rule shared by the list and the single-contract routes (PRD #442)."""
import uuid
from pathlib import Path

import pytest

from src.controller.data_contracts_manager import DataContractsManager
from src.db_models.data_contracts import DataContractDb

ME = "me@example.com"
OTHER = "someone-else@example.com"


@pytest.fixture
def manager():
    return DataContractsManager(data_dir=Path("/tmp"))


def _contract(db_session, *, status, draft_owner=None, family=None, team=None, created_by=None):
    cid = str(uuid.uuid4())
    row = DataContractDb(id=cid, name="orders", version="1.0.0", status=status,
                         version_family_id=family or cid, draft_owner_id=draft_owner,
                         owner_team_id=team, created_by=created_by)
    db_session.add(row)
    db_session.flush()
    return row


def _readable(manager, db_session, rows, *, admin=False, teams=(), email=ME, username=None):
    return manager.readable_contracts(
        db_session, rows, is_admin=admin, caller_email=email, caller_team_ids=set(teams),
        caller_username=username,
    )


def _can_read(manager, db_session, row, **kwargs):
    return bool(_readable(manager, db_session, [row], **kwargs))


def test_published_contracts_are_readable(manager, db_session):
    for status in ("active", "deprecated"):
        assert _can_read(manager, db_session, _contract(db_session, status=status)), status


@pytest.mark.parametrize("status", ["draft", "proposed", "under_review", "approved", "retired"])
def test_unpublished_contracts_need_elevation(manager, db_session, status):
    assert not _can_read(manager, db_session, _contract(db_session, status=status))


def test_another_users_personal_draft_is_not_readable_even_for_the_team(manager, db_session):
    row = _contract(db_session, status="draft", draft_owner=OTHER, team="team-1")
    assert not _can_read(manager, db_session, row, teams=["team-1"])


@pytest.mark.parametrize("status", ["active", "deprecated"])
def test_published_contracts_with_another_users_draft_owner_are_readable(
        manager, db_session, status):
    """The owner stamp only makes a draft personal; a published row is readable by everyone."""
    row = _contract(db_session, status=status, draft_owner=OTHER)
    assert _can_read(manager, db_session, row)


def test_only_the_personal_draft_of_another_user_is_dropped(manager, db_session):
    published = _contract(db_session, status="active", draft_owner=OTHER)
    personal = _contract(db_session, status="draft", draft_owner=OTHER)
    assert _readable(manager, db_session, [personal, published]) == [published]


def test_own_personal_draft_is_readable(manager, db_session):
    assert _can_read(manager, db_session, _contract(db_session, status="draft", draft_owner=ME))


def test_owning_team_members_read_the_teams_unpublished_versions(manager, db_session):
    team_row = _contract(db_session, status="proposed", team="team-1")
    other_team_row = _contract(db_session, status="proposed", team="team-2")
    assert _can_read(manager, db_session, team_row, teams=["team-1"])
    assert not _can_read(manager, db_session, other_team_row, teams=["team-1"])


def test_authoring_any_version_elevates_the_family(manager, db_session):
    proposed = _contract(db_session, status="under_review")
    _contract(db_session, status="draft", draft_owner=ME, family=proposed.version_family_id)
    assert _can_read(manager, db_session, proposed)


def test_elevated_callers_read_retired_versions_as_in_the_expanded_list(manager, db_session):
    retired = _contract(db_session, status="retired", team="team-1")
    assert _can_read(manager, db_session, retired, teams=["team-1"])


def test_feature_admins_read_everything(manager, db_session):
    rows = [
        _contract(db_session, status="draft", draft_owner=OTHER),
        _contract(db_session, status="proposed"),
        _contract(db_session, status="retired"),
    ]
    assert _readable(manager, db_session, rows, admin=True) == rows


def test_readable_contracts_keeps_the_order_and_drops_the_rest(manager, db_session):
    active = _contract(db_session, status="active")
    hidden = _contract(db_session, status="proposed")
    deprecated = _contract(db_session, status="deprecated")
    assert _readable(manager, db_session, [deprecated, hidden, active]) == [deprecated, active]


def test_list_uses_the_same_rule(manager, db_session):
    """The list keeps what the rule allows (no personal draft of another user here: the list
    and the read rule differ only there)."""
    rows = [
        _contract(db_session, status="active"),
        _contract(db_session, status="active", draft_owner=OTHER),
        _contract(db_session, status="deprecated", draft_owner=OTHER),
        _contract(db_session, status="proposed"),
        _contract(db_session, status="proposed", team="team-1"),
        _contract(db_session, status="retired"),
    ]
    listed, _counts = manager._query_contracts(
        db_session, is_admin=False, latest_only=False,
        caller_email=ME, caller_team_ids={"team-1"},
    )
    listed_ids = {c.id for c in listed}
    expected = {c.id for c in _readable(manager, db_session, rows, teams=["team-1"])}
    assert listed_ids & {c.id for c in rows} == expected


# --- The creator of a contract without an owning team (#1941 follow-up) -------

CREATOR_NAME = "me"  # a username that isn't the email


@pytest.mark.parametrize("status", ["draft", "proposed", "under_review", "approved", "retired"])
def test_the_creator_reads_an_unpublished_contract_without_a_team(manager, db_session, status):
    row = _contract(db_session, status=status, created_by=ME)
    assert _can_read(manager, db_session, row)


@pytest.mark.parametrize("created_by,email,username", [
    (ME, ME, None),  # by email
    (CREATOR_NAME, OTHER, CREATOR_NAME),  # by username
    ("  Me@Example.COM ", ME, None),  # trimmed, case-insensitive
])
def test_the_creator_is_matched_by_username_and_email(
        manager, db_session, created_by, email, username):
    row = _contract(db_session, status="proposed", created_by=created_by)
    assert _can_read(manager, db_session, row, email=email, username=username)


@pytest.mark.parametrize("status", ["draft", "proposed", "under_review"])
def test_another_producer_does_not_read_the_creators_contract(manager, db_session, status):
    row = _contract(db_session, status=status, created_by=OTHER)
    assert not _can_read(manager, db_session, row)


def test_a_contract_with_a_team_keeps_the_team_rule(manager, db_session):
    row = _contract(db_session, status="proposed", created_by=ME, team="team-1")
    assert not _can_read(manager, db_session, row)
    assert _can_read(manager, db_session, row, teams=["team-1"])


def test_another_users_personal_draft_stays_hidden_from_its_creator(manager, db_session):
    row = _contract(db_session, status="draft", created_by=ME, draft_owner=OTHER)
    assert not _can_read(manager, db_session, row)


def test_the_creator_rule_opens_the_row_not_its_family(manager, db_session):
    """Creating v1 doesn't open another user's in-flight v2 of the family."""
    mine = _contract(db_session, status="proposed", created_by=ME)
    theirs = _contract(db_session, status="proposed", created_by=OTHER,
                       family=mine.version_family_id)
    assert _readable(manager, db_session, [mine, theirs]) == [mine]


def test_the_list_shows_the_creators_contract_and_hides_it_from_others(manager, db_session):
    row = _contract(db_session, status="under_review", created_by=ME)
    listed, _ = manager._query_contracts(
        db_session, is_admin=False, latest_only=True, caller_email=ME, caller_team_ids=set(),
    )
    assert row.id in {c.id for c in listed}
    listed, _ = manager._query_contracts(
        db_session, is_admin=False, latest_only=True, caller_email=OTHER,
        caller_team_ids=set(),
    )
    assert row.id not in {c.id for c in listed}


def test_latest_is_the_creators_in_flight_version(manager, db_session):
    active = _contract(db_session, status="active", created_by=ME)
    proposed = _contract(db_session, status="proposed", created_by=ME,
                         family=active.version_family_id)
    scope = dict(is_admin=False, caller_team_ids=set())
    mine = manager.latest_readable_version(
        db_session, active.version_family_id, caller_email=ME, **scope)
    theirs = manager.latest_readable_version(
        db_session, active.version_family_id, caller_email=OTHER, **scope)
    assert mine.id == proposed.id
    assert theirs.id == active.id


def test_the_list_hides_another_users_personal_draft_from_its_creator(manager, db_session):
    """The list agrees with the read by id (Isaac review)."""
    row = _contract(db_session, status="draft", created_by=ME, draft_owner=OTHER)
    for latest_only in (True, False):
        listed, _ = manager._query_contracts(
            db_session, is_admin=False, latest_only=latest_only, caller_email=ME,
            caller_team_ids=set(),
        )
        assert row.id not in {c.id for c in listed}


# --- The draft owner, by username or email (#2066 follow-up) ----------------
#
# The routes stamp ``draft_owner_id`` with the caller's username and the
# assistant tools with the email. A service principal (or local mock mode) has
# a username that isn't its email, so every draft-owner check matches both.
# These rows have an owning team the caller isn't in, so the creator rule
# (``created_by``) doesn't apply: only the draft stamp makes them the caller's.

SP_NAME = "8f0c2a4e-sp-application-id"
SP_EMAIL = "sp@example.com"


def _sp_draft(db_session, owner):
    return _contract(db_session, status="draft", draft_owner=owner, team="team-x",
                     created_by="someone-else")


@pytest.mark.parametrize("owner", [SP_NAME, SP_EMAIL, f"  {SP_EMAIL.upper()} "])
def test_the_draft_owner_is_matched_by_username_and_email(manager, db_session, owner):
    row = _sp_draft(db_session, owner)
    assert _can_read(manager, db_session, row, email=SP_EMAIL, username=SP_NAME)
    assert not _can_read(manager, db_session, row, email=OTHER, username="other")


def test_owning_a_draft_by_username_elevates_its_family(manager, db_session):
    """Elevation compares the stamp to the username too, not only the email."""
    draft = _sp_draft(db_session, SP_NAME)
    proposed = _contract(db_session, status="proposed", team="team-x",
                         family=draft.version_family_id)
    assert _readable(manager, db_session, [draft, proposed],
                     email=SP_EMAIL, username=SP_NAME) == [draft, proposed]
    assert manager._elevated_contract_families(
        db_session, [draft], caller_email=SP_EMAIL, caller_team_ids=set(),
        caller_username=SP_NAME,
    ) == {draft.version_family_id}


@pytest.mark.parametrize("latest_only", [True, False])
def test_the_list_shows_a_draft_stamped_with_the_username(manager, db_session, latest_only):
    row = _sp_draft(db_session, SP_NAME)
    listed, _ = manager._query_contracts(
        db_session, is_admin=False, latest_only=latest_only, caller_email=SP_EMAIL,
        caller_team_ids=set(), caller_username=SP_NAME,
    )
    assert row.id in {c.id for c in listed}
    listed, _ = manager._query_contracts(
        db_session, is_admin=False, latest_only=latest_only, caller_email=OTHER,
        caller_team_ids=set(), caller_username="other",
    )
    assert row.id not in {c.id for c in listed}


@pytest.mark.parametrize("owner", [SP_NAME, SP_EMAIL])
def test_versions_and_latest_show_the_callers_draft(manager, db_session, owner):
    row = _sp_draft(db_session, owner)
    versions = manager.get_contract_versions(
        db_session, row.id, user_email=SP_EMAIL, user_username=SP_NAME,
    )
    assert [v.id for v in versions] == [row.id]
    assert manager.get_contract_versions(
        db_session, row.id, user_email=OTHER, user_username="other",
    ) == []
    latest = manager.latest_readable_version(
        db_session, row.version_family_id, is_admin=False, caller_email=SP_EMAIL,
        caller_team_ids=set(), caller_username=SP_NAME,
    )
    assert latest.id == row.id


@pytest.mark.parametrize("owner", [SP_NAME, SP_EMAIL])
def test_my_drafts_finds_a_draft_stamped_with_the_username_or_email(db_session, owner):
    from src.repositories.data_contracts_repository import data_contract_repo

    row = _sp_draft(db_session, owner)
    mine = data_contract_repo.get_user_personal_drafts(
        db_session, current_user=SP_NAME, caller_email=SP_EMAIL,
    )
    assert row.id in {c.id for c in mine}
    theirs = data_contract_repo.get_user_personal_drafts(
        db_session, current_user="other", caller_email=OTHER,
    )
    assert row.id not in {c.id for c in theirs}


@pytest.mark.parametrize("owner", [SP_NAME, SP_EMAIL])
def test_the_owner_commits_a_draft_stamped_with_the_username_or_email(
        manager, db_session, owner, monkeypatch):
    monkeypatch.setattr(manager, "_update_search_index", lambda *a, **k: None)
    row = _sp_draft(db_session, owner)
    with pytest.raises(PermissionError):
        manager.commit_personal_draft(
            db_session, row.id, "1.1.0", "ready", current_user="other", caller_email=OTHER,
        )
    committed = manager.commit_personal_draft(
        db_session, row.id, "1.1.0", "ready", current_user=SP_NAME, caller_email=SP_EMAIL,
    )
    assert committed.draft_owner_id is None


@pytest.mark.parametrize("owner", [SP_NAME, SP_EMAIL])
def test_the_owner_discards_a_draft_stamped_with_the_username_or_email(
        manager, db_session, owner):
    row = _sp_draft(db_session, owner)
    rid = row.id
    with pytest.raises(PermissionError):
        manager.discard_personal_draft(
            db_session, rid, current_user="other", caller_email=OTHER,
        )
    assert manager.discard_personal_draft(
        db_session, rid, current_user=SP_NAME, caller_email=SP_EMAIL,
    ) is True
    assert db_session.get(DataContractDb, rid) is None


@pytest.mark.parametrize("latest_only", [True, False])
def test_the_list_hides_a_teammates_personal_draft_in_the_teams_family(
        manager, db_session, latest_only):
    """A clone for editing keeps the team: the list hides it from the team, as by id."""
    active = _contract(db_session, status="active", team="team-1")
    clone = _contract(db_session, status="draft", draft_owner=OTHER, team="team-1",
                      family=active.version_family_id)
    assert not _can_read(manager, db_session, clone, teams=["team-1"])
    listed, _ = manager._query_contracts(
        db_session, is_admin=False, latest_only=latest_only, caller_email=ME,
        caller_team_ids={"team-1"},
    )
    ids = {c.id for c in listed}
    assert clone.id not in ids
    assert active.id in ids


def test_my_drafts_without_a_caller_is_empty(db_session):
    """Not ``draft_owner_id IS NULL`` (Isaac review)."""
    from src.repositories.data_contracts_repository import data_contract_repo

    _contract(db_session, status="draft")
    assert data_contract_repo.get_user_personal_drafts(db_session, current_user=None) == []


# --- One draft-owner helper for contracts and products (#2066 × #2083) ---------

def test_contracts_and_products_share_one_draft_owner_helper():
    """Contracts and products match a draft owner with the same functions."""
    from src.common import product_read_rule, version_visibility
    from src.controller import data_contracts_manager
    from src.repositories import data_products_repository

    for name in ("caller_identities", "owns_draft"):
        shared = getattr(version_visibility, name)
        assert getattr(product_read_rule, name) is shared
        assert getattr(data_contracts_manager, name) is shared
    assert product_read_rule.draft_owner_clause is version_visibility.draft_owner_clause
    assert data_products_repository.draft_owner_clause is version_visibility.draft_owner_clause
    assert not hasattr(data_contracts_manager.DataContractsManager, "_owns_draft")
    assert not hasattr(data_contracts_manager.DataContractsManager, "_caller_identities")


# --- Isaac review of the development merge -------------------------------------

def test_the_system_stamp_is_no_creator(manager, db_session):
    """``created_by='system'`` (a contract created without a user) opens it to nobody."""
    row = _contract(db_session, status="proposed", created_by="system")
    assert not _can_read(manager, db_session, row, email="system", username="System")
    assert not DataContractsManager._creator_reads(row, {"system"})


def test_my_drafts_without_an_email_matches_trimmed_and_case_insensitive(db_session):
    from src.repositories.data_contracts_repository import data_contract_repo

    row = _contract(db_session, status="draft", draft_owner="  Me@Example.COM ")
    mine = data_contract_repo.get_user_personal_drafts(db_session, current_user=ME)
    assert row.id in {c.id for c in mine}


def test_a_row_without_a_draft_stamp_needs_no_lifecycle_lookup(manager, db_session, monkeypatch):
    from src.controller import data_contracts_manager as dcm

    def _boom(*args, **kwargs):
        raise AssertionError("lifecycle lookup for an unstamped row")

    monkeypatch.setattr(dcm.lifecycle_service, "first_stage_of_row", _boom)
    row = _contract(db_session, status="draft")
    assert not DataContractsManager._is_others_personal_draft(row, {ME})
