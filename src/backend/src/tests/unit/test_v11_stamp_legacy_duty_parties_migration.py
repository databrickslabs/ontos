"""Upgraded installs stamp the party on inform / attribute fulfilments recorded before #1777.

v11_stamp_legacy_duty_parties stamps each with the one user assignee of the permissions that carry its duty;
an ambiguous or group-only one stays unstamped (and is logged).
"""
import importlib.util
import logging
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

BACKEND = Path(__file__).resolve().parents[3]
_MIGRATION = BACKEND / 'alembic' / 'versions' / 'v11_stamp_legacy_duty_parties.py'
ANA, BEN = 'ana@example.com', 'ben@example.com'


def _migration():
    spec = importlib.util.spec_from_file_location(_MIGRATION.stem, _MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def conn():
    engine = create_engine('sqlite://')
    with engine.begin() as connection:
        connection.execute(text(
            'CREATE TABLE access_policies (id TEXT PRIMARY KEY, uid TEXT, status TEXT, policy_type TEXT, '
            'body TEXT, inherit_from TEXT, fulfilled_duties TEXT)'))
        yield connection


def _add(conn, id_, *, body=None, policy_type='Agreement', uid=None, status='active', inherit_from=None,
         fulfilled=None):
    import json
    conn.execute(text('INSERT INTO access_policies VALUES (:id, :uid, :status, :type, :body, :inherit, :fulfilled)'),
                 {'id': id_, 'uid': uid or f'urn:{id_}', 'status': status, 'type': policy_type,
                  'body': json.dumps(body or {'permission': []}), 'inherit': json.dumps(inherit_from or []),
                  'fulfilled': None if fulfilled is None else json.dumps(fulfilled)})


def _duties(conn, id_):
    import json
    raw = conn.execute(text('SELECT fulfilled_duties FROM access_policies WHERE id = :id'), {'id': id_}).scalar()
    return None if raw is None else json.loads(raw)


def _perm(assignee, *duties, target='uc:main.sales.orders'):
    return {'target': target, 'action': 'read', 'assignee': assignee, 'duty': [{'action': d} for d in duties]}


def _legacy(action, by='admin@example.com', **extra):
    return {'action': action, 'fulfilled_by': by, 'party': '', 'terms_hash': 'h', **extra}


def _run(conn):
    _migration().backfill_legacy_duty_parties(conn)


def test_the_migration_descends_from_the_current_head():
    mig = _migration()
    assert mig.revision == 'v11_stamp_legacy_duty_parties'
    assert mig.down_revision == 'v10_release_approved_changes'


def test_a_single_user_assignee_is_stamped(conn):
    _add(conn, 'a', body={'permission': [_perm(f'user:{ANA}', 'inform')]}, fulfilled=[_legacy('inform')])
    _run(conn)
    assert _duties(conn, 'a')[0]['party'] == f'user:{ANA}'
    assert _duties(conn, 'a')[0]['fulfilled_by'] == 'admin@example.com'


def test_only_the_permission_that_carries_the_duty_names_the_party(conn):
    """Several permissions, only one carries inform: its assignee is the party, not the other permissions'."""
    _add(conn, 'a', body={'permission': [_perm(f'user:{ANA}'), _perm(f'user:{BEN}', 'inform', target='uc:main.x')]},
         fulfilled=[_legacy('inform')])
    _run(conn)
    assert _duties(conn, 'a')[0]['party'] == f'user:{BEN}'


def test_a_bare_email_or_mailto_assignee_counts_and_is_lower_cased(conn):
    _add(conn, 'a', body={'permission': [_perm('Ana@Example.com', 'attribute')]}, fulfilled=[_legacy('attribute')])
    _add(conn, 'b', body={'permission': [_perm('mailto:Ben@Example.com', 'inform')]}, fulfilled=[_legacy('inform')])
    _run(conn)
    assert _duties(conn, 'a')[0]['party'] == f'user:{ANA}'
    assert _duties(conn, 'b')[0]['party'] == f'user:{BEN}'


def test_an_ambiguous_record_stays_unstamped_and_is_logged(conn, caplog):
    _add(conn, 'a', body={'permission': [_perm(f'user:{ANA}', 'inform'), _perm(f'user:{BEN}', 'inform')]},
         fulfilled=[_legacy('inform')])
    with caplog.at_level(logging.WARNING, logger='alembic.runtime.migration'):
        _run(conn)
    assert not _duties(conn, 'a')[0].get('party')
    assert 'a' in caplog.text and 'inform' in caplog.text and ANA in caplog.text and BEN in caplog.text


def test_a_group_only_record_stays_unstamped(conn):
    """Nothing to stamp it with: the reader grandfathers it for the group permission."""
    _add(conn, 'a', body={'permission': [_perm('group:finance', 'inform')]}, fulfilled=[_legacy('inform')])
    _run(conn)
    assert not _duties(conn, 'a')[0].get('party')


def test_an_inherited_permission_from_an_active_parent_names_the_party(conn):
    _add(conn, 'set', policy_type='Set', uid='urn:set', body={'permission': [_perm(f'user:{ANA}', 'inform')]})
    _add(conn, 'a', body={'permission': []}, inherit_from=['urn:set'], fulfilled=[_legacy('inform')])
    _run(conn)
    assert _duties(conn, 'a')[0]['party'] == f'user:{ANA}'


def test_an_inactive_parent_does_not_count(conn):
    _add(conn, 'set', policy_type='Set', uid='urn:set', status='draft', body={'permission': [_perm(f'user:{ANA}', 'inform')]})
    _add(conn, 'a', body={'permission': []}, inherit_from=['urn:set'], fulfilled=[_legacy('inform')])
    _run(conn)
    assert not _duties(conn, 'a')[0].get('party')


def test_already_stamped_acknowledgements_and_other_policies_are_unchanged(conn):
    ack = _legacy('ontos:acknowledgeTerms', by=ANA)
    stamped = _legacy('inform', party=f'user:{BEN}')
    _add(conn, 'a', body={'permission': [_perm(f'user:{ANA}', 'inform', 'ontos:acknowledgeTerms')]},
         fulfilled=[ack, stamped])
    _add(conn, 'offer', policy_type='Offer', body={'permission': [_perm(f'user:{ANA}', 'inform')]},
         fulfilled=[_legacy('inform')])
    _run(conn)
    assert _duties(conn, 'a') == [ack, stamped]
    assert _duties(conn, 'offer') == [_legacy('inform')]


def test_rows_without_fulfilments_and_a_second_run_are_no_ops(conn):
    _add(conn, 'none', body={'permission': [_perm(f'user:{ANA}', 'inform')]})
    _add(conn, 'a', body={'permission': [_perm(f'user:{ANA}', 'inform')]}, fulfilled=[_legacy('inform')])
    _run(conn)
    once = _duties(conn, 'a')
    _run(conn)
    assert _duties(conn, 'a') == once
    assert _duties(conn, 'none') is None


def test_the_backfill_refuses_offline_sql_generation(monkeypatch):
    """A --sql run has no rows to read: it must fail loudly, not emit a script that skips the stamp."""
    from alembic import context as alembic_context
    migration = _migration()
    monkeypatch.setattr(alembic_context, 'is_offline_mode', lambda: True)
    with pytest.raises(RuntimeError, match='run it online'):
        migration.upgrade()
