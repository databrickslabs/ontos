"""Current, unique SCIM user identity for publication jobs; no alias registry.

Only exact userName/primary-email matches authorize a user. Directory filters
may return secondary-email candidates; those candidates must never add aliases.
"""

from itertools import islice

from src.common.logging import get_logger
from src.controller.authorization_manager import normalize_email, user_identifiers

MAX_ACTOR_CANDIDATES = 32
logger = get_logger(__name__)
_FAILURE_STAGES = frozenset(
    {
        "query_username",
        "query_primaryemail",
        "get_user",
        "identity",
        "group_validation",
    }
)
_VENDOR_CODES = frozenset(
    {
        "PERMISSION_DENIED",
        "UNAUTHENTICATED",
        "UNAUTHORIZED",
        "NOT_FOUND",
        "RESOURCE_DOES_NOT_EXIST",
        "BAD_REQUEST",
        "INVALID_PARAMETER_VALUE",
        "INVALID_STATE",
        "REQUEST_LIMIT_EXCEEDED",
        "TOO_MANY_REQUESTS",
        "INTERNAL_ERROR",
        "TEMPORARILY_UNAVAILABLE",
        "SERVICE_UNAVAILABLE",
        "DEADLINE_EXCEEDED",
        "CANCELLED",
        "UNKNOWN",
    }
)
_EXCEPTION_CLASSES = frozenset(
    {
        "ActorIdentityError",
        "PermissionDenied",
        "Unauthenticated",
        "NotFound",
        "ResourceDoesNotExist",
        "BadRequest",
        "InvalidParameterValue",
        "InvalidState",
        "TooManyRequests",
        "RequestLimitExceeded",
        "InternalError",
        "TemporarilyUnavailable",
        "DeadlineExceeded",
        "Cancelled",
        "DatabricksError",
        "Unknown",
        "OperationFailed",
        "RuntimeError",
        "ValueError",
        "TypeError",
        "AttributeError",
        "KeyError",
        "TimeoutError",
        "ConnectionError",
        "OSError",
    }
)


def _log_failure(stage, exc, *, query_results=-1, candidates=0, matches=0, user=None):
    """Best-effort failure metadata only: never stringify an exception or identity.

    All strings are fixed enums. Unknown vendor codes/classes are redacted;
    logging/property failures must not change the original authorization result.
    """
    try:
        exception_class = type(exc).__name__
        exception_class = (
            exception_class if exception_class in _EXCEPTION_CLASSES else "OtherException"
        )
        try:
            code = getattr(exc, "error_code", None)
        except Exception:
            code = None
        vendor_code = code if isinstance(code, str) and code in _VENDOR_CODES else "UNRECOGNIZED"
        active_true = getattr(user, "active", None) is True
        groups_present = getattr(user, "groups", None) is not None
        logger.warning(
            "Knowledge actor resolution failed stage=%s exception_class=%s vendor_code=%s "
            "query_results=%d candidates=%d matches=%d active_true=%s groups_present=%s",
            stage if stage in _FAILURE_STAGES else "identity",
            exception_class,
            vendor_code,
            min(query_results, MAX_ACTOR_CANDIDATES + 1),
            min(candidates, MAX_ACTOR_CANDIDATES + 1),
            min(matches, MAX_ACTOR_CANDIDATES + 1),
            active_true,
            groups_present,
        )
    except Exception:
        return


class ActorIdentityError(ValueError):
    pass


def primary_email(principal):
    emails = getattr(principal, "emails", None) or []
    if not isinstance(emails, (list, tuple)):
        raise ActorIdentityError("actor_identity_unavailable")
    primaries = [entry for entry in emails if getattr(entry, "primary", None) is True]
    if len(primaries) > 1:
        raise ActorIdentityError("actor_identity_ambiguous")
    if not primaries and any(getattr(entry, "primary", None) is not None for entry in emails):
        # Explicitly secondary or partially flagged records have no verified
        # primary. Do not promote an email merely because it appears first.
        raise ActorIdentityError("actor_identity_unavailable")
    # Existing UsersManager/f29 contract: first SCIM email is the primary when
    # the server omits flags. Never inspect the remaining values for matching.
    entry = primaries[0] if primaries else emails[0] if emails else None
    value = getattr(entry, "value", None) if entry is not None else principal.user_name
    if not isinstance(value, str) or not value.strip():
        raise ActorIdentityError("actor_identity_unavailable")
    return value


def principal_identifiers(principal):
    return user_identifiers(primary_email(principal), principal.user_name)


def resolve_actor(
    client,
    actor,
    *,
    trusted_subject=None,
    plan_hash=None,
    expected_revision_id=None,
    expected_revision=None,
    expected_policy_fingerprint=None,
):
    # A supplied marker never falls back to alias discovery, even if malformed
    # or its fresh ID read fails. Only server confirmation state is trusted.
    if trusted_subject is not None:
        from src.common.knowledge_subjects import resolve_trusted_subject

        return resolve_trusted_subject(
            client,
            actor,
            trusted_subject,
            plan_hash,
            expected_revision_id=expected_revision_id,
            expected_revision=expected_revision,
            expected_policy_fingerprint=expected_policy_fingerprint,
        )
    if (
        not isinstance(actor, str)
        or not actor.strip()
        or len(actor) > 320
        or any(ord(c) < 32 or c in '\\"' for c in actor)
    ):
        exc = ActorIdentityError("actor_identity_unavailable")
        _log_failure("identity", exc)
        raise exc
    actor = actor.strip()
    stage = "identity"
    query_results = -1
    candidates = set()
    matches = []
    user = None
    try:
        for attribute in ("userName", "emails.value"):
            stage = "query_username" if attribute == "userName" else "query_primaryemail"
            query_results = -1
            rows = list(
                islice(
                    client.users.list(
                        filter=f'{attribute} eq "{actor}"',
                        attributes="id",
                        count=100,
                    ),
                    MAX_ACTOR_CANDIDATES + 1,
                )
            )
            query_results = len(rows)
            if len(rows) > MAX_ACTOR_CANDIDATES:
                raise ActorIdentityError("actor_identity_ambiguous")
            stage = "identity"
            for row in rows:
                if not isinstance(row.id, str) or not row.id:
                    raise ActorIdentityError("actor_identity_unavailable")
                candidates.add(row.id)
        if len(candidates) > MAX_ACTOR_CANDIDATES:
            raise ActorIdentityError("actor_identity_ambiguous")
        for user_id in sorted(candidates):
            stage = "get_user"
            user = client.users.get(user_id)
            stage = "identity"
            if user.id != user_id or not isinstance(user.user_name, str) or not user.user_name:
                raise ActorIdentityError("actor_identity_unavailable")
            if normalize_email(actor) in principal_identifiers(user):
                matches.append(user)
        if len(matches) != 1:
            raise ActorIdentityError("actor_identity_ambiguous")
        user = matches[0]
        stage = "group_validation"
        if (
            user.active is not True
            or user.groups is None
            or any(not isinstance(g.display, str) or not g.display for g in user.groups)
        ):
            raise ActorIdentityError("actor_identity_unavailable")
        return user
    except ActorIdentityError as exc:
        _log_failure(
            stage,
            exc,
            query_results=query_results,
            candidates=len(candidates),
            matches=len(matches),
            user=user,
        )
        raise
    except Exception as exc:
        _log_failure(
            stage,
            exc,
            query_results=query_results,
            candidates=len(candidates),
            matches=len(matches),
            user=user,
        )
        raise ActorIdentityError("actor_identity_unavailable") from exc
