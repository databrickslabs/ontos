# Ontos

[![Test Coverage](https://github.com/databrickslabs/ontos/actions/workflows/test-coverage.yml/badge.svg?branch=main)](https://github.com/databrickslabs/ontos/actions/workflows/test-coverage.yml)
[![codecov](https://codecov.io/gh/databrickslabs/ontos/branch/main/graph/badge.svg)](https://codecov.io/gh/databrickslabs/ontos)
[![backend coverage](https://codecov.io/gh/databrickslabs/ontos/branch/main/graph/badge.svg?flag=backend)](https://codecov.io/gh/databrickslabs/ontos?flags[0]=backend)
[![frontend coverage](https://codecov.io/gh/databrickslabs/ontos/branch/main/graph/badge.svg?flag=frontend)](https://codecov.io/gh/databrickslabs/ontos?flags[0]=frontend)

A comprehensive data governance and management platform built for Databricks Unity Catalog.

![Home](docs/images/home.png)

## Overview

**Ontos** provides enterprise teams with the tools to organize, govern, and deliver high-quality data products following Data Mesh principles and industry standards like [ODCS](https://github.com/bitol-io/open-data-contract-standard) (Open Data Contract Standard) and [ODPS](https://github.com/bitol-io/open-data-product-standard) (Open Data Product Standard).

## Key Features

### 📊 Data Products
Group and manage related Databricks assets (tables, views, functions, models, dashboards) as cohesive, consumable products with clear ownership and lifecycle management. Product types are configurable in Settings > Data Product Types. The Unity Catalog bulk import job can set an optional owner team on the drafts it creates (Settings > Jobs).

### 📝 Data Contracts
Define formal specifications for data assets with schema definitions, quality rules, SLOs, and semantic meaning following the ODCS v3.2.0 standard. Contracts written for earlier ODCS versions (v2.2.0 and later) are still imported, and export and upgrade are version-aware.

### 📦 Assets & Asset Explorer
Catalog every object (tables, views, dashboards, API endpoints, streams and more) as a typed **Asset**. Asset types, their fields and valid relationships come from an ontology, so forms and relationships (lineage, containment, consumption) follow the model. Browse all types in the **Asset Explorer**.

### 🏢 Organizational Structure
Organize data work using **Domains**, **Teams**, and **Projects** aligned with your organizational structure and data mesh architecture.

### 🧠 Semantic Models
Link technical data assets to business concepts through a knowledge graph and keep a shared vocabulary. Synonyms (SKOS `altLabel`) of the concepts a data product links are indexed with the product, so searching a synonym finds it.

### ✅ Compliance Automation
Define and enforce governance policies using a declarative DSL (Domain-Specific Language). Run automated compliance checks with configurable actions (tagging, notifications, enforcement). Rules can inspect Unity Catalog table tags, columns, keys and lineage, and the `LLM_CHECK` function evaluates a text against a criterion with a model. Compliance templates add typed governance fields to entities.

### 🔍 Asset Review Workflows
Enable Data Stewards to formally review and approve assets before production promotion, with AI-assisted analysis and full audit trails.

### 📈 Maturity Levels
Evaluate tables and views against configurable maturity levels, in bulk or on a schedule. The result is shown on the asset's page and published as Unity Catalog tags, and the Journey home shows your tables below the first maturity level.

### 🔄 Lifecycle
Configure lifecycle stage groups. Deprecate or retire data products and contracts with a reason, sunset date and optional replacement; owners are notified.

### 📏 Metric Views & KPI Consistency
Work with Unity Catalog metric views as assets and review the consistency of KPI measures defined across them.

### ✨ Metadata Generation
Generate description suggestions for assets and review them in Asset Review before they are applied.

### 📝 Unity Catalog Descriptions
With `UC_DESCRIPTION_WRITEBACK_ENABLED` on (off by default, also a switch in Settings > General), saving the description of a table, view or column asset writes it to Unity Catalog. The page of a table, view or column asset shows its description history, lets you restore a version or reset it to the Unity Catalog comment, and flags comments changed in Unity Catalog.

### 🔐 Access Policies
Write access rules as W3C ODRL policies, validated with SHACL and compiled to Unity Catalog grants. A Grant Ledger tracks the grants Ontos has made.

### ⚖️ Authority Resolution (beta)
Record who may decide what, under which conditions, and answer that question for a pending decision with a deterministic, citable result. Available as a beta in 1.2.0; see the [guide](src/docs/authority-resolution-guide.md).

### 🔎 Search
Search across all entities with configurable keyword ranking, set in Settings > Search. Optional stemming of query terms (off by default) also finds the singular or plural form. With the Postgres search backend and `SEARCH_EMBEDDING_ENDPOINT` set, embeddings are built in the background and the Hybrid mode fuses keyword and semantic results with Reciprocal Rank Fusion; the default mode stays keyword-only.

### ⚙️ Workflows
- A `before_publish` workflow is a blocking gate: a product or contract is not published until its current version has a passing run.
- A scheduled workflow runs at most once per Quartz cron slot.
- Manual runs from the run dialog answer 202 and finish in the background.
- **Check** in the designer lists validation errors and warnings without saving. Warnings do not block a save.

See the [Workflow Authoring Guide](src/docs/workflow-authoring-guide.md).

### 🚚 Delivery & Git Sync
Changes are delivered to Unity Catalog and Git through a durable outbox with retries. **Sync All** writes every entity to the configured Git repository, with optional auto-commit.

### 🤖 AI Integration (MCP)
Expose your data governance platform to AI assistants via the Model Context Protocol (MCP), enabling natural language queries and automation.

LLM calls (Ask Ontos, ontology generation, `LLM_CHECK`) go through Unity Gateway. `LLM_ENDPOINT` is now a three-part model service name (for example `system.ai.claude-sonnet-4-5`); a name that is not three-part is treated as a legacy serving endpoint, which is deprecated. Upgrading deployments: see [Migrating an existing deployment](CONFIGURING.md#migrating-an-existing-deployment) and the upgrade notes in the [Release Notes](src/docs/RELEASE_NOTES.md).

## Architecture

Ontos is designed to run as a **Databricks App**:

- **Frontend**: React + TypeScript with Tailwind CSS and Shadcn UI
- **Backend**: Python + FastAPI with SQLAlchemy ORM
- **Database**: PostgreSQL (or Databricks Lakebase in production)
- **Integration**: Native Databricks SDK integration for Unity Catalog operations

## Quick Start

### Prerequisites

- Python 3.11 - 3.12
- Node.js 20.19+ or 22.12+ (24 recommended, see `src/frontend/.nvmrc`; includes npm)
- Hatch (Python build tool)
- PostgreSQL (for local development); see [Local PostgreSQL Setup](CONFIGURING.md#local-postgresql-setup) for creating the database and user

### Installation

```bash
# Clone the repository
git clone https://github.com/databrickslabs/ontos.git
cd ontos

# Install frontend dependencies
cd src/frontend
npm install

# Copy and configure backend environment
cd ../../src/backend
cp .env.example .env
# Edit .env: the PostgreSQL credentials and the workspace option below
```

The backend needs a workspace client. Either set `DATABRICKS_HOST` in `.env` to your workspace and sign in with `databricks auth login`, or, for UI-only work without a workspace, start the backend with `MOCK_WORKSPACE_CLIENT=true` set in the shell (it is read from the environment, not from `.env`).

### Running Locally

**Terminal 1 - Frontend:**
```bash
cd src/frontend
npm run dev:frontend
```

**Terminal 2 - Backend:**
```bash
cd src
hatch -e dev run dev-backend
# UI-only, without a workspace: MOCK_WORKSPACE_CLIENT=true hatch -e dev run dev-backend
```

- Frontend: http://localhost:3000
- Backend API: http://localhost:8000
- API Docs: http://localhost:8000/docs

### Deploying to Databricks

Run the bundle commands from `src/`, where `databricks.yaml` is. The bundle has the targets `dev` and `prod`, and none is the default, so pass `-t`. The target sets the catalog and schema (`app_data_dev` / `app_ontos_dev` for `dev`, `app_data_prod` / `app_ontos_prod` for `prod`); override them with `--var="catalog_name=..." --var="schema_name=..."`.

```bash
cd src
databricks bundle deploy -t dev
databricks bundle run ontos -t dev
```

See [Configuring](CONFIGURING.md) for the database setup and the other settings.

## Documentation

| Document | Description |
|----------|-------------|
| [User Guide](src/docs/USER-GUIDE.md) | Comprehensive guide for end users |
| [Configuring](CONFIGURING.md) | Environment variables, database setup, and deployment |
| [Release Notes](src/docs/RELEASE_NOTES.md) | What changed in each release, with the upgrade notes |
| [Contributing](CONTRIBUTING.md) | Development setup, commit guidelines, and release process |
| [API Docs](http://localhost:8000/docs) | Interactive API documentation (when running locally) |
| [Compliance DSL Guide](src/docs/compliance-dsl-guide.md) | Quick start for writing compliance rules |
| [Compliance DSL Reference](src/docs/compliance-dsl-reference.md) | Complete DSL syntax reference |
| [Authority Resolution Guide](src/docs/authority-resolution-guide.md) | Concepts, lifecycle and limits of the Authority Resolution beta |
| [Glossary](GLOSSARY.md) | Terms used in Ontos |
| [Documentation site](https://databrickslabs.github.io/ontos/) | Published documentation |

## User Roles

Ontos supports role-based access control with predefined roles:

| Role | Description |
|------|-------------|
| **Admin** | Full system access |
| **Data Governance Officer** | Broad governance oversight |
| **Data Steward** | Review and approve contracts/products |
| **Data Producer** | Create and manage data products |
| **Data Consumer** | Discover and use data products |
| **Security Officer** | Security features and Access Policies |

Each role can hide features from the menus with **Show in navigation** (visibility only, access levels do not change). In Settings > Roles, navigation presets (Essentials, Data Consumer) set the menus and home of the default roles in one step. A role with the `JOURNEY` home section gets the Journey home.

## Project Structure

```
ontos/
├── src/
│   ├── backend/           # FastAPI backend
│   │   ├── src/
│   │   │   ├── common/    # Shared utilities
│   │   │   ├── controller/# Business logic managers
│   │   │   ├── db_models/ # SQLAlchemy models
│   │   │   ├── models/    # Pydantic API models
│   │   │   ├── repositories/ # Database access
│   │   │   └── routes/    # API endpoints
│   │   └── alembic/       # Database migrations
│   ├── frontend/          # React frontend
│   │   └── src/
│   │       ├── components/# UI components
│   │       ├── views/     # Page components
│   │       ├── hooks/     # Custom React hooks
│   │       ├── stores/    # State management
│   │       └── types/     # TypeScript definitions
│   ├── docs/              # Documentation
│   └── scripts/           # Build and utility scripts
├── docs/                  # Additional documentation
├── CONTRIBUTING.md        # Contributing guidelines
└── README.md              # This file
```

## Standards & Specifications

Ontos implements and integrates with these standards:

- **[ODCS](https://github.com/bitol-io/open-data-contract-standard)** - Open Data Contract Standard (v3.2.0; v2.2.0 and later are imported)
- **[ODPS](https://github.com/bitol-io/open-data-product-standard)** - Open Data Product Standard (v1.0.0)
- **[MCP](https://modelcontextprotocol.io/)** - Model Context Protocol for AI integration
- **[RDF](https://www.w3.org/RDF/)** - Resource Description Framework for ontology-driven asset modeling
- **[ODRL](https://www.w3.org/TR/odrl-model/)** - W3C Open Digital Rights Language for Access Policies
- **[SHACL](https://www.w3.org/TR/shacl/)** - Shapes Constraint Language for validating Access Policies

## Contributing

We welcome contributions! Please see our [Contributing Guide](CONTRIBUTING.md) for:

- Development setup instructions
- Commit message conventions (we use [Conventional Commits](https://www.conventionalcommits.org/))
- Versioning and release process
- Code style guidelines
- Pull request process

## License

This project is licensed under the Databricks License - see the [LICENSE.txt](LICENSE.txt) file for details.

---

**Maintained by**: [Databricks](https://databricks.com)
