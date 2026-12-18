"""Saved administrator policy for the opt-in publisher service architecture.

This module validates configuration, not a Databricks writer or a browser claim.
Call require_manager only with a server-captured subject whose revision, plan and
policy binding have already been verified. The resulting UserInfo has NO groups:
normal current DB AppRole/source guards must still authorize its direct identity.

Writer verification belongs at the live transport boundary. In particular,
WorkspaceClient.get_workspace_id() may return configuration/cache, and
client.config.account_id is not live account proof. Neither can authorize a
writer here. No writer-verification success path or remote calls exist here.
"""

import json
import re
from dataclasses import asdict, dataclass
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from src.common.knowledge_composer import canonical_hash
from src.common.knowledge_settings import PublicationSettingsError, _boolean, publication_settings
from src.controller.authorization_manager import normalize_email
from src.db_models.workflow_configurations import WorkflowConfigurationDb
from src.models.users import UserInfo


class ServicePolicyError(PublicationSettingsError):
    """Stable refusal codes; never include raw saved identities or configuration."""


def _numeric_id(value) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[1-9][0-9]{0,63}", value) is None:
        raise ServicePolicyError("service_policy_numeric_id_invalid")
    return value


def _identity(value) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 320
        or any(c.isspace() or ord(c) < 32 or c in '\\"' for c in value.strip())
    ):
        raise ServicePolicyError("service_policy_identity_invalid")
    return normalize_email(value)


def _uuid(value) -> str:
    if not isinstance(value, str):
        raise ServicePolicyError("service_policy_client_id_invalid")
    try:
        return str(UUID(value))
    except ValueError as exc:
        raise ServicePolicyError("service_policy_client_id_invalid") from exc


def _workspace_host(value) -> str:
    """Canonical public-cloud workspace origin, never an arbitrary fetch URL.

    The live authority owner must still disable redirects and verify TLS. This
    allowlist covers the standard AWS, Azure and GCP workspace DNS suffixes;
    unsupported sovereign/custom domains require an explicit reviewed extension.
    """
    try:
        if not isinstance(value, str) or any(c.isspace() or ord(c) < 32 for c in value):
            raise ValueError
        parsed = urlsplit(value)
        hostname = parsed.hostname
        if (
            parsed.scheme != "https"
            or not hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in (None, 443)
            or parsed.netloc.lower() not in (hostname, f"{hostname}:443")
            or parsed.path
            or parsed.query
            or parsed.fragment
            or "?" in value
            or "#" in value
            or len(hostname) > 253
            or any(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) is None
                for label in hostname.split(".")
            )
            or not hostname.endswith(
                (".cloud.databricks.com", ".azuredatabricks.net", ".gcp.databricks.com")
            )
            or hostname.split(".")[0] == "accounts"
        ):
            raise ValueError
        return f"https://{hostname}"
    except ValueError as exc:
        raise ServicePolicyError("service_policy_workspace_host_invalid") from exc


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ServicePolicyError("service_policy_duplicate_key")
        result[key] = value
    return result


def _json(value):
    try:
        return json.loads(value, object_pairs_hook=_unique_object)
    except (TypeError, ValueError) as exc:
        raise ServicePolicyError("service_policy_json_invalid") from exc


@dataclass(frozen=True)
class ManagerBinding:
    subject_id: str
    user_name: str
    email: str


def _managers(value) -> tuple[ManagerBinding, ...]:
    if isinstance(value, str):
        value = _json(value)
    if not isinstance(value, list):
        raise ServicePolicyError("service_policy_managers_invalid")
    managers, ids, aliases = [], set(), set()
    for item in value:
        if not isinstance(item, dict) or set(item) != {"subject_id", "user_name", "email"}:
            raise ServicePolicyError("service_policy_manager_shape_invalid")
        manager = ManagerBinding(
            _numeric_id(item["subject_id"]), _identity(item["user_name"]), _identity(item["email"])
        )
        names = {manager.user_name, manager.email}
        if manager.subject_id in ids or names & aliases:
            raise ServicePolicyError("service_policy_manager_ambiguous")
        ids.add(manager.subject_id)
        aliases.update(names)
        managers.append(manager)
    return tuple(sorted(managers, key=lambda manager: manager.subject_id))


@dataclass(frozen=True)
class ServicePolicy:
    mode: Literal["disabled", "publisher_service"]
    account_id: str | None
    domains: tuple[str, ...]
    writer_principal_id: str | None
    writer_client_id: str | None
    workspace_id: str | None
    workspace_host: str | None
    managers: tuple[ManagerBinding, ...]
    allow_read: bool
    allow_adopt: bool
    publishing_enabled: bool
    fingerprint: str

    def require_manager(self, subject: dict) -> UserInfo:
        """Match every identity component; a binding alone grants no AppRole.

        subject must be trusted persisted server metadata, never browser input.
        This is a structural identity match, not subject freshness/plan validation.
        Groups/role assertions on a marker are deliberately never propagated.
        """
        if self.mode != "publisher_service" or not self.publishing_enabled:
            raise ServicePolicyError("service_policy_disabled")
        if not isinstance(subject, dict):
            raise ServicePolicyError("service_manager_mismatch")
        try:
            subject_id = _numeric_id(subject.get("id"))
            user_name = _identity(subject.get("user_name"))
            email = _identity(subject.get("email"))
        except ServicePolicyError as exc:
            raise ServicePolicyError("service_manager_mismatch") from exc
        if ManagerBinding(subject_id, user_name, email) not in self.managers:
            raise ServicePolicyError("service_manager_mismatch")
        return UserInfo(email=email, username=user_name, user=None, ip=None, groups=[])


def load_service_policy(db) -> ServicePolicy:
    """Load only the saved administrator row; mode never comes from env/job args.

    Destination validation is shared with publication_settings. Service opt-in
    additionally requires that row to name a writer, workspace and exact managers.
    Reads and adoption remain separate explicit opt-ins, default false. Their
    capability/authorization checks remain mandatory at their actual call sites.
    """
    try:
        row = (
            db.query(WorkflowConfigurationDb)
            .filter_by(workflow_id="knowledge_page_sync")
            .populate_existing()
            .one_or_none()
        )
        config = _json(row.configuration) if row is not None else {}
        if not isinstance(config, dict):
            raise ServicePolicyError("service_policy_object_required")
        settings = publication_settings(db)
        mode = config.get("knowledge_authorization_mode", "disabled")
        if mode not in ("disabled", "publisher_service"):
            raise ServicePolicyError("service_policy_mode_invalid")
        principal = config.get("knowledge_publisher_principal_id", "")
        client = config.get("knowledge_publisher_client_id", "")
        workspace = config.get("knowledge_workspace_id", "")
        host = config.get("knowledge_workspace_host", "")
        principal = None if principal == "" else _numeric_id(principal)
        client = None if client == "" else _uuid(client)
        workspace = None if workspace == "" else _numeric_id(workspace)
        host = None if host == "" else _workspace_host(host)
        managers = _managers(config.get("knowledge_sync_managers", []))
        account = settings.KNOWLEDGE_ACCOUNT_ID
        domains = tuple(sorted(set(settings.KNOWLEDGE_ALLOWED_DOMAINS)))
        if mode == "publisher_service" and not all(
            (principal, client, workspace, host, managers, account, domains)
        ):
            raise ServicePolicyError("service_policy_incomplete")
        normalized = {
            "mode": mode,
            "account_id": account,
            "domains": domains,
            "writer_principal_id": principal,
            "writer_client_id": client,
            "workspace_id": workspace,
            "workspace_host": host,
            "managers": [asdict(manager) for manager in managers],
            "allow_read": _boolean(config.get("knowledge_service_reads", False)),
            "allow_adopt": _boolean(config.get("knowledge_service_adoption", False)),
            "publishing_enabled": settings.KNOWLEDGE_PUBLISHING_ENABLED,
        }
        # Existing non-atomic authorization is part of the policy even though the
        # service helper does not itself authorize or execute Page patches.
        fingerprint = canonical_hash(
            {
                **normalized,
                "allow_nonatomic_updates": settings.KNOWLEDGE_ALLOW_NONATOMIC_UPDATES,
            }
        )
        return ServicePolicy(**{**normalized, "managers": managers}, fingerprint=fingerprint)
    except PublicationSettingsError:
        raise
    except Exception as exc:
        raise ServicePolicyError("service_policy_unavailable") from exc
