"""Share administrator-controlled destination settings between app and job processes."""

import json
import re
from copy import copy
from uuid import UUID

from src.common.config import get_settings
from src.db_models.workflow_configurations import WorkflowConfigurationDb


class PublicationSettingsError(ValueError):
    """An unreadable publication policy cannot authorize a write."""


def _boolean(value):
    if value is True or value == "true":
        return True
    if value is False or value == "false":
        return False
    raise PublicationSettingsError("Publication setting requires true or false")


def publication_settings(db, *, base=None):
    """Saved job configuration is authoritative when present; never trust run overrides.

    Settings > Jobs already restricts configuration writes to its administrators.
    The app and standalone runner both load this row after opening their DB session.
    Absence retains explicitly configured deployment defaults, disabled by default.
    A malformed saved setting fails closed instead of falling back to an older grant.
    """
    settings = copy(base if base is not None else get_settings())
    try:
        row = (
            db.query(WorkflowConfigurationDb)
            .filter_by(workflow_id="knowledge_page_sync")
            .one_or_none()
        )
        if row is None:
            return settings
        config = json.loads(row.configuration)
        if not isinstance(config, dict):
            raise PublicationSettingsError("Publication configuration must be an object")
        enabled = _boolean(config.get("knowledge_enabled", False))
        account = config.get("knowledge_account_id", "")
        domains = config.get("knowledge_allowed_domains", [])
        if isinstance(domains, str):
            domains = (
                json.loads(domains)
                if domains.startswith("[")
                else [d.strip() for d in domains.split(",") if d.strip()]
            )
        if not isinstance(domains, list) or not all(isinstance(d, str) for d in domains):
            raise PublicationSettingsError("Allowed publication domains require a list")
        if account:
            account = str(UUID(account))
        if enabled and (not account or not domains):
            raise PublicationSettingsError(
                "Enabled publishing requires an account and allowed domains"
            )
        for domain in domains:
            if not re.fullmatch(r"domains/[A-Za-z0-9][A-Za-z0-9_-]{0,255}", domain):
                raise PublicationSettingsError(
                    "Allowed domains require canonical domain resource names"
                )
        settings.KNOWLEDGE_PUBLISHING_ENABLED = enabled
        settings.KNOWLEDGE_ACCOUNT_ID = account or None
        settings.KNOWLEDGE_ALLOWED_DOMAINS = domains
        settings.KNOWLEDGE_ALLOW_NONATOMIC_UPDATES = _boolean(
            config.get("knowledge_allow_nonatomic_updates", False)
        )
        return settings
    except PublicationSettingsError:
        raise
    except Exception as exc:
        raise PublicationSettingsError("Publication configuration is unavailable") from exc
