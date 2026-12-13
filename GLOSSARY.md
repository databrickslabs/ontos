# Ontos

Ontos is a data governance marketplace: it catalogs the data platform's objects as Assets and organizes them into governed data products and contracts. See also [docs/handbook/entities-glossary.md](docs/handbook/entities-glossary.md).

## Assets

**Asset**:
Ontos's record of one object on a data platform (a table, metric view, dashboard, ...), holding a snapshot of that object's metadata as of its last import or sync.
_Avoid_: Data asset, catalog object

**Asset Snapshot**:
The platform metadata stored on an Asset (columns, definition, ownership, tags, storage properties), captured at import or sync rather than read from the platform on every view.
_Avoid_: Cache, live view

**Storage Properties**:
The platform's own technical settings of an object (for example Delta table properties), kept on the Asset but separate from its business-facing metadata.
_Avoid_: Table properties, raw properties

**Asset Detail Panel**:
A readable, type-specific section of an Asset's detail view that presents part of its Asset Snapshot (for a metric view: its measures, dimensions, source and joins).
_Avoid_: Card, widget, handler

## Lineage

**Downstream Use**:
An Asset that reads from another Asset, such as a dashboard, report or Genie Agent built on a metric view.
_Avoid_: Consumer (reserved for business users of the marketplace), dependent
