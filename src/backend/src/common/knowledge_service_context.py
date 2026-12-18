"""Explicit service-policy authority; no delegated-user directory fallback.

Receipts record authenticated human approval. Current administrator bindings,
direct Ontos user roles and current source guards authorize each service action.
Workspace-group claims and role-switcher/team-role overrides never authorize a
service job. Platform user deactivation alone does not revoke this authority.
"""

from copy import deepcopy
from types import SimpleNamespace

from starlette.requests import Request

from src.common.knowledge_actor import ActorIdentityError
from src.common.knowledge_composer import canonical_hash
from src.common.knowledge_service_authority import attest_service_writer
from src.common.knowledge_subjects import validate_subject_binding
from src.controller.authorization_manager import AuthorizationManager
from src.controller.settings_manager import SettingsManager
from src.models.users import UserInfo


class PublisherServiceError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


class DirectPublisherSettings(SettingsManager):
    def get_applied_role_override_for_user(self, user_email):
        return None


class DirectPublisherAuthorization(AuthorizationManager):
    def get_user_effective_permissions(
        self,
        user_groups,
        team_role_override=None,
        user_email=None,
        user_username=None,
    ):
        return super().get_user_effective_permissions(
            [],
            None,
            user_email=user_email,
            user_username=user_username,
        )


def service_user(subject):
    return UserInfo(
        email=subject["email"],
        username=subject["user_name"],
        user=subject["user_name"],
        groups=[],
        ip=None,
    )


def load_policy(db):
    from src.common.knowledge_service_policy import load_service_policy

    return load_service_policy(db)


def require_policy(db):
    policy = load_policy(db)
    if policy.mode != "publisher_service":
        raise PublisherServiceError("publisher_service_not_configured")
    return policy


def policy_envelope(policy):
    enabled = policy.mode == "publisher_service" and policy.publishing_enabled
    return {
        "mode": policy.mode,
        "enabled": enabled,
        "writer": {
            "principal_id": policy.writer_principal_id,
            "client_id": policy.writer_client_id,
            "workspace_id": policy.workspace_id,
            "account_id": policy.account_id,
        }
        if enabled
        else None,
        "requester_verification": "authenticated_self_and_direct_bindings",
        "page_access": "managed_pages_only",
        "per_user_page_acl": False,
        "platform_deactivation_revokes_queued_work": False,
    }


def bind_service_policy(db, plan):
    policy = load_policy(db)
    if policy.mode != "publisher_service":
        return plan
    result = deepcopy(plan)
    result["authorization"] = {**policy_envelope(policy), "policy_hash": policy.fingerprint}
    result["plan_hash"] = canonical_hash({k: v for k, v in result.items() if k != "plan_hash"})
    return result


def request_context(request, db, user, *, fresh=False, required_level=None):
    """Authenticate self and current binding before service source access."""
    from fastapi import HTTPException

    from src.common.asset_access import user_has_feature
    from src.common.features import FeatureAccessLevel
    from src.common.knowledge_service_subjects import authenticated_service_identity
    from src.common.workspace_client import get_obo_workspace_client

    required_level = required_level or FeatureAccessLevel.READ_ONLY
    if fresh:
        db.expire_all()
    policy = load_policy(db)
    if policy.mode != "publisher_service":
        return request, user
    if isinstance(
        getattr(request.app.state, "authorization_manager", None), DirectPublisherAuthorization
    ):
        if user.groups:
            raise PublisherServiceError("publisher_direct_role_required")
        if not user_has_feature(request, user, "knowledge-publisher", required_level):
            raise PublisherServiceError("publisher_direct_role_required")
        return request, user
    cached = getattr(request.state, "_publisher_direct_context", None)
    if cached is not None and not fresh:
        if not user_has_feature(cached[0], cached[1], "knowledge-publisher", required_level):
            raise PublisherServiceError("publisher_direct_role_required")
        return cached
    if not request.headers.get("x-forwarded-access-token"):
        raise HTTPException(403, {"code": "authenticated_user_token_required"})
    try:
        identity = authenticated_service_identity(get_obo_workspace_client(request), user)
    except Exception:
        raise PublisherServiceError("authenticated_requester_unavailable") from None
    try:
        policy.require_manager(identity)
    except ValueError:
        raise PublisherServiceError("publisher_service_manager_required") from None
    client = getattr(getattr(request.app.state, "settings_manager", None), "_client", None)
    clean_request, clean_user = direct_request(request, db, client, user)
    if not user_has_feature(clean_request, clean_user, "knowledge-publisher", required_level):
        raise HTTPException(403, {"code": "publisher_direct_role_required"})
    request.state._publisher_service_identity = identity
    request.state._publisher_direct_context = (clean_request, clean_user)
    return clean_request, clean_user


def authorize_receipt(db, client, revision):
    """Re-read policy and binding; a saved receipt never grants permission alone."""
    policy = require_policy(db)
    progress = revision.checkpoint or {}
    subject = progress.get("actor_subject")
    receipt = progress.get("publisher_service")
    if (revision.plan.get("authorization") or {}).get("policy_hash") != policy.fingerprint:
        raise PublisherServiceError("publisher_service_policy_changed")
    try:
        subject = validate_subject_binding(
            subject,
            revision.confirmed_by,
            revision.confirmed_hash,
            expected_revision_id=revision.id,
            expected_revision=revision.revision,
            expected_policy_fingerprint=revision.policy_fingerprint,
        )
    except ActorIdentityError as exc:
        raise PublisherServiceError("actor_reconfirmation_required") from exc
    if not isinstance(receipt, dict) or receipt.get("policy_hash") != policy.fingerprint:
        raise PublisherServiceError("publisher_service_policy_changed")
    try:
        policy.require_manager(subject)
    except ValueError:
        raise PublisherServiceError("publisher_service_manager_required") from None
    writer = attest_service_writer(client, policy)
    if receipt != {
        "mode": "publisher_service",
        "policy_hash": policy.fingerprint,
        "writer": writer,
    }:
        raise PublisherServiceError("publisher_service_policy_changed")
    return subject, policy, writer


def bind_receipt(db, client, subject, *, expected_policy_hash):
    policy = require_policy(db)
    if expected_policy_hash != policy.fingerprint:
        raise PublisherServiceError("publisher_service_policy_changed")
    policy.require_manager(subject)
    writer = attest_service_writer(client, policy)
    if require_policy(db).fingerprint != expected_policy_hash:
        raise PublisherServiceError("publisher_service_policy_changed")
    return {"mode": "publisher_service", "policy_hash": policy.fingerprint, "writer": writer}


def direct_request(request, db, client, user):
    """Copy request state; never mutate the app's shared settings or authorization."""
    from src.common.config import get_settings

    state = request.app.state
    values = dict(getattr(state, "_state", vars(state)))
    settings = DirectPublisherSettings(db, get_settings(), client)
    values["settings_manager"] = settings
    values["authorization_manager"] = DirectPublisherAuthorization(settings)
    scope = dict(request.scope)
    scope["headers"] = []
    scope["state"] = {}
    scope["app"] = SimpleNamespace(state=SimpleNamespace(**values))
    clean_user = user.model_copy(update={"groups": []})
    return Request(scope, receive=request.receive), clean_user


def require_managed_page(db, row, policy, writer):
    """Only the durable original-create ledger can establish Page ownership."""
    from src.db_models.knowledge_publications import KnowledgePublicationRevisionDb

    if (
        row.account_id != policy.account_id
        or row.domain not in policy.domains
        or not isinstance(row.remote_name, str)
    ):
        raise PublisherServiceError("managed_page_required")
    revisions = db.query(KnowledgePublicationRevisionDb).filter_by(publication_id=row.id).all()
    for revision in revisions:
        progress = revision.checkpoint or {}
        page = progress.get("page")
        recorded_writer = progress.get("writer")
        if (
            isinstance(page, dict)
            and page.get("operation") == "create_page"
            and page.get("request_id") == revision.request_id
            and isinstance(page.get("page"), dict)
            and page["page"].get("name") == row.remote_name
            and recorded_writer == writer
            and revision.confirmed_hash == revision.plan_hash
            and (progress.get("publisher_service") or {}).get("writer") == writer
        ):
            return deepcopy(writer)
    raise PublisherServiceError("managed_page_required")


def require_managed_page_scope(page, row, policy):
    """A create ledger never authorizes a subsequently moved Page."""
    if (
        not isinstance(page, dict)
        or page.get("name") != row.remote_name
        or page.get("domain") != row.domain
        or row.domain not in policy.domains
    ):
        raise PublisherServiceError("managed_page_scope_changed")


def read_managed_page(request, db, user, row, client, *, adoption=False):
    """Managed Page read under explicit service authority, never OBO fallback."""
    import asyncio

    from src.common.asset_access import user_has_feature
    from src.common.features import FeatureAccessLevel
    from src.common.knowledge_adoption import FEATURES
    from src.common.knowledge_remote import KnowledgeRemote
    from src.common.knowledge_sources import load_source
    from src.models.knowledge_publications import PublicationConfig
    from src.repositories.knowledge_publications_repository import (
        knowledge_publications_repo as repo,
    )

    expected = (row.id, row.current_revision, row.remote_name)

    def authorize():
        db.expire_all()
        current = repo.get(db, expected[0], lock=True)
        if (
            current is None
            or (current.id, current.current_revision, current.remote_name) != expected
            or current.status in {"queued", "running"}
        ):
            raise PublisherServiceError("publication_changed")
        policy = require_policy(db)
        if not policy.allow_read or (adoption and not policy.allow_adopt):
            raise PublisherServiceError("managed_page_read_disabled")
        clean_request, clean_user = request_context(request, db, user, fresh=True)
        writer = attest_service_writer(client, policy)
        require_managed_page(db, current, policy, writer)
        config = PublicationConfig.model_validate(repo.revision(db, current).config)
        if adoption and config.adoption_target is not None:
            feature = FEATURES[config.adoption_target.source.entity_type]
            if not user_has_feature(
                clean_request, clean_user, feature, FeatureAccessLevel.READ_WRITE
            ):
                raise PublisherServiceError("adoption_source_write_required")

        async def collect():
            return [await load_source(clean_request, db, clean_user, ref) for ref in config.sources]

        asyncio.run(collect())
        return writer

    remote = KnowledgeRemote(client, authorize=authorize)
    page = remote.get_page(expected[2])
    writer = authorize()  # A revoked read never returns its body to the caller.
    current = repo.get(db, expected[0], lock=True)
    require_managed_page_scope(page, current, require_policy(db))
    repo.event(
        db,
        current,
        "managed_page_read",
        user.email,
        requester_subject_id=getattr(request.state, "_publisher_service_identity", {}).get("id"),
        executing_principal_id=writer["principal_id"],
        account_id=writer["account_id"],
        workspace_id=writer["workspace_id"],
        remote_name=expected[2],
        adoption=adoption,
    )
    db.flush()
    return page


def service_target_descriptors(db, client, config, links, sources, *, authorize, load_sources):
    """Metadata-only native links need exact source proof; Pages need our ledger."""
    from src.common.knowledge_remote import KnowledgeRemote
    from src.common.knowledge_targets import validate_source_linked_job_targets
    from src.db_models.knowledge_publications import KnowledgePublicationDb
    from src.models.knowledge_publications import PublicationConfig
    from src.repositories.knowledge_publications_repository import (
        knowledge_publications_repo as repo,
    )

    if not links:
        return []
    authorize()
    policy = require_policy(db)
    writer = attest_service_writer(client, policy)
    ordinary, managed = [], []
    for link in links:
        if link["target_type"] != "page":
            ordinary.append(link)
            continue
        if link["asset_scope_id"] != policy.account_id:
            raise PublisherServiceError("managed_page_required")
        known = (
            db.query(KnowledgePublicationDb)
            .filter_by(
                account_id=policy.account_id,
                remote_name="pages/" + link["target"],
            )
            .one_or_none()
        )
        if known is None:
            raise PublisherServiceError("managed_page_required")
        require_managed_page(db, known, policy, writer)
        load_sources(PublicationConfig.model_validate(repo.revision(db, known).config))
        if not policy.allow_read:
            raise PublisherServiceError("managed_page_read_disabled")
        page = KnowledgeRemote(client, authorize=authorize).get_page(known.remote_name)
        authorize()
        require_managed_page(db, known, require_policy(db), writer)
        load_sources(PublicationConfig.model_validate(repo.revision(db, known).config))
        require_managed_page_scope(page, known, require_policy(db))
        managed.append(
            {
                "category": link["category"],
                "asset_type": "ASSET_TYPE_ACCOUNT_PAGE",
                "asset_scope_id": policy.account_id,
                "asset_id": link["target"],
            }
        )
    result = validate_source_linked_job_targets(
        client,
        ordinary,
        policy.account_id,
        sources,
        verified_workspace_id=writer["workspace_id"],
        verified_account_id=writer["account_id"],
        authorize=authorize,
    )
    authorize()
    return result + managed


def resolve_request_targets(request, db, user, config, plan):
    """Synchronous boundary; async routes run this complete collector in a thread."""
    import asyncio

    from src.common.knowledge_sources import load_source
    from src.models.knowledge_publications import SourceRef

    client = getattr(getattr(request.app.state, "settings_manager", None), "_client", None)
    original_policy = require_policy(db)
    source_versions = plan["source_versions"]

    def collect_for(source_config):
        clean_request, clean_user = request_context(request, db, user, fresh=True)

        async def collect():
            return [
                await load_source(clean_request, db, clean_user, ref)
                for ref in source_config.sources
            ]

        return asyncio.run(collect())

    refs = [
        SourceRef(entity_type=key.split(":", 1)[0], entity_id=key.split(":", 1)[1])
        for key in source_versions
    ]
    expanded = config.model_copy(update={"sources": refs})

    def authorize():
        if require_policy(db).fingerprint != original_policy.fingerprint:
            raise PublisherServiceError("publisher_service_policy_changed")
        snapshots = collect_for(expanded)
        if {source.ref.key: source.version for source in snapshots} != source_versions:
            raise PublisherServiceError("publication_sources_changed")
        attest_service_writer(client, require_policy(db))

    sources = collect_for(expanded)
    return service_target_descriptors(
        db, client, config, plan["links"], sources, authorize=authorize, load_sources=collect_for
    )
