"""The approvals queue and an approval decision issue a bounded number of queries (#1341).

The queue checks the caller's access to every listed product. Resolved row by
row, its cost grew with the number of queue rows (admin and team lookups,
the reviewer join, the approval notifications and the app roles for each
row). The caller's facts are now resolved once per request and the reviewer
facts prefetched for all rows, so the number of statements doesn't depend on
the number of products. A decision reads the app roles once, and the
execution's approval notifications once for the checks and once after the
decision holds the execution's lock, for the bookkeeping (it must not write from
rows a concurrent decision changed); a decision that resumes the workflow reads
them once more after the resume, which commits. Before: three or four reads of each.
"""
import uuid
from contextlib import contextmanager

import pytest
from sqlalchemy import event

pytestmark = pytest.mark.usefixtures("seeded_product_types")

PRODUCER = ('producer@example.com', ['data-producers'])
REVIEWER = ('reviewer@example.com', ['data-consumers'])
STEWARD = ('steward@example.com', ['data-stewards'])
OTHER_CONSUMER = ('other@example.com', ['data-consumers'])
ADMIN = ('test@example.com', ['test_admins'])
ANA = ('ana@example.com', ['data-consumers'])
BEN = ('ben@example.com', ['data-consumers'])


@pytest.fixture(autouse=True)
def default_workflows(db_session):
    from src.controller.workflows_manager import WorkflowsManager

    WorkflowsManager(db=db_session).load_from_yaml()


@pytest.fixture
def as_user(mock_test_user):
    def _switch(identity):
        email, groups = identity
        mock_test_user.email = email
        mock_test_user.username = email
        mock_test_user.user = email
        mock_test_user.groups = list(groups)
    yield _switch
    _switch(ADMIN)
    mock_test_user.username = 'test_user'
    mock_test_user.user = 'test_user'


@contextmanager
def counted_statements(db_session):
    """The SQL statements run on the test engine (every session uses it)."""
    statements = []
    engine = db_session.get_bind().engine

    def before(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, 'before_cursor_execute', before)
    try:
        yield statements
    finally:
        event.remove(engine, 'before_cursor_execute', before)


# --- The queue: as many statements for 20 products as for 1 ---

def _under_review(client, as_user, count):
    """``count`` drafts, each with a review requested naming ``REVIEWER`` (the
    default workflow then pauses at an approval addressed to the Data Stewards)."""
    ids = []
    for i in range(count):
        as_user(PRODUCER)
        product_id = str(uuid.uuid4())
        response = client.post('/api/data-products', json={
            'id': product_id, 'name': f'Queued {i}', 'version': '1.0.0',
            'productType': 'sourceAligned', 'status': 'draft',
            'description': {'purpose': 'Queue query count'},
        })
        assert response.status_code in (200, 201), response.text
        response = client.post(
            f'/api/data-products/{product_id}/request-review',
            json={'reviewer_email': REVIEWER[0]},
        )
        assert response.status_code == 200, response.text
        assert response.json().get('workflow_status') == 'paused'
        ids.append(product_id)
    return ids


def _queue_statements(client, as_user, db_session, identity):
    as_user(identity)
    with counted_statements(db_session) as statements:
        response = client.get('/api/approvals/queue')
    assert response.status_code == 200, response.text
    return {p['id'] for p in response.json()['products']}, len(statements)


@pytest.mark.parametrize('identity', [REVIEWER, STEWARD, OTHER_CONSUMER, PRODUCER, ADMIN],
                         ids=['reviewer', 'steward', 'not-a-reviewer', 'owner', 'admin'])
def test_the_queue_query_count_does_not_grow_with_the_rows(
        client, as_user, db_session, identity):
    one = _under_review(client, as_user, 1)
    listed_one, count_one = _queue_statements(client, as_user, db_session, identity)
    more = _under_review(client, as_user, 19)
    listed_all, count_twenty = _queue_statements(client, as_user, db_session, identity)

    # Unchanged answers: who sees what
    if identity is OTHER_CONSUMER:
        assert listed_one == set() and listed_all == set()
    else:
        assert listed_one == set(one) and listed_all == set(one + more)
    print(f"{identity[0]}: N=1 -> {count_one} statements, N=20 -> {count_twenty}")
    assert count_twenty == count_one


# --- A decision: the roles once, the execution's notifications before and after the lock ---

def _paused_execution(client, as_user, approvers, require_all):
    as_user(ADMIN)
    response = client.post('/api/workflows', json={
        'name': f'Decision count {uuid.uuid4().hex[:8]}',
        'trigger': {'type': 'manual', 'entity_types': ['data_product']},
        'is_active': True,
        'steps': [
            {
                'step_id': 'approve', 'name': 'Approve', 'step_type': 'approval',
                'config': {'approvers': approvers, 'require_all': require_all},
                'on_pass': 'ok', 'on_fail': 'no',
            },
            {'step_id': 'ok', 'name': 'Approved', 'step_type': 'pass'},
            {'step_id': 'no', 'name': 'Rejected', 'step_type': 'fail'},
        ],
    })
    assert response.status_code == 200, response.text
    response = client.post(
        f"/api/workflows/{response.json()['id']}/execute",
        params={'entity_type': 'data_product', 'entity_id': str(uuid.uuid4())},
    )
    assert response.status_code == 200, response.text
    assert response.json()['status'] == 'paused'
    return response.json()['id']


def _decision_reads(client, as_user, db_session, identity, execution_id):
    as_user(identity)
    with counted_statements(db_session) as statements:
        response = client.post('/api/workflows/handle-approval',
                               json={'execution_id': execution_id, 'approved': True})
    selects = [' '.join(s.split()) for s in statements if s.lstrip().upper().startswith('SELECT')]
    notification_reads = [s for s in selects if 'FROM notifications' in s]
    role_reads = [s for s in selects if 'FROM app_roles' in s]
    return response, len(notification_reads), len(role_reads)


@pytest.mark.parametrize('require_all', [False, True], ids=['first-decides', 'require-all'])
def test_a_decision_reads_the_roles_once_and_the_notifications_at_most_three_times(
        client, as_user, db_session, require_all):
    execution_id = _paused_execution(
        client, as_user, 'ana@example.com,ben@example.com', require_all)

    response, notification_reads, role_reads = _decision_reads(
        client, as_user, db_session, ANA, execution_id)

    assert response.status_code == 200, response.text
    assert response.json()['status'] == ('paused' if require_all else 'succeeded')
    print(f"require_all={require_all}: notifications read {notification_reads}x, "
          f"roles read {role_reads}x")
    # Checks, after the lock; and after the resume when the decision ends the step
    assert notification_reads == (2 if require_all else 3)
    assert role_reads == 1


def test_the_last_require_all_decision_reads_them_as_often(client, as_user, db_session):
    execution_id = _paused_execution(
        client, as_user, 'ana@example.com,ben@example.com', True)
    first, _, _ = _decision_reads(client, as_user, db_session, ANA, execution_id)
    assert first.status_code == 200, first.text

    response, notification_reads, role_reads = _decision_reads(
        client, as_user, db_session, BEN, execution_id)

    assert response.status_code == 200, response.text
    assert response.json()['status'] == 'succeeded'
    print(f"last require_all decision: notifications read {notification_reads}x, "
          f"roles read {role_reads}x")
    assert notification_reads == 3
    assert role_reads == 1


def test_the_bookkeeping_keeps_a_change_made_while_the_decision_waited(
        client, as_user, db_session, monkeypatch):
    """A concurrent change to an approval row, made between the checks and the
    decision taking the lock, is not overwritten by the bookkeeping."""
    import json

    from src.common.workflow_executor import WorkflowExecutor
    from src.db_models.notifications import NotificationDb

    execution_id = _paused_execution(
        client, as_user, 'ana@example.com,ben@example.com', True)
    record = WorkflowExecutor.record_required_approval

    def concurrent_change_then_record(self, *args, **kwargs):
        # As another transaction would: in SQL, so the copies the route read for its
        # checks (the same session here) still hold the old payload
        from sqlalchemy import text

        rows = db_session.execute(text(
            "SELECT id, recipient, action_payload FROM notifications"
            " WHERE action_type = 'workflow_approval'")).all()
        for row_id, recipient, raw in rows:
            payload = json.loads(raw or '{}')
            if payload.get('execution_id') == execution_id and recipient == ANA[0]:
                payload['changed_meanwhile'] = True
                db_session.execute(
                    text("UPDATE notifications SET action_payload = :p WHERE id = :i"),
                    {'p': json.dumps(payload), 'i': row_id})
        return record(self, *args, **kwargs)

    monkeypatch.setattr(WorkflowExecutor, 'record_required_approval',
                        concurrent_change_then_record)

    response, _, _ = _decision_reads(client, as_user, db_session, ANA, execution_id)

    assert response.status_code == 200, response.text
    db_session.expire_all()
    [ana_row] = [
        r for r in db_session.query(NotificationDb).filter_by(action_type='workflow_approval')
        if json.loads(r.action_payload or '{}').get('execution_id') == execution_id
        and r.recipient == ANA[0]
    ]
    payload = json.loads(ana_row.action_payload)
    assert payload.get('handled') is True  # this decision's bookkeeping
    assert payload.get('changed_meanwhile') is True  # the concurrent change kept


def test_a_failing_batch_reviewer_check_falls_back_to_each_row(
        client, as_user, db_session, monkeypatch):
    """The batch reviewer check raising doesn't hide the whole queue: each row is
    then checked on its own (``_visible_ids``), as before the batch."""
    from src.common import review_access

    ids = set(_under_review(client, as_user, 2))
    shown_before, _ = _queue_statements(client, as_user, db_session, STEWARD)
    assert ids <= shown_before

    real = review_access._open_asset_reviewer_ids

    def broken_for_a_batch(db, user, entity_type, ids):
        # The per-row check asks about one id; the batch about all of them
        if len(ids) > 1:
            raise RuntimeError('batch check failed')
        return real(db, user, entity_type, ids)

    monkeypatch.setattr(review_access, '_open_asset_reviewer_ids', broken_for_a_batch)
    shown, _ = _queue_statements(client, as_user, db_session, STEWARD)

    assert ids <= shown


def test_a_row_deleted_during_the_resume_does_not_fail_the_bookkeeping(
        client, as_user, db_session, monkeypatch):
    """The resume commits; an approval row removed meanwhile (here, during it) is not
    read from the copies taken before it: the bookkeeping reads the rows again."""
    import json

    from sqlalchemy import text

    from src.common.workflow_executor import WorkflowExecutor

    execution_id = _paused_execution(
        client, as_user, 'ana@example.com,ben@example.com', False)
    resume = WorkflowExecutor.resume_workflow

    def resume_then_delete_bens_row(self, *args, **kwargs):
        result = resume(self, *args, **kwargs)
        rows = db_session.execute(text(
            "SELECT id, recipient, action_payload FROM notifications"
            " WHERE action_type = 'workflow_approval'")).all()
        for row_id, recipient, raw in rows:
            if (json.loads(raw or '{}').get('execution_id') == execution_id
                    and recipient == BEN[0]):
                db_session.execute(text("DELETE FROM notifications WHERE id = :i"), {'i': row_id})
        return result

    monkeypatch.setattr(WorkflowExecutor, 'resume_workflow', resume_then_delete_bens_row)
    response, _, _ = _decision_reads(client, as_user, db_session, ANA, execution_id)

    assert response.status_code == 200, response.text
    assert response.json()['status'] == 'succeeded'
