"""The product status tools audit a status change as the change-status route does.

``POST /api/data-products/{id}/change-status`` writes ``DEPRECATE`` (with the
deprecation reason, sunset date and replacement) for a deprecation, ``RETIRE`` for
a retirement and ``CHANGE_STATUS`` for any other target. ``update_data_product``
with a status writes the same entries, through Ask Ontos (``ToolRegistry.execute``)
and MCP (``check_tool_permission`` + ``tool.execute``, as ``mcp_routes``).
"""
import asyncio
import uuid
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.common.features import FeatureAccessLevel
from src.controller import audit_manager
from src.controller.data_products_manager import DataProductsManager
from src.controller.lifecycle_fields import LIFECYCLE_AUDIT_ACTIONS
from src.db_models.data_products import DataProductDb
from src.tools.base import ToolCaller, ToolContext, check_tool_permission
from src.tools.registry import create_default_registry

CALLER = ToolCaller(
    email='sue@example.com', auth_path='test',
    permissions={'data-products': FeatureAccessLevel.READ_WRITE},
)


def _ask_ontos(ctx, tool, args):
    return asyncio.run(create_default_registry().execute(tool, ctx, args))


def _mcp(ctx, tool, args):
    impl = create_default_registry().get(tool)
    refusal = check_tool_permission(impl, ctx)
    return refusal or asyncio.run(impl.execute(ctx, **args))


@pytest.fixture(params=['ask_ontos', 'mcp'])
def run(request):
    return {'ask_ontos': _ask_ontos, 'mcp': _mcp}[request.param]


@pytest.fixture
def audit(monkeypatch):
    entries = []
    monkeypatch.setattr(audit_manager, 'log_system_action', lambda **kw: entries.append(kw))
    return entries


def _product(db, status, name='Product'):
    row = DataProductDb(
        id=str(uuid.uuid4()), api_version='v1.0.0', kind='DataProduct', name=name,
        version='1.0.0', status=status, draft_owner_id=CALLER.email,
    )
    db.add(row)
    db.commit()
    return row


@pytest.fixture
def world(db_session):
    products = DataProductsManager(db=db_session, ws_client=MagicMock(),
                                   notifications_manager=MagicMock(), tags_manager=MagicMock())
    products._update_search_index = lambda *a, **k: None
    return SimpleNamespace(db=db_session, products=products)


def _update(world, run, product_id, **args):
    ctx = ToolContext(db=world.db, settings=MagicMock(), caller=CALLER,
                      data_products_manager=world.products)
    return run(ctx, 'update_data_product', {'product_id': product_id, **args})


def test_the_action_map_is_the_one_the_routes_use():
    assert LIFECYCLE_AUDIT_ACTIONS == {'deprecated': 'DEPRECATE', 'retired': 'RETIRE'}


def test_a_deprecation_is_audited_as_deprecate_with_its_details(world, run, audit):
    replacement = _product(world.db, 'active', 'Replacement')
    product = _product(world.db, 'active')
    sunset = date.today() + timedelta(days=30)
    res = _update(world, run, product.id, status='deprecated',
                  deprecation_reason='Superseded', sunset_date=sunset.isoformat(),
                  replacement_id=replacement.id)
    assert res.success is True, res.error
    assert [(e['action'], e['success']) for e in audit] == [('DEPRECATE', True)]
    assert audit[0]['feature'] == 'data-products'
    assert audit[0]['username'] == CALLER.email
    details = audit[0]['details']
    assert details['product_id'] == product.id
    assert details['new_status'] == 'deprecated'
    assert details['deprecation_reason'] == 'Superseded'
    assert details['sunset_date'] == sunset.isoformat()
    assert details['replacement_id'] == replacement.id
    assert details['tool_name'] == 'update_data_product'


def test_a_retirement_is_audited_as_retire(world, run, audit):
    product = _product(world.db, 'deprecated')
    res = _update(world, run, product.id, status='retired')
    assert res.success is True, res.error
    assert [(e['action'], e['success']) for e in audit] == [('RETIRE', True)]
    assert audit[0]['details']['product_id'] == product.id
    assert audit[0]['details']['new_status'] == 'retired'
    # Only a deprecation carries the deprecation details.
    assert 'deprecation_reason' not in audit[0]['details']


def test_a_failed_deprecation_is_audited_as_a_failed_deprecate(world, run, audit):
    product = _product(world.db, 'active')
    res = _update(world, run, product.id, status='deprecated')  # no reason
    assert res.success is False
    assert [(e['action'], e['success']) for e in audit] == [('DEPRECATE', False)]


def test_another_transition_is_still_audited_as_change_status(world, run, audit):
    product = _product(world.db, 'draft')
    res = _update(world, run, product.id, status='proposed')
    assert res.success is True, res.error
    assert [(e['action'], e['success']) for e in audit] == [('CHANGE_STATUS', True)]
    assert audit[0]['details']['new_status'] == 'proposed'
    assert 'deprecation_reason' not in audit[0]['details']


def test_the_schema_lists_retired_as_a_status():
    # A deprecated product retires through change-status, so the tool offers it.
    status = create_default_registry().get('update_data_product').parameters['status']
    assert 'enum' not in status  # any stage key of the group (#1213)
    assert 'retired' in status['description']


# --- A status change the lifecycle refuses (#1121) ----------------------------------

def test_a_draft_to_active_is_refused_for_an_agent_and_names_the_review_move(world, run, audit):
    """Publishing is the UI's: an agent gets a coded refusal that names the review
    action, and the attempt is audited to the caller."""
    product = _product(world.db, 'draft')
    res = _update(world, run, product.id, status='active')
    assert res.success is False
    assert res.error_code == 'agent_status_change_requires_ui'
    assert "set status 'proposed' (the submit_review action)" in res.error
    world.db.refresh(product)
    assert product.status == 'draft'
    assert [(e['action'], e['success'], e['username']) for e in audit] == [
        ('CHANGE_STATUS', False, CALLER.email),
    ]


def test_a_refusal_with_no_legal_path_says_so(world, run, audit):
    product = _product(world.db, 'retired')
    res = _update(world, run, product.id, status='proposed')
    assert res.success is False
    assert res.error_code == 'invalid_status_transition'
    assert "No allowed path leads from 'retired' to 'proposed'." in res.error


def test_an_agent_moves_a_product_through_review_but_does_not_release_it(world, run, audit):
    """A move into an active-category stage is the UI's (#1121): an agent submits,
    starts the review and moves it to approved, and is refused active."""
    product = _product(world.db, 'draft')
    for status in ('proposed', 'under_review', 'approved'):
        res = _update(world, run, product.id, status=status)
        assert res.success is True, res.error
    res = _update(world, run, product.id, status='active')
    assert res.success is False
    assert res.error_code == 'agent_status_change_requires_ui'
    # Not in a draft stage: no submit-review hint
    assert 'submit_review' not in res.error
    world.db.refresh(product)
    assert product.status == 'approved'
    assert [(e['action'], e['success'], e['username']) for e in audit] == [
        ('CHANGE_STATUS', True, CALLER.email),
        ('CHANGE_STATUS', True, CALLER.email),
        ('CHANGE_STATUS', True, CALLER.email),
        ('CHANGE_STATUS', False, CALLER.email),
    ]


def test_an_agent_cannot_publish_an_approved_product(world, run, audit):
    product = _product(world.db, 'approved')
    res = _update(world, run, product.id, status='active')
    assert res.success is False
    assert res.error_code == 'agent_status_change_requires_ui'
    world.db.refresh(product)
    assert product.status == 'approved'
    assert [(e['action'], e['success']) for e in audit] == [('CHANGE_STATUS', False)]


def test_a_field_update_leaves_the_status_alone(world, run, audit):
    product = _product(world.db, 'draft')
    res = _update(world, run, product.id, description='A new purpose')
    assert res.success is True, res.error
    world.db.refresh(product)
    assert product.status == 'draft'
    assert [e['action'] for e in audit] == ['UPDATE']
    assert audit[0]['username'] == CALLER.email


def test_the_next_move_is_the_first_step_of_the_shortest_legal_path(world):
    from src.controller.lifecycle_service import lifecycle_service

    def hint(status, target):
        row = _product(world.db, status)
        return lifecycle_service.next_step_hint(world.db, 'data_product', row, target)

    assert hint('proposed', 'active') == (
        "To reach 'active' from 'proposed', first move to 'under_review' "
        "(the start_review action).")
    # Only through deprecated: the hint says so instead of claiming no path exists
    assert hint('draft', 'retired') == (
        "To reach 'retired' from 'draft', first move to 'deprecated' (the deprecate action).")
    assert hint('retired', 'active') == "No allowed path leads from 'retired' to 'active'."


# --- What counts as approving for an agent (#1121) ----------------------------------

def _stage(key, category, order, initial=False):
    return {'key': key, 'label': key.replace('_', ' ').title(), 'category': category,
            'color': None, 'order': order, 'is_initial': initial}


def _custom_group(db, name, stages, chain, extra=()):
    """A product group with ``stages`` ((key, category), in order), a move from each
    key of ``chain`` to the next, then to a ``retired`` stage (a group needs one), and
    the ``extra`` moves ((from, to))."""
    from src.controller.lifecycle_service import lifecycle_service

    stages, chain = [*stages, ('retired', 'retired')], [*chain, 'retired']
    moves = [*zip(chain, chain[1:]), *extra]
    return lifecycle_service.save_group(db, {
        'name': name, 'description': None, 'entity_type': 'data_product',
        'is_default_for_type': False,
        'stages': [_stage(k, c, i, initial=i == 0) for i, (k, c) in enumerate(stages)],
        'transitions': [{'from_key': a, 'to_key': b} for a, b in moves],
    }, 'admin')


@pytest.fixture
def fresh_lifecycle_cache():
    from src.controller.lifecycle_service import lifecycle_service

    lifecycle_service.invalidate()
    yield
    lifecycle_service.invalidate()


@pytest.mark.parametrize('entity_type', ['data_product', 'data_contract', 'asset'])
def test_in_the_default_groups_only_active_is_approving(db_session, entity_type):
    from src.controller.lifecycle_service import approving_stages, lifecycle_service

    group = lifecycle_service.default_group(db_session, entity_type)
    assert approving_stages(group) == {'active'}


def test_every_active_stage_of_a_custom_group_is_approving(
        db_session, fresh_lifecycle_cache):
    """Every active-category stage is the UI's, not only the first (#1121)."""
    from src.controller.lifecycle_service import approving_stages, lifecycle_service

    row = _custom_group(
        db_session, 'Two active stages',
        [('draft', 'draft'), ('review', 'review'), ('approved', 'review'),
         ('released', 'active'), ('certified', 'active')],
        ['draft', 'review', 'approved', 'released', 'certified'],
    )
    assert approving_stages(lifecycle_service.group(db_session, row.id)) == {
        'released', 'certified'}
    # Saving refuses a group without an active stage; the helper copes with one anyway
    from src.controller.lifecycle_service import Group, Stage

    no_active = Group(id=None, name='x', entity_type='data_product', is_default_for_type=False,
                      stages={'draft': Stage('draft', 'Draft', 'draft', None, 0, True)})
    assert approving_stages(no_active) == set()


def _two_active_stages(db):
    """``draft -> rev``, then ``rev -> live`` and ``rev -> live_eu``, both active."""
    return _custom_group(
        db, 'Two release stages',
        [('draft', 'draft'), ('rev', 'review'), ('live', 'active'), ('live_eu', 'active')],
        ['draft', 'rev', 'live'], extra=[('rev', 'live_eu'), ('live_eu', 'retired')],
    )


@pytest.mark.parametrize('target', ['live', 'live_eu'])
def test_an_agent_cannot_move_a_product_into_any_active_stage(
        world, run, audit, fresh_lifecycle_cache, target):
    """Not only the first active stage: ``live_eu`` is refused as ``live`` is."""
    row = _two_active_stages(world.db)
    product = _product(world.db, 'rev')
    product.lifecycle_stage_group_id = row.id
    world.db.commit()
    res = _update(world, run, product.id, status=target)
    assert res.success is False
    assert res.error_code == 'agent_status_change_requires_ui'
    world.db.refresh(product)
    assert product.status == 'rev'
    assert [(e['action'], e['success']) for e in audit] == [('CHANGE_STATUS', False)]


def test_an_agent_cannot_reactivate_a_deprecated_product(world, run, audit):
    product = _product(world.db, 'deprecated')
    res = _update(world, run, product.id, status='active')
    assert res.success is False
    assert res.error_code == 'agent_status_change_requires_ui'
    world.db.refresh(product)
    assert product.status == 'deprecated'
    assert [(e['action'], e['success']) for e in audit] == [('CHANGE_STATUS', False)]


@pytest.mark.parametrize('stages', [
    # Seeded review keys, no approved stage: approve from proposed reaches under_review
    ['draft', 'proposed', 'under_review', 'active'],
    # No seeded review keys: approve's category fallback from draft reaches review_a
    ['draft', 'review_a', 'review_b', 'active'],
])
def test_in_a_custom_group_without_approved_an_agent_submits_and_starts_review(
        world, run, audit, fresh_lifecycle_cache, stages):
    categories = ['draft', 'review', 'review', 'active']
    row = _custom_group(world.db, 'No approved stage', list(zip(stages, categories)), stages)
    product = _product(world.db, 'draft')
    product.lifecycle_stage_group_id = row.id
    world.db.commit()
    for status in stages[1:3]:
        res = _update(world, run, product.id, status=status)
        assert res.success is True, res.error
    res = _update(world, run, product.id, status='active')
    assert res.success is False
    assert res.error_code == 'agent_status_change_requires_ui'
    world.db.refresh(product)
    assert product.status == stages[2]
    assert [(e['action'], e['success']) for e in audit] == [
        ('CHANGE_STATUS', True), ('CHANGE_STATUS', True), ('CHANGE_STATUS', False),
    ]


def test_a_seeded_key_the_custom_group_lacks_is_an_invalid_transition(
        world, run, audit, fresh_lifecycle_cache):
    """No ``active`` stage in the group: not an agent refusal, just not a stage."""
    row = _custom_group(world.db, 'Released', [('draft', 'draft'), ('released', 'active')],
                        ['draft', 'released'])
    product = _product(world.db, 'draft')
    product.lifecycle_stage_group_id = row.id
    world.db.commit()
    res = _update(world, run, product.id, status='active')
    assert res.error_code == 'invalid_status_transition'
    res = _update(world, run, product.id, status='released')
    assert res.error_code == 'agent_status_change_requires_ui'
    # From the draft stage of a group without a review stage: no review hint
    assert 'submit_review' not in res.error


def test_the_review_hint_names_only_a_move_the_stage_has(world, run, audit, fresh_lifecycle_cache):
    """A draft-category stage that can't reach the review stage gets no review hint."""
    row = _custom_group(
        world.db, 'Parked stage',
        [('draft', 'draft'), ('parked', 'draft'), ('proposed', 'review'), ('active', 'active')],
        ['draft', 'proposed', 'active'], extra=[('draft', 'parked'), ('parked', 'draft')],
    )
    product = _product(world.db, 'parked')
    product.lifecycle_stage_group_id = row.id
    world.db.commit()
    res = _update(world, run, product.id, status='active')
    assert res.error_code == 'agent_status_change_requires_ui'
    assert 'submit_review' not in res.error
    # From draft, which moves to proposed, the hint is there
    product.status = 'draft'
    world.db.commit()
    res = _update(world, run, product.id, status='active')
    assert "set status 'proposed' (the submit_review action)" in res.error


def test_the_next_move_avoids_the_stage_an_agent_is_refused(db_session, fresh_lifecycle_cache):
    """A path through the release stage is the last resort: an agent can't take it."""
    from src.controller.lifecycle_service import lifecycle_service

    row = _custom_group(
        db_session, 'Two ways to deprecated',
        [('draft', 'draft'), ('review', 'review'), ('hold', 'review'), ('hold_2', 'review'),
         ('active', 'active'), ('deprecated', 'deprecated')],
        ['draft', 'review', 'active', 'deprecated'],
        # review -> hold -> hold_2 -> deprecated is longer than review -> active -> ...
        extra=[('review', 'hold'), ('hold', 'hold_2'), ('hold_2', 'deprecated')],
    )
    entity = SimpleNamespace(status='review', lifecycle_stage_group_id=row.id)
    assert lifecycle_service.next_step_hint(db_session, 'data_product', entity, 'deprecated') == (
        "To reach 'deprecated' from 'review', first move to 'hold'.")
    # Only through the release stage: still named, as the UI can take it
    only = _custom_group(db_session, 'Only through released',
                         [('draft', 'draft'), ('released', 'active')], ['draft', 'released'])
    entity = SimpleNamespace(status='draft', lifecycle_stage_group_id=only.id)
    assert lifecycle_service.next_step_hint(db_session, 'data_product', entity, 'retired') == (
        "To reach 'retired' from 'draft', first move to 'released'.")


def test_an_invalid_transition_error_has_no_trailing_space(world, run, audit, monkeypatch):
    from src.tools import data_products as tool_module

    monkeypatch.setattr(tool_module, 'next_step_hint', lambda *a, **k: '')
    product = _product(world.db, 'draft')
    res = _update(world, run, product.id, status='retired')
    assert res.error_code == 'invalid_status_transition'
    assert res.error == res.error.rstrip()


def test_a_target_no_path_leads_to_is_an_invalid_transition_not_a_ui_refusal(world, run, audit):
    """retired -> active: the UI can't make it either, so no 'done in the UI' refusal."""
    product = _product(world.db, 'retired')
    res = _update(world, run, product.id, status='active')
    assert res.success is False
    assert res.error_code == 'invalid_status_transition'
    assert "No allowed path leads from 'retired' to 'active'." in res.error
    world.db.refresh(product)
    assert product.status == 'retired'


def test_a_padded_status_equal_to_the_current_one_is_no_change(world, run, audit):
    product = _product(world.db, 'active')
    res = _update(world, run, product.id, status=' Active ', description='Same stage')
    assert res.success is True, res.error
    world.db.refresh(product)
    assert product.status == 'active'
    assert [(e['action'], e['success']) for e in audit] == [('UPDATE', True)]
