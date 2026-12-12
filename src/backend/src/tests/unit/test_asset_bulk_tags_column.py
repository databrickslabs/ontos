"""A bulk import whose file has no tags column leaves the assets' tags alone (#1502 review).

A missing cell reads as "no tags", and an update with no tags replaces the stored ones, so
the import would otherwise remove every tag and value on the assets it updates.
"""
import uuid

import pytest

from src.controller.asset_bulk_manager import AssetBulkManager
from src.controller.assets_manager import AssetsManager
from src.db_models.assets import AssetTypeDb
from src.db_models.tags import TagDb, TagNamespaceDb
from src.models.assets import AssetCreate


@pytest.fixture
def asset_type(db_session):
    row = AssetTypeDb(name=f'Type {uuid.uuid4().hex[:8]}', category='data')
    db_session.add(row)
    db_session.flush()
    return row


@pytest.fixture
def default_namespace(db_session):
    row = TagNamespaceDb(name='default', description='Default system namespace')
    db_session.add(row)
    db_session.flush()
    return row


def test_import_without_a_tags_column_keeps_the_tags(db_session, asset_type, default_namespace):
    pii = TagDb(name='pii', namespace_id=default_namespace.id, status='active')
    db_session.add(pii)
    db_session.flush()
    read = AssetsManager().create_asset(
        db_session,
        asset_in=AssetCreate(name='kept', asset_type_id=asset_type.id, tags=[{'tag_fqn': 'pii'}]),
        current_user_id='alice@example.com',
    )
    csv_bytes = (
        "id,name,asset_type,status,description\n"
        f"{read.id},kept,{asset_type.name},draft,renamed description\n"
    ).encode('utf-8')

    result = AssetBulkManager().execute_import(
        db_session, file_bytes=csv_bytes, filename='assets.csv', current_user_id='alice@example.com',
    )

    assert result.errors == 0, result.error_messages
    db_session.flush()
    after = AssetsManager().get_asset(db_session, read.id)
    assert [(t.tag_name, t.namespace_name) for t in after.tags] == [('pii', 'default')]
    assert after.description == 'renamed description'


def test_reimport_keeps_a_value_the_asset_already_stores_when_the_tag_now_restricts_it(
    db_session, asset_type, default_namespace,
):
    # Stored before the tag was restricted: the re-import of the same value is not refused (#1421)
    pii = TagDb(name='pii', namespace_id=default_namespace.id, status='active')
    db_session.add(pii)
    db_session.flush()
    read = AssetsManager().create_asset(
        db_session,
        asset_in=AssetCreate(name='stored', asset_type_id=asset_type.id,
                             tags=[{'tag_fqn': 'pii', 'assigned_value': 'silver'}]),
        current_user_id='alice@example.com',
    )
    pii.possible_values = ['gold']
    db_session.flush()
    csv_bytes = (
        "id,name,asset_type,status,tags\n"
        f"{read.id},stored,{asset_type.name},draft,pii=silver\n"
    ).encode('utf-8')

    result = AssetBulkManager().execute_import(
        db_session, file_bytes=csv_bytes, filename='assets.csv', current_user_id='alice@example.com',
    )

    assert result.errors == 0, result.error_messages
    db_session.flush()
    after = AssetsManager().get_asset(db_session, read.id)
    assert [(t.tag_name, t.assigned_value) for t in after.tags] == [('pii', 'silver')]


class TestTagCellEscaping:
    """A value with ';' or a backslash survives an export and import round trip."""

    def _tag(self, name, value, namespace='default'):
        from types import SimpleNamespace

        return SimpleNamespace(
            tag_name=name, namespace_name=namespace, fully_qualified_name=f'{namespace}/{name}',
            assigned_value=value,
        )

    def test_round_trip_keeps_semicolons_and_backslashes(self):
        from src.controller.asset_bulk_manager import _format_tags, _parse_tags

        cell = _format_tags([self._tag('note', r'a;b\c'), self._tag('owner', None, namespace='gov')])
        parsed = [(t.tag_fqn, t.assigned_value) for t in _parse_tags(cell)]

        assert parsed == [('note', r'a;b\c'), ('gov/owner', None)]

    def test_an_older_cell_with_a_plain_backslash_reads_the_same(self):
        from src.controller.asset_bulk_manager import _parse_tags

        parsed = [(t.tag_fqn, t.assigned_value) for t in _parse_tags(r'pii;path=C:\dir;k=v')]

        assert parsed == [('pii', None), ('path', r'C:\dir'), ('k', 'v')]

    def test_round_trip_keeps_a_legacy_name_with_separators(self):
        from src.controller.asset_bulk_manager import _format_tags, _parse_tags

        cell = _format_tags([self._tag('a;b=c', 'v=1'), self._tag('plain', None)])
        parsed = [(t.tag_fqn, t.assigned_value) for t in _parse_tags(cell)]

        assert parsed == [('a;b=c', 'v=1'), ('plain', None)]

    def test_round_trip_keeps_a_default_tag_whose_name_has_a_slash(self):
        """By its bare name, ``a/b`` would read back as tag ``b`` of a namespace ``a``."""
        from src.controller.asset_bulk_manager import _format_tags, _parse_tags
        from src.models.tags import TAG_NAMESPACE_SEPARATOR

        cell = _format_tags([self._tag('team/finance', 'x'), self._tag('pii', None)])
        parsed = [(t.tag_fqn, t.assigned_value) for t in _parse_tags(cell)]

        assert parsed == [('default/team/finance', 'x'), ('pii', None)]
        # Lookups split at the first separator: the default namespace, the whole name
        assert parsed[0][0].split(TAG_NAMESPACE_SEPARATOR, 1) == ['default', 'team/finance']
