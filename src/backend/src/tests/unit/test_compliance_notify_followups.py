"""Compliance NOTIFY follow-ups (#1448 review): owner recipients without approval rules."""

import os

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import uuid
from unittest.mock import patch

import pytest

from src.common.compliance_actions import ActionContext, NotifyAction
from src.common.compliance_notifications import ComplianceRunNotifier
from src.common.notification_audience import NotifyAudience
from src.db_models.notifications import NotificationDb

RUN_USER = 'steward@example.com'


def _notifier(db, run_user=RUN_USER):
    return ComplianceRunNotifier(
        db, policy_id='pol-1', policy_name='P', run_id='run-1',
        audience=NotifyAudience(email=None, is_admin=True, role_ids=frozenset()), run_user=run_user,
    )


def _context(notifier, entity_type='data_product', entity_id='p1', name='Orders', **fields):
    return ActionContext(
        entity={'type': entity_type, 'id': entity_id, 'name': name, **fields},
        entity_type=entity_type,
        entity_id=entity_id,
        rule_id='rule-1',
        rule_name='P',
        passed=False,
        notification_manager=notifier,
    )


def _recipients(db):
    return sorted(n.recipient for n in db.query(NotificationDb).all())


def _domain_owners(db, entity_type, entity_id, emails):
    from src.db_models.business_owners import BusinessOwnerDb
    from src.db_models.business_roles import BusinessRoleDb
    from src.db_models.domain_associations import EntityDomainAssociationDb

    domain_id = f'dom-{uuid.uuid4().hex[:6]}'
    role = BusinessRoleDb(id=uuid.uuid4(), name=f'Steward {uuid.uuid4().hex[:4]}')
    db.add(role)
    db.add(EntityDomainAssociationDb(
        domain_id=domain_id, entity_id=entity_id, entity_type=entity_type, is_primary=True,
    ))
    db.flush()
    for email in emails:
        db.add(BusinessOwnerDb(
            id=uuid.uuid4(), object_type='data_domain', object_id=domain_id,
            user_email=email, role_id=role.id, is_active=True,
        ))
    db.flush()


# --- 1. domain_owners / ContractApprover: the owners, no approval rules -----------

class TestOwnerRecipients:
    def test_domain_owners_keep_the_run_user(self, db_session):
        _domain_owners(db_session, 'data_product', 'p1', [RUN_USER, 'other@example.com'])
        notifier = _notifier(db_session)

        assert NotifyAction('domain_owners').execute(_context(notifier)).success is True
        notifier.flush(failed=1, passed=0)

        assert _recipients(db_session) == ['other@example.com', RUN_USER]

    def test_contract_approver_without_owners_fails_without_a_fallback(self, db_session):
        notifier = _notifier(db_session)

        result = NotifyAction('ContractApprover').execute(
            _context(notifier, entity_type='data_contract', entity_id='c1'),
        )

        assert (result.success, result.code) == (False, 'notify_no_recipients')
        assert notifier.flush(failed=1, passed=0) == 0

    def test_an_app_role_of_that_name_wins(self, db_session):
        from src.db_models.settings import AppRoleDb

        role = AppRoleDb(id=str(uuid.uuid4()), name='Domain Owners')
        db_session.add(role)
        db_session.flush()
        _domain_owners(db_session, 'data_product', 'p1', ['other@example.com'])
        notifier = _notifier(db_session)

        assert NotifyAction('domain_owners').execute(_context(notifier)).success is True
        notifier.flush(failed=1, passed=0)

        row = db_session.query(NotificationDb).one()
        assert (row.recipient, row.recipient_role_id) == ('Domain Owners', role.id)

    def test_domain_owners_without_owners_fails(self, db_session):
        notifier = _notifier(db_session)

        result = NotifyAction('domain_owners').execute(_context(notifier))

        assert (result.success, result.code) == (False, 'notify_no_recipients')
        assert _recipients(db_session) == []


# --- 2. names only of the entities the recipient can read ------------------------

def _product(db, status, draft_owner=None, name=None):
    from src.db_models.data_products import DataProductDb

    product_id = str(uuid.uuid4())
    db.add(DataProductDb(
        id=product_id, name=name or f'{status}-{product_id[:4]}', version='1.0.0',
        status=status, draft_owner_id=draft_owner, version_family_id=product_id,
    ))
    db.flush()
    return product_id


def _failed_names(db, recipient):
    import json

    row = db.query(NotificationDb).filter_by(recipient=recipient).one()
    lines = json.loads(row.data)['i18n']['descriptionLines']
    return row, lines[1]['params']['names']


def _notify_products(db, recipients, products, run_user=RUN_USER):
    notifier = _notifier(db, run_user=run_user)
    for product_id, name in products:
        result = NotifyAction(recipients).execute(
            _context(notifier, entity_id=product_id, name=name),
        )
        assert result.success is True
    notifier.flush(failed=len(products), passed=0)


class TestListedNamesAreReadable:
    def test_a_consumer_sees_published_names_and_a_count_of_the_rest(self, db_session):
        active = _product(db_session, 'active')
        draft = _product(db_session, 'draft')
        personal = _product(db_session, 'draft', draft_owner='someone@example.com')

        _notify_products(db_session, 'consumer@example.com', [
            (active, 'Orders'), (draft, 'Secret draft'), (personal, 'Personal draft'),
        ])

        row, names = _failed_names(db_session, 'consumer@example.com')
        assert names['key'] == 'notifications:complianceRun.namesWithMore'
        assert names['params'] == {'names': 'Orders', 'count': '2'}
        assert 'Secret draft' not in row.description and 'Personal draft' not in row.description
        assert row.link == '/compliance/runs/run-1'

    def test_the_draft_owner_sees_their_draft(self, db_session):
        mine = _product(db_session, 'draft', draft_owner='me@example.com')

        _notify_products(db_session, 'me@example.com', [(mine, 'My draft')])

        _, names = _failed_names(db_session, 'me@example.com')
        assert names == {'text': 'My draft'}

    def test_only_hidden_entities_are_only_counted(self, db_session):
        draft = _product(db_session, 'draft')

        _notify_products(db_session, 'consumer@example.com', [(draft, 'Secret draft')])

        row, names = _failed_names(db_session, 'consumer@example.com')
        assert names['key'] == 'notifications:complianceRunVisibility.notShown'
        assert names['params'] == {'count': '1'}
        assert 'Secret draft' not in row.description

    def test_a_role_recipient_sees_only_what_every_reader_sees(self, db_session):
        from src.db_models.settings import AppRoleDb

        role = AppRoleDb(id=str(uuid.uuid4()), name=f'Readers {uuid.uuid4().hex[:4]}')
        db_session.add(role)
        db_session.flush()
        active = _product(db_session, 'active')
        draft = _product(db_session, 'draft')

        _notify_products(db_session, role.name, [(active, 'Orders'), (draft, 'Secret draft')])

        _, names = _failed_names(db_session, role.name)
        assert names['params'] == {'names': 'Orders', 'count': '1'}

    def test_each_resolved_user_is_checked_on_their_own(self, db_session):
        mine = _product(db_session, 'draft', draft_owner='me@example.com')

        _notify_products(
            db_session, 'me@example.com, consumer@example.com', [(mine, 'My draft')],
        )

        assert _failed_names(db_session, 'me@example.com')[1] == {'text': 'My draft'}
        assert _failed_names(db_session, 'consumer@example.com')[1]['params'] == {'count': '1'}

    def test_a_failed_read_check_names_nothing_and_keeps_the_session(self, db_session):
        from unittest.mock import patch

        active = _product(db_session, 'active')
        with patch(
            'src.routes.business_lineage_routes.build_lineage_access',
            side_effect=RuntimeError('gate broke'),
        ):
            _notify_products(db_session, 'consumer@example.com', [(active, 'Orders')])

        row, names = _failed_names(db_session, 'consumer@example.com')
        assert names['params'] == {'count': '1'}  # readable, but the check failed
        assert 'Orders' not in row.description
        assert db_session.query(NotificationDb).count() == 1  # the session still works

    def test_contracts_use_the_contract_list_visibility(self, db_session):
        from src.db_models.data_contracts import DataContractDb

        ids = {}
        for status in ('active', 'draft'):
            ids[status] = str(uuid.uuid4())
            db_session.add(DataContractDb(
                id=ids[status], name=status, version='1.0.0', status=status,
                version_family_id=ids[status],
            ))
        db_session.flush()
        notifier = _notifier(db_session)
        for status, name in (('active', 'Orders contract'), ('draft', 'Draft contract')):
            assert NotifyAction('consumer@example.com').execute(
                _context(notifier, entity_type='data_contract', entity_id=ids[status], name=name),
            ).success is True
        notifier.flush(failed=2, passed=0)

        _, names = _failed_names(db_session, 'consumer@example.com')
        assert names['params'] == {'names': 'Orders contract', 'count': '1'}


# --- 3. 'owner' of a Unity Catalog object is its UC owner -------------------------

class TestUnityCatalogOwner:
    def test_owner_of_a_table_is_its_uc_owner(self, db_session):
        notifier = _notifier(db_session)
        context = _context(
            notifier, entity_type='table', entity_id='main.sales.orders', name='orders',
            owner='uc-owner@example.com',
        )

        result = NotifyAction('owner').execute(context)
        notifier.flush(failed=1, passed=0)

        assert result.success is True
        _, names = _failed_names(db_session, 'uc-owner@example.com')
        assert names == {'text': 'orders'}  # the owner can read the table

    def test_another_user_is_not_told_the_table_name(self, db_session):
        notifier = _notifier(db_session)
        context = _context(
            notifier, entity_type='table', entity_id='main.sales.orders', name='orders',
            owner='uc-owner@example.com',
        )

        assert NotifyAction('consumer@example.com').execute(context).success is True
        notifier.flush(failed=1, passed=0)

        assert _failed_names(db_session, 'consumer@example.com')[1]['params'] == {'count': '1'}


def _author_notifier(db, is_admin=False):
    audience = NotifyAudience(email='writer@example.com', is_admin=is_admin, role_ids=frozenset({'role-w'}))
    return ComplianceRunNotifier(
        db, policy_id='pol-1', policy_name='P', run_id='run-1', audience=audience, run_user=RUN_USER,
    )


def _group_owned_catalog(notifier):
    return _context(notifier, entity_type='catalog', entity_id='main', name='main', owner='all-staff')


class TestOwnerGroupForNonAdmins:
    """#1500 review: a UC owner that is a group is no target for a non-admin's 'owner'."""

    def test_a_non_admin_owner_does_not_reach_a_group_uc_owner(self, db_session):
        notifier = _author_notifier(db_session)

        result = NotifyAction('owner').execute(_group_owned_catalog(notifier))
        notifier.flush(failed=1, passed=0)

        # Falls back to the entity's owners (never a group); the catalog has none
        assert (result.success, result.code) == (False, 'notify_no_recipients')
        assert 'all-staff' not in _recipients(db_session)

    def test_the_fallback_is_the_entity_owners(self, db_session):
        notifier = _author_notifier(db_session)
        resolver = 'src.common.workflow_executor._resolve_role_to_users'
        with patch(resolver, return_value=[('owner@example.com', None)]) as resolve:
            assert notifier._resolve('owner', _group_owned_catalog(notifier)) == [('owner@example.com', None)]
        assert resolve.call_args.args[1] == 'entity_owner'

    def test_a_non_admin_owner_reaches_a_user_uc_owner(self, db_session):
        notifier = _author_notifier(db_session)
        context = _context(
            notifier, entity_type='table', entity_id='main.sales.orders', name='orders',
            owner='uc-owner@example.com',
        )

        assert NotifyAction('owner').execute(context).success is True
        notifier.flush(failed=1, passed=0)

        assert _recipients(db_session) == ['uc-owner@example.com']

    def test_an_admin_owner_still_reaches_the_group(self, db_session):
        notifier = _author_notifier(db_session, is_admin=True)

        assert NotifyAction('owner').execute(_group_owned_catalog(notifier)).success is True
        notifier.flush(failed=1, passed=0)

        assert _recipients(db_session) == ['all-staff']

    def test_an_admin_curated_recipient_may_reach_the_group(self, db_session):
        import json

        from src.db_models.notification_recipients import NotificationRecipientDb

        db_session.add(NotificationRecipientDb(
            name='Catalog owners', targets=json.dumps(['owner']),
            allowed_role_ids=json.dumps(['role-w']), is_active=True,
        ))
        db_session.flush()
        notifier = _author_notifier(db_session)

        assert NotifyAction('recipient:Catalog owners').execute(_group_owned_catalog(notifier)).success is True
        notifier.flush(failed=1, passed=0)

        assert _recipients(db_session) == ['all-staff']


class TestRecipientCache:
    def test_entity_dependent_targets_resolve_per_entity(self, db_session):
        import json

        from src.db_models.notification_recipients import NotificationRecipientDb

        db_session.add(NotificationRecipientDb(
            name='Owners', targets=json.dumps(['entity_owner']), allowed_role_ids='[]', is_active=True,
        ))
        db_session.flush()
        notifier = _notifier(db_session)
        resolver = 'src.common.workflow_executor._resolve_role_to_users'
        with patch(resolver, side_effect=lambda db, spec, ctx: [(f'{ctx.entity_id}-owner@example.com', None)]):
            first = notifier._resolve('recipient:Owners', _context(notifier, entity_id='p1'))
            second = notifier._resolve('recipient:Owners', _context(notifier, entity_id='p2'))

        assert first == [('p1-owner@example.com', None)]
        assert second == [('p2-owner@example.com', None)]


# --- 4. recipient keywords ignore case; unknown names fail --------------------------

class TestRecipientTokens:
    def test_keywords_match_without_case(self, db_session):
        from src.db_models.business_owners import BusinessOwnerDb
        from src.db_models.business_roles import BusinessRoleDb

        role = BusinessRoleDb(id=uuid.uuid4(), name='Data Owner')
        db_session.add(role)
        db_session.flush()
        db_session.add(BusinessOwnerDb(
            id=uuid.uuid4(), object_type='data_domain', object_id='dom-1',
            user_email='domain-owner@example.com', role_id=role.id, is_active=True,
        ))
        db_session.flush()
        notifier = _notifier(db_session)
        context = _context(notifier, entity_type='domain', entity_id='dom-1', name='Sales')

        for token in ('Owner', 'Entity_Owner', 'ENTITY OWNER', 'Requester'):
            assert NotifyAction(token).execute(context).success is True, token
        notifier.flush(failed=1, passed=0)

        assert _recipients(db_session) == ['domain-owner@example.com', RUN_USER]

    def test_an_unknown_name_is_a_coded_failure(self, db_session):
        notifier = _notifier(db_session)

        result = NotifyAction('a@example.com, nobody-here').execute(_context(notifier))

        assert (result.success, result.code) == (False, 'notify_unknown_recipient')
        assert result.params == {'recipient': 'nobody-here'}
        assert notifier.flush(failed=1, passed=0) == 0

    def test_a_group_is_written_with_its_prefix(self, db_session):
        notifier = _notifier(db_session)

        assert NotifyAction('group:data-engineers').execute(_context(notifier)).success is True
        notifier.flush(failed=1, passed=0)

        assert _recipients(db_session) == ['data-engineers']

    @pytest.mark.parametrize('spelling, canonical', [
        ('Entity Owner', 'entity_owner'), ('ENTITY OWNER', 'entity_owner'), ('Owner', 'owner'),
    ])
    def test_owner_spellings_resolve_as_the_canonical_token(self, db_session, spelling, canonical):
        # The audience check (test_notification_recipients) accepts the same spellings
        notifier = _notifier(db_session)
        resolver = 'src.common.workflow_executor._resolve_role_to_users'
        with patch(resolver, return_value=[('owner@example.com', None)]) as resolve:
            assert notifier._resolve(spelling, _context(notifier)) == [('owner@example.com', None)]
        assert resolve.call_args.args[1] == canonical

    def test_self_spellings_resolve_to_the_author(self, db_session):
        audience = NotifyAudience(email='author@example.com', is_admin=False, role_ids=frozenset())
        notifier = ComplianceRunNotifier(
            db_session, policy_id='pol-1', policy_name='P', run_id='run-1', audience=audience, run_user=RUN_USER,
        )
        for spelling in ('self', 'Self', 'SELF', 'S_E_L_F'):
            assert notifier._resolve(spelling, _context(notifier)) == [('author@example.com', None)], spelling

    def test_an_app_role_name_still_resolves(self, db_session):
        from src.db_models.settings import AppRoleDb

        role = AppRoleDb(id=str(uuid.uuid4()), name='Data Readers')
        db_session.add(role)
        db_session.flush()
        notifier = _notifier(db_session)

        assert NotifyAction('data_readers').execute(_context(notifier)).success is True
        notifier.flush(failed=1, passed=0)

        row = db_session.query(NotificationDb).one()
        assert (row.recipient, row.recipient_role_id) == ('Data Readers', role.id)


# --- 3. AssetOwner / ContractApprover with owners, business roles --------------------

def _entity_owners(db, entity_type, entity_id, emails):
    from src.db_models.business_owners import BusinessOwnerDb
    from src.db_models.business_roles import BusinessRoleDb

    role = db.query(BusinessRoleDb).filter(BusinessRoleDb.name == 'Data Owner').first()
    if role is None:
        role = BusinessRoleDb(id=uuid.uuid4(), name='Data Owner')
        db.add(role)
        db.flush()
    for email in emails:
        db.add(BusinessOwnerDb(
            id=uuid.uuid4(), object_type=entity_type, object_id=entity_id,
            user_email=email, role_id=role.id, is_active=True,
        ))
    db.flush()


class TestOwnerTokensWithOwners:
    def test_contract_approver_notifies_the_owners_run_user_included(self, db_session):
        _entity_owners(db_session, 'data_contract', 'c1', [RUN_USER, 'owner@example.com'])
        notifier = _notifier(db_session)

        result = NotifyAction('ContractApprover').execute(
            _context(notifier, entity_type='data_contract', entity_id='c1'),
        )
        notifier.flush(failed=1, passed=0)

        assert result.success is True
        assert _recipients(db_session) == ['owner@example.com', RUN_USER]

    def test_an_app_role_named_contract_approver_wins(self, db_session):
        from src.db_models.settings import AppRoleDb

        role = AppRoleDb(id=str(uuid.uuid4()), name='ContractApprover')
        db_session.add(role)
        db_session.flush()
        _entity_owners(db_session, 'data_contract', 'c1', ['owner@example.com'])
        notifier = _notifier(db_session)

        NotifyAction('ContractApprover').execute(
            _context(notifier, entity_type='data_contract', entity_id='c1'),
        )
        notifier.flush(failed=1, passed=0)

        row = db_session.query(NotificationDb).one()
        assert (row.recipient, row.recipient_role_id) == ('ContractApprover', role.id)

    def test_asset_owner_is_the_owners_run_user_included(self, db_session):
        _entity_owners(db_session, 'data_contract', 'c1', [RUN_USER, 'owner@example.com'])
        notifier = _notifier(db_session)

        result = NotifyAction('AssetOwner').execute(
            _context(notifier, entity_type='data_contract', entity_id='c1'),
        )
        notifier.flush(failed=1, passed=0)

        assert result.success is True
        assert _recipients(db_session) == ['owner@example.com', RUN_USER]

    def test_asset_owner_without_owners_fails_without_a_fallback(self, db_session):
        notifier = _notifier(db_session)

        result = NotifyAction('asset_owners').execute(
            _context(notifier, entity_type='data_contract', entity_id='c1'),
        )

        assert (result.success, result.code) == (False, 'notify_no_recipients')
        assert notifier.flush(failed=1, passed=0) == 0

    def test_asset_owner_is_resolved_for_each_entity(self, db_session):
        _entity_owners(db_session, 'data_contract', 'c1', ['one@example.com'])
        _entity_owners(db_session, 'data_contract', 'c2', ['two@example.com'])
        notifier = _notifier(db_session)

        for entity_id in ('c1', 'c2'):
            NotifyAction('AssetOwner').execute(
                _context(notifier, entity_type='data_contract', entity_id=entity_id),
            )
        notifier.flush(failed=1, passed=0)

        assert _recipients(db_session) == ['one@example.com', 'two@example.com']

    def test_a_business_role_token_notifies_the_holder(self, db_session):
        # The business-role lookup itself filters a UUID column by string, which the
        # SQLite test database can't run (see test_business_role_approvers.py)
        from unittest.mock import patch

        notifier = _notifier(db_session)
        resolved = [('custodian@example.com', 'role-1')]

        with patch(
            'src.common.workflow_executor._resolve_role_to_users', return_value=resolved,
        ) as resolver:
            result = NotifyAction('business:role-1').execute(_context(notifier))
        notifier.flush(failed=1, passed=0)

        assert result.success is True
        assert resolver.call_args.args[1] == 'business:role-1'
        assert _recipients(db_session) == ['custodian@example.com']


class TestRecipientsSavedThroughTheApi:
    """#1500 review: recipients saved the way Settings saves them, then used by NOTIFY.

    A group picked in Settings was saved bare (``stewards``), which the notifier
    reads as an app role and refuses; it is saved as ``group:<name>`` now. And
    the curated owner path was reachable only for a row inserted directly:
    saving ``owner`` through the manager was refused.
    """

    def _save(self, db, name, targets, allowed_role_ids=()):
        from src.controller.notification_recipients_manager import NotificationRecipientsManager
        from src.models.notification_recipients import NotificationRecipientCreate

        return NotificationRecipientsManager().create(
            db, NotificationRecipientCreate(
                name=name, targets=list(targets), allowed_role_ids=list(allowed_role_ids)),
            username='admin@example.com',
        )

    def _writer_role(self, db):
        import json

        from src.db_models.settings import AppRoleDb

        role = AppRoleDb(id='role-w', name=f'NR writer {uuid.uuid4().hex[:4]}', assigned_groups='[]',
                         feature_permissions=json.dumps({'compliance': 'Read/Write'}))
        db.add(role)
        db.flush()
        return role

    def test_a_group_picked_in_settings_reaches_the_group(self, db_session):
        # The value the Settings picker writes for a directory group (workflowPrincipalValue)
        self._save(db_session, 'Stewards', ['group:stewards', 'rita@example.com'])
        notifier = _notifier(db_session)

        result = NotifyAction('recipient:Stewards').execute(_context(notifier))
        notifier.flush(failed=1, passed=0)

        assert result.success is True, result
        assert _recipients(db_session) == ['rita@example.com', 'stewards']

    def test_a_group_name_with_a_comma_is_read_back(self, db_session):
        self._save(db_session, 'Comma group', ['group:sales%2C emea'])
        notifier = _notifier(db_session)

        assert NotifyAction('recipient:Comma group').execute(_context(notifier)).success is True
        notifier.flush(failed=1, passed=0)
        assert _recipients(db_session) == ['sales, emea']

    def test_a_bare_group_name_is_no_target_the_notifier_can_resolve(self, db_session):
        # Why the prefix matters: a bare name is an app role, and there is none
        self._save(db_session, 'Bare', ['stewards'])
        notifier = _notifier(db_session)

        result = NotifyAction('recipient:Bare').execute(_context(notifier))

        assert (result.success, result.code) == (False, 'notify_unknown_recipient')

    def test_an_owner_recipient_saved_by_an_admin_reaches_a_group_owner(self, db_session):
        self._writer_role(db_session)
        self._save(db_session, 'Catalog owners', ['owner'], allowed_role_ids=['role-w'])
        notifier = _author_notifier(db_session)  # a non-admin author with role-w

        assert NotifyAction('recipient:Catalog owners').execute(_group_owned_catalog(notifier)).success is True
        notifier.flush(failed=1, passed=0)

        assert _recipients(db_session) == ['all-staff']

    @pytest.mark.parametrize('token', ['owner', 'entity_owner', 'Entity Owner'])
    def test_the_owner_tokens_can_be_saved(self, db_session, token):
        import json

        saved = self._save(db_session, f'Owners {uuid.uuid4().hex[:4]}', [token])
        assert json.loads(saved.targets) == [token]

    @pytest.mark.parametrize('token', ['requester', 'reviewer', 'self', 'domain_owner', 'asset_owner'])
    def test_the_other_entity_dependent_tokens_are_still_refused(self, db_session, token):
        from src.controller.notification_recipients_manager import NotificationRecipientTargetError

        with pytest.raises(NotificationRecipientTargetError):
            self._save(db_session, f'Refused {uuid.uuid4().hex[:4]}', [token])


class TestReviewPassFollowUps:
    """From the review pass on the notification recipients (#1500)."""

    def test_a_recipient_naming_a_recipient_fails_instead_of_recursing(self, db_session):
        import json

        from src.db_models.notification_recipients import NotificationRecipientDb

        # Only a row written around the API can hold this (the API refuses it)
        db_session.add(NotificationRecipientDb(
            name='Loop', targets=json.dumps(['recipient:Loop']), allowed_role_ids='[]', is_active=True,
        ))
        db_session.flush()
        notifier = _notifier(db_session)

        result = NotifyAction('recipient:Loop').execute(_context(notifier))

        assert (result.success, result.code) == (False, 'notify_unknown_recipient')

    def test_user_prefixed_own_email_is_the_author(self, db_session):
        from src.common.notification_audience import target_violation

        audience = NotifyAudience(email='writer@example.com', is_admin=False, role_ids=frozenset())
        assert target_violation(db_session, 'user:Writer@example.com', audience) is None
        assert target_violation(db_session, 'user:other@example.com', audience) is not None

    def test_a_team_role_counts_for_the_recipient_allow_list(self, db_session):
        from src.common.notification_audience import audience_for

        with patch('src.common.notification_audience._team_role_ids', return_value=['role-team']), \
                patch('src.common.notification_audience.feature_admin_offline', return_value=False):
            audience = audience_for(db_session, 'writer@example.com', ['writers'])
        assert 'role-team' in audience.role_ids

    def test_a_failed_team_lookup_leaves_the_session_usable(self, db_session):
        from src.common.notification_audience import _team_role_ids
        from src.db_models.settings import AppRoleDb

        import json
        import uuid

        kept = AppRoleDb(name=f'Kept {uuid.uuid4().hex[:8]}', feature_permissions=json.dumps({}))
        db_session.add(kept)
        db_session.flush()
        marker = f'Lookup write {uuid.uuid4().hex[:8]}'

        def failing_lookup(_manager, db, _user, _groups):
            # A write, then a failure: only the lookup's savepoint is rolled back
            db.add(AppRoleDb(name=marker, feature_permissions=json.dumps({})))
            db.flush()
            raise RuntimeError('boom')

        with patch('src.common.notification_audience._team_override_rows', side_effect=failing_lookup):
            assert _team_role_ids(db_session, 'writer@example.com', ['writers']) == []

        # Without the savepoint the lookup's row would still be there
        assert db_session.query(AppRoleDb).filter(AppRoleDb.name == marker).count() == 0
        # The caller's own work is kept and the session still runs queries
        assert db_session.query(AppRoleDb).filter(AppRoleDb.name == kept.name).count() == 1
