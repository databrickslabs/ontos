"""Saved service policy is an opt-in identity restriction, never an AppRole grant."""

import json
from copy import deepcopy
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest
import yaml

from src.common.config import get_settings
from src.common.features import FeatureAccessLevel
from src.common.knowledge_service_policy import ServicePolicyError, load_service_policy
from src.common.knowledge_settings import PublicationSettingsError
from src.controller.authorization_manager import AuthorizationManager
from src.controller.settings_manager import SettingsManager
from src.db_models.settings import AppRoleDb
from src.db_models.workflow_configurations import WorkflowConfigurationDb
from src.models.workflow_configurations import WorkflowParameterDefinition

ACCOUNT = "998020d2-ef6f-4f43-abd7-781f4c3da4cb"
CLIENT = "8dc11588-175c-427d-b93f-f24f95a608ba"
DOMAIN = "domains/system-general-domain-example"
MANAGER = {
    "subject_id": "123456",
    "user_name": "publisher@example.org",
    "email": "primary@example.org",
}


def configuration():
    return {
        "knowledge_enabled": True,
        "knowledge_account_id": ACCOUNT,
        "knowledge_allowed_domains": [DOMAIN],
        "knowledge_authorization_mode": "publisher_service",
        "knowledge_publisher_principal_id": "789012",
        "knowledge_publisher_client_id": CLIENT,
        "knowledge_workspace_id": "345678",
        "knowledge_workspace_host": "https://dbc-publisher.cloud.databricks.com",
        "knowledge_sync_managers": [deepcopy(MANAGER)],
    }


def save(db, config):
    row = (
        db.query(WorkflowConfigurationDb).filter_by(workflow_id="knowledge_page_sync").one_or_none()
    )
    if row is None:
        row = WorkflowConfigurationDb(workflow_id="knowledge_page_sync")
        db.add(row)
    row.configuration = json.dumps(config)
    db.flush()
    return load_service_policy(db)


def subject(**overrides):
    return {
        "id": MANAGER["subject_id"],
        "user_name": MANAGER["user_name"],
        "email": MANAGER["email"],
        **overrides,
    }


def test_missing_saved_mode_is_disabled_despite_enabled_destination(db_session, monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_AUTHORIZATION_MODE", "publisher_service")
    empty = load_service_policy(db_session)
    assert empty.mode == "disabled"
    assert empty.managers == ()
    assert not empty.allow_read and not empty.allow_adopt
    config = configuration()
    del config["knowledge_authorization_mode"]
    policy = save(db_session, config)
    assert policy.mode == "disabled"
    with pytest.raises(ServicePolicyError, match="service_policy_disabled"):
        policy.require_manager(subject())


def test_typed_normalized_immutable_policy_and_exact_manager(db_session):
    config = configuration()
    config["knowledge_publisher_client_id"] = CLIENT.upper()
    config["knowledge_sync_managers"] = json.dumps(
        [{**MANAGER, "user_name": " Publisher@Example.org "}]
    )
    policy = save(db_session, config)
    assert policy.mode == "publisher_service"
    assert policy.writer_principal_id == "789012"
    assert policy.writer_client_id == CLIENT
    assert policy.workspace_id == "345678"
    assert policy.workspace_host == "https://dbc-publisher.cloud.databricks.com"
    assert policy.account_id == ACCOUNT
    assert policy.domains == (DOMAIN,)
    assert policy.allow_read is False and policy.allow_adopt is False
    assert len(policy.fingerprint) == 64
    user = policy.require_manager(
        subject(user_name="PUBLISHER@example.org", email=" Primary@Example.org ")
    )
    assert user.email == MANAGER["email"]
    assert user.username == MANAGER["user_name"]
    assert user.groups == []
    with pytest.raises(FrozenInstanceError):
        policy.mode = "disabled"
    with pytest.raises(FrozenInstanceError):
        policy.managers[0].email = "changed@example.org"


@pytest.mark.parametrize(
    "key,value",
    [
        ("id", "654321"),
        ("id", 123456),
        ("id", True),
        ("user_name", "other@example.org"),
        ("user_name", None),
        ("email", "secondary@example.org"),
        ("email", MANAGER["user_name"]),
    ],
)
def test_all_manager_identity_parts_must_match(db_session, key, value):
    policy = save(db_session, configuration())
    with pytest.raises(ServicePolicyError, match="service_manager_mismatch"):
        policy.require_manager(subject(**{key: value}))


def test_no_marker_group_or_role_claim_becomes_authority(db_session):
    policy = save(db_session, configuration())
    user = policy.require_manager(subject(groups=["admins"], is_admin=True, roles=["Admin"]))
    assert user.groups == []
    assert not hasattr(user, "roles")
    with pytest.raises(ServicePolicyError):
        policy.require_manager(subject(id="111", groups=["admins"]))


@pytest.mark.parametrize(
    "key,value",
    [
        ("knowledge_authorization_mode", "direct_user"),
        ("knowledge_authorization_mode", True),
        ("knowledge_publisher_principal_id", True),
        ("knowledge_publisher_principal_id", 789012),
        ("knowledge_publisher_principal_id", "principal-123"),
        ("knowledge_publisher_client_id", "not-uuid"),
        ("knowledge_publisher_client_id", None),
        ("knowledge_workspace_id", 345678),
        ("knowledge_workspace_id", "0"),
        ("knowledge_sync_managers", {}),
        ("knowledge_sync_managers", "not-json"),
        ("knowledge_sync_managers", [{**MANAGER, "groups": ["admins"]}]),
        ("knowledge_sync_managers", [{**MANAGER, "token": "never-authority"}]),
        ("knowledge_sync_managers", [{**MANAGER, "is_admin": True}]),
        ("knowledge_sync_managers", [{"subject_id": "123456", "user_name": MANAGER["user_name"]}]),
        ("knowledge_sync_managers", [{**MANAGER, "subject_id": True}]),
        ("knowledge_sync_managers", [{**MANAGER, "email": False}]),
        ("knowledge_sync_managers", [{**MANAGER, "email": "bad\nidentity@example.org"}]),
        ("knowledge_service_reads", "yes"),
        ("knowledge_service_adoption", 1),
        ("knowledge_account_id", "invalid-account"),
        ("knowledge_allowed_domains", ["unscoped"]),
    ],
)
def test_malformed_saved_auth_configuration_fails_closed(db_session, key, value):
    config = configuration()
    config[key] = value
    with pytest.raises(PublicationSettingsError):
        save(db_session, config)


@pytest.mark.parametrize(
    "missing",
    [
        "knowledge_publisher_principal_id",
        "knowledge_publisher_client_id",
        "knowledge_workspace_id",
        "knowledge_workspace_host",
        "knowledge_sync_managers",
        "knowledge_account_id",
        "knowledge_allowed_domains",
    ],
)
def test_opt_in_requires_complete_saved_scope(db_session, missing):
    config = configuration()
    del config[missing]
    with pytest.raises(PublicationSettingsError):
        save(db_session, config)


@pytest.mark.parametrize(
    "duplicate",
    [
        {**MANAGER, "user_name": "second@example.org", "email": "second-primary@example.org"},
        {**MANAGER, "subject_id": "999"},
        {"subject_id": "999", "user_name": "PUBLISHER@example.org", "email": "second@example.org"},
        {"subject_id": "999", "user_name": "second@example.org", "email": "PRIMARY@example.org"},
        {"subject_id": "999", "user_name": MANAGER["email"], "email": "second@example.org"},
    ],
)
def test_duplicate_and_cross_alias_bindings_are_ambiguous(db_session, duplicate):
    config = configuration()
    config["knowledge_sync_managers"].append(duplicate)
    with pytest.raises(ServicePolicyError, match="service_policy_manager_ambiguous"):
        save(db_session, config)


def test_duplicate_json_member_is_refused(db_session):
    config = configuration()
    config["knowledge_sync_managers"] = (
        '[{"subject_id":"1","subject_id":"2","user_name":"u","email":"e"}]'
    )
    with pytest.raises(ServicePolicyError):
        save(db_session, config)


@pytest.mark.parametrize(
    "key,value",
    [
        ("knowledge_authorization_mode", "disabled"),
        ("knowledge_enabled", False),
        ("knowledge_account_id", "0385f7cd-9ed9-48a4-882e-1098a03ac61f"),
        ("knowledge_allowed_domains", ["domains/different"]),
        ("knowledge_publisher_principal_id", "999"),
        ("knowledge_publisher_client_id", "00000000-0000-4000-8000-000000000001"),
        ("knowledge_workspace_id", "222"),
        ("knowledge_workspace_host", "https://dbc-another.cloud.databricks.com"),
        ("knowledge_sync_managers", [{**MANAGER, "email": "new-primary@example.org"}]),
        ("knowledge_service_reads", True),
        ("knowledge_service_adoption", True),
        ("knowledge_allow_nonatomic_updates", True),
    ],
)
def test_fingerprint_changes_with_each_authorization_input(db_session, key, value):
    config = configuration()
    original = save(db_session, config)
    config[key] = value
    changed = save(db_session, config)
    assert changed.fingerprint != original.fingerprint


def test_fingerprint_normalization_and_ordering(db_session):
    config = configuration()
    second = {"subject_id": "999", "user_name": "second@example.org", "email": "second@example.org"}
    config["knowledge_sync_managers"].append(second)
    config["knowledge_allowed_domains"].append("domains/another")
    original = save(db_session, config)
    config["knowledge_sync_managers"].reverse()
    config["knowledge_sync_managers"][1]["user_name"] = MANAGER["user_name"].upper()
    config["knowledge_allowed_domains"] = json.dumps(["domains/another", DOMAIN, DOMAIN])
    config["knowledge_enabled"] = "true"
    config["knowledge_service_reads"] = "false"
    config["knowledge_service_adoption"] = False
    config["knowledge_publisher_client_id"] = CLIENT.upper()
    config["knowledge_workspace_host"] = "https://DBC-PUBLISHER.cloud.databricks.com:443"
    config["unrelated_template"] = {"literal": "not-authorization"}
    assert save(db_session, config).fingerprint == original.fingerprint


@pytest.mark.parametrize(
    "host,canonical",
    [
        (
            "https://dbc-publisher.cloud.databricks.com",
            "https://dbc-publisher.cloud.databricks.com",
        ),
        ("https://ADB-123.4.azuredatabricks.net:443", "https://adb-123.4.azuredatabricks.net"),
        ("https://123.4.gcp.databricks.com", "https://123.4.gcp.databricks.com"),
    ],
)
def test_workspace_host_canonicalization(db_session, host, canonical):
    config = configuration()
    config["knowledge_workspace_host"] = host
    assert save(db_session, config).workspace_host == canonical


@pytest.mark.parametrize(
    "host",
    [
        "http://dbc-publisher.cloud.databricks.com",
        "https://dbc-publisher.cloud.databricks.com/",
        "https://dbc-publisher.cloud.databricks.com/api",
        "https://dbc-publisher.cloud.databricks.com?x=1",
        "https://dbc-publisher.cloud.databricks.com?",
        "https://dbc-publisher.cloud.databricks.com#fragment",
        "https://dbc-publisher.cloud.databricks.com#",
        "https://user@dbc-publisher.cloud.databricks.com",
        "https://user:password@dbc-publisher.cloud.databricks.com",
        "https://dbc-publisher.cloud.databricks.com:8443",
        "https://dbc-publisher.cloud.databricks.com:",
        "https://localhost",
        "https://127.0.0.1",
        "https://[::1]",
        "https://metadata.internal",
        "https://cloud.databricks.com",
        "https://accounts.cloud.databricks.com",
        "https://accounts.gcp.databricks.com",
        "https://dbc-publisher.cloud.databricks.com.evil.org",
        "https://dbc-publisher.cloud.databricks.com.",
        "https://dbc-publisher_cloud.databricks.com",
        "https://dbc-publisher.cloud.databricks.com\n",
        "https://dbc-publisher.cloud.databricks.com\\@evil.org",
        True,
        None,
        123,
    ],
)
def test_workspace_host_rejects_arbitrary_or_ambiguous_fetch_destinations(db_session, host):
    config = configuration()
    config["knowledge_workspace_host"] = host
    with pytest.raises(ServicePolicyError, match="service_policy_workspace_host_invalid"):
        save(db_session, config)


def test_saved_disabled_publishing_blocks_manager_even_with_valid_binding(db_session):
    config = configuration()
    config["knowledge_enabled"] = False
    policy = save(db_session, config)
    with pytest.raises(ServicePolicyError, match="service_policy_disabled"):
        policy.require_manager(subject())


@pytest.mark.parametrize("identity", ["user_name", "email"])
def test_binding_grants_nothing_and_current_direct_roles_are_required(db_session, identity):
    policy = save(db_session, configuration())
    user = policy.require_manager(subject(groups=["publishers"]))
    db_session.add(
        AppRoleDb(
            name="Service source publisher",
            assigned_groups='["publishers"]',
            assigned_users="[]",
            feature_permissions=json.dumps({"data-products": FeatureAccessLevel.READ_WRITE.value}),
        )
    )
    db_session.flush()
    manager = AuthorizationManager(SettingsManager(db_session, get_settings()))

    def current_access():
        return manager.get_user_effective_permissions(
            user.groups, user_email=user.email, user_username=user.username
        )["data-products"]

    assert current_access() == FeatureAccessLevel.NONE
    role = db_session.query(AppRoleDb).filter_by(name="Service source publisher").one()
    role.assigned_users = json.dumps([MANAGER[identity]])
    db_session.flush()
    assert current_access() == FeatureAccessLevel.READ_WRITE
    role.assigned_users = "[]"
    db_session.flush()
    assert current_access() == FeatureAccessLevel.NONE


def test_yaml_declares_only_disabled_opt_in_metadata():
    path = Path(__file__).parents[2] / "workflows/knowledge_page_sync/knowledge_page_sync.yaml"
    data = yaml.safe_load(path.read_text())
    params = {
        item["name"]: WorkflowParameterDefinition.model_validate(item)
        for item in data["configurable_parameters"]
    }
    mode = params["knowledge_authorization_mode"]
    assert mode.type == "string" and mode.default == "disabled"
    assert mode.pattern == "^(disabled|publisher_service)$"
    assert params["knowledge_sync_managers"].default == "[]"
    for key in ("knowledge_service_reads", "knowledge_service_adoption"):
        assert params[key].default is False
    # These declarations are saved administrator metadata, never runner overrides.
    assert "knowledge_authorization_mode" not in data["parameters"]
    assert (
        "--knowledge_authorization_mode" not in data["tasks"][0]["spark_python_task"]["parameters"]
    )
