"""Test the u3 migration (assets.tags onto entity_tag_associations) through Alembic."""
import importlib.util
import json
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text

_NAME = 's4_asset_tags_shared_store'


@pytest.fixture
def migration():
    path = Path(__file__).resolve().parents[3] / 'alembic' / 'versions' / f'{_NAME}.py'
    spec = importlib.util.spec_from_file_location(_NAME, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _apply(conn, step):
    with Operations.context(MigrationContext.configure(conn)):
        step()


def _create_schema(conn):
    conn.execute(text("CREATE TABLE assets (id VARCHAR PRIMARY KEY, tags JSON)"))
    conn.execute(text(
        "CREATE TABLE tag_namespaces (id VARCHAR PRIMARY KEY, name VARCHAR UNIQUE, "
        "description VARCHAR, created_by VARCHAR)"
    ))
    conn.execute(text(
        "CREATE TABLE tags (id VARCHAR PRIMARY KEY, name VARCHAR, status VARCHAR, "
        "namespace_id VARCHAR REFERENCES tag_namespaces(id), created_by VARCHAR)"
    ))
    conn.execute(text(
        "CREATE TABLE entity_tag_associations (id VARCHAR PRIMARY KEY, tag_id VARCHAR, "
        "entity_id VARCHAR, entity_type VARCHAR, assigned_value VARCHAR, assigned_by VARCHAR, "
        "UNIQUE (tag_id, entity_id, entity_type))"
    ))


def _assigned(conn, entity_id):
    """(namespace, tag name) of every tag on an asset."""
    return {(ns, name) for ns, name in conn.execute(text(
        "SELECT ns.name, t.name FROM entity_tag_associations eta "
        "JOIN tags t ON t.id = eta.tag_id JOIN tag_namespaces ns ON ns.id = t.namespace_id "
        "WHERE eta.entity_type = 'asset' AND eta.entity_id = :id"
    ), {'id': entity_id}).all()}


def test_upgrade_moves_entries_onto_associations_and_drops_the_column(tmp_path, migration):
    assert migration.down_revision == 'ap1_team_override_role_id'
    engine = create_engine(f"sqlite:///{tmp_path / 'u3.db'}")
    with engine.begin() as conn:
        _create_schema(conn)
        conn.execute(text("INSERT INTO tag_namespaces VALUES ('ns-gov', 'governance', '', 'system')"))
        conn.execute(text("INSERT INTO tag_namespaces VALUES ('ns-default', 'default', '', 'system')"))
        conn.execute(text("INSERT INTO tags VALUES ('t-pii', 'pii', 'active', 'ns-default', 'system')"))
        conn.execute(text("INSERT INTO tags VALUES ('t-classified', 'classified', 'active', 'ns-gov', 'system')"))
        conn.execute(
            text("INSERT INTO assets VALUES ('a1', :tags), ('a2', :empty), ('a3', NULL)"),
            {'tags': json.dumps(['pii', 'governance/classified', 'nosuch/x', 'pii', '  ', 'pii/']),
             'empty': json.dumps([])},
        )

        _apply(conn, migration.upgrade)

        assert _assigned(conn, 'a1') == {
            ('default', 'pii'), ('governance', 'classified'), ('default', 'nosuch_x'),
        }
        assert _assigned(conn, 'a2') == set()
        assert _assigned(conn, 'a3') == set()
        # The existing 'pii' tag is matched, not duplicated
        assert conn.execute(text("SELECT COUNT(*) FROM tags WHERE name = 'pii'")).scalar() == 1
        assert 'tags' not in {c['name'] for c in sa.inspect(conn).get_columns('assets')}


def test_upgrade_creates_the_default_namespace_when_it_is_missing(tmp_path, migration):
    engine = create_engine(f"sqlite:///{tmp_path / 'u3b.db'}")
    with engine.begin() as conn:
        _create_schema(conn)
        conn.execute(text("INSERT INTO assets VALUES ('a1', :tags)"), {'tags': json.dumps(['lookup'])})

        _apply(conn, migration.upgrade)

        assert _assigned(conn, 'a1') == {('default', 'lookup')}


def test_downgrade_restores_the_column_from_the_associations(tmp_path, migration):
    engine = create_engine(f"sqlite:///{tmp_path / 'u3c.db'}")
    with engine.begin() as conn:
        _create_schema(conn)
        conn.execute(text("INSERT INTO assets VALUES ('a1', :tags), ('a2', NULL)"),
                     {'tags': json.dumps(['pii', 'governance/classified'])})
        _apply(conn, migration.upgrade)
        assert 'tags' not in {c['name'] for c in sa.inspect(conn).get_columns('assets')}

        _apply(conn, migration.downgrade)

        assert 'tags' in {c['name'] for c in sa.inspect(conn).get_columns('assets')}
        restored = {
            aid: json.loads(raw) if isinstance(raw, str) else raw
            for aid, raw in conn.execute(text("SELECT id, tags FROM assets")).all()
        }
        # No 'governance' namespace here: the entry is a default-namespace name, rewritten to fit
        assert sorted(restored['a1']) == ['governance_classified', 'pii']
        assert restored['a2'] == []


def test_upgrade_stores_only_names_the_tag_model_accepts(tmp_path, migration):
    # Each run of characters outside letters, digits, '_' and '-' becomes '_'; an entry
    # with nothing left is skipped. The names then round-trip through the CSV export.
    engine = create_engine(f"sqlite:///{tmp_path / 'u3c.db'}")
    with engine.begin() as conn:
        _create_schema(conn)
        conn.execute(text("INSERT INTO tag_namespaces VALUES ('ns-default', 'default', '', 'system')"))
        conn.execute(
            text("INSERT INTO assets VALUES ('a1', :tags)"),
            {'tags': json.dumps(['data owner', 'a.b/c', '/', 'pii/'])},
        )

        _apply(conn, migration.upgrade)

        assert _assigned(conn, 'a1') == {
            ('default', 'data_owner'), ('default', 'a_b_c'), ('default', 'pii'),
        }
        names = {name for (name,) in conn.execute(text("SELECT name FROM tags")).all()}
        assert all('/' not in name and ' ' not in name and '.' not in name for name in names)


def test_an_existing_namespace_in_front_of_the_slash_takes_the_tag(tmp_path, migration):
    # 'pii/email' files 'email' in the existing 'pii' namespace; no namespace is created
    engine = create_engine(f"sqlite:///{tmp_path / 'u3d.db'}")
    with engine.begin() as conn:
        _create_schema(conn)
        conn.execute(text("INSERT INTO tag_namespaces VALUES ('ns-default', 'default', '', 'system')"))
        conn.execute(text("INSERT INTO tag_namespaces VALUES ('ns-pii', 'pii', '', 'system')"))
        conn.execute(text("INSERT INTO assets VALUES ('a1', :tags)"),
                     {'tags': json.dumps(['pii/email', 'nosuch/x'])})

        _apply(conn, migration.upgrade)

        assert _assigned(conn, 'a1') == {('pii', 'email'), ('default', 'nosuch_x')}
        namespaces = {name for (name,) in conn.execute(text("SELECT name FROM tag_namespaces")).all()}
        assert namespaces == {'default', 'pii'}


def test_an_entry_with_no_valid_name_is_skipped_and_logged(tmp_path, migration, caplog):
    engine = create_engine(f"sqlite:///{tmp_path / 'u3e.db'}")
    with engine.begin() as conn:
        _create_schema(conn)
        conn.execute(text("INSERT INTO tag_namespaces VALUES ('ns-default', 'default', '', 'system')"))
        conn.execute(text("INSERT INTO assets VALUES ('a1', :tags)"), {'tags': json.dumps(['/', 'keep'])})

        with caplog.at_level('WARNING'):
            _apply(conn, migration.upgrade)

        assert _assigned(conn, 'a1') == {('default', 'keep')}
        assert "skipped entry '/'" in caplog.text


def test_an_existing_tag_with_a_non_pattern_name_is_reused(tmp_path, migration):
    engine = create_engine(f"sqlite:///{tmp_path / 's4f.db'}")
    with engine.begin() as conn:
        _create_schema(conn)
        conn.execute(text("INSERT INTO tag_namespaces VALUES ('ns-default', 'default', '', 'system')"))
        conn.execute(text("INSERT INTO tags VALUES ('t-legacy', 'data owner', 'active', 'ns-default', 'system')"))
        conn.execute(text("INSERT INTO assets VALUES ('a1', :tags)"), {'tags': json.dumps(['data owner'])})

        _apply(conn, migration.upgrade)

        assert _assigned(conn, 'a1') == {('default', 'data owner')}
        assert conn.execute(text("SELECT COUNT(*) FROM tags")).scalar() == 1


def test_the_namespace_part_is_trimmed(tmp_path, migration):
    engine = create_engine(f"sqlite:///{tmp_path / 's4h.db'}")
    with engine.begin() as conn:
        _create_schema(conn)
        conn.execute(text("INSERT INTO tag_namespaces VALUES ('ns-default', 'default', '', 'system')"))
        conn.execute(text("INSERT INTO tag_namespaces VALUES ('ns-gov', 'governance', '', 'system')"))
        conn.execute(text("INSERT INTO assets VALUES ('a1', :tags)"), {'tags': json.dumps(['governance /x'])})

        _apply(conn, migration.upgrade)

        assert _assigned(conn, 'a1') == {('governance', 'x')}


def test_tags_that_are_not_a_json_list_are_logged_and_the_rest_moves(tmp_path, migration, caplog):
    engine = create_engine(f"sqlite:///{tmp_path / 's4g.db'}")
    with engine.begin() as conn:
        _create_schema(conn)
        conn.execute(text("INSERT INTO tag_namespaces VALUES ('ns-default', 'default', '', 'system')"))
        conn.execute(text(
            "INSERT INTO assets VALUES ('a-bad', 'pii, gdpr'), ('a-dict', :d), ('a-str', :s), ('a-ok', :ok)"
        ), {'d': json.dumps({'pii': True}), 's': json.dumps('pii'), 'ok': json.dumps(['keep'])})

        with caplog.at_level('WARNING'):
            _apply(conn, migration.upgrade)

        assert _assigned(conn, 'a-bad') == set()
        assert _assigned(conn, 'a-dict') == set()
        assert _assigned(conn, 'a-str') == {('default', 'pii')}
        assert _assigned(conn, 'a-ok') == {('default', 'keep')}
        assert "a-bad has tags that aren't JSON" in caplog.text and "'pii, gdpr'" in caplog.text
        assert "a-dict has tags that aren't a list" in caplog.text


def _rows(conn, tag_id):
    return sorted(conn.execute(text(
        "SELECT entity_type, entity_id, assigned_value FROM entity_tag_associations WHERE tag_id = :t"
    ), {'t': tag_id}).all())


def test_table_view_and_metric_view_tags_of_an_asset_id_move_onto_the_asset(tmp_path, migration, caplog):
    """A workflow tag step of an asset's table, view or metric view event filed its tag
    under that type; it moves onto the asset, where the asset page reads it."""
    a_table, a_view, a_mv = (str(uuid.uuid4()) for _ in range(3))
    engine = create_engine(f"sqlite:///{tmp_path / 's4m.db'}")
    with engine.begin() as conn:
        _create_schema(conn)
        conn.execute(text("INSERT INTO tag_namespaces VALUES ('ns-default', 'default', '', 'system')"))
        conn.execute(text("INSERT INTO tags VALUES ('t-pii', 'pii', 'active', 'ns-default', 'system')"))
        conn.execute(text("INSERT INTO tags VALUES ('t-gold', 'gold', 'active', 'ns-default', 'system')"))
        conn.execute(text("INSERT INTO assets VALUES (:a, NULL), (:b, NULL), (:c, :tags)"),
                     {'a': a_table, 'b': a_view, 'c': a_mv, 'tags': json.dumps(['gold'])})
        conn.execute(text(
            "INSERT INTO entity_tag_associations VALUES "
            "('e1', 't-pii', :a, 'table', 'yes', 'wf'), "
            "('e2', 't-pii', :b_upper, 'view', NULL, 'wf'), "
            "('e3', 't-gold', :c, 'metric_view', 'mv', 'wf'), "
            # A UC name (maturity, self-service) isn't an asset id: it stays
            "('e4', 't-pii', 'main.sales.orders', 'table', NULL, 'wf'), "
            # A UUID that is no asset's id stays
            "('e5', 't-gold', :other, 'view', NULL, 'wf'), "
            # Another entity type with an asset's id stays
            "('e6', 't-gold', :a, 'data_product', NULL, 'wf')"
        ), {'a': a_table, 'b_upper': a_view.upper(), 'c': a_mv, 'other': str(uuid.uuid4())})

        with caplog.at_level('INFO'):
            _apply(conn, migration.upgrade)

        pii = _rows(conn, 't-pii')
        assert ('asset', a_table, 'yes') in pii
        assert ('asset', a_view, None) in pii  # canonical id, not the stored upper case
        assert ('table', 'main.sales.orders', None) in pii and len(pii) == 3
        gold = _rows(conn, 't-gold')
        # The metric view's 'gold' is also in assets.tags: one asset row, with the step's value
        assert [r for r in gold if r[1] == a_mv] == [('asset', a_mv, 'mv')]
        assert {r[0] for r in gold if r[1] != a_mv} == {'view', 'data_product'}
        assert 'moved 3 table/view/metric view tags onto their assets' in caplog.text


def test_legacy_alias_tags_of_an_asset_id_move_onto_the_asset(tmp_path, migration):
    """Tag steps of a legacy 'dataset' / 'Dataset' / 'Asset' context filed the tag under
    that type; the steps now write 'asset', so the stored rows move there too."""
    a, b, c = (str(uuid.uuid4()) for _ in range(3))
    engine = create_engine(f"sqlite:///{tmp_path / 's4alias.db'}")
    with engine.begin() as conn:
        _create_schema(conn)
        conn.execute(text("INSERT INTO tag_namespaces VALUES ('ns-default', 'default', '', 'system')"))
        conn.execute(text("INSERT INTO tags VALUES ('t-pii', 'pii', 'active', 'ns-default', 'system')"))
        conn.execute(text("INSERT INTO assets VALUES (:a, NULL), (:b, NULL), (:c, NULL)"),
                     {'a': a, 'b': b, 'c': c})
        conn.execute(text(
            "INSERT INTO entity_tag_associations VALUES "
            "('e1', 't-pii', :a, 'dataset', 'x', 'wf'), "
            "('e2', 't-pii', :b, 'Dataset', NULL, 'wf'), "
            "('e3', 't-pii', :c, 'Asset', NULL, 'wf'), "
            # Not an asset's id: stays
            "('e4', 't-pii', 'legacy-ds-1', 'dataset', NULL, 'wf')"
        ), {'a': a, 'b': b, 'c': c})

        _apply(conn, migration.upgrade)

        pii = _rows(conn, 't-pii')
        assert ('asset', a, 'x') in pii and ('asset', b, None) in pii and ('asset', c, None) in pii
        assert ('dataset', 'legacy-ds-1', None) in pii and len(pii) == 4


def test_a_moved_tag_the_asset_already_has_keeps_the_asset_row(tmp_path, migration):
    asset = str(uuid.uuid4())
    engine = create_engine(f"sqlite:///{tmp_path / 's4n.db'}")
    with engine.begin() as conn:
        _create_schema(conn)
        conn.execute(text("INSERT INTO tag_namespaces VALUES ('ns-default', 'default', '', 'system')"))
        conn.execute(text("INSERT INTO tags VALUES ('t-pii', 'pii', 'active', 'ns-default', 'system')"))
        conn.execute(text("INSERT INTO assets VALUES (:a, NULL)"), {'a': asset})
        conn.execute(text(
            "INSERT INTO entity_tag_associations VALUES "
            "('e1', 't-pii', :a, 'asset', 'asset-value', 'alice'), "
            "('e2', 't-pii', :a, 'table', 'table-value', 'wf'), "
            "('e3', 't-pii', :a, 'view', 'view-value', 'wf')"
        ), {'a': asset})

        _apply(conn, migration.upgrade)

        assert _rows(conn, 't-pii') == [('asset', asset, 'asset-value')]



def test_an_asset_tag_stored_under_another_case_is_not_assigned_twice(tmp_path, migration):
    """The row moves to the lower-case id the app reads (keeping its id), and the JSON
    entry is consolidated with it, not assigned a second time."""
    asset = str(uuid.uuid4())
    engine = create_engine(f"sqlite:///{tmp_path / 's4p.db'}")
    with engine.begin() as conn:
        _create_schema(conn)
        conn.execute(text("INSERT INTO tag_namespaces VALUES ('ns-default', 'default', '', 'system')"))
        conn.execute(text("INSERT INTO tags VALUES ('t-pii', 'pii', 'active', 'ns-default', 'system')"))
        conn.execute(text("INSERT INTO assets VALUES (:a, :tags)"), {'a': asset, 'tags': json.dumps(['pii'])})
        conn.execute(text(
            "INSERT INTO entity_tag_associations VALUES ('e1', 't-pii', :upper, 'asset', NULL, 'alice')"
        ), {'upper': asset.upper()})

        _apply(conn, migration.upgrade)

        assert _rows(conn, 't-pii') == [('asset', asset, None)]
        assert conn.execute(text("SELECT id FROM entity_tag_associations")).scalars().all() == ['e1']


def test_downgrade_leaves_a_column_that_is_still_there_alone(tmp_path, migration):
    """The upgrade had nothing to do (no tag tables) and kept the column: its entries stay."""
    engine = create_engine(f"sqlite:///{tmp_path / 's4q.db'}")
    with engine.begin() as conn:
        _create_schema(conn)
        conn.execute(text("INSERT INTO assets VALUES ('a1', :tags)"), {'tags': json.dumps(['kept'])})

        _apply(conn, migration.downgrade)

        (raw,) = conn.execute(text("SELECT tags FROM assets WHERE id = 'a1'")).one()
        assert json.loads(raw) == ['kept']


def test_an_asset_id_stored_without_dashes_is_read_in_its_canonical_form(tmp_path, migration):
    """SQLAlchemy's Uuid stores 32 hex digits on SQLite, while the app reads
    ``str(asset.id)``, the dashed form: the read id is the canonical UUID text, so a
    row already stored under it stays, and an entry is assigned under it."""
    asset = uuid.uuid4()
    engine = create_engine(f"sqlite:///{tmp_path / 's4hex.db'}")
    with engine.begin() as conn:
        _create_schema(conn)
        conn.execute(text("INSERT INTO tag_namespaces VALUES ('ns-default', 'default', '', 'system')"))
        conn.execute(text("INSERT INTO tags VALUES ('t-pii', 'pii', 'active', 'ns-default', 'system')"))
        conn.execute(text("INSERT INTO tags VALUES ('t-gold', 'gold', 'active', 'ns-default', 'system')"))
        conn.execute(text("INSERT INTO assets VALUES (:a, :tags)"), {'a': asset.hex, 'tags': json.dumps(['gold'])})
        conn.execute(text(
            "INSERT INTO entity_tag_associations VALUES ('e1', 't-pii', :id, 'asset', 'v', 'alice')"
        ), {'id': str(asset)})

        _apply(conn, migration.upgrade)

        assert _rows(conn, 't-pii') == [('asset', str(asset), 'v')]
        assert _rows(conn, 't-gold') == [('asset', str(asset), None)]
