"""POST /api/settings/git/push answers a push stopped on a conflict with 409 (#257)."""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from src.common.git import GIT_PUSH_CONFLICT, GIT_PUSH_REJECTED


def _push(client, result):
    service = MagicMock()
    service.commit_and_push.return_value = result
    with patch('src.common.git.get_git_service', return_value=service):
        return client.post('/api/settings/git/push', json={'commit_message': 'm'})


def test_the_route_answers_a_conflict_with_409_and_the_coded_detail(client):
    conflict = SimpleNamespace(
        error_message='The remote branch ...', error_code=GIT_PUSH_CONFLICT,
        error_params={'branch': 'main', 'files': 'a.yaml', 'count': 1},
    )
    response = _push(client, conflict)

    assert response.status_code == 409
    assert response.json()['detail'] == {
        'code': GIT_PUSH_CONFLICT, 'message': 'The remote branch ...',
        'params': {'branch': 'main', 'files': 'a.yaml', 'count': 1},
    }


def test_a_refused_push_is_400_with_the_coded_detail(client):
    response = _push(client, SimpleNamespace(
        error_message='The remote refused ...', error_code=GIT_PUSH_REJECTED,
        error_params={'branch': 'main'},
    ))

    assert response.status_code == 400
    assert response.json()['detail']['code'] == GIT_PUSH_REJECTED
