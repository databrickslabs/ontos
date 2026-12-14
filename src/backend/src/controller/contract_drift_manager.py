"""Contract drift detection and adoption.

Detects when an external catalog's schema has drifted from the data contract
that governs it, surfaces the diff through an Asset Review, and adopts an
approved change as either a new contract version (semver-bumped) or an in-place
update.

Deterministic only: the diff and the suggested semver bump come from
``ContractChangeAnalyzer`` (via ``DataContractsManager.compare_contracts``); no
LLM is involved. The in-place-vs-new-version choice is driven by the diff
severity — a breaking change forces a new version.

See docs/plans/nebw-contract-drift.md.
"""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from sqlalchemy.orm import Session

from src.db_models.entity_relationships import EntityRelationshipDb
from src.repositories.data_contracts_repository import data_contract_repo
from src.common.errors import ConflictError, NotFoundError
from src.common.logging import get_logger

logger = get_logger(__name__)

# Relationship type that links a physical table asset to the contract it
# implements (Table --implementsContract--> DataContract). governedBy links a
# Dataset, not a table, so it does not name a schema to compare.
_CONTRACT_ASSET_REL_TYPE = "implementsContract"

# Title prefix of the Asset Reviews opened from detected drift (used to dedup).
_DRIFT_REVIEW_TITLE = "Schema drift"


class DriftAdoptionMode:
    NEW_VERSION = "new_version"
    IN_PLACE = "in_place"


class ContractDriftManager:
    """Detects contract/catalog schema drift and adopts approved changes."""

    def __init__(self, contracts_manager, connections_manager=None, asset_reviews_manager=None):
        self._contracts = contracts_manager
        self._connections = connections_manager
        self._reviews = asset_reviews_manager

    # ------------------------------------------------------------------
    # Asset resolution
    # ------------------------------------------------------------------

    def find_linked_asset(self, db: Session, contract_id: str) -> Optional[Tuple[str, Optional[str]]]:
        """``(fqn, schema_object_id)`` of a table that implements the contract.

        The oldest link wins, so the choice is stable; the link's
        ``schema_object_id`` names the schema object it implements. For a
        contract with several tables, callers should pass the asset FQN.
        """
        from src.repositories.assets_repository import asset_repo

        links = (
            db.query(EntityRelationshipDb)
            .filter(
                EntityRelationshipDb.target_id == contract_id,
                EntityRelationshipDb.target_type == "DataContract",
                EntityRelationshipDb.relationship_type == _CONTRACT_ASSET_REL_TYPE,
            )
            .order_by(EntityRelationshipDb.created_at, EntityRelationshipDb.id)
            .all()
        )
        for rel in links:
            asset = asset_repo.get(db, rel.source_id)
            fqn = asset and (asset.location or asset.name)
            if fqn:
                return fqn, (rel.properties or {}).get("schema_object_id")
        return None

    def find_linked_asset_fqn(self, db: Session, contract_id: str) -> Optional[str]:
        """The FQN of a table that implements the contract (see ``find_linked_asset``)."""
        found = self.find_linked_asset(db, contract_id)
        return found[0] if found else None

    def resolve_asset(
        self, db: Session, contract_id: str, asset_fqn: Optional[str]
    ) -> Optional[Tuple[str, Optional[str]]]:
        """The asset to compare: the caller's FQN, else the linked table."""
        if asset_fqn:
            linked = self.find_linked_asset(db, contract_id)
            return asset_fqn, (linked[1] if linked and linked[0].lower() == asset_fqn.lower() else None)
        return self.find_linked_asset(db, contract_id)

    # ------------------------------------------------------------------
    # Drift detection
    # ------------------------------------------------------------------

    def analyze_contract_drift(
        self,
        db: Session,
        contract_id: str,
        schema_info: Any,
        asset_fqn: Optional[str] = None,
        schema_object_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Compare a contract against a live asset ``SchemaInfo``.

        Returns the compare_contracts result dict (version_bump, breaking/feature/
        fix lists, schema_changes, summary) plus ``schema_object``, the compared
        object. Physical type and primary key changes, which the analyzer does not
        compare, are added as fixes (at least a patch). ``version_bump == "none"``
        means no drift.
        """
        contract = data_contract_repo.get_with_all(db, id=contract_id)
        if not contract:
            raise NotFoundError(f"Contract not found: {contract_id}")
        target = self._contracts.resolve_drift_target(db, contract_id, asset_fqn, schema_object_id)

        current = self._contracts.build_odcs_from_db(contract, db)
        candidate = self._contracts.build_candidate_odcs_from_schema_info(
            contract, schema_info, db, target_object_name=target.name
        )
        analysis = self._contracts.compare_contracts(current, candidate)

        extra = self._contracts.catalog_field_drift(db, target, schema_info, contract.api_version)
        if extra:
            analysis["fixes"] = list(analysis.get("fixes") or []) + extra
            if analysis.get("version_bump", "none") == "none":
                analysis["version_bump"] = "patch"
                analysis["change_type"] = "fix"
                analysis["summary"] = "; ".join(extra)
        analysis["schema_object"] = target.name
        return analysis

    # ------------------------------------------------------------------
    # Review creation from detected drift
    # ------------------------------------------------------------------

    # Review statuses that are still "open" (a new drift review would be a dup).
    _OPEN_REVIEW_STATUSES = ("queued", "in_review", "needs_review")

    def _has_open_drift_review(self, db: Session, contract_id: str, asset_fqn: str) -> bool:
        """Whether a drift review for this contract and asset is still open.

        Other open reviews of the asset (a certification, say) do not count.
        """
        from src.db_models.data_asset_reviews import DataAssetReviewRequestDb, ReviewedAssetDb

        exists = (
            db.query(ReviewedAssetDb.id)
            .join(DataAssetReviewRequestDb, ReviewedAssetDb.review_request_id == DataAssetReviewRequestDb.id)
            .filter(
                ReviewedAssetDb.asset_fqn == asset_fqn,
                DataAssetReviewRequestDb.status.in_(self._OPEN_REVIEW_STATUSES),
                DataAssetReviewRequestDb.title.like(f"{_DRIFT_REVIEW_TITLE}:%"),
                DataAssetReviewRequestDb.notes.like(f"%contract {contract_id}.%"),
            )
            .first()
        )
        return exists is not None

    def create_drift_review(
        self,
        db: Session,
        contract_id: str,
        asset_fqn: str,
        analysis: Dict[str, Any],
        reviewer_email: str,
        requester_email: str,
    ) -> Dict[str, Any]:
        """Create an Asset Review for detected drift, unless one is already open.

        Returns ``{"review_id": ..., "reason": ...}``: the new review's id, or
        None with the reason (an open drift review exists, or no reviews manager
        is wired).
        """
        if self._reviews is None:
            logger.warning("No asset_reviews_manager configured; skipping drift review creation")
            return {"review_id": None, "reason": "Asset reviews are not available"}
        if self._has_open_drift_review(db, contract_id, asset_fqn):
            logger.info("Open drift review already exists for %s; skipping", asset_fqn)
            return {"review_id": None, "reason": "An open drift review already exists for this asset"}

        from src.models.data_asset_reviews import DataAssetReviewRequestCreate

        bump = analysis.get("version_bump", "patch")
        summary = analysis.get("summary") or "Schema drift detected"
        notes_lines = [
            f"Automated drift review for contract {contract_id}.",
            f"Suggested version bump: {bump}.",
            summary,
        ]
        for label, key in (("Breaking", "breaking_changes"), ("Features", "new_features"), ("Fixes", "fixes")):
            items = analysis.get(key) or []
            if items:
                notes_lines.append(f"{label}: " + "; ".join(items))

        suffix = f" ({bump})"
        title = f"{_DRIFT_REVIEW_TITLE}: {asset_fqn}"
        # DataAssetReviewRequestCreate.title is capped at 200 characters.
        title = title[: 200 - len(suffix)] + suffix
        request = DataAssetReviewRequestCreate(
            requester_email=requester_email,
            reviewer_email=reviewer_email,
            asset_fqns=[asset_fqn],
            title=title,
            notes="\n".join(notes_lines),
        )
        created = self._reviews.create_review_request(request, db=db)
        return {"review_id": getattr(created, "id", None), "reason": None}

    # ------------------------------------------------------------------
    # Adoption
    # ------------------------------------------------------------------

    def _resolve_bump(self, analysis: Dict[str, Any], bump_override: Optional[str]) -> str:
        """Resolve the effective semver bump, honoring a valid override.

        The override may not *lower* severity below what the diff requires: if the
        diff is breaking (major), the bump stays major regardless of override.
        """
        suggested = analysis.get("version_bump") or "patch"
        if suggested == "none":
            suggested = "patch"
        if not bump_override:
            return suggested
        if bump_override not in ("major", "minor", "patch"):
            raise ConflictError(f"Invalid version bump: {bump_override}")
        rank = {"patch": 0, "minor": 1, "major": 2}
        # Never adopt below the severity the diff requires.
        if rank[bump_override] < rank[suggested]:
            raise ConflictError(
                f"Requested bump '{bump_override}' is weaker than the required '{suggested}'"
            )
        return bump_override

    def _discard_clone(self, db: Session, clone_id: str) -> None:
        """Remove a new version whose drift could not be applied.

        The clone is committed before the drift is applied, so a failure would
        otherwise leave a version with the old schema behind.
        """
        try:
            db.rollback()
            clone = data_contract_repo.get(db, id=clone_id)
            if clone is not None:
                db.delete(clone)
                db.commit()
        except Exception:
            logger.exception("Could not discard clone %s after a failed drift adoption", clone_id)
            db.rollback()

    def adopt_drift(
        self,
        db: Session,
        contract_id: str,
        schema_info: Any,
        mode: str,
        bump_override: Optional[str] = None,
        current_user: Optional[str] = None,
        asset_fqn: Optional[str] = None,
        schema_object_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Adopt drifted schema into the contract.

        - ``new_version``: clone the contract to a bumped version, then apply the
          drifted schema to the clone (status draft).
        - ``in_place``: apply the drifted schema to the existing contract and bump
          its version. Rejected when the diff is breaking (major) — breaking
          changes must go to a new version so existing consumers are not silently
          broken — and when the contract's lifecycle stage requires versioning
          (past draft), the same rule the contract update route applies.

        Either way the drift is applied to the existing property rows of the
        compared schema object, so curated property metadata and everything keyed
        by property id is kept. The changed contract is reindexed for search.
        """
        contract = data_contract_repo.get_with_all(db, id=contract_id)
        if not contract:
            raise NotFoundError(f"Contract not found: {contract_id}")

        analysis = self.analyze_contract_drift(
            db, contract_id, schema_info, asset_fqn=asset_fqn, schema_object_id=schema_object_id
        )
        if analysis.get("version_bump", "none") == "none":
            raise ConflictError("No drift detected; nothing to adopt.")
        target_name = analysis["schema_object"]

        is_breaking = analysis.get("change_type") == "breaking" or analysis.get("version_bump") == "major"
        if mode == DriftAdoptionMode.IN_PLACE and is_breaking:
            raise ConflictError(
                "Breaking changes cannot be adopted in place; create a new version."
            )
        if mode == DriftAdoptionMode.IN_PLACE:
            from src.controller.lifecycle_service import lifecycle_service

            if contract.status and not lifecycle_service.editable_in_place(db, "data_contract", contract):
                raise ConflictError(
                    f"A contract in status '{contract.status}' is versioned, not edited in place; "
                    "adopt the drift as a new version."
                )
        if mode not in (DriftAdoptionMode.NEW_VERSION, DriftAdoptionMode.IN_PLACE):
            raise ConflictError(f"Unknown adoption mode: {mode}")

        bump = self._resolve_bump(analysis, bump_override)
        summary = analysis.get("summary") or "Adopted schema drift from source catalog"
        new_version = self._contracts._calculate_next_version(contract.version, bump)

        if mode == DriftAdoptionMode.NEW_VERSION:
            # Deep-clone to the bumped version (copies the old schema + lineage),
            # then apply the drift to the clone's copy of the schema object.
            new_contract = self._contracts.clone_contract_for_new_version(
                db,
                contract_id=contract_id,
                new_version=new_version,
                change_summary=summary,
                current_user=current_user,
            )
            try:
                updated = self._contracts.apply_schema_drift(
                    db,
                    contract_id=new_contract.id,
                    schema_info=schema_info,
                    target_object_name=target_name,
                    change_summary=summary,
                    current_user=current_user,
                )
                db.commit()
            except Exception:
                self._discard_clone(db, new_contract.id)
                raise
            result_id = new_contract.id
        else:
            updated = self._contracts.apply_schema_drift(
                db,
                contract_id=contract_id,
                schema_info=schema_info,
                target_object_name=target_name,
                new_version=new_version,
                change_summary=summary,
                current_user=current_user,
            )
            result_id = contract_id

        self._contracts._update_search_index(updated, db)
        return {
            "mode": mode,
            "version_bump": bump,
            "new_version": new_version,
            "contract_id": result_id,
            "schema_object": target_name,
            "analysis": analysis,
        }
