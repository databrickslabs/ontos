"""``NotificationsManager.roles_read_once`` (#1341): within the block, the access and
recipient checks read the app roles once; outside it, once per check, as before."""
from types import SimpleNamespace
from unittest.mock import MagicMock

from src.controller.notifications_manager import NotificationsManager
from src.models.users import UserInfo

USER = UserInfo(email='ana@example.com', username='ana@example.com', user='ana@example.com',
                ip=None, groups=['team-x'])


def _manager(roles=None, error=None):
    settings = MagicMock()
    if error:
        settings.list_app_roles.side_effect = error
    else:
        settings.list_app_roles.return_value = roles or []
    return NotificationsManager(settings_manager=settings), settings


def _notification(recipient='ana@example.com'):
    return SimpleNamespace(recipient=recipient, recipient_role_id=None)


def test_without_the_block_each_check_reads_the_roles():
    manager, settings = _manager()
    for _ in range(3):
        manager.can_user_access_notification(MagicMock(), _notification(), USER, strict=True)

    assert settings.list_app_roles.call_count == 3


def test_within_the_block_the_roles_are_read_once():
    manager, settings = _manager()
    with manager.roles_read_once():
        assert manager.can_user_access_notification(MagicMock(), _notification(), USER, strict=True)
        manager.can_user_access_notification(MagicMock(), _notification('bob@x.com'), USER)
        manager.recipient_matcher(USER)('team-x', None)
        with manager.roles_read_once():  # nested: the outer block's roles
            manager.recipient_matcher(USER)('ana@example.com', None)

    assert settings.list_app_roles.call_count == 1
    manager.recipient_matcher(USER)
    assert settings.list_app_roles.call_count == 2  # the block's roles are gone


def test_a_failed_read_is_not_kept():
    manager, settings = _manager(error=RuntimeError('db down'))
    with manager.roles_read_once():
        # Strict checks fail closed when the roles can't be read, as without the block
        assert not manager.can_user_access_notification(
            MagicMock(), _notification(), USER, strict=True)
        manager.can_user_access_notification(MagicMock(), _notification(), USER, strict=True)

    assert settings.list_app_roles.call_count == 2


def test_two_managers_keep_their_own_roles():
    first, first_settings = _manager()
    second, second_settings = _manager()
    with first.roles_read_once():
        first.recipient_matcher(USER)
        second.recipient_matcher(USER)
        first.recipient_matcher(USER)
        second.recipient_matcher(USER)

    assert first_settings.list_app_roles.call_count == 1
    assert second_settings.list_app_roles.call_count == 1
