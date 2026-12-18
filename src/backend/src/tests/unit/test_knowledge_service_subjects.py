"""Publisher-service self capture; SDK transport mocked, no identity fallback."""

import logging
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from databricks.sdk.errors import PermissionDenied
from databricks.sdk.service.iam import ComplexValue, User

from src.common.knowledge_actor import ActorIdentityError
from src.common.knowledge_service_subjects import capture_service_subject
from src.common.knowledge_subjects import validate_subject_binding
from src.models.users import UserInfo

UPN = "publisher@directory.example"
PRIMARY = "publisher@primary.example"
SECONDARY = "shared@secondary.example"
PLAN_HASH = "a" * 64
CONTEXT = {"revision_id": "server-revision-id", "revision": 3, "policy_fingerprint": "b" * 64}


@pytest.fixture
def case():
    principal = User(
        id="immutable-self-id",
        user_name=UPN,
        active=True,
        emails=[
            ComplexValue(value=PRIMARY, primary=True),
            ComplexValue(value=SECONDARY, primary=False),
        ],
    )
    client = Mock()
    client.current_user.me.return_value = principal
    client.users.list.side_effect = AssertionError("Directory list must never be used")
    client.users.get.side_effect = AssertionError("Directory get must never be used")
    user = UserInfo(
        username=UPN,
        email=PRIMARY,
        user="Publisher",
        ip=None,
        groups=["browser-group-not-authority"],
    )
    return SimpleNamespace(client=client, principal=principal, user=user)


def capture(case, **changes):
    context = {**CONTEXT, **changes}
    plan_hash = context.pop("plan_hash", PLAN_HASH)
    return capture_service_subject(case.client, case.user, plan_hash, **context)


def assert_no_directory(case):
    case.client.users.list.assert_not_called()
    case.client.users.get.assert_not_called()


def test_authenticated_self_returns_exact_existing_eight_field_marker(case):
    marker = capture(case)
    assert marker == {
        "id": "immutable-self-id",
        "user_name": UPN,
        "email": PRIMARY,
        "actor": PRIMARY,
        "plan_hash": PLAN_HASH,
        **CONTEXT,
    }
    assert len(marker) == 8
    assert not {"groups", "active", "token", "permissions"} & marker.keys()
    case.client.current_user.me.assert_called_once_with()
    assert_no_directory(case)
    assert (
        validate_subject_binding(
            marker,
            PRIMARY,
            PLAN_HASH,
            expected_revision_id=CONTEXT["revision_id"],
            expected_revision=CONTEXT["revision"],
            expected_policy_fingerprint=CONTEXT["policy_fingerprint"],
        )
        == marker
    )


def test_distinct_upn_and_primary_can_bind_authenticated_actor_upn(case):
    case.user.email = UPN
    marker = capture(case)
    assert marker["actor"] == UPN and marker["email"] == PRIMARY
    assert_no_directory(case)


def test_existing_canonical_normalization_does_not_add_aliases(case):
    case.user.username = UPN.upper()
    case.user.email = PRIMARY.upper()
    marker = capture(case)
    assert marker["user_name"] == UPN and marker["email"] == PRIMARY
    assert marker["actor"] == PRIMARY.upper()
    assert_no_directory(case)


@pytest.mark.parametrize("change", ["secondary", "wrong_upn", "primary_in_username", "wrong_email"])
def test_self_identity_mismatch_never_uses_secondary_or_directory_fallback(case, change):
    if change == "secondary":
        case.user.email = SECONDARY
    if change == "wrong_upn":
        case.user.username = "someone@directory.example"
    if change == "primary_in_username":
        case.user.username = PRIMARY
    if change == "wrong_email":
        case.user.email = "someone@primary.example"
    with pytest.raises(ActorIdentityError, match="actor_subject_mismatch"):
        capture(case)
    assert_no_directory(case)


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", None),
        ("id", ""),
        ("id", 123),
        ("id", "unsafe/id"),
        ("user_name", None),
        ("user_name", ""),
        ("user_name", 'bad"identifier'),
        ("active", False),
        ("active", None),
        ("active", "true"),
        ("active", 1),
        ("emails", None),
        ("emails", []),
        ("emails", [ComplexValue(value=PRIMARY, primary=False)]),
        (
            "emails",
            [
                ComplexValue(value=PRIMARY, primary=True),
                ComplexValue(value=SECONDARY, primary=True),
            ],
        ),
    ],
)
def test_unverified_self_identity_is_refused_without_fallback(case, field, value):
    setattr(case.principal, field, value)
    with pytest.raises(ActorIdentityError):
        capture(case)
    assert_no_directory(case)


def test_missing_id_attribute_is_sanitized(case):
    case.client.current_user.me.return_value = SimpleNamespace(user_name=UPN, active=True)
    with pytest.raises(ActorIdentityError, match="actor_identity_unavailable"):
        capture(case)
    assert_no_directory(case)


def test_never_reads_or_requires_self_groups(case):
    class SelfWithoutGroupAccess:
        id = "immutable-self-id"
        user_name = UPN
        active = True
        emails = [ComplexValue(value=PRIMARY, primary=True)]

        @property
        def groups(self):
            raise AssertionError("Service mode must not read group visibility")

    case.client.current_user.me.return_value = SelfWithoutGroupAccess()
    assert capture(case)["id"] == "immutable-self-id"
    assert_no_directory(case)


def test_unflagged_first_email_uses_existing_subject_contract_only(case):
    case.principal.emails = [ComplexValue(value=PRIMARY), ComplexValue(value=SECONDARY)]
    assert capture(case)["email"] == PRIMARY
    case.user.email = SECONDARY
    with pytest.raises(ActorIdentityError):
        capture(case)
    assert_no_directory(case)


@pytest.mark.parametrize(
    "changes",
    [
        {"plan_hash": None},
        {"plan_hash": "x" * 64},
        {"plan_hash": "A" * 64},
        {"plan_hash": "a" * 63},
        {"revision_id": None},
        {"revision_id": ""},
        {"revision_id": "browser/revision"},
        {"revision": 0},
        {"revision": -1},
        {"revision": True},
        {"revision": "3"},
        {"policy_fingerprint": ""},
        {"policy_fingerprint": None},
        {"policy_fingerprint": 'unsafe"policy'},
    ],
)
def test_invalid_server_revision_binding_refused_before_any_sdk_call(case, changes):
    with pytest.raises(ActorIdentityError, match="actor_subject_invalid"):
        capture(case, **changes)
    case.client.current_user.me.assert_not_called()
    assert_no_directory(case)


@pytest.mark.parametrize("payload", ["userinfo_dict", "eight_field_marker", "missing_username"])
def test_browser_payload_cannot_supply_a_marker_or_identity(case, payload):
    if payload == "userinfo_dict":
        case.user = case.user.model_dump()
    if payload == "eight_field_marker":
        case.user = {
            "id": "browser-id",
            "user_name": UPN,
            "email": PRIMARY,
            "actor": PRIMARY,
            "plan_hash": PLAN_HASH,
            **CONTEXT,
        }
    if payload == "missing_username":
        case.user.username = None
    with pytest.raises(ActorIdentityError, match="actor_subject_invalid"):
        capture(case)
    case.client.current_user.me.assert_not_called()
    assert_no_directory(case)


def test_get_self_403_is_sanitized_without_token_identity_or_error_text(case, caplog):
    raw = "secret-token-and-body-and-personal-data"
    case.client.current_user.me.side_effect = PermissionDenied(raw, error_code="PERMISSION_DENIED")
    with caplog.at_level(logging.WARNING), pytest.raises(ActorIdentityError) as caught:
        capture(case)
    assert str(caught.value) == "actor_identity_unavailable"
    assert caught.value.__cause__ is None and caught.value.__suppress_context__ is True
    assert raw not in caplog.text
    assert PRIMARY not in caplog.text and UPN not in caplog.text
    assert "PERMISSION_DENIED" in caplog.text
    case.client.current_user.me.assert_called_once_with()
    assert_no_directory(case)


def test_missing_obo_client_is_not_replaced_by_service_credentials(case):
    with pytest.raises(ActorIdentityError, match="actor_identity_unavailable"):
        capture_service_subject(None, case.user, PLAN_HASH, **CONTEXT)
    case.client.current_user.me.assert_not_called()
    assert_no_directory(case)


def test_browser_marker_returned_as_self_cannot_be_promoted_to_authenticated_identity(case):
    case.client.current_user.me.return_value = {
        "id": "browser-id",
        "user_name": UPN,
        "email": PRIMARY,
        "actor": PRIMARY,
        "plan_hash": PLAN_HASH,
        **CONTEXT,
    }
    with pytest.raises(ActorIdentityError, match="actor_identity_unavailable"):
        capture(case)
    case.client.current_user.me.assert_called_once_with()
    assert_no_directory(case)
