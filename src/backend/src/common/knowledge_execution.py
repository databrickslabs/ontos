"""Durable job execution; confirmation and live authorization precede remote writes.

The configured service identity performs transport. A confirmed requester receipt
and current manager bindings, direct Ontos roles and source policy authorize its
actions. Browser identity payloads, tokens and saved group grants confer no job
authority; platform deactivation alone does not revoke this explicit service mode.
"""

import asyncio
import hashlib
import json
import re
import threading
import traceback
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from weakref import WeakValueDictionary

from databricks.sdk.errors import NotFound
from sqlalchemy import text
from starlette.requests import Request

from src.common.config import get_settings
from src.common.knowledge_composer import canonical_hash
from src.common.knowledge_policy import PublicationPolicy
from src.common.knowledge_remote import KnowledgeRemote
from src.common.logging import get_logger
from src.models.knowledge_publications import PublicationConfig
from src.repositories.knowledge_publications_repository import knowledge_publications_repo as repo

_mutexes = WeakValueDictionary()
_mutex_guard = threading.Lock()
MAX_ATTEMPTS = 3
logger = get_logger(__name__)


class ExecutionRefused(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


@contextmanager
def _publication_lock(db, publication_id):
    """A session lock on a dedicated connection survives application commits."""
    bind = db.get_bind()
    engine = getattr(bind, "engine", bind)
    if engine.dialect.name == "sqlite":
        key = (str(engine.url), publication_id)
        with _mutex_guard:
            lock = _mutexes.setdefault(key, threading.Lock())
        acquired = lock.acquire(blocking=False)
        try:
            yield (lambda: None) if acquired else None
        finally:
            if acquired:
                lock.release()
        return
    if engine.dialect.name != "postgresql":
        raise ExecutionRefused("publication_lock_unavailable")
    key = int.from_bytes(
        hashlib.sha256(("knowledge-publication:" + publication_id).encode()).digest()[:8],
        "big",
        signed=True,
    )
    connection = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    acquired = False
    try:
        acquired = bool(
            connection.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": key}).scalar()
        )

        def heartbeat():
            if connection.closed or connection.invalidated:
                raise ExecutionRefused("publication_lock_lost")
            try:
                connection.execute(text("SELECT 1"))
            except Exception as exc:
                raise ExecutionRefused("publication_lock_lost") from exc

        yield heartbeat if acquired else None
    finally:
        try:
            if (
                acquired
                and not connection.execute(
                    text("SELECT pg_advisory_unlock(:key)"), {"key": key}
                ).scalar()
            ):
                connection.invalidate()
        except Exception:
            connection.invalidate()
            raise
        finally:
            connection.close()


def _live_source_context(db, client, actor, config, *, subject_context=None):
    """No cached user lookup or permissive implicit-group fallback in a job."""
    from src.common.asset_access import user_has_feature
    from src.common.features import FeatureAccessLevel
    from src.common.knowledge_actor import ActorIdentityError, primary_email, resolve_actor
    from src.controller.authorization_manager import AuthorizationManager
    from src.controller.settings_manager import SettingsManager
    from src.models.users import UserInfo

    service_revision = (subject_context or {}).get("service_revision")
    if service_revision is not None:
        from src.common.knowledge_service_context import (
            DirectPublisherAuthorization,
            DirectPublisherSettings,
            authorize_receipt,
            service_user,
        )

        subject, _, _ = authorize_receipt(db, client, service_revision)
        user = service_user(subject)
        settings_manager = DirectPublisherSettings(db, get_settings(), client)
        authorization = DirectPublisherAuthorization(settings_manager)
    else:
        try:
            principal = resolve_actor(client, actor, **(subject_context or {}))
        except ActorIdentityError as exc:
            raise ExecutionRefused("actor_identity_unavailable") from exc
        user = UserInfo(
            email=primary_email(principal),
            username=principal.user_name,
            user=principal.display_name,
            ip=None,
            groups=[group.display for group in principal.groups],
        )
        settings_manager = SettingsManager(db, get_settings(), client)
        authorization = AuthorizationManager(settings_manager)
    state = SimpleNamespace(
        settings_manager=settings_manager,
        authorization_manager=authorization,
    )
    kinds = {ref.entity_type for ref in config.sources}
    if kinds & {"asset", "data_product"}:
        from src.controller.data_products_manager import DataProductsManager

        state.data_products_manager = DataProductsManager(db, client)
    if "asset" in kinds:
        from src.controller.assets_manager import AssetsManager

        state.assets_manager = AssetsManager()
    if "data_contract" in kinds:
        from src.controller.data_contracts_manager import DataContractsManager

        state.data_contracts_manager = DataContractsManager(
            Path(__file__).resolve().parents[1] / "data"
        )
    if "ontology_concept" in kinds:
        from src.controller.semantic_models_manager import SemanticModelsManager

        state.semantic_models_manager = SemanticModelsManager(db)
    request = Request({"type": "http", "headers": [], "app": SimpleNamespace(state=state)})
    if not user_has_feature(request, user, "knowledge-publisher", FeatureAccessLevel.READ_WRITE):
        raise ExecutionRefused("actor_permission_denied")

    return request, user


def _live_sources(db, client, actor, config, *, subject_context=None):
    from src.common.knowledge_sources import load_source

    request, user = _live_source_context(db, client, actor, config, subject_context=subject_context)

    async def collect():
        return [await load_source(request, db, user, ref) for ref in config.sources]

    return asyncio.run(collect())


def _live_plan(db, client, actor, config, *, remote_exists=False, subject_context=None):
    from src.common.knowledge_sources import compose_authorized_sources

    request, user = _live_source_context(db, client, actor, config, subject_context=subject_context)
    plan = asyncio.run(
        compose_authorized_sources(
            request,
            db,
            user,
            config,
            remote_exists=remote_exists,
        )
    )
    plan["target_identities"] = canonical_target_identities(
        _authorized_job_links(
            db,
            client,
            actor,
            config,
            plan["links"],
            subject_context=subject_context,
            source_versions=plan["source_versions"],
        )
    )
    plan["plan_hash"] = canonical_hash({k: v for k, v in plan.items() if k != "plan_hash"})
    from src.common.knowledge_service_context import bind_service_policy

    return bind_service_policy(db, plan)


def _publication_settings(db):
    from src.common.knowledge_settings import publication_settings

    return publication_settings(db)


def _writer_identity(db, client, revision):
    from src.common.knowledge_service_context import authorize_receipt

    return authorize_receipt(db, client, revision)[2]


def _managed_page_guard(db, client, row, revision):
    from src.common.knowledge_service_context import authorize_receipt, require_managed_page

    if row.remote_name:
        _, policy, writer = authorize_receipt(db, client, revision)
        require_managed_page(db, row, policy, writer)


def _observe_managed_page_scope(db, client, row):
    from src.common.knowledge_service_context import require_managed_page_scope, require_policy

    # The caller already verified source and ledger authority. An unwrapped
    # GET prevents the outer remote authorization callback from recursing.
    page = KnowledgeRemote(client).get_page(row.remote_name)
    require_managed_page_scope(page, row, require_policy(db))


def _subject_context(revision, db=None, client=None):
    from src.common.knowledge_actor import ActorIdentityError
    from src.common.knowledge_subjects import validate_subject_binding

    subject = (revision.checkpoint or {}).get("actor_subject")
    if subject is None:
        raise ExecutionRefused("actor_reconfirmation_required")
    context = {
        "trusted_subject": subject,
        "plan_hash": revision.confirmed_hash,
        "expected_revision_id": revision.id,
        "expected_revision": revision.revision,
        "expected_policy_fingerprint": revision.policy_fingerprint,
    }
    try:
        validate_subject_binding(
            subject,
            revision.confirmed_by,
            revision.confirmed_hash,
            expected_revision_id=revision.id,
            expected_revision=revision.revision,
            expected_policy_fingerprint=revision.policy_fingerprint,
        )
    except ActorIdentityError as exc:
        raise ExecutionRefused("actor_reconfirmation_required") from exc
    if db is not None:
        from src.common.knowledge_service_context import authorize_receipt

        authorize_receipt(db, client, revision)
        return {"service_revision": revision}
    return context


def _validate(db, row, revision, client):
    settings = _publication_settings(db)
    config = PublicationConfig.model_validate(revision.config)
    if (
        not settings.KNOWLEDGE_PUBLISHING_ENABLED
        or not settings.KNOWLEDGE_ACCOUNT_ID
        or config.destination.account_id != settings.KNOWLEDGE_ACCOUNT_ID
        or row.account_id != config.destination.account_id
        or row.domain != config.destination.domain
        or row.domain not in getattr(settings, "KNOWLEDGE_ALLOWED_DOMAINS", [])
    ):
        raise ExecutionRefused("destination_unavailable")
    if (
        not revision.confirmed_at
        or revision.confirmed_by != row.created_by
        or not revision.confirmed_by
        or revision.confirmed_hash != revision.plan_hash
    ):
        raise ExecutionRefused("confirmation_required")
    updating = bool(row.remote_name and not (revision.checkpoint or {}).get("page"))
    if updating and not getattr(settings, "KNOWLEDGE_ALLOW_NONATOMIC_UPDATES", False):
        raise ExecutionRefused("conditional_update_unavailable")
    stored = revision.plan
    if (
        stored.get("plan_hash") != revision.plan_hash
        or canonical_hash({k: v for k, v in stored.items() if k != "plan_hash"})
        != revision.plan_hash
    ):
        raise ExecutionRefused("publication_plan_corrupt")
    subject_context = _subject_context(revision, db, client)
    _managed_page_guard(db, client, row, revision)
    action = (
        "adopt"
        if config.operation == "adopt"
        else "create"
        if not row.remote_name or (revision.checkpoint or {}).get("page")
        else "update"
    )
    policy = PublicationPolicy(db)
    if revision.policy_fingerprint != policy.fingerprint(action, row.domain):
        raise ExecutionRefused("policy_changed")
    fresh = _live_plan(
        db,
        client,
        revision.confirmed_by,
        config,
        remote_exists=bool(row.remote_name),
        subject_context=subject_context,
    )
    from src.common.knowledge_updates import bind_reviewed_update, update_review_evidence

    fresh = bind_reviewed_update(
        db, row, fresh, operation=config.operation, existing_revision=revision
    )
    _check_frozen_targets(stored, fresh.get("target_identities"), fresh["links"])
    if _canonical_plan(stored) != _canonical_plan(fresh):
        raise ExecutionRefused("publication_sources_changed")
    if any(issue["blocking"] for issue in fresh["issues"]):
        raise ExecutionRefused("publication_invalid")
    policy.ensure_approved(
        action,
        row.id,
        row.domain,
        {**stored, "requester": revision.confirmed_by},
        revision.workflow_execution_ids,
    )
    if len(config.delivery_modes) != len(set(config.delivery_modes)):
        raise ExecutionRefused("duplicate_delivery_mode")
    if config.operation != "create_or_update":
        raise ExecutionRefused("operation_unavailable")
    if updating:
        update = stored.get("remote_update")
        if not isinstance(update, dict) or update.get("remote_name") != row.remote_name:
            raise ExecutionRefused("reviewed_update_required")
        if (revision.checkpoint or {}).get("update_review") != update_review_evidence(
            revision.confirmed_by, stored
        ):
            raise ExecutionRefused("update_confirmation_required")
    if len(stored["links"]) > 100:
        raise ExecutionRefused("link_batch_limit")
    return config


_TARGET_IDENTITY_FIELDS = ("category", "asset_type", "asset_scope_id", "asset_id")


def canonical_target_identities(links):
    """Canonical descriptor order, shared with preview persistence if desired.

    Accept raw descriptors or the executor's (category, target) pairs. Preserve
    duplicate counts; never match by titles or silently ignore descriptor fields.
    """
    result = []
    for item in links:
        if isinstance(item, tuple) and len(item) == 2:
            item = {"category": item[0], **item[1]}
        if (
            not isinstance(item, dict)
            or set(item) != set(_TARGET_IDENTITY_FIELDS)
            or any(
                not isinstance(item[key], str) or not item[key] for key in _TARGET_IDENTITY_FIELDS
            )
        ):
            raise ExecutionRefused("target_identity_invalid")
        result.append(dict(item))
    return sorted(result, key=lambda item: tuple(item[key] for key in _TARGET_IDENTITY_FIELDS))


def _canonical_plan(plan):
    plan = deepcopy(plan)
    if "target_identities" in plan or not plan.get("links"):
        plan["target_identities"] = canonical_target_identities(plan.get("target_identities", []))
        plan["plan_hash"] = canonical_hash({k: v for k, v in plan.items() if k != "plan_hash"})
    return plan


def _check_frozen_targets(plan, fresh, links):
    frozen = plan.get("target_identities")
    if frozen is None:
        if any(link.get("target_type") == "app" for link in links):
            raise ExecutionRefused("target_identities_required")
        return
    if fresh is None or canonical_target_identities(frozen) != canonical_target_identities(fresh):
        raise ExecutionRefused("publication_targets_changed")


def _record(row, revision):
    return {
        "id": row.id,
        "revision": revision.revision,
        "status": revision.status,
        "remote_name": row.remote_name,
        "error_code": revision.error_code,
        "checkpoint": deepcopy(revision.checkpoint or {}),
    }


def _authorized_job_links(
    db, client, actor, config, planned_links, *, subject_context=None, source_versions=None
):
    """Reauthorize exact metadata targets before any Page or Asset Link write."""
    from fastapi import HTTPException

    from src.common.knowledge_targets import (
        TargetActorContext,
        validate_job_targets,
        validate_source_linked_job_targets,
    )

    if not planned_links:
        return []
    if (subject_context or {}).get("service_revision") is not None:
        from src.common.knowledge_service_context import service_target_descriptors
        from src.models.knowledge_publications import SourceRef

        expected_versions = source_versions or {}
        refs = [
            SourceRef(entity_type=key.split(":", 1)[0], entity_id=key.split(":", 1)[1])
            for key in expected_versions
        ]
        expanded = config.model_copy(update={"sources": refs or config.sources})

        def collect(source_config):
            return _live_sources(db, client, actor, source_config, subject_context=subject_context)

        def authorize():
            db.expire_all()
            sources = collect(expanded)
            if (
                expected_versions
                and {source.ref.key: source.version for source in sources} != expected_versions
            ):
                raise ExecutionRefused("publication_sources_changed")

        descriptors = service_target_descriptors(
            db,
            client,
            config,
            planned_links,
            collect(expanded),
            authorize=authorize,
            load_sources=collect,
        )
        return [
            (item["category"], {key: value for key, value in item.items() if key != "category"})
            for item in descriptors
        ]
    from src.db_models.knowledge_publications import KnowledgePublicationDb
    from src.models.knowledge_publications import PublicationLink

    links = [PublicationLink.model_validate(item).model_dump(mode="json") for item in planned_links]
    known_pages, other_links = [], []
    for link in links:
        if link["target_type"] != "page":
            other_links.append(link)
            continue
        if link["asset_scope_id"] != config.destination.account_id:
            raise ExecutionRefused("link_scope_mismatch")
        known = (
            db.query(KnowledgePublicationDb)
            .filter_by(
                account_id=config.destination.account_id,
                created_by=actor,
                remote_name="pages/" + link["target"],
            )
            .one_or_none()
        )
        if known is None:
            # Custom account Pages still need independently verified actor ACLs.
            other_links.append(link)
            continue
        target_revision = repo.revision(db, known)
        target_config = PublicationConfig.model_validate(target_revision.config)
        _live_sources(db, client, actor, target_config, subject_context=subject_context)
        # This proves access to a known managed metadata association, never
        # native Page body access or UC data grants. The Page API resolves the
        # immutable target again; no remote body is copied under the job SP.
        known_pages.append(
            {
                "category": link["category"],
                "asset_type": "ASSET_TYPE_ACCOUNT_PAGE",
                "asset_scope_id": link["asset_scope_id"],
                "asset_id": link["target"],
            }
        )
    sources = _live_sources(db, client, actor, config, subject_context=subject_context)
    try:
        descriptors = validate_source_linked_job_targets(
            client,
            other_links,
            config.destination.account_id,
            sources,
        )
    except HTTPException as exc:
        if (
            not isinstance(exc.detail, dict)
            or exc.detail.get("code") != "target_source_binding_required"
        ):
            raise
        # Custom targets require current actor ACL/UC grant proof. A successful
        # metadata lookup with the job SP alone never authorizes the actor.
        descriptors = validate_job_targets(
            client,
            other_links,
            config.destination.account_id,
            TargetActorContext(actor=actor, subject_context=subject_context),
        )
    descriptors += known_pages
    return [
        (item["category"], {key: value for key, value in item.items() if key != "category"})
        for item in descriptors
    ]


def execute_queued(db, publication_id, client):
    """Execute a confirmed durable ID. Commit each returned remote identity.

    All writers of running revisions must honor the publication lock/state guard.
    A database outage after remote success propagates; recovery retries the same
    account+caller-scoped request ID. No automatic remote rollback or deletion.
    """
    with _publication_lock(db, publication_id) as acquired:
        if not acquired:
            return {"id": publication_id, "status": "running", "error_code": "publication_busy"}
        db.expire_all()
        row = repo.get(db, publication_id, lock=True)
        if row is None:
            raise ExecutionRefused("publication_not_found")
        revision = repo.revision(db, row)
        if row.status == revision.status and row.status in {
            "succeeded",
            "exported",
            "awaiting_ack",
            "acknowledged",
        }:
            return _record(row, revision)
        if (
            row.status not in {"queued", "running", "failed", "partial"}
            or revision.status != row.status
        ):
            raise ExecutionRefused("publication_not_queued")
        number, revision_id = row.current_revision, revision.id
        if revision.attempt >= MAX_ATTEMPTS:
            row.status = revision.status = (
                "partial" if row.remote_name or revision.checkpoint else "failed"
            )
            revision.error_code = "attempt_limit"
            repo.event(
                db,
                row,
                "execution_exhausted",
                revision.confirmed_by or row.created_by,
                code="attempt_limit",
            )
            db.commit()
            return _record(row, revision)

        def current():
            acquired()
            db.expire_all()
            latest = repo.get(db, publication_id, lock=True)
            rev = repo.revision(db, latest) if latest else None
            if (
                latest is None
                or latest.current_revision != number
                or rev.id != revision_id
                or latest.status != "running"
                or rev.status != "running"
            ):
                raise ExecutionRefused("publication_superseded")
            return latest, rev

        row.status = revision.status = "running"
        revision.attempt += 1
        revision.error_code = None
        db.commit()

        def authorize_remote():
            latest, rev = current()
            _validate(db, latest, rev, client)
            if latest.remote_name:
                _observe_managed_page_scope(db, client, latest)
                latest, rev = current()
                _validate(db, latest, rev, client)

        remote = KnowledgeRemote(client, authorize=authorize_remote)
        remote_started = False
        stage = "validation"
        try:
            row, revision = current()
            config = _validate(db, row, revision, client)
            # Preflight every link before creating a Page; unknown types/scopes
            # must not leave avoidable remote partial state.
            direct = "direct" in config.delivery_modes
            links = []
            if direct:
                stage = "target_validation"
                fresh_links = _authorized_job_links(
                    db,
                    client,
                    revision.confirmed_by,
                    config,
                    revision.plan["links"],
                    subject_context=_subject_context(revision, db, client),
                    source_versions=revision.plan["source_versions"],
                )
                _check_frozen_targets(
                    revision.plan, canonical_target_identities(fresh_links), revision.plan["links"]
                )
                # Only the reviewed canonical descriptors reach the remote writer.
                frozen = revision.plan.get("target_identities")
                links = [
                    (
                        item["category"],
                        {key: value for key, value in item.items() if key != "category"},
                    )
                    for item in canonical_target_identities(
                        frozen if frozen is not None else fresh_links
                    )
                ]

            def checkpoint(event):
                latest, rev = current()
                progress = deepcopy(rev.checkpoint or {})
                if event["operation"] == "create_page":
                    page = event["page"]
                    if latest.remote_name and latest.remote_name != page["name"]:
                        raise ExecutionRefused("remote_identity_changed")
                    latest.remote_name = page["name"]
                    latest.baseline = {
                        key: deepcopy(page[key]) for key in rev.plan["update_mask"] if key in page
                    }
                    progress["page"] = deepcopy(event)
                elif event["operation"].startswith("update_page_"):
                    if event.get("name", event.get("remote_name")) != latest.remote_name:
                        raise ExecutionRefused("remote_identity_changed")
                    update = progress.setdefault("update", {})
                    stage = event["operation"].removeprefix("update_page_")
                    if stage == "intent":
                        reviewed = rev.plan.get("remote_update", {})
                        if (
                            event.get("patch") != reviewed.get("patch")
                            or event.get("update_mask") != reviewed.get("update_mask")
                            or event.get("baseline")
                            != {
                                **reviewed.get("baseline", {}),
                                "name": latest.remote_name,
                            }
                        ):
                            raise ExecutionRefused("update_checkpoint_invalid")
                        if update.get("intent") and not update.get("aborted"):
                            raise ExecutionRefused("update_outcome_unknown")
                        update.clear()
                        update["intent"] = deepcopy(event)
                        update["outcome"] = "unknown"
                    elif stage == "aborted":
                        if (
                            not update.get("intent")
                            or update.get("ack")
                            or event.get("reason") not in {"drift", "revalidation_failed"}
                        ):
                            raise ExecutionRefused("update_checkpoint_invalid")
                        update["aborted"] = deepcopy(event)
                        update["outcome"] = "not_written"
                    elif stage == "ack":
                        if not update.get("intent") or update.get("aborted"):
                            raise ExecutionRefused("update_checkpoint_invalid")
                        if event.get("page", {}).get("name") != latest.remote_name:
                            raise ExecutionRefused("remote_identity_changed")
                        update["ack"] = deepcopy(event)
                        update["outcome"] = "acknowledged"
                    elif stage == "observed":
                        if (
                            not update.get("ack")
                            or event.get("page", {}).get("name") != latest.remote_name
                        ):
                            raise ExecutionRefused("update_checkpoint_invalid")
                        update["observed"] = deepcopy(event)
                        update["outcome"] = "observed"
                    else:
                        raise ExecutionRefused("update_checkpoint_invalid")
                elif event["operation"] == "create_link":
                    existing = list(latest.owned_links or [])
                    if not any(item.get("name") == event["link"]["name"] for item in existing):
                        latest.owned_links = existing + [{**event["link"], "ownership": "unknown"}]
                    progress.setdefault("links", {})[link_key] = deepcopy(event)
                rev.checkpoint = progress
                repo.event(
                    db, latest, "remote_checkpoint", rev.confirmed_by, operation=event["operation"]
                )
                db.commit()

            if not direct:
                stage = "artifact_delivery"
                row, revision = current()
                _deliver_artifacts(db, row, revision, config, client)
                db.commit()
                return _record(row, revision)
            # request_id is account+caller scoped: changing the job principal
            # on a retry could otherwise create a duplicate Page.
            stage = "writer_verification"
            writer = _writer_identity(db, client, revision)
            progress = deepcopy(revision.checkpoint or {})
            if progress.get("writer") not in (None, writer):
                raise ExecutionRefused("writer_identity_changed")
            progress["writer"] = writer
            if not row.remote_name:
                progress["remote_outcome"] = "unknown"
            revision.checkpoint = progress
            db.commit()
            row, revision = current()
            update = revision.plan.get("remote_update")
            if update is not None:
                stage = "page_update"
                _validate(db, row, revision, client)
                recovery = (revision.checkpoint or {}).get("update", {})
                if recovery.get("aborted"):
                    raise ExecutionRefused("update_review_required")
                if recovery.get("intent") and not recovery.get("ack"):
                    raise ExecutionRefused("update_outcome_unknown")
                if recovery.get("ack"):
                    # An acknowledged write may recover observation only; never
                    # PATCH again after a transport/persistence/readback failure.
                    observed = remote.get_page(row.remote_name)
                    if observed.get("name") != row.remote_name or any(
                        key not in observed or observed[key] != value
                        for key, value in update["patch"].items()
                    ):
                        raise ExecutionRefused("update_observation_unverified")
                    checkpoint(
                        {
                            "operation": "update_page_observed",
                            "name": row.remote_name,
                            "page": observed,
                            "observation": "observed",
                            "conditional_write": False,
                        }
                    )
                else:
                    remote_started = True
                    observed = remote.update_page(
                        row.remote_name,
                        update["patch"],
                        update["update_mask"],
                        {**update["baseline"], "name": row.remote_name},
                        allow_nonatomic=True,
                        checkpoint=checkpoint,
                        before_write=authorize_remote,
                    )
                row, revision = current()
            else:
                if not row.remote_name:
                    stage = "page_create"
                    remote_started = True
                    remote.create_page(
                        revision.plan["page"], revision.request_id, checkpoint=checkpoint
                    )
                row, revision = current()
                # Create retries never overwrite a changed remote Page.
                stage = "page_observation"
                observed = remote.get_page(row.remote_name)
            if any(observed.get(key) != value for key, value in revision.plan["page"].items()):
                raise ExecutionRefused("remote_content_unverified")
            for category, target in links:
                stage = "link_delivery"
                row, revision = current()
                _validate(db, row, revision, client)
                link_key = canonical_hash({"category": category, **target})
                saved = (revision.checkpoint or {}).get("links", {}).get(link_key)
                if saved is not None:
                    persisted = saved.get("link", {})
                    name = persisted.get("name")
                    parent = row.remote_name + "/asset-link-categories/" + category
                    if (
                        not isinstance(name, str)
                        or not name.startswith(parent + "/asset-links/")
                        or any(persisted.get(field) != value for field, value in target.items())
                    ):
                        raise ExecutionRefused("checkpointed_link_identity_mismatch")
                    try:
                        observed_link = remote.get_link(name)
                    except NotFound as exc:
                        # NOT_FOUND can also mean an unresolved target, so neither
                        # success nor ownership-safe recreation can be inferred.
                        raise ExecutionRefused("checkpointed_link_unavailable") from exc
                    if (
                        observed_link.get("name") != name
                        or any(observed_link.get(field) != value for field, value in target.items())
                        or (
                            persisted.get("create_time") is not None
                            and observed_link.get("create_time") != persisted["create_time"]
                        )
                    ):
                        raise ExecutionRefused("checkpointed_link_identity_mismatch")
                    continue
                remote_started = True
                remote.create_link(
                    row.remote_name + "/asset-link-categories/" + category,
                    target,
                    checkpoint=checkpoint,
                )
            row, revision = current()
            stage = "delivery_completion"
            from src.common.knowledge_updates import merge_owned_baseline, owned_baseline

            row.baseline = merge_owned_baseline(
                owned_baseline(db, row), observed, revision.plan["update_mask"]
            )
            progress = deepcopy(revision.checkpoint or {})
            progress.setdefault("modes", {})["direct"] = {
                "status": "succeeded",
                "remote_state": observed.get("state"),
                "observation": "observed",
            }
            revision.checkpoint = progress
            _deliver_artifacts(db, row, revision, config, client)
            revision.error_code = None
            repo.event(
                db,
                row,
                "execution_succeeded",
                revision.confirmed_by,
                remote_state=observed.get("state"),
                observation="observed",
            )
            db.commit()
            return _record(row, revision)
        except Exception as exc:
            db.rollback()
            acquired()  # Never record failure after losing the dedicated publication lock.
            # Do not clobber a superseding revision or cancellation after a
            # persistence failure. Failure to persist propagates to the job.
            db.expire_all()
            row = repo.get(db, publication_id, lock=True)
            if row is None or row.current_revision != number:
                raise
            revision = repo.revision(db, row)
            if revision.id != revision_id or row.status != "running":
                raise
            update_progress = (revision.checkpoint or {}).get("update", {})
            if revision.plan.get("remote_update") is not None:
                has_remote = not update_progress.get("aborted") and bool(
                    update_progress.get("intent") or update_progress.get("ack") or remote_started
                )
            else:
                has_remote = bool(
                    row.remote_name
                    or (revision.checkpoint or {}).get("page")
                    or (revision.checkpoint or {}).get("remote_outcome") == "unknown"
                    or remote_started
                )
            row.status = revision.status = "partial" if has_remote else "failed"
            revision.error_code = getattr(exc, "code", None) or "publication_execution_failed"
            exception_class = type(exc).__name__
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", exception_class) is None:
                exception_class = "Exception"
            frames = [
                f"{Path(frame.f_code.co_filename).name}:{line}:{frame.f_code.co_name}"
                for frame, line in traceback.walk_tb(exc.__traceback__)
            ][-4:]
            # No exception text, source values, credentials or chained SDK response.
            logger.error(
                "Knowledge execution failed publication=%s stage=%s exception_class=%s frames=%s",
                row.id,
                stage,
                exception_class,
                frames,
            )
            repo.event(
                db,
                row,
                "execution_failed",
                revision.confirmed_by or row.created_by,
                code=revision.error_code,
                stage=stage,
                exception_class=exception_class,
                failure_frames=frames,
                remote_outcome=(
                    "not_written"
                    if (revision.checkpoint or {}).get("update", {}).get("aborted")
                    else "unknown"
                    if remote_started
                    else "not_started"
                ),
            )
            db.commit()
            return _record(row, revision)


def deterministic_manifest(publication, revision):
    """Pure, non-executable export; identical durable revision yields identical bytes.

    This is a proposal artifact, never evidence that external changes occurred.
    It contains no credentials, source snapshots or executable templates.
    """
    links = revision.plan["links"]
    frozen = revision.plan.get("target_identities")
    if frozen is None and any(link.get("target_type") == "app" for link in links):
        raise ExecutionRefused("target_identities_required")
    targets = canonical_target_identities(frozen or [])
    payload = {
        "schema": "ontos.knowledge-publication/v1",
        "publication_id": publication.id,
        "revision": revision.revision,
        "plan_hash": revision.plan_hash,
        "request_id": revision.request_id,
        "destination": deepcopy(revision.config["destination"]),
        "operation": revision.config.get("operation", "create_or_update"),
        "remote_name": publication.remote_name,
        "baseline": deepcopy(publication.baseline),
        "page": deepcopy(revision.plan["page"]),
        "update_mask": list(revision.plan["update_mask"]),
        "remote_update": deepcopy(revision.plan.get("remote_update")),
        "links": deepcopy(links),
        "target_identities": targets,
        "target_resolution_policy": {
            "authority": "target_identities",
            "mutable_link_targets": "informational_only",
            "on_identity_change": "stop_and_review",
            "instruction": "Apply only the reviewed canonical asset identities. Never resolve an App name again; verify its frozen ID or stop for a new review.",
        },
        "source_versions": deepcopy(revision.plan["source_versions"]),
        "remote_applied": False,
        "conditional_write_available": False,
        "writer": "direct_job"
        if "direct" in revision.config.get("delivery_modes", ["direct"])
        else "external_operator",
    }
    content = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    return {
        "media_type": "application/json",
        "filename": f"knowledge-{publication.id}-r{revision.revision}.json",
        "sha256": hashlib.sha256(content.encode()).hexdigest(),
        "content": content,
    }


def _deliver_artifacts(db, row, revision, config, client):
    """Create manual notification and checkpoint in the SAME transaction."""
    progress = deepcopy(revision.checkpoint or {})
    modes = progress.setdefault("modes", {})
    # Persist the same manifest once, before direct execution's observed state
    # can change its inputs. Retrying never regenerates a confirmed artifact.
    manifest = progress.setdefault("manifest", deterministic_manifest(row, revision))
    if "indirect" in config.delivery_modes:
        modes.setdefault(
            "indirect",
            {"status": "exported", "manifest_sha256": manifest["sha256"], "remote_applied": False},
        )
    if "manual" in config.delivery_modes and "manual" not in modes:
        revision.checkpoint = deepcopy(progress)
        db.flush()  # Ensure a real outer write transaction before the delivery savepoint.
        from src.controller.notifications_manager import NotificationsManager
        from src.controller.settings_manager import SettingsManager

        notifications = NotificationsManager(SettingsManager(db, get_settings(), client))
        notification = notifications.create_delivery_notification(
            db,
            change_type="knowledge_publication",
            entity_type="KnowledgePublication",
            entity_id=row.id,
            data={
                "publication_id": row.id,
                "revision": revision.revision,
                "plan_hash": revision.plan_hash,
                "manifest": manifest,
                "remote_applied": False,
                "instructions": (
                    "Observe direct-job progress; do not execute a second remote write"
                    if "direct" in config.delivery_modes
                    else "Use only the manifest target_identities; verify frozen identities and stop on change. Acknowledgment is an attestation, not remote verification"
                ),
            },
            source_user=revision.confirmed_by,
        )
        if notification is None:
            raise ExecutionRefused("manual_task_unavailable")
        modes["manual"] = {
            "status": "awaiting_ack",
            "notification_id": notification.id,
            "manifest_sha256": manifest["sha256"],
            "remote_applied": False,
            "writer": "direct_job" if "direct" in config.delivery_modes else "external_operator",
        }
    revision.checkpoint = progress
    if "manual" in modes and modes["manual"]["status"] == "awaiting_ack":
        row.status = revision.status = "awaiting_ack"
    elif "direct" in modes and modes["direct"]["status"] == "succeeded":
        row.status = revision.status = "succeeded"
    else:
        row.status = revision.status = "exported"
    repo.event(
        db,
        row,
        "delivery_prepared",
        revision.confirmed_by,
        modes={mode: value["status"] for mode, value in modes.items()},
    )


def export_manifest(db, publication_id, client, *, actor, plan_hash):
    """Route contract: reauthorize owner, validate exact confirmation, return artifact.

    Reads only a previously durable exported manifest; the route owns HTTP headers.
    """
    db.expire_all()  # Read-only entry: discard earlier request authorization/source snapshots.
    row = repo.get(db, publication_id)
    if row is None or row.created_by != actor:
        raise ExecutionRefused("publication_not_found")
    revision = repo.revision(db, row)
    if revision.plan_hash != plan_hash:
        raise ExecutionRefused("publication_stale")
    _validate(db, row, revision, client)
    manifest = (revision.checkpoint or {}).get("manifest")
    if not manifest or "indirect" not in (revision.checkpoint or {}).get("modes", {}):
        raise ExecutionRefused("manifest_unavailable")
    return deepcopy(manifest)


def acknowledge_manual(db, publication_id, client, *, actor, plan_hash, notification_id):
    """Record an owner attestation, NEVER remote publication success.

    Route must authenticate actor; matching is against the confirmed DB owner.
    Rechecks live permissions/sources/policy and binds the exact task/revision.
    """
    with _publication_lock(db, publication_id) as held:
        if not held:
            raise ExecutionRefused("publication_busy")
        held()
        db.expire_all()
        row = repo.get(db, publication_id, lock=True)
        if row is None or row.created_by != actor:
            raise ExecutionRefused("publication_not_found")
        revision = repo.revision(db, row)
        if revision.plan_hash != plan_hash:
            raise ExecutionRefused("publication_stale")
        _validate(db, row, revision, client)
        progress = deepcopy(revision.checkpoint or {})
        task = progress.get("modes", {}).get("manual")
        if not task or task.get("notification_id") != notification_id:
            raise ExecutionRefused("manual_task_mismatch")
        if task["status"] == "acknowledged":
            return _record(row, revision)
        if row.status != "awaiting_ack" or task["status"] != "awaiting_ack":
            raise ExecutionRefused("manual_task_state")
        from src.db_models.notifications import NotificationDb

        notification = db.get(NotificationDb, notification_id)
        if notification is None or notification.action_type != "delivery_manual":
            raise ExecutionRefused("manual_task_unavailable")
        task.update(
            status="acknowledged",
            acknowledged_by=actor,
            remote_applied=False,
            observation="operator_attestation_only",
        )
        notification.read = True
        revision.checkpoint = progress
        row.status = revision.status = "acknowledged"
        repo.event(
            db,
            row,
            "manual_acknowledged",
            actor,
            notification_id=notification_id,
            remote_verified=False,
        )
        db.commit()
        return _record(row, revision)
