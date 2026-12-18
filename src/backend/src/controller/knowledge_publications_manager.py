"""Publication intent lifecycle, independent of HTTP and external write execution."""

from datetime import datetime, timezone

from src.common.knowledge_composer import three_way_diff
from src.common.knowledge_templates import compose_configuration
from src.common.knowledge_updates import (
    bind_reviewed_update,
    reviewed_updates_enabled,
    update_review_evidence,
)
from src.db_models.knowledge_publications import (
    KnowledgePublicationDb,
    KnowledgePublicationRevisionDb,
)
from src.models.knowledge_publications import PublicationConfig
from src.repositories.knowledge_publications_repository import knowledge_publications_repo as repo


class PublicationError(ValueError):
    def __init__(self, code: str, message: str, status: int = 409):
        self.code, self.status = code, status
        super().__init__(message)


def declared_configuration(config):
    payload = config.model_dump(mode="json")
    if "body_sections" not in config.model_fields_set:
        payload.pop("body_sections", None)
    return payload


class KnowledgePublicationsManager:
    def __init__(self, db, actor: str, *, policy=None):
        if not actor:
            raise PublicationError("authentication_required", "Authentication required", 401)
        self.db, self.actor = db, actor
        if policy is None:
            from src.common.knowledge_policy import PublicationPolicy

            policy = PublicationPolicy(db)
        self.policy = policy

    def get(self, publication_id: str, *, lock: bool = False):
        row = repo.get(self.db, publication_id, lock=lock)
        if row is None or row.created_by != self.actor:
            raise PublicationError("publication_not_found", "Publication not found", 404)
        return row

    def read(self, row):
        revision = repo.revision(self.db, row)
        return {
            "id": row.id,
            "revision": row.current_revision,
            "status": row.status,
            "config": revision.config,
            "plan": revision.plan,
            "remote_name": row.remote_name,
            "error_code": revision.error_code,
            "checkpoint": revision.checkpoint,
            "run_id": revision.run_id,
            "workflow_execution_ids": revision.workflow_execution_ids,
        }

    def create(self, config: PublicationConfig, sources, *, resolved_plan=None):
        plan = (
            resolved_plan
            if resolved_plan is not None
            else compose_configuration(self.db, config, sources)
        )
        row = KnowledgePublicationDb(
            account_id=config.destination.account_id,
            domain=config.destination.domain,
            created_by=self.actor,
        )
        self.db.add(row)
        self.db.flush()
        self.db.add(
            KnowledgePublicationRevisionDb(
                publication_id=row.id,
                revision=1,
                config=declared_configuration(config),
                plan=plan,
                plan_hash=plan["plan_hash"],
            )
        )
        repo.event(self.db, row, "draft_created", self.actor, plan_hash=plan["plan_hash"])
        self.db.flush()
        return self.read(row)

    def revise(self, publication_id, config, sources, *, resolved_plan=None):
        row = self.get(publication_id, lock=True)
        if row.status in ("queued", "running"):
            raise PublicationError("publication_busy", "Wait for the current execution to finish")
        if config.destination.account_id != row.account_id:
            raise PublicationError(
                "account_move_denied", "Create a separate publication for another account", 422
            )
        plan = (
            resolved_plan
            if resolved_plan is not None
            else compose_configuration(
                self.db, config, sources, remote_exists=bool(row.remote_name)
            )
        )
        plan = bind_reviewed_update(self.db, row, plan, operation=config.operation)
        row.current_revision += 1
        row.domain = config.destination.domain
        row.status = "draft"
        self.db.add(
            KnowledgePublicationRevisionDb(
                publication_id=row.id,
                revision=row.current_revision,
                config=declared_configuration(config),
                plan=plan,
                plan_hash=plan["plan_hash"],
            )
        )
        repo.event(self.db, row, "revision_created", self.actor, plan_hash=plan["plan_hash"])
        self.db.flush()
        return self.read(row)

    def _current_plan(self, row, sources, *, resolved_plan=None):
        revision = repo.revision(self.db, row)
        plan = (
            resolved_plan
            if resolved_plan is not None
            else compose_configuration(
                self.db,
                PublicationConfig.model_validate(revision.config),
                sources,
                remote_exists=bool(row.remote_name),
            )
        )
        plan = bind_reviewed_update(
            self.db, row, plan, operation=revision.config.get("operation", "create_or_update")
        )
        if plan["plan_hash"] != revision.plan_hash:
            raise PublicationError(
                "publication_stale", "Sources changed; preview and confirm a new revision"
            )
        if any(issue["blocking"] for issue in plan["issues"]):
            raise PublicationError(
                "publication_invalid", "Resolve blocking publication issues", 422
            )
        return revision

    def confirm(
        self,
        publication_id: str,
        payload,
        sources,
        *,
        resolved_plan=None,
        actor_subject_factory=None,
        service_receipt_factory=None,
    ):
        row = self.get(publication_id, lock=True)
        if row.status not in ("draft", "confirmed", "awaiting_approval", "failed", "partial"):
            raise PublicationError(
                "publication_state", "This publication cannot accept confirmation now"
            )
        revision = self._current_plan(row, sources, resolved_plan=resolved_plan)
        if payload.plan_hash != revision.plan_hash:
            raise PublicationError("publication_stale", "Preview changed; review the current plan")
        if not payload.acknowledge_audience or not payload.reviewed_llm:
            raise PublicationError(
                "confirmation_required", "Review content and acknowledge its audience", 422
            )
        if revision.plan.get("remote_update"):
            if not reviewed_updates_enabled(self.db):
                raise PublicationError(
                    "nonatomic_update_disabled",
                    "Enable the reviewed non-atomic update policy in Settings before confirming",
                    409,
                )
            if not payload.acknowledge_nonatomic_update:
                raise PublicationError(
                    "nonatomic_acknowledgment_required",
                    "Review the exact old/new values and acknowledge the non-atomic overwrite risk",
                    422,
                )
            revision.checkpoint = {
                **(revision.checkpoint or {}),
                "update_review": update_review_evidence(self.actor, revision.plan),
            }
        action = self.action(row, revision)
        revision.policy_fingerprint = self.policy.fingerprint(action, row.domain)
        progress = dict(revision.checkpoint or {})
        progress.pop("actor_subject", None)
        progress.pop("publisher_service", None)
        if actor_subject_factory is not None:
            progress["actor_subject"] = actor_subject_factory(revision)
        if service_receipt_factory is not None:
            progress["publisher_service"] = service_receipt_factory(
                revision, progress["actor_subject"]
            )
        revision.checkpoint = progress
        if not revision.workflow_execution_ids:
            revision.workflow_execution_ids = self.policy.request(
                action,
                row.id,
                row.domain,
                {**revision.plan, "requester": self.actor},
                self.actor,
            )
        revision.confirmed_hash = revision.plan_hash
        revision.confirmed_by = self.actor
        revision.confirmed_at = datetime.now(timezone.utc)  # noqa: UP017 - serverless uses Python 3.10
        revision.error_code = None
        row.status = revision.status = (
            "awaiting_approval" if revision.workflow_execution_ids else "confirmed"
        )
        repo.event(
            self.db,
            row,
            "confirmed",
            self.actor,
            plan_hash=revision.plan_hash,
            workflows=revision.workflow_execution_ids,
            authorization_mode=(progress.get("publisher_service") or {}).get("mode"),
            requester_subject_id=(progress.get("actor_subject") or {}).get("id"),
            executing_principal_id=(
                (progress.get("publisher_service") or {}).get("writer") or {}
            ).get("principal_id"),
        )
        self.db.flush()
        return self.read(row)

    @staticmethod
    def action(row, revision):
        if revision.plan.get("remote_update"):
            return "update"
        operation = revision.config.get("operation", "create_or_update")
        return (
            "adopt"
            if operation == "adopt"
            else "create"
            if (revision.checkpoint or {}).get("page")
            else "update"
            if row.remote_name
            else "create"
        )

    def queue(self, publication_id: str, plan_hash: str, sources, *, resolved_plan=None):
        row = self.get(publication_id, lock=True)
        revision = self._current_plan(row, sources, resolved_plan=resolved_plan)
        if revision.plan.get("remote_update"):
            if not reviewed_updates_enabled(self.db):
                raise PublicationError(
                    "nonatomic_update_disabled",
                    "Reviewed non-atomic updates are currently disabled",
                )
            if revision.confirmed_by != self.actor or (revision.checkpoint or {}).get(
                "update_review"
            ) != update_review_evidence(self.actor, revision.plan):
                raise PublicationError(
                    "update_review_required", "Confirm the exact reviewed update before queuing"
                )
        if (
            row.status in ("queued", "running", "succeeded")
            and revision.confirmed_hash == plan_hash
        ):
            return self.read(row)
        if row.status not in ("confirmed", "awaiting_approval", "failed", "partial"):
            raise PublicationError("confirmation_required", "Confirm this revision before queuing")
        if plan_hash != revision.plan_hash or revision.confirmed_hash != plan_hash:
            raise PublicationError("confirmation_required", "Confirm the current plan")
        action = self.action(row, revision)
        if revision.policy_fingerprint != self.policy.fingerprint(action, row.domain):
            raise PublicationError("policy_changed", "Publication policy changed; confirm again")
        self.policy.ensure_approved(
            action,
            row.id,
            row.domain,
            {**revision.plan, "requester": revision.confirmed_by},
            revision.workflow_execution_ids,
        )
        if row.status in ("failed", "partial"):
            revision.run_id = None
        row.status = revision.status = "queued"
        revision.error_code = None
        repo.event(self.db, row, "queued", self.actor, plan_hash=revision.plan_hash)
        self.db.flush()
        return self.read(row)

    def reconcile(self, publication_id: str, remote: dict | None):
        row = self.get(publication_id)
        revision = repo.revision(self.db, row)
        return three_way_diff(row.baseline or {}, revision.plan["page"], remote)

    def resolve(
        self,
        publication_id: str,
        field: str,
        action: str,
        remote: dict,
        sources,
        *,
        target_source=None,
        target_field=None,
    ):
        row = self.get(publication_id, lock=True)
        if row.status in ("queued", "running"):
            raise PublicationError("publication_busy", "Wait for the current execution to finish")
        previous = repo.revision(self.db, row)
        config = PublicationConfig.model_validate(previous.config)
        if field not in remote:
            raise PublicationError("remote_field_missing", "The remote field no longer exists")
        from src.models.knowledge_publications import FieldRule

        if action == "keep_external":
            config.fields[field] = FieldRule(value=remote[field])
        elif action == "adopt":
            from src.common.knowledge_adoption import AdoptionTarget
            from src.models.knowledge_publications import AdoptionMapping

            if target_source is None or target_field is None:
                raise PublicationError(
                    "adoption_target_required", "Choose an explicit source field for adoption", 422
                )
            target = AdoptionTarget(source=target_source, field=target_field)
            if target.source not in config.sources:
                raise PublicationError(
                    "adoption_target_invalid", "Select a contributing source", 422
                )
            payload = declared_configuration(config)
            payload["operation"] = "adopt"
            payload["adoption_target"] = AdoptionMapping(
                source=target.source, field=target.field, remote_field=field
            ).model_dump(mode="json")
            payload["fields"][field] = FieldRule(value=remote[field]).model_dump(mode="json")
            config = PublicationConfig.model_validate(payload)
        elif action != "restore":
            raise PublicationError("resolution_invalid", "Choose a supported resolution", 422)
        row.current_revision += 1
        plan = compose_configuration(self.db, config, sources, remote_exists=bool(row.remote_name))
        self.db.add(
            KnowledgePublicationRevisionDb(
                publication_id=row.id,
                revision=row.current_revision,
                config=declared_configuration(config),
                plan=plan,
                plan_hash=plan["plan_hash"],
            )
        )
        row.status = "draft"
        repo.event(self.db, row, "resolution_proposed", self.actor, field=field, resolution=action)
        self.db.flush()
        return self.read(row)


def execute_queued(db, publication_id, client):
    from src.common.knowledge_execution import execute_queued as execute

    return execute(db, publication_id, client)
