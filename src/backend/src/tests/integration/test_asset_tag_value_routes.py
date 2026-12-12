"""POST and PUT /api/assets refuse a tag value outside the tag's possible values with a 422.

The manager's refusal (``tag_value_not_allowed``, with its tag, value and allowed list) reaches
the client with its status and detail; it is not turned into a generic 500 (#1502).
"""
import uuid

from src.db_models.assets import AssetTypeDb
from src.db_models.tags import TagDb
from src.repositories.tags_repository import tag_namespace_repo

TOKEN = {'x-forwarded-access-token': 'user-token', 'X-Forwarded-Email': 'user@example.com'}


def _gold_only_tier(db_session):
    """default/tier-<suffix> with the single allowed value gold."""
    namespace = tag_namespace_repo.get_or_create_default_namespace(db_session, user_email='test@example.com')
    suffix = uuid.uuid4().hex[:8]
    db_session.add(TagDb(
        name=f'tier_{suffix}', namespace_id=namespace.id, status='active', possible_values=['gold'],
    ))
    db_session.commit()
    return f'default/tier_{suffix}'


def _asset_type(db_session):
    row = AssetTypeDb(name=f'Type {uuid.uuid4().hex[:8]}', category='data')
    db_session.add(row)
    db_session.commit()
    return row


def _create_payload(asset_type_id, name, tag_fqn, value):
    return {
        'name': name,
        'asset_type_id': str(asset_type_id),
        'platform': 'databricks',
        'location': f'main.sales.{name}',
        'tags': [{'tag_fqn': tag_fqn, 'assigned_value': value}],
    }


class TestCreateAssetTagValue:
    def test_a_value_outside_the_allowed_list_answers_422_with_the_coded_detail(self, client, db_session):
        tag_fqn = _gold_only_tier(db_session)
        asset_type = _asset_type(db_session)
        suffix = uuid.uuid4().hex[:8]

        response = client.post(
            '/api/assets', headers=TOKEN,
            json=_create_payload(asset_type.id, f'silver_{suffix}', tag_fqn, 'silver'),
        )

        assert response.status_code == 422, response.text
        detail = response.json()['detail']
        assert detail['code'] == 'tag_value_not_allowed'
        assert detail['params'] == {
            'tag': tag_fqn.split('/', 1)[1], 'value': 'silver', 'allowed': ['gold'],
        }

    def test_an_allowed_value_creates_the_asset(self, client, db_session):
        tag_fqn = _gold_only_tier(db_session)
        asset_type = _asset_type(db_session)
        suffix = uuid.uuid4().hex[:8]

        response = client.post(
            '/api/assets', headers=TOKEN,
            json=_create_payload(asset_type.id, f'gold_{suffix}', tag_fqn, 'gold'),
        )

        assert response.status_code in (200, 201), response.text
        assert response.json()['name'] == f'gold_{suffix}'


class TestUpdateAssetTagValue:
    def _asset_id(self, client, db_session, *, value):
        tag_fqn = _gold_only_tier(db_session)
        asset_type = _asset_type(db_session)
        suffix = uuid.uuid4().hex[:8]
        created = client.post(
            '/api/assets', headers=TOKEN,
            json={
                'name': f'asset_{suffix}', 'asset_type_id': str(asset_type.id),
                'platform': 'databricks', 'location': f'main.sales.asset_{suffix}',
            },
        )
        assert created.status_code in (200, 201), created.text
        asset_id = created.json()['id']
        tagged = client.put(
            f'/api/assets/{asset_id}', headers=TOKEN,
            json={'tags': [{'tag_fqn': tag_fqn, 'assigned_value': value}]},
        )
        return asset_id, tag_fqn, tagged

    def test_a_value_outside_the_allowed_list_answers_422_with_the_coded_detail(self, client, db_session):
        asset_id, tag_fqn, response = self._asset_id(client, db_session, value='silver')

        assert response.status_code == 422, response.text
        detail = response.json()['detail']
        assert detail['code'] == 'tag_value_not_allowed'
        assert detail['params']['value'] == 'silver'
        assert detail['params']['allowed'] == ['gold']

    def test_an_allowed_value_saves_the_asset(self, client, db_session):
        asset_id, tag_fqn, response = self._asset_id(client, db_session, value='gold')

        assert response.status_code == 200, response.text
        assert response.json()['id'] == asset_id


class TestCreateAssetTagName:
    """A tag the request would create with a name a tag can't have answers 422, not 500."""

    def test_an_uncreatable_tag_name_answers_422_and_writes_nothing(self, client, db_session):
        from src.db_models.assets import AssetDb

        asset_type = _asset_type(db_session)
        name = f'orders_{uuid.uuid4().hex[:8]}'

        response = client.post(
            '/api/assets', headers=TOKEN,
            json=_create_payload(asset_type.id, name, 'default/data owner', None),
        )

        assert response.status_code == 422, response.text
        assert 'data owner' in response.text
        assert db_session.query(AssetDb).filter(AssetDb.name == name).count() == 0

    def test_an_existing_tag_is_accepted_whatever_its_name(self, client, db_session):
        namespace = tag_namespace_repo.get_or_create_default_namespace(db_session, user_email='test@example.com')
        legacy = f'legacy owner {uuid.uuid4().hex[:6]}'
        db_session.add(TagDb(name=legacy, namespace_id=namespace.id, status='active'))
        db_session.commit()
        asset_type = _asset_type(db_session)

        response = client.post(
            '/api/assets', headers=TOKEN,
            json=_create_payload(asset_type.id, f'orders_{uuid.uuid4().hex[:8]}', f'default/{legacy}', None),
        )

        assert response.status_code in (200, 201), response.text
