"""Optional, fail-closed workflow evidence for immutable publication plans.

The caller supplies a server-owned plan containing ``requester`` and persists the
fingerprint and returned execution IDs with that revision. This module never
confirms a plan, authorizes source access, or writes a Knowledge Page.
"""
import copy
import hashlib
import json
from typing import Any

from sqlalchemy.orm import Session

from src.common.workflow_executor import WorkflowExecutor
from src.common.workflow_scope import workflow_in_scope
from src.controller.workflows_manager import WorkflowsManager
from src.db_models.data_domains import DataDomain
from src.models.process_workflows import EntityType, TriggerContext, TriggerType
from src.repositories.process_workflows_repository import (
    process_workflow_repo, workflow_execution_repo,
)


class PublicationPolicyError(ValueError):
    """Policy is unavailable, stale, or not satisfied; publication must stop."""


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False,
    ).encode()).hexdigest()


class PublicationPolicy:
    def __init__(self, db: Session):
        self.db = db
        self.manager = WorkflowsManager(db)
        self.executor = WorkflowExecutor(db)

    @staticmethod
    def _trigger(action: str) -> TriggerType:
        if action not in {"create", "update", "adopt"}:
            raise PublicationPolicyError("Unsupported publication policy action")
        return TriggerType.BEFORE_CREATE if action == "create" else TriggerType.BEFORE_UPDATE

    def _domains(self, domain: str) -> set[str]:
        """Resolve remote Domain identity to local scope IDs without fail-open fallback."""
        if not domain:
            raise PublicationPolicyError("Publication domain is required")
        remote_id = domain.removeprefix("domains/")
        rows = self.db.query(DataDomain).filter(DataDomain.uc_domain_id == remote_id).all()
        if len(rows) != 1:
            raise PublicationPolicyError("Publication domain mapping is unavailable or ambiguous")
        current = rows[0]
        seen = set()
        while current is not None:
            if current.id in seen or len(seen) >= 50:
                raise PublicationPolicyError("Publication domain ancestry is invalid")
            seen.add(current.id)
            if not current.parent_id:
                break
            current = self.db.query(DataDomain).filter(DataDomain.id == current.parent_id).one_or_none()
            if current is None:
                raise PublicationPolicyError("Publication domain ancestry is unavailable")
        return seen

    def _policies(self, action: str, domain: str) -> list:
        trigger = self._trigger(action)
        try:
            matching = []
            domains = None
            # Do not use get_for_trigger: malformed stored JSON is skipped there.
            for row in process_workflow_repo.list_all(self.db, is_active=True):
                config = json.loads(row.trigger_config or "{}")
                if not isinstance(config, dict) or not config.get("type"):
                    raise PublicationPolicyError("Unreadable workflow trigger")
                if config["type"] != trigger.value:
                    continue
                types = config.get("entity_types", [])
                if not isinstance(types, list) or any(not isinstance(t, str) for t in types):
                    raise PublicationPolicyError("Unreadable workflow entity types")
                if types and EntityType.KNOWLEDGE_PUBLICATION.value not in types:
                    continue
                scope = json.loads(row.scope_config or "{}")
                if not isinstance(scope, dict) or scope.get("type", "all") not in {
                    "all", "domain", "project", "catalog",
                }:
                    raise PublicationPolicyError("Unreadable workflow scope")
                if "ids" in scope and (not isinstance(scope["ids"], list) or any(
                    not isinstance(i, str) for i in scope["ids"]
                )):
                    raise PublicationPolicyError("Unreadable workflow scope IDs")
                if scope.get("type") == "domain" and domains is None:
                    domains = self._domains(domain)
                if workflow_in_scope(scope, {"domain": domains or set()}):
                    workflow = self.manager.get_workflow(row.id)
                    if workflow is None or not workflow.is_active:
                        raise PublicationPolicyError("Workflow changed during policy lookup")
                    matching.append(workflow)
            return sorted(matching, key=lambda wf: wf.id)
        except PublicationPolicyError:
            raise
        except Exception as exc:
            raise PublicationPolicyError("Publication policy lookup failed") from exc

    @staticmethod
    def _definition(workflow: Any) -> str:
        # Include both explicit version and complete definition (steps/config/scope).
        return _digest(workflow.model_dump(mode="json"))

    def _fingerprint(self, workflows: list, action: str, domain: str) -> str:
        return _digest({"action": action, "domain": domain, "policies": [
            {"id": w.id, "version": w.version, "definition": self._definition(w)}
            for w in workflows
        ]})

    def fingerprint(self, action: str, domain: str) -> str:
        return self._fingerprint(self._policies(action, domain), action, domain)

    def _context(self, action, publication_id, domain, plan, workflows):
        requester = plan.get("requester")
        if not isinstance(requester, str) or not requester.strip() or not publication_id:
            raise PublicationPolicyError("A server-bound publication requester and identity are required")
        # Bind all fields, including any caller-supplied composer plan_hash.
        snapshot = copy.deepcopy(plan)
        data = {"action": action, "domain": domain, "plan": snapshot,
                "plan_hash": _digest(snapshot), "requester": requester,
                "policy_fingerprint": self._fingerprint(workflows, action, domain)}
        return TriggerContext(
            entity_type=EntityType.KNOWLEDGE_PUBLICATION.value,
            entity_id=publication_id, trigger_type=self._trigger(action),
            user_email=requester, entity_data=data, entity_version=data["plan_hash"],
            gate_digest=data["policy_fingerprint"],
        )

    def request(self, action: str, publication_id: str, domain: str,
                plan: dict, actor: str) -> list[str]:
        workflows = self._policies(action, domain)
        if not workflows:
            return []
        context = self._context(action, publication_id, domain, plan, workflows)
        if actor != context.user_email:
            raise PublicationPolicyError("Publication requester does not match authenticated actor")
        ids = []
        for workflow in workflows:
            result = self.executor.execute_workflow(
                workflow, copy.deepcopy(context.entity_data),
                entity_type=context.entity_type, entity_id=publication_id,
                user_email=actor, triggered_by=actor,
                trigger_context=context.model_copy(deep=True), blocking=True,
            )
            ids.append(result.id)
        return ids

    def ensure_approved(self, action: str, publication_id: str, domain: str,
                        plan: dict, execution_ids: list[str]) -> None:
        workflows = self._policies(action, domain)
        if not workflows:
            if execution_ids:
                raise PublicationPolicyError("Approval evidence no longer matches current policy")
            return
        expected = self._context(action, publication_id, domain, plan, workflows)
        if len(execution_ids) != len(set(execution_ids)) or len(execution_ids) != len(workflows):
            raise PublicationPolicyError("Exactly one execution per current workflow is required")
        required = {w.id for w in workflows}
        try:
            for execution_id in execution_ids:
                execution = workflow_execution_repo.get(self.db, execution_id)
                if (execution is None or execution.workflow_id not in required
                        or execution.status != "succeeded" or execution.failure_count != 0
                        or execution.triggered_by != expected.user_email):
                    raise PublicationPolicyError("Publication workflow has not succeeded")
                context = TriggerContext.model_validate_json(execution.trigger_context)
                if context.model_dump(mode="json") != expected.model_dump(mode="json"):
                    raise PublicationPolicyError("Publication approval is stale or belongs to another plan")
                required.remove(execution.workflow_id)
        except PublicationPolicyError:
            raise
        except Exception as exc:
            raise PublicationPolicyError("Publication approval evidence is unavailable") from exc
        if required:
            raise PublicationPolicyError("Required publication workflow evidence is missing")
