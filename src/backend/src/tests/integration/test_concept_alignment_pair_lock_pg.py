"""Decisions on one concept pair from two sessions at once, on a real Postgres (#2189 review).

The unique constraint of ``concept_alignment_decisions`` covers the ordered pair only: two
accepts made at once from either side (A -> B and B -> A) would both find no row and both
insert one. ``ConceptAlignmentsRepository.lock_pair`` takes a transaction advisory lock on the
unordered pair first; these tests run the manager's sequence (lock, read the pair, save) in two
sessions and check that the second one waits, then replaces the first one's row.

SQLite has no advisory locks (the lock is a no-op there), so this module **auto-skips**
without Postgres. Point ``CONCEPT_ALIGNMENT_TEST_PG_URL`` (or one of the other
``*_TEST_PG_URL`` variables CI sets) at a throwaway database. Each test builds the app's
tables in its own schema and drops it afterwards.
"""
import os
import threading
import time
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from src.common.database import Base
import src.db_models  # noqa: F401  (registers every table on Base.metadata)
from src.db_models.concept_alignments import ConceptAlignmentDecisionDb
from src.repositories.concept_alignments_repository import ACCEPTED, concept_alignments_repo

_PG_URL = (
    os.environ.get("CONCEPT_ALIGNMENT_TEST_PG_URL")
    or os.environ.get("UC_BULK_IMPORT_TEST_PG_URL")
    or os.environ.get("SCHEDULER_TEST_PG_URL")
    or os.environ.get("SEARCH_TEST_PG_URL")
)
_WAIT_S = 10


@pytest.fixture()
def pg():
    """An engine whose connections use a fresh schema holding the app's tables."""
    if not _PG_URL:
        pytest.skip("No *_TEST_PG_URL set: the advisory lock only exists on Postgres")
    admin = create_engine(_PG_URL)
    try:
        with admin.connect() as c:
            c.execute(text("SELECT 1"))
    except Exception as e:  # pragma: no cover - environment dependent
        pytest.skip(f"Postgres not reachable: {e}")
    schema = f"concept_align_it_{uuid.uuid4().hex[:8]}"
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(_PG_URL, connect_args={"options": f"-csearch_path={schema}"})
    try:
        Base.metadata.create_all(bind=engine)
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()


@pytest.fixture()
def pair():
    # Advisory locks are database-wide: IRIs per test keep parallel runs apart
    tag = uuid.uuid4().hex[:8]
    return f"http://a/{tag}", f"http://b/{tag}"


def _wait_until_blocked(engine, pid):
    """Wait until backend ``pid`` waits for an advisory lock; False on timeout."""
    deadline = time.monotonic() + _WAIT_S
    with engine.connect() as conn:
        while time.monotonic() < deadline:
            waiting = conn.execute(
                text(
                    "SELECT count(*) FROM pg_locks "
                    "WHERE locktype = 'advisory' AND NOT granted AND pid = :pid"
                ),
                {"pid": pid},
            ).scalar()
            if waiting:
                return True
            conn.rollback()
            time.sleep(0.05)
    return False


def _decide(db, source, target):
    """The manager's sequence for an accept: lock the pair, read it, save the decision."""
    concept_alignments_repo.lock_pair(db, source, target)
    concept_alignments_repo.get_pair(db, source, target)
    concept_alignments_repo.save(
        db,
        source_iri=source,
        target_iri=target,
        decision=ACCEPTED,
        link_type="skos:closeMatch",
        score=0.8,
        evidence_coverage=0.7,
        evidence=None,
        note=None,
        decided_by="t",
    )


def _pid(db):
    return db.execute(text("SELECT pg_backend_pid()")).scalar()


def test_opposite_accepts_at_once_leave_one_row_in_the_last_direction(pg, pair):
    a, b = pair
    first, second = Session(bind=pg), Session(bind=pg)
    out = {}
    try:
        _decide(first, a, b)  # A -> B, transaction (and lock) still open
        second_pid = _pid(second)

        def run():
            try:
                _decide(second, b, a)  # B -> A at the same time
                second.commit()
            except Exception as e:  # noqa: BLE001 - the test inspects it
                out["error"] = e

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        assert _wait_until_blocked(pg, second_pid), "the second accept did not wait for the lock"

        first.commit()
        thread.join(_WAIT_S)
        assert not thread.is_alive()
        assert "error" not in out, out
    finally:
        first.close()
        second.close()

    with Session(bind=pg) as db:
        rows = db.query(ConceptAlignmentDecisionDb).all()
        assert [(r.source_iri, r.target_iri) for r in rows] == [(b, a)]


def test_the_lock_key_is_the_same_from_either_side(pg, pair):
    a, b = pair
    holder, other = Session(bind=pg), Session(bind=pg)
    try:
        concept_alignments_repo.lock_pair(holder, a, b)
        got = other.execute(
            text("SELECT pg_try_advisory_xact_lock(hashtext(:k))"),
            {"k": concept_alignments_repo.pair_lock_key(b, a)},
        ).scalar()
        assert got is False
        holder.rollback()  # ending the transaction releases it
        got = other.execute(
            text("SELECT pg_try_advisory_xact_lock(hashtext(:k))"),
            {"k": concept_alignments_repo.pair_lock_key(b, a)},
        ).scalar()
        assert got is True
    finally:
        holder.close()
        other.close()
