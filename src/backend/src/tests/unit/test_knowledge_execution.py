"""Durable execution tests. Mocked transport is not live API acceptance."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.common import knowledge_execution as execution
from src.common.knowledge_composer import compose
from src.db_models.knowledge_publications import KnowledgePublicationDb as Publication
from src.db_models.knowledge_publications import KnowledgePublicationEventDb as Event
from src.db_models.knowledge_publications import KnowledgePublicationRevisionDb as Revision
from src.db_models.workflow_configurations import WorkflowConfigurationDb
from src.models.knowledge_publications import PublicationConfig, SourceSnapshot

ACTOR = "publisher@example.org"
DOMAIN = "domains/" + str(uuid4())
ACCOUNT = str(uuid4())
PAGE = "pages/" + str(uuid4())


@pytest.fixture
def context(monkeypatch):
    engine = create_engine("sqlite://")
    for model in (Publication, Revision, Event, WorkflowConfigurationDb):
        model.__table__.create(engine)
    db = sessionmaker(bind=engine)()
    ref = {"entity_type": "data_domain", "entity_id": "domain-id"}
    config = PublicationConfig.model_validate(
        {
            "destination": {"account_id": ACCOUNT, "domain": DOMAIN},
            "sources": [ref],
            "fields": {
                "display_name": {"value": "Governance"},
                "description": {"value": "Reviewed"},
            },
        }
    )
    snapshots = [SourceSnapshot(ref=ref, name="Governance", version="v1", attributes={})]
    plan = compose(config, snapshots)
    assert not any(issue["blocking"] for issue in plan["issues"])
    row = Publication(account_id=ACCOUNT, domain=DOMAIN, created_by=ACTOR, status="queued")
    db.add(row)
    db.flush()
    revision = Revision(
        publication_id=row.id,
        revision=1,
        status="queued",
        config=config.model_dump(mode="json"),
        plan=plan,
        plan_hash=plan["plan_hash"],
        confirmed_hash=plan["plan_hash"],
        confirmed_by=ACTOR,
        confirmed_at=datetime.now(timezone.utc),  # noqa: UP017 - Python 3.10 fixture compatibility
        policy_fingerprint="current",
    )
    db.add(revision)
    db.commit()
    settings = SimpleNamespace(
        KNOWLEDGE_PUBLISHING_ENABLED=True,
        KNOWLEDGE_ACCOUNT_ID=ACCOUNT,
        KNOWLEDGE_ALLOWED_DOMAINS=[DOMAIN],
    )
    monkeypatch.setattr(execution, "get_settings", lambda: settings)
    monkeypatch.setattr(execution, "_publication_settings", lambda db: settings)
    source_loader = Mock(return_value=snapshots)
    monkeypatch.setattr(execution, "_live_sources", source_loader)
    # State/transport tests replace service authority at its explicit boundary.
    # Live receipt, writer attestation and managed-page authority have HTTP coverage.
    monkeypatch.setattr(execution, "_subject_context", lambda revision, db=None, client=None: {})
    monkeypatch.setattr(execution, "_managed_page_guard", Mock(return_value=None))
    monkeypatch.setattr(execution, "_observe_managed_page_scope", Mock(return_value=None))

    def writer_identity(db, client, revision):
        return {
            "principal_id": client.current_user.me().id,
            "configured_client_id": "00000000-0000-4000-8000-000000000001",
            "workspace_id": "123",
            "account_id": ACCOUNT,
            "workspace_host": "https://publication-test.cloud.databricks.com",
        }

    monkeypatch.setattr(execution, "_writer_identity", writer_identity)
    monkeypatch.setattr(
        execution,
        "_live_plan",
        lambda db, client, actor, config, **kwargs: compose(
            config, source_loader(db, client, actor, config)
        ),
    )
    policy = Mock()
    policy.fingerprint.return_value = "current"
    monkeypatch.setattr(execution, "PublicationPolicy", Mock(return_value=policy))
    remote = Mock()

    def create(page, token, *, checkpoint):
        result = dict(page, name=PAGE)
        checkpoint({"operation": "create_page", "request_id": token, "page": result})
        return result

    remote.create_page.side_effect = create
    remote.get_page.return_value = dict(plan["page"], name=PAGE, state="DRAFT")
    monkeypatch.setattr(execution, "KnowledgeRemote", Mock(return_value=remote))
    client = Mock()
    client.current_user.me.return_value = SimpleNamespace(id="job-principal")
    yield SimpleNamespace(
        client=client,
        db=db,
        row=row,
        rev=revision,
        config=config,
        snapshots=snapshots,
        policy=policy,
        remote=remote,
        settings=settings,
        sources=source_loader,
    )
    db.close()
    engine.dispose()


def run(ctx):
    return execution.execute_queued(ctx.db, ctx.row.id, ctx.client)


def test_create_persists_checkpoint_then_completion(context):
    c = context
    result = run(c)
    assert result["status"] == "succeeded"
    assert c.row.remote_name == PAGE
    assert c.rev.checkpoint["page"]["page"]["name"] == PAGE
    assert c.rev.attempt == 1
    assert c.row.baseline == c.rev.plan["page"]
    c.policy.ensure_approved.assert_called_once()
    assert c.db.query(Event).filter_by(action="remote_checkpoint").count() == 1
    run(c)
    assert c.remote.create_page.call_count == 1


@pytest.mark.parametrize(
    "failure", ["disabled", "account", "unconfirmed", "policy", "source", "update", "domain"]
)
def test_current_guards_refuse_without_remote_write(context, failure):
    c = context
    if failure == "disabled":
        c.settings.KNOWLEDGE_PUBLISHING_ENABLED = False
    if failure == "account":
        c.settings.KNOWLEDGE_ACCOUNT_ID = "different"
    if failure == "domain":
        c.settings.KNOWLEDGE_ALLOWED_DOMAINS = []
    if failure == "unconfirmed":
        c.rev.confirmed_hash = None
    if failure == "policy":
        c.rev.policy_fingerprint = "old"
    if failure == "source":
        c.sources.return_value = [c.snapshots[0].model_copy(update={"version": "v2"})]
    if failure == "update":
        c.row.remote_name = PAGE
    c.db.commit()
    assert run(c)["status"] in {"failed", "partial"}
    c.remote.create_page.assert_not_called()
    c.remote.create_link.assert_not_called()
    c.remote.update_page.assert_not_called()


def test_approval_failure_refuses_without_remote_write(context):
    c = context
    c.policy.ensure_approved.side_effect = ValueError("rejected")
    assert run(c)["status"] == "failed"
    c.remote.create_page.assert_not_called()


def test_partial_after_page_success_resumes_without_duplicate_create(context):
    c = context
    c.remote.get_page.side_effect = RuntimeError("observation unavailable")
    assert run(c)["status"] == "partial"
    assert c.row.remote_name == PAGE
    c.remote.get_page.side_effect = None
    assert run(c)["status"] == "succeeded"
    assert c.remote.create_page.call_count == 1
    assert c.rev.attempt == 2


def test_create_failure_retries_same_persisted_request_id(context):
    c = context
    create = c.remote.create_page.side_effect
    c.remote.create_page.side_effect = RuntimeError("timeout: outcome unknown")
    assert run(c)["status"] == "partial"
    c.remote.create_page.side_effect = create
    assert run(c)["status"] == "succeeded"
    assert len({call.args[1] for call in c.remote.create_page.call_args_list}) == 1


def test_bounded_attempts(context):
    c = context
    c.rev.attempt = execution.MAX_ATTEMPTS
    c.db.commit()
    assert run(c)["error_code"] == "attempt_limit"
    c.remote.create_page.assert_not_called()


def test_per_publication_lock(context):
    with execution._publication_lock(context.db, context.row.id) as acquired:
        assert acquired
        assert run(context)["error_code"] == "publication_busy"
        with execution._publication_lock(context.db, "independent") as other:
            assert other
    context.remote.create_page.assert_not_called()


def test_owned_link_checkpoint_does_not_infer_deduplicated_ownership(context):
    c = context
    config = c.config.model_copy(
        update={
            "links": [
                __import__(
                    "src.models.knowledge_publications", fromlist=["PublicationLink"]
                ).PublicationLink(
                    category="RELATED_ASSETS",
                    target_type="external_url",
                    target="https://example.org/governance",
                    asset_scope_id=ACCOUNT,
                ),
            ]
        }
    )
    plan = compose(config, c.snapshots)
    c.rev.config = config.model_dump(mode="json")
    c.rev.plan = plan
    c.rev.plan_hash = c.rev.confirmed_hash = plan["plan_hash"]
    c.db.commit()
    link = {
        "name": PAGE + "/asset-link-categories/RELATED_ASSETS/asset-links/" + str(uuid4()),
        "asset_type": "ASSET_TYPE_EXTERNAL_URL",
        "asset_scope_id": ACCOUNT,
        "asset_id": "https://example.org/governance",
        "create_time": "2026-12-18T10:00:00Z",
    }

    def create_link(parent, target, *, checkpoint):
        checkpoint({"operation": "create_link", "link": link, "ownership": "unknown"})
        return link

    c.remote.create_link.side_effect = create_link
    assert run(c)["status"] == "succeeded"
    assert c.row.owned_links == [{**link, "ownership": "unknown"}]
    assert len(c.rev.checkpoint["links"]) == 1


def test_live_actor_resolution_does_not_fallback_when_identity_inactive(context):
    client = Mock()
    client.users.list.return_value = [SimpleNamespace(id="123")]
    client.users.get.return_value = SimpleNamespace(active=False, user_name=ACTOR, groups=[])
    # Use the real implementation rather than the fixture's boundary replacement.
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("actor_check", Path(execution.__file__))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with pytest.raises(module.ExecutionRefused, match="actor_identity_unavailable"):
        module._live_sources(context.db, client, ACTOR, context.config)


def test_remote_success_checkpoint_commit_failure_keeps_retry_token(context, monkeypatch):
    c = context
    real_commit = c.db.commit
    failed = []

    def commit():
        if c.row.remote_name and not failed:
            failed.append(True)
            raise RuntimeError("local persistence failed after remote success")
        real_commit()

    monkeypatch.setattr(c.db, "commit", commit)
    assert run(c)["status"] == "partial"
    assert c.row.remote_name is None
    assert run(c)["status"] == "succeeded"
    assert len({call.args[1] for call in c.remote.create_page.call_args_list}) == 1


def test_postgres_lock_uses_dedicated_connection_and_explicit_unlock():
    connection = Mock(closed=False, invalidated=False)
    connection.execute.return_value.scalar.return_value = True
    engine = Mock()
    engine.dialect.name = "postgresql"
    engine.engine = engine
    engine.connect.return_value.execution_options.return_value = connection
    db = Mock()
    db.get_bind.return_value = engine
    with execution._publication_lock(db, "publication") as heartbeat:
        assert callable(heartbeat)
        heartbeat()
        assert len(connection.execute.call_args_list) == 2
        connection.close.assert_not_called()
    assert "pg_try_advisory_lock" in str(connection.execute.call_args_list[0].args[0])
    assert "pg_advisory_unlock" in str(connection.execute.call_args_list[-1].args[0])
    connection.close.assert_called_once()


def test_actual_source_loader_checks_live_actor_roles_and_current_domain(
    db_session, monkeypatch, tmp_path
):
    import json

    from src.db_models.data_domains import DataDomain
    from src.db_models.settings import AppRoleDb
    from src.tests.fixture_support import build_test_settings

    settings = build_test_settings(str(tmp_path))
    monkeypatch.setattr(execution, "get_settings", lambda: settings)
    domain = DataDomain(name="Governance execution source", created_by=ACTOR)
    role = AppRoleDb(
        name="Execution publisher",
        assigned_users=json.dumps([ACTOR]),
        feature_permissions=json.dumps(
            {"knowledge-publisher": "Read/Write", "data-domains": "Read-only"}
        ),
        home_sections='["DISCOVERY"]',
    )
    db_session.add_all([domain, role])
    db_session.flush()
    config = PublicationConfig.model_validate(
        {
            "destination": {"account_id": ACCOUNT, "domain": DOMAIN},
            "sources": [{"entity_type": "data_domain", "entity_id": domain.id}],
        }
    )
    client = Mock()
    client.users.list.return_value = [SimpleNamespace(id="123")]
    client.users.get.return_value = SimpleNamespace(
        id="123", active=True, user_name=ACTOR, groups=[], display_name="Publisher"
    )
    snapshots = execution._live_sources(db_session, client, ACTOR, config)
    assert snapshots[0].name == domain.name
    first_version = snapshots[0].version
    domain.description = "Changed since confirmation"
    db_session.flush()
    assert execution._live_sources(db_session, client, ACTOR, config)[0].version != first_version
    related_config = config.model_copy(
        update={
            "relation_rules": [
                __import__(
                    "src.models.knowledge_publications", fromlist=["RelationRule"]
                ).RelationRule(predicates=["skos:related"], missing="omit"),
            ]
        }
    )
    actual_plan = execution._live_plan(db_session, client, ACTOR, related_config)
    assert actual_plan["source_versions"][config.sources[0].key]
    role.feature_permissions = json.dumps({"data-domains": "Read-only"})
    db_session.flush()
    client.users.list.return_value = [SimpleNamespace(id="123")]
    with pytest.raises(execution.ExecutionRefused, match="actor_permission_denied"):
        execution._live_sources(db_session, client, ACTOR, config)


def set_modes(c, modes):
    config = c.config.model_copy(update={"delivery_modes": modes})
    plan = compose(config, c.snapshots)
    c.rev.config = config.model_dump(mode="json")
    c.rev.plan = plan
    c.rev.plan_hash = c.rev.confirmed_hash = plan["plan_hash"]
    c.db.commit()


def test_indirect_manifest_is_durable_deterministic_and_not_remote_success(context):
    c = context
    set_modes(c, ["indirect"])
    result = run(c)
    assert result["status"] == "exported"
    assert c.row.remote_name is None
    first = result["checkpoint"]["manifest"]
    assert first == execution.deterministic_manifest(c.row, c.rev)
    assert (
        execution.export_manifest(c.db, c.row.id, Mock(), actor=ACTOR, plan_hash=c.rev.plan_hash)
        == first
    )
    assert run(c)["checkpoint"]["manifest"] == first
    c.remote.create_page.assert_not_called()
    import hashlib
    import json

    assert json.loads(first["content"])["remote_applied"] is False
    assert hashlib.sha256(first["content"].encode()).hexdigest() == first["sha256"]
    with pytest.raises(execution.ExecutionRefused, match="publication_not_found"):
        execution.export_manifest(
            c.db, c.row.id, Mock(), actor="other@example.org", plan_hash=c.rev.plan_hash
        )


def test_manual_task_uses_real_delivery_notification_and_bound_ack(context):
    import json

    from src.db_models.notifications import NotificationDb

    c = context
    NotificationDb.__table__.create(c.db.get_bind())
    set_modes(c, ["indirect", "manual"])
    result = run(c)
    assert result["status"] == "awaiting_ack"
    task = result["checkpoint"]["modes"]["manual"]
    notification = c.db.get(NotificationDb, task["notification_id"])
    assert notification.action_type == "delivery_manual"
    payload = json.loads(notification.action_payload)
    assert payload["data"]["plan_hash"] == c.rev.plan_hash
    assert payload["data"]["manifest"] == result["checkpoint"]["manifest"]
    run(c)
    assert c.db.query(NotificationDb).count() == 1
    with pytest.raises(execution.ExecutionRefused, match="manual_task_mismatch"):
        execution.acknowledge_manual(
            c.db, c.row.id, Mock(), actor=ACTOR, plan_hash=c.rev.plan_hash, notification_id="wrong"
        )
    result = execution.acknowledge_manual(
        c.db,
        c.row.id,
        Mock(),
        actor=ACTOR,
        plan_hash=c.rev.plan_hash,
        notification_id=notification.id,
    )
    assert result["status"] == "acknowledged"
    assert result["checkpoint"]["modes"]["manual"]["remote_applied"] is False
    assert result["checkpoint"]["modes"]["manual"]["observation"] == "operator_attestation_only"
    assert c.row.remote_name is None
    c.remote.create_page.assert_not_called()


def test_direct_and_manual_share_exactly_one_remote_writer(context):
    import json

    from src.db_models.notifications import NotificationDb

    c = context
    NotificationDb.__table__.create(c.db.get_bind())
    set_modes(c, ["direct", "manual"])
    result = run(c)
    assert result["status"] == "awaiting_ack"
    assert result["checkpoint"]["modes"]["direct"]["status"] == "succeeded"
    task = result["checkpoint"]["modes"]["manual"]
    payload = json.loads(c.db.get(NotificationDb, task["notification_id"]).action_payload)
    assert "do not execute a second" in payload["data"]["instructions"]
    assert c.remote.create_page.call_count == 1
    run(c)
    assert c.remote.create_page.call_count == 1


def test_manual_checkpoint_failure_rolls_back_task_and_retry_creates_one(context, monkeypatch):
    from src.db_models.notifications import NotificationDb

    c = context
    NotificationDb.__table__.create(c.db.get_bind())
    set_modes(c, ["manual"])
    real_commit = c.db.commit
    failed = []

    def commit():
        if c.row.status == "awaiting_ack" and not failed:
            failed.append(True)
            raise RuntimeError("persistence failed")
        real_commit()

    monkeypatch.setattr(c.db, "commit", commit)
    assert run(c)["status"] == "failed"
    assert c.db.query(NotificationDb).count() == 0
    assert run(c)["status"] == "awaiting_ack"
    assert c.db.query(NotificationDb).count() == 1


def test_execution_reads_persisted_job_settings_with_env_defaults_disabled(context, monkeypatch):
    import json

    from src.common import knowledge_settings
    from src.db_models.workflow_configurations import WorkflowConfigurationDb
    from src.tests.fixture_support import build_test_settings

    c = context
    WorkflowConfigurationDb.__table__.create(c.db.get_bind(), checkfirst=True)
    base = build_test_settings("/tmp")
    base.KNOWLEDGE_PUBLISHING_ENABLED = False
    base.KNOWLEDGE_ACCOUNT_ID = None
    base.KNOWLEDGE_ALLOWED_DOMAINS = []
    monkeypatch.setattr(knowledge_settings, "get_settings", lambda: base)
    monkeypatch.setattr(execution, "_publication_settings", knowledge_settings.publication_settings)
    c.db.add(
        WorkflowConfigurationDb(
            workflow_id="knowledge_page_sync",
            configuration=json.dumps(
                {
                    "knowledge_enabled": "true",
                    "knowledge_account_id": ACCOUNT,
                    "knowledge_allowed_domains": json.dumps([DOMAIN]),
                    "knowledge_allow_nonatomic_updates": "false",
                }
            ),
        )
    )
    c.db.commit()
    assert run(c)["status"] == "succeeded"
    assert base.KNOWLEDGE_PUBLISHING_ENABLED is False


def test_retries_cannot_change_request_id_caller_scope(context):
    c = context
    c.remote.create_page.side_effect = RuntimeError("response lost")
    assert run(c)["status"] == "partial"
    c.client.current_user.me.return_value = SimpleNamespace(id="different-job-principal")
    assert run(c)["error_code"] == "writer_identity_changed"
    assert c.remote.create_page.call_count == 1


def checkpoint_first_link_then_fail_second(c):
    from src.models.knowledge_publications import PublicationLink

    config = c.config.model_copy(
        update={
            "links": [
                PublicationLink(
                    category="RELATED_ASSETS",
                    target_type="external_url",
                    target="https://example.org/" + suffix,
                    asset_scope_id=ACCOUNT,
                )
                for suffix in ("a", "b")
            ]
        }
    )
    plan = compose(config, c.snapshots)
    c.rev.config = config.model_dump(mode="json")
    c.rev.plan = plan
    c.rev.plan_hash = c.rev.confirmed_hash = plan["plan_hash"]
    c.db.commit()
    first = {
        "name": PAGE + "/asset-link-categories/RELATED_ASSETS/asset-links/" + str(uuid4()),
        "asset_type": "ASSET_TYPE_EXTERNAL_URL",
        "asset_scope_id": ACCOUNT,
        "asset_id": "https://example.org/a",
        "create_time": "2026-12-18T10:00:00Z",
    }

    def create_link(parent, target, *, checkpoint):
        if target["asset_id"].endswith("/b"):
            raise RuntimeError("second link failed")
        checkpoint({"operation": "create_link", "link": first, "ownership": "unknown"})
        return first

    c.remote.create_link.side_effect = create_link
    assert run(c)["status"] == "partial"
    assert len(c.rev.checkpoint["links"]) == 1
    assert c.remote.create_link.call_count == 2
    return first


def test_retry_observes_checkpointed_link_deleted_after_partial(context):
    from databricks.sdk.errors import NotFound

    c = context
    first = checkpoint_first_link_then_fail_second(c)
    # The second link can now succeed. A blind checkpoint skip would report
    # success despite the first link having been deleted by another writer.
    second = dict(
        first,
        name=first["name"].rsplit("/", 1)[0] + "/" + str(uuid4()),
        asset_id="https://example.org/b",
    )

    def create_second(parent, target, *, checkpoint):
        checkpoint({"operation": "create_link", "link": second, "ownership": "unknown"})
        return second

    c.remote.create_link.side_effect = create_second
    c.remote.get_link.side_effect = NotFound("missing or target unresolved")
    result = run(c)
    assert result["status"] == "partial"
    assert result["error_code"] == "checkpointed_link_unavailable"
    c.remote.get_link.assert_called_once_with(first["name"])
    assert c.remote.create_link.call_count == 2
    assert "direct" not in c.rev.checkpoint.get("modes", {})


@pytest.mark.parametrize(
    "field,value",
    [
        ("name", PAGE + "/asset-link-categories/SOURCE/asset-links/" + str(uuid4())),
        ("asset_type", "ASSET_TYPE_ACCOUNT_PAGE"),
        ("asset_scope_id", "other-account"),
        ("asset_id", "https://example.org/externally-changed"),
        ("create_time", "2026-12-19T10:00:00Z"),
    ],
)
def test_retry_refuses_changed_checkpointed_link_identity(context, field, value):
    c = context
    first = checkpoint_first_link_then_fail_second(c)
    c.remote.get_link.return_value = dict(first, **{field: value})
    result = run(c)
    assert result["status"] == "partial"
    assert result["error_code"] == "checkpointed_link_identity_mismatch"
    assert c.remote.create_link.call_count == 2


def test_retry_can_succeed_when_checkpointed_and_new_links_are_observed(context):
    c = context
    first = checkpoint_first_link_then_fail_second(c)
    c.remote.get_link.return_value = first
    second = dict(
        first,
        name=first["name"].rsplit("/", 1)[0] + "/" + str(uuid4()),
        asset_id="https://example.org/b",
    )

    def create_second(parent, target, *, checkpoint):
        assert target["asset_id"] == second["asset_id"]
        checkpoint({"operation": "create_link", "link": second, "ownership": "unknown"})
        return second

    c.remote.create_link.side_effect = create_second
    assert run(c)["status"] == "succeeded"
    c.remote.get_link.assert_called_once_with(first["name"])
    assert c.remote.create_link.call_count == 3
    assert len(c.rev.checkpoint["links"]) == 2


_REAL_LIVE_PLAN = execution._live_plan


@pytest.fixture
def app_target_context(context, monkeypatch):
    from src.common import knowledge_sources
    from src.models.knowledge_publications import PublicationLink, SourceRef

    c = context
    ref = SourceRef(entity_type="asset", entity_id=str(uuid4()))
    c.snapshots = [
        SourceSnapshot(
            ref=ref,
            name="Inventory",
            version="v1",
            attributes={
                "platform": "databricks",
                "asset_type": "App",
                "location": "inventory-app",
                "asset_scope_id": "123",
            },
        )
    ]
    c.sources.return_value = c.snapshots
    c.config = c.config.model_copy(
        update={
            "sources": [ref],
            "links": [
                PublicationLink(
                    category="SOURCE",
                    target_type="app",
                    target="inventory-app",
                    asset_scope_id="123",
                )
            ],
        }
    )
    c.client.get_workspace_id.return_value = 123
    c.app_id = str(uuid4())
    c.client.apps.get.return_value = SimpleNamespace(name="inventory-app", id=c.app_id)
    monkeypatch.setattr(execution, "_live_plan", _REAL_LIVE_PLAN)
    monkeypatch.setattr(
        execution,
        "_live_source_context",
        lambda *args, **kwargs: (None, SimpleNamespace(email=ACTOR)),
    )
    c.remote_exists_calls = []

    async def compose_live(request, db, user, config, *, remote_exists=False):
        c.remote_exists_calls.append(remote_exists)
        return compose(config, c.sources.return_value)

    monkeypatch.setattr(knowledge_sources, "compose_authorized_sources", compose_live)
    plan = execution._live_plan(c.db, c.client, ACTOR, c.config)
    c.rev.config = c.config.model_dump(mode="json")
    c.rev.plan = plan
    c.rev.plan_hash = c.rev.confirmed_hash = plan["plan_hash"]
    c.db.commit()
    return c


def test_app_replacement_refuses_before_any_remote_write(app_target_context):
    c = app_target_context
    assert c.rev.plan["target_identities"][0]["asset_id"] == c.app_id
    c.client.apps.get.return_value.id = str(uuid4())
    assert run(c)["error_code"] == "publication_targets_changed"
    c.remote.create_page.assert_not_called()
    c.remote.create_link.assert_not_called()


def test_app_writer_receives_only_canonical_identity(app_target_context):
    c = app_target_context

    def write(parent, target, *, checkpoint):
        assert target["asset_id"] == c.app_id
        checkpoint(
            {
                "operation": "create_link",
                "link": dict(target, name=parent + "/asset-links/" + str(uuid4())),
            }
        )

    c.remote.create_link.side_effect = write
    assert run(c)["status"] == "succeeded"
    c.remote.create_link.assert_called_once()
    assert False in c.remote_exists_calls
    assert True in c.remote_exists_calls


def test_app_requires_frozen_identity(app_target_context):
    c = app_target_context
    plan = dict(c.rev.plan)
    plan.pop("target_identities")
    plan["plan_hash"] = execution.canonical_hash(
        {k: v for k, v in plan.items() if k != "plan_hash"}
    )
    c.rev.plan = plan
    c.rev.plan_hash = c.rev.confirmed_hash = plan["plan_hash"]
    c.db.commit()
    assert run(c)["error_code"] == "target_identities_required"
    c.remote.create_page.assert_not_called()
    c.remote.create_link.assert_not_called()


def test_second_app_resolution_cannot_redirect_before_create(app_target_context):
    c = app_target_context
    c.client.apps.get.side_effect = [
        SimpleNamespace(name="inventory-app", id=c.app_id),
        SimpleNamespace(name="inventory-app", id=str(uuid4())),
    ]
    assert run(c)["error_code"] == "publication_targets_changed"
    c.remote.create_page.assert_not_called()
    c.remote.create_link.assert_not_called()


def test_target_descriptor_order_and_duplicate_count():
    first = {
        "category": "SOURCE",
        "asset_type": "ASSET_TYPE_ACCOUNT_PAGE",
        "asset_scope_id": ACCOUNT,
        "asset_id": str(uuid4()),
    }
    second = dict(first, category="RELATED_ASSETS")
    assert execution.canonical_target_identities(
        [first, second]
    ) == execution.canonical_target_identities([second, first])
    plan = {"links": [], "target_identities": [first, second]}
    execution._check_frozen_targets(plan, [second, first], [])
    with pytest.raises(execution.ExecutionRefused, match="publication_targets_changed"):
        execution._check_frozen_targets(plan, [first, second, second], [])


@pytest.mark.parametrize("modes", [["indirect"], ["manual"], ["indirect", "manual"]])
def test_external_manifest_retains_reviewed_app_uuid(app_target_context, modes):
    import json

    from src.db_models.notifications import NotificationDb

    c = app_target_context
    if "manual" in modes:
        NotificationDb.__table__.create(c.db.get_bind())
    config = c.config.model_copy(update={"delivery_modes": modes})
    plan = execution._live_plan(c.db, c.client, ACTOR, config)
    c.rev.config = config.model_dump(mode="json")
    c.rev.plan = plan
    c.rev.plan_hash = c.rev.confirmed_hash = plan["plan_hash"]
    c.db.commit()
    result = run(c)
    assert result["status"] in ("exported", "awaiting_ack")
    manifest = result["checkpoint"]["manifest"]
    exported = json.loads(manifest["content"])
    assert exported["links"][0]["target"] == "inventory-app"
    assert exported["target_identities"] == plan["target_identities"]
    assert exported["target_identities"][0]["asset_id"] == c.app_id
    assert exported["target_resolution_policy"]["mutable_link_targets"] == "informational_only"
    assert exported["target_resolution_policy"]["on_identity_change"] == "stop_and_review"
    assert exported["remote_applied"] is False
    if "manual" in modes:
        task = c.db.get(NotificationDb, result["checkpoint"]["modes"]["manual"]["notification_id"])
        assert json.loads(task.action_payload)["data"]["manifest"] == manifest
    c.remote.create_page.assert_not_called()
    c.client.apps.get.return_value.id = str(uuid4())
    with pytest.raises(execution.ExecutionRefused, match="publication_targets_changed"):
        execution.export_manifest(c.db, c.row.id, c.client, actor=ACTOR, plan_hash=c.rev.plan_hash)


def test_manifest_rejects_app_without_reviewed_identity(app_target_context):
    c = app_target_context
    c.rev.plan = {key: value for key, value in c.rev.plan.items() if key != "target_identities"}
    with pytest.raises(execution.ExecutionRefused, match="target_identities_required"):
        execution.deterministic_manifest(c.row, c.rev)


@pytest.mark.parametrize("modes", [["indirect"], ["manual"]])
def test_external_delivery_cannot_bypass_unavailable_update_policy(context, modes):
    c = context
    set_modes(c, modes)
    c.row.remote_name = PAGE
    c.db.commit()
    with pytest.raises(execution.ExecutionRefused, match="conditional_update_unavailable"):
        execution.export_manifest(c.db, c.row.id, c.client, actor=ACTOR, plan_hash=c.rev.plan_hash)
    assert not c.rev.checkpoint
    c.remote.create_page.assert_not_called()


@pytest.mark.parametrize("modes", [["indirect"], ["manual"]])
def test_external_delivery_cannot_export_unavailable_lifecycle(context, modes):
    c = context
    config = c.config.model_copy(update={"delivery_modes": modes, "operation": "unpublish"})
    plan = compose(config, c.snapshots)
    c.rev.config = config.model_dump(mode="json")
    c.rev.plan = plan
    c.rev.plan_hash = c.rev.confirmed_hash = plan["plan_hash"]
    c.db.commit()
    with pytest.raises(execution.ExecutionRefused, match="operation_unavailable"):
        execution.export_manifest(c.db, c.row.id, c.client, actor=ACTOR, plan_hash=c.rev.plan_hash)
    assert not c.rev.checkpoint


def actor_directory(users):
    client = Mock()
    directory = {user.id: user for user in users}

    def listing(**kwargs):
        value = kwargs["filter"].split('"')[1].casefold()
        if kwargs["filter"].startswith("userName"):
            return iter(u for u in users if u.user_name.casefold() == value)
        return iter(u for u in users if any(e.value.casefold() == value for e in u.emails))

    client.users.list.side_effect = listing
    client.users.get.side_effect = lambda user_id: directory[user_id]
    return client


def actor_scim(
    user_id="actor-id",
    upn="steward@directory.example",
    mail="steward@primary.example",
    secondary="shared@example.invalid",
):
    return SimpleNamespace(
        id=user_id,
        user_name=upn,
        display_name="Steward",
        active=True,
        groups=[],
        emails=[SimpleNamespace(value=mail), SimpleNamespace(value=secondary)],
    )


@pytest.mark.parametrize(
    "role_identifier,allowed",
    [
        ("steward@directory.example", True),
        ("steward@primary.example", True),
        ("shared@example.invalid", False),
    ],
)
def test_live_job_source_auth_matches_only_verified_upn_and_primary(
    db_session, monkeypatch, tmp_path, role_identifier, allowed
):
    import json

    from src.db_models.data_domains import DataDomain
    from src.db_models.settings import AppRoleDb
    from src.tests.fixture_support import build_test_settings

    monkeypatch.setattr(execution, "get_settings", lambda: build_test_settings(str(tmp_path)))
    domain = DataDomain(name="Job identity source", created_by="steward@primary.example")
    role = AppRoleDb(
        name="Unique UPN source role",
        assigned_users=json.dumps([role_identifier]),
        feature_permissions=json.dumps(
            {"knowledge-publisher": "Read/Write", "data-domains": "Read-only"}
        ),
        home_sections='["DISCOVERY"]',
    )
    db_session.add_all([domain, role])
    db_session.flush()
    config = PublicationConfig.model_validate(
        {
            "destination": {"account_id": ACCOUNT, "domain": DOMAIN},
            "sources": [{"entity_type": "data_domain", "entity_id": domain.id}],
        }
    )
    scim = actor_scim()
    client = actor_directory([scim])
    if not allowed:
        with pytest.raises(execution.ExecutionRefused, match="actor_permission_denied"):
            execution._live_sources(db_session, client, scim.emails[0].value, config)
        return
    for actor in [scim.emails[0].value, scim.user_name]:
        request, user = execution._live_source_context(db_session, client, actor, config)
        assert user.email == scim.emails[0].value
        assert user.username == scim.user_name
        assert execution._live_sources(db_session, client, actor, config)[0].name == domain.name


def test_job_actor_secondary_never_expands_and_ambiguity_refuses():
    from src.common.knowledge_actor import ActorIdentityError, resolve_actor

    first = actor_scim()
    with pytest.raises(ActorIdentityError):
        resolve_actor(actor_directory([first]), "shared@example.invalid")
    other = actor_scim(
        "other-id",
        "other@directory.example",
        "shared@example.invalid",
        "other-secondary@example.invalid",
    )
    assert resolve_actor(actor_directory([first, other]), "shared@example.invalid").id == "other-id"
    collision = actor_scim("collision", first.emails[0].value, "different@primary.example")
    with pytest.raises(ActorIdentityError):
        resolve_actor(actor_directory([first, collision]), first.emails[0].value)


@pytest.mark.parametrize("flags", [[False], [False, None]])
def test_job_explicit_secondary_email_never_becomes_primary(flags):
    from src.common.knowledge_actor import ActorIdentityError, resolve_actor

    user = actor_scim()
    user.emails = [SimpleNamespace(value="shared@example.invalid", primary=flag) for flag in flags]
    with pytest.raises(ActorIdentityError):
        resolve_actor(actor_directory([user]), "shared@example.invalid")


def test_failure_diagnostics_record_stage_class_frames_without_exception_message(
    context, monkeypatch, caplog
):
    c = context

    def fail(*args, **kwargs):
        raise RuntimeError("private transport diagnostic")

    monkeypatch.setattr(execution, "_live_plan", fail)
    result = run(c)
    assert result["error_code"] == "publication_execution_failed"
    details = c.db.query(Event).filter_by(action="execution_failed").one().details
    assert details["stage"] == "validation"
    assert details["exception_class"] == "RuntimeError"
    assert any(frame.endswith(":fail") for frame in details["failure_frames"])
    assert "RuntimeError" in caplog.text
    assert "private transport diagnostic" not in caplog.text
    assert "private transport diagnostic" not in str(details)
