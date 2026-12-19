"""Access Policies manager (W3C ODRL 2.2).

Owns the governed lifecycle of the Access Policy entity kinds — policies
(``odrl:Set``/``Offer``/``Agreement``), Audiences (``odrl:PartyCollection``),
Asset Collections (``odrl:AssetCollection``) and Targets (where compiled policies
ship, see ``src.common.policy_targets``) — and the policy-level operations:
validation, JSON-LD import/export and access evaluation ("can P do A on T?").

Design notes:
* Stateless singleton; the DB session is passed per call (mirrors other managers).
* ODRL semantics live in the pure ``src.common.odrl`` module; this manager only
  resolves stored entities into the plain dicts it consumes.
* Lifecycle parity with Data Products: status workflow, semantic version
  families (``version_family_id`` + ``parent_id``), owner team / project /
  personal draft, multi-domain, tags, and the Comments timeline.
* References inside policy bodies use the family-level IRI (``uid``), so a
  policy keeps pointing at "the Analysts audience" across audience versions;
  evaluation resolves each IRI to the family's active version.
"""
import copy
import re
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Tuple, Type

from sqlalchemy import func
from sqlalchemy.orm import Session

from src.common import odrl
from src.common import policy_targets as targets_mod
from src.common.logging import get_logger
from src.common.version_visibility import collapse_by_family, family_counts
from src.db_models.access_policies import (
    ENTITY_TYPE_ASSET_COLLECTION,
    ENTITY_TYPE_AUDIENCE,
    ENTITY_TYPE_POLICY,
    ENTITY_TYPE_TARGET,
    AccessAssetCollectionDb,
    AccessAudienceDb,
    AccessGrantLedgerDb,
    AccessPolicyDb,
    AccessTargetDb,
)
from src.repositories.access_policies_repository import access_policy_index_repo, repo_for
from src.repositories.entity_domain_association_repository import entity_domain_repo

logger = get_logger(__name__)

KIND_POLICY = "policy"
KIND_AUDIENCE = "audience"
KIND_ASSET_COLLECTION = "asset_collection"
KIND_TARGET = "target"

STATUS_DRAFT = "draft"
STATUS_UNDER_REVIEW = "under_review"
STATUS_APPROVED = "approved"
STATUS_ACTIVE = "active"
STATUS_NEEDS_REVIEW = "needs_review"
STATUS_DEPRECATED = "deprecated"
STATUS_RETIRED = "retired"
# Which version of a parent family a child inherits from, first match wins. What-if tries drafts out, so it
# prefers them; a live check uses only what is live (retired is never inherited).
INHERIT_ORDER_LIVE = (STATUS_ACTIVE, STATUS_NEEDS_REVIEW, STATUS_DEPRECATED)
INHERIT_ORDER_WHAT_IF = (STATUS_DRAFT, STATUS_UNDER_REVIEW, STATUS_APPROVED) + INHERIT_ORDER_LIVE

# Allowed lifecycle transitions (same for every kind).
TRANSITIONS: Dict[str, Tuple[str, ...]] = {
    STATUS_DRAFT: (STATUS_UNDER_REVIEW,),
    STATUS_UNDER_REVIEW: (STATUS_APPROVED, STATUS_DRAFT),
    STATUS_APPROVED: (STATUS_ACTIVE, STATUS_DRAFT),
    STATUS_ACTIVE: (STATUS_NEEDS_REVIEW, STATUS_DEPRECATED),
    STATUS_NEEDS_REVIEW: (STATUS_ACTIVE, STATUS_UNDER_REVIEW, STATUS_DEPRECATED),
    STATUS_DEPRECATED: (STATUS_ACTIVE, STATUS_RETIRED),
    STATUS_RETIRED: (),
}
# Content (rules / membership) is only editable in draft: what gets reviewed is what gets
# activated. Under review → send back to draft to change it; approved and later → new version.
EDITABLE_STATUSES = (STATUS_DRAFT,)
DELETABLE_STATUSES = (STATUS_DRAFT, STATUS_RETIRED)
# A policy that is live: its prohibitions apply. Only ``active`` ones also grant (see ``_own_doc``).
LIVE_POLICY_STATUSES = (STATUS_ACTIVE, STATUS_NEEDS_REVIEW)


@dataclass(frozen=True)
class KindSpec:
    kind: str
    model: Type
    entity_type: str
    label: str


KINDS: Dict[str, KindSpec] = {
    KIND_POLICY: KindSpec(KIND_POLICY, AccessPolicyDb, ENTITY_TYPE_POLICY, "Access Policy"),
    KIND_AUDIENCE: KindSpec(KIND_AUDIENCE, AccessAudienceDb, ENTITY_TYPE_AUDIENCE, "Audience"),
    KIND_ASSET_COLLECTION: KindSpec(KIND_ASSET_COLLECTION, AccessAssetCollectionDb, ENTITY_TYPE_ASSET_COLLECTION, "Asset Collection"),
    KIND_TARGET: KindSpec(KIND_TARGET, AccessTargetDb, ENTITY_TYPE_TARGET, "Target"),
}
# Kinds that are collections referenced from policy bodies (not targets).
COLLECTION_KINDS = (KIND_AUDIENCE, KIND_ASSET_COLLECTION)

_LIFECYCLE_COPY = ("name", "description", "owner_team_id", "project_id", "uid")
_KIND_COPY = {
    # fulfilled_duties carry over: a new version that dropped them would gate permissions again (#1195 review).
    KIND_POLICY: ("policy_type", "conflict", "inherit_from", "body", "access_grant_id",
                  "subject_entity_type", "subject_entity_id", "fulfilled_duties"),
    KIND_AUDIENCE: ("members", "refinement"),
    KIND_ASSET_COLLECTION: ("members", "refinement"),
    KIND_TARGET: ("key", "system", "connection", "scope", "delivery_modes", "reconcile_schedule", "drift_policy"),
}
TARGET_FIELDS = _KIND_COPY[KIND_TARGET]
_TARGET_KEY_RE = re.compile(r"^[a-z][a-z0-9_-]{1,39}$")


class AccessPolicyError(ValueError):
    """Author-visible validation / lifecycle error (routes map it to 400/409)."""

    def __init__(self, message: str, status_code: int = 400, details: Optional[Any] = None, *,
                 code: str = "access_policy_error", params: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.status_code = status_code
        self.details = details
        # Stable code + params for clients to translate; ``message`` stays the English fallback.
        self.code = code
        self.params = dict(params or {})


def is_author(user: Optional[str], authors: Any) -> bool:
    """Is ``user`` one of ``authors`` (who authored or submitted the work)? Case- and space-insensitive."""
    me = (user or "").strip().lower()
    return bool(me) and me in {(a or "").strip().lower() for a in authors} - {""}


def separation_of_duties(user: Optional[str], authors: Any, *, may_waive: bool, message: str, code: str,
                         no_user_message: Optional[str] = None) -> bool:
    """The one separation-of-duties rule (#1776) for policy versions and releases: an author or submitter
    (``authors``) can't approve or activate their own work. ``may_waive`` (a workspace admin, or an Ontos Admin
    held directly, never through a team or applied-role override: the routes' ``_is_sod_waiver``) lets them
    anyway. Returns True when the rule was waived, so the caller puts the waiver on the record. With
    ``no_user_message``, a call without a signed-in user is refused too."""
    if not (user or "").strip():
        if no_user_message:
            raise AccessPolicyError(no_user_message, 403, code=code)
        return False
    if not is_author(user, authors):
        return False
    if not may_waive:
        raise AccessPolicyError(message, 403, code=code)
    return True


# ----------------------------------------------------------- principal attributes

class PrincipalAttributeSource:
    """Supplies party attributes (keyed by ODRL leftOperand) for dynamic Audiences."""

    name = "base"

    def attributes(self, db: Session, principal: str) -> Dict[str, List[str]]:  # pragma: no cover - interface
        raise NotImplementedError

    def principals(self, db: Session) -> List[str]:
        """Principals this source knows (compile-time expansion of attribute-refined Audiences)."""
        return []

    def all_attributes(self, db: Session) -> Dict[str, Dict[str, List[str]]]:
        """Attributes of every known principal; override with a single query to avoid N+1."""
        return {p: self.attributes(db, p) for p in self.principals(db)}


class BusinessRoleAttributeSource(PrincipalAttributeSource):
    """v1 source: the Ontos Business Roles a principal actively holds (via business owners)."""

    name = "ontos_business_roles"

    def attributes(self, db: Session, principal: str) -> Dict[str, List[str]]:
        from src.db_models.business_owners import BusinessOwnerDb
        from src.db_models.business_roles import BusinessRoleDb

        rows = (
            db.query(BusinessRoleDb.name)
            .join(BusinessOwnerDb, BusinessOwnerDb.role_id == BusinessRoleDb.id)
            .filter(func.lower(BusinessOwnerDb.user_email) == principal.lower(), BusinessOwnerDb.is_active.is_(True))
            .distinct()
            .all()
        )
        return {"ontos:businessRole": sorted({r[0] for r in rows if r[0]})}

    def principals(self, db: Session) -> List[str]:
        return sorted(self.all_attributes(db))

    def all_attributes(self, db: Session) -> Dict[str, Dict[str, List[str]]]:
        from src.db_models.business_owners import BusinessOwnerDb
        from src.db_models.business_roles import BusinessRoleDb

        rows = (
            db.query(BusinessOwnerDb.user_email, BusinessRoleDb.name)
            .join(BusinessRoleDb, BusinessOwnerDb.role_id == BusinessRoleDb.id)
            .filter(BusinessOwnerDb.is_active.is_(True))
            .distinct()
            .all()
        )
        out: Dict[str, set] = {}
        for email, role in rows:
            if email:
                out.setdefault(email.lower(), set()).update([role] if role else [])
        return {p: {"ontos:businessRole": sorted(r)} for p, r in out.items()}


class DirectoryAttributeSource(PrincipalAttributeSource):
    """Stub: principal attributes from an external directory (Entra ID / IdP via REST
    connection, or a Lakebase table) through the Directory layer
    (``src.controller.directory_manager``). Not wired in v1 — returns nothing."""

    name = "directory"

    def __init__(self, provider_type: str):
        self.provider_type = provider_type

    def attributes(self, db: Session, principal: str) -> Dict[str, List[str]]:
        return {}


DEFAULT_ATTRIBUTE_SOURCES: List[PrincipalAttributeSource] = [BusinessRoleAttributeSource()]


def log_timeline(db: Session, entity_type: str, entity_id: str, message: str, user: Optional[str] = None) -> None:
    """Best-effort timeline (Comments) entry that never commits the caller's transaction.

    ``CommentsManager.create_comment`` commits, and ``comments_repo.create_with_audience`` calls
    ``db.rollback()`` on a DB error, which would discard the caller's work too. So the row is added and
    flushed here inside the savepoint: a failing insert rolls back only the timeline entry.
    """
    try:
        from src.db_models.comments import CommentDb
        from src.db_models.comments import CommentType as DbCommentType
        from src.models.comments import CommentCreate
        data = CommentCreate(entity_type=entity_type, entity_id=entity_id, comment=message).model_dump(
            exclude={"audience", "comment_type"})
        data.update(created_by=user or "system@ontos", audience=None, comment_type=DbCommentType.COMMENT)
        with db.begin_nested():
            db.add(CommentDb(**data))
            db.flush()
    except Exception as e:  # pragma: no cover - timeline logging is best-effort
        logger.warning("Could not write timeline comment for %s %s: %s", entity_type, entity_id, e)


# ------------------------------------------------------------------- the manager

def _fulfilment_doc(records: List[Any], current_terms: str) -> Dict[str, Any]:
    """The fulfilment keys of a policy doc: policy-level names (admin duties) and party-keyed pairs (#1195),
    counting only the records made against ``current_terms``."""
    policy_actions, parties = odrl.fulfilment_split(records, current_terms)
    return {"fulfilledDuties": sorted(policy_actions),
            "fulfilledParties": [{"action": a, "party": p} for a, p in sorted(parties)]}


class AccessPoliciesManager:
    def __init__(self, attribute_sources: Optional[List[PrincipalAttributeSource]] = None):
        self.attribute_sources = attribute_sources if attribute_sources is not None else DEFAULT_ATTRIBUTE_SOURCES

    # --------------------------------------------------------------- helpers

    @staticmethod
    def spec(kind: str) -> KindSpec:
        if kind not in KINDS:
            raise AccessPolicyError(f"Unknown kind '{kind}'", 404, code="unknown_kind", params={"kind": kind})
        return KINDS[kind]

    def _log_timeline(self, db: Session, kind: str, entity_id: str, message: str, user: Optional[str] = None) -> None:
        """Best-effort: append a system comment to the entity's Comments timeline."""
        log_timeline(db, self.spec(kind).entity_type, entity_id, message, user)

    def _set_tags(self, db: Session, kind: str, entity_id: str, tags: Optional[List[Any]], user: Optional[str]) -> None:
        if tags is None:
            return
        try:
            from src.controller.tags_manager import TagsManager
            from src.models.tags import AssignedTagCreate
            # The payload is dumped to dicts (create/update) and TagsManager expects AssignedTagCreate.
            TagsManager().set_tags_for_entity(
                db, entity_id=entity_id, entity_type=self.spec(kind).entity_type,
                tags=[AssignedTagCreate.model_validate(t) for t in tags], user_email=user,
            )
        except Exception as e:  # pragma: no cover - tag write is best-effort
            logger.warning("Could not set tags for %s %s: %s", kind, entity_id, e)

    def _set_domains(self, db: Session, kind: str, entity_id: str, domain_ids: Optional[List[str]],
                     primary_domain_id: Optional[str], user: Optional[str]) -> None:
        if domain_ids is None:
            return
        entity_domain_repo.set_domains_for_entity(
            db, entity_type=self.spec(kind).entity_type, entity_id=entity_id,
            domain_ids=domain_ids, primary_domain_id=primary_domain_id, assigned_by=user,
        )

    @staticmethod
    def _visible(row: Any, viewer: Optional[str], is_admin: bool) -> bool:
        owner = getattr(row, "draft_owner_id", None)
        # A personal draft is private while it is a draft. Once submitted, its reviewers must be able to act on it.
        if not owner or is_admin or getattr(row, "status", None) != STATUS_DRAFT:
            return True
        return viewer is not None and owner.lower() == viewer.lower()

    # ------------------------------------------------------------- policy body

    def _normalize_rules(self, policy_type: str, conflict: Optional[str], inherit_from: List[str],
                         rules: Dict[str, Any]) -> Dict[str, Any]:
        return odrl.normalize_rules(policy_type, conflict, inherit_from, rules)

    def _known_ref(self, db: Session, kind: str) -> Callable[[str], bool]:
        prefix = odrl.AUDIENCE_IRI_PREFIX if kind == KIND_AUDIENCE else odrl.ASSET_COLLECTION_IRI_PREFIX
        repo = repo_for(kind)

        def known(ref: str) -> bool:
            if not ref.startswith(prefix):
                return True
            return bool(repo.get_family_by_uid(db, ref))
        return known

    def _inheritance_cycle(self, db: Session, uid: str,
                           inherit_from: List[str]) -> Optional[List[str]]:
        """The first inheritance cycle reachable from a policy, as a uid path (first == last).

        The edited policy's own parents come from ``inherit_from``; every other family is read as a
        live check resolves it (the best-ranked live version)."""
        rank = {status: i for i, status in enumerate(INHERIT_ORDER_LIVE)}
        edges: Dict[str, List[str]] = {uid: list(inherit_from or [])}

        def parents(node: str) -> List[str]:
            if node not in edges:
                versions = repo_for(KIND_POLICY).get_family_by_uid(db, node)
                live = [v for v in versions if v.status in rank]
                best = min(live, key=lambda v: rank[v.status], default=None)
                edges[node] = list(best.inherit_from or []) if best else []
            return edges[node]

        done: set = set()

        def visit(node: str, path: List[str]) -> Optional[List[str]]:
            if node in path:
                return path[path.index(node):] + [node]
            if node in done:
                return None
            for parent in parents(node):
                found = visit(parent, path + [node])
                if found:
                    return found
            done.add(node)
            return None

        return visit(uid, [])

    def validate_body(self, db: Session, policy_type: str, conflict: Optional[str],
                      inherit_from: List[str], rules: Dict[str, Any],
                      uid: Optional[str] = None) -> List[Dict[str, Any]]:
        body = self._normalize_rules(policy_type, conflict, inherit_from, rules)
        doc = {"type": policy_type or "Set", "uid": "x", "profile": [odrl.ONTOS_PROFILE],
               "conflict": conflict, "inheritFrom": inherit_from or [], **body}
        issues = [i.to_dict() for i in odrl.validate_policy(
            doc, known_party=self._known_ref(db, KIND_AUDIENCE), known_asset=self._known_ref(db, KIND_ASSET_COLLECTION))]
        for parent in inherit_from or []:
            if not repo_for(KIND_POLICY).get_family_by_uid(db, parent):
                issues.append({"severity": "error", "path": "inheritFrom", "message": f"Parent policy {parent} not found",
                               "code": "parent_not_found", "params": {"parent": parent}})
        cycle = (self._inheritance_cycle(db, uid or doc["uid"], inherit_from)
                 if inherit_from else None)
        if cycle:
            path = " -> ".join(cycle)
            issues.append({"severity": "error", "path": "inheritFrom", "message": f"Circular inheritance: {path}",
                           "code": "inherit_cycle", "params": {"cycle": path}})
        if inherit_from:
            # Inherited consumer-side duties on a group / SP (#1777): only visible on the resolved terms.
            seen = {(i["code"], i["path"]) for i in issues}
            resolved = SimpleNamespace(uid=None, name="x", version="", subject_entity_id=None, policy_type=policy_type,
                                       conflict=conflict, inherit_from=inherit_from, body=body)
            issues.extend(i.to_dict() for i in odrl.party_duty_issues(self._terms_doc(db, resolved)[0])
                          if (i.code, i.path) not in seen)
        if conflict == odrl.SPEC_DEFAULT_CONFLICT:
            issues.append({"severity": "warning", "path": "conflict",
                           "message": "conflict=invalid voids the whole policy if any permission and prohibition clash",
                           "code": "conflict_invalid_voids", "params": {}})
        return issues

    def _rebuild_index(self, db: Session, policy: AccessPolicyDb) -> None:
        access_policy_index_repo.replace_for_policy(db, policy.id, odrl.index_terms(policy.body or {}))

    # ------------------------------------------------------------------- CRUD

    def create(self, db: Session, kind: str, payload: Any, current_user: Optional[str],
               can_manage_subject: Optional[Callable[[Any], bool]] = None) -> Any:
        spec = self.spec(kind)
        data = payload.model_dump() if hasattr(payload, "model_dump") else dict(payload)
        fields: Dict[str, Any] = {
            "name": data["name"],
            "description": data.get("description"),
            "status": STATUS_DRAFT,
            "version": data.get("version") or "1.0.0",
            "owner_team_id": data.get("owner_team_id"),
            "project_id": data.get("project_id"),
            "draft_owner_id": current_user if data.get("personal_draft") else None,
            "created_by": current_user,
            "updated_by": current_user,
        }
        if kind == KIND_POLICY:
            ptype = data.get("policy_type") or "Set"
            if ptype not in odrl.POLICY_TYPES:
                raise AccessPolicyError(f"Unsupported policy type '{ptype}'", code="unsupported_policy_type", params={"type": ptype})
            conflict = data.get("conflict") or odrl.DEFAULT_AUTHORED_CONFLICT
            if conflict not in odrl.CONFLICT_TERMS:
                raise AccessPolicyError(f"Unknown conflict strategy '{conflict}'", code="unknown_conflict", params={"conflict": conflict})
            fields.update(self._subject(db, ptype, data.get("subject_entity_type"), data.get("subject_entity_id"),
                                        can_manage_subject))
            fields.update({
                "policy_type": ptype, "conflict": conflict,
                "inherit_from": data.get("inherit_from") or [],
                "body": self._normalize_rules(ptype, conflict, data.get("inherit_from") or [], data.get("rules") or {}),
            })
        elif kind == KIND_TARGET:
            fields.update(target_fields(data, partial=False))
        else:
            fields.update({"members": clean_members(data.get("members")),
                           "refinement": [odrl.normalize_constraint(c) for c in data.get("refinement") or []]})
        if kind == KIND_POLICY:
            self._refuse_party_duties(db, SimpleNamespace(uid=None, name=fields["name"], version=fields["version"],
                                                          subject_entity_id=None, **{k: fields[k] for k in (
                                                              "policy_type", "conflict", "inherit_from", "body")}))
        row = repo_for(kind).create(db, obj_in=fields)
        if kind == KIND_POLICY:
            self._rebuild_index(db, row)
        self._set_domains(db, kind, row.id, data.get("domain_ids") or [], data.get("primary_domain_id"), current_user)
        self._set_tags(db, kind, row.id, data.get("tags"), current_user)
        self._log_timeline(db, kind, row.id, f"{spec.label} created (version {row.version}, draft).", current_user)
        db.flush()
        return row

    @staticmethod
    def _subject(db: Session, policy_type: Optional[str], entity_type: Optional[str], entity_id: Optional[str],
                 can_manage: Optional[Callable[[Any], bool]] = None) -> Dict[str, Optional[str]]:
        """Validate the entity a policy is about: Offers only, the entity must exist, and the caller
        must be allowed to state its terms (``can_manage(product)``; omitted = not re-checked)."""
        if not entity_type and not entity_id:
            return {"subject_entity_type": None, "subject_entity_id": None}
        from src.models.access_policies import SUBJECT_ENTITY_TYPES
        if policy_type != "Offer":
            raise AccessPolicyError("Only an Offer can state the terms for an entity", code="subject_offer_only")
        if entity_type not in SUBJECT_ENTITY_TYPES or not entity_id:
            raise AccessPolicyError(f"A policy subject needs a type ({', '.join(SUBJECT_ENTITY_TYPES)}) and an id",
                                    code="subject_incomplete", params={"types": ", ".join(SUBJECT_ENTITY_TYPES)})
        AccessPoliciesManager._authorize_subject(db, entity_id, can_manage)
        return {"subject_entity_type": entity_type, "subject_entity_id": entity_id}

    @staticmethod
    def _authorize_subject(db: Session, entity_id: str, can_manage: Optional[Callable[[Any], bool]],
                           *, allow_missing: bool = False) -> Any:
        """Fetch the product behind a subject and apply the owner check: the one place both paths go through.

        A missing product is a 404 for a new subject. ``allow_missing`` is for the subject an existing Offer
        already has (unlinking or moving it, when the product was deleted): the check then runs on ``None``,
        and the guard answers for Access Policies admins only, so it fails closed.
        """
        from src.repositories.data_products_repository import data_product_repo
        product = data_product_repo.get(db, entity_id)
        if product is None and not allow_missing:
            raise AccessPolicyError(f"Data product '{entity_id}' not found", 404, code="subject_not_found",
                                    params={"id": entity_id})
        if can_manage is not None and not can_manage(product):
            raise AccessPolicyError("Only the product's owners (owner team / project) or an admin can state its "
                                    "terms of use", 403, code="subject_forbidden")
        return product

    def _require_subject_owner(self, db: Session, row: Any, can_manage: Optional[Callable[[Any], bool]]) -> None:
        """An Offer that states a product's terms: only the product's owners (or an admin) may change them.
        ``can_manage`` omitted = not re-checked (internal callers)."""
        if can_manage is None or getattr(row, "policy_type", None) != "Offer" or not row.subject_entity_id:
            return
        # The stated product may be gone (deleted): only an Access Policies admin can then unlink or change the Offer.
        self._authorize_subject(db, row.subject_entity_id, can_manage, allow_missing=True)

    def offers_for(self, db: Session, entity_type: str, entity_id: str, *, active_only: bool = True) -> List[AccessPolicyDb]:
        """Offers (terms of use) stated for an entity; with inactive ones, one row per version family."""
        rows = repo_for(KIND_POLICY).list_offers_for(db, entity_type, entity_id, active_only=active_only)
        return rows if active_only else collapse_by_family(rows, elevated_family_ids=set(), is_admin=True)

    def get(self, db: Session, kind: str, entity_id: str) -> Optional[Any]:
        return repo_for(kind).get(db, entity_id)

    def require(self, db: Session, kind: str, entity_id: str) -> Any:
        row = self.get(db, kind, entity_id)
        if not row:
            raise AccessPolicyError(f"{self.spec(kind).label} not found", 404, code="not_found",
                                    params={"kind": kind})
        return row

    def require_visible(self, db: Session, kind: str, entity_id: str, viewer: Optional[str], is_admin: bool) -> Any:
        """Like :meth:`require`, but other users' personal drafts are reported as not found."""
        row = self.require(db, kind, entity_id)
        if not self._visible(row, viewer, is_admin):
            raise AccessPolicyError(f"{self.spec(kind).label} not found", 404, code="not_found",
                                    params={"kind": kind})
        return row

    def list(self, db: Session, kind: str, *, include_history: bool = False, status: Optional[str] = None,
             viewer: Optional[str] = None, is_admin: bool = False) -> List[Any]:
        rows = [r for r in repo_for(kind).list_all(db) if self._visible(r, viewer, is_admin)]
        if status:
            rows = [r for r in rows if r.status == status]
        if include_history:
            return rows
        counts = family_counts(rows)
        collapsed = collapse_by_family(rows, elevated_family_ids=set(), is_admin=True)
        for r in collapsed:
            r._version_count = counts.get(r.version_family_id or r.id, 1)
        return collapsed

    def update(self, db: Session, kind: str, entity_id: str, payload: Any, current_user: Optional[str],
               can_manage_subject: Optional[Callable[[Any], bool]] = None) -> Any:
        row = self.require(db, kind, entity_id)
        data = payload.model_dump(exclude_unset=True) if hasattr(payload, "model_dump") else dict(payload)
        content_keys = {"rules", "policy_type", "conflict", "inherit_from", "members", "refinement",
                        "subject_entity_type", "subject_entity_id", *TARGET_FIELDS}
        content_before = self._content_snapshot(kind, row)
        if content_keys & set(data) and row.status not in EDITABLE_STATUSES:
            raise AccessPolicyError(
                f"A {row.status} {self.spec(kind).label.lower()} can't be edited — create a new version instead.", 409,
                code="not_editable", params={"status": row.status, "kind": kind})
        if kind == KIND_POLICY and content_keys & set(data):
            # A product's terms are its owners' to change (#1194 review): the guard covers every content
            # edit of an Offer with a subject, not only a change of the subject.
            self._require_subject_owner(db, row, can_manage_subject)
        # Validate everything first (the subject's product lookup reads the session, which would flush any
        # change made so far): a refused update must leave the stored policy as it was.
        subject: Optional[Dict[str, Optional[str]]] = None
        body: Optional[Dict[str, Any]] = None
        terms_before = None
        if kind == KIND_POLICY:
            # Fulfilments are recorded against the terms: read the hash before anything changes.
            terms_before = odrl.terms_hash(self._terms_doc(db, row)[0]) if row.fulfilled_duties else None
            policy_type, conflict, inherit_from = row.policy_type, row.conflict, row.inherit_from
            indexed_before = (row.policy_type, row.inherit_from, row.body)
            if "policy_type" in data and data["policy_type"]:
                if data["policy_type"] not in odrl.POLICY_TYPES:
                    raise AccessPolicyError(f"Unsupported policy type '{data['policy_type']}'",
                                            code="unsupported_policy_type", params={"type": data["policy_type"]})
                policy_type = data["policy_type"]
            if "conflict" in data and data["conflict"]:
                if data["conflict"] not in odrl.CONFLICT_TERMS:
                    raise AccessPolicyError(f"Unknown conflict strategy '{data['conflict']}'",
                                            code="unknown_conflict", params={"conflict": data["conflict"]})
                conflict = data["conflict"]
            if "inherit_from" in data and data["inherit_from"] is not None:
                inherit_from = data["inherit_from"]
            if {"subject_entity_type", "subject_entity_id", "policy_type"} & set(data):
                new_type, new_id = (data.get("subject_entity_type", row.subject_entity_type),
                                    data.get("subject_entity_id", row.subject_entity_id))
                if policy_type != "Offer":
                    # Only Offers state terms for an entity: as on create, a subject supplied for any other type is
                    # refused; an Offer turned into another type just loses its subject.
                    if data.get("subject_entity_type") or data.get("subject_entity_id"):
                        raise AccessPolicyError("Only an Offer can state the terms for an entity",
                                                code="subject_not_offer")
                    new_type = new_id = None
                if (new_type, new_id) != (row.subject_entity_type, row.subject_entity_id):
                    # Unlinking or moving an existing subject is a change of the current product's terms too.
                    if row.subject_entity_id:
                        self._authorize_subject(db, row.subject_entity_id, can_manage_subject, allow_missing=True)
                    subject = self._subject(db, policy_type, new_type, new_id, can_manage_subject)
            if "rules" in data and data["rules"] is not None:
                body = self._normalize_rules(policy_type, conflict, inherit_from or [], data["rules"])
        for f in ("name", "description", "owner_team_id", "project_id", "change_summary"):
            if f in data:
                setattr(row, f, data[f])
        if kind == KIND_POLICY:
            row.policy_type, row.conflict, row.inherit_from = policy_type, conflict, inherit_from
            if subject is not None:
                row.subject_entity_type, row.subject_entity_id = subject["subject_entity_type"], subject["subject_entity_id"]
            if body is not None:
                row.body = body
            if any(data.get(k) is not None for k in ("rules", "inherit_from", "policy_type")):
                # Only when the terms are edited: a metadata edit of an older policy isn't refused (activation is).
                self._refuse_party_duties(db, row)
            # The term index reads the body, policy_type and inherit_from: a metadata-only edit
            # (name, description, tags, owners, domains) leaves it as it is.
            if (row.policy_type, row.inherit_from, row.body) != indexed_before:
                self._rebuild_index(db, row)
            if terms_before and odrl.terms_hash(self._terms_doc(db, row)[0]) != terms_before:
                # Fulfilments are recorded against the terms: edited terms or duties have to be accepted again.
                self._log_timeline(db, kind, row.id, "The terms changed: earlier duty fulfilments and acceptances "
                                                     "no longer count — the parties have to fulfil them again", current_user)
        elif kind == KIND_TARGET:
            changes = target_fields(data, partial=True, current_system=row.system)
            if "key" in changes and changes["key"] != row.key and len(
                    repo_for(kind).get_family_versions(db, family_id=row.version_family_id)) > 1:
                # Releases and the Grant Ledger reference the key: renaming it would orphan tracked grants.
                raise AccessPolicyError("The key of a target with several versions can't change", 409,
                                        code="target_key_locked")
            for f, v in changes.items():
                setattr(row, f, v)
        else:
            if "members" in data and data["members"] is not None:
                row.members = clean_members(data["members"])
            if "refinement" in data and data["refinement"] is not None:
                row.refinement = [odrl.normalize_constraint(c) for c in data["refinement"]]
        row.updated_by = current_user
        if self._content_snapshot(kind, row) != content_before:
            # Separation of duties counts whoever changed the content, not a tag, name or description edit
            # (#1904 review), nor a save that sends the content back unchanged.
            row.content_updated_by = current_user
        if "domain_ids" in data:
            self._set_domains(db, kind, row.id, data.get("domain_ids") or [], data.get("primary_domain_id"), current_user)
        self._set_tags(db, kind, row.id, data.get("tags"), current_user)
        db.add(row)
        db.flush()
        return row

    @staticmethod
    def _content_snapshot(kind: str, row: Any) -> Dict[str, Any]:
        """The version's content (what an approver reviews): the kind's own fields, without the grant link and
        the recorded fulfilments."""
        return copy.deepcopy({f: getattr(row, f, None) for f in _KIND_COPY[kind]
                              if f not in ("access_grant_id", "fulfilled_duties")})

    def delete(self, db: Session, kind: str, entity_id: str, current_user: Optional[str]) -> None:
        row = self.require(db, kind, entity_id)
        if row.status not in DELETABLE_STATUSES:
            raise AccessPolicyError(
                f"Only draft or retired versions can be deleted (this one is {row.status}).", 409,
                code="delete_status", params={"status": row.status})
        if kind in COLLECTION_KINDS:
            users = self.policies_referencing(db, row.uid)
            live = [p for p in users if p.status not in (STATUS_RETIRED,)]
            if live and len(repo_for(kind).get_family_versions(db, family_id=row.version_family_id)) <= 1:
                raise AccessPolicyError(
                    f"Still referenced by {len(live)} policy version(s): " + ", ".join(p.name for p in live[:5]), 409,
                    code="still_referenced", params={"count": len(live), "names": ", ".join(p.name for p in live[:5])})
        entity_domain_repo.set_domains_for_entity(
            db, entity_type=self.spec(kind).entity_type, entity_id=row.id, domain_ids=[], assigned_by=current_user)
        # Notes, links, documents and tags are keyed by (entity_type, entity_id): they go with the version (#1431).
        # Comments, subscriptions and semantic links too (#1988).
        from src.controller.entity_data_cleanup import remove_entity_data
        remove_entity_data(db, entity_type=self.spec(kind).entity_type, entity_id=row.id, user=current_user)
        repo_for(kind).remove(db, id=row.id)

    def policies_referencing(self, db: Session, uid: str) -> List[AccessPolicyDb]:
        ids = access_policy_index_repo.policy_ids_for_value(db, uid)
        return repo_for(KIND_POLICY).list_by_ids(db, ids)

    # ------------------------------------------------------------- versioning

    def versions(self, db: Session, kind: str, entity_id: str) -> List[Any]:
        row = self.require(db, kind, entity_id)
        return repo_for(kind).get_family_versions(db, family_id=row.version_family_id or row.id)

    def create_new_version(self, db: Session, kind: str, entity_id: str, new_version: str,
                           change_summary: Optional[str], current_user: Optional[str],
                           can_manage_subject: Optional[Callable[[Any], bool]] = None) -> Any:
        src = self.require(db, kind, entity_id)
        if kind == KIND_POLICY:
            self._require_subject_owner(db, src, can_manage_subject)  # a new version of a product's terms
        family = repo_for(kind).get_family_versions(db, family_id=src.version_family_id or src.id)
        if any(v.version == new_version for v in family):
            raise AccessPolicyError(f"Version {new_version} already exists in this family", 409,
                                    code="version_exists", params={"version": new_version})
        fields = {f: getattr(src, f) for f in _LIFECYCLE_COPY + _KIND_COPY[kind]}
        fields.update({
            "status": STATUS_DRAFT, "version": new_version, "change_summary": change_summary,
            "version_family_id": src.version_family_id or src.id, "parent_id": src.id,
            "draft_owner_id": src.draft_owner_id,
            "created_by": current_user, "updated_by": current_user,
        })
        row = repo_for(kind).create(db, obj_in=fields)
        if kind == KIND_POLICY:
            self._rebuild_index(db, row)
        domains = entity_domain_repo.get_domains_for_entity(db, entity_type=self.spec(kind).entity_type, entity_id=src.id)
        if domains:
            primary = next((d.domain_id for d in domains if getattr(d, "is_primary", False)), None)
            self._set_domains(db, kind, row.id, [str(d.domain_id) for d in domains],
                              str(primary) if primary else None, current_user)
        try:
            from src.controller.tags_manager import TagsManager
            from src.models.tags import AssignedTagCreate
            tm = TagsManager()
            tags = tm.list_assigned_tags(db, entity_id=src.id, entity_type=self.spec(kind).entity_type)
            if tags:
                tm.set_tags_for_entity(
                    db, entity_id=row.id, entity_type=self.spec(kind).entity_type, user_email=current_user,
                    tags=[AssignedTagCreate(tag_id=t.tag_id, assigned_value=t.assigned_value) for t in tags])
        except Exception as e:  # pragma: no cover - best-effort
            logger.warning("Could not copy tags to new version %s: %s", row.id, e)
        self._log_timeline(db, kind, row.id, f"Version {new_version} created from {src.version}."
                           + (f" {change_summary}" if change_summary else ""), current_user)
        self._log_timeline(db, kind, src.id, f"New version {new_version} drafted.", current_user)
        db.flush()
        return row

    # --------------------------------------------------------------- lifecycle

    def change_status(self, db: Session, kind: str, entity_id: str, new_status: str,
                      current_user: Optional[str], comment: Optional[str] = None, *, may_waive_sod: bool = False) -> Any:
        row = self.require(db, kind, entity_id)
        allowed = TRANSITIONS.get(row.status, ())
        if new_status not in allowed:
            raise AccessPolicyError(
                f"Can't move from {row.status} to {new_status} (allowed: {', '.join(allowed) or 'none'}).", 409,
                code="transition_not_allowed",
                params={"from": row.status, "to": new_status, "allowed": ", ".join(allowed) or "none"})
        waived_sod = False
        if new_status in (STATUS_APPROVED, STATUS_ACTIVE):
            # Separation of duties (#1776 rule): whoever authored, submitted or last edited the version can't approve
            # or activate it (an edit by the approver makes them an author too). Only a workspace admin or a direct
            # Ontos Admin may waive it (the route's _is_sod_waiver), and the waiver goes on the record below.
            waived_sod = separation_of_duties(
                current_user, (row.submitted_by, row.created_by, row.content_updated_by), may_waive=may_waive_sod,
                message="A version can't be approved or activated by its author or submitter — ask another steward.",
                no_user_message="A version can't be approved or activated without a signed-in user.",
                code="separation_of_duties")
        if new_status == STATUS_ACTIVE:
            problems = self.activation_problems(db, kind, row)
            if problems:
                raise AccessPolicyError("Not ready to activate: " + "; ".join(problems), 409, details=problems,
                                    code="not_ready_to_activate",
                                    params={"count": len(problems), "problems": odrl.problem_dicts(problems)})
        if new_status == STATUS_RETIRED and kind == KIND_TARGET and not self._other_active_version(db, kind, row):
            # A retired target is never compiled or swept again: whatever it still tracks would never be revoked.
            tracked = self.tracked_grants(db, row.key)
            if tracked:
                raise AccessPolicyError(f"Target '{row.key}' still tracks {tracked} grant(s) — revoke them or "
                                        "release them from tracking first", 409,
                                        code="target_tracks_grants", params={"key": row.key, "count": tracked})
        out_of_service = (STATUS_DEPRECATED, STATUS_RETIRED, STATUS_NEEDS_REVIEW)
        if new_status in out_of_service and kind in COLLECTION_KINDS:
            # Taking an audience/collection out of service silently disables every rule that uses it.
            # Flagging it for review does too (live evaluation resolves only active ones), so it is
            # refused alike rather than resolving the needs_review version: a review flag must not
            # change live decisions.
            live = [p for p in self.policies_referencing(db, row.uid)
                    if p.status in LIVE_POLICY_STATUSES]
            if live and not self._other_active_version(db, kind, row):
                raise AccessPolicyError(
                    "Still used by active policies (deprecate or re-point them first): "
                    + ", ".join(p.name for p in live[:5]), 409,
                    code="used_by_active", params={"names": ", ".join(p.name for p in live[:5])})
        old = row.status
        row.status = new_status
        row.updated_by = current_user
        if new_status == STATUS_UNDER_REVIEW:
            row.submitted_by = current_user
        elif new_status == STATUS_APPROVED:
            row.approved_by = current_user
        if new_status == STATUS_ACTIVE:
            row.draft_owner_id = None
            # One live version per family: a previously active or needs_review one is deprecated, so
            # a flagged sibling no longer keeps being evaluated next to the new version.
            for v in repo_for(kind).get_family_versions(db, family_id=row.version_family_id):
                if v.id != row.id and v.status in (STATUS_ACTIVE, STATUS_NEEDS_REVIEW):
                    v.status = STATUS_DEPRECATED
                    db.add(v)
                    self._log_timeline(db, kind, v.id, f"Deprecated — superseded by version {row.version}.", current_user)
        db.add(row)
        db.flush()
        msg = f"Status changed from {old} to {new_status}."
        if comment:
            msg += f" {comment}"
        self._log_timeline(db, kind, row.id, msg, current_user)
        if waived_sod:
            self._log_timeline(db, kind, row.id, f"Separation of duties waived: {new_status} by {current_user} "
                               "(break-glass: workspace or Ontos admin, as author, submitter or last editor).", current_user)
        if new_status == STATUS_UNDER_REVIEW:
            self._fire_review_requested(db, kind, row, current_user, comment)
        if new_status == STATUS_ACTIVE and kind == KIND_POLICY and row.policy_type == "Agreement":
            # Parties whose acceptance doesn't cover these terms (new, or edited since) are asked again.
            from src.controller.access_agreements import _notify_open_duties
            _notify_open_duties(db, row)
        return row

    def _other_active_version(self, db: Session, kind: str, row: Any) -> bool:
        return any(v.id != row.id and v.status == STATUS_ACTIVE
                   for v in repo_for(kind).get_family_versions(db, family_id=row.version_family_id))

    @staticmethod
    def tracked_counts(db: Session) -> Dict[str, int]:
        from sqlalchemy import func
        rows = (db.query(AccessGrantLedgerDb.target, func.count(AccessGrantLedgerDb.id))
                .filter(AccessGrantLedgerDb.status == "active").group_by(AccessGrantLedgerDb.target).all())
        return {k: n for k, n in rows}

    @staticmethod
    def tracked_grants(db: Session, target_key: str) -> int:
        return (db.query(AccessGrantLedgerDb)
                .filter(AccessGrantLedgerDb.target == target_key, AccessGrantLedgerDb.status == "active").count())

    def _target_problems(self, db: Session, row: Any) -> List[str]:
        if problem := targets_mod.system_problem(row.system or ""):
            code = "unknown_system" if targets_mod.get_adapter(row.system or "") is None else "system_disabled"
            return [odrl.Problem(problem, code, {"system": row.system})]
        adapter = targets_mod.get_adapter(row.system or "")
        problems: List[str] = []
        if not _TARGET_KEY_RE.match(row.key or ""):
            problems.append(odrl.Problem("The key must be 2–40 lower-case letters, digits, '-' or '_', starting with a letter",
                                         "target_key_invalid"))
        problems += adapter.scope_problems(row.scope or [])
        problems += adapter.validate_connection(row.connection or {})
        from src.controller.delivery_service import DeliveryMode
        valid = {m.value for m in DeliveryMode}
        problems += [odrl.Problem(f"Unknown delivery mode '{m}'", "unknown_delivery_mode", {"mode": m})
                     for m in row.delivery_modes or [] if m not in valid]
        if DeliveryMode.DIRECT.value in (row.delivery_modes or []) and targets_mod.CAP_APPLY_GRANTS not in adapter.capabilities:
            problems.append(odrl.Problem(f"{adapter.label} targets can't be delivered directly — allow Indirect or Manual",
                                         "direct_unsupported", {"system": adapter.label}))
        if (row.drift_policy or targets_mod.DRIFT_REPORT) not in targets_mod.DRIFT_POLICIES:
            problems.append(odrl.Problem(f"Drift policy '{row.drift_policy}' is not supported (report only)",
                                         "drift_policy_unsupported", {"policy": row.drift_policy}))
        if (cron := targets_mod.cron_problem(row.reconcile_schedule)):
            problems.append(cron)
        # The ledger is keyed by the target key and rendered by the system's adapter: a version that switches either
        # while the family still tracks grants would orphan them (the next compile or revoke raises or misses them).
        for prev in repo_for(KIND_TARGET).get_family_versions(db, family_id=row.version_family_id or row.id):
            if prev.id != row.id and prev.status in (STATUS_ACTIVE, STATUS_NEEDS_REVIEW, STATUS_DEPRECATED) \
                    and (prev.system != row.system or prev.key != row.key) and self.tracked_grants(db, prev.key):
                problems.append(odrl.Problem(f"Target '{prev.key}' still tracks grants under {prev.system} — a new version can't "
                                             "change the system or key while they're tracked (revoke them first)",
                                             "target_switch_tracked", {"key": prev.key, "system": prev.system}))
                break
        # Deprecated targets still deliver pending releases and revoke what they track: they count.
        others = [t for t in repo_for(KIND_TARGET).list_all(db) if t.version_family_id != row.version_family_id
                  and t.status in (STATUS_ACTIVE, STATUS_NEEDS_REVIEW, STATUS_DEPRECATED)]
        if any(t.key == row.key for t in others):
            problems.append(odrl.Problem(f"Another target (active or deprecated) already uses the key '{row.key}'",
                                         "target_key_taken", {"key": row.key}))
        clash = [t.name for t in others if t.system == row.system
                 and targets_mod.scopes_overlap(row.scope or [], t.scope or [])]
        if clash:
            # One securable, one tracking target: otherwise two ledgers would grant and revoke the same thing.
            problems.append(odrl.Problem(f"Scope overlaps active or deprecated {adapter.label} target(s): {', '.join(clash)} "
                                         "— retire them first", "scope_overlap", {"system": adapter.label, "targets": ", ".join(clash)}))
        builtin = targets_mod.BUILTIN_UC.key
        if (row.system == builtin and row.key != builtin and not any(t.system == builtin for t in others)
                and self.tracked_grants(db, builtin)):
            problems.append(odrl.Problem(f"Grants tracked by the built-in '{builtin}' target would be orphaned — "
                                         f"use the key '{builtin}' for the first Unity Catalog target to adopt them",
                                         "builtin_orphaned", {"key": builtin}))
        return problems

    def activation_problems(self, db: Session, kind: str, row: Any) -> List[str]:
        if kind == KIND_TARGET:
            return self._target_problems(db, row)
        if kind != KIND_POLICY:
            if kind == KIND_AUDIENCE and not row.members and not row.refinement:
                return [odrl.Problem("An audience needs members or a refinement (an empty audience means everyone)",
                                     "audience_empty")]
            if kind == KIND_ASSET_COLLECTION and not row.members and not row.refinement:
                return [odrl.Problem("An asset collection needs members or a refinement", "collection_empty")]
            subject = "party" if kind == KIND_AUDIENCE else "asset"
            return [odrl.Problem(i.message, i.code, i.params) for i in odrl.validate_refinement(row.refinement or [], subject)
                    if i.severity == "error"]
        problems = [odrl.Problem(i["message"], i.get("code") or "message", i.get("params")) for i in self.validate_body(
            db, row.policy_type, row.conflict, row.inherit_from or [], row.body or {}, uid=row.uid)
            if i["severity"] == "error"]
        # An inherited parent counts only while it is active: a draft or retired parent is never applied (#1084 review).
        for parent in row.inherit_from or []:
            if not repo_for(KIND_POLICY).get_active_by_uid(db, parent):
                problems.append(odrl.Problem(f"Parent policy {parent} has no active version", "parent_not_active",
                                             {"parent": parent}))
        for ref_kind, prefix in ((KIND_AUDIENCE, odrl.AUDIENCE_IRI_PREFIX),
                                 (KIND_ASSET_COLLECTION, odrl.ASSET_COLLECTION_IRI_PREFIX)):
            for value in {v for _, _, v in odrl.index_terms(row.body or {}) if v.startswith(prefix)}:
                if not repo_for(ref_kind).get_active_by_uid(db, value):
                    problems.append(odrl.Problem(f"{KINDS[ref_kind].label} {value} has no active version", "ref_not_active",
                                                 {"kind": ref_kind, "ref": value}))
        return problems

    def _fire_review_requested(self, db: Session, kind: str, row: Any, user: Optional[str], comment: Optional[str]) -> None:
        """Best-effort: fire the on_request_review workflow trigger for the entity."""
        try:
            from src.common.workflow_triggers import get_trigger_registry
            from src.models.process_workflows import EntityType
            get_trigger_registry(db).on_request_review(
                entity_type=EntityType.ACCESS_POLICY,
                entity_id=row.id,
                entity_name=row.name,
                entity_data={"kind": kind, "version": row.version, "message": comment, "requester": user},
                user_email=user,
                blocking=False,
            )
        except Exception as e:  # pragma: no cover - env dependent
            logger.warning("Could not fire review trigger for %s %s: %s", kind, row.id, e)

    # ---------------------------------------------------------------- JSON-LD

    def to_jsonld(self, db: Session, policy: AccessPolicyDb) -> Dict[str, Any]:
        meta = {
            "dc:title": policy.name,
            "dc:description": policy.description,
            "dc:creator": policy.created_by,
            "dc:issued": policy.created_at.isoformat() if policy.created_at else None,
            "dc:modified": policy.updated_at.isoformat() if policy.updated_at else None,
            "ontos:version": policy.version,
            "ontos:status": policy.status,
        }
        doc = odrl.to_jsonld(uid=policy.uid, policy_type=policy.policy_type, conflict=policy.conflict,
                             rules=policy.body or {}, inherit_from=policy.inherit_from or [], metadata=meta)
        return doc

    def import_jsonld(self, db: Session, request: Any, current_user: Optional[str]) -> AccessPolicyDb:
        doc = request.document or {}
        norm = odrl.normalize_policy(doc)
        profile_errors = [i for i in odrl.validate_policy(norm) if "profile" in i.path]
        if profile_errors:
            first = profile_errors[0]
            raise AccessPolicyError(first.message, code=first.code, params=first.params)
        if norm["type"] not in odrl.POLICY_TYPES:
            raise AccessPolicyError(f"Unsupported policy type '{norm['type']}'", code="unsupported_policy_type",
                                    params={"type": norm["type"]})
        from src.models.access_policies import AccessPolicyCreate
        payload = AccessPolicyCreate(
            name=request.name or doc.get("dc:title") or doc.get("title") or norm.get("uid") or "Imported policy",
            description=request.description or doc.get("dc:description"),
            owner_team_id=request.owner_team_id, project_id=request.project_id, domain_ids=request.domain_ids,
            policy_type=norm["type"],
            # Imported policies keep their declared strategy; absent means the spec default.
            conflict=norm.get("conflict") or odrl.SPEC_DEFAULT_CONFLICT,
            inherit_from=norm.get("inheritFrom") or [],
            rules={k: norm[k] for k in odrl.RULE_KINDS},
        )
        row = self.create(db, KIND_POLICY, payload, current_user)
        if norm.get("uid"):
            self._log_timeline(db, KIND_POLICY, row.id, f"Imported from ODRL policy {norm['uid']}.", current_user)
        return row

    # ------------------------------------------------------------- evaluation

    def _collection_defs(self, db: Session, kind: str, *, prefer_active: bool = True, viewer: Optional[str] = None,
                         is_admin: bool = False) -> Dict[str, odrl.CollectionDef]:
        out: Dict[str, odrl.CollectionDef] = {}
        # Other users' personal drafts are invisible here too: a what-if must not evaluate against them.
        rows = [r for r in repo_for(kind).list_all(db) if self._visible(r, viewer, is_admin)]
        by_uid: Dict[str, Any] = {}
        for r in rows:
            cur = by_uid.get(r.uid)
            if cur is None or (r.status == STATUS_ACTIVE and cur.status != STATUS_ACTIVE):
                by_uid[r.uid] = r
        for uid, r in by_uid.items():
            if prefer_active and r.status != STATUS_ACTIVE:
                continue
            out[uid] = odrl.CollectionDef(uid=uid, name=r.name, members=list(r.members or []),
                                          refinement=list(r.refinement or []))
        return out

    def _refuse_party_duties(self, db: Session, policy: Any) -> None:
        """Refuse a policy whose consumer-side duty falls to a group or service principal (#1777): it could
        never be fulfilled. Checked on the resolved terms, so duties inherited from a parent count too."""
        doc, _ = self._terms_doc(db, policy)
        issues = odrl.party_duty_issues(doc)
        if issues:
            first = issues[0]
            raise AccessPolicyError(first.message, 400,
                                    code="party_duty_needs_user",
                                    params={"action": first.params["action"], "assignee": first.params["assignee"]})

    def stamp_legacy_fulfilments(self, db: Session) -> int:
        """Key the duty fulfilments recorded before acceptance was keyed to the terms (no ``terms_hash``) to the
        terms in force now; returns how many policy versions it stamped (#1904 review).

        Such a record counted on development; unkeyed it counts for nothing (:func:`odrl.valid_fulfilments`):
        each live Agreement's grants would compile as gated and the next release would revoke them. Run at
        startup, so it stamps them once, at the upgrade; from then on an edit of the terms voids them like any
        other. Idempotent: a stamped record, or one keyed to other terms, is left as it is."""
        def unkeyed(rec: Any) -> bool:
            return isinstance(rec, dict) and bool(rec.get("action")) and not rec.get("terms_hash")

        stamped = 0
        # Locked, as fulfil_duty locks: a fulfilment another instance records meanwhile isn't overwritten.
        for row in (db.query(AccessPolicyDb).filter(AccessPolicyDb.fulfilled_duties.isnot(None))
                    .with_for_update().all()):
            if not any(unkeyed(r) for r in row.fulfilled_duties or []):
                continue
            current = odrl.terms_hash(self._terms_doc(db, row)[0])
            row.fulfilled_duties = [{**r, "terms_hash": current} if unkeyed(r) else r for r in row.fulfilled_duties]
            stamped += 1
        db.flush()
        return stamped

    def _terms_doc(self, db: Session, policy: AccessPolicyDb, *, what_if: bool = False,
                   viewer: Optional[str] = None, is_admin: bool = True) -> Tuple[Dict[str, Any], List[str]]:
        """The policy as ODRL with inheritance resolved, without its recorded fulfilments."""
        doc = {"uid": policy.uid, "name": f"{policy.name} v{policy.version}", "type": policy.policy_type,
               "conflict": policy.conflict, "profile": [odrl.ONTOS_PROFILE],
               "inheritFrom": policy.inherit_from or [], **(policy.body or {})}
        if policy.policy_type == "Offer" and policy.subject_entity_id:
            doc[odrl.SUBJECT_KEY] = f"{policy.subject_entity_type}:{policy.subject_entity_id}"
        if not doc["inheritFrom"]:
            return doc, []

        order = INHERIT_ORDER_WHAT_IF if what_if else INHERIT_ORDER_LIVE
        rank = {status: i for i, status in enumerate(order)}

        def lookup(uid: str) -> Optional[Dict[str, Any]]:
            # The newest-ranked version of the parent family that the caller may see. A live parent (active,
            # under review, deprecated) passes its prohibitions on; only an active one passes permissions (rule 3).
            # What-if also resolves drafts, so a draft parent can be tried out.
            visible = [v for v in repo_for(KIND_POLICY).get_family_by_uid(db, uid)
                       if v.status in rank and self._visible(v, viewer, is_admin)]
            parent = min(visible, key=lambda v: rank[v.status], default=None)
            if not parent:
                return None
            body = dict(parent.body or {})
            if parent.status != STATUS_ACTIVE and not what_if:
                body.pop("permission", None)
            return {"uid": parent.uid, "type": parent.policy_type, "conflict": parent.conflict,
                    "profile": [odrl.ONTOS_PROFILE], "inheritFrom": parent.inherit_from or [], **body}
        return odrl.resolve_inheritance(doc, lookup, self._collection_defs(db, KIND_ASSET_COLLECTION,
                                                                           prefer_active=not what_if))

    def _policy_doc(self, db: Session, policy: AccessPolicyDb, *, what_if: bool = False,
                    viewer: Optional[str] = None, is_admin: bool = True) -> Tuple[Dict[str, Any], List[str]]:
        """The policy as compiled and evaluated: the resolved terms plus the fulfilments that still count —
        only those recorded against these exact terms (an edit, here or in an inherited policy, voids them)."""
        doc, errors = self._terms_doc(db, policy, what_if=what_if, viewer=viewer, is_admin=is_admin)
        doc.update(_fulfilment_doc(policy.fulfilled_duties or [], odrl.terms_hash(doc)))
        return doc, errors

    def _own_doc(self, db: Session, policy: AccessPolicyDb, *, what_if: bool = False,
                 viewer: Optional[str] = None, is_admin: bool = True) -> Tuple[Dict[str, Any], List[str]]:
        """A live policy as evaluated: a needs_review one keeps its prohibitions but grants nothing.

        Live evaluation (compile and check_access) is system-wide, so visibility defaults to admin; it only
        gates personal drafts, which live parents never are."""
        doc, errs = self._policy_doc(db, policy, what_if=what_if, viewer=viewer, is_admin=is_admin)
        if not what_if and policy.status != STATUS_ACTIVE:
            doc.pop("permission", None)
        return doc, errs

    def principal_attributes(self, db: Session, principal: str) -> Dict[str, List[str]]:
        attrs: Dict[str, List[str]] = {}
        for source in self.attribute_sources:
            try:
                for k, v in (source.attributes(db, principal) or {}).items():
                    attrs.setdefault(k, [])
                    attrs[k].extend(x for x in v if x not in attrs[k])
            except Exception as e:  # pragma: no cover - a failing source never breaks evaluation
                logger.warning("Principal attribute source %s failed: %s", source.name, e)
        return attrs

    def known_principals(self, db: Session, failed: Optional[List[str]] = None) -> List[Tuple[str, Dict[str, List[str]]]]:
        """Every principal any attribute source knows, with its resolved attributes.

        A source that fails is named in ``failed`` (when given, once, without the error detail): its principals are
        unknown, so a compile must block on it rather than decide prohibitions without them."""
        merged: Dict[str, Dict[str, List[str]]] = {}
        for source in self.attribute_sources:
            try:
                for p, attrs in (source.all_attributes(db) or {}).items():
                    target = merged.setdefault(p.lower(), {})
                    for k, v in attrs.items():
                        target.setdefault(k, [])
                        target[k].extend(x for x in v if x not in target[k])
            except Exception as e:
                # The detail (it can hold a DSN or credentials) stays in the log; callers only get the source name.
                logger.warning("Principal attribute source %s failed to enumerate: %s", source.name, e)
                if failed is not None and source.name not in failed:
                    failed.append(source.name)
        return sorted(merged.items())

    def check_access(self, db: Session, request: Any, *, viewer: Optional[str] = None, is_admin: bool = False) -> Dict[str, Any]:
        what_if = bool(request.policy_ids)
        if what_if:
            policies = [p for p in (repo_for(KIND_POLICY).get(db, pid) for pid in request.policy_ids)
                        if p and self._visible(p, viewer, is_admin)]
        else:
            policies = [p for p in repo_for(KIND_POLICY).list_all(db) if p.status in LIVE_POLICY_STATUSES]
        docs: List[Dict[str, Any]] = []
        warnings: List[str] = []
        unresolved: List[str] = []
        for p in policies:
            doc, errs = self._own_doc(db, p, what_if=what_if, viewer=viewer, is_admin=is_admin)
            warnings.extend(f"{p.name}: {e}" for e in errs)
            # An inherited parent that can't be resolved at all fails closed: the child denies.
            unresolved.extend(f"{p.name}: {e}" for e in errs)
            docs.append(doc)
        attrs = {k: list(v) if isinstance(v, list) else [v] for k, v in (request.principal_attributes or {}).items()}
        resolved: Dict[str, List[str]] = {}
        if request.resolve_business_roles:
            principal = request.principal.split(":", 1)[1] if request.principal.lower().startswith(("user:", "mailto:")) else request.principal
            resolved = self.principal_attributes(db, principal)
            for k, v in resolved.items():
                attrs.setdefault(k, [])
                attrs[k].extend(x for x in v if x not in attrs[k])
        resolver = odrl.Resolver(
            audiences=self._collection_defs(db, KIND_AUDIENCE, prefer_active=not what_if, viewer=viewer, is_admin=is_admin),
            asset_collections=self._collection_defs(db, KIND_ASSET_COLLECTION, prefer_active=not what_if,
                                                    viewer=viewer, is_admin=is_admin),
        )
        req = odrl.AccessRequest(
            principal=request.principal, action=odrl.term_key(request.action) or request.action, asset=request.asset,
            principal_groups=list(request.principal_groups or []), principal_attributes=attrs,
            asset_attributes=dict(request.asset_attributes or {}), context=dict(request.context or {}),
            fulfilled_duties=[odrl.term_key(d) or d for d in request.fulfilled_duties or []],
        )
        decision = odrl.evaluate(docs, req, resolver).to_dict()
        if unresolved:
            decision["verdict"], decision["allowed"] = odrl.VERDICT_DENY, False
            decision["explanation"].insert(0, "Inherited policy could not be resolved, so access is denied "
                                              f"(fails closed): {'; '.join(unresolved)}.")
        decision.update({
            "evaluated_policies": [{"id": p.id, "uid": p.uid, "name": p.name, "version": p.version,
                                    "status": p.status} for p in policies],
            "resolved_principal_attributes": resolved,
            "warnings": warnings,
            "unresolved_inheritance": unresolved,
            "mode": "what_if" if what_if else "active",
        })
        return decision

    # ------------------------------------------------------------ read model

    @staticmethod
    def prefetch_subject_names(db: Session, rows: List[Any]) -> None:
        """One query for the subject names of many rows (list views), cached on the rows."""
        from src.db_models.data_products import DataProductDb
        ids = {r.subject_entity_id for r in rows
               if getattr(r, "subject_entity_type", None) == "data_product" and r.subject_entity_id}
        names = dict(db.query(DataProductDb.id, DataProductDb.name).filter(DataProductDb.id.in_(ids)).all()) if ids else {}
        for r in rows:
            if hasattr(r, "subject_entity_id"):
                r._subject_name = names.get(r.subject_entity_id)

    @staticmethod
    def _subject_name(db: Session, row: Any) -> Optional[str]:
        if row.subject_entity_type != "data_product" or not row.subject_entity_id:
            return None
        if hasattr(row, "_subject_name"):
            return row._subject_name
        from src.repositories.data_products_repository import data_product_repo
        dp = data_product_repo.get(db, row.subject_entity_id)
        return dp.name if dp else None

    def to_read_dict(self, db: Session, kind: str, row: Any) -> Dict[str, Any]:
        spec = self.spec(kind)
        domains = entity_domain_repo.get_domains_for_entity(db, entity_type=spec.entity_type, entity_id=row.id)
        tags: List[Dict[str, Any]] = []
        try:
            from src.controller.tags_manager import TagsManager
            for t in TagsManager().list_assigned_tags(db, entity_id=row.id, entity_type=spec.entity_type):
                tags.append(t.model_dump(mode="json") if hasattr(t, "model_dump") else dict(t))
        except Exception as e:  # pragma: no cover - best-effort
            logger.warning("Could not read tags for %s %s: %s", kind, row.id, e)
        out: Dict[str, Any] = {
            "id": row.id, "kind": kind, "entity_type": spec.entity_type, "uid": row.uid,
            "name": row.name, "description": row.description, "status": row.status,
            "allowed_transitions": list(TRANSITIONS.get(row.status, ())),
            "editable": row.status in EDITABLE_STATUSES,
            "version": row.version, "version_family_id": row.version_family_id,
            "parent_id": row.parent_id, "change_summary": row.change_summary,
            "draft_owner_id": row.draft_owner_id,
            "version_count": getattr(row, "_version_count", None),
            "owner_team_id": row.owner_team_id, "project_id": row.project_id,
            "maturity_level_order": row.maturity_level_order,
            "domains": [d.dict() if hasattr(d, "dict") else d for d in domains],
            "tags": tags,
            "created_by": row.created_by, "updated_by": row.updated_by,
            "submitted_by": row.submitted_by, "approved_by": row.approved_by,
            "created_at": row.created_at, "updated_at": row.updated_at,
        }
        if kind == KIND_POLICY:
            body = row.body or {}
            out.update({
                "policy_type": row.policy_type, "conflict": row.conflict,
                "access_grant_id": row.access_grant_id,
                "fulfilled_duties": row.fulfilled_duties or [],
                "subject_entity_type": row.subject_entity_type, "subject_entity_id": row.subject_entity_id,
                "subject_name": self._subject_name(db, row),
                "inherit_from": row.inherit_from or [], "rules": body,
                "rule_counts": {k: len(body.get(k) or []) for k in odrl.RULE_KINDS},
            })
        elif kind == KIND_TARGET:
            out.update({f: getattr(row, f) for f in TARGET_FIELDS})
            adapter = targets_mod.get_adapter(row.system or "")
            # Only allow-listed settings leave the server: rows saved before the allow-list may hold secrets.
            out["connection"] = adapter.public_connection(row.connection or {}) if adapter else {}
            out["system_label"] = adapter.label if adapter else row.system
            out["capabilities"] = sorted(adapter.capabilities) if adapter else []
            cached = getattr(row, "_tracked_grants", None)  # set in bulk by list views
            out["tracked_grants"] = cached if cached is not None else self.tracked_grants(db, row.key)
        else:
            out.update({"members": row.members or [], "refinement": row.refinement or []})
            out["used_by"] = [{"id": p.id, "name": p.name, "version": p.version, "status": p.status}
                              for p in self.policies_referencing(db, row.uid)]
        return out


def target_fields(data: Dict[str, Any], *, partial: bool, current_system: Optional[str] = None) -> Dict[str, Any]:
    """Validate + normalize the target fields present in ``data`` (all of them on create)."""
    out: Dict[str, Any] = {}
    if not partial or "key" in data:
        out["key"] = (data.get("key") or "").strip().lower()
    if not partial or "system" in data:
        system = (data.get("system") or "").strip()
        if not targets_mod.get_adapter(system):
            names = ", ".join(a.system for a in targets_mod.adapters())
            raise AccessPolicyError(f"Unknown system '{system}' (available: {names})", code="unknown_system",
                                    params={"system": system, "available": names})
        # A disabled experimental system only blocks creating a target: edits of an existing one still save.
        if problem := targets_mod.system_problem(system, check_enabled=not partial):
            raise AccessPolicyError(problem, code="system_disabled", params={"system": system})
        out["system"] = system
    if not partial or "connection" in data:
        out["connection"] = dict(data.get("connection") or {})
        adapter = targets_mod.get_adapter(out.get("system", current_system) or "")
        if adapter and (problems := adapter.connection_key_problems(out["connection"])):
            raise AccessPolicyError(str(problems[0]), code=problems[0].code, params=problems[0].params)
    if not partial or "scope" in data:
        out["scope"] = targets_mod.normalize_scope(data.get("scope"))
    if not partial or "delivery_modes" in data:
        out["delivery_modes"] = [m for m in dict.fromkeys(data.get("delivery_modes") or []) if m]
    if not partial or "reconcile_schedule" in data:
        out["reconcile_schedule"] = (data.get("reconcile_schedule") or "").strip() or None
    if not partial or "drift_policy" in data:
        out["drift_policy"] = data.get("drift_policy") or targets_mod.DRIFT_REPORT
    return out


def clean_members(members: Optional[List[str]]) -> List[str]:
    seen: List[str] = []
    for m in members or []:
        m = (m or "").strip()
        if m and m not in seen:
            seen.append(m)
    return seen
