"""
Open Data Fabric (ODF) connector - EXPERIMENTAL, read-only.

Registers one ``did:odf`` dataset per connection as an ``ODF Dataset`` asset. The
connection points at a dataset's repository layout served over HTTP(S)
(``<url>/refs/head`` holds the head hash, ``<url>/blocks/<hash>`` the raw block
objects). Every block hash is validated in Python (SHA3-256 multihash) before
anything is mapped; see ``odf_chain`` for what that does and does not prove.

Off by default: the connector is only registered when ``ODF_ADAPTER_ENABLED`` is
set. It never writes to the repository.
"""

from __future__ import annotations

import ipaddress
import socket
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlsplit

import httpx
from pydantic import Field

from src.common.logging import get_logger
from src.connectors.base import (
    AssetConnector,
    ConnectorCapabilities,
    ConnectorConfig,
    ConnectorConnectionError,
    ConnectorError,
    ListAssetsOptions,
)
from src.connectors.odf_chain import (
    DEFAULT_MAX_BLOCKS,
    OdfChainError,
    OdfDatasetSummary,
    summarize,
    validate_chain,
)
from src.models.assets import (
    AssetInfo,
    AssetMetadata,
    AssetValidationResult,
    UnifiedAssetType,
)

logger = get_logger(__name__)

ODF_PLATFORM = "Open Data Fabric"
MAX_BLOCK_BYTES = 1024 * 1024


class OdfConnectorConfig(ConnectorConfig):
    """Connection settings: the dataset repository layout URL."""

    repository_url: Optional[str] = Field(
        None, description="Base URL of the dataset repository (serves refs/head and blocks/)"
    )
    max_blocks: int = Field(DEFAULT_MAX_BLOCKS, ge=1, le=100000)

    model_config = {"from_attributes": True}


_NAT64_PREFIX = 0x0064FF9B << 96 >> 32  # 64:ff9b::/96 (well-known NAT64), upper 96 bits


def _embedded_ipv4(ip: "ipaddress.IPv6Address") -> list:
    """IPv4 addresses an IPv6 address carries: IPv4-mapped (::ffff:a.b.c.d),
    IPv4-compatible (::a.b.c.d, ::/96 without :: and ::1), NAT64 (64:ff9b::/96),
    6to4 (2002::/16) and Teredo (server and client)."""
    found = []
    value = int(ip)
    if ip.ipv4_mapped is not None:
        found.append(ip.ipv4_mapped)
    elif 2 <= value < 2**32:
        found.append(ipaddress.IPv4Address(value))
    elif value >> 32 == _NAT64_PREFIX:
        found.append(ipaddress.IPv4Address(value & 0xFFFFFFFF))
    if ip.sixtofour is not None:
        found.append(ip.sixtofour)
    if ip.teredo is not None:
        found.extend(ip.teredo)
    return found


def is_blocked_address(ip: "ipaddress.IPv4Address | ipaddress.IPv6Address") -> bool:
    """Link-local (cloud metadata, 169.254.0.0/16 and fe80::/10), unspecified and
    multicast addresses. An IPv6 address that carries an IPv4 one (mapped,
    compatible, NAT64, 6to4, Teredo) is also blocked when that IPv4 is. Loopback,
    private, reserved and broadcast addresses are allowed."""
    if ip.is_link_local or ip.is_unspecified or ip.is_multicast:
        return True
    if isinstance(ip, ipaddress.IPv6Address):
        return any(is_blocked_address(v4) for v4 in _embedded_ipv4(ip))
    return False


def _resolved_addresses(host: str, port: Optional[int]) -> list:
    """Addresses the host resolves to; an empty list when it does not resolve."""
    try:
        infos = socket.getaddrinfo(host, port or 443, type=socket.SOCK_STREAM)
        return [ipaddress.ip_address(i[4][0].split("%", 1)[0]) for i in infos]
    except (OSError, ValueError):
        return []


def validate_repository_url(url: Optional[str]) -> str:
    """Accept http(s) URLs without credentials, query or fragment whose host is
    not an IP literal in a blocked range (link-local, unspecified, multicast,
    including IPv4-mapped IPv6 forms). Host names are NOT resolved here: the
    reader resolves and checks them before every request."""
    if not url:
        raise ConnectorError("odf_repository_url_missing", "odf")
    parts = urlsplit(url.strip())
    host = parts.hostname
    if (
        parts.scheme not in ("http", "https")
        or not host
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        raise ConnectorError("odf_repository_url_invalid", "odf")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None and is_blocked_address(ip):
        raise ConnectorError("odf_repository_url_invalid", "odf")
    return url.strip().rstrip("/")


class OdfRepositoryReader:
    """Reads ``refs/head`` and ``blocks/<hash>`` with GET only. Redirects are not
    followed, responses are size-capped and any failure is a coded error.

    Before every request the host is resolved and the request is refused
    (``odf_repository_unreachable`` if it does not resolve,
    ``odf_repository_url_invalid`` if any resolved address is link-local,
    unspecified or multicast). Remaining gap: the client
    resolves the name again when it connects, so a DNS answer that changes
    between the check and the connection (DNS rebinding) is not caught; private
    ranges are allowed on purpose, since a node may run on an internal network."""

    def __init__(
        self,
        base_url: str,
        timeout: float = 30.0,
        client: Optional[httpx.Client] = None,
    ) -> None:
        self._base = base_url
        self._client = client or httpx.Client(timeout=timeout, follow_redirects=False)

    def _check_host(self) -> None:
        parts = urlsplit(self._base)
        if not parts.hostname:
            raise ConnectorError("odf_repository_url_invalid", "odf")
        addresses = _resolved_addresses(parts.hostname, parts.port)
        if not addresses:
            raise ConnectorConnectionError("odf_repository_unreachable", "odf")
        if any(is_blocked_address(a) for a in addresses):
            raise ConnectorError("odf_repository_url_invalid", "odf")

    def _get(self, path: str) -> bytes:
        self._check_host()
        try:
            with self._client.stream("GET", f"{self._base}/{path}") as resp:
                if resp.status_code == 404:
                    raise ConnectorError("odf_object_not_found", "odf")
                if resp.status_code != 200:
                    raise ConnectorConnectionError("odf_repository_unreachable", "odf")
                body = bytearray()
                for chunk in resp.iter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_BLOCK_BYTES:
                        raise ConnectorError("odf_object_too_large", "odf")
                return bytes(body)
        except httpx.HTTPError as exc:
            logger.warning(f"ODF repository request failed: {type(exc).__name__}")
            raise ConnectorConnectionError("odf_repository_unreachable", "odf") from exc

    def read_head(self) -> str:
        return self._get("refs/head").decode("utf-8", "replace").strip()

    def read_block(self, block_hash: str) -> bytes:
        # The hash comes from the repository; keep it a plain token in the path
        if not block_hash.isalnum():
            raise OdfChainError("odf_block_hash_invalid")
        return self._get(f"blocks/{block_hash}")


class OdfConnector(AssetConnector):
    """Read-only connector for one ODF dataset repository (experimental)."""

    connector_type = "odf"
    display_name = "Open Data Fabric (experimental)"
    description = (
        "Experimental, read-only: registers an ODF dataset (did:odf) and "
        "validates its metadata chain hashes"
    )

    def __init__(
        self,
        config: Optional[OdfConnectorConfig] = None,
        reader_factory: Optional[Callable[[str], OdfRepositoryReader]] = None,
    ) -> None:
        super().__init__(config or OdfConnectorConfig())
        self._reader_factory = reader_factory or (
            lambda url: OdfRepositoryReader(url, timeout=float(self._config.timeout_seconds))
        )

    def _get_capabilities(self) -> ConnectorCapabilities:
        return ConnectorCapabilities(
            can_list_assets=True,
            can_get_metadata=True,
            can_validate_exists=True,
            can_get_schema=False,
            can_get_sample_data=False,
            can_get_lineage=False,  # next slice
            supported_asset_types=[UnifiedAssetType.ODF_DATASET],
        )

    @property
    def is_available(self) -> bool:
        return bool(self._config.enabled and getattr(self._config, "repository_url", None))

    # -- reading -------------------------------------------------------------

    def _load(self) -> OdfDatasetSummary:
        cfg = self._config
        url = validate_repository_url(getattr(cfg, "repository_url", None))
        reader = self._reader_factory(url)
        try:
            chain = validate_chain(
                reader.read_head(),
                reader.read_block,
                max_blocks=getattr(cfg, "max_blocks", DEFAULT_MAX_BLOCKS),
            )
        except OdfChainError as exc:
            raise ConnectorError(exc.code, "odf") from exc
        return summarize(chain)

    def _repository_url(self) -> str:
        return validate_repository_url(getattr(self._config, "repository_url", None))

    @staticmethod
    def _info(summary: OdfDatasetSummary, url: str) -> AssetInfo:
        return AssetInfo(
            identifier=summary.dataset_id,
            name=summary.dataset_id,
            asset_type=UnifiedAssetType.ODF_DATASET,
            connector_type="odf",
            description=summary.description,
            path=url,
        )

    def list_assets(self, options: Optional[ListAssetsOptions] = None) -> List[AssetInfo]:
        summary = self._load()
        info = self._info(summary, self._repository_url())
        if options and options.asset_types and info.asset_type not in options.asset_types:
            return []
        if options and options.search_term:
            term = options.search_term.lower()
            haystack = f"{info.name} {info.description or ''}".lower()
            if term not in haystack:
                return []
        return [info]

    def get_asset_metadata(self, identifier: str) -> Optional[AssetMetadata]:
        summary = self._load()
        if identifier != summary.dataset_id:
            return None
        url = self._repository_url()
        odf: Dict[str, Any] = {
            "dataset_id": summary.dataset_id,
            "kind": summary.kind,
            "head": summary.head,
            "head_sequence_number": summary.head_sequence_number,
            "block_count": summary.block_count,
            "hash_algorithm": "sha3-256",
            "chain_validated": True,
            "created_at": summary.created_at,
            "last_updated_at": summary.last_updated_at,
            "experimental": True,
        }
        if summary.license:
            odf["license"] = summary.license
        if summary.watermark:
            odf["watermark"] = summary.watermark
        return AssetMetadata(
            identifier=summary.dataset_id,
            name=summary.dataset_id,
            asset_type=UnifiedAssetType.ODF_DATASET,
            connector_type="odf",
            description=summary.description,
            path=url,
            location=url,
            tags={k: "" for k in summary.keywords},
            properties={"platform": ODF_PLATFORM, "odf": odf},
            created_at=_parse_time(summary.created_at),
            updated_at=_parse_time(summary.last_updated_at),
        )

    def validate_asset_exists(self, identifier: str) -> AssetValidationResult:
        try:
            summary = self._load()
        except ConnectorError as exc:
            logger.info(f"ODF validation failed: {exc}")
            return AssetValidationResult(
                identifier=identifier, exists=False, validated=False,
                message=_code_of(exc),
            )
        exists = identifier == summary.dataset_id
        return AssetValidationResult(
            identifier=identifier,
            exists=exists,
            asset_type=UnifiedAssetType.ODF_DATASET if exists else None,
            message=None if exists else "odf_dataset_id_mismatch",
        )

    def health_check(self) -> Dict[str, Any]:
        result = super().health_check()
        try:
            summary = self._load()
            result.update(healthy=True, head=summary.head, blocks=summary.block_count)
        except ConnectorError as exc:
            result.update(healthy=False, error=_code_of(exc))
        return result


def _code_of(exc: ConnectorError) -> str:
    """The stable code carried by a ConnectorError (``[odf] <code>``)."""
    return str(exc).split("] ", 1)[-1]


def _parse_time(value: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
