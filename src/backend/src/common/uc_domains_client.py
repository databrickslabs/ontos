"""
Unity Catalog Domains client.

A thin, testable wrapper over the Databricks SDK's ``w.domains`` (``DomainsAPI``,
UC Discovery/Business Domains) and ``w.tag_policies`` so managers don't touch the
SDK directly and unit tests can mock a single seam.

Key UC facts this wrapper encodes (checked live on SDK 0.176, #2180):
- Domains are **account-scoped** and require the ``MANAGE DISCOVER`` permission.
- ``list_domains`` returns a flat list; hierarchy is expressed via
  ``parent_domain_id``. UC nests domains up to **five levels** (a root plus four
  levels of subdomains).
- ``Domain.tag_key`` is **required** on create and **immutable**. It is the governed
  tag UC uses to mark securable membership in the domain. A subdomain's key must be
  ``{parent tag}/{name}`` (a top-level key cannot contain ``/``), so the Ontos name of
  a domain is the last segment of its tag key.
- Every domain, root or sub, needs a **tag policy** with its exact key before it can
  be created (``NotFound: Tag policy with name <key> not found``). Each policy counts
  toward the account's tag policy limit.
- The SDK puts the tag key into the tag policy URL without encoding it, so a key with
  ``/`` must be sent with the ``/`` percent-encoded.
"""

from dataclasses import dataclass
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from src.common.logging import get_logger
from src.models.domain_sync import sync_message

logger = get_logger(__name__)

# UC nests domains up to five levels: a root and four levels of subdomains.
MAX_DOMAIN_DEPTH = 5
# Separates the levels of a subdomain's tag key: ``Finance/Tax``.
TAG_KEY_SEPARATOR = "/"
# The default domain UC creates in every account. It cannot be renamed, deleted,
# set to draft or given subdomains.
GENERAL_DOMAIN_TAG_KEY = "system.general_domain"


def tag_key_leaf(tag_key: Optional[str]) -> str:
    """Last segment of a tag key: the display name of the domain (``Finance/Tax`` -> ``Tax``)."""
    return (tag_key or "").rsplit(TAG_KEY_SEPARATOR, 1)[-1]


def tag_key_depth(tag_key: Optional[str]) -> int:
    """UC level of a domain from its tag key: 1 for a root, ``Finance/Tax`` is 2."""
    return (tag_key or "").count(TAG_KEY_SEPARATOR) + 1


def child_tag_key(parent_tag_key: Optional[str], name: str) -> str:
    """Tag key of a domain: its name at the top level, ``{parent}/{name}`` below."""
    return f"{parent_tag_key}{TAG_KEY_SEPARATOR}{name}" if parent_tag_key else name


def encode_tag_key_for_path(tag_key: str) -> str:
    """Percent-encode a tag key for the tag policy URL path (the SDK adds it as is)."""
    return quote(tag_key, safe="")


class DomainPermissionError(PermissionError):
    """Raised when the caller lacks MANAGE DISCOVER for UC domains."""

    code = "domain_permission_denied"


class UcDomainError(Exception):
    """A UC refusal the sync reports with a code and params (never the raw API text)."""

    def __init__(self, code: str, **params: Any):
        _code, message, self.params = sync_message(code, **params)
        self.code = code
        self.message = message
        super().__init__(code)


@dataclass
class UcDomain:
    """A UC domain, decoupled from the SDK's ``Domain`` type."""

    domain_id: Optional[str]
    name: str
    tag_key: Optional[str] = None
    description: Optional[str] = None
    parent_domain_id: Optional[str] = None

    @property
    def is_subdomain(self) -> bool:
        return bool(self.parent_domain_id)

    @property
    def is_general(self) -> bool:
        """True for the default ``system.general_domain``."""
        return GENERAL_DOMAIN_TAG_KEY in (self.tag_key, self.domain_id)


def _to_uc_domain(sdk_domain) -> UcDomain:
    # ``Domain.name`` is the API resource name (``domains/{domain_id}``), not
    # the human-readable domain label. The label is the last segment of ``tag_key``
    # (``Finance/Tax`` is the subdomain ``Tax``); ``tag_key`` stays whole.
    tag_key = getattr(sdk_domain, "tag_key", None)
    return UcDomain(
        domain_id=getattr(sdk_domain, "domain_id", None),
        name=tag_key_leaf(tag_key),
        tag_key=tag_key,
        description=getattr(sdk_domain, "description", None),
        parent_domain_id=getattr(sdk_domain, "parent_domain_id", None),
    )


class UcDomainsClient:
    """Wrapper over ``workspace_client.domains``.

    Construct with a live ``WorkspaceClient``; all calls translate SDK errors and
    types into this module's plain shapes so callers stay SDK-agnostic.
    """

    def __init__(self, workspace_client):
        if workspace_client is None:
            raise ValueError("UcDomainsClient requires a workspace client")
        self._ws = workspace_client

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    def list_domains(self) -> List[UcDomain]:
        """Return all UC domains (flat). Callers rebuild the tree from
        ``parent_domain_id``."""
        try:
            return [_to_uc_domain(d) for d in self._ws.domains.list_domains()]
        except Exception as exc:  # noqa: BLE001 - re-raised as typed below
            raise self._translate(exc)

    # ------------------------------------------------------------------
    # Tag policies
    # ------------------------------------------------------------------

    def ensure_tag_policy(self, tag_key: str) -> bool:
        """Make sure the tag policy of ``tag_key`` exists; return True if it was created.

        UC refuses to create a domain whose exact tag key has no policy. An existing
        policy is reused. Creating one uses a slot of the account's tag policy limit.
        """
        from databricks.sdk.service.tags import TagPolicy

        try:
            self._ws.tag_policies.get_tag_policy(encode_tag_key_for_path(tag_key))
            return False
        except Exception as exc:  # noqa: BLE001
            if not _is_not_found(exc):
                raise self._translate(exc, tag_key)
        try:
            self._ws.tag_policies.create_tag_policy(TagPolicy(tag_key=tag_key))
            return True
        except Exception as exc:  # noqa: BLE001
            if _is_already_exists(exc):  # created by someone else since the lookup
                return False
            raise self._translate(exc, tag_key)

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    def create_domain(
        self,
        name: str,
        *,
        parent_domain_id: Optional[str] = None,
        description: Optional[str] = None,
        tag_key: Optional[str] = None,
    ) -> UcDomain:
        """Create a UC domain (or subdomain when ``parent_domain_id`` is set).

        ``tag_key`` must be the full key (``{parent tag}/{name}`` for a subdomain) and
        its tag policy must exist (see :meth:`ensure_tag_policy`).
        """
        from databricks.sdk.service.domains import Domain

        key = tag_key or name
        domain = Domain(
            tag_key=key,
            description=description,
            parent_domain_id=parent_domain_id,
        )
        try:
            created = self._ws.domains.create_domain(domain=domain)
            return _to_uc_domain(created)
        except Exception as exc:  # noqa: BLE001
            raise self._translate(exc, key)

    def update_domain(
        self,
        domain_id: str,
        *,
        description: Optional[str] = None,
    ) -> UcDomain:
        """Update the description of an existing UC domain.

        The mask holds only ``description``. ``tag_key`` and ``parent_domain_id`` are
        immutable: UC rejects a mask that names them, so a rename or a move in Ontos is
        never sent (the sync reports it as not propagated).
        """
        from databricks.sdk.service.domains import Domain, FieldMask

        if description is None:
            # Nothing to update; return current state.
            return self.get_domain(domain_id)

        # Domain() requires tag_key even though we don't change it; carry the
        # current value so construction succeeds and the server keeps it.
        current = self.get_domain(domain_id)
        domain = Domain(tag_key=current.tag_key, description=description)
        mask = FieldMask()
        mask.FromJsonString("description")
        try:
            updated = self._ws.domains.update_domain(
                name=f"domains/{domain_id}",
                domain=domain,
                update_mask=mask,
            )
            return _to_uc_domain(updated)
        except Exception as exc:  # noqa: BLE001
            raise self._translate(exc, current.tag_key)

    def get_domain(self, domain_id: str) -> UcDomain:
        try:
            return _to_uc_domain(self._ws.domains.get_domain(name=f"domains/{domain_id}"))
        except Exception as exc:  # noqa: BLE001
            raise self._translate(exc)

    # ------------------------------------------------------------------
    # Error translation
    # ------------------------------------------------------------------

    @staticmethod
    def _translate(exc: Exception, tag_key: Optional[str] = None) -> Exception:
        """Map the recorded UC refusals to coded errors and PermissionDenied to
        DomainPermissionError. Anything else is returned unchanged (callers log it and
        report a generic code, never its text)."""
        name = type(exc).__name__
        msg = str(exc).lower()
        params: Dict[str, Any] = {"tag_key": tag_key or ""}
        if "maximum number of tag policies" in msg:
            return UcDomainError("tag_policy_limit_reached", **params)
        if "tag policy with name" in msg and "not found" in msg:
            return UcDomainError("tag_policy_missing", **params)
        if "must follow the pattern" in msg:
            return UcDomainError("tag_pattern_rejected", **params)
        if "immutable fields" in msg:
            return UcDomainError("tag_key_immutable", **params)
        if name == "PermissionDenied" or "not authorized" in msg:
            return DomainPermissionError(sync_message("domain_permission_denied")[1])
        return exc


def _is_not_found(exc: Exception) -> bool:
    return type(exc).__name__ in ("NotFound", "ResourceDoesNotExist")


def _is_already_exists(exc: Exception) -> bool:
    return type(exc).__name__ in ("AlreadyExists", "ResourceAlreadyExists")
