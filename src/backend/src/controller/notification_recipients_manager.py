"""Notification Recipients (#1450): named NOTIFY targets that admins define in Settings.

A recipient is usable by an author whose roles are on its allow-list (admins always can).
Targets are static: entity-dependent tokens (owners, requester, self, business roles,
other recipients) are refused, since a recipient is shared by every policy that names it.
"""
import json
import re
from typing import List, Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.common.api_errors import CodedValueError
from src.common.compliance_recipient_refs import references, rename_references
from src.common.notification_audience import (
    ENTITY_DEPENDENT_TOKENS, OWNER_TOKENS, NotifyAudience, normalized,
)
from src.common.logging import get_logger
from src.common.timestamps import utc_now
from src.db_models.compliance import CompliancePolicyDb
from src.db_models.notification_recipients import NotificationRecipientDb
from src.db_models.settings import AppRoleDb
from src.models.notification_recipients import NotificationRecipientCreate, NotificationRecipientUpdate
from src.repositories.notification_recipient_repository import json_list, notification_recipient_repo

logger = get_logger(__name__)

_MAX_TARGETS = 100
_MAX_TARGET_LENGTH = 256
_NAME_FORBIDDEN = re.compile(r"[,'\"\x00-\x1f]")


class NotificationRecipientError(CodedValueError):
    """A recipient that can't be saved as given (the message is the English fallback)."""


class NotificationRecipientNameTakenError(NotificationRecipientError):
    code = 'notification_recipient_name_taken'


class NotificationRecipientNameError(NotificationRecipientError):
    code = 'notification_recipient_name_invalid'


class NotificationRecipientTargetError(NotificationRecipientError):
    code = 'notification_recipient_target_invalid'


class NotificationRecipientRoleError(NotificationRecipientError):
    code = 'notification_recipient_role_unknown'


class NotificationRecipientInUseError(NotificationRecipientError):
    """The recipient is named by compliance policies, so it can't be deleted (#1538).

    ``policies``: ``[{id, name}]`` of the policies that reference it.
    """
    code = 'notification_recipient_in_use'


class NotificationRecipientRenameError(NotificationRecipientError):
    """A policy that names the recipient can't be re-pointed to its new name.

    ``policy``/``policy_id``: that policy. The rename saves nothing.
    """
    code = 'notification_recipient_rename_failed'


def _clean_name(name: str) -> str:
    cleaned = name.strip()
    if not cleaned or _NAME_FORBIDDEN.search(cleaned):
        raise NotificationRecipientNameError(
            "Name must not be empty, and must not contain commas, quotes or control characters",
        )
    return cleaned


def _clean_targets(targets: List[str]) -> List[str]:
    cleaned: List[str] = []
    for raw in targets:
        target = (raw or '').strip()
        if not target:
            continue
        key = normalized(target)
        if (
            len(target) > _MAX_TARGET_LENGTH
            or ',' in target
            # The entity's owners are allowed: admins curate recipients, so one may
            # reach a group UC owner (the notifier's curated path); the other
            # entity-dependent tokens name a workflow's people, not an entity's
            or (key in ENTITY_DEPENDENT_TOKENS and key not in OWNER_TOKENS)
            or target.lower().startswith(('business:', 'recipient:'))
            # A prefix without a name resolves to nobody at run time
            or (target.lower().startswith(('group:', 'user:')) and not target.split(':', 1)[1].strip())
        ):
            raise NotificationRecipientTargetError(
                f"'{target}' can't be a target: targets are emails, groups, roles "
                "or the entity's owners",
                target=target,
            )
        if target not in cleaned:
            cleaned.append(target)
    if len(cleaned) > _MAX_TARGETS:
        raise NotificationRecipientTargetError(f"A recipient has at most {_MAX_TARGETS} targets")
    return cleaned


def _clean_role_ids(db: Session, role_ids: List[str]) -> List[str]:
    cleaned: List[str] = []
    for role_id in (str(r).strip() for r in role_ids):
        if not role_id or role_id in cleaned:
            continue
        if db.query(AppRoleDb).filter(AppRoleDb.id == role_id).first() is None:
            raise NotificationRecipientRoleError(f"App role '{role_id}' does not exist", role=role_id)
        cleaned.append(role_id)
    return cleaned


class NotificationRecipientsManager:
    def list(self, db: Session) -> List[NotificationRecipientDb]:
        return notification_recipient_repo.list_all(db)

    def get(self, db: Session, recipient_id: str) -> Optional[NotificationRecipientDb]:
        return notification_recipient_repo.get(db, recipient_id)

    def _check_name(self, db: Session, name: str, exclude_id: Optional[str] = None) -> None:
        if notification_recipient_repo.get_by_name(db, name, exclude_id=exclude_id) is not None:
            raise NotificationRecipientNameTakenError(f"A notification recipient named '{name}' already exists")

    def create(self, db: Session, data: NotificationRecipientCreate, *, username: Optional[str]) -> NotificationRecipientDb:
        name = _clean_name(data.name)
        self._check_name(db, name)
        obj_in = {
            'name': name,
            'description': data.description,
            'targets': _dump(_clean_targets(data.targets)),
            'allowed_role_ids': _dump(_clean_role_ids(db, data.allowed_role_ids)),
            'is_active': data.is_active,
            'created_by': username,
            'updated_by': username,
        }
        created = notification_recipient_repo.create(db, obj_in=obj_in)
        self._commit(db)
        db.refresh(created)
        return created

    @staticmethod
    def _commit(db: Session) -> None:
        # Two concurrent creates of one name both pass _check_name; the case-insensitive unique index
        # keeps one, and the other is the coded name-taken error, not a 500
        try:
            db.commit()
        except IntegrityError as e:
            db.rollback()
            raise NotificationRecipientNameTakenError('A notification recipient with this name already exists') from e

    @staticmethod
    def referencing_policies(db: Session, name: str) -> List[CompliancePolicyDb]:
        """The compliance policies whose NOTIFY actions name the recipient ``name``."""
        # A reference sits in a NOTIFY action, and the keyword can't be escaped, so a
        # rule without the word names no recipient: only the others are scanned
        candidates = db.query(CompliancePolicyDb).filter(CompliancePolicyDb.rule.ilike('%notify%')).all()
        return [p for p in candidates if references(p.rule or '', name)]

    def update(
        self, db: Session, recipient_id: str, data: NotificationRecipientUpdate, *, username: Optional[str],
        rewritten_policies: Optional[List[dict]] = None,
    ) -> Optional[NotificationRecipientDb]:
        """Save the recipient; a rename re-points the policies that name it, in the same commit.

        ``rewritten_policies``, when given, receives ``{id, name}`` of each policy the
        rename rewrote (for the audit entry).
        """
        existing = self.get(db, recipient_id)
        if existing is None:
            return None
        # Validate everything before touching the row, so a rejected edit leaves nothing half-applied
        name = _clean_name(data.name)
        self._check_name(db, name, exclude_id=recipient_id)
        targets = _dump(_clean_targets(data.targets))
        allowed_role_ids = _dump(_clean_role_ids(db, data.allowed_role_ids))
        old_name = existing.name
        rewritten = []
        if name != old_name:
            # The policies reference the recipient by name: rewrite them in this same commit.
            # Every rule is computed before any is applied, so a failure leaves nothing changed.
            for policy in self.referencing_policies(db, old_name):
                try:
                    rule, _count = rename_references(policy.rule or '', old_name, name)
                except ValueError as e:
                    # The parser's text stays in the log: the UI shows the coded message
                    logger.warning(
                        "Renaming recipient %r: policy %s can't be rewritten: %s", old_name, policy.id, e,
                    )
                    raise NotificationRecipientRenameError(
                        f"Policy '{policy.name}' can't be re-pointed to the new recipient name; "
                        "fix or change that policy first",
                        policy=policy.name,
                        policy_id=str(policy.id),
                    ) from e
                rewritten.append((policy, rule))
        for policy, rule in rewritten:
            policy.rule = rule
            policy.updated_at = utc_now()
        if rewritten_policies is not None:
            rewritten_policies.extend({'id': str(p.id), 'name': p.name} for p, _rule in rewritten)
        existing.name = name
        existing.description = data.description
        existing.targets = targets
        existing.allowed_role_ids = allowed_role_ids
        existing.is_active = data.is_active
        existing.updated_by = username
        self._commit(db)
        db.refresh(existing)
        return existing

    def delete(self, db: Session, recipient_id: str) -> bool:
        existing = self.get(db, recipient_id)
        if existing is None:
            return False
        policies = self.referencing_policies(db, existing.name)
        if policies:
            raise NotificationRecipientInUseError(
                f"'{existing.name}' is named by {len(policies)} compliance "
                f"{'policy' if len(policies) == 1 else 'policies'}; change those first",
                recipient=existing.name,
                policies=[{'id': str(p.id), 'name': p.name} for p in policies],
            )
        db.delete(existing)
        db.commit()
        return True

    def usable_by(self, db: Session, audience: NotifyAudience) -> List[NotificationRecipientDb]:
        """The active recipients this audience may name in a NOTIFY action."""
        return [
            recipient for recipient in notification_recipient_repo.list_all(db)
            if recipient.is_active and (
                audience.is_admin or audience.role_ids.intersection(json_list(recipient.allowed_role_ids))
            )
        ]

    def usable_by_user(self, db: Session, audience: NotifyAudience) -> List[NotificationRecipientDb]:
        return self.usable_by(db, audience)


def _dump(values: List[str]) -> str:
    return json.dumps(values)


notification_recipients_manager = NotificationRecipientsManager()
