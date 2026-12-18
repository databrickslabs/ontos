"""Server subject capture and immutable-ID reauthorization; SDK transport only mocked."""

import logging
from copy import deepcopy
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from databricks.sdk.errors import BadRequest, NotFound, PermissionDenied

from src.common.knowledge_actor import ActorIdentityError, resolve_actor
from src.common.knowledge_subjects import (
    capture_authenticated_subject,
    subject_user_info,
    validate_subject_binding,
)
from src.models.users import UserInfo

UPN = "reviewer@directory.example"
PRIMARY = "reviewer@primary.example"
SECONDARY = "shared@secondary.example"
HASH = "a" * 64
CONTEXT = {"revision_id": "revision-id", "revision": 3, "policy_fingerprint": "b" * 64}
EXPECTED = {
    "expected_revision_id": CONTEXT["revision_id"],
    "expected_revision": 3,
    "expected_policy_fingerprint": CONTEXT["policy_fingerprint"],
}


@pytest.fixture
def case():
    principal = NS(
        id="immutable-user-id",
        user_name=UPN,
        active=True,
        display_name="Reviewer",
        emails=[NS(value=PRIMARY, primary=True), NS(value=SECONDARY, primary=False)],
        groups=[NS(display="current-reviewers")],
    )
    client = Mock()
    client.users.list.return_value = [NS(id=principal.id)]
    client.users.get.return_value = principal
    user = UserInfo(email=PRIMARY, username=UPN, user="Reviewer", groups=["not-stored"], ip=None)
    return NS(client=client, principal=principal, user=user)


def capture(case, **kwargs):
    return capture_authenticated_subject(case.client, case.user, HASH, **{**CONTEXT, **kwargs})


def bound(case, marker, **kwargs):
    return resolve_actor(
        case.client, PRIMARY, trusted_subject=marker, plan_hash=HASH, **{**EXPECTED, **kwargs}
    )


def test_capture_unique_username_and_exact_get_has_only_server_metadata(case):
    marker = capture(case)
    assert marker == {
        "id": case.principal.id,
        "user_name": UPN,
        "email": PRIMARY,
        "actor": PRIMARY,
        "plan_hash": HASH,
        **CONTEXT,
    }
    case.client.users.list.assert_called_once_with(
        filter=f'userName eq "{UPN}"', attributes="id", count=2
    )
    case.client.users.get.assert_called_once_with(case.principal.id)
    assert not {"token", "groups", "active"} & marker.keys()


def test_bound_never_calls_unsupported_email_filter_or_me(case):
    marker = capture(case)
    case.client.reset_mock()
    case.client.users.list.side_effect = BadRequest(
        "unsupported emails.value filter", error_code="BAD_REQUEST"
    )
    assert bound(case, marker) is case.principal
    case.client.users.list.assert_not_called()
    case.client.current_user.me.assert_not_called()
    case.client.users.get.assert_called_once_with(marker["id"])


def test_legacy_badrequest_still_fails_closed_no_get(case):
    case.client.users.list.side_effect = [
        [NS(id=case.principal.id)],
        BadRequest("unsupported", error_code="BAD_REQUEST"),
    ]
    with pytest.raises(ActorIdentityError):
        resolve_actor(case.client, PRIMARY)
    case.client.users.get.assert_not_called()


@pytest.mark.parametrize("rows", [[], [NS(id="first"), NS(id="second")]])
def test_capture_never_selects_first_ambiguous_or_missing_candidate(case, rows):
    case.client.users.list.return_value = rows
    with pytest.raises(ActorIdentityError):
        capture(case)
    case.client.users.get.assert_not_called()


@pytest.mark.parametrize(
    "claim", ["secondary_email", "wrong_username", "payload_dict", "missing_username"]
)
def test_capture_requires_authenticated_username_and_primary_claim(case, claim):
    if claim == "secondary_email":
        case.user.email = SECONDARY
    if claim == "wrong_username":
        case.user.username = "other@directory.example"
    if claim == "missing_username":
        case.user.username = None
    if claim == "payload_dict":
        case.user = case.user.model_dump()
    with pytest.raises(ActorIdentityError):
        capture(case)
    if claim in ("payload_dict", "missing_username"):
        case.client.users.list.assert_not_called()


def test_capture_can_bind_actor_canonical_username_with_different_primary(case):
    case.user.email = UPN
    marker = capture(case)
    assert marker["actor"] == UPN and marker["email"] == PRIMARY
    assert (
        resolve_actor(case.client, UPN, trusted_subject=marker, plan_hash=HASH, **EXPECTED)
        is case.principal
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", "different-user"),
        ("user_name", "other@directory.example"),
        ("email", SECONDARY),
        ("actor", "other@primary.example"),
        ("plan_hash", "c" * 64),
        ("revision_id", "other-revision"),
        ("revision", 4),
        ("revision", True),
        ("policy_fingerprint", "changed"),
    ],
)
def test_tampered_frozen_claims_cannot_authorize(case, field, value):
    marker = capture(case)
    marker[field] = value
    with pytest.raises(ActorIdentityError):
        bound(case, marker)


@pytest.mark.parametrize(
    "change",
    [
        "id",
        "upn",
        "primary",
        "inactive",
        "missing_groups",
        "bad_group",
        "missing_primary",
        "secondary_only",
    ],
)
def test_current_identity_revocation_and_changes_are_rechecked(case, change):
    marker = capture(case)
    if change == "id":
        case.principal.id = "replacement-user-id"
    if change == "upn":
        case.principal.user_name = "recycled@directory.example"
    if change == "primary":
        case.principal.emails[0].value = "replacement@primary.example"
    if change == "inactive":
        case.principal.active = False
    if change == "missing_groups":
        case.principal.groups = None
    if change == "bad_group":
        case.principal.groups = [NS(display=None)]
    if change == "missing_primary":
        case.principal.emails = []
    if change == "secondary_only":
        case.principal.emails = [NS(value=PRIMARY, primary=False)]
    with pytest.raises(ActorIdentityError):
        bound(case, marker)


def test_recycled_upn_or_email_never_searches_for_replacement_id(case):
    marker = capture(case)
    replacement = deepcopy(case.principal)
    replacement.id = "new-user-id"
    case.client.users.list.return_value = [NS(id=replacement.id)]

    def current_user(user_id):
        if user_id != replacement.id:
            raise NotFound("old user gone")
        return replacement

    case.client.users.get.side_effect = current_user
    # The same-name replacement is never discovered after the frozen ID disappears.
    case.client.reset_mock()
    with pytest.raises(ActorIdentityError):
        bound(case, marker)
    case.client.users.list.assert_not_called()
    case.client.users.get.assert_called_once_with(marker["id"])


@pytest.mark.parametrize("operation", ["capture", "bound"])
def test_get_403_is_fail_closed_and_safe_diagnostics_remain(case, caplog, operation):
    marker = capture(case)
    case.client.reset_mock()
    case.client.users.get.side_effect = PermissionDenied(
        PRIMARY + SECONDARY + "SECRET", error_code="PERMISSION_DENIED"
    )
    with (
        caplog.at_level(logging.WARNING, logger="src.common.knowledge_actor"),
        pytest.raises(ActorIdentityError),
    ):
        capture(case) if operation == "capture" else bound(case, marker)
    assert "stage=get_user" in caplog.text and "vendor_code=PERMISSION_DENIED" in caplog.text
    assert (
        PRIMARY not in caplog.text and SECONDARY not in caplog.text and "SECRET" not in caplog.text
    )
    if operation == "bound":
        case.client.users.list.assert_not_called()


def test_changed_groups_are_fresh_not_frozen_role_evidence(case):
    from src.controller.authorization_manager import normalize_email, role_matches

    marker = capture(case)
    case.principal.groups = [NS(display="new-reviewers")]
    user = subject_user_info(bound(case, marker))
    assert user.username == UPN and user.email == PRIMARY and user.groups == ["new-reviewers"]
    role = NS(assigned_users=[], assigned_groups=["current-reviewers"])
    assert not role_matches(role, set(user.groups), normalize_email(user.email), user.username)
    role.assigned_users = [UPN]
    assert role_matches(role, set(user.groups), normalize_email(user.email), user.username)


@pytest.mark.parametrize(
    "expected",
    [
        {"expected_revision_id": "stale"},
        {"expected_revision": 2},
        {"expected_policy_fingerprint": "stale"},
    ],
)
def test_replay_context_mismatch_refuses_before_get(case, expected):
    marker = capture(case)
    case.client.reset_mock()
    with pytest.raises(ActorIdentityError):
        bound(case, marker, **expected)
    case.client.users.get.assert_not_called()


def test_incomplete_or_extra_subject_is_never_legacy_fallback(case):
    marker = capture(case)
    for bad in [
        {},
        {**marker, "groups": ["claimed"]},
        {k: v for k, v in marker.items() if k != "revision_id"},
    ]:
        case.client.reset_mock()
        with pytest.raises(ActorIdentityError):
            bound(case, bad)
        case.client.users.get.assert_not_called()
        case.client.users.list.assert_not_called()
    assert validate_subject_binding(marker, PRIMARY, HASH, **EXPECTED) == marker
