import json
from types import SimpleNamespace

import pytest

from src.common.knowledge_settings import PublicationSettingsError, publication_settings
from src.db_models.workflow_configurations import WorkflowConfigurationDb

ACCOUNT = "998020d2-ef6f-4f43-abd7-781f4c3da4cb"
DOMAIN = "domains/5226fa20-f75b-4148-9c2b-59eb6da27c06"


def defaults():
    return SimpleNamespace(
        KNOWLEDGE_PUBLISHING_ENABLED=False,
        KNOWLEDGE_ACCOUNT_ID=None,
        KNOWLEDGE_ALLOWED_DOMAINS=[],
        KNOWLEDGE_ALLOW_NONATOMIC_UPDATES=False,
    )


def save(db, **overrides):
    config = {
        "knowledge_enabled": "true",
        "knowledge_account_id": ACCOUNT,
        "knowledge_allowed_domains": json.dumps([DOMAIN]),
    }
    config.update(overrides)
    db.add(
        WorkflowConfigurationDb(workflow_id="knowledge_page_sync", configuration=json.dumps(config))
    )
    db.flush()


def test_standalone_job_loads_policy_without_app_environment(db_session, monkeypatch):
    for key in (
        "KNOWLEDGE_PUBLISHING_ENABLED",
        "KNOWLEDGE_ACCOUNT_ID",
        "KNOWLEDGE_ALLOWED_DOMAINS",
    ):
        monkeypatch.delenv(key, raising=False)
    save(db_session)
    actual = publication_settings(db_session, base=defaults())
    assert actual.KNOWLEDGE_PUBLISHING_ENABLED is True
    assert actual.KNOWLEDGE_ACCOUNT_ID == ACCOUNT
    assert actual.KNOWLEDGE_ALLOWED_DOMAINS == [DOMAIN]
    assert actual.KNOWLEDGE_ALLOW_NONATOMIC_UPDATES is False


def test_missing_policy_keeps_disabled_default(db_session):
    assert publication_settings(db_session, base=defaults()).KNOWLEDGE_PUBLISHING_ENABLED is False


@pytest.mark.parametrize(
    "changes",
    [
        {"knowledge_enabled": "yes"},
        {"knowledge_account_id": "other-account"},
        {"knowledge_allowed_domains": ["general"]},
        {"knowledge_allowed_domains": []},
        {"knowledge_allowed_domains": {"domain": DOMAIN}},
        {"knowledge_allow_nonatomic_updates": "maybe"},
    ],
)
def test_invalid_saved_policy_fails_closed(db_session, changes):
    save(db_session, **changes)
    with pytest.raises(PublicationSettingsError):
        publication_settings(db_session, base=defaults())


def test_saved_disabled_policy_overrides_old_enabled_app_environment(db_session):
    save(db_session, knowledge_enabled=False)
    old = defaults()
    old.KNOWLEDGE_PUBLISHING_ENABLED = True
    result = publication_settings(db_session, base=old)
    assert result.KNOWLEDGE_PUBLISHING_ENABLED is False
    assert old.KNOWLEDGE_PUBLISHING_ENABLED is True


def test_live_general_domain_identity_is_valid(db_session):
    general = "domains/system-general-domain-05d08df7-ae03-43ad-bbae-14babb530ec0"
    save(db_session, knowledge_allowed_domains=[general])
    assert [general] == publication_settings(db_session, base=defaults()).KNOWLEDGE_ALLOWED_DOMAINS
