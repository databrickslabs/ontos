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

        # Nothing applied, not even in memory (before expire_all drops unflushed changes)
        assert (first.rule, second.rule, recipient.name) == (RULE, RULE, 'Data Stewards')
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


class TestScanFollowsTheDsl:
    """wagnercsantos's review of 2026-12-16: the scan reads the rule as the DSL lexer does."""

    def test_a_list_spanning_lines_is_a_reference(self):
        rule = "MATCH (p:data_product)\nASSERT p.name != ''\nON_FAIL NOTIFY 'self,\n recipient:Priv'"
        parse_rule(rule)  # the DSL accepts it, and the runtime trims each part
        assert references(rule, 'Priv')

        rewritten, count = rename_references(rule, 'Priv', 'Privacy EU')

        assert count == 1
        assert "NOTIFY 'self,\n recipient:Privacy EU'" in rewritten
        parse_rule(rewritten)

    def test_a_commented_out_notify_is_no_reference(self):
        rule = f"{OTHER_RULE}\n# ON_PASS NOTIFY recipient:'Data Stewards'\n# ON_PASS NOTIFY 'recipient:Data Stewards'"
        assert not references(rule, 'Data Stewards')
        rewritten, count = rename_references(rule, 'Data Stewards', 'Stewards EU')
        assert (rewritten, count) == (rule, 0)

    def test_notify_text_inside_another_string_is_no_reference(self):
        rule = (
            "MATCH (p:data_product)\nASSERT p.name != 'NOTIFY recipient:privacy'\n"
            "ON_FAIL FAIL \"then NOTIFY 'recipient:privacy'\""
        )
        parse_rule(rule)
        assert not references(rule, 'privacy')
        assert rename_references(rule, 'privacy', 'other') == (rule, 0)

    def test_a_backslash_in_a_name_is_matched_and_written_back_escaped(self):
        rule = "MATCH (p:data_product)\nASSERT p.name != ''\nON_FAIL NOTIFY recipient:'EMEA\\\\Stewards'"
        assert parse_rule(rule)['on_fail_actions'][0]['recipients'] == 'recipient:EMEA\\Stewards'
        assert references(rule, 'EMEA\\Stewards')

        rewritten, count = rename_references(rule, 'EMEA\\Stewards', 'APAC\\Stewards')

        assert count == 1
        assert parse_rule(rewritten)['on_fail_actions'][0]['recipients'] == 'recipient:APAC\\Stewards'

    def test_a_backslash_in_a_listed_name_is_matched(self):
        rule = "MATCH (p:data_product)\nASSERT p.name != ''\nON_FAIL NOTIFY 'self, recipient:EMEA\\\\Stewards'"
        assert references(rule, 'EMEA\\Stewards')
        rewritten, _ = rename_references(rule, 'EMEA\\Stewards', 'Stewards')
        assert parse_rule(rewritten)['on_fail_actions'][0]['recipients'] == 'self, recipient:Stewards'


class TestRenameErrors:
    def test_an_unrewritable_policy_is_a_coded_error_without_the_parser_text(self, db_session):
        recipient = _recipient(db_session, 'Data Stewards')
        policy = _policy(db_session, RULE, name='Stewardship')

        with (
            patch('src.controller.notification_recipients_manager.rename_references',
                  side_effect=ValueError('Failed to parse rule: Lexer error at line 3')),
            pytest.raises(NotificationRecipientError) as refused,
        ):
            NotificationRecipientsManager().update(
                db_session, recipient.id, _update('Stewards EU'), username='admin@example.com',
            )

        assert refused.value.code == 'notification_recipient_rename_failed'
        assert refused.value.params['policy'] == 'Stewardship'
        assert refused.value.params['policy_id'] == str(policy.id)
        assert 'Lexer' not in str(refused.value) and 'parse' not in str(refused.value)

    def test_the_rename_error_is_translated_in_every_locale(self):
        from pathlib import Path

        locales = Path(__file__).resolve().parents[4] / 'frontend' / 'src' / 'i18n' / 'locales'
        found = sorted(p.parent.name for p in locales.glob('*/settings.json'))
        assert len(found) == 8, found
        for path in locales.glob('*/settings.json'):
            errors = json.loads(path.read_text())['notificationRecipients']['errors']
            text = errors.get('notification_recipient_rename_failed', '')
            assert '{{policy}}' in text and not text.startswith('__TODO__'), path

    def test_the_update_route_audits_the_rewritten_policies(self, db_session):
        from src.routes.notification_recipients_routes import update_notification_recipient

        recipient = _recipient(db_session, 'Data Stewards')
        policy = _policy(db_session, RULE, name='Stewardship')
        _policy(db_session, OTHER_RULE, name='Privacy')
        audit = MagicMock()

        asyncio.run(update_notification_recipient(
            recipient.id, request=MagicMock(), db=db_session, audit_manager=audit,
            current_user=SimpleNamespace(email='admin@example.com', username='admin'),
            recipient=_update('Stewards EU'), _=True,
        ))

        details = audit.log_action.call_args.kwargs['details']
        assert details['previous_name'] == 'Data Stewards'
        assert details['rewritten_policies'] == [{'id': str(policy.id), 'name': 'Stewardship'}]

    def test_an_update_without_a_rename_audits_no_rewritten_policies(self, db_session):
        from src.routes.notification_recipients_routes import update_notification_recipient

        recipient = _recipient(db_session, 'Data Stewards')
        _policy(db_session, RULE, name='Stewardship')
        audit = MagicMock()

        asyncio.run(update_notification_recipient(
            recipient.id, request=MagicMock(), db=db_session, audit_manager=audit,
            current_user=SimpleNamespace(email='admin@example.com', username='admin'),
            recipient=_update('Data Stewards', targets=('other@example.com',)), _=True,
        ))

        details = audit.log_action.call_args.kwargs['details']
        assert 'rewritten_policies' not in details


class TestReferenceValueWithCommas:
    """The runtime splits a NOTIFY's recipients on commas, a reference's value too (Isaac)."""

    RULE = "MATCH (p:data_product)\nASSERT p.name != ''\nON_FAIL NOTIFY recipient:'a, recipient:Priv'"

    def test_each_part_of_a_reference_value_is_a_reference(self):
        assert parse_rule(self.RULE)['on_fail_actions'][0]['recipients'] == 'recipient:a, recipient:Priv'
        assert referenced_names(self.RULE) == ['a', 'Priv']
        assert references(self.RULE, 'priv')

    def test_a_rename_rewrites_a_later_part(self):
        rewritten, count = rename_references(self.RULE, 'Priv', 'Privacy EU')

        assert count == 1
        assert parse_rule(rewritten)['on_fail_actions'][0]['recipients'] == 'recipient:a, recipient:Privacy EU'

    def test_a_rename_rewrites_the_first_part(self):
        rewritten, count = rename_references(self.RULE, 'a', 'b')

        assert count == 1
        assert parse_rule(rewritten)['on_fail_actions'][0]['recipients'] == 'recipient:b, recipient:Priv'


class TestLexerParity:
    def test_a_number_before_notify_is_its_own_token(self):
        # The lexer reads '1' as a NUMBER and NOTIFY as the keyword after it
        rule = "MATCH (p:data_product)\nASSERT p.name != ''\nON_FAIL FAIL 'x' NOTIFY recipient:privacy"
        assert references(rule, 'privacy')
        assert references("x 1NOTIFY recipient:privacy", 'privacy')


class TestRouteAnswers:
    def test_the_refused_delete_reaches_the_client_coded(self, db_session):
        from src.common.api_errors import coded_http_exception_handler
        from src.routes.notification_recipients_routes import delete_notification_recipient

        recipient = _recipient(db_session, 'Data Stewards')
        policy = _policy(db_session, RULE, name='Stewardship')

        with pytest.raises(HTTPException) as answered:
            asyncio.run(delete_notification_recipient(
                recipient.id, request=MagicMock(), db=db_session, audit_manager=MagicMock(),
                current_user=SimpleNamespace(email='admin@example.com'), _=True,
            ))
        response = asyncio.run(coded_http_exception_handler(MagicMock(), answered.value))

        body = json.loads(response.body)['detail']
        assert body['code'] == 'notification_recipient_in_use'
        assert body['params']['policies'] == [{'id': str(policy.id), 'name': 'Stewardship'}]


def test_referencing_policies_skips_rules_without_notify(db_session):
    from src.controller.notification_recipients_manager import NotificationRecipientsManager as M

    _policy(db_session, "MATCH (p:data_product)\nASSERT p.name != 'recipient:Priv'", name='No notify')
    named = _policy(db_session, "MATCH (p:data_product)\nASSERT p.name != ''\nON_FAIL notify recipient:Priv")
    calls = []
    real = references

    def _spy(rule, name):
        calls.append(rule)
        return real(rule, name)

    with patch('src.controller.notification_recipients_manager.references', side_effect=_spy):
        found = M.referencing_policies(db_session, 'Priv')

    assert [p.id for p in found] == [named.id]
    assert all('notify' in rule.lower() for rule in calls)
