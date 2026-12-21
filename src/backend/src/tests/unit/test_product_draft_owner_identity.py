"""A data product's draft owner is the caller's username or email (#2082).

The routes stamp ``draft_owner_id`` with the username, the assistant tools with
the email. Every draft-owner check (the read rule, the edit rule, commit,
discard, my-drafts, the list's scope and elevation, the versions filter, the
link suggestions and the tools) takes either one, trimmed and case-insensitive,
as contracts do (#2066). Another producer is still refused.
"""
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.common import product_read_rule as rule
from src.common.features import FeatureAccessLevel
from src.controller.data_products_manager import DataProductsManager
from src.db_models.data_products import DataProductDb
from src.models.users import UserInfo
from src.repositories.data_products_repository import data_product_repo
from src.tools.base import ToolCaller, ToolContext

# A service principal: its username (the application id) isn't its email
SP_NAME = "8f0c2a4e-sp-application-id"
SP_EMAIL = "sp@example.com"
OTHER = "producer@example.com"

# The routes' username, the tools' email, and an email with other case and padding
STAMPS = [SP_NAME, SP_EMAIL, "  SP@Example.COM "]


@pytest.fixture
def manager(db_session):
    return DataProductsManager(db=db_session, ws_client=MagicMock())


def _family(db_session, owner):
    """A published product and a personal draft of it stamped with ``owner``."""
    published = DataProductDb(id=str(uuid.uuid4()), name="sales", version="1.0.0",
                              status="active", publication_scope="organization")
    published.version_family_id = published.id
    draft = DataProductDb(id=str(uuid.uuid4()), name="sales", version="1.1.0", status="draft",
                          publication_scope="none", draft_owner_id=owner,
                          version_family_id=published.id, parent_product_id=published.id)
    db_session.add_all([published, draft])
    db_session.flush()
    return published, draft


# --- The helpers ---------------------------------------------------------------

def test_caller_identities_are_trimmed_lower_cased_and_skip_empty_ones():
    assert rule.caller_identities(" SP@Example.com ", SP_NAME, None, "", "  ") == {
        SP_EMAIL, SP_NAME}


@pytest.mark.parametrize("stamp", STAMPS)
def test_owns_draft_takes_either_identity(stamp):
    product = SimpleNamespace(draft_owner_id=stamp)
    assert rule.owns_draft(product, rule.caller_identities(SP_EMAIL, SP_NAME))
    assert not rule.owns_draft(product, rule.caller_identities(OTHER, OTHER))
    assert not rule.owns_draft(product, set())


def test_owns_draft_is_false_for_an_unstamped_product():
    assert not rule.owns_draft(SimpleNamespace(draft_owner_id=None), {SP_EMAIL})
    assert not rule.owns_draft(SimpleNamespace(draft_owner_id="  "), rule.caller_identities("  "))


@pytest.mark.parametrize("stamp", STAMPS)
def test_draft_owner_clause_matches_either_identity_in_sql(db_session, stamp):
    _, draft = _family(db_session, stamp)
    clause = rule.draft_owner_clause(DataProductDb.draft_owner_id,
                                     rule.caller_identities(SP_EMAIL, SP_NAME))
    assert {p.id for p in db_session.query(DataProductDb).filter(clause)} == {draft.id}
    other = rule.draft_owner_clause(DataProductDb.draft_owner_id, {OTHER})
    assert db_session.query(DataProductDb).filter(other).count() == 0
    assert db_session.query(DataProductDb).filter(
        rule.draft_owner_clause(DataProductDb.draft_owner_id, set())).count() == 0


# --- The read rule (GET by id, search, lineage, lifecycle-stage routes) --------

@pytest.mark.parametrize("stamp", STAMPS)
def test_the_read_rule_reads_either_stamp_for_its_owner_only(db_session, stamp):
    _, draft = _family(db_session, stamp)
    facts = dict(caller_groups=[], caller_team_ids=set(), caller_project_ids=set())
    assert rule.caller_owns_product(db_session, draft, caller_email=SP_EMAIL,
                                    caller_username=SP_NAME, **facts)
    assert rule.can_read_product(db_session, draft, is_admin=False, caller_email=SP_EMAIL,
                                 caller_username=SP_NAME, **facts)
    assert not rule.can_read_product(db_session, draft, is_admin=False, caller_email=OTHER,
                                     caller_username=OTHER, **facts)


def test_the_read_rule_takes_a_username_without_an_email(db_session):
    _, draft = _family(db_session, SP_NAME)
    assert rule.caller_owns_product(db_session, draft, caller_email=None, caller_groups=[],
                                    caller_username=SP_NAME)
    assert not rule.caller_owns_product(db_session, draft, caller_email=None, caller_groups=[])


def test_the_read_rule_without_the_username_keeps_the_email_only(db_session):
    """A call site that passes no username behaves as before: email stamps only."""
    _, by_name = _family(db_session, SP_NAME)
    _, by_email = _family(db_session, SP_EMAIL)
    facts = dict(caller_email=SP_EMAIL, caller_groups=[], caller_team_ids=set(),
                 caller_project_ids=set())
    assert not rule.caller_owns_product(db_session, by_name, **facts)
    assert rule.caller_owns_product(db_session, by_email, **facts)


@pytest.mark.parametrize("stamp", STAMPS)
def test_the_tools_read_rule_uses_the_callers_username_too(db_session, stamp):
    from src.tools import read_access

    _, draft = _family(db_session, stamp)
    perms = {"data-products": FeatureAccessLevel.READ_ONLY}

    def _ctx(email, username):
        caller = ToolCaller(email=email, username=username, auth_path="test",
                            permissions=perms, groups=["users"])
        return ToolContext(db=db_session, settings=MagicMock(), caller=caller)

    assert read_access.can_read_product(_ctx(SP_EMAIL, SP_NAME), draft)
    assert not read_access.can_read_product(_ctx(OTHER, OTHER), draft)
    assert draft.id in read_access.readable_ids(_ctx(SP_EMAIL, SP_NAME), read_access.PRODUCT_TYPE)
    assert draft.id not in read_access.readable_ids(_ctx(OTHER, OTHER), read_access.PRODUCT_TYPE)


@pytest.mark.parametrize("stamp", STAMPS)
def test_link_suggestions_offer_either_stamp_to_its_owner_only(db_session, stamp):
    from src.routes.suggestion_routes import _product_candidates

    _, draft = _family(db_session, stamp)
    request = MagicMock()
    request.app.state.authorization_manager = None

    def _ids(email, username):
        user = UserInfo(username=username, email=email, user=username, ip="127.0.0.1",
                        groups=["data-producers"])
        candidates, _ = _product_candidates(db_session, request, user, "sales", 50)
        return {c.id for c in candidates}

    assert draft.id in _ids(SP_EMAIL, SP_NAME)
    assert draft.id not in _ids(OTHER, OTHER)


# --- The edit rule (PUT, the tools' update) ------------------------------------

@pytest.mark.parametrize("stamp", STAMPS)
def test_the_edit_rule_takes_either_stamp(manager, db_session, stamp):
    _, draft = _family(db_session, stamp)
    manager.check_update_allowed(draft, user_email=SP_EMAIL, user_groups=[], db=db_session,
                                 caller_team_ids=[], user_username=SP_NAME)
    with pytest.raises(PermissionError):
        manager.check_update_allowed(draft, user_email=OTHER, user_groups=[], db=db_session,
                                     caller_team_ids=[], user_username=OTHER)


# --- Commit and discard ----------------------------------------------------------

@pytest.mark.parametrize("stamp", STAMPS)
def test_commit_takes_either_stamp_and_refuses_another_producer(manager, db_session, stamp):
    _, draft = _family(db_session, stamp)
    with pytest.raises(PermissionError):
        manager.commit_personal_draft(db_session, draft.id, "1.1.0", "x",
                                      current_user=OTHER, caller_email=OTHER)
    committed = manager.commit_personal_draft(db_session, draft.id, "1.1.0", "ready",
                                              current_user=SP_NAME, caller_email=SP_EMAIL)
    assert committed.id == draft.id
    db_session.expire_all()
    assert db_session.get(DataProductDb, draft.id).draft_owner_id is None


@pytest.mark.parametrize("stamp", STAMPS)
def test_discard_takes_either_stamp_and_refuses_another_producer(manager, db_session, stamp):
    _, draft = _family(db_session, stamp)
    with pytest.raises(PermissionError):
        manager.discard_personal_draft(db_session, draft.id, current_user=OTHER,
                                       caller_email=OTHER)
    assert manager.discard_personal_draft(db_session, draft.id, current_user=SP_NAME,
                                          caller_email=SP_EMAIL)
    db_session.expire_all()
    assert db_session.get(DataProductDb, draft.id) is None


def test_commit_without_the_email_keeps_the_username_only(manager, db_session):
    """Why the routes pass ``caller_email``: without it an email stamp isn't the caller's."""
    _, draft = _family(db_session, SP_EMAIL)
    with pytest.raises(PermissionError):
        manager.commit_personal_draft(db_session, draft.id, "1.1.0", "x", current_user=SP_NAME)


# --- The list: SQL scope and family elevation ------------------------------------

@pytest.mark.parametrize("stamp", STAMPS)
def test_the_list_scope_takes_either_stamp(db_session, stamp):
    _, draft = _family(db_session, stamp)
    mine = data_product_repo.get_multi(db_session, caller_email=SP_EMAIL, caller_username=SP_NAME)
    assert draft.id in {p.id for p in mine}
    other = data_product_repo.get_multi(db_session, caller_email=OTHER, caller_username=OTHER)
    assert draft.id not in {p.id for p in other}


def test_the_list_scope_takes_a_username_without_an_email(db_session):
    _, draft = _family(db_session, SP_NAME)
    assert draft.id in {p.id for p in data_product_repo.get_multi(db_session,
                                                                 caller_username=SP_NAME)}


@pytest.mark.parametrize("stamp", STAMPS)
def test_the_list_elevates_the_owners_family(manager, db_session, stamp):
    """The owner's draft is the family's representative for them, not for others."""
    published, draft = _family(db_session, stamp)
    mine = manager.list_products(caller_email=SP_EMAIL, caller_username=SP_NAME)
    assert draft.id in {p.id for p in mine}
    history = manager.list_products(caller_email=SP_EMAIL, caller_username=SP_NAME,
                                    include_history=True)
    assert draft.id in {p.id for p in history}
    other = manager.list_products(caller_email=OTHER, caller_username=OTHER, include_history=True)
    assert draft.id not in {p.id for p in other}


# --- Versions ----------------------------------------------------------------------

@pytest.mark.parametrize("stamp", STAMPS)
def test_versions_list_either_stamp_for_its_owner_only(manager, db_session, stamp):
    published, draft = _family(db_session, stamp)
    mine = manager.get_product_versions(db_session, published.id, user_email=SP_EMAIL,
                                        user_username=SP_NAME)
    assert {p.id for p in mine} == {published.id, draft.id}
    other = manager.get_product_versions(db_session, published.id, user_email=OTHER,
                                         user_username=OTHER)
    assert {p.id for p in other} == {published.id}


@pytest.mark.parametrize("stamp", STAMPS)
def test_the_family_filter_takes_the_identities(db_session, stamp):
    published, draft = _family(db_session, stamp)
    rows = data_product_repo.get_family_versions(
        db_session, family_id=published.id, user_identities=rule.caller_identities(
            SP_EMAIL, SP_NAME))
    assert {r.id for r in rows} == {published.id, draft.id}
    rows = data_product_repo.get_family_versions(db_session, family_id=published.id,
                                                 user_identities=set())
    assert {r.id for r in rows} == {published.id}


# --- My drafts and the other repository visibility helpers ------------------------

@pytest.mark.parametrize("stamp", STAMPS)
def test_my_drafts_take_either_stamp(db_session, stamp):
    _, draft = _family(db_session, stamp)
    mine = data_product_repo.get_user_personal_drafts(db_session, SP_NAME, caller_email=SP_EMAIL)
    assert [p.id for p in mine] == [draft.id]
    assert data_product_repo.get_user_personal_drafts(db_session, OTHER, caller_email=OTHER) == []


def test_my_drafts_without_a_caller_are_empty(db_session):
    """Not the rows with no ``draft_owner_id`` (the published one here)."""
    _family(db_session, SP_NAME)
    assert data_product_repo.get_user_personal_drafts(db_session, None) == []


@pytest.mark.parametrize("stamp", STAMPS)
def test_the_tier_helpers_take_either_stamp(db_session, stamp):
    _, draft = _family(db_session, stamp)
    visible = data_product_repo.get_visible_products(db_session, SP_NAME, [],
                                                     caller_email=SP_EMAIL)
    assert draft.id in {p.id for p in visible}
    assert draft.id not in {p.id for p in data_product_repo.get_visible_products(
        db_session, OTHER, [], caller_email=OTHER)}
    assert data_product_repo.is_visible_to_user(db_session, draft.id, SP_NAME, [],
                                                caller_email=SP_EMAIL)
    assert not data_product_repo.is_visible_to_user(db_session, draft.id, OTHER, [],
                                                    caller_email=OTHER)
    reps = data_product_repo.list_family_representatives(
        db_session, user_email=SP_EMAIL, user_username=SP_NAME, include_history=True)
    assert draft.id in {p.id for p in reps}
    reps = data_product_repo.list_family_representatives(
        db_session, user_email=OTHER, user_username=OTHER, include_history=True)
    assert draft.id not in {p.id for p in reps}
