"""Capture a revision-bound publisher-service subject from authenticated OBO self.

The caller MUST supply the actual request-local OBO client and CurrentUserDep.
This helper cannot discover a client, accept a browser marker, or fall back to
service credentials or directory searches. The marker is server metadata, not
an OBO token, Page permission assertion, or authority for cached groups/active.
Publisher-service execution must use its separate explicit service policy.
"""

from src.common.knowledge_actor import ActorIdentityError, _log_failure
from src.common.knowledge_subjects import (
    _current_identity,
    _identity_text,
    _valid_hash,
    _valid_id,
    validate_subject_binding,
)
from src.controller.authorization_manager import normalize_email, user_identifiers
from src.models.users import UserInfo


def authenticated_service_identity(obo_client, user):
    """A request-local identity snapshot, deliberately not a confirmation receipt."""
    if (
        not isinstance(user, UserInfo)
        or not _identity_text(user.username)
        or not _identity_text(user.email)
    ):
        raise ActorIdentityError("actor_subject_invalid")
    principal = obo_client.current_user.me()
    email = _current_identity(principal, principal.id)
    if principal.active is not True:
        raise ActorIdentityError("actor_identity_unavailable")
    if normalize_email(principal.user_name) != normalize_email(user.username) or normalize_email(
        user.email
    ) not in user_identifiers(email, principal.user_name):
        raise ActorIdentityError("actor_subject_mismatch")
    return {
        "id": principal.id,
        "user_name": principal.user_name,
        "email": email,
        "actor": user.email,
    }


def capture_service_subject(
    obo_client,
    user,
    plan_hash,
    *,
    revision_id,
    revision,
    policy_fingerprint,
):
    """Use current_user.me ONLY; never require group visibility or directory grants.

    Username must match the self endpoint's current canonical userName. The
    authenticated email must match that userName or its primary email under the
    existing subject normalization rules; secondary emails never authorize.
    All revision/policy arguments come from current server-owned revision state.
    No permission or identity marker supplied by a browser is accepted.
    """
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
        identity = authenticated_service_identity(obo_client, user)
        marker = {
            **identity,
            "plan_hash": plan_hash,
            "revision_id": revision_id,
            "revision": revision,
            "policy_fingerprint": policy_fingerprint,
        }
        return validate_subject_binding(
            marker,
            user.email,
            plan_hash,
            expected_revision_id=revision_id,
            expected_revision=revision,
            expected_policy_fingerprint=policy_fingerprint,
        )
    except ActorIdentityError as exc:
        # Fixed enum diagnostics only; do not read groups, stringify identity or
        # attach a potentially sensitive underlying SDK exception to the result.
        _log_failure("identity", exc)
        raise
    except Exception as exc:
        _log_failure("identity", exc)
        raise ActorIdentityError("actor_identity_unavailable") from None
