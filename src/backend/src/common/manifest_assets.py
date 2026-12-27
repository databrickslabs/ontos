"""Unity Catalog asset digests for the manifest evidence (PRD #997, slice S3).

One entry per output port, from ``WorkspaceClient.tables.get`` with the app service
principal: no SQL warehouse, no table data. For a Unity Catalog table or view the entry
pins the ``table_id``, the ``table_type``, the Delta ``lastUpdateVersion`` and
``lastCommitTimestamp``, a digest of the physical schema (column name, type and
nullability in position order) and, for a view, a digest of its definition.

``status`` says what the entry is:

- ``digested``: looked up; ``verifiable`` is true.
- ``unavailable``: a Unity Catalog asset the lookup failed for (``reason``:
  ``permission_denied``, ``not_found``, ``workspace_client_unavailable`` or
  ``lookup_failed``).
- ``reference``: not a Unity Catalog table or view (a topic, a path, an API, or a name
  that isn't ``catalog.schema.table``), recorded by reference.

The physical schema digest is an integrity signal ("did the table change since the seal?"),
not a contract-vs-catalog comparison; ``contract_drift`` stays ``not_evaluated`` until the
contract drift analysis (#736) is available.
"""
from typing import Any, Callable, Dict, Iterable, List, Optional

from databricks.sdk.errors import NotFound, PermissionDenied

from src.common.logging import get_logger
from src.common.manifest_envelope import hash_object

logger = get_logger(__name__)

# Port ``assetType`` values that name a Unity Catalog table or view ('' = not stated)
UC_ASSET_TYPES = frozenset({'', 'table', 'view', 'materialized_view', 'streaming_table'})
VERSION_PROPERTY = 'delta.lastUpdateVersion'
TIMESTAMP_PROPERTY = 'delta.lastCommitTimestamp'


def uc_full_name(identifier: Optional[str]) -> Optional[str]:
    """``catalog.schema.table`` from a port's asset identifier; None when it isn't one."""
    parts = [p.strip().strip('`') for p in (identifier or '').split('.')]
    return '.'.join(parts) if len(parts) == 3 and all(parts) else None


def _int_or_none(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _delta_properties(info: Any) -> Dict[str, Any]:
    """The Delta properties of a ``TableInfo``: its table properties, then the runtime ones."""
    props: Dict[str, Any] = dict(getattr(info, 'properties', None) or {})
    runtime = getattr(info, 'delta_runtime_properties_kvpairs', None)
    props.update(getattr(runtime, 'delta_runtime_properties', None) or {})
    return props


def physical_schema_digest(columns: Iterable[Any]) -> str:
    """Digest of (name, type, nullable) per column in position order."""
    ordered = sorted(
        enumerate(columns), key=lambda item: (getattr(item[1], 'position', None) is None,
                                              getattr(item[1], 'position', None) or 0, item[0]))
    return hash_object([
        {'name': c.name, 'type': c.type_text,
         'nullable': None if c.nullable is None else bool(c.nullable)}
        for _, c in ordered
    ])


class UnityCatalogAssetDigester:
    """Digests output port assets; ``workspace_client_factory`` returns the app's client."""

    def __init__(self, workspace_client_factory: Optional[Callable[[], Any]] = None):
        self._factory = workspace_client_factory
        self._client: Any = None

    def _workspace(self) -> Any:
        if self._client is None and self._factory is not None:
            self._client = self._factory()
        return self._client

    def digest(
        self, port: str, asset_type: Optional[str], asset_identifier: Optional[str]
    ) -> Dict[str, Any]:
        entry: Dict[str, Any] = {
            'port': port or '', 'asset_identifier': asset_identifier or '',
            'asset_type': asset_type or '',
        }
        full_name = uc_full_name(asset_identifier)
        if full_name is None or (asset_type or '').lower() not in UC_ASSET_TYPES:
            return {**entry, 'verifiable': False, 'status': 'reference'}
        try:
            client = self._workspace()
            if client is None:
                return self._unavailable(entry, 'workspace_client_unavailable')
            info = client.tables.get(full_name, include_delta_metadata=True)
        except PermissionDenied:
            return self._unavailable(entry, 'permission_denied')
        except NotFound:
            return self._unavailable(entry, 'not_found')
        except Exception as e:  # SDK, network or auth failures: recorded, never raised
            logger.warning('Asset digest lookup failed for %s: %s', full_name, type(e).__name__)
            return self._unavailable(entry, 'lookup_failed')

        props = _delta_properties(info)
        table_type = getattr(info.table_type, 'value', info.table_type)
        digest = {
            **entry, 'verifiable': True, 'status': 'digested',
            'table_id': info.table_id,
            'table_type': table_type,
            'delta_last_update_version': _int_or_none(props.get(VERSION_PROPERTY)),
            'delta_last_commit_timestamp': (
                None if props.get(TIMESTAMP_PROPERTY) is None
                else str(props[TIMESTAMP_PROPERTY])),
            'schema_digest': physical_schema_digest(info.columns or []),
            'contract_drift': 'not_evaluated',
        }
        if info.view_definition:
            digest['view_definition_digest'] = hash_object(info.view_definition)
        return digest

    @staticmethod
    def _unavailable(entry: Dict[str, Any], reason: str) -> Dict[str, Any]:
        return {**entry, 'verifiable': False, 'status': 'unavailable', 'reason': reason}

    def digest_ports(self, ports: Iterable[Any]) -> List[Dict[str, Any]]:
        return [self.digest(p.name, p.assetType, p.assetIdentifier) for p in ports or []]


DATA_FIELDS = ('table_id', 'delta_last_update_version', 'delta_last_commit_timestamp')
SCHEMA_FIELDS = ('schema_digest', 'view_definition_digest')


def compare_assets(
    sealed: List[Dict[str, Any]], current: Callable[[Dict[str, Any]], Dict[str, Any]]
) -> Dict[str, Any]:
    """Live drift of the sealed ``digested`` assets against ``current(entry)`` (a fresh digest).

    ``data_drift``: the table was recreated (new ``table_id``) or its Delta version or last
    commit moved. ``schema_drift``: the physical schema (or a view's definition) differs.
    Each lists ``{port, asset_identifier, reason}``; an asset that can't be read now is in
    ``unavailable`` and counts as neither; ``changed`` is None when nothing could be
    compared (no asset digested at the seal, or none readable now).
    """
    data: List[Dict[str, Any]] = []
    schema: List[Dict[str, Any]] = []
    unavailable: List[Dict[str, Any]] = []
    for was in sealed:
        if was.get('status') != 'digested':
            continue
        ref = {'port': was['port'], 'asset_identifier': was['asset_identifier']}
        now = current(was)
        if now.get('status') != 'digested':
            unavailable.append({**ref, 'reason': now.get('reason') or 'unavailable'})
            continue
        if now['table_id'] != was.get('table_id'):
            data.append({**ref, 'reason': 'table_recreated'})
        elif any(now.get(f) != was.get(f) for f in DATA_FIELDS):
            data.append({**ref, 'reason': 'data_changed'})
        if any(now.get(f) != was.get(f) for f in SCHEMA_FIELDS):
            schema.append({**ref, 'reason': 'schema_changed'})
    # Only assets digested at the seal and readable now are compared: with none, None
    compared = sum(1 for a in sealed if a.get('status') == 'digested') - len(unavailable)
    return {
        'data_drift': {'changed': bool(data) if compared else None, 'assets': data},
        'schema_drift': {'changed': bool(schema) if compared else None, 'assets': schema},
        'unavailable': unavailable,
    }
