"""Migration t3: stored before_publish workflows are switched off on upgrade (#996).

Before #996 they loaded as ``manual`` and never ran; now they would block
publications, so the upgrade leaves them inactive.
"""
import importlib.util
import json
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

PATH = (Path(__file__).resolve().parents[3] / 'alembic' / 'versions'
        / 't3_before_publish_inactive.py')


def _migration():
    spec = importlib.util.spec_from_file_location('t3_before_publish_inactive', PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _workflows(conn, rows):
    conn.execute(sa.text(
        "CREATE TABLE process_workflows (id TEXT PRIMARY KEY, trigger_config TEXT, is_active BOOLEAN)"
    ))
    for wid, trigger, active in rows:
        conn.execute(sa.text("INSERT INTO process_workflows VALUES (:i, :t, :a)"),
                     {'i': wid, 't': trigger, 'a': active})


def _active(conn):
    return {r[0]: bool(r[1]) for r in conn.execute(sa.text("SELECT id, is_active FROM process_workflows"))}


def test_upgrade_switches_off_the_active_before_publish_workflows_only():
    module = _migration()
    assert module.revision == 't3_before_publish_inactive'
    assert module.down_revision == 's5_legacy_business_term'
    assert len(module.revision) <= 32

    engine = sa.create_engine('sqlite://')
    with engine.begin() as conn:
        _workflows(conn, [
            ('gate', json.dumps({'type': 'before_publish', 'entity_types': ['data_product']}), True),
            ('gate-compact', '{"type":"before_publish"}', True),
            ('gate-off', json.dumps({'type': 'before_publish'}), False),
            ('status-gate', json.dumps({'type': 'before_status_change'}), True),
            # Mentions before_publish, but isn't one
            ('named', json.dumps({'type': 'on_publish', 'note': 'before_publish'}), True),
            ('broken', '{not json before_publish', True),
        ])
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            module.upgrade()

        assert _active(conn) == {
            'gate': False, 'gate-compact': False, 'gate-off': False,
            'status-gate': True, 'named': True, 'broken': True,
        }

        # Downgrade changes nothing
        with Operations.context(ctx):
            module.downgrade()
        assert _active(conn)['gate'] is False


def test_upgrade_runs_online_after_another_alembic_environment_has_ended():
    # Under xdist another migration test may run first on the same worker. Once its
    # EnvironmentContext exits, Alembic's context proxy is None, and is_offline_mode()
    # raises AttributeError rather than NameError.
    from alembic.config import Config
    from alembic.runtime.environment import EnvironmentContext
    from alembic.script import ScriptDirectory

    cfg = Config()
    cfg.set_main_option('script_location', str(PATH.parent.parent))
    with EnvironmentContext(cfg, ScriptDirectory.from_config(cfg)):
        pass

    engine = sa.create_engine('sqlite://')
    with engine.begin() as conn:
        _workflows(conn, [('gate', json.dumps({'type': 'before_publish'}), True)])
        with Operations.context(MigrationContext.configure(conn)):
            _migration().upgrade()

        assert _active(conn) == {'gate': False}


def test_the_offline_sql_switches_off_both_json_spacings(monkeypatch):
    # --sql mode reads no rows; its UPDATE must match what the online path matches,
    # including a compact trigger_config. Run that SQL here by patching offline mode on.
    from alembic import context

    monkeypatch.setattr(context, 'is_offline_mode', lambda: True, raising=False)
    engine = sa.create_engine('sqlite://')
    with engine.begin() as conn:
        _workflows(conn, [
            ('gate', json.dumps({'type': 'before_publish'}), True),
            ('gate-compact', '{"type":"before_publish"}', True),
            ('status-gate', json.dumps({'type': 'before_status_change'}), True),
        ])
        with Operations.context(MigrationContext.configure(conn)):
            _migration().upgrade()

        assert _active(conn) == {'gate': False, 'gate-compact': False, 'status-gate': True}
