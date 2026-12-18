"""Actor failures log bounded diagnostic enums, never identity or exception text."""

import logging
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from databricks.sdk.errors import PermissionDenied

from src.common.knowledge_actor import ActorIdentityError, resolve_actor

ACTOR = "sensitive-primary@example.invalid"
UPN = "sensitive-upn@example.invalid"
SECONDARY = "sensitive-secondary@example.invalid"
USER_ID = "sensitive-scim-id"
GROUP = "sensitive-group"
SECRET = "sensitive-token-and-request-url"
LOGGER = "src.common.knowledge_actor"


@pytest.fixture
def directory():
    user = NS(
        id=USER_ID,
        user_name=UPN,
        active=True,
        emails=[NS(value=ACTOR), NS(value=SECONDARY)],
        groups=[NS(display=GROUP)],
    )
    client = Mock()
    client.users.list.return_value = [NS(id=USER_ID)]
    client.users.get.return_value = user
    return client, user


def records(caplog):
    return [record for record in caplog.records if record.name == LOGGER]


def assert_safe(caplog, stage):
    items = records(caplog)
    assert len(items) == 1
    record = items[0]
    message = record.getMessage()
    assert "stage=" + stage in message
    for secret in [ACTOR, UPN, SECONDARY, USER_ID, GROUP, SECRET, "userName eq", "emails.value eq"]:
        assert secret not in caplog.text
        assert secret not in repr(record.args)
    assert record.exc_info is None
    assert record.stack_info is None
    return message


@pytest.mark.parametrize("stage", ["query_username", "query_primaryemail", "get_user"])
def test_sdk_permission_denied_logs_stage_and_allowlisted_code(directory, caplog, stage):
    client, _ = directory
    error = PermissionDenied(SECRET + " " + ACTOR, error_code="PERMISSION_DENIED")
    if stage == "query_username":
        client.users.list.side_effect = error
    elif stage == "query_primaryemail":
        client.users.list.side_effect = [[NS(id=USER_ID)], error]
    else:
        client.users.get.side_effect = error
    with caplog.at_level(logging.WARNING, logger=LOGGER), pytest.raises(ActorIdentityError):
        resolve_actor(client, ACTOR)
    message = assert_safe(caplog, stage)
    assert "exception_class=PermissionDenied" in message
    assert "vendor_code=PERMISSION_DENIED" in message


def test_generator_failure_keeps_query_stage(directory, caplog):
    client, _ = directory

    def fail_during_iteration(**kwargs):
        yield NS(id=USER_ID)
        raise PermissionDenied(SECRET, error_code="PERMISSION_DENIED")

    client.users.list.side_effect = fail_during_iteration
    with caplog.at_level(logging.WARNING, logger=LOGGER), pytest.raises(ActorIdentityError):
        resolve_actor(client, ACTOR)
    assert_safe(caplog, "query_username")


@pytest.mark.parametrize("failure", ["inactive", "groups_missing", "group_display_missing"])
def test_group_failures_are_diagnostic_without_group_values(directory, caplog, failure):
    client, user = directory
    if failure == "inactive":
        user.active = False
    elif failure == "groups_missing":
        user.groups = None
    else:
        user.groups = [NS(display=None)]
    with caplog.at_level(logging.WARNING, logger=LOGGER), pytest.raises(ActorIdentityError):
        resolve_actor(client, ACTOR)
    message = assert_safe(caplog, "group_validation")
    assert "exception_class=ActorIdentityError" in message
    assert "matches=1" in message
    assert ("active_true=False" in message) == (failure == "inactive")
    assert ("groups_present=False" in message) == (failure == "groups_missing")


@pytest.mark.parametrize("failure", ["no_match", "secondary_only", "id_changed", "invalid_actor"])
def test_identity_guard_failures_are_safe(directory, caplog, failure):
    client, user = directory
    actor = ACTOR
    if failure == "no_match":
        client.users.list.return_value = []
    elif failure == "secondary_only":
        user.emails = [NS(value=SECONDARY), NS(value=ACTOR)]
    elif failure == "id_changed":
        user.id = SECRET
    else:
        actor += "\n" + SECRET
    with caplog.at_level(logging.WARNING, logger=LOGGER), pytest.raises(ActorIdentityError):
        resolve_actor(client, actor)
    assert_safe(caplog, "identity")


def test_unknown_error_code_never_logs_raw_code_or_exception_text(directory, caplog):
    client, _ = directory
    client.users.get.side_effect = PermissionDenied(
        ACTOR + SECRET, error_code=SECONDARY + "\n" + SECRET
    )
    with caplog.at_level(logging.WARNING, logger=LOGGER), pytest.raises(ActorIdentityError):
        resolve_actor(client, ACTOR)
    assert "vendor_code=UNRECOGNIZED" in assert_safe(caplog, "get_user")


def test_success_has_no_diagnostic_logging_and_preserves_identity(directory, caplog):
    client, user = directory
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        assert resolve_actor(client, ACTOR) is user
        assert resolve_actor(client, UPN) is user
    assert not records(caplog)


def test_logging_failure_cannot_change_authorization_result(directory, monkeypatch):
    client, user = directory
    user.active = False
    from src.common import knowledge_actor

    monkeypatch.setattr(knowledge_actor.logger, "warning", Mock(side_effect=RuntimeError(SECRET)))
    with pytest.raises(ActorIdentityError, match="actor_identity_unavailable"):
        resolve_actor(client, ACTOR)
