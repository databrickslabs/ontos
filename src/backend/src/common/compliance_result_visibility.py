"""Which stored compliance results a viewer may see.

A run stores a result per entity it evaluated, with the entity's name and the
reason it passed or failed. A user-started run reads Unity Catalog as that
user, and a scheduled run as the app, so the stored results can name Unity
Catalog objects the viewer has no grant on. The result routes keep only the
results the viewer can read, checked at read time with the viewer's own token:

- a table or view: listed by ``tables.list`` of its schema;
- a schema: listed by ``schemas.list`` of its catalog;
- a catalog: listed by ``catalogs.list``;
- a function or volume: listed by ``functions.list`` / ``volumes.list`` of its schema.

Each listing is made once per request (``tables.list`` once per schema, not per
table), and a listing that fails, or a viewer without a token, hides that part:
the check fails closed.

Results on app entities are checked with the read rule of the entity's own
by-id route (``AppEntityReadChecks``, #1528 / #1639):

- a data product: ``GET /data-products/{id}`` (``_caller_can_read_product``:
  published, data-products admin, owner, or pending reviewer), batched as
  search does (``readable_product_ids``);
- a data contract: ``GET /data-contracts/{id}`` (``readable_contracts``:
  published, data-contracts admin, or elevated for its version family; never
  another user's personal draft);
- a domain or a review: read access to data-domains / data-asset-reviews, as
  their list and by-id routes check nothing more (the row is not looked up).

Compliance admins (Data Governance Officers and Admins by default) see every
app-entity result. For everyone else, a result on a product or contract that
no longer exists, or of a type without a read rule, is hidden (fails closed).
"""

from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple, TypeVar

from src.common.logging import get_logger

logger = get_logger(__name__)

UC_RESULT_TYPES = ('catalog', 'schema', 'table', 'view', 'function', 'volume')

T = TypeVar('T')


# Products or contracts read per query by ``AppEntityReadChecks``
BATCH_SIZE = 1000

# Feature of each app entity type a run stores results for
# (``compliance_entities.APP_ENTITY_FEATURES``)
_PRODUCT, _CONTRACT = 'data_product', 'data_contract'


class AppEntityReadChecks:
    """Whether the viewer can read the app entity of a stored result (see the
    module docstring). Products and contracts are read in batches
    (``prepare``) and each id is checked once per instance. Fails closed."""

    def __init__(
        self, db: Any, user: Any, *, sees_all: bool, readable_features: Set[str],
        admin_features: Set[str], contracts_manager: Any = None,
        notifications_manager: Any = None,
    ):
        self._db = db
        self._user = user
        self._sees_all = sees_all
        self._readable_features = set(readable_features)
        self._admin_features = set(admin_features)
        self._contracts_manager = contracts_manager
        self._notifications_manager = notifications_manager
        self._checked: Dict[str, Set[str]] = {_PRODUCT: set(), _CONTRACT: set()}
        self._readable: Dict[str, Set[str]] = {_PRODUCT: set(), _CONTRACT: set()}

    @property
    def sees_all(self) -> bool:
        """True for a compliance admin: no app-entity result is hidden."""
        return self._sees_all

    def always_visible_types(self) -> Tuple[str, ...]:
        """App-entity types whose every result the viewer sees: those of the
        features they read with no per-row rule (domains, reviews) or administer."""
        from src.common.compliance_entities import APP_ENTITY_FEATURES

        return tuple(sorted(
            t for t, f in APP_ENTITY_FEATURES.items()
            if f in self._readable_features
            and (t not in self._checked or f in self._admin_features)
        ))

    def _needs_row_check(self, object_type: Optional[str]) -> bool:
        from src.common.compliance_entities import APP_ENTITY_FEATURES

        return (
            object_type in self._checked
            and APP_ENTITY_FEATURES[object_type] in self._readable_features
            and APP_ENTITY_FEATURES[object_type] not in self._admin_features
        )

    def prepare(self, pairs: Iterable[Tuple[Optional[str], Optional[str]]]) -> None:
        """Check the products and contracts among ``(object_type, object_id)`` in
        one batch per type, so ``can_read`` needn't query per result."""
        if self._sees_all:
            return
        wanted: Dict[str, Set[str]] = {_PRODUCT: set(), _CONTRACT: set()}
        for object_type, object_id in pairs:
            if self._needs_row_check(object_type) and object_id:
                if str(object_id) not in self._checked[object_type]:
                    wanted[object_type].add(str(object_id))
        for object_type, ids in wanted.items():
            if ids:
                self._check_batch(object_type, sorted(ids))

    def _check_batch(self, object_type: str, ids: List[str]) -> None:
        # In chunks: one IN (...) per chunk stays under the bind-parameter limits
        for start in range(0, len(ids), BATCH_SIZE):
            self._check_chunk(object_type, ids[start:start + BATCH_SIZE])

    def _check_chunk(self, object_type: str, ids: List[str]) -> None:
        from src.common.search_entity_visibility import (
            readable_contract_ids, readable_product_ids,
        )

        readable: Set[str] = set()
        try:
            # In a savepoint: a failed query must not abort the request's transaction
            with self._db.begin_nested():
                if object_type == _PRODUCT:
                    readable = readable_product_ids(
                        self._db, ids, self._user, self._notifications_manager,
                    )
                elif self._contracts_manager is not None:
                    readable = readable_contract_ids(
                        self._db, ids, self._user, self._contracts_manager,
                    )
                else:
                    logger.warning("No contracts manager; hiding contract results")
        except Exception:
            logger.exception("Read check of %s results failed; hiding them", object_type)
            readable = set()
        self._checked[object_type].update(ids)
        self._readable[object_type].update(str(i) for i in readable)

    def can_read(self, object_type: Optional[str], object_id: Optional[str]) -> bool:
        """True for an app-entity result the viewer may see."""
        from src.common.compliance_entities import APP_ENTITY_FEATURES

        if self._sees_all:
            return True
        feature = APP_ENTITY_FEATURES.get(object_type or '')
        if feature is None or feature not in self._readable_features:
            return False
        if object_type not in self._checked or feature in self._admin_features:
            return True  # a domain or a review, or an admin of the feature
        if not object_id:
            return False
        if str(object_id) not in self._checked[object_type]:
            self._check_batch(object_type, [str(object_id)])
        return str(object_id) in self._readable[object_type]


class ViewerReadChecks:
    """Whether the viewer can read the object of a stored result: a Unity Catalog
    object with their own token, an app entity with ``app`` (without it, no
    app-entity result is shown).

    ``client_factory`` gives the viewer's workspace client (see
    ``viewer_read_checks``); it is called once, on the first UC result.
    """

    def __init__(
        self, client_factory: Callable[[], Any], app: Optional[AppEntityReadChecks] = None,
    ):
        self._factory = client_factory
        self._app = app
        self._client: Any = None
        self._client_failed = False
        self._listed: Dict[Tuple[str, ...], Set[str]] = {}

    def _ws(self) -> Any:
        if self._client is None and not self._client_failed:
            try:
                self._client = self._factory()
            except Exception as e:
                # No token, or no client: no UC result is shown (fails closed)
                logger.info("Viewer's workspace client unavailable; hiding UC results: %s", e)
                self._client_failed = True
        return self._client

    def _names(self, key: Tuple[str, ...], list_names: Callable[[Any], Iterable[Any]]) -> Set[str]:
        """Lowercased names of one listing, made once per instance."""
        if key not in self._listed:
            names: Set[str] = set()
            ws = self._ws()
            if ws is not None:
                try:
                    names = {str(getattr(o, 'name', '') or '').lower() for o in list_names(ws)}
                except Exception as e:
                    logger.info("Viewer can't list %s; hiding its results: %s", '.'.join(key), e)
            self._listed[key] = names
        return self._listed[key]

    def hideable_types(self) -> Tuple[Optional[Tuple[str, ...]], Tuple[str, ...]]:
        """``(only, except_)``: the result types a result can be hidden for, as
        ``ComplianceResultRepository.typed_result_rows`` filters them. The UC types
        for a viewer who sees every app entity; else every type (None) but the
        app-entity types the viewer always sees, so the counts don't read their rows."""
        if self._app is None:
            return None, ()
        if self._app.sees_all:
            return UC_RESULT_TYPES, ()
        return None, self._app.always_visible_types()

    def prepare(self, pairs: Iterable[Tuple[Optional[str], Optional[str]]]) -> None:
        """Batch the app-entity checks of ``(object_type, object_id)`` pairs."""
        if self._app is not None:
            self._app.prepare(pairs)

    def can_read(self, object_type: Optional[str], object_id: Optional[str]) -> bool:
        """True for a result the viewer may see."""
        if object_type not in UC_RESULT_TYPES:
            return self._app is not None and self._app.can_read(object_type, object_id)
        parts = str(object_id or '').split('.')
        if object_type == 'catalog':
            return len(parts) == 1 and parts[0].lower() in self._names(
                ('catalogs',), lambda ws: ws.catalogs.list(),
            )
        if object_type == 'schema':
            if len(parts) != 2:
                return False
            catalog, schema = parts
            return schema.lower() in self._names(
                ('schemas', catalog.lower()), lambda ws: ws.schemas.list(catalog_name=catalog),
            )
        if len(parts) != 3:
            return False
        catalog, schema, name = parts
        if object_type in ('table', 'view'):
            key, lister = 'tables', (lambda ws: ws.tables.list(
                catalog_name=catalog, schema_name=schema))
        elif object_type == 'function':
            key, lister = 'functions', (lambda ws: ws.functions.list(
                catalog_name=catalog, schema_name=schema))
        else:
            key, lister = 'volumes', (lambda ws: ws.volumes.list(
                catalog_name=catalog, schema_name=schema))
        return name.lower() in self._names((key, catalog.lower(), schema.lower()), lister)


def visible_results(
    results: List[T], checks: ViewerReadChecks,
    key: Callable[[T], Tuple[Optional[str], Optional[str]]] = (
        lambda r: (getattr(r, 'object_type', None), getattr(r, 'object_id', None))
    ),
) -> Tuple[List[T], int]:
    """The results the viewer can read, and how many were left out."""
    shown = [r for r in results if checks.can_read(*key(r))]
    return shown, len(results) - len(shown)


# A stored result as ``ComplianceResultRepository.typed_result_rows`` reads it:
# (run_id, object_type, object_id, passed, not_evaluated)
ResultRow = Tuple[str, str, str, bool, bool]


def result_outcome(passed: bool, not_evaluated: bool) -> str:
    """'passed', 'failed' or 'not_evaluated' (stored as not passed, not a failure)."""
    if passed:
        return 'passed'
    return 'not_evaluated' if not_evaluated else 'failed'


def hidden_result_tallies(
    rows: Iterable[ResultRow], checks: ViewerReadChecks,
) -> Dict[str, Dict[str, int]]:
    """Per run id, the results the viewer can't read, by outcome (``result_outcome``).
    Runs without a hidden result are left out."""
    rows = list(rows)
    checks.prepare((object_type, object_id) for _, object_type, object_id, _, _ in rows)
    tallies: Dict[str, Dict[str, int]] = {}
    for run_id, object_type, object_id, passed, not_evaluated in rows:
        if checks.can_read(object_type, object_id):
            continue
        per_run = tallies.setdefault(run_id, {'passed': 0, 'failed': 0, 'not_evaluated': 0})
        per_run[result_outcome(passed, not_evaluated)] += 1
    return tallies


def app_entity_read_checks(request: Any, db: Any, user: Any, auth_manager: Any) -> AppEntityReadChecks:
    """App-entity read checks for the requesting user: their feature levels are
    resolved as ``PermissionChecker`` resolves them; any failure denies."""
    from src.common.authorization import effective_permissions_for_request
    from src.common.compliance_entities import APP_ENTITY_FEATURES
    from src.common.features import FeatureAccessLevel

    effective: Dict[str, Any] = {}
    try:
        effective = effective_permissions_for_request(
            request, getattr(user, 'email', None), getattr(user, 'groups', None) or [],
            auth_manager, user_username=getattr(user, 'username', None),
        )
    except Exception:
        logger.exception("Permission resolution failed; hiding app-entity results")

    def has(feature: str, level: Any) -> bool:
        try:
            return bool(effective) and auth_manager.has_permission(effective, feature, level)
        except Exception:
            logger.exception("Permission check failed for %s; denying", feature)
            return False

    features = set(APP_ENTITY_FEATURES.values())
    state = getattr(getattr(request, 'app', None), 'state', None)
    return AppEntityReadChecks(
        db, user,
        sees_all=has('compliance', FeatureAccessLevel.ADMIN),
        readable_features={f for f in features if has(f, FeatureAccessLevel.READ_ONLY)},
        admin_features={f for f in features if has(f, FeatureAccessLevel.ADMIN)},
        contracts_manager=getattr(state, 'data_contracts_manager', None),
        notifications_manager=getattr(state, 'notifications_manager', None),
    )


def viewer_read_checks(
    request: Any, db: Any = None, user: Any = None, auth_manager: Any = None,
) -> ViewerReadChecks:
    """Read checks with the requesting user's own token (``RunIdentity.for_request``)
    for UC results, and their app read rules for app-entity results (without
    ``db``, ``user`` and ``auth_manager``, no app-entity result is shown)."""
    from src.common.run_identity import RunIdentity

    app = (
        app_entity_read_checks(request, db, user, auth_manager)
        if db is not None and user is not None and auth_manager is not None else None
    )
    return ViewerReadChecks(RunIdentity.for_request(request).workspace_client, app)
