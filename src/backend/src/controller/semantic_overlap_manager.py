"""KPI consistency worklist, phase 2 (#1263): detection runs, candidates, decisions.

A run finds the pairs of measures with a verdict (``MetricViewConsistencyManager.find_pairs``,
pure Python over the stored fingerprints, no Spark) and records them as candidates, one row
per pair. Re-running keeps decisions: a pair marked distinct or dismissed isn't proposed
again until the full fingerprint of either measure changes, which reopens it. A pending
candidate the detection no longer finds is closed as ``resolved`` (``no_longer_detected``).

Resolutions: mark as distinct (a reason is required), dismiss, link both measures to a
canonical concept, deprecate the duplicate metric view asset, reopen. The decision is kept
on the candidate and written to the change log. Changes to shared objects keep going
through their own workflows: a definition change is a #1124 change request, a concept
merge is #704's, neither is started from here.

Visibility is as in the phase 1 views: definitions and component differences only for
metric views the caller can read (``readable``); otherwise Ontos-level metadata.
"""
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional
from uuid import UUID

from sqlalchemy import case, func, or_
from sqlalchemy.orm import Session

from src.common.api_errors import CodedValueError
from src.common.logging import get_logger
from src.common.metric_views import metric_view_entity_id
from src.controller.change_log_manager import change_log_manager
from src.controller.metric_view_consistency_manager import (
    _VERDICT_ORDER, MetricViewAssetNotFoundError, MetricViewConsistencyManager, Readable,
    _CachedReadable, _diffs, _Measure,
)
from src.db_models.assets import AssetDb
from src.db_models.semantic_overlap import (
    KIND_MEASURE_MEASURE, RUN_COMPLETED, RUN_FAILED, RUN_RUNNING, STATUS_DISMISSED,
    STATUS_DISTINCT, STATUS_PENDING, STATUS_RESOLVED, SemanticOverlapCandidateDb,
    SemanticOverlapRunDb,
)
from src.models.metric_view_consistency import MeasureRef
from src.repositories.metric_view_fingerprints_repository import metric_view_fingerprints_repo
from src.models.semantic_links import EntitySemanticLinkCreate
from src.models.semantic_overlap import (
    BatchDecisionRequest, BatchDecisionResult, CandidatePage, CandidateRead, CandidateSide,
    DecisionError, DecisionRequest, RunRead,
)

logger = get_logger(__name__)

CHANGE_LOG_ENTITY = 'semantic_overlap_candidate'
MEASURE_TYPE = 'uc_column'
NO_LONGER_DETECTED = 'no_longer_detected'
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200


class CandidateNotFoundError(CodedValueError):
    code = 'overlap_candidate_not_found'


class RunNotFoundError(CodedValueError):
    code = 'overlap_run_not_found'


class DecisionInvalidError(CodedValueError):
    """The decision lacks what its action needs (a reason, a concept, a target)."""

    code = 'overlap_decision_invalid'


class DeprecateSameViewError(DecisionInvalidError):
    """Both measures belong to one metric view: deprecating its asset would drop both."""

    code = 'overlap_deprecate_same_metric_view'


class DecisionNotAllowedError(CodedValueError):
    """The decision doesn't fit the candidate's state (already decided, no asset to act on)."""

    code = 'overlap_decision_not_allowed'


class DecisionFailedError(CodedValueError):
    """An unexpected failure while applying a decision (the details are in the log)."""

    code = 'overlap_decision_failed'


class ReopenHasSideEffectsError(DecisionNotAllowedError):
    """Reopening would leave what a link or deprecate decision did in place."""

    code = 'overlap_reopen_has_side_effects'


def _view_of(entity_id: str) -> str:
    """The lower-case ``catalog.schema.view`` of a measure's entity id."""
    return '.'.join(entity_id.lower().split('.')[:3])


def _like_escape(text: str) -> str:
    """``text`` for a LIKE pattern with ``escape='\\'``: ``%`` and ``_`` match themselves."""
    return text.replace('\\', '\\\\').replace('%', r'\%').replace('_', r'\_')


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _run_read(run: Optional[SemanticOverlapRunDb]) -> Optional[RunRead]:
    if run is None:
        return None
    return RunRead(
        id=str(run.id), kind=run.kind, scope=run.scope or {}, status=run.status,
        stats=run.stats or {}, error_code=run.error_code, triggered_by=run.triggered_by,
        created_at=run.created_at, finished_at=run.finished_at,
    )


class SemanticOverlapManager:
    def __init__(self, db: Session, links_manager: Any = None, assets_manager: Any = None):
        self._db = db
        self._links_manager = links_manager
        self._assets_manager = assets_manager
        # Assets a decision changed, for the search index once the transaction is committed
        self._to_reindex: List[UUID] = []

    # ------------------------------------------------------------------ runs

    def get_run(self, run_id: UUID) -> RunRead:
        run = self._db.get(SemanticOverlapRunDb, run_id)
        if run is None:
            raise RunNotFoundError('The run was not found.', runId=str(run_id))
        return _run_read(run)

    def list_runs(self, limit: int = 20) -> List[RunRead]:
        rows = (self._db.query(SemanticOverlapRunDb)
                .order_by(SemanticOverlapRunDb.created_at.desc()).limit(limit).all())
        return [_run_read(r) for r in rows]

    def run_detection(
        self, triggered_by: Optional[str] = None, asset_id: Optional[str] = None,
        commit: bool = True,
    ) -> RunRead:
        """Detect the pairs and update the candidates. ``asset_id``: only that asset's pairs.

        Raises ``MetricViewAssetNotFoundError`` for an ``asset_id`` that doesn't exist."""
        if asset_id is not None and self._db.get(AssetDb, UUID(str(asset_id))) is None:
            raise MetricViewAssetNotFoundError(
                'The asset was not found.', assetId=str(asset_id))
        run = SemanticOverlapRunDb(
            kind=KIND_MEASURE_MEASURE, scope={'asset_id': asset_id} if asset_id else {},
            status=RUN_RUNNING, stats={}, triggered_by=triggered_by,
        )
        self._db.add(run)
        self._db.flush()
        try:
            with self._db.begin_nested():
                run.stats = self._detect(run, asset_id)
            run.status = RUN_COMPLETED
        except Exception:
            logger.exception("KPI consistency detection run %s failed", run.id)
            run.status = RUN_FAILED
            run.error_code = 'overlap_detection_failed'
        run.finished_at = _utcnow()
        self._db.flush()
        if commit:
            self._db.commit()
        return _run_read(run)

    def _detect(self, run: SemanticOverlapRunDb, asset_id: Optional[str]) -> Dict[str, Any]:
        consistency = MetricViewConsistencyManager(self._db)
        measures, pairs, compared = consistency.find_pairs(asset_id)
        existing = {
            (c.subject_a_id, c.subject_b_id): c
            for c in self._db.query(SemanticOverlapCandidateDb)
            .filter(SemanticOverlapCandidateDb.kind == KIND_MEASURE_MEASURE).all()
        }
        stats = {'measures': len(measures), 'pairs_compared': compared, 'candidates': 0,
                 'new': 0, 'reopened': 0, 'updated': 0, 'suppressed': 0, 'closed': 0}
        found = set()
        for a, b, verdict in pairs:
            key = (a.entity_id.lower(), b.entity_id.lower())
            if key in found:
                # Never twice in a run: the key is unique in the table
                continue
            found.add(key)
            signals = {
                'first_level': verdict['first_level'], 'differences': verdict['differences'],
                'concepts_a': sorted(a.concepts), 'concepts_b': sorted(b.concepts),
            }
            row = existing.get(key)
            if row is None:
                self._db.add(SemanticOverlapCandidateDb(
                    run_id=run.id, kind=KIND_MEASURE_MEASURE,
                    subject_a_type=MEASURE_TYPE, subject_a_id=key[0],
                    subject_b_type=MEASURE_TYPE, subject_b_id=key[1],
                    fingerprint_a=a.full, fingerprint_b=b.full, verdict=verdict['verdict'],
                    score=verdict['score'], signals=signals, status=STATUS_PENDING,
                ))
                stats['new'] += 1
                continue
            same_definitions = (row.fingerprint_a, row.fingerprint_b) == (a.full, b.full)
            # Only a human decision stands; a pair the detection closed itself reopens
            human = row.decision_action != NO_LONGER_DETECTED
            if row.status != STATUS_PENDING and same_definitions and human:
                # A decision stands until a definition changes
                stats['suppressed'] += 1
                continue
            if row.status != STATUS_PENDING:
                self._clear_decision(row)
                stats['reopened'] += 1
            else:
                stats['updated'] += 1
            row.run_id = run.id
            row.fingerprint_a, row.fingerprint_b = a.full, b.full
            row.verdict, row.score, row.signals = verdict['verdict'], verdict['score'], signals
        prefix = self._scope_prefix(asset_id)
        for key, row in existing.items():
            if row.status != STATUS_PENDING or key in found:
                continue
            if asset_id is not None and (prefix is None or not (
                    key[0].startswith(prefix) or key[1].startswith(prefix))):
                continue
            row.status = STATUS_RESOLVED
            row.decision_action = NO_LONGER_DETECTED
            row.decided_at = _utcnow()
            row.run_id = run.id
            stats['closed'] += 1
        stats['candidates'] = len(pairs)
        self._db.flush()
        return stats

    def _scope_prefix(self, asset_id: Optional[str]) -> Optional[str]:
        """For a scoped run, the lower-case ``catalog.schema.view.`` its pairs start with.

        From the asset's location, as the worklist filter does, so a pair of a measure that
        was renamed or removed, or of an asset deprecated since, is closed too. None
        without an asset or a location: such a run closes nothing."""
        asset = self._db.get(AssetDb, UUID(str(asset_id))) if asset_id else None
        fqn = self._asset_view(asset) if asset is not None else None
        return f'{fqn}.'.lower() if fqn else None

    @staticmethod
    def _clear_decision(row: SemanticOverlapCandidateDb) -> None:
        row.status = STATUS_PENDING
        row.decision_action = row.decision_reason_code = row.decision_reason = None
        row.canonical_iri = row.decided_by = row.decided_at = None

    def refresh_for_asset(self, asset_id: str) -> None:
        """The incremental check after a metric view is re-imported or its links change.

        Never fails the caller: a failure is logged. Flushes, doesn't commit.
        """
        try:
            self.run_detection(triggered_by='incremental', asset_id=asset_id, commit=False)
        except Exception:
            logger.warning("Incremental KPI consistency check of asset %s failed", asset_id,
                           exc_info=True)

    # ------------------------------------------------------------------ worklist

    def list_candidates(
        self, readable: Readable, *, status: Optional[str] = None, verdict: Optional[str] = None,
        asset_id: Optional[UUID] = None, search: Optional[str] = None,
        limit: int = DEFAULT_PAGE_SIZE, offset: int = 0,
    ) -> CandidatePage:
        limit = max(1, min(limit, MAX_PAGE_SIZE))
        query = self._db.query(SemanticOverlapCandidateDb).filter(
            SemanticOverlapCandidateDb.kind == KIND_MEASURE_MEASURE)
        counts = dict(
            self._db.query(SemanticOverlapCandidateDb.status, func.count())
            .filter(SemanticOverlapCandidateDb.kind == KIND_MEASURE_MEASURE)
            .group_by(SemanticOverlapCandidateDb.status).all()
        )
        if status:
            query = query.filter(SemanticOverlapCandidateDb.status == status)
        if verdict:
            query = query.filter(SemanticOverlapCandidateDb.verdict == verdict)
        if asset_id is not None:
            asset = self._db.get(AssetDb, asset_id)
            fqn = self._asset_view(asset) if asset is not None else None
            if fqn is None:
                query = query.filter(False)
            else:
                prefix = _like_escape(f'{fqn}.'.lower())
                query = query.filter(or_(
                    SemanticOverlapCandidateDb.subject_a_id.like(f'{prefix}%', escape='\\'),
                    SemanticOverlapCandidateDb.subject_b_id.like(f'{prefix}%', escape='\\'),
                ))
        if search:
            needle = f'%{_like_escape(search.lower())}%'
            query = query.filter(or_(
                SemanticOverlapCandidateDb.subject_a_id.like(needle, escape='\\'),
                SemanticOverlapCandidateDb.subject_b_id.like(needle, escape='\\'),
            ))
        total = query.count()
        # Verdict rank (unknown last), score high first (no score = 0), then the ids
        rank = case(_VERDICT_ORDER, value=SemanticOverlapCandidateDb.verdict, else_=99)
        page = (query.order_by(
            rank, func.coalesce(SemanticOverlapCandidateDb.score, 0).desc(),
            SemanticOverlapCandidateDb.subject_a_id, SemanticOverlapCandidateDb.subject_b_id,
        ).offset(offset).limit(limit).all())
        # Only the views of the measures on this page are indexed
        index = self._measure_index(page)
        cached = _CachedReadable(readable)
        last = (self._db.query(SemanticOverlapRunDb)
                .order_by(SemanticOverlapRunDb.created_at.desc()).first())
        return CandidatePage(
            items=[self._to_read(r, index, cached) for r in page], total=total,
            counts_by_status={s: int(counts.get(s, 0)) for s in
                              (STATUS_PENDING, STATUS_RESOLVED, STATUS_DISTINCT,
                               STATUS_DISMISSED)},
            last_run=_run_read(last),
        )

    def get_candidate(self, candidate_id: UUID, readable: Readable) -> CandidateRead:
        row = self._candidate(candidate_id)
        return self._to_read(row, self._measure_index([row]), _CachedReadable(readable))

    def _candidate(self, candidate_id: Any) -> SemanticOverlapCandidateDb:
        try:
            key = candidate_id if isinstance(candidate_id, UUID) else UUID(str(candidate_id))
        except ValueError:
            key = None
        row = self._db.get(SemanticOverlapCandidateDb, key) if key else None
        if row is None:
            raise CandidateNotFoundError('The candidate was not found.',
                                         candidateId=str(candidate_id))
        return row

    @staticmethod
    def _asset_view(asset: AssetDb) -> Optional[str]:
        parts = [p.strip() for p in (asset.location or '').split('.')]
        if len(parts) != 3 or not all(parts):
            return None
        return metric_view_entity_id('.'.join(parts))

    def _measure_index(
        self, rows: Optional[List[SemanticOverlapCandidateDb]] = None,
        subject_ids: Optional[List[str]] = None,
    ) -> Dict[str, _Measure]:
        """The measures by lower-case entity id: of the views the ``rows`` or ``subject_ids``
        name, or of every stored view when neither is given."""
        views = None
        if rows is not None or subject_ids is not None:
            ids = list(subject_ids or []) + [
                i for r in rows or [] for i in (r.subject_a_id, r.subject_b_id)]
            views = {'.'.join(i.split('.')[:3]) for i in ids}
        return {m.entity_id.lower(): m
                for m in MetricViewConsistencyManager(self._db)._index(views)}

    def _side(
        self, entity_id: str, fingerprint: Optional[str], index: Dict[str, _Measure],
        readable: Readable, concepts: List[str],
    ) -> CandidateSide:
        m = index.get(entity_id)
        if m is not None:
            return CandidateSide(
                measure=m.ref(readable), fingerprint=fingerprint,
                definition=m.definition() if readable(m.view) else None,
            )
        # The measure is gone from the stored views: its id only
        view, _, name = entity_id.rpartition('.')
        return CandidateSide(
            measure=MeasureRef(view=view, name=name, entity_id=entity_id,
                               concepts=concepts, readable=bool(view) and readable(view)),
            fingerprint=fingerprint,
        )

    def _to_read(
        self, row: SemanticOverlapCandidateDb, index: Dict[str, _Measure], readable: Readable,
    ) -> CandidateRead:
        signals = row.signals or {}
        a = self._side(row.subject_a_id, row.fingerprint_a, index, readable,
                       signals.get('concepts_a') or [])
        b = self._side(row.subject_b_id, row.fingerprint_b, index, readable,
                       signals.get('concepts_b') or [])
        visible = a.measure.readable and b.measure.readable
        return CandidateRead(
            id=str(row.id), kind=row.kind, verdict=row.verdict, status=row.status,
            score=row.score, first_level=signals.get('first_level'), a=a, b=b,
            differences=_diffs(signals.get('differences') or []) if visible else None,
            decision_action=row.decision_action,
            decision_reason_code=row.decision_reason_code, decision_reason=row.decision_reason,
            canonical_iri=row.canonical_iri, decided_by=row.decided_by,
            decided_at=row.decided_at,
            review_request_id=str(row.review_request_id) if row.review_request_id else None,
            created_at=row.created_at, updated_at=row.updated_at,
        )

    # ------------------------------------------------------------------ decisions

    def decide(
        self, candidate_id: Any, request: DecisionRequest, decided_by: Optional[str],
        readable: Readable, commit: bool = True,
    ) -> CandidateRead:
        """Apply one decision. Raises ``CandidateNotFoundError``, ``DecisionInvalidError`` or
        ``DecisionNotAllowedError``; on an error nothing of this decision is kept."""
        row = self._candidate(candidate_id)
        self._decide_one(row, request, decided_by, commit=commit)
        if commit:
            self._db.refresh(row)
        return self._to_read(row, self._measure_index([row]), _CachedReadable(readable))

    def _decide_one(
        self, row: SemanticOverlapCandidateDb, request: DecisionRequest,
        decided_by: Optional[str], index: Optional[Dict[str, _Measure]] = None,
        commit: bool = True,
    ) -> None:
        """One decision in a savepoint: on an error nothing of it is kept, neither rows
        nor the graph changes and search entries it queued."""
        graph_mark = (self._links_manager.pending_graph_changes()
                      if self._links_manager is not None else 0)
        reindex_mark = len(self._to_reindex)
        try:
            with self._db.begin_nested():
                self._apply(row, request, decided_by, index)
        except Exception:
            if self._links_manager is not None:
                self._links_manager.discard_graph_changes(since=graph_mark)
            del self._to_reindex[reindex_mark:]
            raise
        if commit:
            self._commit()

    def _commit(self) -> None:
        self._db.commit()
        self._after_commit()

    def decide_batch(
        self, request: BatchDecisionRequest, decided_by: Optional[str], readable: Readable,
    ) -> BatchDecisionResult:
        """The same decision on several candidates; one that fails doesn't stop the others.

        One cache of the caller's read access and one index of the views for the whole batch."""
        result = BatchDecisionResult()
        single = DecisionRequest(**request.model_dump(exclude={'candidate_ids'}))
        rows: List[SemanticOverlapCandidateDb] = []
        for candidate_id in dict.fromkeys(request.candidate_ids):
            try:
                rows.append(self._candidate(candidate_id))
            except CodedValueError as e:
                result.errors.append(DecisionError(
                    candidate_id=str(candidate_id), code=e.code, message=str(e), params=e.params))
        # Taken before any decision: the ids and assets it names don't change by deciding
        index = self._measure_index(rows)
        # A deprecate goes through the assets manager, whose error handling can roll the
        # session back: each of those commits on its own, so a later failure can't undo it
        commit_each = single.action == 'deprecate'
        decided: List[SemanticOverlapCandidateDb] = []
        for row in rows:
            candidate_id = str(row.id)
            try:
                self._decide_one(row, single, decided_by, index, commit=commit_each)
                decided.append(row)
            except CodedValueError as e:
                result.errors.append(DecisionError(
                    candidate_id=candidate_id, code=e.code, message=str(e), params=e.params))
            except Exception:
                # The candidate's savepoint is rolled back; the others still count
                logger.exception("Decision on KPI consistency candidate %s failed", candidate_id)
                result.errors.append(DecisionError(
                    candidate_id=candidate_id, code=DecisionFailedError.code,
                    message='The decision could not be applied.',
                ))
        self._commit()
        # After the commit: the links and the asset status the decisions wrote
        fresh = self._measure_index(decided)
        cached = _CachedReadable(readable)
        result.decided = [self._to_read(r, fresh, cached) for r in decided]
        return result

    def _after_commit(self) -> None:
        """Put what the decisions wrote into the knowledge graph and the search index."""
        if self._links_manager is not None:
            try:
                self._links_manager.apply_graph_changes()
            except Exception:
                logger.warning("Could not update the knowledge graph after a decision",
                               exc_info=True)
        asset_ids, self._to_reindex = self._to_reindex, []
        if asset_ids and self._assets_manager is not None:
            try:
                self._assets_manager.upsert_search_index_for(self._db, asset_ids)
            except Exception:
                logger.warning("Could not update the search index after a decision",
                               exc_info=True)

    def _apply(
        self, row: SemanticOverlapCandidateDb, request: DecisionRequest,
        decided_by: Optional[str], index: Optional[Dict[str, _Measure]] = None,
    ) -> None:
        action = request.action
        if action == 'reopen':
            if row.status == STATUS_PENDING:
                raise DecisionNotAllowedError('The candidate is already pending.',
                                              candidateId=str(row.id), status=row.status)
            if self._side_effect_remains(row, index):
                # The asset is still deprecated or the links are still there: undo first
                raise ReopenHasSideEffectsError(
                    'This decision changed an asset or links; undo that before reopening.',
                    candidateId=str(row.id), action=row.decision_action,
                    undo='remove_concept_links' if row.decision_action == 'link_concept'
                    else 'undeprecate_asset',
                    entityIds=[row.subject_a_id, row.subject_b_id],
                )
            self._clear_decision(row)
            self._audit(row, 'reopen', decided_by, {})
            return
        if row.status != STATUS_PENDING:
            raise DecisionNotAllowedError(
                'The candidate was already decided; reopen it first.',
                candidateId=str(row.id), status=row.status)
        details: Dict[str, Any] = {}
        reason = (request.reason or '').strip() or None
        if action == 'mark_distinct':
            if request.reason_code is None or (request.reason_code == 'other' and not reason):
                raise DecisionInvalidError(
                    'Marking a pair as distinct needs a reason.', field='reason_code')
            row.status = STATUS_DISTINCT
            row.decision_reason_code = request.reason_code
            row.decision_reason = reason
            details = {'reason_code': request.reason_code, 'reason': reason}
        elif action == 'dismiss':
            row.status = STATUS_DISMISSED
            row.decision_reason = reason
        elif action == 'link_concept':
            if not request.canonical_iri:
                raise DecisionInvalidError('Linking needs the canonical concept.',
                                           field='canonical_iri')
            self._link_both(row, request.canonical_iri, decided_by, index)
            row.status = STATUS_RESOLVED
            row.canonical_iri = request.canonical_iri
            row.decision_reason = reason
            details = {'canonical_iri': request.canonical_iri}
        elif action == 'deprecate':
            if request.target is None:
                raise DecisionInvalidError('Say which metric view is the duplicate.',
                                           field='target')
            if _view_of(row.subject_a_id) == _view_of(row.subject_b_id):
                # Deprecating the asset would take the measure that should stay with it
                raise DeprecateSameViewError(
                    'Both measures are in the same metric view; it can\'t be deprecated.',
                    candidateId=str(row.id), view=_view_of(row.subject_a_id))
            subject = row.subject_a_id if request.target == 'a' else row.subject_b_id
            asset_id = self._deprecate(subject, decided_by, index)
            row.signals = dict(row.signals or {}, deprecated_subject=subject)
            row.status = STATUS_RESOLVED
            row.decision_reason = reason
            details = {'asset_id': asset_id, 'target': request.target}
        row.decision_action = action
        row.decided_by = decided_by
        row.decided_at = _utcnow()
        self._db.flush()
        self._audit(row, action, decided_by, details)

    def _side_effect_remains(
        self, row: SemanticOverlapCandidateDb, index: Optional[Dict[str, _Measure]] = None,
    ) -> bool:
        """Whether what a deprecate or link decision did is still in place (now, not then)."""
        if row.decision_action == 'link_concept':
            return any(
                link.iri == row.canonical_iri
                for subject in (row.subject_a_id, row.subject_b_id)
                for link in metric_view_fingerprints_repo.list_column_links_for_entity(
                    self._db, subject)
            )
        if row.decision_action == 'deprecate':
            subject = (row.signals or {}).get('deprecated_subject')
            measure = (self._known(index, subject_ids=[subject]).get(subject)
                       if subject else None)
            return measure is not None and measure.deprecated
        return False

    def _link_both(
        self, row: SemanticOverlapCandidateDb, iri: str, user: Optional[str],
        index: Optional[Dict[str, _Measure]] = None,
    ) -> None:
        if self._links_manager is None:
            raise DecisionNotAllowedError('Links can\'t be written now.', reason='no_links_manager')
        for entity_id in self._display_ids(row, index):
            self._links_manager.add(
                EntitySemanticLinkCreate(entity_id=entity_id, entity_type=MEASURE_TYPE, iri=iri),
                created_by=user, commit=False,
            )

    def _known(
        self, index: Optional[Dict[str, _Measure]], rows: Optional[
            List[SemanticOverlapCandidateDb]] = None, subject_ids: Optional[List[str]] = None,
    ) -> Dict[str, _Measure]:
        """The batch's ``index`` when there is one, else the index of ``rows`` / ``subject_ids``."""
        return index if index is not None else self._measure_index(rows, subject_ids)

    def _display_ids(
        self, row: SemanticOverlapCandidateDb, index: Optional[Dict[str, _Measure]] = None,
    ) -> List[str]:
        """The measures' ids with their stored case (the candidate keeps them lowercased)."""
        index = self._known(index, [row])
        return [index[i].entity_id if i in index else i
                for i in (row.subject_a_id, row.subject_b_id)]

    def _deprecate(
        self, subject_id: str, user: Optional[str],
        index: Optional[Dict[str, _Measure]] = None,
    ) -> str:
        m = self._known(index, subject_ids=[subject_id]).get(subject_id)
        if m is None or m.asset_id is None:
            raise DecisionNotAllowedError(
                'The metric view asset of this measure is not known.', entityId=subject_id)
        if self._assets_manager is None:
            raise DecisionNotAllowedError('Assets can\'t be changed now.',
                                          reason='no_assets_manager')
        from src.models.assets import AssetUpdate
        self._assets_manager.update_asset(
            self._db, asset_id=UUID(m.asset_id), asset_in=AssetUpdate(status='deprecated'),
            current_user_id=user or 'system', commit=False,
            # The index is updated after the commit: a rolled-back decision leaves no entry
            reindex=False,
        )
        self._to_reindex.append(UUID(m.asset_id))
        return m.asset_id

    def _audit(
        self, row: SemanticOverlapCandidateDb, action: str, user: Optional[str],
        details: Dict[str, Any],
    ) -> None:
        try:
            with self._db.begin_nested():
                change_log_manager.log_change_with_details(
                    self._db, entity_type=CHANGE_LOG_ENTITY, entity_id=str(row.id),
                    action=f'OVERLAP_{action.upper()}', username=user,
                    details=dict(details, subject_a=row.subject_a_id,
                                 subject_b=row.subject_b_id, verdict=row.verdict),
                    commit=False,
                )
        except Exception:
            logger.warning("Could not log the decision on candidate %s", row.id, exc_info=True)
