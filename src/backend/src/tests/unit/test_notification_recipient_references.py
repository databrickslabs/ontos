"""Policies that NOTIFY a Notification Recipient by name (#1538).

Deleting a recipient that a policy names is refused with a coded 409 that lists the
policies. Renaming one rewrites those references in the same commit.
"""
import os

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

import asyncio
import json
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from src.common.compliance_dsl import parse_rule
from src.common.compliance_recipient_refs import referenced_names, references, rename_references
from src.controller.notification_recipients_manager import (
    NotificationRecipientError,
    NotificationRecipientInUseError,
    NotificationRecipientsManager,
)
from src.db_models.compliance import CompliancePolicyDb
from src.db_models.notification_recipients import NotificationRecipientDb
from src.models.notification_recipients import NotificationRecipientUpdate

RULE = "MATCH (p:data_product)\nASSERT p.name != ''\nON_FAIL NOTIFY recipient:'Data Stewards'"
OTHER_RULE = "MATCH (p:data_product)\nASSERT p.name != ''\nON_FAIL NOTIFY recipient:privacy"


def _recipient(db, name):
    row = NotificationRecipientDb(
        id=str(uuid.uuid4()), name=name, targets=json.dumps(['stewards@example.com']),
        allowed_role_ids=json.dumps([]), is_active=True,
    )
    db.add(row)
    db.flush()
    return row


def _policy(db, rule, name='P'):
    policy = CompliancePolicyDb(id=str(uuid.uuid4()), name=name, is_active=True, rule=rule)
    db.add(policy)
    db.flush()
    return policy


def _update(name, targets=('stewards@example.com',)):
    return NotificationRecipientUpdate(
        name=name, description=None, targets=list(targets), allowed_role_ids=[], is_active=True,
    )


class TestReferenceHelpers:
    def test_both_spellings_and_quotes_are_references(self):
        rule = f"{RULE}\nON_PASS NOTIFY recipient:privacy"
        assert referenced_names(rule) == ['Data Stewards', 'privacy']

    def test_names_compare_without_case(self):
        assert references(RULE, 'data stewards')
        assert not references(RULE, 'Stewards')

    def test_a_plain_string_recipient_is_not_a_reference(self):
        assert not references("ON_FAIL NOTIFY 'self, entity_owner'", 'self')

    def test_a_recipient_in_a_quoted_list_is_a_reference(self):
        rule = "MATCH (p:data_product)\nASSERT p.name != ''\nON_FAIL NOTIFY 'self, recipient:Data Stewards'"
        assert references(rule, 'data stewards')

        rewritten, count = rename_references(rule, 'Data Stewards', 'Stewards EU')

        assert count == 1
        assert "NOTIFY 'self, recipient:Stewards EU'" in rewritten
        parse_rule(rewritten)

    def test_rename_rewrites_only_the_named_references(self):
        rule = f"{RULE}\nON_PASS NOTIFY recipient:privacy"

        rewritten, count = rename_references(rule, 'data stewards', 'Stewards EU')

        assert count == 1
        assert "NOTIFY recipient:'Stewards EU'" in rewritten
        assert 'recipient:privacy' in rewritten
        parse_rule(rewritten)


class TestDelete:
    def test_a_recipient_a_policy_names_cannot_be_deleted(self, db_session):
        recipient = _recipient(db_session, 'Data Stewards')
        policy = _policy(db_session, RULE, name='Stewardship')

        with pytest.raises(NotificationRecipientInUseError) as refused:
            NotificationRecipientsManager().delete(db_session, recipient.id)

        assert refused.value.code == 'notification_recipient_in_use'
        assert refused.value.params['policies'] == [{'id': str(policy.id), 'name': 'Stewardship'}]
        assert db_session.get(NotificationRecipientDb, recipient.id) is not None

    def test_a_recipient_no_policy_names_is_deleted(self, db_session):
        recipient = _recipient(db_session, 'Unused')
        _policy(db_session, RULE)

        assert NotificationRecipientsManager().delete(db_session, recipient.id) is True
        assert db_session.get(NotificationRecipientDb, recipient.id) is None

    def test_the_delete_route_answers_409_with_the_policies(self, db_session):
        from src.routes.notification_recipients_routes import delete_notification_recipient

        recipient = _recipient(db_session, 'Data Stewards')
        _policy(db_session, RULE, name='Stewardship')

        with pytest.raises(HTTPException) as answered:
            asyncio.run(delete_notification_recipient(
                recipient.id, request=MagicMock(), db=db_session, audit_manager=MagicMock(),
                current_user=SimpleNamespace(email='admin@example.com'), _=True,
            ))

        assert answered.value.status_code == 409
        assert answered.value.detail.startswith("'Data Stewards' is named by 1 compliance policy")


class TestRename:
    def test_a_rename_rewrites_the_policies_in_the_same_commit(self, db_session):
        recipient = _recipient(db_session, 'Data Stewards')
        policy = _policy(db_session, RULE)
        other = _policy(db_session, OTHER_RULE, name='Privacy')

        NotificationRecipientsManager().update(
            db_session, recipient.id, _update('Stewards EU'), username='admin@example.com',
        )

        db_session.expire_all()
        assert db_session.get(NotificationRecipientDb, recipient.id).name == 'Stewards EU'
        assert "NOTIFY recipient:'Stewards EU'" in db_session.get(CompliancePolicyDb, policy.id).rule
        assert db_session.get(CompliancePolicyDb, other.id).rule == OTHER_RULE

    def test_a_failed_rename_changes_nothing(self, db_session):
        recipient = _recipient(db_session, 'Data Stewards')
        first = _policy(db_session, RULE, name='First')
        second = _policy(db_session, RULE, name='Second')
        real = rename_references
        calls = {'n': 0}

        def _second_fails(rule, old, new):
            calls['n'] += 1
            if calls['n'] == 2:
                raise ValueError('rewrite refused')
            return real(rule, old, new)

        with (
            patch('src.controller.notification_recipients_manager.rename_references', side_effect=_second_fails),
            pytest.raises(NotificationRecipientError),
        ):
            NotificationRecipientsManager().update(
                db_session, recipient.id, _update('Stewards EU'), username='admin@example.com',
            )

        db_session.expire_all()
        assert db_session.get(NotificationRecipientDb, recipient.id).name == 'Data Stewards'
        assert db_session.get(CompliancePolicyDb, first.id).rule == RULE
        assert db_session.get(CompliancePolicyDb, second.id).rule == RULE

    def test_a_rename_with_no_references_only_renames(self, db_session):
        recipient = _recipient(db_session, 'Unused')
        _policy(db_session, OTHER_RULE)

        NotificationRecipientsManager().update(
            db_session, recipient.id, _update('Renamed'), username='admin@example.com',
        )

        db_session.expire_all()
        assert db_session.get(NotificationRecipientDb, recipient.id).name == 'Renamed'
