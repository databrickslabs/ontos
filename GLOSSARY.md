# Ontos

Ontos is a data governance and marketplace app on Databricks: it catalogs the data platform's objects as Assets, organizes them into governed Data Products and Data Contracts with their business semantics, and governs how they move through their lifecycle. This glossary pins the canonical language for each area; per-entity reference lives in [docs/handbook/entities-glossary.md](docs/handbook/entities-glossary.md).

## Language

### Data Products

**Data Product Type**:
An admin-defined classification of a Data Product by its position in the data value chain (e.g. source-aligned, aggregate, consumer-aligned).
_Avoid_: archetype, product kind, port type

### Lifecycle

**Lifecycle Stage**:
One allowed value of an entity's status, defined within a Lifecycle Stage Group.
_Avoid_: state, phase, status value

**Lifecycle Stage Group**:
An ordered set of Lifecycle Stages plus the Stage Transitions allowed between them, scoped to one entity type; its first stage is where an entity starts.
_Avoid_: lifecycle, workflow, status set

**Stage Category**:
The fixed system meaning of a Lifecycle Stage — one of draft, review, active, deprecated, retired — independent of its user-defined label.
_Avoid_: standard status, base status

**Stage Transition**:
A permitted move from one Lifecycle Stage to another within the same group; a transition pointing to an earlier stage forms a loop.
_Avoid_: status change rule, edge

### Assets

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

### Lineage

**Downstream Use**:
An Asset that reads from another Asset, such as a dashboard, report or Genie Agent built on a metric view.
_Avoid_: Consumer (reserved for business users of the marketplace), dependent

### Discovery

**Facet**:
A filter dimension over a list of entities whose values show how many entities match each one.
_Avoid_: filter group, refinement

### Metadata Generation

**Metadata Generation**:
The capability that produces LLM-authored metadata (in v1: descriptions) for Unity Catalog tables, views and columns, for human review before it reaches the catalog.
_Avoid_: metagen, dbxmetagen (that is the engine, not the feature), auto-documentation

**Generation Run**:
One execution of Metadata Generation over a selected set of Unity Catalog objects, with its options, outcome and the Description Suggestions it produced.
_Avoid_: job, metagen run

**Description Suggestion**:
A proposed description for exactly one table, view or column, together with the base text (the description it would replace at the time it was generated).
_Avoid_: proposal, generated comment, DDL

**Apply**:
Writing an approved Description Suggestion to Unity Catalog, and to the matching Ontos Asset if one exists.
_Avoid_: push-down, sync, publish (publish already means marketplace publication)

**Conflict**:
The state of a Description Suggestion whose base text no longer matches the description in Unity Catalog at the moment of Apply; it is not applied.
_Avoid_: stale suggestion

### Users and Domains

**Home Domain**:
The single Domain where a user sits in the organisation, usually derived from the corporate directory.
_Avoid_: user domain, primary domain, org domain

**Domain Affiliation**:
A Domain a user belongs to for governance purposes; a user's Affiliations are their Home Domain plus the Domains of their Teams and any extra assignments. Affiliating with a Domain includes its sub-domains, never its parents.
_Avoid_: domain membership, domain access

**Active Domain**:
The Domain a user is currently focused on in a session; defaults to the Home Domain and may be any Domain the user can see. It grants nothing.
_Avoid_: current domain, selected domain, domain context (that term belongs to Authority Relations)

**User Domain Assignment**:
The recorded fact that a user holds a Domain Affiliation, together with the source and rule that produced it.
_Avoid_: domain mapping

**Affiliation Rule**:
An admin-defined rule that turns a directory attribute value or a group membership into a Domain Affiliation.
_Avoid_: Mapping Rule (that derives attributes of imported entities), group-to-domain mapping, domain mapping table

### Access

**Access Policy**:
An ODRL policy that governs either access to data or visibility of Ontos-maintained metadata. Decisions encoded by Authority Relations are not Access Policies.
_Avoid_: Entitlement (the retired predecessor), rule

**Policy Target**:
What an Access Policy governs: Data Access (enforced on the data platform) or Metadata Visibility (enforced inside Ontos).
_Avoid_: policy kind, policy type, scope

**Filtered**:
An app-role access level that limits the Ontos-maintained metadata a user sees to entities in their Domain Affiliations. It never governs access to the data itself.
_Avoid_: domain filter (as an access term), row filter

### Estates

**Estate**:
A single Ontos setup together with all the data workloads it governs. Several Estates, separated by cloud, region, or account boundaries, are connected through the Estate Manager to share Data Products, glossaries, and other entities.
_Avoid_: Instance, landscape, tenant

### Estate Import

**Estate Import**:
Bulk adoption of every workload accessible to an Estate (catalogs, schemas, tables, and their business metadata across one or more platforms) into Ontos-managed entities, gated by human review; the usual way to set up an Estate.
_Avoid_: Bulk import, mass import, onboarding

**Import Run**:
One persistent, resumable instance of an Estate Import, spanning one or more Sources and progressing through Phases over any number of sessions.
_Avoid_: Job, import job, session

**Source**:
One origin of metadata that an Import Run reads from, either a Connector Source or an Exchange Source.
_Avoid_: Connection, origin

**Connector Source**:
A Source that Ontos pulls from through a system connector with a root selection (e.g. a Unity Catalog metastore with selected catalogs, or a BigQuery project).
_Avoid_: Live source, direct source

**Exchange Source**:
A Source where an external script, job, or tool pushes metadata into known, versioned exchange objects (Delta tables or Lakebase tables) that Ontos reads, used when Ontos has no connector or no network path to the system.
_Avoid_: Push source, indirect source, drop zone

**Ontos Exchange**:
The versioned specification of exchange objects through which external systems push metadata to Ontos, made of independently versioned Exchange Modules.
_Avoid_: Exchange schema, interchange format

**Exchange Module**:
One independently versioned part of the Ontos Exchange covering one kind of metadata (core, catalog, lineage, workloads, usage, validation, migration); a provider implements only the modules it has.
_Avoid_: Exchange table set, extension

**Exchange Location**:
The registered place (a UC schema of Delta tables, or a Lakebase schema) where a provider's exchange objects live.
_Avoid_: Exchange schema, drop zone

**Phase**:
One unit of work within an Import Run that produces one kind of Ontos entity (Reference Data, Assets, Ontology, Contracts, Products, Semantic Links), each moving through Suggest, Review, and Apply.
_Avoid_: Stage, step, round

**Suggestion**:
A proposed Ontos entity (or change to one) held in staging until a reviewer accepts, edits, or rejects it, and only then applied.
_Avoid_: Candidate, proposal, draft

**Scope Rule**:
A declarative include/exclude criterion (name pattern, tag or property predicate, object type, staleness) that decides whether a source object becomes a Suggestion or is staged as excluded.
_Avoid_: Filter, knob

**Scope Profile**:
A named, reusable set of Scope Rules.
_Avoid_: Filter preset, template

**Mapping Rule**:
A rule that derives an entity attribute (typically its Domain, Team, or owning Product) from a metadata key on the source object or from a Descriptor Source.
_Avoid_: Tag mapping, resolver, Affiliation Rule (that derives a user's Domain)

**Product Grouping**:
The decision of which source objects form one Data Product (and its output-port Contract) within an Import Run, made once and shared by the Contracts and Products Phases.
_Avoid_: Bundling, clustering

**Provenance Record**:
The link from an Ontos entity to the Import Run and source object key that created or last updated it.
_Avoid_: Lineage, origin tag

**Run Summary**:
The small, permanently retained record of an Import Run (who, when, Sources, counts per Phase and status) that survives after its staged Suggestions are pruned.
_Avoid_: Run log, history entry

**Descriptor Source**:
Customer-supplied business metadata that augments Suggestions, either a per-schema descriptor file or a central mapping table keyed by object name.
_Avoid_: Manifest, sidecar file

### Data Product Migration

**Migration Program**:
A long-running, planned effort to move a set of Data Products from legacy platforms onto Databricks, organized into Waves and tracked through Assessment, Planning, Tracking, and Cutover.
_Avoid_: Migration project, migration run

**Migration Candidate**:
A Data Product considered for migration within a Migration Program, together with the Workloads and Assets it depends on.
_Avoid_: Migration item, migration unit

**Workload**:
A piece of processing logic (ETL mapping, stored procedure, scheduled script, pipeline, report query) that reads and writes datasets and must be converted or replaced when its Data Product migrates.
_Avoid_: Job, code, artifact

**Assessment**:
The evaluation of a Migration Candidate's suitability and effort for Databricks, combining external analysis results with what Ontos knows about lineage, usage, consumers, contracts, and cost.
_Avoid_: Analysis, profiling, scoring

**Disposition**:
The decided treatment of a Migration Candidate: Rehost, Refactor, Re-architect, Retire, or Retain.
_Avoid_: Strategy, recommendation, treatment

**Wave**:
An ordered group of Migration Candidates that are migrated and cut over together, typically because they share Workloads or depend on each other.
_Avoid_: Batch, sprint, phase

**Cutover**:
The switch of a migrated Data Product from its legacy Assets to their Databricks counterparts, after which the legacy Assets are deprecated and the old-to-new link is kept.
_Avoid_: Go-live, switchover
