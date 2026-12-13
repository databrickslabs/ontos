"""The NOTIFY audience is resolved in its own session, on Postgres (#1500 review).

A compliance run resolves the NOTIFY audience of the policy's author (its roles, team
overrides and recipients). It used to run in the run's session: on Postgres, a failed
query there aborts the session's transaction ("current transaction is aborted"), so the
run could not record its results. It now runs in a short-lived session of its own. A
database error there is logged, the rule's NOTIFY actions are skipped (each fails with
``notify_audience_unavailable``), and the run finishes.

Runs on a throwaway schema of ``NOTIFICATIONS_TEST_PG_URL`` (or ``SEARCH_TEST_PG_URL``)
and **auto-skips** without one::

    NOTIFICATIONS_TEST_PG_URL=postgresql+psycopg2://user:pw@localhost:5432/db \\
        hatch -e dev run pytest src/tests/integration/test_notify_audience_session_pg.py
"""
import json
import logging
import os
import uuid
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from src.common.database import Base
from src.controller.compliance_manager import ComplianceManager
from src.db_models.compliance import CompliancePolicyDb, ComplianceRunDb
from src.db_models.notifications import NotificationDb
from src.db_models.settings import AppRoleDb

_PG_URL = os.environ.get('NOTIFICATIONS_TEST_PG_URL') or os.environ.get('SEARCH_TEST_PG_URL')
ADMIN_GROUP = 'nas-test-admins'
AUTHOR = 'boss@example.com'
PRODUCTS = [
    {'type': 'data_product', 'id': 'p1', 'name': 'Orders', 'status': 'draft', 'owner': 'team-1'},
    {'type': 'data_product', 'id': 'p2', 'name': 'Invoices', 'status': 'draft', 'owner': 'team-1'},
]
RULE = "MATCH (p:data_product)\nASSERT p.status = 'active'\nON_FAIL NOTIFY 'ops@example.com'"


def _check_pg_or_skip():
    if not _PG_URL:
        pytest.skip('NOTIFICATIONS_TEST_PG_URL not set: Postgres NOTIFY audience test skipped')
    try:
        eng = create_engine(_PG_URL, future=True)
        with eng.connect() as c:
            c.execute(text('SELECT 1'))
        eng.dispose()
    except Exception as e:  # pragma: no cover - environment dependent
        pytest.skip(f'Postgres not reachable: {e}')


@pytest.fixture()
def pg():
    """A session factory on a fresh schema (create_all), dropped afterwards."""
    _check_pg_or_skip()
    schema = f'notify_aud_it_{uuid.uuid4().hex[:8]}'
    admin = create_engine(_PG_URL, future=True)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(_PG_URL, future=True, connect_args={'options': f'-csearch_path={schema}'})
    try:
        Base.metadata.create_all(bind=engine)
        yield sessionmaker(bind=engine, future=True, autoflush=False)
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()


def _seed(factory) -> str:
    """An admin author's role and a NOTIFY policy, committed (the audience session reads them)."""
    with factory() as db:
        db.add(AppRoleDb(
            name=f'NAS Admin {uuid.uuid4().hex[:8]}', assigned_groups=json.dumps([ADMIN_GROUP]),
            feature_permissions=json.dumps({'compliance': 'Admin'}), is_admin=True,
        ))
        policy = CompliancePolicyDb(
            id=str(uuid.uuid4()), name='Active products', is_active=True, rule=RULE,
            rule_author_email=AUTHOR, rule_author_groups=json.dumps([ADMIN_GROUP]),
        )
        db.add(policy)
        db.commit()
        return policy.id


def _run(db, policy_id):
    iterator = MagicMock()
    iterator.iterate.return_value = iter(PRODUCTS)
    policy = db.get(CompliancePolicyDb, policy_id)
    with (
        patch('src.controller.compliance_manager.create_entity_iterator', return_value=iterator),
        patch('src.common.workspace_client.get_workspace_client', return_value=MagicMock()),
    ):
        return ComplianceManager().run_policy_inline(db, policy=policy, current_user=None)


def _failing_audience(seen):
    """``audience_for`` hitting a database error on the session it is given."""
    def audience_for(db, *_args, **_kwargs):
        seen.append(db)
        db.execute(text('SELECT * FROM no_such_table_for_the_audience'))
        raise AssertionError('unreachable: the query fails')
    return audience_for


def _actions(run):
    return [a for r in run.results if r.details_json for a in json.loads(r.details_json)['actions']]


def test_a_db_error_in_the_audience_leaves_the_run_session_usable(pg, caplog):
    policy_id = _seed(pg)
    seen = []
    with pg() as db:
        with patch('src.controller.compliance_manager.audience_for', side_effect=_failing_audience(seen)), \
                caplog.at_level(logging.WARNING):
            run = _run(db, policy_id)

        # The failing query ran in a session of its own, not the run's
        assert seen and all(s is not db for s in seen)
        # The run finished and recorded its results; its session still works
        assert run.status == 'succeeded'
        assert (run.failure_count, run.success_count) == (2, 0)
        assert db.execute(text('SELECT 1')).scalar() == 1
        run_id = run.id
        # Only the NOTIFY actions are skipped, each with its reason; nothing is sent
        actions = _actions(run)
        assert len(actions) == 2
        assert {(a['success'], a['code']) for a in actions} == {(False, 'notify_audience_unavailable')}
        assert db.query(NotificationDb).count() == 0

    # Committed: a fresh session reads the finished run
    with pg() as other:
        stored = other.get(ComplianceRunDb, run_id)
        assert stored.status == 'succeeded'
        assert stored.failure_count == 2

    # Logged without the SQL or the author
    warning = [r.getMessage() for r in caplog.records if 'NOTIFY audience' in r.getMessage()]
    assert warning and all('no_such_table' not in m and AUTHOR not in m for m in warning)


def test_the_audience_read_in_its_own_session_lets_an_admin_notify(pg):
    policy_id = _seed(pg)
    with pg() as db:
        run = _run(db, policy_id)
        assert run.status == 'succeeded'
        assert all(a['success'] for a in _actions(run))
        db.commit()
    with pg() as other:
        assert [n.recipient for n in other.query(NotificationDb).all()] == ['ops@example.com']


@pytest.mark.parametrize('failing_call', [1, 2], ids=['checking-the-target', 'resolving-the-recipient'])
def test_a_db_error_in_a_recipient_lookup_leaves_the_run_session_usable(pg, failing_call):
    """The run-time lookups of a Notification Recipient (the target check, then its
    resolution) run in savepoints: a failed query fails that NOTIFY, the run finishes."""
    from src.db_models.notification_recipients import NotificationRecipientDb
    from src.repositories.notification_recipient_repository import notification_recipient_repo

    policy_id = _seed(pg)
    with pg() as db:
        db.add(NotificationRecipientDb(
            id=str(uuid.uuid4()), name='Ops', targets=json.dumps(['ops@example.com']),
            allowed_role_ids='[]', is_active=True,
        ))
        db.get(CompliancePolicyDb, policy_id).rule = RULE.replace(
            "'ops@example.com'", "'recipient:Ops'")
        db.commit()

    real = notification_recipient_repo.get_by_name
    calls = []

    def get_by_name(db, name):
        calls.append(name)
        if len(calls) == failing_call:
            db.execute(text('SELECT * FROM no_such_table_for_the_recipient'))
        return real(db, name)

    with pg() as db:
        with patch.object(notification_recipient_repo, 'get_by_name', side_effect=get_by_name):
            run = _run(db, policy_id)

        assert run.status == 'succeeded'
        assert (run.failure_count, run.success_count) == (2, 0)
        assert db.execute(text('SELECT 1')).scalar() == 1
        actions = _actions(run)
        assert len(actions) == 2
        # The entity whose lookup failed fails its NOTIFY; the run carries on
        assert not actions[0]['success']
        db.commit()
