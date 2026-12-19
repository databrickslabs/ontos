"""Two publications of one product at the same time start one gate run (#996), on Postgres.

Each publication has its own engine and session, as two app instances do. Both look for
a gate run to reuse before either has started one (a barrier holds them there), so only
``uq_wf_exec_open_gate_run`` keeps them from starting two runs and two approval requests:
the second insert fails, and that publication reuses the first one's run. Runs only when
``SEARCH_TEST_PG_URL`` points at a Postgres database (in a throwaway schema dropped
afterwards)::

    SEARCH_TEST_PG_URL=postgresql+psycopg2://user:pw@localhost:5432/db \\
        hatch -e dev run pytest src/tests/integration/test_before_publish_gate_concurrency_pg.py
"""
import json
import os
import threading
import uuid
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from src.common.database import Base

_PG_URL = os.environ.get('SEARCH_TEST_PG_URL')

pytestmark = pytest.mark.skipif(not _PG_URL, reason='SEARCH_TEST_PG_URL not set')

APPROVER = 'cro@example.com'


@pytest.fixture
def sessions():
    """A session factory per simulated app instance, on one throwaway schema."""
    name = f'gate_it_{uuid.uuid4().hex[:8]}'
    admin = create_engine(_PG_URL)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{name}"'))
    engines = []

    def instance():
        engine = create_engine(_PG_URL, connect_args={'options': f'-csearch_path={name}'})
        engines.append(engine)
        return sessionmaker(bind=engine, autoflush=False)

    try:
        Base.metadata.create_all(instance().kw['bind'])
        yield instance
    finally:
        for engine in engines:
            engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{name}" CASCADE'))
        admin.dispose()


def _setup(db):
    """A before_publish gate with an approval step, and an active product to publish."""
    from src.controller.workflows_manager import WorkflowsManager
    from src.db_models.data_products import DataProductDb
    from src.models.process_workflows import (
        EntityType, ProcessWorkflowCreate, ScopeType, StepType, TriggerType, WorkflowScope,
        WorkflowStepCreate, WorkflowTrigger,
    )

    gate = WorkflowsManager(db).create_workflow(ProcessWorkflowCreate(
        name='Pre-publish sign-off',
        trigger=WorkflowTrigger(type=TriggerType.BEFORE_PUBLISH,
                                entity_types=[EntityType.DATA_PRODUCT]),
        scope=WorkflowScope(type=ScopeType.ALL),
        steps=[WorkflowStepCreate(
            step_id='sign_off', name='CRO sign-off', step_type=StepType.APPROVAL,
            config={'approvers': APPROVER},
        )],
    ))
    product = DataProductDb(
        id=str(uuid.uuid4()), name='risk-positions', version='1.0.0', status='active',
        api_version='v1.0.0', kind='DataProduct', publication_scope='none',
    )
    db.add(product)
    db.commit()
    return gate.id, product.id


def _publish(session_factory, product_id, outcomes, index):
    from src.common.workflow_triggers import PublishBlockedError
    from src.controller.data_products_manager import DataProductsManager

    db = session_factory()
    try:
        manager = DataProductsManager(db=db, ws_client=MagicMock(),
                                      notifications_manager=MagicMock(), tags_manager=MagicMock())
        manager._validate_output_port_contracts = lambda *a, **k: None
        try:
            manager.set_publication_scope(product_id, 'organization', f'p{index}@example.com', db=db)
            db.commit()
            outcomes[index] = 'published'
        except PublishBlockedError as blocked:
            db.rollback()
            outcomes[index] = [r.get('code') for r in blocked.params['reasons']]
    except Exception as e:  # reported by the test
        outcomes[index] = repr(e)
    finally:
        db.close()


def test_two_concurrent_publications_start_one_run_and_one_approval_request(
    sessions, monkeypatch,
):
    import src.common.workflow_triggers as triggers
    from src.db_models.notifications import NotificationDb
    from src.db_models.process_workflows import WorkflowExecutionDb

    setup = sessions()()
    gate_id, product_id = _setup(setup)
    setup.close()

    # Both publications have found no run to reuse before either starts one
    barrier = threading.Barrier(2, timeout=30)
    look_up = triggers._reusable_publish_gate_run

    def reusable_then_wait(*args, **kwargs):
        found = look_up(*args, **kwargs)
        barrier.wait()
        return found

    monkeypatch.setattr(triggers, '_reusable_publish_gate_run', reusable_then_wait)
    outcomes = [None, None]
    threads = [
        threading.Thread(target=_publish, args=(sessions(), product_id, outcomes, i))
        for i in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    # Both are blocked by the one run: waiting for its approval, or (the second one,
    # when it read the run before the first one paused it) still running
    for outcome in outcomes:
        assert outcome in (['waiting_for_approval'], ['execution_status']), outcomes
    check = sessions()()
    try:
        runs = check.query(WorkflowExecutionDb).filter(
            WorkflowExecutionDb.workflow_id == gate_id,
        ).all()
        assert len(runs) == 1, [(r.id, r.status) for r in runs]
        (run,) = runs
        assert run.status == 'paused'
        assert run.gate_key == json.dumps(['data_product', product_id, '1.0.0'])
        approvals = [
            n for n in check.query(NotificationDb).filter(
                NotificationDb.action_type == 'workflow_approval').all()
            if json.loads(n.action_payload or '{}').get('execution_id') == run.id
        ]
        assert len(approvals) == 1
        assert approvals[0].recipient == APPROVER
    finally:
        check.close()
