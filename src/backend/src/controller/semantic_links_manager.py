import threading
from contextlib import contextmanager
from typing import Any, Iterator, List, Optional, Union, TYPE_CHECKING, Dict
from uuid import UUID
from sqlalchemy.orm import Session
from sqlalchemy import text
import re

from src.db_models.semantic_links import EntitySemanticLinkDb
from src.models.semantic_links import EntitySemanticLink, EntitySemanticLinkCreate, MappingStatus
from src.models.metric_views import MetricViewFieldLinks, MetricViewLinks
from src.common.metric_views import metric_view_entity_id
from src.repositories.semantic_links_repository import entity_semantic_links_repo
from src.common.logging import get_logger
from src.controller.change_log_manager import change_log_manager

if TYPE_CHECKING:
    from src.controller.semantic_models_manager import SemanticModelsManager

logger = get_logger(__name__)

_deferred = threading.local()


class DeferredGraphSync:
    """State of a ``deferred_graph_sync`` block: the link changes it persisted,
    as ``(kind, entity_type, entity_id, iri)`` with kind ``add`` / ``remove``."""

    def __init__(self) -> None:
        self.changes: List[tuple] = []


@contextmanager
def deferred_graph_sync() -> Iterator[DeferredGraphSync]:
    """Write links without touching the shared semantic models manager.

    For work on a background thread: the shared manager's Session and RDF graph
    belong to the request handlers. Inside this block a link's rdf_triples row
    is written and committed through the link manager's own Session (as the
    normal path commits it through the shared one), and the in-memory graph is
    left alone; the caller applies ``changes`` to it on the event loop
    (``SemanticModelsManager.apply_semantic_link_changes``).
    """
    previous = getattr(_deferred, "state", None)
    state = DeferredGraphSync()
    _deferred.state = state
    try:
        yield state
    finally:
        _deferred.state = previous


def graph_sync_deferred() -> bool:
    return getattr(_deferred, "state", None) is not None


class SemanticLinksManager:
    def __init__(self, db: Session, semantic_models_manager: Optional['SemanticModelsManager'] = None):
        self._db = db
        self._semantic_models_manager = semantic_models_manager
        # Graph changes of links written with commit=False, applied by apply_graph_changes
        self._pending_graph_changes: List[tuple] = []

    def _models_manager(self):
        """The shared semantic models manager (app state), else None."""
        manager = self._semantic_models_manager
        if manager is None:
            try:
                # Preferred runtime path: retrieve the shared application manager.
                from src.common.app_state import get_app_state_manager
                manager = get_app_state_manager('semantic_models_manager')
            except Exception:
                manager = None
        return manager

    def _log_link_change(self, commit: bool, **entry: Any) -> None:
        """A change-log entry; with ``commit=False`` in a savepoint and not committed."""
        if commit:
            change_log_manager.log_change_with_details(self._db, **entry)
        else:
            with self._db.begin_nested():
                change_log_manager.log_change_with_details(self._db, **entry, commit=False)

    def apply_graph_changes(self) -> None:
        """Apply to the knowledge graph the link changes written with ``commit=False``.

        Call once the caller committed them; a rolled-back caller drops them instead
        (``discard_graph_changes``).
        """
        changes, self._pending_graph_changes = self._pending_graph_changes, []
        for kind, entity_type, entity_id, iri, created_by in changes:
            if kind == 'add':
                self._add_to_graph(entity_type, entity_id, iri, created_by)
            else:
                self._remove_from_graph(entity_type, entity_id, iri)

    def discard_graph_changes(self) -> None:
        """Forget the pending graph changes (the caller rolled the links back)."""
        self._pending_graph_changes = []

    def _resolve_entity_name(self, entity_id: str, entity_type: str) -> Optional[str]:
        """Resolve the readable name for an entity based on its type and ID."""
        try:
            if entity_type == "data_domain":
                result = self._db.execute(
                    text("SELECT name FROM data_domains WHERE id = :entity_id"),
                    {"entity_id": entity_id}
                ).fetchone()
                return result[0] if result else None

            elif entity_type == "data_product":
                result = self._db.execute(
                    text("SELECT title FROM data_product_info WHERE data_product_id = :entity_id"),
                    {"entity_id": entity_id}
                ).fetchone()
                return result[0] if result else None

            elif entity_type == "data_contract":
                result = self._db.execute(
                    text("SELECT name FROM data_contracts WHERE id = :entity_id"),
                    {"entity_id": entity_id}
                ).fetchone()
                return result[0] if result else None

            elif entity_type in ("dataset", "asset"):
                result = self._db.execute(
                    text("SELECT name FROM assets WHERE id = :entity_id"),
                    {"entity_id": entity_id}
                ).fetchone()
                return result[0] if result else None

            elif entity_type == "uc_catalog":
                # entity_id is catalog name; use as display name
                return entity_id

            elif entity_type == "uc_schema":
                # entity_id is catalog.schema; use as display name
                return entity_id

            elif entity_type == "uc_table":
                # entity_id is catalog.schema.table; use as display name
                return entity_id

            elif entity_type == "uc_column":
                # entity_id is catalog.schema.table.column; use as display name
                return entity_id

            elif entity_type == "data_contract_schema":
                # entity_id is contractId#schemaName
                parts = entity_id.split("#", 1)
                if len(parts) >= 2:
                    contract_id, schema_name = parts[0], parts[1]
                    result = self._db.execute(
                        text("SELECT name FROM data_contracts WHERE id = :cid"),
                        {"cid": contract_id}
                    ).fetchone()
                    contract_name = result[0] if result else contract_id
                    return f"{contract_name}#{schema_name}"
                return entity_id

            elif entity_type == "data_contract_property":
                # entity_id is contractId#schemaName#propertyName
                parts = entity_id.split("#", 2)
                if len(parts) >= 3:
                    contract_id, schema_name, property_name = parts[0], parts[1], parts[2]
                    result = self._db.execute(
                        text("SELECT name FROM data_contracts WHERE id = :cid"),
                        {"cid": contract_id}
                    ).fetchone()
                    contract_name = result[0] if result else contract_id
                    return f"{contract_name}#{schema_name}.{property_name}"
                return entity_id

        except Exception as e:
            logger.warning(f"Failed to resolve entity name for {entity_type}:{entity_id}: {e}")

        return None

    def _to_api(self, db_obj: EntitySemanticLinkDb, parent_entity_id: Optional[str] = None) -> EntitySemanticLink:
        label = db_obj.label
        if not label:
            # Derive concept label from IRI local name (fragment or last path segment)
            iri = db_obj.iri or ''
            tail = iri.split('#')[-1].split('/')[-1]
            label = tail.replace('_', ' ') if tail else None

        return EntitySemanticLink(
            id=str(db_obj.id),
            entity_id=db_obj.entity_id,
            entity_type=db_obj.entity_type,  # type: ignore
            iri=db_obj.iri,
            label=label,
            parent_entity_id=parent_entity_id,
        )

    def _compute_nesting_for_links(self, links: List[EntitySemanticLink]) -> None:
        """Compute parent_entity_id for nestable links (contract-schema-property chain).

        Modifies links in-place. For data_contract_schema and data_contract_property links,
        sets parent_entity_id to point to their parent data_contract link if present.

        Nesting logic:
        - data_contract_schema#{contractId} links are nested under the data_contract link
          with entity_id={contractId}.
        - data_contract_property#{contractId}#{schemaName}#{propertyName} links are nested
          under their parent data_contract_schema link.
        - All other links stay at top level (parent_entity_id remains None).

        This is a O(n) algorithm over the concept's own link set; no extra DB queries.
        """
        # Build a map of entity_id -> link for quick lookup
        by_entity_id: Dict[str, EntitySemanticLink] = {}
        for link in links:
            by_entity_id[link.entity_id] = link

        # Process each link to find its parent (if any)
        for link in links:
            if link.entity_type == 'data_contract_schema':
                # Extract contractId from entity_id format: {contractId}#{schemaName}
                parts = link.entity_id.split('#', 1)
                if len(parts) >= 1:
                    contract_id = parts[0]
                    # Look for a data_contract link with this contract_id
                    if contract_id in by_entity_id and by_entity_id[contract_id].entity_type == 'data_contract':
                        link.parent_entity_id = contract_id

            elif link.entity_type == 'data_contract_property':
                # Extract schemaName from entity_id format: {contractId}#{schemaName}#{propertyName}
                parts = link.entity_id.split('#', 2)
                if len(parts) >= 2:
                    schema_entity_id = f"{parts[0]}#{parts[1]}"  # {contractId}#{schemaName}
                    # Look for a data_contract_schema link with this entity_id
                    if schema_entity_id in by_entity_id and by_entity_id[schema_entity_id].entity_type == 'data_contract_schema':
                        link.parent_entity_id = schema_entity_id

    def list_for_entity(self, entity_id: str, entity_type: str) -> List[EntitySemanticLink]:
        items = entity_semantic_links_repo.list_for_entity(self._db, entity_id, entity_type)
        results = [self._to_api(it) for it in items]
        self._compute_nesting_for_links(results)
        return results

    def list_for_entity_prefix(self, entity_id_prefix: str, entity_type: str) -> List[EntitySemanticLink]:
        items = entity_semantic_links_repo.list_for_entity_prefix(self._db, entity_id_prefix, entity_type)
        return [self._to_api(it) for it in items]

    def list_for_metric_view(
        self, view_fqn: str, spec: Optional[Dict[str, Any]]
    ) -> MetricViewLinks:
        """The concept links of a metric view and of each of its dimensions and measures.

        ``spec`` is the parsed definition (``parse_metric_view_definition``).
        A ``uc_column`` link under the view whose field is not in ``spec`` is
        kept and listed in ``removed_fields``. When ``spec`` is None (the YAML
        could not be parsed), field links can't be matched and only the view's
        own links are returned.

        Unity Catalog names are case-insensitive and links to UC objects are
        stored as their writer spelled them, so the view and the fields are
        matched ignoring case.
        """
        view_id = metric_view_entity_id(view_fqn)
        view_links = [
            self._to_api(it) for it in entity_semantic_links_repo.list_for_entity_ignoring_case(
                self._db, view_id, 'uc_table')
        ]
        if spec is None:
            return MetricViewLinks(view_entity_id=view_id, view_links=view_links)

        prefix = f"{view_id}."
        # casefolded field name -> (field name as stored, links)
        by_field: Dict[str, List[EntitySemanticLink]] = {}
        stored_name: Dict[str, str] = {}
        for it in entity_semantic_links_repo.list_for_entity_prefix_ignoring_case(
                self._db, prefix, 'uc_column'):
            name = it.entity_id[len(prefix):]
            by_field.setdefault(name.casefold(), []).append(self._to_api(it))
            stored_name.setdefault(name.casefold(), name)

        fields: List[MetricViewFieldLinks] = []
        for kind, key in (('dimension', 'dimensions'), ('measure', 'measures')):
            for field in spec.get(key) or []:
                name = field['name']
                fields.append(MetricViewFieldLinks(
                    name=name, kind=kind, entity_id=prefix + name,
                    links=by_field.get(name.casefold(), []),
                ))
        current = {f.name.casefold() for f in fields}
        removed = [
            MetricViewFieldLinks(name=stored_name[key], entity_id=prefix + stored_name[key],
                                 links=links)
            for key, links in sorted(by_field.items()) if key not in current
        ]
        return MetricViewLinks(
            view_entity_id=view_id, view_links=view_links, fields=fields, removed_fields=removed,
        )

    def list_for_iri(self, iri: str) -> List[EntitySemanticLink]:
        """Get all entities linked to an IRI, including both explicit links and inferred type relationships.

        Explicit (stored) links and inferred (rdf:type in the graph) links can
        describe the same (entity_type, entity_id) pair — an assignment is
        persisted in entity_semantic_links AND surfaces again as a graph
        relationship. Deduplicate on (entity_type, entity_id) so a single
        assignment is never shown twice, preferring the explicit stored link
        (it carries a real id/label) over the synthetic inferred one.

        For physical assets linked through data contracts or products,
        parent_entity_id is set (after dedup) to enable frontend nesting
        (concept -> contract -> asset in a visual hierarchy). Only
        contract-structured nesting is currently implemented (safe,
        deterministic); fuzzy FQN->product matching is deferred.
        """
        # Explicit links from the database come first so they win on dedup.
        items = entity_semantic_links_repo.list_for_iri(self._db, iri)
        results = [self._to_api(it) for it in items]

        # Add inferred links from RDF graph (entities with rdf:type matching this IRI)
        if self._semantic_models_manager:
            inferred = self._get_inferred_links_from_graph(iri)
            results.extend(inferred)

        # Dedup on (entity_type, entity_id): explicit stored links come first
        # so they win over the synthetic inferred duplicates.
        deduped: List[EntitySemanticLink] = []
        seen: set = set()
        for link in results:
            key = (link.entity_type, link.entity_id)
            if key in seen:
                continue
            seen.add(key)
            deduped.append(link)

        # Compute nesting relationships on the deduped set (concept -> contract
        # -> asset), so the frontend can render the visual hierarchy.
        self._compute_nesting_for_links(deduped)

        return deduped

    def mapping_status_for_iris(self, iris: List[str]) -> Dict[str, MappingStatus]:
        """Get mapping status for a batch of IRIs.

        Returns a dict mapping each IRI to its layer status (asset/product/contract).
        Only uses stored links (not inferred graph links) for efficiency in batch queries.

        Args:
            iris: List of IRI strings to query

        Returns:
            Dict[iri, MappingStatus] where MappingStatus indicates linked layers.
            IRIs with no links are included with all flags false.
        """
        # Entity types that belong to each layer
        physical_layer_types = {'asset', 'uc_catalog', 'uc_schema', 'uc_table', 'uc_column'}
        product_layer_types = {'data_product'}
        contract_layer_types = {'data_contract', 'data_contract_schema', 'data_contract_property'}

        # Initialize all IRIs with false status
        statuses: Dict[str, MappingStatus] = {
            iri: MappingStatus(asset=False, product=False, contract=False)
            for iri in iris
        }

        if not iris:
            return statuses

        # Batch query for all links matching these IRIs
        links = entity_semantic_links_repo.list_for_iris(self._db, iris)

        # Group by IRI and update status flags
        for link in links:
            if link.iri not in statuses:
                # IRI not requested; skip it
                continue

            if link.entity_type in physical_layer_types:
                statuses[link.iri].asset = True
            elif link.entity_type in product_layer_types:
                statuses[link.iri].product = True
            elif link.entity_type in contract_layer_types:
                statuses[link.iri].contract = True

        return statuses

    def _get_inferred_links_from_graph(self, iri: str) -> List[EntitySemanticLink]:
        """Query RDF graph for entities that have rdf:type matching the given IRI."""
        results = []

        try:
            # SPARQL query to find all subjects with this type
            query = f"""
            SELECT ?subject ?label WHERE {{
                ?subject a <{iri}> .
                OPTIONAL {{ ?subject <http://www.w3.org/2000/01/rdf-schema#label> ?label }}
            }}
            """

            sparql_results = self._semantic_models_manager.query(query)

            # Parse results and extract entity info from urn:ontos URIs
            for row in sparql_results:
                subject_uri = str(row.get('subject', ''))
                label = str(row.get('label', '')) if row.get('label') else None

                # Parse urn:ontos:{entity_type}:{entity_id} pattern
                match = re.match(r'^urn:ontos:([^:]+):(.+)$', subject_uri)
                if match:
                    entity_type = match.group(1)
                    entity_id = match.group(2)

                    # Resolve entity name if label not available
                    if not label:
                        label = self._resolve_entity_name(entity_id, entity_type)

                    # Create a pseudo-link object (no ID since it's inferred, not stored)
                    results.append(EntitySemanticLink(
                        id=f"inferred:{entity_type}:{entity_id}:{iri}",  # Synthetic ID
                        entity_id=entity_id,
                        entity_type=entity_type,  # type: ignore
                        iri=iri,
                        label=label,
                    ))
                    logger.debug(f"Inferred link: {entity_type}:{entity_id} -> {iri}")

        except Exception as e:
            logger.warning(f"Failed to get inferred links from graph for {iri}: {e}")

        return results

    def _link_exists(self, entity_id: str, entity_type: str, iri: str) -> bool:
        """Check if a semantic link already exists for this entity/IRI combination"""
        existing = entity_semantic_links_repo.get_by_entity_and_iri(self._db, entity_id, entity_type, iri)
        return existing is not None

    def add(
        self, payload: EntitySemanticLinkCreate, created_by: str | None, commit: bool = True,
    ) -> EntitySemanticLink:
        """Add a link. With ``commit=False`` (inside the caller's transaction, e.g. a
        contract update) it is written in a savepoint, not committed, and the graph is
        updated only by ``apply_graph_changes`` once the caller committed."""
        # Check if link already exists
        if self._link_exists(payload.entity_id, payload.entity_type, payload.iri):
            # Return existing link instead of creating a duplicate
            existing = entity_semantic_links_repo.get_by_entity_and_iri(
                self._db, payload.entity_id, payload.entity_type, payload.iri
            )
            logger.info(f"Semantic link already exists for {payload.entity_type}:{payload.entity_id} -> {payload.iri}")
            return self._to_api(existing)
        
        # Create new link
        if commit:
            db_obj = self._create_link(payload, created_by)
            self._db.commit()
            self._db.refresh(db_obj)
            self._add_to_graph(payload.entity_type, payload.entity_id, payload.iri, created_by)
        else:
            with self._db.begin_nested():
                db_obj = self._create_link(payload, created_by)
            self._pending_graph_changes.append(
                ('add', payload.entity_type, payload.entity_id, payload.iri, created_by),
            )

        # Change log entry for semantic link addition
        try:
            self._log_link_change(
                commit,
                entity_type=payload.entity_type,
                entity_id=payload.entity_id,
                action="SEMANTIC_LINK_ADD",
                username=created_by,
                details={
                    "iri": payload.iri,
                    "link_id": str(db_obj.id),
                },
            )
        except Exception as log_err:
            logger.warning(f"Failed to log change for semantic link add: {log_err}")
        return self._to_api(db_obj)

    def _create_link(self, payload: EntitySemanticLinkCreate, created_by: str | None):
        db_obj = entity_semantic_links_repo.create(self._db, obj_in=payload)
        if created_by:
            db_obj.created_by = created_by
            self._db.add(db_obj)
        return db_obj

    def _write_deferred(self, change: tuple, write) -> None:
        """A link triple write in deferred mode; failures are logged like the normal path.

        Callers have committed the link itself, so a rollback here only drops
        this triple and leaves the Session usable for the rest of the work.
        """
        try:
            with self._db.begin_nested():
                write()
            self._db.commit()
            _deferred.state.changes.append(change)
        except Exception as e:
            self._db.rollback()
            logger.warning("Failed to persist semantic link triple: %s", e)

    def _add_to_graph(self, entity_type: str, entity_id: str, iri: str, created_by) -> None:
        """Incrementally update the in-memory RDF graph via the shared manager on app.state."""
        if graph_sync_deferred():
            from src.controller.semantic_models_manager import persist_semantic_link_triple
            self._write_deferred(("add", entity_type, entity_id, iri),
                                 lambda: persist_semantic_link_triple(self._db, entity_type, entity_id, iri, created_by))
            return
        try:
            manager = self._models_manager()
            if manager is not None:
                manager.add_entity_semantic_link_to_graph(
                    entity_type, entity_id, iri, created_by=created_by,
                )
                # The new triple changes which entities resolve to a concept,
                # so any cached concept/property/stat snapshot is now stale.
                manager._invalidate_cache()
            else:
                # As a safe fallback, perform a lightweight rebuild using a temp instance
                from src.controller.semantic_models_manager import SemanticModelsManager
                SemanticModelsManager(db=self._db).on_models_changed()
        except Exception as e:
            logger.warning(f"Failed to update KG after link add: {e}")

    def _remove_from_graph(self, entity_type: str, entity_id: str, iri: str) -> None:
        if graph_sync_deferred():
            from src.controller.semantic_models_manager import delete_semantic_link_triple
            self._write_deferred(("remove", entity_type, entity_id, iri),
                                 lambda: delete_semantic_link_triple(self._db, entity_type, entity_id, iri))
            return
        try:
            manager = self._models_manager()
            if manager is not None:
                manager.remove_entity_semantic_link_from_graph(entity_type, entity_id, iri)
                # Mirror of the add path: the removed triple invalidates
                # cached concepts/properties/stats and the inferred-link cache.
                manager._invalidate_cache()
            else:
                from src.controller.semantic_models_manager import SemanticModelsManager
                SemanticModelsManager(db=self._db).on_models_changed()
        except Exception as e:
            logger.warning(f"Failed to update KG after link removal: {e}")

    def remove(
        self, link_id: Union[str, UUID], removed_by: Optional[str] = None, commit: bool = True,
    ) -> bool:
        """Remove a link; ``commit=False`` as for ``add`` (only flushed, graph deferred)."""
        if commit:
            removed = entity_semantic_links_repo.remove(self._db, id=link_id)
        else:
            with self._db.begin_nested():
                removed = entity_semantic_links_repo.remove(self._db, id=link_id)
        if removed and commit:
            self._remove_from_graph(removed.entity_type, removed.entity_id, removed.iri)
        elif removed:
            self._pending_graph_changes.append(
                ('remove', removed.entity_type, removed.entity_id, removed.iri, None),
            )

        # Change log entry for semantic link removal
        try:
            if removed is not None:
                self._log_link_change(
                    commit,
                    entity_type=removed.entity_type,
                    entity_id=removed.entity_id,
                    action="SEMANTIC_LINK_REMOVE",
                    username=removed_by,
                    details={
                        "iri": removed.iri,
                        "link_id": str(link_id),
                    },
                )
        except Exception as log_err:
            logger.warning(f"Failed to log change for semantic link removal: {log_err}")
        return removed is not None


