"""Authenticated publication planning and durable confirmation endpoints."""

from databricks.sdk.errors import PermissionDenied
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from src.common.authorization import PermissionChecker
from src.common.config import get_settings
from src.common.database import get_db
from src.common.dependencies import CurrentUserDep, SettingsManagerDep, WorkspaceClientDep
from src.common.features import FeatureAccessLevel
from src.common.knowledge_proposals import suggest_configuration
from src.common.knowledge_settings import publication_settings
from src.common.knowledge_sources import compose_authorized_sources, load_source, search_sources
from src.common.logging import get_logger
from src.controller.knowledge_publications_manager import (
    KnowledgePublicationsManager,
    PublicationError,
)
from src.models.knowledge_publications import (
    PublicationConfig,
    PublicationConfirm,
    PublicationQueue,
    PublicationResolution,
)
from src.repositories.knowledge_publications_repository import knowledge_publications_repo as repo

logger = get_logger(__name__)
router = APIRouter(
    prefix="/api/knowledge-publications",
    tags=["Knowledge Publisher"],
    dependencies=[Depends(PermissionChecker("knowledge-publisher", FeatureAccessLevel.READ_ONLY))],
)


def service_write_permission(request: Request, user: CurrentUserDep, db: Session = Depends(get_db)):
    from src.common.knowledge_service_context import request_context

    request_context(request, db, user, fresh=True, required_level=FeatureAccessLevel.READ_WRITE)


WRITE = [
    Depends(PermissionChecker("knowledge-publisher", FeatureAccessLevel.READ_WRITE)),
    Depends(service_write_permission),
]


def manager(db, user):
    return KnowledgePublicationsManager(db, user.email)


async def snapshots(request, db, user, config):
    from src.common.knowledge_service_context import request_context

    request, user = request_context(request, db, user)
    return [await load_source(request, db, user, ref) for ref in config.sources]


async def resolved_plan(request, db, user, config, data, *, row=None):
    from src.common.knowledge_service_context import request_context

    original_request, original_user = request, user
    request, user = request_context(request, db, user)
    plan = await compose_authorized_sources(
        request,
        db,
        user,
        config,
        source_snapshots=data,
        remote_exists=bool(row and row.remote_name),
    )
    from src.common.knowledge_composer import canonical_hash
    from src.common.knowledge_execution import canonical_target_identities
    from src.common.knowledge_service_context import load_policy, resolve_request_targets
    from src.common.knowledge_targets import validate_targets

    if plan["links"] and load_policy(db).mode == "publisher_service":
        from starlette.concurrency import run_in_threadpool

        targets = await run_in_threadpool(
            resolve_request_targets, original_request, db, original_user, config, plan
        )
    else:
        targets = (
            validate_targets(request, user, plan["links"], config.destination.account_id)
            if plan["links"]
            else []
        )
    plan["target_identities"] = canonical_target_identities(targets)
    plan["plan_hash"] = canonical_hash({k: v for k, v in plan.items() if k != "plan_hash"})
    from src.common.knowledge_service_context import bind_service_policy
    from src.common.knowledge_updates import bind_reviewed_update

    return bind_reviewed_update(db, row, bind_service_policy(db, plan), operation=config.operation)


def raise_publication(exc):
    raise HTTPException(exc.status, {"code": exc.code, "message": str(exc)}) from exc


def require_subject(revision, *, db=None, client=None, actor=None):
    from src.common.knowledge_execution import ExecutionRefused, _subject_context

    try:
        if actor is not None and revision.confirmed_by != actor:
            raise ExecutionRefused("actor_reconfirmation_required")
        _subject_context(revision, db, client)
    except ExecutionRefused as exc:
        raise HTTPException(
            409,
            {
                "code": "actor_reconfirmation_required",
                "message": "Confirm this revision again to verify its current directory identity",
            },
        ) from exc


async def dispatch_guard(request, db, user, service, publication_id, plan_hash, client):
    """Revalidate after the durable queue commit, holding the dispatch row lock."""
    from src.common.knowledge_service_context import request_context

    db.expire_all()
    row = service.get(publication_id, lock=True)
    revision = repo.revision(db, row)
    if row.status != "queued" or revision.status != "queued" or revision.plan_hash != plan_hash:
        raise PublicationError("publication_stale", "Publication changed before job dispatch")
    request_context(request, db, user, fresh=True, required_level=FeatureAccessLevel.READ_WRITE)
    config = PublicationConfig.model_validate(revision.config)
    data = await snapshots(request, db, user, config)
    plan = await resolved_plan(request, db, user, config, data, row=row)
    service._current_plan(row, data, resolved_plan=plan)
    require_subject(revision, db=db, client=client, actor=user.email)
    action = service.action(row, revision)
    if revision.policy_fingerprint != service.policy.fingerprint(action, row.domain):
        raise PublicationError("policy_changed", "Current approval policy requires confirmation")
    service.policy.ensure_approved(
        action,
        row.id,
        row.domain,
        {**revision.plan, "requester": revision.confirmed_by},
        revision.workflow_execution_ids,
    )
    return row, revision


def refuse_undispatched(db, service, publication_id, *, commit=True):
    """A pre-dispatch refusal clears authority, never an uncertain Jobs response."""
    row = service.get(publication_id, lock=True)
    revision = repo.revision(db, row)
    if row.status != "queued" or revision.run_id is not None:
        return
    progress = revision.checkpoint or {}
    possible_effect = bool(
        row.remote_name
        or progress.get("page")
        or progress.get("update")
        or progress.get("remote_outcome") == "unknown"
    )
    row.status = revision.status = "partial" if possible_effect else "failed"
    revision.error_code = "dispatch_reconfirmation_required"
    revision.confirmed_hash = revision.confirmed_by = revision.confirmed_at = None
    revision.policy_fingerprint = None
    revision.workflow_execution_ids = []
    repo.event(
        db,
        row,
        "dispatch_authorization_refused",
        service.actor,
        plan_hash=revision.plan_hash,
        job_started=False,
    )
    if commit:
        db.commit()
    else:
        db.flush()


@router.get("/sources")
async def sources(
    request: Request,
    user: CurrentUserDep,
    query: str = Query("", max_length=200),
    db: Session = Depends(get_db),
):
    from src.common.knowledge_service_context import request_context

    request, user = request_context(request, db, user)
    return await search_sources(request, db, user, query)


@router.get("/capabilities")
def capabilities(request: Request, user: CurrentUserDep, db: Session = Depends(get_db)):
    settings = publication_settings(db, base=get_settings())
    from src.common.knowledge_service_context import load_policy, policy_envelope
    from src.common.knowledge_updates import reviewed_updates_enabled

    service_policy = load_policy(db)
    enabled = settings.KNOWLEDGE_PUBLISHING_ENABLED and service_policy.mode == "publisher_service"
    from src.common.knowledge_templates import available_templates

    def available(ok, reason):
        return {"available": ok, "reason": None if ok else reason}

    return {
        "authorization": policy_envelope(service_policy),
        "service_remote_read": available(
            enabled and service_policy.allow_read,
            "Enable managed Page reads in the explicit publisher-service policy",
        ),
        "templates": available_templates(db),
        "destination": {
            "account_id": settings.KNOWLEDGE_ACCOUNT_ID,
            "domains": sorted(settings.KNOWLEDGE_ALLOWED_DOMAINS),
        },
        "operations": {
            "create_or_update": available(
                enabled, "Configure and validate the Knowledge destination in Settings > Jobs"
            ),
            "unpublish": available(
                False,
                "Remote lifecycle writes await the reviewed concurrency policy",
            ),
            "unlink": available(
                False, "Owned link identity and destructive confirmation require validation"
            ),
            "delete": available(
                False, "Remote deletion requires validated destructive-operation policy"
            ),
            "adopt": available(
                enabled and service_policy.allow_read and service_policy.allow_adopt,
                "Explicit publisher-service policy must enable managed reads and source adoption",
            ),
        },
        "delivery_modes": {
            "direct": available(enabled, "Knowledge destination is not enabled"),
            "indirect": available(
                enabled, "Configure the publication destination before exporting reviewed plans"
            ),
            "manual": available(
                enabled, "Configure the publication destination before creating delivery tasks"
            ),
        },
        "update_policy": {
            "enabled": reviewed_updates_enabled(db),
            "kind": "reviewed_nonatomic",
            "atomic": False,
            "requires_human_confirmation": True,
        },
        "user_remote_read": {
            **available(
                False,
                "The live Apps API rejects the Knowledge user scope; user-authorized Page reads and adoption are unavailable",
            ),
            "evidence_date": "2026-12-18",
            "documentation_url": "https://docs.databricks.com/aws/en/dev-tools/databricks-apps/auth#supported-scopes",
            "evidence": "Live Apps user_api_scopes update rejected knowledge; the official supported Apps scope list excludes it",
        },
        "workflow": {"optional": True, "configured": None},
        "discovery": available(
            False, "Account-wide discovery needs an explicitly authorized scope"
        ),
        "audience_warning": "Workspace users may have broad MANAGE/DISCOVER access. Draft state and Ontos permissions do not restrict external access.",
    }


@router.post("/preview")
async def preview(
    config: PublicationConfig,
    request: Request,
    user: CurrentUserDep,
    db: Session = Depends(get_db),
    publication_id: str | None = None,
):
    row = manager(db, user).get(publication_id) if publication_id else None
    data = await snapshots(request, db, user, config)
    return await resolved_plan(request, db, user, config, data, row=row)


@router.post("/suggest", dependencies=WRITE)
async def suggest(
    config: PublicationConfig, request: Request, user: CurrentUserDep, db: Session = Depends(get_db)
):
    data = await snapshots(request, db, user, config)
    from starlette.concurrency import run_in_threadpool

    # OBO remains request-local and never enters a durable publication record.
    token = request.headers.get("X-Forwarded-Access-Token")
    return await run_in_threadpool(suggest_configuration, config, data, get_settings(), token)


@router.post("/publications", dependencies=WRITE, status_code=201)
async def create(
    config: PublicationConfig, request: Request, user: CurrentUserDep, db: Session = Depends(get_db)
):
    data = await snapshots(request, db, user, config)
    plan = await resolved_plan(request, db, user, config, data)
    return manager(db, user).create(config, data, resolved_plan=plan)


@router.put("/publications/{publication_id}", dependencies=WRITE)
async def revise(
    publication_id: str,
    config: PublicationConfig,
    request: Request,
    user: CurrentUserDep,
    db: Session = Depends(get_db),
):
    try:
        service = manager(db, user)
        row = service.get(publication_id)
        data = await snapshots(request, db, user, config)
        plan = await resolved_plan(request, db, user, config, data, row=row)
        return service.revise(publication_id, config, data, resolved_plan=plan)
    except PublicationError as exc:
        raise_publication(exc)


@router.get("/publications")
async def publications(request: Request, user: CurrentUserDep, db: Session = Depends(get_db)):
    service = manager(db, user)
    result = []
    for row in repo.list_for_actor(db, user.email):
        config = PublicationConfig.model_validate(repo.revision(db, row).config)
        try:
            await snapshots(request, db, user, config)
        except HTTPException as exc:
            if exc.status_code in (403, 404, 422):
                continue
            raise
        result.append(service.read(row))
    return result


@router.get("/publications/{publication_id}")
async def publication(
    publication_id: str, request: Request, user: CurrentUserDep, db: Session = Depends(get_db)
):
    try:
        service = manager(db, user)
        row = service.get(publication_id)
        config = PublicationConfig.model_validate(repo.revision(db, row).config)
        await snapshots(request, db, user, config)
        return service.read(row)
    except PublicationError as exc:
        raise_publication(exc)


@router.post("/publications/{publication_id}/confirm", dependencies=WRITE)
async def confirm(
    publication_id: str,
    payload: PublicationConfirm,
    request: Request,
    user: CurrentUserDep,
    settings_manager: SettingsManagerDep,
    db: Session = Depends(get_db),
):
    try:
        service = manager(db, user)
        row = service.get(publication_id)
        config = PublicationConfig.model_validate(repo.revision(db, row).config)
        data = await snapshots(request, db, user, config)
        plan = await resolved_plan(request, db, user, config, data, row=row)
        from src.common.knowledge_actor import ActorIdentityError
        from src.common.knowledge_service_context import bind_receipt, load_policy
        from src.common.knowledge_service_subjects import capture_service_subject
        from src.common.knowledge_subjects import capture_authenticated_subject
        from src.common.workspace_client import get_obo_workspace_client

        service_mode = load_policy(db).mode == "publisher_service"
        if service_mode:
            from src.common.knowledge_service_context import request_context

            request_context(
                request, db, user, fresh=True, required_level=FeatureAccessLevel.READ_WRITE
            )

        def capture(revision):
            try:
                if service_mode:
                    if not request.headers.get("x-forwarded-access-token"):
                        raise PublicationError(
                            "authenticated_user_token_required",
                            "Sign in with a verified user session before confirming",
                            403,
                        )
                    return capture_service_subject(
                        get_obo_workspace_client(request),
                        user,
                        revision.plan_hash,
                        revision_id=revision.id,
                        revision=revision.revision,
                        policy_fingerprint=revision.policy_fingerprint,
                    )
                return capture_authenticated_subject(
                    settings_manager._client,
                    user,
                    revision.plan_hash,
                    revision_id=revision.id,
                    revision=revision.revision,
                    policy_fingerprint=revision.policy_fingerprint,
                )
            except ActorIdentityError as exc:
                if isinstance(exc.__cause__, PermissionDenied):
                    raise PublicationError(
                        "actor_directory_access_unavailable",
                        "The app identity cannot read the SCIM directory subject required to "
                        "confirm this publication. Ask an administrator to review the app "
                        "identity's directory access.",
                        409,
                    ) from exc
                raise PublicationError(
                    "actor_identity_unavailable",
                    "Current directory identity could not be verified; refresh sign-in and confirm again",
                ) from exc

        return service.confirm(
            publication_id,
            payload,
            data,
            resolved_plan=plan,
            actor_subject_factory=capture,
            service_receipt_factory=(
                lambda revision, subject: bind_receipt(
                    db,
                    settings_manager._client,
                    subject,
                    expected_policy_hash=revision.plan["authorization"]["policy_hash"],
                )
            )
            if service_mode
            else None,
        )
    except PublicationError as exc:
        raise_publication(exc)


@router.post("/publications/{publication_id}/queue", dependencies=WRITE)
async def queue(
    publication_id: str,
    payload: PublicationQueue,
    request: Request,
    user: CurrentUserDep,
    settings_manager: SettingsManagerDep,
    db: Session = Depends(get_db),
):
    try:
        service = manager(db, user)
        row = service.get(publication_id)
        config = PublicationConfig.model_validate(repo.revision(db, row).config)
        caps = capabilities(request, user, db)
        operation = config.operation
        if operation == "adopt":
            raise HTTPException(
                409, "Apply the explicitly reviewed adoption through its source-update action"
            )
        if not caps["operations"][operation]["available"] or any(
            not caps["delivery_modes"][mode]["available"] for mode in config.delivery_modes
        ):
            raise HTTPException(409, "Selected publication capability is unavailable")
        jobs = getattr(request.app.state, "jobs_manager", None)
        if jobs is None:
            raise HTTPException(503, "Background Jobs service unavailable")
        settings = publication_settings(db, base=get_settings())
        if (
            config.destination.account_id != settings.KNOWLEDGE_ACCOUNT_ID
            or config.destination.domain not in settings.KNOWLEDGE_ALLOWED_DOMAINS
        ):
            raise HTTPException(403, "Destination is outside the configured publication scope")
        if (
            row.remote_name
            and operation == "create_or_update"
            and not (repo.revision(db, row).checkpoint or {}).get("page")
            and not settings.KNOWLEDGE_ALLOW_NONATOMIC_UPDATES
        ):
            raise HTTPException(
                409, "Remote updates require an explicitly configured concurrency policy"
            )
        data = await snapshots(request, db, user, config)
        plan = await resolved_plan(request, db, user, config, data, row=row)
        require_subject(
            repo.revision(db, row), db=db, client=settings_manager._client, actor=user.email
        )
        service.queue(publication_id, payload.plan_hash, data, resolved_plan=plan)
        # Commit the durable intent before dispatch. A failed on-demand request
        # leaves the same revision queued for an explicit retry.
        db.commit()
        from src.repositories.workflow_installations_repository import workflow_installation_repo

        installation = workflow_installation_repo.get_by_workflow_id(
            db=db, workflow_id="knowledge_page_sync"
        )
        if installation is None:
            raise HTTPException(
                409, "Install Knowledge Page Sync in Settings > Jobs; the request remains queued"
            )
        revision = repo.revision(db, service.get(publication_id))
        if revision.run_id is None:
            from src.common.knowledge_policy import PublicationPolicyError
            from src.common.knowledge_service_authority import PublisherAuthorityError
            from src.common.knowledge_service_context import PublisherServiceError

            try:
                row, revision = await dispatch_guard(
                    request,
                    db,
                    user,
                    service,
                    publication_id,
                    payload.plan_hash,
                    settings_manager._client,
                )
            except (
                PublicationError,
                HTTPException,
                PublisherServiceError,
                PublisherAuthorityError,
                PublicationPolicyError,
            ):
                refuse_undispatched(db, service, publication_id)
                raise
        if revision.run_id is None:
            run_id = jobs.run_job(
                int(installation.job_id),
                workflow_id="knowledge_page_sync",
                job_parameters={"publication_id": publication_id},
            )
            revision.run_id = str(run_id)
            db.commit()
        return service.read(service.get(publication_id))
    except PublicationError as exc:
        raise_publication(exc)


@router.post("/publications/{publication_id}/retry", dependencies=WRITE)
async def retry_dispatch(
    publication_id: str,
    payload: PublicationQueue,
    request: Request,
    user: CurrentUserDep,
    settings_manager: SettingsManagerDep,
    db: Session = Depends(get_db),
):
    """Recover a queued intent whose persisted job failed before claiming it.

    The run identity is server-owned. Keep the publication row locked through
    status verification and normal queue validation; never clear a live,
    successful, unverified, or differently installed job's dispatch identity.
    Refused validation rolls back the failure event and both state changes.
    """
    from src.repositories.workflow_installations_repository import workflow_installation_repo

    retry_savepoint = None
    try:
        service = manager(db, user)
        row = service.get(publication_id, lock=True)
        revision = repo.revision(db, row)
        config = PublicationConfig.model_validate(revision.config)
        await snapshots(request, db, user, config)
        if row.status != "queued" or not revision.run_id:
            raise HTTPException(
                409, "Only queued publications with a stored run can retry dispatch"
            )
        if payload.plan_hash != revision.plan_hash or revision.confirmed_hash != payload.plan_hash:
            raise HTTPException(409, "Review and confirm the current plan before retrying")
        installation = workflow_installation_repo.get_by_workflow_id(
            db=db, workflow_id="knowledge_page_sync"
        )
        if installation is None:
            raise HTTPException(409, "Install Knowledge Page Sync before retrying")
        jobs = getattr(request.app.state, "jobs_manager", None)
        if jobs is None:
            raise HTTPException(503, "Background Jobs service unavailable")
        old_run_id = revision.run_id
        expected_revision = (row.current_revision, revision.id)
        try:
            run_id = int(old_run_id)
            status = jobs.get_job_status(run_id)
        except Exception:
            logger.warning(
                "Could not verify publication dispatch %s", publication_id, exc_info=True
            )
            raise HTTPException(
                409, "The stored job run could not be verified; retry after checking its status"
            ) from None
        if (
            not isinstance(status, dict)
            or str(status.get("run_id")) != str(run_id)
            or str(status.get("job_id")) != str(installation.job_id)
            or status.get("life_cycle_state") not in ("TERMINATED", "INTERNAL_ERROR")
            or status.get("result_state") not in ("FAILED", "TIMEDOUT", "CANCELED")
        ):
            raise HTTPException(
                409,
                "The stored run must be a verified terminal failure of the installed Knowledge job",
            )
        db.refresh(row)
        db.refresh(revision)
        if (
            (row.current_revision, revision.id) != expected_revision
            or row.status != "queued"
            or revision.status != "queued"
            or revision.run_id != old_run_id
        ):
            raise HTTPException(409, "Publication changed while checking its failed run")
        retry_savepoint = db.begin_nested()
        repo.event(
            db,
            row,
            "dispatch_failed_before_claim",
            user.email,
            run_id=old_run_id,
            job_id=str(installation.job_id),
            life_cycle_state=status["life_cycle_state"],
            result_state=status["result_state"],
            plan_hash=revision.plan_hash,
        )
        row.status = revision.status = "failed"
        revision.error_code = "dispatch_failed_before_claim"
        from src.common.knowledge_execution import ExecutionRefused, _subject_context
        from src.common.knowledge_service_context import PublisherServiceError

        try:
            _subject_context(revision, db, settings_manager._client)
        except (ExecutionRefused, PublisherServiceError):
            # Legacy work cannot redispatch under an email lookup. Only a
            # verified pre-claim terminal failure can release it for explicit
            # human confirmation and a new server-captured subject.
            if revision.attempt or set(revision.checkpoint or {}) - {
                "actor_subject",
                "update_review",
                "publisher_service",
            }:
                raise HTTPException(
                    409, "Execution progress requires operator review before recovery"
                ) from None
            progress = dict(revision.checkpoint or {})
            progress.pop("actor_subject", None)
            progress.pop("update_review", None)
            progress.pop("publisher_service", None)
            revision.checkpoint = progress
            revision.run_id = None
            revision.confirmed_hash = None
            revision.confirmed_by = None
            revision.confirmed_at = None
            revision.policy_fingerprint = None
            revision.workflow_execution_ids = []
            revision.error_code = "actor_reconfirmation_required"
            repo.event(
                db,
                row,
                "actor_reconfirmation_required",
                user.email,
                previous_run_id=old_run_id,
                plan_hash=revision.plan_hash,
            )
            db.commit()
            return service.read(row)
        # The normal path rechecks sources, plan hash, confirmation, current
        # workflow approvals, capabilities and destination before its commit.
        # Its manager clears the old run only after all those checks pass.
        return await queue(publication_id, payload, request, user, settings_manager, db)
    except PublicationError as exc:
        if retry_savepoint is not None and retry_savepoint.is_active:
            retry_savepoint.rollback()
        raise_publication(exc)
    except Exception:
        if retry_savepoint is not None and retry_savepoint.is_active:
            retry_savepoint.rollback()
        raise


def remote_client(request):
    raise HTTPException(
        409,
        "User-authorized Knowledge reads are unavailable in Databricks Apps; service-principal fallback is forbidden",
    )


class BatchQueueItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    publication_id: str
    plan_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class BatchQueue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[BatchQueueItem] = Field(min_length=1, max_length=100)


@router.post("/batch/queue", dependencies=WRITE)
async def queue_batch(
    payload: BatchQueue,
    request: Request,
    user: CurrentUserDep,
    settings_manager: SettingsManagerDep,
    db: Session = Depends(get_db),
):
    """Validate each confirmed revision; dispatch one explicit list of durable IDs."""
    import json

    from src.repositories.workflow_installations_repository import workflow_installation_repo

    if len({item.publication_id for item in payload.items}) != len(payload.items):
        raise HTTPException(422, "Select each publication once")
    jobs = getattr(request.app.state, "jobs_manager", None)
    installation = workflow_installation_repo.get_by_workflow_id(
        db=db, workflow_id="knowledge_page_sync"
    )
    if jobs is None or installation is None:
        raise HTTPException(
            409, "Install Knowledge Page Sync in Settings > Jobs before queuing a batch"
        )
    settings = publication_settings(db, base=get_settings())
    caps = capabilities(request, user, db)
    service = manager(db, user)
    results, dispatch_ids = [], []
    for item in payload.items:
        try:
            with db.begin_nested():
                row = service.get(item.publication_id, lock=True)
                config = PublicationConfig.model_validate(repo.revision(db, row).config)
                if config.operation == "adopt":
                    raise PublicationError(
                        "adoption_action_required",
                        "Use the reviewed source-update action for adoption",
                    )
                if not caps["operations"][config.operation]["available"] or any(
                    not caps["delivery_modes"][mode]["available"] for mode in config.delivery_modes
                ):
                    raise PublicationError(
                        "capability_unavailable", "Selected publication capability is unavailable"
                    )
                if (
                    config.destination.account_id != settings.KNOWLEDGE_ACCOUNT_ID
                    or config.destination.domain not in settings.KNOWLEDGE_ALLOWED_DOMAINS
                ):
                    raise PublicationError(
                        "destination_denied", "Destination is outside the configured scope", 403
                    )
                if (
                    row.remote_name
                    and not (repo.revision(db, row).checkpoint or {}).get("page")
                    and not settings.KNOWLEDGE_ALLOW_NONATOMIC_UPDATES
                ):
                    raise PublicationError(
                        "concurrency_policy_required",
                        "Updates require a configured concurrency policy",
                    )
                data = await snapshots(request, db, user, config)
                plan = await resolved_plan(request, db, user, config, data, row=row)
                require_subject(
                    repo.revision(db, row), db=db, client=settings_manager._client, actor=user.email
                )
                record = service.queue(row.id, item.plan_hash, data, resolved_plan=plan)
                if repo.revision(db, row).run_id is None:
                    dispatch_ids.append(row.id)
                results.append({"publication_id": row.id, "record": record})
        except (PublicationError, HTTPException):
            # No raw policy/entity errors or private source metadata in batch diagnostics.
            results.append(
                {
                    "publication_id": item.publication_id,
                    "error": "Review this publication, permissions, and current policy before retrying",
                }
            )
    db.commit()
    run_id = None
    verified_ids = []
    if dispatch_ids:
        from src.common.knowledge_policy import PublicationPolicyError
        from src.common.knowledge_service_authority import PublisherAuthorityError
        from src.common.knowledge_service_context import PublisherServiceError

        for publication_id in dispatch_ids:
            revision = repo.revision(db, service.get(publication_id))
            try:
                _, current_revision = await dispatch_guard(
                    request,
                    db,
                    user,
                    service,
                    publication_id,
                    revision.plan_hash,
                    settings_manager._client,
                )
                if current_revision.run_id is None:
                    verified_ids.append(publication_id)
            except (
                PublicationError,
                HTTPException,
                PublisherServiceError,
                PublisherAuthorityError,
                PublicationPolicyError,
            ):
                refuse_undispatched(db, service, publication_id, commit=False)
                for item in results:
                    if item["publication_id"] == publication_id:
                        item.pop("record", None)
                        item["error"] = (
                            "Current publication authority changed; review and confirm again"
                        )
        dispatch_ids = verified_ids
    if dispatch_ids:
        try:
            run_id = str(
                jobs.run_job(
                    int(installation.job_id),
                    workflow_id="knowledge_page_sync",
                    job_parameters={"publication_ids": json.dumps(dispatch_ids)},
                )
            )
        except Exception:
            # A Jobs transport failure may have accepted this durable ID batch.
            # Preserve queued intent; never label it as known not dispatched.
            db.commit()
            raise
        for publication_id in dispatch_ids:
            row = service.get(publication_id, lock=True)
            repo.revision(db, row).run_id = run_id
            for item in results:
                if item["publication_id"] == publication_id and "record" in item:
                    item["record"] = service.read(row)
        db.commit()
    elif verified_ids == []:
        db.commit()
    return {"items": results, "run_id": run_id}


@router.post("/publications/{publication_id}/reconcile")
async def reconcile(
    publication_id: str,
    request: Request,
    user: CurrentUserDep,
    settings_manager: SettingsManagerDep,
    db: Session = Depends(get_db),
):
    try:
        service = manager(db, user)
        row = service.get(publication_id)
        config = PublicationConfig.model_validate(repo.revision(db, row).config)
        await snapshots(request, db, user, config)
        from starlette.concurrency import run_in_threadpool

        from src.common.knowledge_service_context import read_managed_page

        remote = (
            await run_in_threadpool(
                read_managed_page, request, db, user, row, settings_manager._client
            )
            if row.remote_name
            else None
        )
        return service.reconcile(publication_id, remote)
    except PublicationError as exc:
        raise_publication(exc)


@router.post("/publications/{publication_id}/resolve", dependencies=WRITE)
async def resolve(
    publication_id: str,
    payload: PublicationResolution,
    request: Request,
    user: CurrentUserDep,
    settings_manager: SettingsManagerDep,
    db: Session = Depends(get_db),
):
    try:
        service = manager(db, user)
        row = service.get(publication_id)
        if not row.remote_name:
            raise HTTPException(409, "Publication has no remote Page")
        config = PublicationConfig.model_validate(repo.revision(db, row).config)
        data = await snapshots(request, db, user, config)
        from starlette.concurrency import run_in_threadpool

        from src.common.knowledge_service_context import read_managed_page, request_context

        if payload.action == "adopt":
            from src.common.asset_access import user_has_feature
            from src.common.knowledge_adoption import FEATURES

            clean_request, clean_user = request_context(request, db, user, fresh=True)
            if payload.target_source is None or not user_has_feature(
                clean_request,
                clean_user,
                FEATURES[payload.target_source.entity_type],
                FeatureAccessLevel.READ_WRITE,
            ):
                raise HTTPException(403, {"code": "adoption_source_write_required"})
        remote = await run_in_threadpool(
            read_managed_page,
            request,
            db,
            user,
            row,
            settings_manager._client,
            adoption=payload.action == "adopt",
        )
        from copy import deepcopy

        from src.common.knowledge_updates import owned_baseline

        if payload.field in owned_baseline(db, row) and payload.field in remote:
            row.baseline = {**row.baseline, payload.field: deepcopy(remote[payload.field])}
            repo.event(
                db,
                row,
                "owned_baseline_reviewed",
                user.email,
                field=payload.field,
                remote_name=row.remote_name,
                remote_written=False,
            )
        service.resolve(
            publication_id,
            payload.field,
            payload.action,
            remote,
            data,
            target_source=payload.target_source,
            target_field=payload.target_field,
        )
        revision = repo.revision(db, row)
        revised_config = PublicationConfig.model_validate(revision.config)
        revised_plan = await resolved_plan(request, db, user, revised_config, data, row=row)
        revision.plan = revised_plan
        revision.plan_hash = revised_plan["plan_hash"]
        db.flush()
        return service.read(row)

    except PublicationError as exc:
        raise_publication(exc)


def register_routes(app):
    from fastapi.responses import JSONResponse

    from src.common.knowledge_execution import ExecutionRefused
    from src.common.knowledge_policy import PublicationPolicyError
    from src.common.knowledge_service_authority import PublisherAuthorityError
    from src.common.knowledge_service_context import PublisherServiceError
    from src.common.knowledge_settings import PublicationSettingsError

    def publication_error(_request, exc):
        return JSONResponse(
            status_code=exc.status, content={"detail": {"code": exc.code, "message": str(exc)}}
        )

    def execution_error(_request, exc):
        return JSONResponse(
            status_code=404 if exc.code == "publication_not_found" else 409,
            content={
                "detail": {
                    "code": exc.code,
                    "message": "Publication evidence is unavailable or stale; review before retrying",
                }
            },
        )

    def policy_error(_request, _exc):
        return JSONResponse(
            status_code=409,
            content={
                "detail": {
                    "code": "publication_policy_required",
                    "message": "Complete the current publication workflow before continuing",
                }
            },
        )

    def settings_error(_request, _exc):
        return JSONResponse(
            status_code=503,
            content={
                "detail": {
                    "code": "publication_settings_unavailable",
                    "message": "Publication configuration is unavailable",
                }
            },
        )

    app.add_exception_handler(PublicationError, publication_error)
    app.add_exception_handler(ExecutionRefused, execution_error)
    app.add_exception_handler(PublicationPolicyError, policy_error)
    from src.common.knowledge_templates import PublicationTemplateError

    app.add_exception_handler(PublicationTemplateError, settings_error)
    app.add_exception_handler(PublicationSettingsError, settings_error)

    def service_error(_request, exc):
        return JSONResponse(
            status_code=403,
            content={
                "detail": {
                    "code": exc.code,
                    "message": "Current publisher-service policy or identity does not authorize this operation",
                }
            },
        )

    app.add_exception_handler(PublisherServiceError, service_error)
    app.add_exception_handler(PublisherAuthorityError, service_error)
    app.include_router(router)


class ManualAcknowledgment(PublicationQueue):
    notification_id: str


@router.get("/publications/{publication_id}/manifest")
def manifest(
    publication_id: str,
    request: Request,
    user: CurrentUserDep,
    workspace_client: WorkspaceClientDep,
    plan_hash: str = Query(..., pattern=r"^[0-9a-f]{64}$"),
    db: Session = Depends(get_db),
):
    from src.common.knowledge_execution import export_manifest

    service = manager(db, user)
    row = service.get(publication_id)
    config = PublicationConfig.model_validate(repo.revision(db, row).config)
    import asyncio

    asyncio.run(snapshots(request, db, user, config))
    return export_manifest(
        db,
        publication_id,
        workspace_client,
        actor=user.email,
        plan_hash=plan_hash,
    )


@router.post("/publications/{publication_id}/acknowledge", dependencies=WRITE)
def acknowledge(
    publication_id: str,
    payload: ManualAcknowledgment,
    request: Request,
    user: CurrentUserDep,
    workspace_client: WorkspaceClientDep,
    db: Session = Depends(get_db),
):
    from src.common.knowledge_execution import acknowledge_manual

    service = manager(db, user)
    row = service.get(publication_id)
    config = PublicationConfig.model_validate(repo.revision(db, row).config)
    import asyncio

    asyncio.run(snapshots(request, db, user, config))
    return acknowledge_manual(
        db,
        publication_id,
        workspace_client,
        actor=user.email,
        plan_hash=payload.plan_hash,
        notification_id=payload.notification_id,
    )


@router.post("/publications/{publication_id}/apply-adoption", dependencies=WRITE)
async def apply_adoption(
    publication_id: str,
    payload: PublicationQueue,
    request: Request,
    background_tasks: BackgroundTasks,
    user: CurrentUserDep,
    settings_manager: SettingsManagerDep,
    db: Session = Depends(get_db),
):
    """Apply the reviewed inbound value through the named entity's ordinary write path."""
    from src.common.knowledge_adoption import adopt_source_field

    try:
        service = manager(db, user)
        row = service.get(publication_id, lock=True)
        revision = repo.revision(db, row)
        config = PublicationConfig.model_validate(revision.config)
        mapping = config.adoption_target
        if config.operation != "adopt" or mapping is None or not row.remote_name:
            raise HTTPException(409, "This revision has no explicit inbound adoption target")
        data = await snapshots(request, db, user, config)
        if row.status == "succeeded" and revision.confirmed_hash == payload.plan_hash:
            return service.read(row)
        settings = publication_settings(db, base=get_settings())
        if (
            not settings.KNOWLEDGE_PUBLISHING_ENABLED
            or row.account_id != settings.KNOWLEDGE_ACCOUNT_ID
            or row.domain not in settings.KNOWLEDGE_ALLOWED_DOMAINS
        ):
            raise HTTPException(403, "Destination is outside the configured publication scope")
        plan = await resolved_plan(request, db, user, config, data, row=row)
        from starlette.concurrency import run_in_threadpool

        from src.common.knowledge_service_context import read_managed_page, request_context

        remote = await run_in_threadpool(
            read_managed_page, request, db, user, row, settings_manager._client, adoption=True
        )
        expected = revision.plan["page"][mapping.remote_field]
        if remote.get(mapping.remote_field) != expected:
            raise HTTPException(409, "Remote value changed; review a new adoption plan")
        require_subject(revision, db=db, client=settings_manager._client, actor=user.email)
        service.queue(publication_id, payload.plan_hash, data, resolved_plan=plan)
        clean_request, clean_user = request_context(
            request, db, user, fresh=True, required_level=FeatureAccessLevel.READ_WRITE
        )
        await adopt_source_field(
            clean_request,
            db,
            clean_user,
            mapping.source,
            mapping.field,
            expected,
            background_tasks=background_tasks,
        )
        row.status = revision.status = "succeeded"
        repo.event(
            db,
            row,
            "source_field_adopted",
            user.email,
            source=mapping.source.model_dump(),
            field=mapping.field,
            remote_field=mapping.remote_field,
            remote_written=False,
        )
        db.flush()
        return service.read(row)
    except PublicationError as exc:
        raise_publication(exc)
