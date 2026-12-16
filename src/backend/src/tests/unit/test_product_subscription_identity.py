"""A data-product subscriber is the caller's username or email (#2084).

The subscribe route stamps ``subscriber_email`` with the username, the agreement
wizard with the email. Every subscription check (subscribe's duplicate check,
unsubscribe, the status, my subscriptions, the list's elevation and the
family's latest) takes either one, trimmed and case-insensitive, as the draft
owner does (#2082). Another user's subscription is never the caller's.
"""
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.common import product_read_rule as rule
from src.controller.data_products_manager import DataProductsManager
from src.db_models.data_products import DataProductDb, DataProductSubscriptionDb
from src.repositories.data_products_repository import data_product_repo, subscription_repo

# A service principal: its username (the application id) isn't its email
SP_NAME = "8f0c2a4e-sp-application-id"
SP_EMAIL = "sp@example.com"
OTHER = "consumer@example.com"
SP = rule.caller_identities(SP_NAME, SP_EMAIL)

# The route's username, the wizard's email, and an email with other case and padding
STAMPS = [SP_NAME, SP_EMAIL, "  SP@Example.COM "]


@pytest.fixture
def manager(db_session):
    return DataProductsManager(db=db_session, ws_client=MagicMock())


def _family(db_session):
    """A published product and an in-flight (non-personal) draft of it."""
    published = DataProductDb(id=str(uuid.uuid4()), name="sales", version="1.0.0",
                              status="active", publication_scope="organization")
    published.version_family_id = published.id
    draft = DataProductDb(id=str(uuid.uuid4()), name="sales", version="1.1.0", status="draft",
                          publication_scope="none", version_family_id=published.id,
                          parent_product_id=published.id)
    db_session.add_all([published, draft])
    db_session.flush()
    return published, draft


def _subscribe(db_session, product_id, stamp):
    row = DataProductSubscriptionDb(id=str(uuid.uuid4()), product_id=product_id,
                                    subscriber_email=stamp)
    db_session.add(row)
    db_session.flush()
    return row


def _rows(db_session, product_id):
    db_session.expire_all()
    return sorted(r.subscriber_email for r in db_session.query(DataProductSubscriptionDb)
                  .filter(DataProductSubscriptionDb.product_id == product_id))


# --- The helper ---------------------------------------------------------------------

@pytest.mark.parametrize("stamp", STAMPS)
def test_identity_clause_matches_either_identity_in_sql(db_session, stamp):
    published, _ = _family(db_session)
    mine = _subscribe(db_session, published.id, stamp)
    _subscribe(db_session, published.id, OTHER)
    col = DataProductSubscriptionDb.subscriber_email
    query = db_session.query(DataProductSubscriptionDb)
    assert [r.id for r in query.filter(rule.identity_clause(col, SP))] == [mine.id]
    assert query.filter(rule.identity_clause(col, {"nobody@example.com"})).count() == 0
    assert query.filter(rule.identity_clause(col, set())).count() == 0


def test_draft_owner_clause_is_still_the_identity_clause(db_session):
    published, draft = _family(db_session)
    draft.draft_owner_id = " SP@example.com"
    db_session.flush()
    clause = rule.draft_owner_clause(DataProductDb.draft_owner_id, SP)
    assert [p.id for p in db_session.query(DataProductDb).filter(clause)] == [draft.id]


# --- The repository -------------------------------------------------------------------

@pytest.mark.parametrize("stamp", STAMPS)
def test_the_callers_subscription_is_found_by_either_identity(db_session, stamp):
    published, _ = _family(db_session)
    mine = _subscribe(db_session, published.id, stamp)
    for name, email in [(SP_NAME, SP_EMAIL), (SP_EMAIL, SP_NAME)]:
        found = subscription_repo.get_by_product_and_user(
            db_session, product_id=published.id, subscriber_email=name,
            subscriber_identities=[email])
        assert found is not None and found.id == mine.id
    assert subscription_repo.get_by_product_and_user(
        db_session, product_id=published.id, subscriber_email=OTHER,
        subscriber_identities=[OTHER]) is None


def test_without_the_other_identity_only_the_given_one_matches(db_session):
    """Callers that pass one identity (the wizard: the email) keep matching it,
    trimmed and case-insensitive, and nothing else."""
    published, _ = _family(db_session)
    _subscribe(db_session, published.id, SP_NAME)
    assert subscription_repo.get_by_product_and_user(
        db_session, product_id=published.id, subscriber_email=SP_EMAIL) is None
    assert subscription_repo.get_by_product_and_user(
        db_session, product_id=published.id, subscriber_email=f" {SP_NAME.upper()} ") is not None
    assert subscription_repo.get_by_product_and_user(
        db_session, product_id=published.id, subscriber_email="") is None


@pytest.mark.parametrize("stamp", STAMPS)
def test_subscribed_product_ids_take_either_identity(db_session, stamp):
    published, draft = _family(db_session)
    _subscribe(db_session, published.id, stamp)
    _subscribe(db_session, draft.id, OTHER)
    ids = [published.id, draft.id]
    assert subscription_repo.subscribed_product_ids(
        db_session, product_ids=ids, subscriber_identities=SP) == {published.id}
    assert subscription_repo.subscribed_product_ids(
        db_session, product_ids=ids, subscriber_identities={OTHER}) == {draft.id}
    assert subscription_repo.subscribed_product_ids(
        db_session, product_ids=ids, subscriber_identities=set()) == set()
    assert subscription_repo.subscribed_product_ids(
        db_session, product_ids=[], subscriber_identities=SP) == set()


def test_a_product_subscribed_under_both_identities_is_listed_once(db_session):
    published, draft = _family(db_session)
    _subscribe(db_session, published.id, SP_NAME)
    _subscribe(db_session, published.id, SP_EMAIL)
    _subscribe(db_session, draft.id, SP_EMAIL)
    ids = subscription_repo.get_product_ids_for_user(
        db_session, subscriber_email=SP_NAME, subscriber_identities=[SP_EMAIL])
    assert sorted(ids) == sorted([published.id, draft.id])
    assert len(subscription_repo.get_subscriptions_for_user(
        db_session, subscriber_email=SP_NAME, subscriber_identities=[SP_EMAIL])) == 3


def test_unsubscribe_removes_every_row_of_the_caller_only(db_session):
    published, _ = _family(db_session)
    _subscribe(db_session, published.id, SP_NAME)
    _subscribe(db_session, published.id, "  SP@Example.COM ")
    _subscribe(db_session, published.id, OTHER)
    removed = subscription_repo.delete_by_product_and_user(
        db_session, product_id=published.id, subscriber_email=SP_NAME,
        subscriber_identities=[SP_EMAIL])
    assert removed == sorted([SP_NAME, "  SP@Example.COM "])
    assert _rows(db_session, published.id) == [OTHER]
    assert not subscription_repo.delete_by_product_and_user(
        db_session, product_id=published.id, subscriber_email=SP_NAME,
        subscriber_identities=[SP_EMAIL])


# --- The manager ----------------------------------------------------------------------

@pytest.mark.parametrize("stamp", STAMPS)
def test_the_status_takes_either_stamp_for_its_subscriber_only(manager, db_session, stamp):
    published, _ = _family(db_session)
    _subscribe(db_session, published.id, stamp)
    mine = manager.get_subscription_status(published.id, SP_NAME, db=db_session,
                                           subscriber_identities=[SP_EMAIL])
    assert mine.subscribed
    other = manager.get_subscription_status(published.id, OTHER, db=db_session,
                                            subscriber_identities=[OTHER])
    assert not other.subscribed


@pytest.mark.parametrize("stamp", STAMPS)
def test_my_subscriptions_take_either_stamp(manager, db_session, stamp):
    published, _ = _family(db_session)
    _subscribe(db_session, published.id, stamp)
    mine = manager.get_user_subscriptions(SP_NAME, db=db_session,
                                          subscriber_identities=[SP_EMAIL])
    assert [p.id for p in mine] == [published.id]
    assert manager.get_user_subscriptions(OTHER, db=db_session,
                                          subscriber_identities=[OTHER]) == []


@pytest.mark.parametrize("stamp", STAMPS)
def test_subscribing_again_under_the_other_identity_adds_no_row(manager, db_session, stamp):
    published, _ = _family(db_session)
    _subscribe(db_session, published.id, stamp)
    result = manager.subscribe(published.id, SP_NAME, db=db_session,
                               subscriber_identities=[SP_EMAIL])
    assert result.subscribed
    assert _rows(db_session, published.id) == [stamp]


@pytest.mark.parametrize("stamp", STAMPS)
def test_the_wizards_email_subscribe_sees_a_username_row(manager, db_session, stamp):
    """The wizard subscribes with the email and the caller's username alongside."""
    published, _ = _family(db_session)
    _subscribe(db_session, published.id, stamp)
    manager.subscribe(published.id, SP_EMAIL, db=db_session, subscriber_identities=[SP_NAME])
    assert _rows(db_session, published.id) == [stamp]


def test_another_users_subscription_doesnt_stop_the_caller_subscribing(manager, db_session):
    published, _ = _family(db_session)
    _subscribe(db_session, published.id, OTHER)
    manager.subscribe(published.id, SP_NAME, db=db_session, subscriber_identities=[SP_EMAIL])
    assert _rows(db_session, published.id) == sorted([OTHER, SP_NAME])


@pytest.mark.parametrize("stamp", STAMPS)
def test_unsubscribe_takes_either_stamp_and_leaves_others(manager, db_session, stamp):
    published, _ = _family(db_session)
    _subscribe(db_session, published.id, stamp)
    _subscribe(db_session, published.id, OTHER)
    result = manager.unsubscribe(published.id, SP_NAME, db=db_session,
                                 subscriber_identities=[SP_EMAIL])
    assert not result.subscribed
    assert _rows(db_session, published.id) == [OTHER]


def test_unsubscribe_logs_the_stamps_it_removed(manager, db_session, monkeypatch):
    published, _ = _family(db_session)
    _subscribe(db_session, published.id, SP_NAME)
    _subscribe(db_session, published.id, SP_EMAIL)
    logged = []
    monkeypatch.setattr(manager, "_log_subscription_change",
                        lambda *a, **kw: logged.append(kw))
    manager.unsubscribe(published.id, SP_NAME, db=db_session, subscriber_identities=[SP_EMAIL])
    assert [(kw["action"], kw["subscriber_email"], kw["removed_subscriptions"])
            for kw in logged] == [("UNSUBSCRIBE", SP_NAME, sorted([SP_EMAIL, SP_NAME]))]
    logged.clear()
    manager.unsubscribe(published.id, SP_NAME, db=db_session, subscriber_identities=[SP_EMAIL])
    assert logged == []


@pytest.mark.parametrize("caller_username, created_by, expected", [
    (SP_NAME, SP_EMAIL, [SP_NAME]),
    (None, SP_EMAIL, None),
    # No caller: the session's creator subscribes, the username isn't theirs
    (SP_NAME, None, None),
])
def test_the_wizard_auto_subscribe_passes_the_callers_username(caller_username, created_by,
                                                               expected):
    from unittest.mock import patch
    from src.controller.agreement_wizard_manager import AgreementWizardManager

    session = SimpleNamespace(
        id="sess-1", workflow_id="wf", workflow_name="Subscribe", workflow_snapshot=None,
        entity_type="data_product", entity_id="prod-1", created_by=SP_EMAIL,
        created_at="2026-12-16T00:00:00Z", completion_action="subscribe",
        on_behalf_of_type=None, on_behalf_of_value=None)
    wizard = AgreementWizardManager(db=MagicMock(), storage_base_path=None)
    dp_cls = MagicMock()
    with patch("src.controller.data_products_manager.DataProductsManager", dp_cls), \
            patch("src.controller.agreement_wizard_manager.agreements_repo") as agreements, \
            patch("src.controller.agreement_wizard_manager.agreement_wizard_sessions_repo") as sessions, \
            patch("src.controller.agreement_wizard_manager.ChangeLogManager"), \
            patch.object(wizard._workflows_manager, "get_workflow", return_value=None), \
            patch.object(wizard, "_send_delivery_notifications", return_value=None):
        sessions.get_step_results.return_value = []
        agreements.create.return_value = SimpleNamespace(id="agr-1", pdf_storage_path=None)
        wizard._complete_session(session, created_by=created_by, caller_username=caller_username)
    kwargs = dp_cls.return_value.subscribe.call_args.kwargs
    assert kwargs["subscriber_email"] == SP_EMAIL
    assert kwargs["subscriber_identities"] == expected


@pytest.mark.parametrize("stamp", STAMPS)
def test_the_list_elevates_the_subscribers_family_only(manager, db_session, monkeypatch, stamp):
    """A subscriber sees the family's in-flight version; another consumer doesn't.

    ``get_multi``'s ownership scope already elevates every family it returns,
    so the scope is stubbed to hand back the family to show the subscription
    elevation on its own.
    """
    published, draft = _family(db_session)
    _subscribe(db_session, published.id, stamp)
    monkeypatch.setattr(data_product_repo, "get_multi",
                        lambda *a, **kw: [published, draft])
    sp = dict(caller_email=SP_EMAIL, caller_username=SP_NAME, caller_project_ids=["p"])
    assert [p.id for p in manager.list_products(**sp)] == [draft.id]
    history = manager.list_products(include_history=True, **sp)
    assert {p.id for p in history} == {published.id, draft.id}
    other = manager.list_products(caller_email=OTHER, caller_username=OTHER,
                                  caller_project_ids=["p"], include_history=True)
    assert [p.id for p in other] == [published.id]
