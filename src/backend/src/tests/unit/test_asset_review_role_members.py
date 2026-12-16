"""A role's members for the asset review step (``CreateAssetReviewStepHandler``).

``AppRoleDb.assigned_groups`` and ``assigned_users`` are JSON text columns. The
lookup iterated ``assigned_groups`` as stored, one character at a time, so it
searched the directory for groups named ``[``, ``"``, ``d``, … and a role never
yielded a member. The old tests' fake directory ignored the group filter and so
didn't notice. This fake applies the filter, as the workspace does.
"""
import json
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.common.workflow_executor import CreateAssetReviewStepHandler, StepContext
from src.db_models.settings import AppRoleDb

REQUESTER = "rita.requester@example.com"


def _directory(groups):
    """A workspace client: ``groups.list(filter='displayName eq "<name>"')`` finds only
    that group; ``users.get`` resolves its members' ids."""
    users, listed = {}, {}
    for name, emails in groups.items():
        members = []
        for email in emails:
            users[f"u-{email}"] = email
            members.append(SimpleNamespace(value=f"u-{email}"))
        listed[name] = SimpleNamespace(display_name=name, members=members)
    calls = []

    def list_groups(filter=""):
        calls.append(filter)
        name = filter.split('"')[1] if '"' in filter else None
        return [listed[name]] if name in listed else []

    client = SimpleNamespace(
        groups=SimpleNamespace(list=list_groups),
        users=SimpleNamespace(get=lambda uid: SimpleNamespace(user_name=users[uid])),
    )
    return client, calls


@pytest.fixture
def steward_role(db_session):
    """A role as the app stores it: the groups and users as JSON text."""
    role = AppRoleDb(
        id=str(uuid.uuid4()), name=f"Stewards {uuid.uuid4().hex[:6]}",
        assigned_groups=json.dumps(["data-stewards"]), assigned_users="[]",
    )
    db_session.add(role)
    db_session.flush()
    return role


def _member(db_session, role, groups, exclude=None):
    client, calls = _directory(groups)
    with patch("src.common.workspace_client.get_workspace_client", return_value=client):
        found = CreateAssetReviewStepHandler(db_session, {})._resolve_reviewer_from_role(role.name, exclude=exclude)
    return found, calls


def test_a_group_member_of_the_role_is_found(db_session, steward_role):
    found, calls = _member(db_session, steward_role, {"data-stewards": ["sam.steward@example.com"]})

    assert found == "sam.steward@example.com"
    assert calls == ['displayName eq "data-stewards"']  # one lookup, by the group's name


def test_the_requester_is_left_out(db_session, steward_role):
    found, _ = _member(
        db_session, steward_role, {"data-stewards": [REQUESTER, "sam.steward@example.com"]}, exclude=REQUESTER,
    )

    assert found == "sam.steward@example.com"


def test_a_user_assigned_to_the_role_directly_is_a_member(db_session, steward_role):
    steward_role.assigned_users = json.dumps([REQUESTER, "ursula.direct@example.com"])
    db_session.flush()

    found, calls = _member(db_session, steward_role, {}, exclude=REQUESTER)

    assert found == "ursula.direct@example.com"
    assert calls == []  # no directory read needed


def test_a_role_with_nobody_else_yields_nobody(db_session, steward_role):
    found, _ = _member(db_session, steward_role, {"data-stewards": [REQUESTER]}, exclude=REQUESTER)

    assert found is None


def test_the_review_step_assigns_a_member_of_the_steward_role(db_session, steward_role):
    """End to end through the step's reviewer resolution: the role's member, not the requester."""
    context = StepContext(
        entity={}, entity_type="data_product", entity_id=str(uuid.uuid4()), entity_name=None,
        user_email=REQUESTER, trigger_context=None, execution_id="", workflow_id="",
        workflow_name="", step_results={},
    )
    client, _ = _directory({"data-stewards": [REQUESTER, "sam.steward@example.com"]})
    with patch("src.common.workspace_client.get_workspace_client", return_value=client):
        reviewer = CreateAssetReviewStepHandler(db_session, {})._resolve_reviewer(
            steward_role.name, context, REQUESTER,
        )

    assert reviewer == "sam.steward@example.com"


def test_the_fake_directory_applies_the_group_filter():
    """Guard for the fake itself: an unknown group name finds nothing."""
    client, _ = _directory({"data-stewards": ["sam.steward@example.com"]})

    assert client.groups.list(filter='displayName eq "["') == []
    assert len(client.groups.list(filter='displayName eq "data-stewards"')) == 1


@pytest.mark.parametrize("stored, expected", [
    ('"data-stewards"', "sam.steward@example.com"),  # one name as a JSON string, not its characters
    ("not json", None),
    ("42", None),
])
def test_odd_stored_values_are_read_safely(db_session, steward_role, stored, expected):
    steward_role.assigned_groups = stored
    db_session.flush()

    found, calls = _member(db_session, steward_role, {"data-stewards": ["sam.steward@example.com"]})

    assert found == expected
    assert all(len(c.split('"')[1]) > 1 for c in calls)  # never a one-character group name


def test_the_requester_is_left_out_whatever_the_spacing(db_session, steward_role):
    steward_role.assigned_users = json.dumps([f"  {REQUESTER.upper()} ", "ursula.direct@example.com"])
    db_session.flush()

    found, _ = _member(db_session, steward_role, {}, exclude=f" {REQUESTER} ")

    assert found == "ursula.direct@example.com"


def test_no_direct_users_is_not_a_warning(db_session, steward_role, caplog):
    import logging

    steward_role.assigned_users = None
    with caplog.at_level(logging.WARNING):
        found, _ = _member(db_session, steward_role, {"data-stewards": ["sam.steward@example.com"]})

    assert found == "sam.steward@example.com"
    assert not [r for r in caplog.records if "assigned_users" in r.getMessage()]
