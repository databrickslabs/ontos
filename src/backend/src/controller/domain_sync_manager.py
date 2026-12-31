"""
Domain Sync Manager.

Syncs data domains between Ontos and Unity Catalog in both directions (#761, #2180):

- **Import** (UC -> Ontos): read UC's flat domain list, rebuild its tree (up to five
  levels via ``parent_domain_id``), and create/link matching Ontos domains -- optionally
  under a chosen target root. The Ontos name of a domain is the last segment of its UC
  tag key (``Finance/Tax`` becomes ``Tax``). Idempotent: matches by ``uc_domain_id``
  first, then by name (reported when the Ontos domain has another parent). Names are
  claimed breadth-first, so a shallower domain keeps a shared name. Deeper levels, the
  default general domain and domains whose parent chain is broken or loops are reported
  as skipped.
- **Export** (Ontos -> UC): from a configurable anchor, map the anchor's children to UC
  root domains, their children to subdomains, and so on up to five levels; deeper
  domains are skipped and reported. Each domain gets its tag policy first (reused when
  it exists), then the domain, with tag key ``{parent tag}/{name}`` below the top level.
  Matches by ``uc_domain_id`` first, then by tag key; one UC domain links to one Ontos
  domain. Levels are counted in UC. A rename or a move in Ontos is not sent: the tag key
  and the parent are immutable, so the node is reported as "rename/move not propagated".
  After a permission refusal no further UC writes are tried.

Both directions offer a dry-run preview that writes nothing.

Domains are low-cardinality (tens), so this runs synchronously in the request. If
accounts prove large, the async run pattern from the Schema Importer
(``schema_import_runs_manager``) can be layered on later.
"""

from collections import deque
from typing import Dict, List, Optional, Set, Tuple
from uuid import UUID

from sqlalchemy.orm import Session

from src.common.logging import get_logger
from src.common.uc_domains_client import (
    MAX_DOMAIN_DEPTH,
    TAG_KEY_SEPARATOR,
    DomainPermissionError,
    UcDomain,
    UcDomainError,
    UcDomainsClient,
    child_tag_key,
    tag_key_depth,
)
from src.db_models.data_domains import DataDomain
from src.repositories.data_domain_repository import data_domain_repo
from src.models.domain_sync import (
    DomainSyncMessage,
    DomainSyncNode,
    DomainSyncPreview,
    DomainSyncResult,
    SyncAction,
    SyncDirection,
    reason_fields,
    sync_message,
)

logger = get_logger(__name__)


class DomainSyncError(Exception):
    """A request the sync refuses, with a code and params the client translates."""

    def __init__(self, code: str, status_code: int = 400, **params):
        _code, self.message, self.params = sync_message(code, **params)
        self.code = code
        self.status_code = status_code
        super().__init__(code)


class DomainSyncManager:
    """Bidirectional Ontos <-> UC domain sync (synchronous, with dry-run preview)."""

    def __init__(self, uc_client: UcDomainsClient):
        self._uc = uc_client

    # ==================================================================
    # Shared helpers
    # ==================================================================

    def _load_ontos(self, db: Session) -> List[DataDomain]:
        """Load all Ontos domains (low cardinality) for in-memory tree building."""
        return db.query(DataDomain).all()

    @staticmethod
    def _children_map(domains: List[DataDomain]) -> Dict[Optional[str], List[DataDomain]]:
        """Group domains by parent_id (None key = top-level)."""
        out: Dict[Optional[str], List[DataDomain]] = {}
        for d in domains:
            out.setdefault(d.parent_id, []).append(d)
        for kids in out.values():
            kids.sort(key=lambda d: (d.name or "").lower())
        return out

    @staticmethod
    def _uc_trees(uc_domains: List[UcDomain]):
        """Return (roots, children_by_parent_id) for a flat UC domain list."""
        roots = [d for d in uc_domains if not d.parent_domain_id]
        children: Dict[str, List[UcDomain]] = {}
        for d in uc_domains:
            if d.parent_domain_id:
                children.setdefault(d.parent_domain_id, []).append(d)
        roots.sort(key=lambda d: (d.name or "").lower())
        for kids in children.values():
            kids.sort(key=lambda d: (d.name or "").lower())
        return roots, children

    @staticmethod
    def _result(preview: DomainSyncPreview) -> DomainSyncResult:
        errors = [n for n in preview.nodes if n.action == SyncAction.ERROR]
        return DomainSyncResult(
            direction=preview.direction,
            created=preview.to_create,
            matched=preview.to_match,
            skipped=preview.to_skip,
            errors=len(errors),
            error_messages=[n.reason for n in errors if n.reason],
            nodes=preview.nodes,
        )

    @staticmethod
    def _preview(direction, nodes, warnings) -> DomainSyncPreview:
        return DomainSyncPreview(
            direction=direction,
            nodes=nodes,
            to_create=sum(1 for n in nodes if n.action == SyncAction.CREATE),
            to_match=sum(1 for n in nodes if n.action == SyncAction.MATCH),
            to_skip=sum(1 for n in nodes if n.action == SyncAction.SKIP),
            warnings=warnings,
        )

    # ==================================================================
    # Import: UC -> Ontos
    # ==================================================================

    def preview_import(self, db: Session, target_root_id: Optional[UUID]) -> DomainSyncPreview:
        return self._import(db, target_root_id, apply=False, user_id=None)

    def execute_import(self, db: Session, target_root_id: Optional[UUID], user_id: str) -> DomainSyncResult:
        return self._result(self._import(db, target_root_id, apply=True, user_id=user_id))

    def _import(self, db: Session, target_root_id, apply: bool, user_id: Optional[str]) -> DomainSyncPreview:
        uc_domains = self._uc.list_domains()
        roots, uc_children = self._uc_trees(uc_domains)
        live_ids = {d.domain_id for d in uc_domains}

        if apply:
            # The run adds parent links: same lock as a domain create or move (until commit)
            data_domain_repo.lock_hierarchy(db)
        ontos = self._load_ontos(db)
        by_uc_id = {d.uc_domain_id: d for d in ontos if d.uc_domain_id}
        by_name = {(d.name or "").lower(): d for d in ontos}
        # Ontos names are unique: lower-cased name -> UC domain that took it in this run.
        claimed: Dict[str, str] = {}

        target_root_str = str(target_root_id) if target_root_id else None
        nodes: List[DomainSyncNode] = []
        node_of: Dict[str, DomainSyncNode] = {}  # UC domain id -> its node
        warnings: List[DomainSyncMessage] = []
        visited: Set[str] = set()
        too_deep = [0]  # domains below the deepest level UC supports

        def emit(uc: UcDomain, node: DomainSyncNode) -> DomainSyncNode:
            nodes.append(node)
            node_of[uc.domain_id] = node
            return node

        def skip(uc: UcDomain, level: int, parent_name: Optional[str], code: str, params=None):
            emit(uc, DomainSyncNode(
                name=uc.name, level=level, action=SyncAction.SKIP,
                parent_name=parent_name, uc_domain_id=uc.domain_id, tag_key=uc.tag_key,
                **reason_fields(code, **(params or {})),
            ))

        def resolve(uc: UcDomain, parent_ontos: Optional[DataDomain], parent_name, level: int):
            """Match or create the Ontos domain for a UC domain. Returns
            ``(ontos_domain_or_None, ok)``; ``ok`` is False when the domain was skipped.
            ``parent_name`` is the UC parent's name, shown while the parent is only planned."""
            lower = (uc.name or "").lower()
            if parent_ontos is not None:
                parent_name = parent_ontos.name
            existing = by_uc_id.get(uc.domain_id)
            by_name_match = False
            if existing is None:
                # A name taken earlier in this run (shallower domains go first) is in use,
                # in a preview as on apply, whether or not an Ontos domain has it yet.
                # A candidate holds its name only through a link to a UC domain that still
                # exists: a stale link is replaced, as export does.
                candidate = by_name.get(lower)
                if claimed.get(lower, uc.domain_id) != uc.domain_id or (
                        candidate is not None
                        and candidate.uc_domain_id in live_ids
                        and candidate.uc_domain_id != uc.domain_id):
                    skip(uc, level, parent_name, "name_in_use", {"name": uc.name})
                    return None, False
                existing = candidate
                by_name_match = candidate is not None
            # The name taken is the one the Ontos domain keeps: a linked domain renamed in
            # Ontos holds that name, not the UC one.
            claimed[(existing.name or "").lower() if existing is not None else lower] = (
                uc.domain_id)
            parent_id = parent_ontos.id if parent_ontos else target_root_str

            if existing is not None:
                # Names are unique in Ontos, so a by-name match can sit anywhere in the
                # tree. It is linked where it is (a create would clash) and reported.
                # A parent still being planned (preview) has no Ontos domain yet.
                elsewhere = by_name_match and (
                    (level > 1 and parent_ontos is None) or existing.parent_id != parent_id)
                emit(uc, DomainSyncNode(
                    name=uc.name, level=level, action=SyncAction.MATCH,
                    parent_name=parent_name, ontos_id=UUID(existing.id),
                    uc_domain_id=uc.domain_id, tag_key=uc.tag_key,
                    **(reason_fields("name_matched_other_parent", name=existing.name)
                       if elsewhere else {}),
                ))
                if apply and existing.uc_domain_id != uc.domain_id:
                    existing.uc_domain_id = uc.domain_id  # new link, or a stale one replaced
                    db.add(existing)
                by_uc_id[uc.domain_id] = existing
                return existing, True

            # create
            node = emit(uc, DomainSyncNode(
                name=uc.name, level=level, action=SyncAction.CREATE,
                parent_name=parent_name, uc_domain_id=uc.domain_id, tag_key=uc.tag_key,
            ))
            if not apply:
                return None, True
            created = DataDomain(
                name=uc.name,
                description=uc.description,
                parent_id=parent_id,
                uc_domain_id=uc.domain_id,
                created_by=user_id or "system",
            )
            db.add(created)
            db.flush()
            db.refresh(created)
            # keep lookup maps current so a re-used name later in the run matches
            by_name[lower] = created
            by_uc_id[uc.domain_id] = created
            node.ontos_id = UUID(created.id)
            return created, True

        # Breadth-first, so a shallower domain claims its name before a deeper one with
        # the same last segment (root Tax before Finance/Tax), whatever the sort order.
        queue = deque((uc_root, None, None, 1, False) for uc_root in roots)
        while queue:
            uc, parent_ontos, parent_name, level, parent_skipped = queue.popleft()
            if uc.domain_id in visited:
                continue
            visited.add(uc.domain_id)
            ontos_dom, ok = None, False
            if level > MAX_DOMAIN_DEPTH:
                skip(uc, level, parent_name, "too_deep", {"level": level, "max": MAX_DOMAIN_DEPTH})
                too_deep[0] += 1
            elif uc.is_general:
                skip(uc, level, parent_name, "general_domain")
            elif parent_skipped:
                skip(uc, level, parent_name, "parent_skipped")
            else:
                ontos_dom, ok = resolve(uc, parent_ontos, parent_name, level)
            for child in uc_children.get(uc.domain_id, []):
                if child.domain_id not in visited:
                    queue.append((child, ontos_dom, uc.name, level + 1, not ok))

        # Domains no root reaches: a parent missing from the list, or a loop. The level
        # comes from the tag key, which holds every level above the domain.
        by_id = {d.domain_id: d for d in uc_domains}
        for uc in uc_domains:
            if uc.domain_id in visited:
                continue
            parent = by_id.get(uc.parent_domain_id)
            code = "parent_loop" if self._in_parent_loop(uc, by_id) else "parent_unreachable"
            skip(uc, max(2, tag_key_depth(uc.tag_key)), parent.name if parent else None, code)

        if too_deep[0]:
            warnings.append(DomainSyncMessage.of(
                "too_deep_summary", total=too_deep[0], max=MAX_DOMAIN_DEPTH))
        if apply:
            db.commit()

        return self._preview(
            SyncDirection.IMPORT_FROM_UC, self._tree_order(nodes, node_of, roots, uc_children),
            warnings)

    @staticmethod
    def _in_parent_loop(uc: UcDomain, by_id: Dict[str, UcDomain]) -> bool:
        """True when the parent chain of ``uc`` comes back to a domain it already passed."""
        seen: Set[str] = set()
        cur: Optional[UcDomain] = uc
        while cur is not None and cur.parent_domain_id:
            if cur.domain_id in seen:
                return True
            seen.add(cur.domain_id)
            cur = by_id.get(cur.parent_domain_id)
        return False

    @staticmethod
    def _tree_order(nodes, node_of, roots, uc_children) -> List[DomainSyncNode]:
        """The nodes in tree order (each domain right above its subdomains), as the page
        shows them; the domains no root reaches come last, in list order."""
        ordered: List[DomainSyncNode] = []
        seen: Set[str] = set()
        stack = list(reversed(roots))
        while stack:
            uc = stack.pop()
            if uc.domain_id in seen or uc.domain_id not in node_of:
                continue
            seen.add(uc.domain_id)
            ordered.append(node_of[uc.domain_id])
            stack.extend(reversed(uc_children.get(uc.domain_id, [])))
        placed = {id(n) for n in ordered}
        return ordered + [n for n in nodes if id(n) not in placed]

    # ==================================================================
    # Export: Ontos -> UC
    # ==================================================================

    def preview_export(self, db: Session, anchor_domain_id: Optional[UUID]) -> DomainSyncPreview:
        return self._export(db, anchor_domain_id, apply=False)

    def execute_export(self, db: Session, anchor_domain_id: Optional[UUID], user_id: str) -> DomainSyncResult:
        return self._result(self._export(db, anchor_domain_id, apply=True))

    def _export(self, db: Session, anchor_domain_id, apply: bool) -> DomainSyncPreview:
        ontos = self._load_ontos(db)
        children_of = self._children_map(ontos)
        by_id = {d.id: d for d in ontos}

        anchor_str = str(anchor_domain_id) if anchor_domain_id else None
        if anchor_str and anchor_str not in by_id:
            raise DomainSyncError("anchor_not_found", 400)

        # Level-1 export set = children of the anchor (or top-level domains if no anchor).
        level1 = children_of.get(anchor_str, [])

        # Existing UC domains for idempotent matching.
        uc_domains = self._uc.list_domains()
        uc_by_id = {d.domain_id: d for d in uc_domains}
        uc_by_tag = {(d.tag_key or "").lower(): d for d in uc_domains if d.tag_key}

        nodes: List[DomainSyncNode] = []
        warnings: List[DomainSyncMessage] = []
        too_deep = [0]  # domains below the deepest level UC supports
        denied = [False]  # UC refused a write for lack of permission: stop calling it

        # Each domain once: a loop stored by an older version ends the walk
        # instead of recursing until the stack runs out.
        visited = set()

        def flatten(dom: DataDomain, level: int):
            if dom.id in visited:
                return
            visited.add(dom.id)
            yield dom, level
            for child in children_of.get(dom.id, []):
                yield from flatten(child, level + 1)

        # Order: all level-1 first, then level-2, ... so a UC parent (and its tag policy)
        # exists before its subdomains on apply.
        planned = []  # (dom, level)
        for l1 in level1:
            planned.extend(list(flatten(l1, 1)))
        planned.sort(key=lambda t: (t[1], (t[0].name or "").lower()))

        # Ontos domain id -> (UC domain id or None while previewing, UC tag key) of every
        # domain a child can hang under; ``unplaced`` -> the action that kept a domain out.
        placed: Dict[str, Tuple[Optional[str], str]] = {}
        unplaced: Dict[str, Tuple[SyncAction, str]] = {}
        # UC domain id -> the Ontos domain that holds it: stored links first (by name, the
        # order of the run), then each tag key match. One UC domain, one Ontos domain.
        owner: Dict[str, DataDomain] = {}
        for d in sorted(ontos, key=lambda d: (d.name or "").lower()):
            if d.uc_domain_id in uc_by_id:
                owner.setdefault(d.uc_domain_id, d)

        for dom, level in planned:
            parent = by_id.get(dom.parent_id) if level > 1 else None
            parent_name = parent.name if parent else None
            # The UC level, not the Ontos one: a matched parent can sit deeper in UC than
            # in Ontos. Its tag key holds every level above it.
            parent_placed = parent is not None and parent.id in placed
            node_level = tag_key_depth(placed[parent.id][1]) + 1 if parent_placed else level

            def add(action, code=None, **kw):
                params = kw.pop("params", {})
                node = DomainSyncNode(
                    name=dom.name, level=node_level, action=action, parent_name=parent_name,
                    ontos_id=UUID(dom.id),
                    **(reason_fields(code, **params) if code else {}), **kw,
                )
                nodes.append(node)
                if action in (SyncAction.SKIP, SyncAction.ERROR):
                    unplaced[dom.id] = (action, code or "")
                return node

            # A domain linked to a UC domain is placed by that link, wherever its Ontos
            # parent sits; only one that has to be created needs room below the parent.
            linked = uc_by_id.get(dom.uc_domain_id) if dom.uc_domain_id else None
            if node_level > MAX_DOMAIN_DEPTH and linked is None:
                add(SyncAction.SKIP, "too_deep",
                    params={"level": node_level, "max": MAX_DOMAIN_DEPTH})
                too_deep[0] += 1
                continue

            parent_tag = None
            parent_uc_id = None
            if level > 1:
                if not parent_placed:
                    p_action, p_code = unplaced.get(
                        parent.id if parent else "", (SyncAction.ERROR, ""))
                    if p_code == "general_domain":
                        add(SyncAction.SKIP, "general_domain_parent")
                    elif p_action == SyncAction.SKIP:
                        add(SyncAction.SKIP, "parent_skipped")
                    else:
                        # Parent errored (or is not part of this run): cannot attach.
                        add(SyncAction.ERROR, "parent_unavailable")
                    continue
                parent_uc_id, parent_tag = placed[parent.id]

            key = child_tag_key(parent_tag, dom.name)

            # Match an existing UC domain: by stored uc_domain_id, else by full tag key.
            # Only a new tag key needs a name without '/': a linked domain renamed to
            # one still matches by its id (and is reported as a rename).
            match = linked
            if match is None:
                if TAG_KEY_SEPARATOR in (dom.name or ""):
                    add(SyncAction.SKIP, "name_has_separator", params={"name": dom.name})
                    continue
                match = uc_by_tag.get(key.lower())

            if match is not None:
                if match.is_general:
                    add(SyncAction.SKIP, "general_domain", uc_domain_id=match.domain_id,
                        tag_key=match.tag_key)
                    continue
                holder = owner.setdefault(match.domain_id, dom)
                if holder is not dom:
                    add(SyncAction.SKIP, "uc_domain_taken",
                        params={"tag_key": match.tag_key, "name": holder.name},
                        uc_domain_id=match.domain_id, tag_key=match.tag_key)
                    continue
                # Tag keys match without case, so names are compared the same way.
                renamed = (match.name or "").lower() != (dom.name or "").lower()
                # A UC parent can't change either: a domain moved in Ontos stays in place.
                # (Under a parent still being planned, the UC parent is a new domain.)
                moved = (match.parent_domain_id or None) != parent_uc_id
                node_level = tag_key_depth(match.tag_key)
                code = None
                if renamed:
                    code = "rename_not_propagated"
                elif moved:
                    code = "move_not_propagated"
                node = add(
                    SyncAction.MATCH, code,
                    params={"uc_name": match.name, "name": dom.name, "tag_key": match.tag_key},
                    uc_domain_id=match.domain_id, tag_key=match.tag_key,
                )
                placed[dom.id] = (match.domain_id, match.tag_key or key)
                if apply and dom.uc_domain_id != match.domain_id:
                    dom.uc_domain_id = match.domain_id  # new link, or a stale one replaced
                    db.add(dom)
                continue

            # create on UC: tag policy first, then the domain
            node = add(SyncAction.CREATE, tag_key=key)
            if not apply:
                placed[dom.id] = (None, key)
                continue
            if denied[0]:
                # The app identity may not create domains: one refusal stands for the rest
                self._fail(node, dom, "domain_permission_denied", {}, unplaced)
                continue
            try:
                self._uc.ensure_tag_policy(key)
                created = self._uc.create_domain(
                    dom.name,
                    parent_domain_id=parent_uc_id,
                    description=dom.description,
                    tag_key=key,
                )
            except UcDomainError as exc:
                self._fail(node, dom, exc.code, exc.params, unplaced)
                logger.error("Failed to create UC domain '%s': %s", key, exc.code)
                continue
            except DomainPermissionError:
                self._fail(node, dom, "domain_permission_denied", {}, unplaced)
                logger.error("Not allowed to create UC domain '%s'; no more are tried", key)
                denied[0] = True
                continue
            except Exception:  # noqa: BLE001
                self._fail(node, dom, "uc_domain_failed", {}, unplaced)
                logger.error("Failed to create UC domain '%s'", key, exc_info=True)
                continue
            node.uc_domain_id = created.domain_id
            dom.uc_domain_id = created.domain_id
            db.add(dom)
            placed[dom.id] = (created.domain_id, created.tag_key or key)

        if too_deep[0]:
            warnings.append(DomainSyncMessage.of(
                "too_deep_summary", total=too_deep[0], max=MAX_DOMAIN_DEPTH))
        if apply:
            db.commit()

        return self._preview(SyncDirection.EXPORT_TO_UC, nodes, warnings)

    @staticmethod
    def _fail(node: DomainSyncNode, dom, code: str, params, unplaced) -> None:
        node.action = SyncAction.ERROR
        for k, v in reason_fields(code, **params).items():
            setattr(node, k, v)
        unplaced[dom.id] = (SyncAction.ERROR, code)
