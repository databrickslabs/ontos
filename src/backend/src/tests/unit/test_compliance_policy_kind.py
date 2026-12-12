"""Policy kinds (general | maturity) on the Compliance page and in the score (#1630).

Maturity checks are compliance policies that never get a run. The Overall
Compliance score, Active Rules and Critical Issues count the general policies by
default; inactive policies and policies without any run are left out.
"""
import os

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import uuid
from datetime import datetime, timedelta

import pytest

from src.controller.compliance_manager import (
    GENERAL_POLICY_KINDS,
    ComplianceManager,
    parse_policy_kinds,
)
from src.db_models.compliance import (
    POLICY_KIND_GENERAL,
    POLICY_KIND_MATURITY,
    CompliancePolicyDb,
    ComplianceRunDb,
)


def _policy(db, name, *, kind=POLICY_KIND_GENERAL, severity='medium', is_active=True):
    policy = CompliancePolicyDb(
        id=str(uuid.uuid4()), name=name, is_active=is_active, severity=severity, kind=kind,
        rule="MATCH (p:data_product) ASSERT p.name != ''",
    )
    db.add(policy)
    db.flush()
    return policy


def _run(db, policy, score, *, status='succeeded', success=7, failure=3):
    db.add(ComplianceRunDb(
        id=str(uuid.uuid4()), policy_id=policy.id, status=status,
        success_count=success, failure_count=failure, score=score,
        started_at=datetime.utcnow() - timedelta(minutes=1),
    ))
    db.flush()


def test_parse_policy_kinds_accepts_names_and_all():
    assert parse_policy_kinds(None) is None
    assert parse_policy_kinds('') is None
    assert parse_policy_kinds('all') is None
    assert parse_policy_kinds('general') == frozenset({'general'})
    assert parse_policy_kinds(' General , MATURITY ') == frozenset({'general', 'maturity'})
    with pytest.raises(ValueError, match='Unknown policy kind: workflow'):
        parse_policy_kinds('workflow')


def test_overall_score_counts_only_general_policies_with_a_run(db_session):
    general = _policy(db_session, 'general scored')
    _run(db_session, general, 40.0)
    _policy(db_session, 'general never run')
    maturity = _policy(db_session, '[Maturity L1] Name', kind=POLICY_KIND_MATURITY)
    # A maturity check is never a run, but if one had a score it must not move the general score
    _run(db_session, maturity, 0.0)

    stats = ComplianceManager().get_compliance_stats(db_session)

    assert stats['overall_compliance'] == 40.0
    assert stats['active_policies'] == 2
    assert stats['scored_policies'] == 1
    assert stats['not_yet_run'] == 1


def test_maturity_checks_without_runs_do_not_drag_the_score_to_zero(db_session):
    general = _policy(db_session, 'general scored')
    _run(db_session, general, 50.0)
    for n in range(1, 6):
        _policy(db_session, f'[Maturity L{n}] gate', kind=POLICY_KIND_MATURITY)

    data = ComplianceManager().get_policies_with_stats(db_session, kinds=GENERAL_POLICY_KINDS)

    assert [p['name'] for p in data['policies']] == ['general scored']
    assert data['stats']['overall_compliance'] == 50.0
    assert data['stats']['active_policies'] == 1
    assert data['kind_counts'] == {'general': 1, 'maturity': 5}


def test_inactive_policies_are_left_out_of_the_score_and_the_active_count(db_session):
    scored = _policy(db_session, 'active scored')
    _run(db_session, scored, 80.0)
    off = _policy(db_session, 'inactive scored', is_active=False, severity='critical')
    _run(db_session, off, 10.0)

    stats = ComplianceManager().get_compliance_stats(db_session)

    assert stats['overall_compliance'] == 80.0
    assert stats['active_policies'] == 1
    assert stats['critical_issues'] == 0


def test_stats_follow_the_selected_kind(db_session):
    general = _policy(db_session, 'general scored')
    _run(db_session, general, 60.0)
    maturity = _policy(db_session, 'maturity critical', kind=POLICY_KIND_MATURITY, severity='critical')
    _run(db_session, maturity, 10.0)

    manager = ComplianceManager()
    general_only = manager.get_compliance_stats(db_session, kinds=frozenset({POLICY_KIND_GENERAL}))
    maturity_only = manager.get_compliance_stats(db_session, kinds=frozenset({POLICY_KIND_MATURITY}))
    everything = manager.get_compliance_stats(db_session, kinds=None)

    assert general_only['overall_compliance'] == 60.0
    assert general_only['critical_issues'] == 0
    assert maturity_only['overall_compliance'] == 10.0
    assert maturity_only['critical_issues'] == 1
    assert everything['active_policies'] == 2


def test_the_policy_list_filters_by_kind_and_reports_counts(db_session):
    _policy(db_session, 'general one')
    _policy(db_session, 'maturity one', kind=POLICY_KIND_MATURITY)

    manager = ComplianceManager()
    maturity = manager.get_policies_with_stats(db_session, kinds=frozenset({POLICY_KIND_MATURITY}))
    all_kinds = manager.get_policies_with_stats(db_session, kinds=None)

    assert [p['name'] for p in maturity['policies']] == ['maturity one']
    assert maturity['policies'][0]['kind'] == 'maturity'
    assert {p['name'] for p in all_kinds['policies']} == {'general one', 'maturity one'}
    assert all_kinds['kind_counts'] == {'general': 1, 'maturity': 1}


def test_create_policy_is_always_general(db_session):
    from src.models.compliance import CompliancePolicyCreate

    created = ComplianceManager().create_policy(
        db_session,
        CompliancePolicyCreate(
            name='new', description='d', rule="MATCH (p:data_product) ASSERT p.name != ''",
            category='Maturity',
        ),
    )

    assert created.kind == POLICY_KIND_GENERAL


def test_the_maturity_seeder_marks_its_gate_policies_as_maturity(db_session):
    from src.repositories.maturity_repository import maturity_repo

    maturity_repo.seed_defaults(db_session)
    db_session.flush()

    gate_policies = db_session.query(CompliancePolicyDb).filter(
        CompliancePolicyDb.slug.like('maturity-%')
    ).all()
    assert gate_policies, 'the maturity seeder should create gate policies'
    assert {p.kind for p in gate_policies} == {POLICY_KIND_MATURITY}
