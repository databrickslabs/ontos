"""Version-family visibility ranking (PRD #442).

Two ranking tables, picked per (caller × family):

* **Elevated** — caller is admin, draft_owner of some row in the family,
  member of the owner_team, or (products only) a subscriber. Drafts and
  in-flight versions surface first so producers/subscribers preview
  upcoming changes:

      draft > review (in stage order) > active > deprecated   (Stage Categories)

* **Consumer** — caller has no elevated relationship with the family.
  Only published lifecycle stages are visible; the active version wins:

      active > deprecated   (all other categories filtered out entirely)

The ``retired`` category and unknown statuses sit below both rankings and are
only visible to admins (the manager applies that final guard). A row's
category is its stage's in its lifecycle stage group (``lifecycle_service``).

The functions in this module take plain ORM rows (or row-like objects
that expose ``status``, ``draft_owner_id``, ``owner_team_id``,
``version_family_id``, ``created_at``) so they're equally usable from
the contracts and products managers.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable, Optional, Set


# Ranks by Stage Category (the row's stage in its lifecycle stage group, #1213);
# lower rank wins (think: "preferred"). Rows whose category is absent from a
# table never rank: the consumer filter drops them before ranking starts.
_CATEGORY_RANK_ELEVATED: dict[str, int] = {
    "draft": 0,
    "review": 1,
    "active": 2,
    "deprecated": 3,
}

_CATEGORY_RANK_CONSUMER: dict[str, int] = {
    "active": 0,
    "deprecated": 1,
}

# The published Stage Categories: what every reader sees.
CONSUMER_VISIBLE_CATEGORIES: frozenset[str] = frozenset(_CATEGORY_RANK_CONSUMER)
# The stage keys of those categories in the seeded lifecycles.
CONSUMER_VISIBLE_STATUSES: frozenset[str] = frozenset({"active", "deprecated"})

# Categories visible to admins only (filtered out for everyone else).
_ADMIN_ONLY_CATEGORIES: frozenset[str] = frozenset({"retired"})


def _category(row: Any, db: Any = None) -> Optional[str]:
    """The row's Stage Category, its group loaded through ``db`` or the row's session."""
    from src.controller.lifecycle_service import lifecycle_service

    return lifecycle_service.category_of_row(row, db=db)


def is_visible_consumer(row: Any, db: Any = None) -> bool:
    """A consumer sees only published stages (active / deprecated categories)."""
    return _category(row, db) in _CATEGORY_RANK_CONSUMER


def is_admin_only_status(row: Any, db: Any = None) -> bool:
    return _category(row, db) in _ADMIN_ONLY_CATEGORIES


def caller_identities(*values: Optional[str]) -> Set[str]:
    """The caller's username and email, trimmed and lower-cased (empty ones left out).

    Shared by contracts and products: the routes stamp ``draft_owner_id`` with
    the username and the assistant tools with the email, so neither alone
    identifies a draft's owner once the two differ (a service principal, or
    local mock mode).
    """
    return {str(v).strip().lower() for v in values if v and str(v).strip()}


def owns_draft(row: Any, identities: Set[str]) -> bool:
    """Whether ``row``'s ``draft_owner_id`` is one of the caller's ``identities``.

    ``identities`` is :func:`caller_identities`.
    """
    owner = getattr(row, "draft_owner_id", None)
    return bool(owner and identities and str(owner).strip().lower() in identities)


def identity_clause(column: Any, identities: Set[str]) -> Any:
    """SQL: ``column`` holds one of the caller's ``identities`` (:func:`caller_identities`),
    trimmed and case-insensitive; false with no identity.

    Used for every column stamped with the caller's username or email: a
    ``draft_owner_id`` (:func:`draft_owner_clause`) or a product subscriber.
    """
    from sqlalchemy import false, func

    if not identities:
        return false()
    return func.lower(func.trim(column)).in_(sorted(identities))


# SQL form of :func:`owns_draft` for a ``draft_owner_id`` column (false with no identity)
draft_owner_clause = identity_clause


def is_personal_draft(row: Any, entity_type: str, db: Any = None) -> bool:
    """Whether ``row`` is a personal draft: a ``draft_owner_id`` and its group's
    first stage (``draft`` by default), as :func:`not_others_personal_draft`
    judges it. Only its owner reads it, so it is never published (e.g. to Git).

    ``entity_type`` is ``data_contract`` or ``data_product``. Fails closed: a row
    with an owner stamp whose stage can't be judged counts as a personal draft.
    """
    if not getattr(row, "draft_owner_id", None):
        return False
    from src.controller.lifecycle_service import lifecycle_service

    try:
        return bool(lifecycle_service.first_stage_of_row(row, entity_type, db=db))
    except Exception:
        import logging

        logging.getLogger(__name__).warning(
            "Could not judge the stage of %s %s; taken for a personal draft",
            entity_type, getattr(row, "id", None), exc_info=True)
        return True


def not_others_personal_draft(
    model: Any, user_email: Optional[str], db: Any = None,
    *, identities: Optional[Set[str]] = None,
) -> Any:
    """SQL filter: drop another user's personal draft, keep every other row.

    A personal draft (tier 1) is a row in its group's first stage (``draft``) with a
    ``draft_owner_id``; only its owner sees it. The owner stamp hides no row
    in any other stage: an active or deprecated version that still carries
    another user's ``draft_owner_id`` is published and visible to everyone.
    ``model`` is a mapped class with ``status`` and ``draft_owner_id``; ``db``
    loads the lifecycle stage groups first (their first stages).

    The owner is ``user_email``, or, when ``identities`` is given
    (:func:`caller_identities`), any of those (:func:`draft_owner_clause`).
    """
    from sqlalchemy import not_, or_

    from src.controller.lifecycle_service import lifecycle_service

    if identities is not None:
        owner = draft_owner_clause(model.draft_owner_id, identities)
    else:
        owner = model.draft_owner_id == user_email
    # Personal drafts are in their own group's first stage (``draft`` by default)
    entity_type = _ENTITY_TYPES_BY_TABLE.get(getattr(model, "__tablename__", ""), "data_product")
    return or_(
        model.draft_owner_id.is_(None),
        owner,
        not_(lifecycle_service.first_stage_filter(model, entity_type, db)),
    )


_ENTITY_TYPES_BY_TABLE = {
    "data_products": "data_product",
    "data_contracts": "data_contract",
    "assets": "asset",
}


def compute_rank(row: Any, *, has_elevated_access: bool, db: Any = None) -> tuple:
    """Sort key for rep-picking inside a family (lower = preferred).

    Tie-breaks by created_at DESC so newer rows win when the status rank
    is the same. ``has_elevated_access`` selects the rank table; the
    caller is expected to have already filtered out invisible rows
    (consumer rows with non-published statuses, retired rows for
    non-admins, etc.).
    """
    from src.controller.lifecycle_service import lifecycle_service

    table = _CATEGORY_RANK_ELEVATED if has_elevated_access else _CATEGORY_RANK_CONSUMER
    # Unknown statuses sit below every known one. They should normally
    # have been filtered out already; this just guarantees deterministic
    # ordering rather than a KeyError. Within a category, stage order
    # (proposed before under_review before approved).
    category_rank = table.get(_category(row, db) or "", 999)
    if has_elevated_access and lifecycle_service.is_side_draft_stage(row, db):
        # A draft-category side stage (``sandbox``) ranks below every other
        # stage, as before stage groups: the family shows its main line
        category_rank = 999
    status_rank = (category_rank, lifecycle_service.stage_order_of_row(row, db))

    created_at = getattr(row, "created_at", None)
    # Negate the epoch so DESC sort falls out of a plain ascending key.
    epoch = (
        created_at.timestamp()
        if isinstance(created_at, datetime)
        else 0.0
    )
    return (status_rank, -epoch)


def collapse_by_family(
    rows: Iterable[Any],
    *,
    elevated_family_ids: Set[str],
    is_admin: bool,
) -> list[Any]:
    """Collapse rows to one rep per ``version_family_id``.

    Steps, in order:

    1. Drop rows the caller can't see at all (retired-for-non-admins,
       non-published-statuses for non-elevated families).
    2. For each remaining family, pick the row with the best
       :func:`compute_rank`.

    Personal-draft visibility (``draft_owner_id``) is enforced at the
    query layer and is NOT re-checked here; rows passed in are already
    visibility-filtered for the personal-draft case.
    """
    # First pass: drop invisible rows.
    survivors: list[Any] = []
    for row in rows:
        fid = getattr(row, "version_family_id", None) or getattr(row, "id", None)
        if fid is None:
            # Defensive: rows without family_id collapse to themselves
            # (treated as singleton families).
            survivors.append(row)
            continue
        if not is_admin and is_admin_only_status(row):
            continue
        if fid in elevated_family_ids or is_admin:
            survivors.append(row)
        elif is_visible_consumer(row):
            survivors.append(row)
        # else: consumer-level access to a family whose row isn't
        # published — drop silently.

    # Second pass: pick rep.
    picked: dict[str, Any] = {}
    for row in survivors:
        fid = getattr(row, "version_family_id", None) or getattr(row, "id", None)
        has_elevated = is_admin or fid in elevated_family_ids
        rank = compute_rank(row, has_elevated_access=has_elevated)
        current = picked.get(fid)
        if current is None:
            picked[fid] = (rank, row)
        else:
            current_rank, _current_row = current
            if rank < current_rank:
                picked[fid] = (rank, row)
    return [row for _rank, row in picked.values()]


def family_counts(rows: Iterable[Any]) -> dict[str, int]:
    """Helper used alongside :func:`collapse_by_family` so callers can
    surface a ``versionCount`` badge on the surviving row. Counts are
    taken from the *post-visibility-filter* row set — see the route
    docstrings for why that matters.
    """
    counts: dict[str, int] = {}
    for row in rows:
        fid = getattr(row, "version_family_id", None) or getattr(row, "id", None)
        if fid is None:
            continue
        counts[fid] = counts.get(fid, 0) + 1
    return counts


__all__ = [
    "collapse_by_family",
    "compute_rank",
    "family_counts",
    "is_admin_only_status",
    "is_visible_consumer",
    "not_others_personal_draft",
]
