"""Repositories for the Authority Resolution feature (CRUDBase-backed)."""
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.common.repository import CRUDBase
from src.db_models.authority_resolution import (
    AuthorityRelationDb,
    AuthorityAffirmationDb,
    AuthorityCriterionDb,
    AuthorityDecisionDb,
    AuthorityDnaRunDb,
    AuthorityResourceRefDb,
    AuthorityPrerequisiteDb,
)


class AuthorityRelationRepository(CRUDBase[AuthorityRelationDb, Dict[str, Any], Dict[str, Any]]):
    def __init__(self):
        super().__init__(AuthorityRelationDb)

    def list_versions_for_families(self, db: Session, *, family_ids: List[str]) -> List[AuthorityRelationDb]:
        """Every version of these families in one query, newest first (the list's ``editable``, #1294)."""
        if not family_ids:
            return []
        stmt = (
            select(AuthorityRelationDb)
            .where(AuthorityRelationDb.version_family_id.in_(list(family_ids)))
            .order_by(AuthorityRelationDb.created_at.desc())
        )
        return list(db.execute(stmt).scalars().all())

    def family_slugs(self, db: Session, *, family_ids: List[str]) -> Dict[str, str]:
        """``{family id: slug}`` for the families in ``family_ids``, one query (the list view)."""
        if not family_ids:
            return {}
        rows = db.execute(
            select(AuthorityRelationDb.version_family_id, AuthorityRelationDb.slug)
            .where(AuthorityRelationDb.version_family_id.in_(list(family_ids)), AuthorityRelationDb.slug.isnot(None))
        ).all()
        found: Dict[str, str] = {}
        for family_id, slug in rows:
            found.setdefault(family_id, slug)
        return found

    def list_all(self, db: Session) -> List[AuthorityRelationDb]:
        stmt = select(AuthorityRelationDb).order_by(AuthorityRelationDb.updated_at.desc())
        return list(db.execute(stmt).scalars().all())

    def list_by_ids(self, db: Session, ids: List[str]) -> List[AuthorityRelationDb]:
        if not ids:
            return []
        stmt = (
            select(AuthorityRelationDb)
            .where(AuthorityRelationDb.id.in_(ids))
            .order_by(AuthorityRelationDb.updated_at.desc())
        )
        return list(db.execute(stmt).scalars().all())

    def get_by_slug(self, db: Session, slug: str) -> Optional[AuthorityRelationDb]:
        stmt = select(AuthorityRelationDb).where(AuthorityRelationDb.slug == slug)
        return db.execute(stmt).scalars().first()

    def get_family_versions(self, db: Session, *, family_id: str) -> List[AuthorityRelationDb]:
        """Every version in a family (grouped by ``version_family_id``), newest first."""
        stmt = (
            select(AuthorityRelationDb)
            .where(AuthorityRelationDb.version_family_id == family_id)
            .order_by(AuthorityRelationDb.created_at.desc())
        )
        return list(db.execute(stmt).scalars().all())


class AuthorityAffirmationRepository(CRUDBase[AuthorityAffirmationDb, Dict[str, Any], Dict[str, Any]]):
    def __init__(self):
        super().__init__(AuthorityAffirmationDb)

    def list_for_relations(self, db: Session, *, relation_ids: List[str]) -> List[AuthorityAffirmationDb]:
        """The rows of several versions in one query (list views, #1294); ordered as ``list_for_relation``."""
        if not relation_ids:
            return []
        stmt = (
            select(AuthorityAffirmationDb)
            .where(AuthorityAffirmationDb.relation_id.in_(list(relation_ids)))
            .order_by(AuthorityAffirmationDb.sort_order.asc())
        )
        return list(db.execute(stmt).scalars().all())

    def list_for_relation(self, db: Session, *, relation_id: str) -> List[AuthorityAffirmationDb]:
        stmt = (
            select(AuthorityAffirmationDb)
            .where(AuthorityAffirmationDb.relation_id == relation_id)
            .order_by(AuthorityAffirmationDb.sort_order.asc())
        )
        return list(db.execute(stmt).scalars().all())

    def delete_for_relation(self, db: Session, *, relation_id: str) -> int:
        deleted = (
            db.query(AuthorityAffirmationDb)
            .filter(AuthorityAffirmationDb.relation_id == relation_id)
            .delete(synchronize_session=False)
        )
        return deleted


class AuthorityCriterionRepository(CRUDBase[AuthorityCriterionDb, Dict[str, Any], Dict[str, Any]]):
    def __init__(self):
        super().__init__(AuthorityCriterionDb)

    def list_for_relations(self, db: Session, *, relation_ids: List[str]) -> List[AuthorityCriterionDb]:
        """The rows of several versions in one query (list views, #1294); ordered as ``list_for_relation``."""
        if not relation_ids:
            return []
        stmt = (
            select(AuthorityCriterionDb)
            .where(AuthorityCriterionDb.relation_id.in_(list(relation_ids)))
            .order_by(AuthorityCriterionDb.display_order.asc())
        )
        return list(db.execute(stmt).scalars().all())

    def list_for_relation(self, db: Session, *, relation_id: str) -> List[AuthorityCriterionDb]:
        stmt = (
            select(AuthorityCriterionDb)
            .where(AuthorityCriterionDb.relation_id == relation_id)
            .order_by(AuthorityCriterionDb.display_order.asc())
        )
        return list(db.execute(stmt).scalars().all())

    def delete_for_relation(self, db: Session, *, relation_id: str) -> int:
        return (
            db.query(AuthorityCriterionDb)
            .filter(AuthorityCriterionDb.relation_id == relation_id)
            .delete(synchronize_session=False)
        )


class AuthorityDnaRunRepository(CRUDBase[AuthorityDnaRunDb, Dict[str, Any], Dict[str, Any]]):
    def __init__(self):
        super().__init__(AuthorityDnaRunDb)

    def list_for_relations(self, db: Session, *, relation_ids: List[str]) -> List[AuthorityDnaRunDb]:
        """The rows of several versions in one query (list views, #1294); ordered as ``list_for_relation``."""
        if not relation_ids:
            return []
        stmt = (
            select(AuthorityDnaRunDb)
            .where(AuthorityDnaRunDb.relation_id.in_(list(relation_ids)))
            .order_by(AuthorityDnaRunDb.started_at.desc())
        )
        return list(db.execute(stmt).scalars().all())

    def list_for_relation(self, db: Session, *, relation_id: str, limit: int = 50) -> List[AuthorityDnaRunDb]:
        stmt = (
            select(AuthorityDnaRunDb)
            .where(AuthorityDnaRunDb.relation_id == relation_id)
            .order_by(AuthorityDnaRunDb.started_at.desc())
            .limit(limit)
        )
        return list(db.execute(stmt).scalars().all())


def _tree_order(pairs: List[Tuple[str, Optional[str]]]) -> List[str]:
    """The ids of one case in chain order, from ``(id, parent_id)`` pairs given oldest first.

    Every parent comes before its children; roots and siblings keep the order the pairs were given in
    (``created_at`` then ``id``). The order is by the tree, not by ``created_at`` alone: a recorded resolve
    writes its top row and the prerequisite rows under it in one go, so their timestamps can tie.
    A row whose parent is not in the case is a root. A walk uses an explicit stack, not recursion: a
    chain of decisions can be longer than the recursion limit.
    """
    in_case = {row_id for row_id, _ in pairs}
    children: Dict[Optional[str], List[str]] = {}
    for row_id, parent_id in pairs:
        parent = parent_id if parent_id in in_case else None
        children.setdefault(parent, []).append(row_id)
    # Each row has one parent, so it is pushed once, and a parent is popped before its children.
    ordered: List[str] = []
    stack: List[str] = list(reversed(children.get(None, [])))
    while stack:
        row_id = stack.pop()
        ordered.append(row_id)
        stack.extend(reversed(children.get(row_id, [])))
    # Unreachable only if a parent cycle existed; keep such rows rather than drop them.
    placed = set(ordered)
    ordered.extend(row_id for row_id, _ in pairs if row_id not in placed)
    return ordered


class AuthorityDecisionRepository(CRUDBase[AuthorityDecisionDb, Dict[str, Any], Dict[str, Any]]):
    def __init__(self):
        super().__init__(AuthorityDecisionDb)

    def list_for_relation(
        self, db: Session, *, relation_id: str, source: Optional[str] = None, limit: int = 200
    ) -> List[AuthorityDecisionDb]:
        stmt = select(AuthorityDecisionDb).where(AuthorityDecisionDb.relation_id == relation_id)
        if source:
            stmt = stmt.where(AuthorityDecisionDb.source == source)
        stmt = stmt.order_by(AuthorityDecisionDb.created_at.desc()).limit(limit)
        return list(db.execute(stmt).scalars().all())

    def list_for_case(self, db: Session, *, case_id: str) -> List[AuthorityDecisionDb]:
        """The decisions of one case, across Authority Relations, as a tree walked top down (see ``_tree_order``)."""
        rows = list(db.execute(
            select(AuthorityDecisionDb)
            .where(AuthorityDecisionDb.case_id == case_id)
            .order_by(AuthorityDecisionDb.created_at.asc(), AuthorityDecisionDb.id.asc())
        ).scalars().all())
        by_id = {row.id: row for row in rows}
        return [by_id[i] for i in _tree_order([(row.id, row.parent_decision_id) for row in rows])]

    def case_chain_ids(self, db: Session, *, case_id: str) -> List[str]:
        """The ids of one case in chain order, read from the id and parent columns only (see ``_tree_order``)."""
        pairs = db.execute(
            select(AuthorityDecisionDb.id, AuthorityDecisionDb.parent_decision_id)
            .where(AuthorityDecisionDb.case_id == case_id)
            .order_by(AuthorityDecisionDb.created_at.asc(), AuthorityDecisionDb.id.asc())
        ).all()
        return _tree_order([(row.id, row.parent_decision_id) for row in pairs])

    def list_by_ids(self, db: Session, *, ids: List[str]) -> List[AuthorityDecisionDb]:
        """The full rows for ``ids``, in the order given; an id with no row is left out."""
        rows = {row.id: row for row in db.execute(
            select(AuthorityDecisionDb).where(AuthorityDecisionDb.id.in_(ids))
        ).scalars().all()}
        return [rows[i] for i in ids if i in rows]


class AuthorityResourceRefRepository(CRUDBase[AuthorityResourceRefDb, Dict[str, Any], Dict[str, Any]]):
    def __init__(self):
        super().__init__(AuthorityResourceRefDb)

    def list_for_relations(self, db: Session, *, relation_ids: List[str]) -> List[AuthorityResourceRefDb]:
        """The rows of several versions in one query (list views, #1294); ordered as ``list_for_relation``."""
        if not relation_ids:
            return []
        stmt = (
            select(AuthorityResourceRefDb)
            .where(AuthorityResourceRefDb.relation_id.in_(list(relation_ids)))
            .order_by(AuthorityResourceRefDb.field_path)
        )
        return list(db.execute(stmt).scalars().all())

    def list_for_relation(self, db: Session, *, relation_id: str) -> List[AuthorityResourceRefDb]:
        stmt = (
            select(AuthorityResourceRefDb)
            .where(AuthorityResourceRefDb.relation_id == relation_id)
            .order_by(AuthorityResourceRefDb.field_path)
        )
        return list(db.execute(stmt).scalars().all())

    def get_field(
        self, db: Session, *, relation_id: str, field_path: str,
    ) -> Optional[AuthorityResourceRefDb]:
        stmt = select(AuthorityResourceRefDb).where(
            AuthorityResourceRefDb.relation_id == relation_id,
            AuthorityResourceRefDb.field_path == field_path,
        )
        return db.execute(stmt).scalars().first()

    def delete_for_relation(self, db: Session, *, relation_id: str) -> int:
        """Drop every ref row owned by this AR.

        The manager calls this before re-creating rows on save, giving
        replace-on-write semantics identical to ``_replace_criteria`` /
        ``_replace_prerequisites``. Returns the number of rows removed.
        """
        return (
            db.query(AuthorityResourceRefDb)
            .filter(AuthorityResourceRefDb.relation_id == relation_id)
            .delete(synchronize_session=False)
        )


class AuthorityPrerequisiteRepository(CRUDBase[AuthorityPrerequisiteDb, Dict[str, Any], Dict[str, Any]]):
    def __init__(self):
        super().__init__(AuthorityPrerequisiteDb)

    def list_for_relations(self, db: Session, *, relation_ids: List[str]) -> List[AuthorityPrerequisiteDb]:
        """The rows of several versions in one query (list views, #1294); ordered as ``list_for_relation``."""
        if not relation_ids:
            return []
        stmt = (
            select(AuthorityPrerequisiteDb)
            .where(AuthorityPrerequisiteDb.relation_id.in_(list(relation_ids)))
            .order_by(AuthorityPrerequisiteDb.display_order, AuthorityPrerequisiteDb.prerequisite_family_slug)
        )
        return list(db.execute(stmt).scalars().all())

    def list_for_relation(self, db: Session, *, relation_id: str) -> List[AuthorityPrerequisiteDb]:
        """The edges this AR version requires, in the author's display order (the resolver walks them in that sequence)."""
        stmt = (
            select(AuthorityPrerequisiteDb)
            .where(AuthorityPrerequisiteDb.relation_id == relation_id)
            .order_by(AuthorityPrerequisiteDb.display_order, AuthorityPrerequisiteDb.prerequisite_family_slug)
        )
        return list(db.execute(stmt).scalars().all())

    def delete_for_relation(self, db: Session, *, relation_id: str) -> int:
        """Drop the edges one version owns. Replace-on-write, like the other child rows."""
        return (
            db.query(AuthorityPrerequisiteDb)
            .filter(AuthorityPrerequisiteDb.relation_id == relation_id)
            .delete(synchronize_session=False)
        )

    def list_dependents(
        self, db: Session, *, prerequisite_family_slug: str,
    ) -> List[AuthorityPrerequisiteDb]:
        """Edges (from any version) that require the given family slug. Used to refuse
        deleting the last version of a family others depend on, and by the cycle check."""
        stmt = (
            select(AuthorityPrerequisiteDb)
            .where(AuthorityPrerequisiteDb.prerequisite_family_slug == prerequisite_family_slug)
            .order_by(AuthorityPrerequisiteDb.relation_id)
        )
        return list(db.execute(stmt).scalars().all())


authority_relation_repo = AuthorityRelationRepository()
authority_affirmation_repo = AuthorityAffirmationRepository()
authority_criterion_repo = AuthorityCriterionRepository()
authority_dna_run_repo = AuthorityDnaRunRepository()
authority_decision_repo = AuthorityDecisionRepository()
authority_resource_ref_repo = AuthorityResourceRefRepository()
authority_prerequisite_repo = AuthorityPrerequisiteRepository()
