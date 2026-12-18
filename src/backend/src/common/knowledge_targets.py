"""Authorize known Page targets without discovery, data queries or remote writes.

Descriptors contain only category and the three documented immutable AssetLink
fields. Callers must discard the entire batch on failure and repeat validation at
execution. Job identity context must come from the durable actor/server config,
never from browser input. OBO_ALLOW_SP_FALLBACK is the existing explicit opt-in
for delegated SP access; local development mode alone does not authorize jobs.
"""

import re
from dataclasses import dataclass
from types import SimpleNamespace
from urllib.parse import quote
from uuid import UUID

from fastapi import HTTPException

from src.common.config import get_settings
from src.common.workspace_client import get_obo_workspace_client
from src.models.knowledge_publications import PublicationLink

MAX_TARGETS = 100
_TYPES = {
    "table": "ASSET_TYPE_UC_TABLE",
    "dashboard": "ASSET_TYPE_WORKSPACE_DASHBOARD",
    "notebook": "ASSET_TYPE_WORKSPACE_NOTEBOOK",
    "app": "ASSET_TYPE_WORKSPACE_APP",
    "query": "ASSET_TYPE_WORKSPACE_DBSQL_QUERY",
    "genie_space": "ASSET_TYPE_WORKSPACE_GENIE_AGENT",
    "page": "ASSET_TYPE_ACCOUNT_PAGE",
    "external_url": "ASSET_TYPE_EXTERNAL_URL",
}
_WORKSPACE = {"dashboard", "notebook", "app", "query", "genie_space"}


@dataclass(frozen=True)
class TargetActorContext:
    actor: str
    # Must be explicitly supplied from trusted job configuration when delegation
    # is enabled. Exact current principal ID, not an asserted actor email.
    delegated_principal_id: str | None = None
    # Fresh actor groups resolved by the executor, not the job SP groups.
    actor_groups: tuple[str, ...] = ()


def _deny(code: str, status: int = 403):
    raise HTTPException(
        status_code=status,
        detail={
            "code": code,
            "message": "Target authorization failed; review target scope and user access.",
        },
    )


def _uuid(value: str) -> bool:
    try:
        return str(UUID(value)) == value.lower()
    except (ValueError, AttributeError, TypeError):
        return False


def _links(links, account_id):
    if not _uuid(account_id) or not isinstance(links, list) or len(links) > MAX_TARGETS:
        _deny("target_input_invalid", 422)
    result = []
    for item in links:
        try:
            link = PublicationLink.model_validate(
                item.model_dump() if isinstance(item, PublicationLink) else item
            )
        except Exception:
            _deny("target_input_invalid", 422)
        kind, target, scope = link.target_type, link.target, link.asset_scope_id
        if kind not in _TYPES or not scope or len(target) > 2048:
            _deny("target_type_or_scope_invalid", 422)
        if kind in {"page", "external_url"} and scope != account_id:
            _deny("target_account_mismatch")
        if kind in _WORKSPACE and not re.fullmatch(r"[1-9][0-9]*", scope):
            _deny("target_workspace_scope_invalid", 422)
        if kind == "table" and (
            not _uuid(scope) or not re.fullmatch(r"[\w-]+\.[\w-]+\.[\w-]+", target)
        ):
            _deny("target_table_identifier_invalid", 422)
        if kind in {"dashboard", "query", "page"} and not (
            _uuid(target) or (kind != "page" and re.fullmatch(r"[a-fA-F0-9]{32}", target))
        ):
            _deny("target_identifier_invalid", 422)
        if kind == "genie_space" and not re.fullmatch(r"[a-fA-F0-9]{32}", target):
            _deny("target_identifier_invalid", 422)
        if kind == "notebook" and not re.fullmatch(r"[1-9][0-9]*", target):
            _deny("target_identifier_invalid", 422)
        if kind == "app" and not re.fullmatch(r"[a-z][a-z0-9-]{0,62}", target):
            _deny("target_app_name_required", 422)
        result.append(link)
    return result


def _principal(client):
    try:
        principal = client.current_user.me()
        if not principal.id or not principal.user_name or principal.active is not True:
            _deny("target_identity_unavailable")
        return principal
    except HTTPException:
        raise
    except Exception:
        _deny("target_identity_unavailable")


def _notebook_readable(client, target, principal):
    # Workspace get-status takes a PATH, not a notebook ID. The documented
    # permissions endpoint accepts the bare notebook object ID and includes
    # inherited permissions. Never invent a path or infer access from existence.
    permissions = client.permissions.get("notebooks", target)
    groups = {g.display for g in (principal.groups or []) if g.display}
    for acl in permissions.access_control_list or []:
        if acl.user_name != principal.user_name and acl.group_name not in groups:
            continue
        if any(
            getattr(p.permission_level, "value", p.permission_level)
            in {
                "CAN_READ",
                "CAN_RUN",
                "CAN_EDIT",
                "CAN_MANAGE",
                "IS_OWNER",
            }
            for p in (acl.all_permissions or [])
        ):
            return
    _deny("target_access_denied")


def _validate(client, links, account_id, principal):
    descriptors = []
    workspace_id = None
    metastore_id = None
    for link in links:
        kind, target, scope = link.target_type, link.target, link.asset_scope_id
        try:
            if kind in _WORKSPACE:
                if workspace_id is None:
                    workspace_id = str(client.get_workspace_id())
                if workspace_id != scope:
                    _deny("target_workspace_mismatch")
            if kind == "table":
                if metastore_id is None:
                    metastore_id = client.metastores.current().metastore_id
                if metastore_id != scope:
                    _deny("target_metastore_mismatch")
                value = client.tables.get(full_name=target, include_browse=False)
                if value.full_name != target:
                    _deny("target_identity_mismatch")
            elif kind == "dashboard":
                value = client.lakeview.get(dashboard_id=target)
                if value.dashboard_id != target:
                    _deny("target_identity_mismatch")
            elif kind == "query":
                value = client.queries.get(id=target)
                if value.id != target:
                    _deny("target_identity_mismatch")
            elif kind == "app":
                value = client.apps.get(name=target)
                if value.name != target or not _uuid(value.id):
                    _deny("target_identity_mismatch")
                target = value.id
            elif kind == "genie_space":
                value = client.genie.get_space(space_id=target, include_serialized_space=False)
                if value.space_id != target:
                    _deny("target_identity_mismatch")
            elif kind == "notebook":
                _notebook_readable(client, target, principal)
            elif kind == "page":
                if client.config.account_id != account_id:
                    _deny("target_account_unverified")
                value = client.api_client.do(
                    "GET", "/api/2.0/knowledge/pages/" + quote(target, safe="")
                )
                if not isinstance(value, dict) or value.get("name") != "pages/" + target:
                    _deny("target_identity_mismatch")
            descriptors.append(
                {
                    "category": link.category,
                    "asset_type": _TYPES[kind],
                    "asset_scope_id": scope,
                    "asset_id": target,
                }
            )
        except HTTPException:
            raise
        except Exception:
            # Never return raw SDK exceptions or any retrieved metadata.
            _deny("target_access_denied")
    return descriptors


def validate_targets(request, user, links, account_id) -> list[dict]:
    """Verify native targets with the actual forwarded user's token only."""
    links = _links(links, account_id)
    if not links:
        return []
    actor = getattr(user, "email", None) or getattr(user, "username", None)
    if not actor:
        _deny("target_identity_unavailable")
    if all(link.target_type == "external_url" for link in links):
        # HTTPS syntax/account scope was validated; no URL is fetched.
        return _validate(None, links, account_id, None)
    if not request.headers.get("x-forwarded-access-token"):
        _deny("target_user_token_required")
    try:
        client = get_obo_workspace_client(request)
    except Exception:
        _deny("target_identity_unavailable")
    principal = _principal(client)
    if principal.user_name.casefold() != actor.casefold():
        _deny("target_actor_mismatch")
    return _validate(client, links, account_id, principal)


def validate_job_targets(
    client, links, account_id, actor_identity_context: TargetActorContext
) -> list[dict]:
    """Recheck known targets; a job SP must have explicit configured delegation.

    The executor must independently revalidate the durable actor's current Ontos
    eligibility. A principal lookup or historical request approval alone is not
    proof that the job's SP can act for that person.
    """
    links = _links(links, account_id)
    if (
        not isinstance(actor_identity_context, TargetActorContext)
        or not actor_identity_context.actor
    ):
        _deny("target_actor_context_required")
    if not links:
        return []
    if all(link.target_type == "external_url" for link in links):
        return _validate(None, links, account_id, None)
    principal = _principal(client)
    if principal.user_name.casefold() != actor_identity_context.actor.casefold():
        if (
            get_settings().OBO_ALLOW_SP_FALLBACK is not True
            or actor_identity_context.delegated_principal_id != principal.id
        ):
            _deny("target_delegation_required")
        # Notebook permissions name the original actor; SP ACLs are not proof
        # of their access. Groups must come from the executor's live actor lookup.
        principal = SimpleNamespace(
            user_name=actor_identity_context.actor,
            groups=[SimpleNamespace(display=name) for name in actor_identity_context.actor_groups],
        )
    return _validate(client, links, account_id, principal)
