"""An AR's recompute schedule is validated on save with the scheduler's parser, and an invalid
stored schedule is logged, not silently skipped (ARF 1.2.0 slice 4, review finding 4)."""
from unittest.mock import MagicMock

import pytest

from src.common.api_errors import CodedValueError
from src.common.quartz_cron import validate_in_app_cron
from src.controller import authority_resolution_manager as arm
from src.controller.authority_resolution_manager import AuthorityResolutionManager
from src.models.authority_resolution import AuthorityRelationCreate, AuthorityRelationUpdate, CriterionInput

DAILY = "0 0 6 * * ?"


def _create(db, **kwargs):
    mgr = AuthorityResolutionManager()
    rel = mgr.create_relation(db, AuthorityRelationCreate(
        name="Scheduled", criteria=[CriterionInput(name="Ok", rule="ASSERT TRUE")], **kwargs,
    ), caller_is_admin=True)
    db.commit()
    return mgr, rel


def test_a_non_quartz_schedule_is_refused_on_create_with_a_code(db_session):
    with pytest.raises(CodedValueError) as exc:
        _create(db_session, schedule_cron="not a cron")
    assert exc.value.code == "cron_field_count"


def test_a_five_field_unix_schedule_is_refused_because_the_scheduler_reads_quartz(db_session):
    with pytest.raises(CodedValueError) as exc:
        _create(db_session, schedule_cron="0 6 * * 1")
    assert exc.value.code == "cron_field_count"


def test_a_valid_schedule_is_stored_in_its_normalised_form(db_session):
    _, rel = _create(db_session, schedule_cron=DAILY)
    assert rel.schedule_cron == validate_in_app_cron(DAILY)


def test_an_empty_schedule_clears_it(db_session):
    _, rel = _create(db_session, schedule_cron="")
    assert rel.schedule_cron is None


def test_an_invalid_schedule_on_update_is_refused_and_the_row_is_unchanged(db_session):
    from src.db_models.authority_resolution import AuthorityRelationDb
    mgr, rel = _create(db_session, schedule_cron=DAILY)
    rel_id, stored = rel.id, rel.schedule_cron
    with pytest.raises(CodedValueError):
        mgr.update_relation(db_session, rel_id, AuthorityRelationUpdate(schedule_cron="bogus"), caller_is_admin=True)
    assert db_session.get(AuthorityRelationDb, rel_id).schedule_cron == stored   # refused before any write


def test_an_invalid_stored_schedule_is_logged_with_its_code_during_recompute(db_session, monkeypatch):
    mgr, rel = _create(db_session, schedule_cron=DAILY)
    rel.schedule_cron = "broken"          # a schedule stored before validation existed
    db_session.commit()
    recorder = MagicMock()
    monkeypatch.setattr(arm, "logger", recorder)
    summary = mgr.recompute_scheduled(db_session)
    result = next(r for r in summary["results"] if r["relation_id"] == rel.id)
    assert result["reason"] == "invalid_schedule" and result["code"] == "cron_field_count"
    warned = [c.args for c in recorder.warning.call_args_list]
    assert any("invalid schedule" in args[0] and args[2] == "cron_field_count" for args in warned)


def test_an_unchanged_stored_schedule_is_not_revalidated_or_rewritten(db_session):
    from src.db_models.authority_resolution import AuthorityRelationDb
    mgr, rel = _create(db_session, schedule_cron=DAILY)
    rel_id = rel.id
    rel.schedule_cron = "stored before validation"          # not valid now, but stored
    db_session.commit()
    before = mgr.definition_hash(db_session, rel)
    mgr.update_relation(db_session, rel_id, AuthorityRelationUpdate(schedule_cron="stored before validation"),
                        caller_is_admin=True)
    db_session.commit()
    stored = db_session.get(AuthorityRelationDb, rel_id)
    assert stored.schedule_cron == "stored before validation"
    assert mgr.definition_hash(db_session, stored) == before


def test_a_changed_schedule_is_validated_and_stored_normalised(db_session):
    from src.db_models.authority_resolution import AuthorityRelationDb
    mgr, rel = _create(db_session, schedule_cron=DAILY)
    rel_id = rel.id
    mgr.update_relation(db_session, rel_id, AuthorityRelationUpdate(schedule_cron="0 0 7 * * ?"), caller_is_admin=True)
    db_session.commit()
    assert db_session.get(AuthorityRelationDb, rel_id).schedule_cron == validate_in_app_cron("0 0 7 * * ?")
