"""Narrow Knowledge REST adapter, based on the documented GA Page/AssetLink API.

Reference: https://docs.databricks.com/api/knowledge/v1/page (2026-12-18).
Documentation is not live acceptance evidence. No conditional-write or link-list
contract is documented: those capabilities fail closed. The durable manager owns
confirmation, authorization, locks, stable request IDs and checkpoint commits.
"""

import re
import time
from collections.abc import Callable, Iterable, Mapping
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import requests
from requests.adapters import HTTPAdapter

PAGE_FIELDS = frozenset(
    {
        "domain",
        "display_name",
        "body",
        "description",
        "synonyms",
        "state",
        "owner_ids",
    }
)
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


class KnowledgeUpdateOutcomeUnknown(RuntimeError):
    """A single PATCH was attempted; do not replay it without reviewed recovery."""

    code = "update_outcome_unknown"


class KnowledgePreWriteRefused(RuntimeError):
    """Revalidation refused the write and a no-PATCH abort was durably recorded."""

    code = "update_revalidation_failed"
    known_not_written = True


class KnowledgeObservationError(KnowledgeDriftError):
    """PATCH was acknowledged, but bounded readback did not establish intent."""

    code = "update_observation_unverified"


def _resource(name: str, pattern: str) -> str:
    if not isinstance(name, str) or not re.fullmatch(pattern, name):
        raise ValueError("Invalid Knowledge resource name")
    return name


def page_patch(page: Mapping[str, Any], update_mask: Iterable[str]) -> dict[str, Any]:
    """Build only explicitly owned fields; never transmit unselected values."""
    mask = list(update_mask)
    if (
        not mask
        or any(not isinstance(field, str) or field not in PAGE_FIELDS for field in mask)
        or len(set(mask)) != len(mask)
    ):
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
        if (
            not isinstance(owners, list)
            or len(owners) > 1
            or (updating and len(owners) != 1)
            or any(
                not isinstance(owner, str) or not re.fullmatch(r"[0-9]+", owner) for owner in owners
            )
        ):
            raise ValueError("Page owner must be a single decimal principal ID")
    if "synonyms" in page:
        synonyms = page["synonyms"]
        if (
            not isinstance(synonyms, list)
            or len(synonyms) > 50
            or any(not isinstance(value, str) or not 1 <= len(value) <= 200 for value in synonyms)
        ):
            raise ValueError("Invalid Page synonyms")


def plan_owned_links(
    owned: Mapping[str, Mapping[str, Any]],
    desired: Iterable[Mapping[str, Any]],
    *,
    parent: str | None = None,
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
    if any(
        set(link) != LINK_FIELDS
        or any(not isinstance(value, str) or not value for value in link.values())
        for link in targets
    ):
        raise ValueError("Desired links require exactly the three nonempty target fields")
    eligible = set()
    for name, link in owned.items():
        _resource(name, _LINK)
        if parent is not None and name.rsplit("/asset-links/", 1)[0] != parent:
            raise ValueError("Known link is outside the reviewed Page/category scope")
        if not link.keys() >= LINK_FIELDS:
            raise ValueError("Known link baseline is incomplete")
        if (
            parent is not None
            and link.get("ownership") == "owned"
            and link.get("name") == name
            and link.get("create_time")
        ):
            eligible.add(name)

    def key(link: Mapping[str, Any]) -> tuple:
        return tuple(link[field] for field in sorted(LINK_FIELDS))

    unique_targets = {key(link): link for link in targets}
    existing = {key(link) for link in owned.values()}
    return {
        "keep": [name for name, link in owned.items() if key(link) in unique_targets],
        "preserve": [name for name in owned if name not in eligible],
        "delete": [
            name
            for name, link in owned.items()
            if name in eligible and key(link) not in unique_targets
        ],
        "create": [link for target, link in unique_targets.items() if target not in existing],
        "parent": parent,
        "applicable": False,
        "blocked_on": "Execution policy remains unavailable; destructive proposals require reviewed adoption and explicit scope",
    }


class KnowledgeRemote:
    """Use the WorkspaceClient's authenticated api_client, never a guessed SDK service.

    A checkpoint callback must commit before returning. If it fails after remote
    success the exception propagates; retry Page creation with the SAME durable
    request_id. That token is scoped to account+caller and only while the Page
    exists. Never generate a replacement token on retry, nor infer ownership of
    a link merely from its idempotent create response.

    authorize must independently reload current authority and raise on refusal;
    it must not recurse through this same authorize-wrapped adapter. It guards
    outer SDK invocations, NOT SDK-internal network retries. No authority result
    is cached. PATCH uses a separate single-send transport and a final guard.
    """

    def __init__(
        self,
        client: Any,
        *,
        max_attempts: int = 3,
        sleep: Callable = time.sleep,
        authorize: Callable[[], None] | None = None,
    ):
        if not 1 <= max_attempts <= 5:
            raise ValueError("max_attempts must be between 1 and 5")
        if authorize is not None and not callable(authorize):
            raise ValueError("authorize must be callable or None")
        self.client = client
        self.authorize = authorize
        self.max_attempts = max_attempts
        self.sleep = sleep

    @staticmethod
    def capabilities() -> dict[str, bool]:
        return {
            "get_page": True,
            "create_page": True,
            "get_link": True,
            "create_link": True,
            "update_page": False,
            "conditional_update": False,
            "delete_link": True,
            "list_links": False,
            "reconcile_links": False,
            "delete_page": False,
        }

    def _call(
        self,
        method: str,
        path: str,
        *,
        _on_authorization_failure: Callable[[], None] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        # Fresh permission checks guard each OUTER SDK call, including retries.
        # SDK-internal network retries remain SDK-controlled; this is not CAS.
        for attempt in range(self.max_attempts):
            if self.authorize is not None:
                try:
                    self.authorize()
                except Exception:
                    if _on_authorization_failure is not None:
                        _on_authorization_failure()
                    raise
            try:
                response = self.client.api_client.do(
                    method,
                    "/api/2.0/knowledge/" + path,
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
                if (
                    getattr(exc, "error_code", None)
                    not in {
                        "TEMPORARILY_UNAVAILABLE",
                        "TOO_MANY_REQUESTS",
                        "REQUEST_LIMIT_EXCEEDED",
                    }
                    or attempt + 1 == self.max_attempts
                ):
                    raise
                self.sleep(min(2**attempt, 4))
        raise AssertionError("unreachable")

    def get_page(self, name: str) -> dict[str, Any]:
        return self._call("GET", _resource(name, _PAGE))

    def create_page(
        self, page: Mapping[str, Any], request_id: str, *, checkpoint: Checkpoint | None = None
    ) -> dict[str, Any]:
        _validate_page(page)
        token = UUID(request_id)
        if token.version != 4 or str(token) != request_id.lower():
            raise ValueError("request_id must be a persisted UUIDv4")
        result = self._call(
            "POST", "pages", body=deepcopy(dict(page)), query={"request_id": request_id}
        )
        _resource(result.get("name"), _PAGE)
        if checkpoint:
            checkpoint(
                {"operation": "create_page", "request_id": request_id, "page": deepcopy(result)}
            )
        return result

    @contextmanager
    def _single_patch_transport(self):
        """Prepare public SDK authentication before the final GET, without SDK retries."""
        config = self.client.config
        host = config.host
        try:
            parsed = urlsplit(host)
            port = parsed.port
        except (TypeError, ValueError) as exc:
            raise KnowledgeCapabilityUnavailable(
                "Updates require a configured HTTPS workspace origin"
            ) from exc
        if (
            not isinstance(host, str)
            or host != host.strip()
            or parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
            or any(char in host for char in "\\?#")
            or any(ord(char) < 33 for char in host)
            or "%" in parsed.netloc
            or (port is not None and not 1 <= port <= 65535)
        ):
            raise KnowledgeCapabilityUnavailable(
                "Updates require a configured HTTPS workspace origin"
            )
        headers = {
            **config.authenticate(),
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        timeout = config.http_timeout_seconds or 60
        url = host.rstrip("/") + "/api/2.0/knowledge/"
        with requests.Session() as session:
            # Headers already contain the configured SDK authentication. Prevent
            # implicit .netrc credentials from replacing them during preparation.
            session.auth = lambda prepared: prepared
            session.mount("https://", HTTPAdapter(max_retries=0))

            def patch_once(name, selected, mask):
                # No auth work, redirect, SDK wrapper, or replay after the final GET.
                try:
                    response = session.request(
                        "PATCH",
                        url + name,
                        json=deepcopy(selected),
                        params={"update_mask": ",".join(mask)},
                        headers=headers,
                        timeout=timeout,
                        allow_redirects=False,
                        verify=True,
                    )
                    if not 200 <= response.status_code < 300:
                        raise KnowledgeUpdateOutcomeUnknown(
                            "PATCH response did not establish success; do not replay"
                        )
                    result = response.json()
                except (requests.RequestException, ValueError) as exc:
                    raise KnowledgeUpdateOutcomeUnknown(
                        "PATCH outcome is unknown; use read-only recovery, never replay"
                    ) from exc
                if not isinstance(result, dict) or result.get("name") != name:
                    raise KnowledgeUpdateOutcomeUnknown(
                        "PATCH returned an unverified Page identity; do not replay"
                    )
                return result

            yield patch_once

    def update_page(
        self,
        name: str,
        patch: Mapping[str, Any],
        update_mask: Iterable[str],
        baseline: Mapping[str, Any] | None = None,
        *,
        allow_nonatomic: bool = False,
        checkpoint: Checkpoint | None = None,
        before_write: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Reviewed non-atomic update, default disabled; NEVER a CAS guarantee.

        The caller owns current actor/source/destination/policy/plan guards and
        durable per-revision attempt recovery. An intervening external writer
        can still race the final GET and PATCH. Intent must commit BEFORE that
        GET; ACK must commit before readback. A persisted intent without ACK is
        an unknown outcome and must not be automatically retried by the caller.
        No Page unpublish, unlink or delete policy is enabled by this opt-in.
        Opt-in also requires before_write or constructor authorize. It must
        raise on current actor/source/policy/plan refusal. Its final invocation
        is immediately after the fresh GET comparison and before the one PATCH.
        Abort reasons are drift or revalidation_failed. A durably recorded
        revalidation_failed abort raises KnowledgePreWriteRefused (known no
        PATCH); failed abort persistence leaves KnowledgeUpdateOutcomeUnknown.
        """
        _resource(name, _PAGE)
        mask = list(update_mask)
        selected = page_patch(patch, mask)
        if (
            not isinstance(baseline, Mapping)
            or any(field not in baseline for field in selected)
            or any(
                baseline[field] is None and field not in {"body", "description"}
                for field in selected
            )
            or (allow_nonatomic is True and "name" not in baseline)
        ):
            raise KnowledgeCapabilityUnavailable(
                "Reviewed owned-field baseline or Page identity is incomplete"
            )
        reviewed = deepcopy(dict(baseline))
        if reviewed.get("name", name) != name:
            raise KnowledgeDriftError("Reviewed Page identity does not match update target")
        if selected.get("state") == "DRAFT" and reviewed.get("state") != "DRAFT":
            raise KnowledgeCapabilityUnavailable(
                "Unpublish policy is unavailable; guarded updates cannot unpublish Pages"
            )
        with ExitStack() as stack:
            if allow_nonatomic is True:
                if not callable(checkpoint):
                    raise KnowledgeCapabilityUnavailable(
                        "Guarded updates require a durable checkpoint callback"
                    )
                guard = before_write if before_write is not None else self.authorize
                if not callable(guard):
                    raise KnowledgeCapabilityUnavailable(
                        "Guarded updates require a callable pre-write guard"
                    )

                def refuse_before_write():
                    try:
                        checkpoint(
                            {
                                "operation": "update_page_aborted",
                                "reason": "revalidation_failed",
                                "remote_name": name,
                            }
                        )
                    except Exception:
                        raise KnowledgeUpdateOutcomeUnknown(
                            "Pre-write abort persistence is unknown; never automatically replay the intent"
                        ) from None
                    raise KnowledgePreWriteRefused(
                        "Current revalidation refused the update; no PATCH was sent"
                    ) from None

                patch_once = stack.enter_context(self._single_patch_transport())
                checkpoint(
                    {
                        "operation": "update_page_intent",
                        "name": name,
                        "patch": deepcopy(selected),
                        "update_mask": list(mask),
                        "baseline": deepcopy(reviewed),
                    }
                )
            remote = (
                self._call("GET", name, _on_authorization_failure=refuse_before_write)
                if allow_nonatomic is True
                else self.get_page(name)
            )
            if remote.get("name") != name or any(
                field not in remote or remote[field] != reviewed[field] for field in selected
            ):
                if allow_nonatomic is True:
                    checkpoint(
                        {"operation": "update_page_aborted", "reason": "drift", "remote_name": name}
                    )
                raise KnowledgeDriftError(
                    "Remote Page identity or owned fields changed; review a new publication plan"
                )
            if allow_nonatomic is not True:
                raise KnowledgeCapabilityUnavailable(
                    "conditional_update: no verified atomic Page write precondition"
                )
            try:
                guard()
            except Exception:
                refuse_before_write()
            acknowledged = patch_once(name, selected, mask)
            try:
                checkpoint(
                    {"operation": "update_page_ack", "page": deepcopy(acknowledged), "name": name}
                )
            except Exception:
                raise KnowledgeUpdateOutcomeUnknown(
                    "PATCH was accepted but ACK persistence is unknown; never replay"
                ) from None
            expected = deepcopy(selected)
            if "synonyms" in expected:
                # Documented server normalization, not reverse composition.
                expected["synonyms"] = sorted({value.strip() for value in expected["synonyms"]})
            for attempt in range(self.max_attempts):
                try:
                    observed = self.get_page(name)
                except Exception:
                    # Includes post-ACK authorization refusal: retain the ACK,
                    # never emit a pre-write abort or expose raw auth errors.
                    pass
                else:
                    if observed.get("name") != name:
                        raise KnowledgeDriftError(
                            "Page identity changed after PATCH acknowledgment; never replay the update"
                        )
                    if all(
                        field in observed and observed[field] == value
                        for field, value in expected.items()
                    ):
                        checkpoint(
                            {
                                "operation": "update_page_observed",
                                "name": name,
                                "page": deepcopy(observed),
                                "observation": "observed",
                                "conditional_write": False,
                            }
                        )
                        return observed
                    if any(
                        field in observed
                        and observed[field] != reviewed[field]
                        and observed[field] != value
                        for field, value in expected.items()
                    ):
                        raise KnowledgeDriftError(
                            "Owned fields changed after PATCH acknowledgment; review external drift"
                        )
                if attempt + 1 < self.max_attempts:
                    self.sleep(min(2**attempt, 4))
            raise KnowledgeObservationError(
                "PATCH acknowledged but selected fields remain unverified; use read-only recovery"
            ) from None

    def get_link(self, name: str) -> dict[str, Any]:
        # NOT_FOUND also means unresolved target; propagate without deleting state.
        return self._call("GET", _resource(name, _LINK))

    def create_link(
        self, parent: str, link: Mapping[str, Any], *, checkpoint: Checkpoint | None = None
    ) -> dict[str, Any]:
        _resource(parent, _PARENT)
        if set(link) != LINK_FIELDS or any(
            not isinstance(value, str) or not value for value in link.values()
        ):
            raise ValueError("Link create requires explicit type, scope and target")
        # Scope/identifier semantics for ACCOUNT_USER are not verified.
        if link["asset_type"] not in {
            "ASSET_TYPE_UC_TABLE",
            "ASSET_TYPE_WORKSPACE_DASHBOARD",
            "ASSET_TYPE_WORKSPACE_GENIE_AGENT",
            "ASSET_TYPE_WORKSPACE_NOTEBOOK",
            "ASSET_TYPE_WORKSPACE_APP",
            "ASSET_TYPE_WORKSPACE_DBSQL_QUERY",
            "ASSET_TYPE_ACCOUNT_PAGE",
            "ASSET_TYPE_EXTERNAL_URL",
        }:
            raise KnowledgeCapabilityUnavailable("Asset type has no verified target contract")
        result = self._call("POST", parent + "/asset-links", body=deepcopy(dict(link)))
        _resource(result.get("name"), re.escape(parent) + rf"/asset-links/{_UUID}")
        if checkpoint:
            checkpoint(
                {"operation": "create_link", "link": deepcopy(result), "ownership": "unknown"}
            )
        return result

    def delete_link(
        self,
        name: str,
        *,
        owned_link: Mapping[str, Any] | None = None,
        checkpoint: Checkpoint | None = None,
    ) -> dict[str, Any]:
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
        if (
            owned_link is None
            or owned_link.get("ownership") != "owned"
            or not required <= owned_link.keys()
            or owned_link.get("name") != name
            or not owned_link.get("create_time")
            or checkpoint is None
        ):
            raise KnowledgeCapabilityUnavailable(
                "Link deletion requires a durable owned identity and checkpoint"
            )
        remote = self.get_link(name)
        if any(remote.get(field) != owned_link[field] for field in required):
            raise KnowledgeDriftError("Owned link identity changed; deletion refused")
        checkpoint({"operation": "delete_link", "name": name, "status": "delete_intent"})
        self._call("DELETE", name)
        result = {
            "operation": "delete_link",
            "name": name,
            "status": "delete_acknowledged",
            "observation": "unverified",
        }
        checkpoint(deepcopy(result))
        return result

    def delete_page(self, name: str) -> None:
        _resource(name, _PAGE)
        raise KnowledgeCapabilityUnavailable(
            "Page deletion requires verified ownership and concurrency policy"
        )
