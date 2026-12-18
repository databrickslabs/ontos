"""Authorize known Page targets without discovery, data queries or remote writes.

Descriptors contain only category and the three documented immutable AssetLink
fields. Callers must discard the entire batch on failure and repeat validation at
execution. Job identity context must come from the durable actor/server config,
never from browser input. Job SP metadata visibility never establishes actor
access: current actor/group ACLs and Unity Catalog grants are mandatory.
Account Page authorization under an SP has no verified actor ACL API and fails closed.
"""

import re
from dataclasses import dataclass
from urllib.parse import quote
from uuid import UUID

from fastapi import HTTPException

from src.common.knowledge_actor import primary_email, principal_identifiers, resolve_actor
from src.common.workspace_client import get_obo_workspace_client
from src.controller.authorization_manager import normalize_email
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
    subject_context: dict | None = None
    # Backward-compatible context fields; neither grants authorization.
    # The current actor and groups are always reloaded when using an SP.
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


def _acl_readable(permissions, principal, levels):
    groups = {g.display for g in (principal.groups or []) if g.display}
    identities = principal_identifiers(principal)
    for acl in permissions.access_control_list or []:
        if normalize_email(acl.user_name) not in identities and acl.group_name not in groups:
            continue
        if any(
            getattr(p.permission_level, "value", p.permission_level) in levels
            for p in (acl.all_permissions or [])
        ):
            return
    _deny("target_access_denied")


def _notebook_readable(client, target, principal):
    # get-status requires a path, while this documented API accepts object IDs.
    _acl_readable(
        client.permissions.get("notebooks", target),
        principal,
        {"CAN_READ", "CAN_RUN", "CAN_EDIT", "CAN_MANAGE", "IS_OWNER"},
    )


def _table_actor_readable(client, target, principal, table):
    identities = principal_identifiers(principal)
    groups = {g.display for g in principal.groups or [] if g.display}
    catalog, schema, _ = target.split(".")
    checks = [
        ("catalog", catalog, "USE_CATALOG", client.catalogs.get(name=catalog)),
        (
            "schema",
            catalog + "." + schema,
            "USE_SCHEMA",
            client.schemas.get(full_name=catalog + "." + schema),
        ),
        ("table", target, "SELECT", table),
    ]
    for kind, name, required, metadata in checks:
        owner = getattr(metadata, "owner", None)
        if normalize_email(owner) in identities or owner in groups:
            continue
        token = None
        seen = set()
        granted = False
        for _ in range(5):
            response = client.grants.get_effective(kind, name, max_results=150, page_token=token)
            for assignment in response.privilege_assignments or []:
                if (
                    normalize_email(assignment.principal) not in identities
                    and assignment.principal not in groups
                ):
                    continue
                privileges = {
                    getattr(p.privilege, "value", p.privilege) for p in assignment.privileges or []
                }
                granted = granted or bool({required, "ALL_PRIVILEGES"} & privileges)
            token = response.next_page_token
            if not token:
                break
            if token in seen:
                _deny("target_grants_incomplete")
            seen.add(token)
        else:
            _deny("target_grants_incomplete")
        if not granted:
            _deny("target_access_denied")


def _live_actor(client, actor, *, subject_context=None):
    try:
        return resolve_actor(client, actor, **(subject_context or {}))
    except Exception:
        _deny("target_identity_unavailable")


def _canonical_app_id(client, name):
    # This read resolves identity only; no returned app text grants actor access.
    try:
        value = client.apps.get(name=name)
        if value.name != name or not _uuid(value.id):
            _deny("target_identity_mismatch")
        return str(UUID(value.id))
    except HTTPException:
        raise
    except Exception:
        _deny("target_identity_unavailable")


def _compare_target_identities(descriptors, expected):
    if expected is None:
        return
    fields = ("category", "asset_type", "asset_scope_id", "asset_id")
    if (
        not isinstance(expected, list)
        or len(expected) > MAX_TARGETS
        or any(
            not isinstance(item, dict)
            or set(item) != set(fields)
            or any(not isinstance(item[field], str) for field in fields)
            for item in expected
        )
    ):
        _deny("target_identity_proof_invalid", 422)
    if sorted(tuple(item[field] for field in fields) for item in descriptors) != sorted(
        tuple(item[field] for field in fields) for item in expected
    ):
        _deny("target_identity_changed", 409)


def _validate(client, links, account_id, principal, *, actor_acl=False):
    descriptors = []
    workspace_id = None
    metastore_id = None
    for link in links:
        kind, target, scope = link.target_type, link.target, link.asset_scope_id
        try:
            if actor_acl and kind == "page":
                _deny("target_page_actor_authorization_unavailable")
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
                if actor_acl:
                    _table_actor_readable(client, target, principal, value)
            elif kind == "dashboard":
                value = client.lakeview.get(dashboard_id=target)
                if value.dashboard_id != target:
                    _deny("target_identity_mismatch")
            elif kind == "query":
                value = client.queries.get(id=target)
                if value.id != target:
                    _deny("target_identity_mismatch")
            elif kind == "app":
                target = _canonical_app_id(client, target)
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
            if actor_acl and kind in {"dashboard", "query", "genie_space", "app"}:
                if kind == "app":
                    permissions = client.apps.get_permissions(app_name=link.target)
                    levels = {"CAN_USE", "CAN_MANAGE", "IS_OWNER"}
                else:
                    object_type = {
                        "dashboard": "dashboards",
                        "query": "queries",
                        "genie_space": "genie",
                    }[kind]
                    permissions = client.permissions.get(object_type, target)
                    levels = {"CAN_READ", "CAN_RUN", "CAN_EDIT", "CAN_MANAGE", "IS_OWNER"}
                    if kind == "genie_space":
                        levels.add("CAN_VIEW")
                _acl_readable(permissions, principal, levels)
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
    try:
        email_matches = normalize_email(actor) == normalize_email(primary_email(principal))
        username = getattr(user, "username", None)
        username_matches = not username or normalize_email(username) == normalize_email(
            principal.user_name
        )
        if not email_matches or not username_matches:
            _deny("target_actor_mismatch")
    except HTTPException:
        raise
    except Exception:
        _deny("target_identity_unavailable")
    return _validate(client, links, account_id, principal)


def validate_job_targets(
    client, links, account_id, actor_identity_context: TargetActorContext
) -> list[dict]:
    """Recheck the current actor's grants/ACLs, even when the job runs as an SP.

    No fallback flag or delegation assertion substitutes for actor authorization.
    Account Pages remain unavailable under an SP until an actor permission API
    is verified. Supplying an actual user client preserves the OBO Page path.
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
    try:
        principal = _principal(client)
        actor = _live_actor(
            client,
            actor_identity_context.actor,
            subject_context=actor_identity_context.subject_context,
        )
        if principal.id == actor.id and principal_identifiers(principal) == principal_identifiers(
            actor
        ):
            return _validate(client, links, account_id, actor)
        return _validate(client, links, account_id, actor, actor_acl=True)
    except HTTPException:
        raise
    except Exception:
        _deny("target_access_denied")


# Exact catalog asset-type vocabulary; never classify by title or substring.
_SOURCE_TYPES = {
    "Table": "table",
    "Dashboard": "dashboard",
    "Notebook": "notebook",
    "App": "app",
    "Query": "query",
    "GenieSpace": "genie_space",
    "Page": "page",
}


def _source_identity(kind, target):
    # Normalize UUID spelling only, never names/FQNs, URL paths or display text.
    if kind in {"dashboard", "query", "page", "genie_space"}:
        try:
            return UUID(target).hex
        except (ValueError, TypeError, AttributeError):
            return None
    return target


def validate_source_linked_job_targets(
    client,
    links,
    account_id,
    sources,
    *,
    expected_target_identities=None,
    verified_workspace_id=None,
    verified_account_id=None,
    authorize=None,
) -> list[dict]:
    """Authorize *metadata links* derived exactly from freshly authorized Assets.

    This establishes Ontos catalog visibility, NOT UC SELECT, native content
    access, or permission to execute/open the target as the actor. An App name
    is resolved to its immutable UUID with apps.get AFTER exact source proof;
    returned metadata is not actor authorization and is not exposed. No other
    native target metadata/content API is called under the SP. Confirmation must already
    have passed the real author's OBO preflight. The executor must reload source
    visibility/eligibility and compare source/config versions with the confirmed
    plan immediately before calling this function; cached/browser snapshots are
    not authority. Persist/hash confirmation target descriptors, then pass them
    as expected_target_identities to refuse replacements before returning links.

    Each source must be a SourceSnapshot with ref.entity_type='asset', a stable
    ref/entity_id and version, and authoritative attributes: platform=databricks,
    asset_type (exact catalog type), location (bare native ID/FQN), asset_scope_id
    (explicit containing scope). A related product Asset must be independently
    loaded into such a snapshot through its exact SourceRef; nested summaries,
    output-port strings, source names and arbitrary target associations do not
    authorize anything. Scope cannot be inferred from the destination or client.

    Unmatched native links fail with target_source_binding_required. They must
    use validate_job_targets with current actor ACL/grant proof instead. Never
    catch other failures as permission to publish. No persistence or Page writes.
    """
    from src.models.knowledge_publications import SourceSnapshot

    links = _links(links, account_id)
    if not isinstance(sources, list) or len(sources) > 200:
        _deny("target_source_input_invalid", 422)
    bindings = set()
    seen_refs = set()
    for source in sources:
        if not isinstance(source, SourceSnapshot):
            _deny("target_source_input_invalid", 422)
        if source.ref.entity_type != "asset":
            continue
        if source.ref.key in seen_refs:
            _deny("target_source_ambiguous", 422)
        seen_refs.add(source.ref.key)
        if not source.ref.entity_id or not source.version:
            _deny("target_source_input_invalid", 422)
        attributes = source.attributes
        platform = attributes.get("platform")
        if not isinstance(platform, str) or platform.casefold() != "databricks":
            continue
        asset_type = attributes.get("asset_type")
        kind = _SOURCE_TYPES.get(asset_type) if isinstance(asset_type, str) else None
        location, scope = attributes.get("location"), attributes.get("asset_scope_id")
        if not kind or not isinstance(location, str) or not isinstance(scope, str):
            continue
        # Apply the same strict target syntax/scope validation to source identity.
        candidate = _links(
            [
                {
                    "category": "SOURCE",
                    "target_type": kind,
                    "target": location,
                    "asset_scope_id": scope,
                }
            ],
            account_id,
        )[0]
        identity = _source_identity(kind, candidate.target)
        if identity is not None:
            bindings.add((kind, scope, identity))

    descriptors = []
    workspace_scope = None
    metastore_scope = None
    for link in links:
        if authorize is not None:
            authorize()
        kind, target, scope = link.target_type, link.target, link.asset_scope_id
        if kind != "external_url":
            if (kind, scope, _source_identity(kind, target)) not in bindings:
                _deny("target_source_binding_required")
            try:
                if kind in _WORKSPACE:
                    if workspace_scope is None:
                        workspace_scope = (
                            str(verified_workspace_id)
                            if verified_workspace_id is not None
                            else str(client.get_workspace_id())
                        )
                    if scope != workspace_scope:
                        _deny("target_workspace_mismatch")
                elif kind == "table":
                    if metastore_scope is None:
                        metastore_scope = client.metastores.current().metastore_id
                    if scope != metastore_scope:
                        _deny("target_metastore_mismatch")
                elif (
                    kind == "page"
                    and (
                        verified_account_id
                        if verified_account_id is not None
                        else client.config.account_id
                    )
                    != account_id
                ):
                    _deny("target_account_unverified")
            except HTTPException:
                raise
            except Exception:
                _deny("target_scope_unavailable")
        if kind == "app":
            target = _canonical_app_id(client, target)
        descriptors.append(
            {
                "category": link.category,
                "asset_type": _TYPES[kind],
                "asset_scope_id": scope,
                "asset_id": target,
            }
        )
    _compare_target_identities(descriptors, expected_target_identities)
    return descriptors
