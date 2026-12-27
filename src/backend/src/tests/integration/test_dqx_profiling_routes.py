"""The DQX profiling routes (#72): coded errors, cancelling, and who may.

Starting and cancelling need data-contracts read/write and a contract the
caller may read (the list's rule: a draft only for its owner and owning team),
as reading the runs does.
"""
import uuid
from datetime import timedelta

import pytest

from src.app import app
from src.common.authorization import get_user_details_from_sdk
from src.common.timestamps import utc_now
from src.db_models.data_contracts import DataContractDb, DataProfilingRunDb, SchemaObjectDb
from src.db_models.teams import TeamDb, TeamMemberDb
from src.db_models.workflow_installations import WorkflowInstallationDb
from src.models.users import UserInfo
from src.routes.data_contracts_routes import get_jobs_manager
from src.tests.unit.test_dqx_profiling_stale import FakeJobs

OWNER, TEAMMATE, OUTSIDER, CONSUMER = ('owner@example.com', 'teammate@example.com',
                                       'outsider@example.com', 'consumer@example.com')
PERSONAS = {
    'teammate': (TEAMMATE, ['data-producers']),
    'outsider': (OUTSIDER, ['data-producers']),  # not in the owning team
    'consumer': (CONSUMER, ['data-consumers']),  # data-contracts read only
}


@pytest.fixture
def jobs():
    fake = FakeJobs()
    app.dependency_overrides[get_jobs_manager] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_jobs_manager, None)


@pytest.fixture
def as_persona(client):
    def _switch(persona):
        email, groups = PERSONAS[persona]

        async def _override():
            return UserInfo(username=email, email=email, user=email, ip='127.0.0.1', groups=groups)

        app.dependency_overrides[get_user_details_from_sdk] = _override
        return client

    return _switch


@pytest.fixture
def draft(db_session):
    """A team draft: readable by the team (the owner and the teammate) only."""
    db_session.connection().begin_nested()  # a 404 rolls back only the request
    team = TeamDb(id=str(uuid.uuid4()), name=f'team-{uuid.uuid4().hex[:8]}', created_by=OWNER, updated_by=OWNER)
    db_session.add(team)
    db_session.flush()
    for email in (OWNER, TEAMMATE):
        db_session.add(TeamMemberDb(team_id=team.id, member_type='user', member_identifier=email, added_by=OWNER))
    row = DataContractDb(id=str(uuid.uuid4()), name='orders', version='0.1.0', status='draft',
                         owner_team_id=team.id)  # a team draft
    db_session.add(row)
    db_session.flush()
    db_session.add(SchemaObjectDb(id=str(uuid.uuid4()), contract_id=row.id, name='orders_tbl',
                                  physical_name='main.sales.orders'))
    if not db_session.query(WorkflowInstallationDb).filter_by(workflow_id='dqx_profile_datasets').first():
        db_session.add(WorkflowInstallationDb(id=str(uuid.uuid4()), workflow_id='dqx_profile_datasets',
                                              name='DQX profiling', job_id=77, status='installed'))
    db_session.commit()
    return row


def _running(db, contract):
    run = DataProfilingRunDb(id=str(uuid.uuid4()), contract_id=contract.id, source='dqx',
                             schema_names='["orders_tbl"]', status='running', run_id='9001',
                             started_at=utc_now() - timedelta(minutes=1), triggered_by=OWNER)
    db.add(run)
    db.commit()
    return run


def _start(client, contract, names=('orders_tbl',)):
    return client.post(f'/api/data-contracts/{contract.id}/profile', json={'schema_names': list(names)})


def test_a_job_that_cannot_be_started_is_a_coded_error(as_persona, draft, jobs):
    jobs.run_error = ValueError('default auth: cannot configure default credentials')
    r = _start(as_persona('teammate'), draft)
    assert r.status_code == 502
    assert r.json()['detail']['code'] == 'profiling_job_start_failed'
    assert 'credentials' not in r.text


def test_no_schema_is_a_coded_400(as_persona, draft, jobs):
    r = _start(as_persona('teammate'), draft, names=())
    assert r.status_code == 400 and r.json()['detail']['code'] == 'profiling_schema_names_required'


def test_a_second_start_is_a_coded_409(as_persona, db_session, draft, jobs):
    _running(db_session, draft)
    jobs.set_state(9001, 'RUNNING')
    r = _start(as_persona('teammate'), draft)
    assert r.status_code == 409 and r.json()['detail']['code'] == 'profiling_run_in_progress'


@pytest.mark.parametrize('persona,expected', [('teammate', 200), ('outsider', 404), ('consumer', 403)])
def test_who_may_start(as_persona, draft, jobs, persona, expected):
    assert _start(as_persona(persona), draft).status_code == expected
    assert len(jobs.started) == (1 if expected == 200 else 0)


@pytest.mark.parametrize('persona,expected', [('teammate', 200), ('outsider', 404), ('consumer', 403)])
def test_who_may_cancel(as_persona, db_session, draft, jobs, persona, expected):
    run = _running(db_session, draft)
    r = as_persona(persona).post(f'/api/data-contracts/{draft.id}/profile-runs/{run.id}/cancel')
    assert r.status_code == expected
    assert jobs.cancelled == ([9001] if expected == 200 else [])
    if expected == 200:
        assert (r.json()['status'], r.json()['error_code']) == ('failed', 'profiling_job_canceled')


def test_cancelling_a_finished_run_is_a_coded_409(as_persona, db_session, draft, jobs):
    run = _running(db_session, draft)
    jobs.set_state(9001, 'TERMINATED', 'SUCCESS')
    client = as_persona('teammate')
    assert client.get(f'/api/data-contracts/{draft.id}/profile-runs').json()[0]['status'] == 'completed'
    r = client.post(f'/api/data-contracts/{draft.id}/profile-runs/{run.id}/cancel')
    assert r.status_code == 409 and r.json()['detail']['code'] == 'profiling_run_not_active'


def test_an_unknown_run_is_a_coded_404(as_persona, draft, jobs):
    r = as_persona('teammate').post(f'/api/data-contracts/{draft.id}/profile-runs/{uuid.uuid4()}/cancel')
    assert r.status_code == 404 and r.json()['detail']['code'] == 'profiling_run_not_found'
