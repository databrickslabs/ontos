"""PUT /api/assets/{id}: replace or merge ``properties``, and the optimistic concurrency check (#1629).

``properties_mode`` defaults to ``replace`` (the behaviour before #1629, so existing
clients are unchanged); ``merge`` changes only the sent keys. ``expected_updated_at``
refuses a write based on a stale read with 409.
"""
from datetime import datetime, timedelta, timezone

import pytest

from src.db_models.assets import AssetDb, AssetTypeDb
from src.models.assets import DESCRIPTION_SYNC_PROPERTY, METRIC_VIEW_PROPERTY

# An internal key (the Unity Catalog sync mark is cleared by the save itself)
INTERNAL = METRIC_VIEW_PROPERTY
SPEC = {'source': 'sales'}
READ_AT = datetime(2020, 1, 2, 3, 4, 5, 123456, tzinfo=timezone.utc)


def _type(db, name='Dataset'):
    found = db.query(AssetTypeDb).filter(AssetTypeDb.name == name).first()
    if found is None:
        found = AssetTypeDb(name=name, category='data')
        db.add(found)
        db.flush()
    return found


@pytest.fixture
def asset(db_session):
    row = AssetDb(
        name='orders', asset_type_id=_type(db_session).id,
        properties={'owner': 'sales', 'tier': 'gold', 'retention': 30,
                    INTERNAL: SPEC},
        updated_at=READ_AT,
    )
    db_session.add(row)
    db_session.flush()
    return row


def _stored(db, asset):
    db.expire_all()
    return db.get(AssetDb, asset.id).properties


def _put(client, asset, body):
    return client.put(f'/api/assets/{asset.id}', json=body)


class TestReplaceIsTheDefault:
    def test_a_partial_payload_replaces_the_stored_properties(self, client, db_session, asset):
        response = _put(client, asset, {'properties': {'tier': 'silver'}})

        assert response.status_code == 200, response.text
        assert response.json()['properties'] == {'tier': 'silver'}
        assert _stored(db_session, asset) == {'tier': 'silver', INTERNAL: SPEC}

    def test_explicit_replace_is_the_same(self, client, db_session, asset):
        response = _put(client, asset, {'properties': {'tier': 'silver'},
                                        'properties_mode': 'replace'})

        assert response.status_code == 200, response.text
        assert _stored(db_session, asset) == {'tier': 'silver', INTERNAL: SPEC}

    @pytest.mark.parametrize('sent', [{}, None])
    def test_empty_or_null_clears_the_public_properties(self, client, db_session, asset, sent):
        response = _put(client, asset, {'properties': sent})

        assert response.status_code == 200, response.text
        assert not response.json()['properties']
        assert _stored(db_session, asset) == {INTERNAL: SPEC}


class TestMerge:
    def test_a_partial_payload_changes_only_the_sent_keys(self, client, db_session, asset):
        response = _put(client, asset, {'properties': {'tier': 'silver', 'region': 'eu'},
                                        'properties_mode': 'merge'})

        assert response.status_code == 200, response.text
        assert response.json()['properties'] == {
            'owner': 'sales', 'tier': 'silver', 'retention': 30, 'region': 'eu'}
        assert _stored(db_session, asset)[INTERNAL] == SPEC

    def test_a_key_sent_as_null_is_removed(self, client, db_session, asset):
        response = _put(client, asset, {'properties': {'retention': None, 'missing': None},
                                        'properties_mode': 'merge'})

        assert response.status_code == 200, response.text
        assert response.json()['properties'] == {'owner': 'sales', 'tier': 'gold'}

    @pytest.mark.parametrize('sent', [{}, None])
    def test_empty_or_null_changes_nothing(self, client, db_session, asset, sent):
        response = _put(client, asset, {'properties': sent, 'properties_mode': 'merge'})

        assert response.status_code == 200, response.text
        assert _stored(db_session, asset) == {
            'owner': 'sales', 'tier': 'gold', 'retention': 30, INTERNAL: SPEC}

    def test_internal_keys_cannot_be_set_or_removed(self, client, db_session, asset):
        response = _put(client, asset, {
            'properties': {INTERNAL: None, DESCRIPTION_SYNC_PROPERTY: {'x': 1},
                           'tier': 'bronze'},
            'properties_mode': 'merge'})

        assert response.status_code == 200, response.text
        stored = _stored(db_session, asset)
        assert stored[INTERNAL] == SPEC
        assert DESCRIPTION_SYNC_PROPERTY not in stored
        assert stored['tier'] == 'bronze'

    def test_a_value_of_another_json_type_is_saved(self, client, db_session, asset):
        """30 and 30.0, True and 1 are equal in Python, not in JSON."""
        response = _put(client, asset, {'properties': {'retention': 30.0},
                                        'properties_mode': 'merge'})

        assert response.status_code == 200, response.text
        assert isinstance(_stored(db_session, asset)['retention'], float)

    def test_an_unknown_mode_is_refused(self, client, db_session, asset):
        response = _put(client, asset, {'properties': {'tier': 'x'}, 'properties_mode': 'patch'})

        assert response.status_code == 422
        assert _stored(db_session, asset)['tier'] == 'gold'


@pytest.mark.parametrize('mode', ['replace', 'merge'])
def test_omitted_properties_are_kept(client, db_session, asset, mode):
    response = _put(client, asset, {'name': 'orders_v2', 'properties_mode': mode})

    assert response.status_code == 200, response.text
    assert _stored(db_session, asset) == {
        'owner': 'sales', 'tier': 'gold', 'retention': 30, INTERNAL: SPEC}


class TestExpectedUpdatedAt:
    def test_the_read_timestamp_lets_the_write_through(self, client, db_session, asset):
        response = _put(client, asset, {'properties': {'tier': 'silver'},
                                        'properties_mode': 'merge',
                                        'expected_updated_at': READ_AT.isoformat()})

        assert response.status_code == 200, response.text
        assert _stored(db_session, asset)['tier'] == 'silver'

    def test_the_same_instant_in_another_offset_matches(self, client, db_session, asset):
        other_offset = READ_AT.astimezone(timezone(timedelta(hours=2))).isoformat()
        assert other_offset != READ_AT.isoformat()
        response = _put(client, asset, {'name': 'x', 'expected_updated_at': other_offset})

        assert response.status_code == 200, response.text

    def test_a_millisecond_timestamp_of_the_read_matches(self, client, db_session, asset):
        """A JavaScript Date keeps milliseconds only."""
        millis = READ_AT.replace(microsecond=123000).isoformat()
        response = _put(client, asset, {'name': 'x', 'expected_updated_at': millis})

        assert response.status_code == 200, response.text

    def test_another_millisecond_does_not_match(self, client, db_session, asset):
        other = READ_AT.replace(microsecond=124000).isoformat()
        response = _put(client, asset, {'name': 'x', 'expected_updated_at': other})

        assert response.status_code == 409, response.text

    def test_a_domain_change_moves_updated_at(self, client, db_session, asset):
        from src.db_models.data_domains import DataDomain

        domain = DataDomain(name='Sales 1629', created_by='test')
        db_session.add(domain)
        db_session.flush()
        first = _put(client, asset, {'domain_ids': [str(domain.id)],
                                     'primary_domain_id': str(domain.id)})
        assert first.status_code == 200, first.text

        assert first.json()['updated_at'] != READ_AT.isoformat().replace('+00:00', 'Z')
        stale = _put(client, asset, {'name': 'x', 'expected_updated_at': READ_AT.isoformat()})
        assert stale.status_code == 409, stale.text

    def test_a_tag_change_moves_updated_at(self, client, db_session, asset):
        """Asset tags live on the shared tag store (#1422), another table, like domains."""
        from src.repositories.tags_repository import tag_namespace_repo

        tag_namespace_repo.get_or_create_default_namespace(db_session, user_email='test@example.com')
        first = _put(client, asset, {'tags': [{'tag_fqn': 'default/sweep_1629'}]})
        assert first.status_code == 200, first.text
        assert [t['tag_name'] for t in first.json()['tags']] == ['sweep_1629']

        assert first.json()['updated_at'] != READ_AT.isoformat().replace('+00:00', 'Z')
        stale = _put(client, asset, {'name': 'x', 'expected_updated_at': READ_AT.isoformat()})
        assert stale.status_code == 409, stale.text

    def test_resending_the_same_tags_keeps_updated_at(self, client, db_session, asset):
        from src.repositories.tags_repository import tag_namespace_repo

        tag_namespace_repo.get_or_create_default_namespace(db_session, user_email='test@example.com')
        first = _put(client, asset, {'tags': [{'tag_fqn': 'default/sweep_1629_same'}]})
        assert first.status_code == 200, first.text
        read_at = first.json()['updated_at']

        again = _put(client, asset, {'tags': [{'tag_fqn': 'default/sweep_1629_same'}],
                                     'expected_updated_at': read_at})
        assert again.status_code == 200, again.text
        assert again.json()['updated_at'] == read_at

    def test_a_concurrent_update_makes_the_stale_one_fail(
            self, client, db_session, asset, monkeypatch):
        """Two clients read the asset at the same time; the second write is refused."""
        first = _put(client, asset, {'properties': {'tier': 'silver'},
                                     'properties_mode': 'merge',
                                     'expected_updated_at': READ_AT.isoformat()})
        assert first.status_code == 200, first.text
        assert first.json()['updated_at'] != READ_AT.isoformat()

        from src.repositories.assets_repository import asset_repo
        from src.controller.uc_description_sync_manager import UcDescriptionSyncManager
        writes = []
        monkeypatch.setattr(asset_repo, 'update', lambda *a, **k: writes.append('update'))
        monkeypatch.setattr(UcDescriptionSyncManager, 'keep_baseline',
                            lambda *a, **k: writes.append('baseline'))

        second = _put(client, asset, {'name': 'renamed', 'description': 'New',
                                      'properties': {'owner': 'finance'},
                                      'expected_updated_at': READ_AT.isoformat()})

        assert second.status_code == 409, second.text
        assert 'changed since it was read' in second.json()['detail']
        # Refused before anything is written (the request's rollback then drops the
        # test's outer transaction too, so the row can't be read back here)
        assert writes == []

    def test_the_new_timestamp_from_the_response_is_accepted(self, client, db_session, asset):
        first = _put(client, asset, {'properties': {'tier': 'silver'},
                                     'properties_mode': 'merge'})
        assert first.status_code == 200, first.text

        second = _put(client, asset, {'properties': {'tier': 'bronze'},
                                      'properties_mode': 'merge',
                                      'expected_updated_at': first.json()['updated_at']})

        assert second.status_code == 200, second.text
        assert _stored(db_session, asset)['tier'] == 'bronze'
