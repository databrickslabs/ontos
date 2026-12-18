"""The KPI consistency worklist (#1263, phase 2): runs, candidates, decisions, visibility."""
from unittest.mock import MagicMock

import pytest

from src.common.metric_views import parse_metric_view_definition
from src.controller.metric_view_consistency_manager import store_metric_view
from src.controller.semantic_overlap_manager import (
    CandidateNotFoundError, DecisionInvalidError, DecisionNotAllowedError, SemanticOverlapManager,
)
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.semantic_overlap import SemanticOverlapCandidateDb, SemanticOverlapRunDb
from src.models.assets import METRIC_VIEW_ASSET_TYPE
from src.models.semantic_overlap import BatchDecisionRequest, DecisionRequest

CANONICAL = 'http://example.com/glossary#NetSales'


def _yaml(source, measures):
    return f"version: 1.1\nsource: {source}\nmeasures:\n" + ''.join(
        f"  - name: {name}\n    expr: {expr}\n" + extra for name, expr, extra in measures)


def _window(days):
    return ("    window:\n      - order: order_date\n"
            f"        range: trailing {days} day\n        semiadditive: last\n")


GROSS = _yaml('main.sales.orders', [
    ('Revenue', 'SUM(gross_amount)', ''),
    ('Active customers', 'COUNT(DISTINCT customer_id)', _window(30)),
])
NET = _yaml('main.sales.orders', [
    ('Revenue', 'SUM(amount - refunds)', ''),
    ('Active customers', 'COUNT(DISTINCT customer_id)', _window(90)),
])
TWIN = _yaml('main.sales.orders', [('Gross sales', 'sum(gross_amount)', '')])


@pytest.fixture
def views(db_session):
    asset_type = db_session.query(AssetTypeDb).filter_by(name=METRIC_VIEW_ASSET_TYPE).first()
    if asset_type is None:
        asset_type = AssetTypeDb(name=METRIC_VIEW_ASSET_TYPE, category='data')
        db_session.add(asset_type)
        db_session.flush()
    made = {}
    for key, fqn, definition in (
        ('gross', 'main.sales.revenue_gross', GROSS),
        ('net', 'main.sales.revenue_net', NET),
        ('twin', 'main.finance.sales_mv', TWIN),
    ):
        asset = AssetDb(name=fqn.rsplit('.', 1)[-1], asset_type_id=asset_type.id,
                        platform='databricks', location=fqn)
        db_session.add(asset)
        db_session.flush()
        store_metric_view(db_session, asset, parse_metric_view_definition(definition))
        made[key] = asset
    return made


@pytest.fixture
def metric_view_type(db_session):
    found = db_session.query(AssetTypeDb).filter_by(name=METRIC_VIEW_ASSET_TYPE).first()
    if found is None:
        found = AssetTypeDb(name=METRIC_VIEW_ASSET_TYPE, category='data')
        db_session.add(found)
        db_session.flush()
    return found


@pytest.fixture
def manager(db_session):
    return SemanticOverlapManager(
        db_session, links_manager=MagicMock(), assets_manager=MagicMock())


def _everyone(fqn):
    return True


def _nobody(fqn):
    return False


def _by_verdict(manager, status=None):
    page = manager.list_candidates(_everyone, status=status)
    return {(c.a.measure.entity_id, c.b.measure.entity_id): c for c in page.items}


def _pair(items, verdict):
    [found] = [c for c in items.values() if c.verdict == verdict]
    return found


def _restore(db_session, asset, definition):
    store_metric_view(db_session, asset, parse_metric_view_definition(definition))


class TestDetection:
    def test_a_run_records_each_verdict_once(self, db_session, views, manager):
        run = manager.run_detection(triggered_by='steward@example.com')

        assert run.status == 'completed'
        assert run.stats['candidates'] == run.stats['new'] > 0
        items = _by_verdict(manager)
        assert _pair(items, 'variant').a.measure.name == 'Active customers'
        conflict = _pair(items, 'conflict')
        assert {conflict.a.measure.name, conflict.b.measure.name} == {'Revenue'}
        dup = _pair(items, 'unrecognized_duplicate')
        assert {dup.a.measure.view, dup.b.measure.view} == {
            'main.sales.revenue_gross', 'main.finance.sales_mv'}
        assert all(c.status == 'pending' for c in items.values())

    def test_running_again_adds_nothing(self, db_session, views, manager):
        manager.run_detection()
        before = db_session.query(SemanticOverlapCandidateDb).count()

        again = manager.run_detection()

        assert db_session.query(SemanticOverlapCandidateDb).count() == before
        assert again.stats['new'] == 0

    def test_a_scoped_run_only_looks_at_that_asset(self, db_session, views, manager):
        run = manager.run_detection(asset_id=str(views['twin'].id))

        pairs = _by_verdict(manager)
        assert run.scope == {'asset_id': str(views['twin'].id)}
        assert [c.verdict for c in pairs.values()] == ['unrecognized_duplicate']

    def test_pairs_are_ordered_and_carry_the_fingerprints(self, db_session, views, manager):
        manager.run_detection()

        for row in db_session.query(SemanticOverlapCandidateDb).all():
            assert row.subject_a_id < row.subject_b_id
            assert row.fingerprint_a and row.fingerprint_b

    def test_a_pending_pair_that_is_no_longer_found_is_closed(self, db_session, views, manager):
        manager.run_detection()
        _restore(db_session, views['twin'], _yaml(
            'main.sales.orders', [('Gross sales', 'SUM(quantity)', '')]))

        run = manager.run_detection()

        assert run.stats['closed'] >= 1
        closed = _by_verdict(manager, 'resolved')
        assert [c.decision_action for c in closed.values()] == ['no_longer_detected']

    def test_a_pair_closed_by_the_detection_comes_back_when_found_again(
            self, db_session, views, manager):
        manager.run_detection()
        views['twin'].status = 'deprecated'
        db_session.flush()
        manager.run_detection()
        assert _by_verdict(manager, 'resolved')

        views['twin'].status = 'active'
        db_session.flush()
        run = manager.run_detection()

        assert run.stats['reopened'] == 1
        again = _pair(_by_verdict(manager, 'pending'), 'unrecognized_duplicate')
        assert (again.decision_action, again.decided_at) == (None, None)

    def test_differences_follow_the_order_of_the_pair(self, db_session, metric_view_type,
                                                       manager):
        # Stored order (case-sensitive location) is Zeta, alpha; the pair sorts alpha, Zeta
        for fqn, expr in (('main.sales.Zeta', 'SUM(amount)'),
                          ('main.sales.alpha', 'SUM(gross_amount)')):
            asset = AssetDb(name=fqn.rsplit('.', 1)[-1], asset_type_id=metric_view_type.id,
                            platform='databricks', location=fqn)
            db_session.add(asset)
            db_session.flush()
            store_metric_view(db_session, asset, parse_metric_view_definition(
                _yaml('main.sales.orders', [('Revenue', expr, '')])))

        manager.run_detection()

        [candidate] = manager.list_candidates(_everyone).items
        assert candidate.a.measure.view == 'main.sales.alpha'
        [columns] = [d for d in candidate.differences if d.component == 'columns']
        assert columns.only_a == ['main.sales.orders.gross_amount']
        assert columns.only_b == ['main.sales.orders.amount']

    def test_measures_of_deprecated_assets_are_left_out(self, db_session, views, manager):
        views['twin'].status = 'deprecated'
        db_session.flush()

        manager.run_detection()

        assert 'unrecognized_duplicate' not in {
            c.verdict for c in _by_verdict(manager).values()}


class TestDecisions:
    def _first(self, manager, verdict):
        manager.run_detection()
        return _pair(_by_verdict(manager), verdict)

    def test_mark_distinct_needs_a_reason(self, db_session, views, manager):
        candidate = self._first(manager, 'variant')

        with pytest.raises(DecisionInvalidError) as error:
            manager.decide(candidate.id, DecisionRequest(action='mark_distinct'), 'u', _everyone)
        assert error.value.code == 'overlap_decision_invalid'
        with pytest.raises(DecisionInvalidError):
            manager.decide(candidate.id, DecisionRequest(
                action='mark_distinct', reason_code='other', reason='  '), 'u', _everyone)
        assert manager.get_candidate(candidate.id, _everyone).status == 'pending'

    def test_a_distinct_pair_is_not_proposed_again_until_a_definition_changes(
            self, db_session, views, manager):
        candidate = self._first(manager, 'variant')
        decided = manager.decide(candidate.id, DecisionRequest(
            action='mark_distinct', reason_code='intentional_variant'), 'steward', _everyone)
        assert (decided.status, decided.decided_by) == ('distinct', 'steward')

        run = manager.run_detection()
        assert run.stats['suppressed'] >= 1
        assert manager.get_candidate(candidate.id, _everyone).status == 'distinct'

        _restore(db_session, views['net'], _yaml('main.sales.orders', [
            ('Revenue', 'SUM(amount - refunds)', ''),
            ('Active customers', 'COUNT(DISTINCT customer_id)', _window(60)),
        ]))
        run = manager.run_detection()
        reopened = manager.get_candidate(candidate.id, _everyone)
        assert run.stats['reopened'] == 1
        assert (reopened.status, reopened.decision_reason_code) == ('pending', None)

    def test_dismiss_reopen_and_the_state_checks(self, db_session, views, manager):
        candidate = self._first(manager, 'variant')

        manager.decide(candidate.id, DecisionRequest(action='dismiss'), 'u', _everyone)
        with pytest.raises(DecisionNotAllowedError):
            manager.decide(candidate.id, DecisionRequest(action='dismiss'), 'u', _everyone)
        reopened = manager.decide(candidate.id, DecisionRequest(action='reopen'), 'u', _everyone)
        assert reopened.status == 'pending'
        with pytest.raises(DecisionNotAllowedError):
            manager.decide(candidate.id, DecisionRequest(action='reopen'), 'u', _everyone)
        with pytest.raises(CandidateNotFoundError):
            manager.decide('not-a-uuid', DecisionRequest(action='dismiss'), 'u', _everyone)

    def test_link_concept_links_both_measures_with_their_stored_case(
            self, db_session, views, manager):
        candidate = self._first(manager, 'conflict')

        done = manager.decide(candidate.id, DecisionRequest(
            action='link_concept', canonical_iri=CANONICAL), 'steward', _everyone)

        assert (done.status, done.canonical_iri) == ('resolved', CANONICAL)
        links = [c.args[0] for c in manager._links_manager.add.call_args_list]
        assert sorted(link.entity_id for link in links) == [
            'main.sales.revenue_gross.Revenue', 'main.sales.revenue_net.Revenue']
        assert {link.entity_type for link in links} == {'uc_column'}
        manager._links_manager.apply_graph_changes.assert_called_once()
        with pytest.raises(DecisionInvalidError):
            manager.decide(self._first(manager, 'variant').id,
                           DecisionRequest(action='link_concept'), 'u', _everyone)

    def test_deprecate_marks_the_chosen_asset(self, db_session, views, manager):
        candidate = self._first(manager, 'unrecognized_duplicate')
        with pytest.raises(DecisionInvalidError):
            manager.decide(candidate.id, DecisionRequest(action='deprecate'), 'u', _everyone)
        target = 'a' if candidate.a.measure.view == 'main.finance.sales_mv' else 'b'

        done = manager.decide(candidate.id, DecisionRequest(
            action='deprecate', target=target), 'steward', _everyone)

        assert done.status == 'resolved'
        call = manager._assets_manager.update_asset.call_args.kwargs
        assert str(call['asset_id']) == str(views['twin'].id)
        assert call['asset_in'].status == 'deprecated'

    def test_a_decision_is_written_to_the_change_log(self, db_session, views, manager):
        from src.db_models.change_log import ChangeLogDb

        candidate = self._first(manager, 'variant')
        manager.decide(candidate.id, DecisionRequest(
            action='mark_distinct', reason_code='regional_variant'), 'steward', _everyone)

        entry = db_session.query(ChangeLogDb).filter_by(
            entity_type='semantic_overlap_candidate', entity_id=candidate.id).one()
        assert (entry.action, entry.username) == ('OVERLAP_MARK_DISTINCT', 'steward')

    def test_a_failing_side_effect_in_a_batch_keeps_the_other_decisions(
            self, db_session, views, manager):
        manager.run_detection()
        ids = [c.id for c in manager.list_candidates(_everyone).items]
        assert len(ids) >= 3
        calls = []

        def flaky(payload, created_by=None, commit=True):
            calls.append(payload.entity_id)
            if len(calls) == 3:
                raise RuntimeError('db password=secret')

        manager._links_manager.add.side_effect = flaky

        result = manager.decide_batch(BatchDecisionRequest(
            action='link_concept', canonical_iri=CANONICAL, candidate_ids=ids), 'u', _everyone)

        assert [e.code for e in result.errors] == ['overlap_decision_failed']
        assert 'secret' not in result.errors[0].message
        assert len(result.decided) == len(ids) - 1
        statuses = {c.id: c.status for c in manager.list_candidates(_everyone).items}
        assert sorted(statuses.values()).count('resolved') == len(ids) - 1
        assert statuses[result.errors[0].candidate_id] == 'pending'

    def _decide_with_effect(self, db_session, views, manager, action):
        """Decide the duplicate pair and put the decision's side effect in place."""
        from src.db_models.semantic_links import EntitySemanticLinkDb

        manager.run_detection()
        candidate = _pair(_by_verdict(manager), 'unrecognized_duplicate')
        if action == 'deprecate':
            target = 'a' if candidate.a.measure.view == 'main.finance.sales_mv' else 'b'
            manager.decide(candidate.id, DecisionRequest(
                action='deprecate', target=target), 'u', _everyone)
            views['twin'].status = 'deprecated'  # what the assets manager would have done
            db_session.flush()
            return candidate, lambda: setattr(views['twin'], 'status', 'active')
        manager.decide(candidate.id, DecisionRequest(
            action='link_concept', canonical_iri=CANONICAL), 'u', _everyone)
        links = [EntitySemanticLinkDb(entity_type='uc_column', entity_id=e, iri=CANONICAL)
                 for e in ('main.sales.revenue_gross.Revenue', 'main.finance.sales_mv.Gross sales')]
        db_session.add_all(links)
        db_session.flush()
        return candidate, lambda: [db_session.delete(link) for link in links]

    @pytest.mark.parametrize('action,undo', [
        ('link_concept', 'remove_concept_links'), ('deprecate', 'undeprecate_asset'),
    ])
    def test_reopening_is_refused_while_the_side_effect_stays(
            self, db_session, views, manager, action, undo):
        candidate, _ = self._decide_with_effect(db_session, views, manager, action)

        with pytest.raises(DecisionNotAllowedError) as error:
            manager.decide(candidate.id, DecisionRequest(action='reopen'), 'u', _everyone)

        assert error.value.code == 'overlap_reopen_has_side_effects'
        assert (error.value.params['action'], error.value.params['undo']) == (action, undo)
        assert manager.get_candidate(candidate.id, _everyone).status == 'resolved'

    @pytest.mark.parametrize('action', ['link_concept', 'deprecate'])
    def test_reopening_works_once_the_side_effect_is_undone(
            self, db_session, views, manager, action):
        candidate, undo = self._decide_with_effect(db_session, views, manager, action)
        undo()
        db_session.flush()

        reopened = manager.decide(candidate.id, DecisionRequest(action='reopen'), 'u', _everyone)

        assert (reopened.status, reopened.decision_action) == ('pending', None)
        assert manager.run_detection().stats['suppressed'] == 0

    def test_a_batch_applies_what_it_can(self, db_session, views, manager):
        manager.run_detection()
        ids = [c.id for c in manager.list_candidates(_everyone).items]
        manager.decide(ids[0], DecisionRequest(action='dismiss'), 'u', _everyone)

        result = manager.decide_batch(BatchDecisionRequest(
            action='mark_distinct', reason_code='environment_copy',
            candidate_ids=[*ids, ids[0], 'nope']), 'steward', _everyone)

        assert len(result.decided) == len(ids) - 1
        assert {e.code for e in result.errors} == {
            'overlap_decision_not_allowed', 'overlap_candidate_not_found'}
        assert all(c.status == 'distinct' for c in result.decided)


class TestVisibility:
    def test_definitions_and_differences_need_read_access_to_both_views(
            self, db_session, views, manager):
        manager.run_detection()
        readable = {'main.sales.revenue_gross', 'main.finance.sales_mv'}

        page = manager.list_candidates(lambda fqn: fqn in readable)

        for c in page.items:
            both = c.a.measure.view in readable and c.b.measure.view in readable
            assert (c.differences is not None) == both
            for side in (c.a, c.b):
                assert (side.definition is not None) == (side.measure.view in readable)
        hidden = [c for c in page.items if 'main.sales.revenue_net' in
                  (c.a.measure.view, c.b.measure.view)]
        assert hidden and all(c.verdict and c.a.measure.asset_name for c in hidden)
        assert 'refunds' not in page.model_dump_json()

    def test_nobody_reads_nothing_but_metadata(self, db_session, views, manager):
        manager.run_detection()

        text = manager.list_candidates(_nobody).model_dump_json()

        assert 'gross_amount' not in text and 'customer_id' not in text

    def test_paging_keeps_the_order_verdict_score_then_ids(self, db_session, views, manager):
        from src.controller.metric_view_consistency_manager import _VERDICT_ORDER

        manager.run_detection()
        rows = db_session.query(SemanticOverlapCandidateDb).all()
        template = rows[0]
        verdicts = ['variant', 'conflict', 'near_duplicate', 'duplicate', 'link_conflict']
        scores = [None, 0.5, 0.5, 0.9, 0.0]
        for i in range(12):
            db_session.add(SemanticOverlapCandidateDb(
                kind=template.kind, subject_a_type='uc_column', subject_b_type='uc_column',
                subject_a_id=f'main.x.v{i % 3}.m', subject_b_id=f'main.x.w{i}.m',
                verdict=verdicts[i % 5], score=scores[(i * 2) % 5], signals={},
                status='pending'))
        db_session.flush()
        everything = db_session.query(SemanticOverlapCandidateDb).filter_by(
            status='pending').all()
        expected = [str(r.id) for r in sorted(everything, key=lambda r: (
            _VERDICT_ORDER.get(r.verdict, 99), -(r.score or 0), r.subject_a_id, r.subject_b_id))]

        seen = []
        for offset in range(0, len(expected), 5):
            page = manager.list_candidates(_everyone, status='pending', limit=5, offset=offset)
            assert page.total == len(expected)
            seen += [c.id for c in page.items]

        assert seen == expected
        assert any(r.score is None for r in everything)

    def test_filters_and_paging(self, db_session, views, manager):
        manager.run_detection()
        total = manager.list_candidates(_everyone).total

        assert manager.list_candidates(_everyone, verdict='variant').total == 1
        assert manager.list_candidates(_everyone, asset_id=views['twin'].id).total == 1
        assert manager.list_candidates(_everyone, search='sales_mv').total >= 1
        page = manager.list_candidates(_everyone, limit=1, offset=1)
        assert (len(page.items), page.total) == (1, total)
        assert page.counts_by_status['pending'] == total


def test_storing_a_definition_checks_it_only_when_the_setting_is_on(
        db_session, views, monkeypatch):
    from src.common.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, 'KPI_CONSISTENCY_INCREMENTAL_CHECK', False)
    _restore(db_session, views['twin'], _yaml('main.sales.orders', [('Gross sales', 'SUM(x)', '')]))
    assert db_session.query(SemanticOverlapRunDb).count() == 0

    monkeypatch.setattr(settings, 'KPI_CONSISTENCY_INCREMENTAL_CHECK', True)
    _restore(db_session, views['twin'], _yaml('main.sales.orders', [('Gross sales', 'SUM(y)', '')]))
    [run] = db_session.query(SemanticOverlapRunDb).all()
    assert (run.triggered_by, run.status) == ('incremental', 'completed')
    assert run.scope == {'asset_id': str(views['twin'].id)}
