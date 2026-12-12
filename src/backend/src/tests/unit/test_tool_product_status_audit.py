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


def test_an_agent_requests_review_but_does_not_approve(world, run, audit):
    product = _product(world.db, 'draft')
    for status in ('proposed', 'under_review'):
        res = _update(world, run, product.id, status=status)
        assert res.success is True, res.error
    res = _update(world, run, product.id, status='approved')
    assert res.success is False
    assert res.error_code == 'agent_status_change_requires_ui'
    world.db.refresh(product)
    assert product.status == 'under_review'
    assert [(e['action'], e['success'], e['username']) for e in audit] == [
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



def test_the_approving_stages_of_a_custom_group_include_the_review_stage_approve_reaches():
    """A group without an ``approved`` stage: approve resolves to a review stage, which
    an agent must not reach directly either (``approving_stages``)."""
    from types import SimpleNamespace as NS

    from src.controller.lifecycle_service import approving_stages

    cats = {'review_a': 'review', 'approved_x': 'review', 'active': 'active'}
    transitions = {'draft': ['review_a'], 'review_a': ['approved_x'],
                   'approved_x': ['active'], 'active': []}
    stages = {k: NS(key=k, category=c, order=i) for i, (k, c) in enumerate(cats.items())}
    group = NS(
        stages=stages,
        targets=lambda key: [stages[k] for k in transitions.get((key or '').lower(), [])],
        category=lambda key: cats.get((key or '').lower()),
    )
    assert 'approved_x' in approving_stages(group, 'review_a')
    assert 'review_a' not in approving_stages(group, 'review_a')
