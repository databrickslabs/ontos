"""Current, unique SCIM user identity for publication jobs; no alias registry.

Only exact userName/primary-email matches authorize a user. Directory filters
may return secondary-email candidates; those candidates must never add aliases.
"""

from itertools import islice

from src.controller.authorization_manager import normalize_email, user_identifiers

MAX_ACTOR_CANDIDATES = 32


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


def resolve_actor(client, actor):
    if (
        not isinstance(actor, str)
        or not actor.strip()
        or len(actor) > 320
        or any(ord(c) < 32 or c in '\\"' for c in actor)
    ):
        raise ActorIdentityError("actor_identity_unavailable")
    actor = actor.strip()
    try:
        candidates = set()
        for attribute in ("userName", "emails.value"):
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
            if len(rows) > MAX_ACTOR_CANDIDATES:
                raise ActorIdentityError("actor_identity_ambiguous")
            for row in rows:
                if not isinstance(row.id, str) or not row.id:
                    raise ActorIdentityError("actor_identity_unavailable")
                candidates.add(row.id)
        if len(candidates) > MAX_ACTOR_CANDIDATES:
            raise ActorIdentityError("actor_identity_ambiguous")
        matches = []
        for user_id in sorted(candidates):
            user = client.users.get(user_id)
            if user.id != user_id or not isinstance(user.user_name, str) or not user.user_name:
                raise ActorIdentityError("actor_identity_unavailable")
            if normalize_email(actor) in principal_identifiers(user):
                matches.append(user)
        if len(matches) != 1:
            raise ActorIdentityError("actor_identity_ambiguous")
        user = matches[0]
        if (
            user.active is not True
            or user.groups is None
            or any(not isinstance(g.display, str) or not g.display for g in user.groups)
        ):
            raise ActorIdentityError("actor_identity_unavailable")
        return user
    except ActorIdentityError:
        raise
    except Exception as exc:
        raise ActorIdentityError("actor_identity_unavailable") from exc
