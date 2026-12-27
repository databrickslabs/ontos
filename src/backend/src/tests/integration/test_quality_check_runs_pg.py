"""A run of a contract's authored rules and a save of the contract, on Postgres (#2236, #1102).

A save that may recreate the rules holds the contract's lock
(``QualityManager.lock_contract_rules``) while it deletes them. The run reads
which of its rules are still there under the same lock, so a rule the save
deletes keeps its result (history) and gets no measurement, and the run
succeeds. Auto-skips without ``SEARCH_TEST_PG_URL``::

    SEARCH_TEST_PG_URL=postgresql+psycopg2://user:pw@localhost:5432/db \\
        hatch -e dev run pytest src/tests/integration/test_quality_check_runs_pg.py
"""
import os
import threading
import time
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from src.common.database import Base
from src.controller import quality_check_runs as runs
from src.controller.dq_executor import RuleOutcome
from src.controller.quality_manager import QualityManager
from src.db_models.data_contracts import DataContractDb, DataQualityCheckDb, SchemaObjectDb, SchemaPropertyDb
from src.db_models.data_quality_checks import DataQualityCheckResultDb
from src.db_models.quality import QualityItemDb

_PG_URL = os.environ.get('SEARCH_TEST_PG_URL')

pytestmark = pytest.mark.skipif(not _PG_URL, reason='SEARCH_TEST_PG_URL not set')


class FakeExecutor:
    source = 'dqx'

    def run_table(self, table, rules):
        return [RuleOutcome(check_id=r.check_id, fingerprint=r.fingerprint, table=table, kind='rule',
                            total_rows=10, failed_rows=0) for r in rules]


@pytest.fixture
def pg():
    """A session factory on a fresh schema (create_all), dropped afterwards."""
    schema = f'dq_check_runs_it_{uuid.uuid4().hex[:8]}'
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


@pytest.fixture
def contract(pg):
    """An active contract, table main.sales.orders, with two rules DQX can run."""
    with pg() as db:
        cid = str(uuid.uuid4())
        db.add(DataContractDb(id=cid, name=f'runs-{uuid.uuid4().hex[:6]}', version='1.0.0', status='active',
                              api_version='v3.1.0'))
        db.flush()
        obj = SchemaObjectDb(id=str(uuid.uuid4()), contract_id=cid, name='orders',
                             physical_name='main.sales.orders')
        db.add(obj)
        db.flush()
        prop = SchemaPropertyDb(id=str(uuid.uuid4()), object_id=obj.id, name='order_id', physical_name='id',
                                required=True)
        db.add(prop)
        db.flush()
        nulls = DataQualityCheckDb(id=str(uuid.uuid4()), object_id=obj.id, property_id=prop.id, name='no nulls',
                                   type='library', metric='nullValues', must_be='0', dimension='completeness')
        rows = DataQualityCheckDb(id=str(uuid.uuid4()), object_id=obj.id, name='rows', type='library',
                                  metric='rowCount', must_be_ge='1')
        db.add_all([nulls, rows])
        db.commit()
        return {'cid': cid, 'nulls': nulls.id, 'rows': rows.id}


def _waiting_on_an_advisory_lock(pg) -> bool:
    with pg() as db:
        return bool(db.execute(text(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted")).scalar())


def test_a_rule_a_save_deletes_while_the_run_records_gets_no_measurement(pg, contract):
    save = pg()
    # the save: holds the contract's lock and deletes a rule, not yet committed
    QualityManager.lock_contract_rules(save, contract['cid'])
    save.query(DataQualityCheckDb).filter_by(id=contract['rows']).delete(synchronize_session=False)
    save.flush()

    outcome = {}

    def run():
        with pg() as db:
            try:
                result = runs.execute_run(db, contract_id=contract['cid'], executor=FakeExecutor(),
                                          job_run_id='81')
                outcome['status'] = result.status
            except Exception as e:  # the run failing is the bug
                outcome['error'] = e

    thread = threading.Thread(target=run)
    thread.start()
    deadline = time.monotonic() + 10
    while not _waiting_on_an_advisory_lock(pg):
        assert time.monotonic() < deadline, 'the run never waited for the contract lock'
        time.sleep(0.05)
    save.commit()
    save.close()
    thread.join(timeout=20)

    assert outcome.get('status') == 'succeeded', outcome
    with pg() as db:
        results = sorted(r.check_id for r in db.query(DataQualityCheckResultDb).all())
        measured = [i.check_id for i in db.query(QualityItemDb).all()]
    assert results == sorted([contract['nulls'], contract['rows']])  # the deleted rule keeps its result
    assert measured == [contract['nulls']]
