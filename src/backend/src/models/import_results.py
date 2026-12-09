"""Shared result models for batch entity imports (ODCS contracts / ODPS products).

A single import operation may span several uploaded files, each holding one entity
or an array of entities. Every entity produces one :class:`ImportItemResult`; the
:class:`BatchImportResult` carries the truthful per-batch summary ("N created,
M skipped, K failed") that the frontend renders, mirroring the demo-data loader's
report pattern. A single bad entity is recorded as a failed item and never aborts
the batch.

The ``skipped`` status and the ``source_id``/``entity_id`` provenance fields are
intentionally part of this contract from the start so the sibling import features
(#851 domain reconciliation, #853 UUID-as-PK duplicate handling) can populate them
without another response-shape change.
"""
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

ImportItemStatus = Literal["created", "skipped", "failed"]
ImportDeliveryStatus = Literal["delivered", "failed", "skipped", "pending"]


class ImportDeliveryResult(BaseModel):
    """Outcome of delivering a created entity (Unity Catalog, Git) once its import
    committed it, read from its delivery outbox rows. A failed delivery doesn't undo
    the import; the outbox retries it."""

    status: ImportDeliveryStatus = Field(
        ...,
        description=(
            "delivered | failed | skipped (no active mode applies to it) | pending "
            "(not tried yet: the outbox delivers it later)"
        ),
    )
    code: Optional[str] = Field(None, description="Code of the reason, for the UI to translate")
    params: Optional[Dict[str, Any]] = Field(None, description="Parameters of the coded reason")


class ImportItemResult(BaseModel):
    """Outcome of importing a single entity within a batch."""

    index: int = Field(..., description="Zero-based position of the entity within the whole batch")
    source_file: Optional[str] = Field(None, description="Originating filename (multi-file uploads)")
    source_id: Optional[str] = Field(None, description="Entity id as written in the source YAML/JSON, if any")
    entity_id: Optional[str] = Field(None, description="Created Ontos entity id (None when skipped/failed)")
    name: Optional[str] = Field(None, description="Entity name, best-effort")
    status: ImportItemStatus = Field(..., description="created | skipped | failed")
    message: Optional[str] = Field(None, description="Skip reason, error detail or note")
    code: Optional[str] = Field(None, description="Code of the message, for the UI to translate")
    params: Optional[Dict[str, Any]] = Field(None, description="Parameters of the coded message")
    notes: Optional[List[Dict[str, Any]]] = Field(
        None,
        description="Further coded notes ({code, params, message}) when an item has more than one",
    )
    delivery: Optional[ImportDeliveryResult] = Field(
        None, description="Delivery of a created entity (None when no delivery mode is active)",
    )
    version_of: Optional[str] = Field(
        None, description="Id of the contract a created entity is a new version of (on_duplicate=version)",
    )
    product_id: Optional[str] = Field(
        None, description="Data product created for a new contract (upload with create_product)",
    )
    asset_ids: Optional[List[str]] = Field(
        None, description="Table assets created for the contract's schema (upload with create_assets)",
    )


class BatchImportResult(BaseModel):
    """Aggregate summary of a single (possibly multi-file, multi-entity) import."""

    created: int = 0
    skipped: int = 0
    failed: int = 0
    total: int = 0
    items: List[ImportItemResult] = Field(default_factory=list)
    created_ids: List[str] = Field(default_factory=list, description="Ids of successfully created entities")
    delivery_failed: int = Field(0, description="Created entities whose delivery failed")

    def add(self, item: ImportItemResult) -> None:
        """Record one entity result and update the counters."""
        self.items.append(item)
        self.total += 1
        if item.status == "created":
            self.created += 1
            if item.entity_id:
                self.created_ids.append(item.entity_id)
            if item.delivery is not None and item.delivery.status == "failed":
                self.delivery_failed += 1
        elif item.status == "skipped":
            self.skipped += 1
        else:
            self.failed += 1
