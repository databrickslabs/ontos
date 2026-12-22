from __future__ import annotations
from typing import Optional, List
from uuid import UUID
from datetime import datetime

from pydantic import BaseModel, Field, HttpUrl


# ============================================================================
# Entity Types Pattern
# ============================================================================
# Every entity kind that renders EntityMetadataPanel (see the EntityKind union in
# frontend components/metadata/entity-metadata-panel.tsx). Kept as an explicit
# allow-list because entity_type is also used in document upload paths.
#
# Each kind maps to the feature that authorizes its metadata: writing a note on a
# data product needs write access to data products, not to domains.
METADATA_ENTITY_FEATURES = {
    "data_domain": "data-domains",
    "data_product": "data-products",
    "data_contract": "data-contracts",
    "dataset": "assets",  # removed entity; Assets replaced Datasets, old rows stay readable
    "asset": "assets",
    "concept": "semantic-models",
    "collection": "semantic-models",
    "compliance_policy": "compliance",
    # The Authority Resolution metadata panels (#1892); policy references have no documents.
    "authority_relation": "authority-resolution",
    # Access Policies pages: notes and links are visible to every access-policies reader, also on an
    # Agreement (which is otherwise party-scoped) — keep confidential terms out of them.
    "access_policy": "access-policies",
    "access_audience": "access-policies",
    "access_asset_collection": "access-policies",
    "access_target": "access-policies",
    "access_policy_release": "access-policies",
}
METADATA_ENTITY_TYPES = tuple(METADATA_ENTITY_FEATURES)
ENTITY_TYPE_PATTERN = rf"^({'|'.join(METADATA_ENTITY_TYPES)})$"


# ============================================================================
# Rich Text Models
# ============================================================================

class RichTextBase(BaseModel):
    entity_id: str
    entity_type: str = Field(..., pattern=ENTITY_TYPE_PATTERN)
    title: str = Field(..., min_length=1, max_length=255)
    short_description: Optional[str] = Field(None, max_length=1000)
    content_markdown: str
    # Sharing and inheritance
    is_shared: bool = Field(False, description="If true, this is a shared asset that can be attached to multiple entities")
    level: int = Field(50, ge=0, le=999, description="Display/inheritance ordering level (lower = higher priority)")
    inheritable: bool = Field(True, description="Can this be inherited by child entities (DP/DS from DC)?")


class RichTextCreate(RichTextBase):
    pass


class RichTextUpdate(BaseModel):
    title: Optional[str] = Field(None, min_length=1, max_length=255)
    short_description: Optional[str] = Field(None, max_length=1000)
    content_markdown: Optional[str] = None
    level: Optional[int] = Field(None, ge=0, le=999)
    inheritable: Optional[bool] = None


class RichText(RichTextBase):
    id: UUID
    created_by: Optional[str] = None
    updated_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = {
        "from_attributes": True
    }


# ============================================================================
# Link Models
# ============================================================================

class LinkBase(BaseModel):
    entity_id: str
    entity_type: str = Field(..., pattern=ENTITY_TYPE_PATTERN)
    title: str = Field(..., min_length=1, max_length=255)
    short_description: Optional[str] = Field(None, max_length=1000)
    url: str = Field(..., min_length=1)
    # Sharing and inheritance
    is_shared: bool = Field(False, description="If true, this is a shared asset")
    level: int = Field(50, ge=0, le=999, description="Display/inheritance ordering level")
    inheritable: bool = Field(True, description="Can this be inherited by child entities?")


class LinkCreate(LinkBase):
    pass


class LinkUpdate(BaseModel):
    title: Optional[str] = Field(None, min_length=1, max_length=255)
    short_description: Optional[str] = Field(None, max_length=1000)
    url: Optional[str] = Field(None, min_length=1)
    level: Optional[int] = Field(None, ge=0, le=999)
    inheritable: Optional[bool] = None


class Link(LinkBase):
    id: UUID
    created_by: Optional[str] = None
    updated_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = {
        "from_attributes": True
    }


# ============================================================================
# Document Models
# ============================================================================

class DocumentBase(BaseModel):
    entity_id: str
    entity_type: str = Field(..., pattern=ENTITY_TYPE_PATTERN)
    title: str = Field(..., min_length=1, max_length=255)
    short_description: Optional[str] = Field(None, max_length=1000)
    # Sharing and inheritance
    is_shared: bool = Field(False, description="If true, this is a shared document stored in shared folder")
    level: int = Field(50, ge=0, le=999, description="Display/inheritance ordering level")
    inheritable: bool = Field(True, description="Can this be inherited by child entities?")


class DocumentCreate(DocumentBase):
    # These are filled during upload processing
    pass


class Document(DocumentBase):
    id: UUID
    original_filename: str
    content_type: Optional[str] = None
    size_bytes: Optional[int] = None
    storage_path: str
    # The volume file an imported Markdown document came from (None for uploads)
    source_path: Optional[str] = None
    created_by: Optional[str] = None
    updated_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = {
        "from_attributes": True
    }


# ============================================================================
# Markdown Import Models (volume folder -> documents on the named entities)
# ============================================================================

class MarkdownImportRequest(BaseModel):
    """Import the ``.md`` files of a Unity Catalog volume folder (and its subfolders)."""
    path: str = Field(
        ..., min_length=1, max_length=1024,
        description="Volume folder or file, /Volumes/<catalog>/<schema>/<volume>[/<folder>...]",
    )


class MarkdownImportTarget(BaseModel):
    """An entity a file is linked to."""
    entity_type: str
    entity_id: str
    name: Optional[str] = None


class MarkdownImportUnresolved(BaseModel):
    """A front matter value that names no entity it may link.

    ``reason``: not_found | ambiguous | forbidden (no Read/Write on the kind's feature)
    | lookup_failed (the lookup itself failed; the file's documents of that kind stay).
    """
    kind: str = Field(..., description="domain | asset | concept")
    value: str
    reason: str


class MarkdownImportFileResult(BaseModel):
    """What the import did with one file.

    ``status``: added (new documents only), updated (a document changed or a
    target was added), unchanged, unlinked (no target resolved), failed
    (``reason``: too_large | not_utf8 | not_text | front_matter_invalid |
    read_failed | import_error | too_many_targets | path_too_long), or
    removed (the file, imported before, is gone; its documents were removed).
    """
    path: str
    status: str
    title: Optional[str] = None
    targets: List[MarkdownImportTarget] = Field(default_factory=list)
    unresolved: List[MarkdownImportUnresolved] = Field(default_factory=list)
    # Documents removed because the changed file no longer names their entity
    removed: int = 0
    reason: Optional[str] = None


class MarkdownImportResult(BaseModel):
    """Summary of an import run, with one entry per Markdown file found."""
    path: str
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    unlinked: int = 0
    failed: int = 0
    # Files imported from this folder before that are gone (deleted or renamed)
    removed: int = 0
    # Codes for the UI: empty_folder (nothing listed, so nothing was removed)
    warnings: List[str] = Field(default_factory=list)
    # A preview: what an import would do; nothing was stored
    dry_run: bool = False
    files: List[MarkdownImportFileResult] = Field(default_factory=list)


# ============================================================================
# Metadata Attachment Models (for attaching shared assets to entities)
# ============================================================================

class MetadataAttachmentCreate(BaseModel):
    """Request to attach a shared metadata asset to an entity."""
    asset_type: str = Field(..., pattern=r"^(rich_text|link|document)$", description="Type of metadata asset")
    asset_id: str = Field(..., description="UUID of the shared asset to attach")
    level_override: Optional[int] = Field(None, ge=0, le=999, description="Optional level override for this attachment")


class MetadataAttachment(BaseModel):
    """A metadata attachment linking a shared asset to an entity."""
    id: UUID
    entity_id: str
    entity_type: str
    asset_type: str
    asset_id: str
    level_override: Optional[int] = None
    created_by: Optional[str] = None
    created_at: datetime

    model_config = {
        "from_attributes": True
    }


# ============================================================================
# Shared Asset List Response
# ============================================================================

class SharedAssetListResponse(BaseModel):
    """Response containing lists of shared assets by type."""
    rich_texts: List[RichText] = Field(default_factory=list)
    links: List[Link] = Field(default_factory=list)
    documents: List[Document] = Field(default_factory=list)


# ============================================================================
# Merged Metadata Response (includes inherited metadata)
# ============================================================================

class MergedMetadataResponse(BaseModel):
    """Response containing merged metadata with inheritance applied.
    
    This includes:
    - Direct metadata attached to the entity
    - Inherited metadata from its contracts and assets (filtered by level and inheritable flag)
    """
    rich_texts: List[RichText] = Field(default_factory=list)
    links: List[Link] = Field(default_factory=list)
    documents: List[Document] = Field(default_factory=list)
    # Source tracking
    sources: dict = Field(default_factory=dict, description="Mapping of asset IDs to their source entity")
    source_names: dict = Field(default_factory=dict, description="Display names of inheritance sources, keyed like `sources` values (contract:<id>, asset:<id>)")

from pydantic import BaseModel

# Structure for returning metastore table info
class MetastoreTableInfo(BaseModel):
    catalog_name: str
    schema_name: str
    table_name: str
    full_name: str # Helper for display/selection

# Add other metadata models here later (e.g., CatalogInfo, SchemaInfo, ClusterInfo) 