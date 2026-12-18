"""Narrow Knowledge REST adapter, based on the documented GA Page/AssetLink API.

Reference: https://docs.databricks.com/api/knowledge/v1/page (2026-12-18).
Documentation is not live acceptance evidence. No conditional-write or link-list
contract is documented: those capabilities fail closed. The durable manager owns
confirmation, authorization, locks, stable request IDs and checkpoint commits.
"""
from copy import deepcopy
from typing import Any, Callable, Iterable, Mapping, Optional
from uuid import UUID
import re
import time


PAGE_FIELDS = frozenset({
    "domain", "display_name", "body", "description", "synonyms", "state", "owner_ids",
})
LINK_FIELDS = frozenset({"asset_type", "asset_scope_id", "asset_id"})
_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_PAGE = rf"pages/{_UUID}"
_PARENT = rf"{_PAGE}/asset-link-categories/(?:SOURCE|RELATED_ASSETS)"
_LINK = rf"{_PARENT}/asset-links/{_UUID}"
Checkpoint = Callable[[dict[str, Any]], None]


class KnowledgeCapabilityUnavailable(RuntimeError):
    """A required remote guarantee has no verified contract."""


class KnowledgeDriftError(RuntimeError):
    """An owned remote field no longer matches the reviewed baseline."""


def _resource(name: str, pattern: str) -> str:
    if not isinstance(name, str) or not re.fullmatch(pattern, name):
        raise ValueError("Invalid Knowledge resource name")
    return name


def page_patch(page: Mapping[str, Any], update_mask: Iterable[str]) -> dict[str, Any]:
    """Build only explicitly owned fields; never transmit unselected values."""
    mask = list(update_mask)
    if not mask or any(field not in PAGE_FIELDS for field in mask):
        raise ValueError("Update mask must contain explicit Page field names")
    if any(field not in page or page[field] is None for field in mask):
        raise ValueError("Every selected Page field needs an explicit value")
    patch = {field: deepcopy(page[field]) for field in mask}
    _validate_page(patch, updating=True)
    return patch


def _validate_page(page: Mapping[str, Any], *, updating: bool = False) -> None:
    if set(page) - PAGE_FIELDS:
        raise ValueError("Unsupported or output-only Page fields")
    if any(value is None for value in page.values()):
        raise ValueError("Null Page values have no verified clearing contract")
    if not updating and not {"domain", "display_name"} <= page.keys():
        raise ValueError("Page create requires domain and display_name")
    if "domain" in page:
        _resource(page["domain"], rf"domains/(?:system-general-domain-)?{_UUID}")
    if "display_name" in page and (
        not isinstance(page["display_name"], str) or not 1 <= len(page["display_name"]) <= 200
    ):
        raise ValueError("Page display_name must contain 1 to 200 characters")
    for field in ("body", "description"):
        if field in page and not isinstance(page[field], str):
            raise ValueError("Page text fields must be strings")
        if updating and field in page and not page[field]:
            raise KnowledgeCapabilityUnavailable("Empty text clearing requires live verification")
    if "state" in page and page["state"] not in ("DRAFT", "PUBLISHED"):
        raise ValueError("Page state must be DRAFT or PUBLISHED")
    if "owner_ids" in page:
        owners = page["owner_ids"]
        if (not isinstance(owners, list) or len(owners) > 1 or (updating and len(owners) != 1)
                or any(not isinstance(owner, str) or not re.fullmatch(r"[0-9]+", owner) for owner in owners)):
            raise ValueError("Page owner must be a single decimal principal ID")
    if "synonyms" in page:
        synonyms = page["synonyms"]
        if (not isinstance(synonyms, list) or len(synonyms) > 50
                or any(not isinstance(value, str) or not 1 <= len(value) <= 200 for value in synonyms)):
            raise ValueError("Invalid Page synonyms")


def plan_owned_links(
    owned: Mapping[str, Mapping[str, Any]], desired: Iterable[Mapping[str, Any]], *,
    parent: Optional[str] = None,
) -> dict[str, Any]:
    """Pure proposal scoped to one Page/category; never authorize execution.

    ``owned`` contains persisted known-link snapshots, including unknown ownership.
    Only server-trusted explicitly adopted ``ownership='owned'`` identities with
    matching name/create_time are eligible for a destructive proposal. A create
    response, even on a new Page, cannot establish ownership: another platform
    writer could have created the same target. The manager must bind adoption to
    its reviewed revision; this helper does not adopt or discover any links.
    """
    if parent is not None:
        _resource(parent, _PARENT)
    targets = [dict(link) for link in desired]
    if any(set(link) != LINK_FIELDS or any(not isinstance(value, str) or not value for value in link.values())
           for link in targets):
        raise ValueError("Desired links require exactly the three nonempty target fields")
    eligible = set()
    for name, link in owned.items():
        _resource(name, _LINK)
        if parent is not None and name.rsplit('/asset-links/', 1)[0] != parent:
            raise ValueError("Known link is outside the reviewed Page/category scope")
        if not LINK_FIELDS <= link.keys():
            raise ValueError("Known link baseline is incomplete")
        if (parent is not None and link.get('ownership') == 'owned'
                and link.get('name') == name and link.get('create_time')):
            eligible.add(name)

    def key(link: Mapping[str, Any]) -> tuple:
        return tuple(link[field] for field in sorted(LINK_FIELDS))

    unique_targets = {key(link): link for link in targets}
    existing = {key(link) for link in owned.values()}
    return {
        'keep': [name for name, link in owned.items() if key(link) in unique_targets],
        'preserve': [name for name in owned if name not in eligible],
        'delete': [name for name, link in owned.items() if name in eligible and key(link) not in unique_targets],
        'create': [link for target, link in unique_targets.items() if target not in existing],
        'parent': parent,
        'applicable': False,
        'blocked_on': 'Execution policy remains unavailable; destructive proposals require reviewed adoption and explicit scope',
    }


class KnowledgeRemote:
    """Use the WorkspaceClient's authenticated api_client, never a guessed SDK service.

    A checkpoint callback must commit before returning. If it fails after remote
    success the exception propagates; retry Page creation with the SAME durable
    request_id. That token is scoped to account+caller and only while the Page
    exists. Never generate a replacement token on retry, nor infer ownership of
    a link merely from its idempotent create response.
    """
    def __init__(self, client: Any, *, max_attempts: int = 3, sleep: Callable = time.sleep):
        if not 1 <= max_attempts <= 5:
            raise ValueError("max_attempts must be between 1 and 5")
        self.client = client
        self.max_attempts = max_attempts
        self.sleep = sleep

    @staticmethod
    def capabilities() -> dict[str, bool]:
        return {"get_page": True, "create_page": True, "get_link": True, "create_link": True,
                "update_page": False, "conditional_update": False, "delete_link": True, "list_links": False,
                "reconcile_links": False, "delete_page": False}

    def _call(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        for attempt in range(self.max_attempts):
            try:
                response = self.client.api_client.do(
                    method, "/api/2.0/knowledge/" + path,
                    headers={"Accept": "application/json", "Content-Type": "application/json"},
                    **kwargs,
                )
                if not isinstance(response, dict):
                    raise RuntimeError("Knowledge returned an invalid object response")
                return response
            except Exception as exc:
                # Only operations with documented idempotency enter this helper.
                # Authentication, validation, NOT_FOUND and checkpoint failures
                # must never be retried as a successful observation.
                if (getattr(exc, "error_code", None) not in {
                    "TEMPORARILY_UNAVAILABLE", "TOO_MANY_REQUESTS", "REQUEST_LIMIT_EXCEEDED",
                } or attempt + 1 == self.max_attempts):
                    raise
                self.sleep(min(2 ** attempt, 4))
        raise AssertionError("unreachable")

    def get_page(self, name: str) -> dict[str, Any]:
        return self._call("GET", _resource(name, _PAGE))

    def create_page(self, page: Mapping[str, Any], request_id: str, *,
                    checkpoint: Optional[Checkpoint] = None) -> dict[str, Any]:
        _validate_page(page)
        token = UUID(request_id)
        if token.version != 4 or str(token) != request_id.lower():
            raise ValueError("request_id must be a persisted UUIDv4")
        result = self._call("POST", "pages", body=deepcopy(dict(page)), query={"request_id": request_id})
        _resource(result.get("name"), _PAGE)
        if checkpoint:
            checkpoint({"operation": "create_page", "request_id": request_id, "page": deepcopy(result)})
        return result

    def update_page(self, name: str, patch: Mapping[str, Any], update_mask: Iterable[str],
                    baseline: Optional[Mapping[str, Any]] = None, *, checkpoint: Optional[Checkpoint] = None) -> dict[str, Any]:
        _resource(name, _PAGE)
        selected = page_patch(patch, update_mask)
        if baseline is None or any(field not in baseline for field in selected):
            raise KnowledgeCapabilityUnavailable("Reviewed owned-field baseline is incomplete")
        remote = self.get_page(name)
        if any(remote.get(field) != baseline[field] for field in selected):
            raise KnowledgeDriftError("Remote owned fields changed; review a new publication plan")
        # update_time is observation, NOT compare-and-swap. Do not send a PATCH
        # after GET and falsely promise protection from intervening edits.
        raise KnowledgeCapabilityUnavailable("conditional_update: no verified atomic Page write precondition")

    def get_link(self, name: str) -> dict[str, Any]:
        # NOT_FOUND also means unresolved target; propagate without deleting state.
        return self._call("GET", _resource(name, _LINK))

    def create_link(self, parent: str, link: Mapping[str, Any], *,
                    checkpoint: Optional[Checkpoint] = None) -> dict[str, Any]:
        _resource(parent, _PARENT)
        if set(link) != LINK_FIELDS or any(not isinstance(value, str) or not value for value in link.values()):
            raise ValueError("Link create requires explicit type, scope and target")
        # Scope/identifier semantics for ACCOUNT_USER are not verified.
        if link["asset_type"] not in {
            "ASSET_TYPE_UC_TABLE", "ASSET_TYPE_WORKSPACE_DASHBOARD", "ASSET_TYPE_WORKSPACE_GENIE_AGENT",
            "ASSET_TYPE_WORKSPACE_NOTEBOOK", "ASSET_TYPE_WORKSPACE_APP", "ASSET_TYPE_WORKSPACE_DBSQL_QUERY",
            "ASSET_TYPE_ACCOUNT_PAGE", "ASSET_TYPE_EXTERNAL_URL",
        }:
            raise KnowledgeCapabilityUnavailable("Asset type has no verified target contract")
        result = self._call("POST", parent + "/asset-links", body=deepcopy(dict(link)))
        _resource(result.get("name"), re.escape(parent) + rf"/asset-links/{_UUID}")
        if checkpoint:
            checkpoint({"operation": "create_link", "link": deepcopy(result), "ownership": "unknown"})
        return result

    def delete_link(self, name: str, *, owned_link: Optional[Mapping[str, Any]] = None,
                    checkpoint: Optional[Checkpoint] = None) -> dict[str, Any]:
        """Delete only an explicitly owned, immutable, durably identified link.

        owned_link is a manager-trusted durable snapshot, never browser input.
        It must include ownership='owned', name, create_time and all target fields.
        A create response alone cannot establish ownership (remote deduplication
        can return somebody else's link). Checkpoints must commit before return.
        HTTP success is an acknowledgment, not proof of immediate absence: the
        live target demonstrated eventual reads after deletion. NOT_FOUND may
        mean an unresolved target and is never silently converted to success.
        """
        _resource(name, _LINK)
        required = LINK_FIELDS | {"name", "create_time"}
        if (owned_link is None or owned_link.get("ownership") != "owned"
                or not required <= owned_link.keys() or owned_link.get("name") != name
                or not owned_link.get("create_time") or checkpoint is None):
            raise KnowledgeCapabilityUnavailable("Link deletion requires a durable owned identity and checkpoint")
        remote = self.get_link(name)
        if any(remote.get(field) != owned_link[field] for field in required):
            raise KnowledgeDriftError("Owned link identity changed; deletion refused")
        checkpoint({"operation": "delete_link", "name": name, "status": "delete_intent"})
        self._call("DELETE", name)
        result = {"operation": "delete_link", "name": name,
                  "status": "delete_acknowledged", "observation": "unverified"}
        checkpoint(deepcopy(result))
        return result

    def delete_page(self, name: str) -> None:
        _resource(name, _PAGE)
        raise KnowledgeCapabilityUnavailable("Page deletion requires verified ownership and concurrency policy")
