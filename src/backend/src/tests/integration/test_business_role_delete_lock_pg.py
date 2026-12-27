"""A business role delete and a reference to the role, racing in two Postgres sessions.

The delete locks the role row (SELECT ... FOR UPDATE) and counts the references in the
same transaction. An owner assignment takes FOR KEY SHARE on the role through its foreign
key, and a workflow save takes FOR KEY SHARE through ``_lock_business_roles``. The two
sides must not both win: the reference waits for the delete, or the delete waits for the
reference and refuses. SQLite ignores row locks, so this runs only on Postgres.

The module **auto-skips** without a Postgres URL. It reads the same ``*_TEST_PG_URL``
variables as the other Postgres tests (CI sets ``SCHEDULER_TEST_PG_URL``). It builds the
app's tables in its own schema and drops it afterwards.
"""

import os
import threading
import time
import uuid
from collections.abc import Iterator
from typing import NamedTuple

import pytest
from sqlalchemy import create_engine, pool, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

import src.db_models  # noqa: F401  (registers every table on Base.metadata)
from src.common.database import Base
from src.controller.business_roles_manager import BusinessRoleInUseError, BusinessRolesManager
from src.db_models.business_owners import BusinessOwnerDb
from src.db_models.business_roles import BusinessRoleDb
from src.models.process_workflows import (
    ProcessWorkflowCreate,
    StepType,
    TriggerType,
    WorkflowStepCreate,
    WorkflowTrigger,
)
from src.repositories.process_workflows_repository import (
    WorkflowBusinessRoleMissingError,
    process_workflow_repo,
)

_PG_URL = (
    os.environ.get('BUSINESS_ROLE_TEST_PG_URL')
    or os.environ.get('SCHEDULER_TEST_PG_URL')
    or os.environ.get('UC_BULK_IMPORT_TEST_PG_URL')
    or os.environ.get('MIGRATION_TEST_PG_URL')
)

# How long a session is held back to see that the other side is really waiting on it
HOLD_SECONDS = 0.5
JOIN_SECONDS = 15


class Db(NamedTuple):
    sessions: sessionmaker
    schema: str


def _check_pg_or_skip() -> None:
    if not _PG_URL:
        pytest.skip('No *_TEST_PG_URL set: the business role lock is checked on Postgres')
    try:
        eng = create_engine(_PG_URL)
        with eng.connect() as c:
            c.execute(text('SELECT 1'))
        eng.dispose()
    except Exception as e:  # pragma: no cover - environment dependent
        pytest.skip(f'Postgres not reachable: {e}')


@pytest.fixture()
def db() -> Iterator[Db]:
    _check_pg_or_skip()
    admin = create_engine(_PG_URL)
    schema = f'role_lock_it_{uuid.uuid4().hex[:8]}'
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(
        _PG_URL,
        poolclass=pool.NullPool,
        connect_args={'options': f'-csearch_path={schema}'},
    )
    try:
        Base.metadata.create_all(bind=engine)
        yield Db(sessionmaker(bind=engine, autoflush=False), schema)
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()


def _committed_role(sessions: sessionmaker) -> uuid.UUID:
    role_id = uuid.uuid4()
    with sessions() as s:
        s.add(BusinessRoleDb(id=role_id, name=f'Role {role_id.hex[:8]}', status='active', is_system=False))
        s.commit()
    return role_id


def _owner_row(role_id: uuid.UUID) -> BusinessOwnerDb:
    return BusinessOwnerDb(
        object_type='data_product', object_id=str(uuid.uuid4()), user_email='owner@example.com',
        role_id=role_id, is_active=True,
    )


def _run_in_thread(fn):
    """Run ``fn`` in a thread; return (thread, outcome) where outcome gets 'value' or 'error'."""
    outcome: dict = {}

    def target():
        try:
            outcome['value'] = fn()
        except BaseException as e:  # noqa: BLE001 - the test inspects what the thread raised
            outcome['error'] = e

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread, outcome


def _assert_blocked(thread: threading.Thread) -> None:
    time.sleep(HOLD_SECONDS)
    assert thread.is_alive(), 'the other session should be waiting on the row lock'


class TestDeleteAgainstOwnerAssignment:

    def test_owner_insert_first_makes_the_delete_wait_then_refuse(self, db):
        role_id = _committed_role(db.sessions)
        owner_session = db.sessions()
        owner_session.add(_owner_row(role_id))
        owner_session.flush()  # the FK check now holds FOR KEY SHARE on the role row

        def delete_role():
            with db.sessions() as s:
                try:
                    return BusinessRolesManager().delete_role(s, role_id=role_id)
                finally:
                    s.rollback()

        thread, outcome = _run_in_thread(delete_role)
        try:
            _assert_blocked(thread)
            owner_session.commit()  # the assignment commits; the delete now counts it
        finally:
            owner_session.close()
        thread.join(JOIN_SECONDS)

        assert not thread.is_alive()
        error = outcome.get('error')
        assert isinstance(error, BusinessRoleInUseError)
        assert error.params['owner_assignments'] == 1
        assert 'Set it to Deprecated instead' in str(error)
        with db.sessions() as s:
            assert s.get(BusinessRoleDb, role_id) is not None

    def test_delete_first_makes_the_owner_insert_wait_then_refuse(self, db):
        role_id = _committed_role(db.sessions)
        delete_session = db.sessions()
        BusinessRolesManager().delete_role(delete_session, role_id=role_id)  # row locked, not committed

        def insert_owner():
            with db.sessions() as s:
                s.add(_owner_row(role_id))
                s.commit()

        thread, outcome = _run_in_thread(insert_owner)
        try:
            _assert_blocked(thread)
            delete_session.commit()  # the role is gone; the waiting insert now fails its FK
        finally:
            delete_session.close()
        thread.join(JOIN_SECONDS)

        assert not thread.is_alive()
        assert isinstance(outcome.get('error'), IntegrityError)
        with db.sessions() as s:
            assert s.get(BusinessRoleDb, role_id) is None


class TestDeleteAgainstWorkflowSave:

    def _workflow(self, role_id: uuid.UUID) -> ProcessWorkflowCreate:
        return ProcessWorkflowCreate(
            name=f'Notify {role_id.hex[:6]}',
            trigger=WorkflowTrigger(type=TriggerType.ON_CREATE),
            steps=[WorkflowStepCreate(
                step_id='notify', name='Notify', step_type=StepType.NOTIFICATION,
                config={'recipients': [f'business:{role_id}']}, order=0,
            )],
        )

    def test_save_waits_for_a_delete_then_refuses_the_deleted_role(self, db):
        role_id = _committed_role(db.sessions)
        delete_session = db.sessions()
        BusinessRolesManager().delete_role(delete_session, role_id=role_id)  # row locked, not committed

        def save_workflow():
            with db.sessions() as s:
                return process_workflow_repo.create(s, self._workflow(role_id))

        thread, outcome = _run_in_thread(save_workflow)
        try:
            _assert_blocked(thread)
            delete_session.commit()
        finally:
            delete_session.close()
        thread.join(JOIN_SECONDS)

        assert not thread.is_alive()
        error = outcome.get('error')
        assert isinstance(error, WorkflowBusinessRoleMissingError)
        assert error.code == 'business_role_not_found'

    def test_saved_reference_is_seen_by_the_delete(self, db):
        role_id = _committed_role(db.sessions)
        with db.sessions() as s:
            wf = process_workflow_repo.create(s, self._workflow(role_id))
            wf_id, wf_name = wf.id, wf.name

        with db.sessions() as s:
            with pytest.raises(BusinessRoleInUseError) as exc_info:
                BusinessRolesManager().delete_role(s, role_id=role_id)

        assert exc_info.value.params['workflows'] == [{'id': str(wf_id), 'name': wf_name}]
        assert exc_info.value.params['owner_assignments'] == 0


class TestReferenceForms:
    """The delete finds every form of reference a workflow save accepts (#1847 review)."""

    def test_an_uppercase_reference_keeps_the_role(self, db):
        # The save parses the token with UUID(), so it accepts upper-case hex; Postgres
        # LIKE is case-sensitive (SQLite's isn't, which hid this).
        role_id = _committed_role(db.sessions)
        with db.sessions() as s:
            wf = process_workflow_repo.create(s, ProcessWorkflowCreate(
                name='Notify upper',
                trigger=WorkflowTrigger(type=TriggerType.ON_CREATE),
                steps=[WorkflowStepCreate(
                    step_id='notify', name='Notify', step_type=StepType.NOTIFICATION,
                    config={'recipients': [f'business:{str(role_id).upper()}']}, order=0,
                )],
            ))
            wf_id, wf_name = wf.id, wf.name

        with db.sessions() as s:
            with pytest.raises(BusinessRoleInUseError) as exc_info:
                BusinessRolesManager().delete_role(s, role_id=role_id)

        assert exc_info.value.params['workflows'] == [{'id': str(wf_id), 'name': wf_name}]
        with db.sessions() as s:
            assert s.get(BusinessRoleDb, role_id) is not None


class TestStaleUpdateAfterDelete:
    """An update that read the steps before another update dropped the role, and the role's
    delete, must not write the reference back (#1847 review)."""

    def _steps(self, role_id: uuid.UUID, timeout_days: int) -> list:
        return [WorkflowStepCreate(
            step_id='approve', name='Approve', step_type=StepType.APPROVAL,
            config={'approvers': f'business:{role_id}', 'timeout_days': timeout_days}, order=0,
        )]

    def test_stale_update_is_refused_after_the_role_is_gone(self, db):
        from src.models.process_workflows import ProcessWorkflowUpdate

        role_id = _committed_role(db.sessions)
        with db.sessions() as s:
            wf_id = process_workflow_repo.create(s, ProcessWorkflowCreate(
                name='Approve stale', trigger=WorkflowTrigger(type=TriggerType.ON_CREATE),
                steps=self._steps(role_id, 3),
            )).id

        # A reads the workflow: its steps still reference the role
        session_a = db.sessions()
        try:
            loaded = process_workflow_repo.get(session_a, wf_id)
            assert 'business:' in loaded.steps[0].config

            # B drops the role from the step and commits; then the role is deleted
            with db.sessions() as s:
                process_workflow_repo.update(s, wf_id, ProcessWorkflowUpdate(steps=[WorkflowStepCreate(
                    step_id='approve', name='Approve', step_type=StepType.APPROVAL,
                    config={'approvers': 'requester', 'timeout_days': 3}, order=0,
                )]))
            with db.sessions() as s:
                BusinessRolesManager().delete_role(s, role_id=role_id)
                s.commit()

            # A saves its changed step, still with the role
            with pytest.raises(WorkflowBusinessRoleMissingError):
                process_workflow_repo.update(session_a, wf_id, ProcessWorkflowUpdate(steps=self._steps(role_id, 5)))
            session_a.rollback()
        finally:
            session_a.close()

        with db.sessions() as s:
            config = process_workflow_repo.get(s, wf_id).steps[0].config
        assert 'business:' not in config

    def test_a_second_update_waits_for_the_first(self, db):
        from src.models.process_workflows import ProcessWorkflowUpdate

        role_id = _committed_role(db.sessions)
        with db.sessions() as s:
            wf_id = process_workflow_repo.create(s, ProcessWorkflowCreate(
                name='Approve serial', trigger=WorkflowTrigger(type=TriggerType.ON_CREATE),
                steps=self._steps(role_id, 3),
            )).id

        first = db.sessions()
        process_workflow_repo._lock_for_update(first, wf_id)  # an update in flight, not committed

        def second_update():
            with db.sessions() as s:
                return process_workflow_repo.update(s, wf_id, ProcessWorkflowUpdate(description='second')).version

        thread, outcome = _run_in_thread(second_update)
        try:
            _assert_blocked(thread)
            first.commit()
        finally:
            first.close()
        thread.join(JOIN_SECONDS)

        assert not thread.is_alive()
        assert outcome.get('value') == 2


class TestUpdateLockAgainstReferences:
    """The update's row lock (#1872, FOR NO KEY UPDATE) holds off a concurrent rename or
    delete, but not an owner assignment, whose foreign key check takes FOR KEY SHARE."""

    def _hold_update_lock(self, db):
        role_id = _committed_role(db.sessions)
        session = db.sessions()
        assert BusinessRolesManager().get_role_for_update(session, role_id=role_id) is not None
        return role_id, session

    def test_owner_insert_does_not_wait_on_an_update(self, db):
        role_id, update_session = self._hold_update_lock(db)

        def insert_owner():
            with db.sessions() as s:
                s.add(_owner_row(role_id))
                s.commit()

        try:
            thread, outcome = _run_in_thread(insert_owner)
            thread.join(JOIN_SECONDS)
            assert not thread.is_alive(), 'the insert waited on the update lock'
            assert 'error' not in outcome
        finally:
            update_session.rollback()
            update_session.close()

    def test_a_second_update_waits_for_the_first(self, db):
        role_id, update_session = self._hold_update_lock(db)

        def lock_again():
            with db.sessions() as s:
                try:
                    return BusinessRolesManager().get_role_for_update(s, role_id=role_id)
                finally:
                    s.rollback()

        thread, outcome = _run_in_thread(lock_again)
        try:
            _assert_blocked(thread)
        finally:
            update_session.rollback()
            update_session.close()
        thread.join(JOIN_SECONDS)
        assert not thread.is_alive()
        assert outcome.get('value') is not None
