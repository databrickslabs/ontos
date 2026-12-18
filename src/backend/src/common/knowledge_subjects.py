"""Server-only capture and verification of a plan-bound immutable SCIM subject.

A marker is not a bearer credential or a signed client claim. Only a confirmation
handler may capture one from CurrentUserDep and persist it in server-owned state.
Jobs may accept it only from that state with the independently confirmed actor
and plan hash. Never accept a marker, actor ID or hash as browser authority.
"""

import re
from itertools import islice

from src.common.knowledge_actor import ActorIdentityError, _log_failure, primary_email
from src.controller.authorization_manager import normalize_email, user_identifiers
from src.models.users import UserInfo

_FIELDS = frozenset(
    {
        "id",
        "user_name",
        "email",
        "actor",
        "plan_hash",
        "revision_id",
        "revision",
        "policy_fingerprint",
    }
)
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,255}")
_HASH = re.compile(r"[0-9a-f]{64}")


def _identity_text(value):
    return (
        isinstance(value, str)
        and bool(value.strip())
        and len(value) <= 320
        and not any(ord(c) < 32 or c in '\\"' for c in value)
    )


def _valid_hash(value):
    return isinstance(value, str) and _HASH.fullmatch(value) is not None


def _valid_id(value):
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _current_identity(user, expected_id):
    if user.id != expected_id or not _valid_id(user.id) or not _identity_text(user.user_name):
        raise ActorIdentityError("actor_identity_unavailable")
    emails = getattr(user, "emails", None)
    if not isinstance(emails, (list, tuple)) or not emails:
        raise ActorIdentityError("actor_identity_unavailable")
    email = primary_email(user)
    if not _identity_text(email):
        raise ActorIdentityError("actor_identity_unavailable")
    return email


def _current_groups(user):
    if (
        user.active is not True
        or not isinstance(user.groups, (list, tuple))
        or any(not isinstance(g.display, str) or not g.display for g in user.groups)
    ):
        raise ActorIdentityError("actor_identity_unavailable")


def capture_authenticated_subject(
    client,
    user,
    plan_hash,
    *,
    revision_id,
    revision,
    policy_fingerprint,
):
    """Capture only authenticated server UserInfo; no raw client ID is accepted.

    SCIM's exact username lookup must produce exactly one candidate, followed by
    a fresh GET of that ID. The authenticated username must match the current
    username, and the authenticated email must be its primary email or username.
    No secondary-email lookup or implicit group/credential fallback is allowed.
    """
    stage, rows_count, principal = "identity", -1, None
    try:
        if (
            not isinstance(user, UserInfo)
            or not _identity_text(user.username)
            or not _identity_text(user.email)
            or not _valid_hash(plan_hash)
            or not _valid_id(revision_id)
            or type(revision) is not int
            or revision < 1
            or not _identity_text(policy_fingerprint)
        ):
            raise ActorIdentityError("actor_subject_invalid")
        stage = "query_username"
        rows = list(
            islice(
                client.users.list(
                    filter=f'userName eq "{user.username}"',
                    attributes="id",
                    count=2,
                ),
                2,
            )
        )
        rows_count = len(rows)
        if len(rows) != 1:
            raise ActorIdentityError("actor_identity_ambiguous")
        stage = "identity"
        if not _valid_id(rows[0].id):
            raise ActorIdentityError("actor_identity_unavailable")
        stage = "get_user"
        principal = client.users.get(rows[0].id)
        stage = "identity"
        email = _current_identity(principal, rows[0].id)
        if normalize_email(principal.user_name) != normalize_email(
            user.username
        ) or normalize_email(user.email) not in user_identifiers(email, principal.user_name):
            raise ActorIdentityError("actor_subject_mismatch")
        stage = "group_validation"
        _current_groups(principal)
        return {
            "id": principal.id,
            "user_name": principal.user_name,
            "email": email,
            "actor": user.email,
            "plan_hash": plan_hash,
            "revision_id": revision_id,
            "revision": revision,
            "policy_fingerprint": policy_fingerprint,
        }
    except ActorIdentityError as exc:
        _log_failure(stage, exc, query_results=rows_count, user=principal)
        raise
    except Exception as exc:
        _log_failure(stage, exc, query_results=rows_count, user=principal)
        raise ActorIdentityError("actor_identity_unavailable") from exc


def validate_subject_binding(
    subject,
    actor,
    plan_hash,
    *,
    expected_revision_id=None,
    expected_revision=None,
    expected_policy_fingerprint=None,
):
    """Validate server marker structure and independent immutable context; no I/O.

    Execution owners must supply ALL expected revision/policy values from the
    current persisted revision, not from this marker or an HTTP payload.
    """
    if (
        not isinstance(subject, dict)
        or set(subject) != _FIELDS
        or not all(isinstance(v, str) for k, v in subject.items() if k != "revision")
        or not _valid_hash(plan_hash)
        or subject["plan_hash"] != plan_hash
        or not _identity_text(actor)
        or subject["actor"] != actor
        or not _valid_id(subject["id"])
        or not _identity_text(subject["user_name"])
        or not _identity_text(subject["email"])
        or not _valid_id(subject["revision_id"])
        or type(subject["revision"]) is not int
        or subject["revision"] < 1
        or not _identity_text(subject["policy_fingerprint"])
        or normalize_email(actor) not in user_identifiers(subject["email"], subject["user_name"])
        or (expected_revision_id is not None and subject["revision_id"] != expected_revision_id)
        or (
            expected_revision is not None
            and (type(expected_revision) is not int or subject["revision"] != expected_revision)
        )
        or (
            expected_policy_fingerprint is not None
            and subject["policy_fingerprint"] != expected_policy_fingerprint
        )
    ):
        raise ActorIdentityError("actor_subject_mismatch")
    return dict(subject)


def subject_user_info(principal):
    """Build fresh UserInfo after ID-bound verification, without another SDK read.

    No marker-supplied groups, booleans, or role assertions are used. Call only
    with the current SCIM User returned by resolve_actor's trusted-subject path.
    """
    email = _current_identity(principal, principal.id)
    _current_groups(principal)
    return UserInfo(
        email=email,
        username=principal.user_name,
        user=getattr(principal, "display_name", None),
        ip=None,
        groups=[group.display for group in principal.groups],
    )


def resolve_trusted_subject(
    client,
    actor,
    subject,
    plan_hash,
    *,
    expected_revision_id=None,
    expected_revision=None,
    expected_policy_fingerprint=None,
):
    """Revalidate frozen server metadata by immutable ID only; never search aliases."""
    stage, principal = "identity", None
    try:
        subject = validate_subject_binding(
            subject,
            actor,
            plan_hash,
            expected_revision_id=expected_revision_id,
            expected_revision=expected_revision,
            expected_policy_fingerprint=expected_policy_fingerprint,
        )
        stage = "get_user"
        principal = client.users.get(subject["id"])
        stage = "identity"
        email = _current_identity(principal, subject["id"])
        if principal.user_name != subject["user_name"] or email != subject["email"]:
            raise ActorIdentityError("actor_subject_mismatch")
        stage = "group_validation"
        _current_groups(principal)
        return principal
    except ActorIdentityError as exc:
        _log_failure(stage, exc, user=principal)
        raise
    except Exception as exc:
        _log_failure(stage, exc, user=principal)
        raise ActorIdentityError("actor_identity_unavailable") from exc
