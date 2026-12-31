# Configuring Ontos

This document covers all configuration options for running Ontos, including environment variables, database setup, and deployment configuration.

## Table of Contents

- [Environment Variables](#environment-variables)
- [Database Configuration](#database-configuration)
- [Local PostgreSQL Setup](#local-postgresql-setup)
- [Lakebase Setup (Production)](#lakebase-setup-production)
- [Background Jobs Setup](#background-jobs-setup)
- [AI Features (Unity Gateway)](#ai-features-unity-gateway)
- [Default Application Roles](#default-application-roles)

---

## Environment Variables

Create a `.env` file in the project root (see `.env.example` for a complete template).

### Databricks Configuration

| Variable | Description | Example | Required |
|----------|-------------|---------|----------|
| `DATABRICKS_HOST` | Your Databricks workspace URL | `https://your-workspace.cloud.databricks.com` | Yes |
| `DATABRICKS_WAREHOUSE_ID` | SQL Warehouse ID (used by features, not DB) | `1234567890abcdef` | No |
| `DATABRICKS_CATALOG` | Default Unity Catalog catalog | `main` | No |
| `DATABRICKS_SCHEMA` | Default Unity Catalog schema | `default` | No |
| `DATABRICKS_VOLUME` | Volume for storing app-related files | `app_volume` | Yes |
| `DATABRICKS_TOKEN` | Personal access token (optional - SDK can use other auth methods) | `dapi1234567890abcdef` | No |
| `DATABRICKS_CONFIG_PROFILE` | Profile name in `~/.databrickscfg` for OAuth U2M auth (auto-refreshes). Used only when `DATABRICKS_TOKEN` is not set. | `DEFAULT` | No |

**Note:** `DATABRICKS_HTTP_PATH` is derived automatically from `DATABRICKS_WAREHOUSE_ID` and does not need to be set manually.

**Databricks auth resolution order (local dev):**

1. `DATABRICKS_TOKEN` — Personal Access Token (PAT). Highest priority; useful for workspaces that still issue PATs.
2. `DATABRICKS_CONFIG_PROFILE` — named profile in `~/.databrickscfg`. The Databricks SDK uses OAuth U2M and auto-refreshes the token, so this works even when admins disable PATs (run `databricks auth login --profile <name>` once to seed the profile).
3. SDK implicit auth — used in Databricks Apps where the platform injects credentials.

### Database Configuration

| Variable | Description | Example | Required |
|----------|-------------|---------|----------|
| `POSTGRES_HOST` | PostgreSQL server hostname | `localhost` | Conditional |
| `POSTGRES_PORT` | PostgreSQL server port | `5432` | Conditional |
| `POSTGRES_USER` | PostgreSQL username | `app_user` | Conditional |
| `POSTGRES_PASSWORD` | PostgreSQL password (required for `ENV=LOCAL` only) | `your_secure_password` | Conditional |
| `POSTGRES_DB` | PostgreSQL database name | `app_ontos_db` | Conditional |
| `POSTGRES_DB_SCHEMA` | Database schema for app tables (defaults to `public`) | `app_ontos` | No |

### Connection Pool Settings

| Variable | Default | Description | Recommended |
|----------|---------|-------------|-------------|
| `DB_POOL_SIZE` | 5 | Base number of connections in pool | 5-10 for most apps |
| `DB_MAX_OVERFLOW` | 10 | Additional connections under load | 2x `DB_POOL_SIZE` |
| `DB_POOL_TIMEOUT` | 10 | Max seconds to wait for connection | 10-30 seconds |
| `DB_POOL_RECYCLE` | 3600 | Recycle connections after N seconds | 3600 (1 hour) |
| `DB_COMMAND_TIMEOUT` | 30 | Query execution timeout in seconds | 30-60 seconds |

**Performance Tuning Examples:**

For high-traffic production:
```bash
DB_POOL_SIZE=10
DB_MAX_OVERFLOW=20
DB_POOL_TIMEOUT=30
```

For local development:
```bash
DB_POOL_SIZE=2
DB_MAX_OVERFLOW=5
DB_POOL_TIMEOUT=10
```

**Note:** The `DB_POOL_RECYCLE=3600` default is especially important for Lakebase deployments, as it ensures connections are refreshed before OAuth tokens expire.

**Connection budget per replica:** `DB_POOL_SIZE` + `DB_MAX_OVERFLOW` + `WORKFLOW_SCHEDULER_MAX_WORKERS` + 1, which is 20 with the defaults (5 + 10 + 4 + 1). The last two terms are the workflow scheduler's own engine, apart from the request pool. Multiply by the number of replicas and keep the total under the database's maximum connections, leaving room for other clients. Compare the total with the connection limit of the Lakebase compute (the "Compute specifications" table in the Lakebase documentation, https://docs.databricks.com/aws/en/oltp/projects/manage-computes, or `SHOW max_connections`; for an autoscaling compute the limit follows the smaller of the maximum CU and 8x the minimum CU; some connections are reserved, so the documented figure and `SHOW max_connections` can differ).

**Lakebase limits:** the `max_connections` of a Lakebase compute is roughly 105 at 0.5 CU, 218 at 1 CU, 443 at 2 CU and 894 at 4 CU (approximate figures; check the "Compute specifications" table or `SHOW max_connections` for your compute). With the 20 connections per replica above, a 1 CU compute holds about 10 replicas, before other clients.

### Application Settings

| Variable | Description | Example | Required |
|----------|-------------|---------|----------|
| `ENV` | Deployment environment (`LOCAL`, `DEV`, `PROD`) | `LOCAL` | No |
| `OBO_ALLOW_SP_FALLBACK` | Requests without the user's on-behalf-of token use the app's service principal instead of answering 403 (`user_token_required`). Only for deployments where on-behalf-of auth isn't enabled; `ENV=LOCAL` already does this | `False` | No |
| `DEBUG` | Enable debug mode for FastAPI | `True` | No |
| `LOG_LEVEL` | Log level (`DEBUG`, `INFO`, `WARNING`, `ERROR`) | `INFO` | No |
| `LOG_FILE` | Path to log file | `/path/to/app.log` | No |
| `APP_AUDIT_LOG_DIR` | Directory within `DATABRICKS_VOLUME` for audit logs | `audit_logs` | Yes |
| `APP_ADMIN_DEFAULT_GROUPS` | JSON array of Databricks groups for default Admin role | `["admins", "superusers"]` | No |
| `DEMO_SETUP_TOKEN` | Secret that lets a caller load or clear demo data via the `X-Demo-Setup-Token` header instead of the Admin permission. At least 32 characters (a shorter value is ignored and logged as an error at startup). Leave unset to disable | `a-long-random-value` | No |
| `APP_DEMO_MODE` | Enable demo mode (loads sample data on startup) | `False` | No |
| `APP_DB_DROP_ON_START` | **DANGER:** Drop and recreate database on startup | `False` | No |
| `APP_DB_ECHO` | Log SQLAlchemy SQL statements (debugging) | `False` | No |

### Git Integration (Optional)

| Variable | Description | Example | Required |
|----------|-------------|---------|----------|
| `GIT_REPO_URL` | Git repository URL for config backup/sync | `https://github.com/user/repo.git` | No |
| `GIT_BRANCH` | Git branch for config backup/sync | `main` | No |
| `GIT_USERNAME` | Git authentication username | `git_user` | No |
| `GIT_PASSWORD` | Git password or Personal Access Token | `git_token_or_password` | No |

---

## Database Configuration

Ontos stores its metadata (settings, roles, reviews, etc.) in PostgreSQL.

### Authentication Modes

| Environment | Auth Method | Notes |
|-------------|-------------|-------|
| `ENV=LOCAL` | Password | Uses `POSTGRES_PASSWORD` |
| `ENV=DEV` or `ENV=PROD` | OAuth Token | Auto-generated for Lakebase |

---

## Local PostgreSQL Setup

For local development, you can run PostgreSQL on your machine.

### 1. Install PostgreSQL

**macOS (Homebrew):**
```bash
brew install postgresql@16
brew services start postgresql@16
```

After installation, add to your PATH:
```bash
export PATH="/opt/homebrew/opt/postgresql@16/bin:$PATH"
```

### 2. Create Database and User

Connect as superuser:
```bash
psql -U $(whoami) -d postgres
```

Run these SQL commands:
```sql
-- Create application user
CREATE ROLE ontos_app_user WITH LOGIN PASSWORD '<your_password>';
GRANT ontos_app_user TO "<your_postgres_user>";

-- Create database
CREATE DATABASE app_ontos;
GRANT ALL PRIVILEGES ON DATABASE app_ontos TO ontos_app_user;
GRANT USAGE ON SCHEMA public TO ontos_app_user;
GRANT CREATE ON SCHEMA public TO ontos_app_user;
\q
```

Reconnect to the new database:
```bash
psql -U $(whoami) -d app_ontos
```

Create the application schema:
```sql
CREATE SCHEMA app_ontos;
ALTER SCHEMA app_ontos OWNER TO ontos_app_user;
GRANT USAGE ON SCHEMA app_ontos TO ontos_app_user;
GRANT ALL ON SCHEMA app_ontos TO ontos_app_user;
\q
```

### 3. Configure Environment

Add to your `.env`:
```env
POSTGRES_HOST=localhost
POSTGRES_PORT=5432
POSTGRES_USER=ontos_app_user
POSTGRES_PASSWORD=<your_password>
POSTGRES_DB=app_ontos
POSTGRES_DB_SCHEMA=app_ontos
ENV=LOCAL
```

---

## Lakebase Setup (Production)

When deploying to production with Databricks Lakebase, the application uses **OAuth token authentication** instead of passwords.

### How It Works

- **Username detection:** Service principal username is auto-detected at runtime
- **Token generation:** OAuth tokens are automatically generated using the Databricks SDK
- **Token refresh:** Tokens refresh every 50 minutes (before 60-minute expiry)
- **Connection pooling:** Fresh tokens are automatically injected into database connections

### Setup Steps

#### 1. Create Lakebase Instance

Set up a new [Lakebase instance](https://docs.databricks.com/aws/en/oltp/instances/instance) and wait for it to start.

#### 2. Create Database (One-Time Setup)

Connect to your Lakebase instance:
```bash
psql "host=instance-xxx.database.cloud.databricks.com user=<your_email> dbname=postgres port=5432 sslmode=require"
Password: <paste OAuth token>
```

Create the database with open permissions:
```sql
-- Create the database
CREATE DATABASE "app_ontos";

-- Grant CREATE to PUBLIC so the app's service principal can create schemas
GRANT CREATE ON DATABASE "app_ontos" TO PUBLIC;
\q
```

**Why grant to PUBLIC?** The app's service principal is created automatically when the app first connects. By granting to `PUBLIC`, any authenticated role (including the future SP) can create schemas. This avoids needing to know the SP ID before deployment.

#### 3. Deploy Your App

Run the bundle commands from `src/`. The bundle has the targets `dev` and `prod` and no default, so pass `-t`; the target sets the catalog and schema (`app_data_dev` / `app_ontos_dev` for `dev`), which you can override with `--var="catalog_name=..." --var="schema_name=..."`.

```bash
cd src
databricks bundle deploy -t dev
databricks bundle run ontos -t dev
```

On first startup, the app will:
1. Authenticate as its service principal using OAuth
2. Connect to the `app_ontos` database
3. Create the `app_ontos` schema (becomes schema owner automatically)
4. Set default privileges for future tables/sequences
5. Create all application tables

#### 4. Tighten Permissions (Optional)

After successful deployment, you can revoke the broad `PUBLIC` grant:
```sql
-- Get the SP ID from app logs, then run:
REVOKE CREATE ON DATABASE "app_ontos" FROM PUBLIC;
GRANT CREATE ON DATABASE "app_ontos" TO "<service_principal_uuid>";
```

### App Configuration (app.yaml)

Reference the Lakebase instance in your `app.yaml`:

```yaml
- name: "POSTGRES_HOST"
  valueFrom: "database"  # References your Lakebase instance resource
- name: "POSTGRES_PORT"
  value: "5432"
# POSTGRES_USER is auto-detected from service principal - do not set
- name: "POSTGRES_DB"
  value: "app_ontos"
- name: "POSTGRES_DB_SCHEMA"
  value: "app_ontos"
- name: "ENV"
  value: "PROD"  # Triggers OAuth mode (not LOCAL)
```

### Security Notes

- The `PUBLIC` grant only allows schema creation in the app database
- Only authenticated Databricks principals can connect
- Service principal names are never hardcoded in configuration
- You can optionally tighten permissions after first deploy

---

## Background Jobs Setup

Background workflows (Data Quality Checks, DQX Profile Datasets, Compliance Checks and the
others under **Settings → Jobs**) run as Databricks jobs on a job cluster or serverless
compute, not in the app. A job cluster can't read the app's container
(`/app/python/source_code/...`), so on a deployed app the workflows' code has to be in the
workspace first.

1. **Set the Workspace Deployment Path** under **Settings → Jobs** (or the
   `WORKSPACE_DEPLOYMENT_PATH` environment variable), before enabling a workflow. When you
   enable a workflow, Ontos uploads its code there and the job runs it from there, as the
   app's service principal. Use a workspace folder that only the app's service principal
   and workspace admins can write to, so no other user can change the code the jobs run,
   for example a folder in the service principal's home folder:
   `/Workspace/Users/<service-principal-application-id>/<app-name>-workflows`. Don't use
   a folder other users can write to, such as one under `/Workspace/Shared`, or a user's
   own home folder. The value is stored in the app's database (`app_settings`), so it
   survives restarts.
   - On a deployed app, Ontos refuses to enable a workflow while the path is empty, and to
     start a job whose code is still in the app container
     (`workspace_deployment_path_required`), instead of creating or running a job that fails.
   - Saving the Jobs screen with a path uploads the code of every installed workflow whose
     job runs code from elsewhere (the app container, or an earlier path) and points that
     job's tasks at it; the job's schedule, compute and other settings stay as they are. A
     job installed before the path was set therefore works after the save, without
     disabling and re-enabling it. If a redeploy fails (e.g. the service principal can't
     write to the folder), the save says which workflows to disable and re-enable; saving
     again retries them.
2. **Grant the app's service principal access to the data the jobs use.** The jobs run as
   the app's service principal (`run_as`, its application ID). Grant it `USE CATALOG` and
   `USE SCHEMA` on the catalogs and schemas the workflows work on, and `SELECT` on the
   tables they read, for example:

   ```sql
   GRANT USE CATALOG ON CATALOG <catalog> TO `<application-id>`;
   GRANT USE SCHEMA ON SCHEMA <catalog>.<schema> TO `<application-id>`;
   GRANT SELECT ON SCHEMA <catalog>.<schema> TO `<application-id>`;
   ```
3. **Check that the code was deployed** before starting a job: the folder contains one
   sub-folder per enabled workflow (e.g. `<path>/data_quality_checks/data_quality_checks.py`).
   `databricks workspace list <path>` shows them.

A local run (not a Databricks App) derives the code's path from the checkout, as before;
set `WORKSPACE_APP_PATH` or `WORKSPACE_DEPLOYMENT_PATH` there to run real jobs.

If a job's run history shows *"Cannot read the python file ..."*, the job was installed
without the path: set it and save (see step 1).

---

## AI Features (Unity Gateway)

Ask Ontos, ontology generation, the shared LLM services and the compliance
`LLM_CHECK` (interactive and scheduled) call one model, named by
`LLM_ENDPOINT`. Configure it as a [Unity Gateway](https://docs.databricks.com/aws/en/ai-gateway/)
model service. Legacy Foundation Model serving endpoints (`databricks-*`) reach
end of life; see [Migrate to Unity Gateway](https://docs.databricks.com/aws/en/ai-gateway/migrate-to-unity-gateway).

### Settings

| Variable | Description | Example | Required |
|----------|-------------|---------|----------|
| `LLM_ENABLED` | Turn the AI features on | `True` | No |
| `LLM_ENDPOINT` | Three-part name of the model service. A name without three parts is treated as a legacy serving endpoint (deprecated) | `system.ai.claude-sonnet-4-5` | When `LLM_ENABLED` |
| `LLM_BASE_URL` | Override of the derived route. Leave unset | `https://<workspace>/ai-gateway/mlflow/v1` | No |

How `LLM_ENDPOINT` is routed (`src/backend/src/common/llm_client.py`, `resolve_llm_target`):

| `LLM_ENDPOINT` | Route | `model` sent |
|----------------|-------|--------------|
| `<catalog>.<schema>.<service>` (e.g. `system.ai.claude-sonnet-4-5`) | `<DATABRICKS_HOST>/ai-gateway/mlflow/v1` | the three-part name |
| any other name (e.g. `databricks-claude-sonnet-4-5`) | `<DATABRICKS_HOST>/serving-endpoints` (deprecated, logged as a warning) | the endpoint name |

Find the Databricks-hosted model services with
`databricks ai-gateway list-model-services --parent schemas/system.ai`.
A legacy `databricks-<model>` endpoint maps to `system.ai.<model>` (e.g.
`databricks-gpt-oss-20b` serves `system.ai.gpt-oss-20b`). On Azure Government,
Azure China and AWS GovCloud the `system.ai` names are not available yet; keep a
serving endpoint there.

### Identity and grants

| Caller | Identity | Needs |
|--------|----------|-------|
| Ask Ontos; compliance `LLM_CHECK` (runs and rule tests) | the app's service principal | `EXECUTE` on the model service, with `USE CATALOG` / `USE SCHEMA` on its catalog and schema |
| Ontology generation, data asset review (LLM services) | the signed-in user (on-behalf-of token; without one, the app's service principal) | the `ai-gateway` user API scope on the app, and the same privileges for the user |
| Scheduled compliance job | the job's run-as identity | the same privileges |

`src/manifest.yaml` declares the model service as an app resource
(`model-service`, `uc_securable` of type `MODEL_SERVICE`, `EXECUTE`), which
grants the service principal; `app.yaml` maps it to `LLM_ENDPOINT`. By default
all account users have `EXECUTE` on the `system.ai` model services; if you
narrowed that, grant the users (or an account group) as well:

```bash
databricks grants update model_service system.ai.claude-sonnet-4-5 \
  --json '{"changes":[{"principal":"<group or SP application ID>","add":["EXECUTE"]}]}'
databricks grants get-effective model_service system.ai.claude-sonnet-4-5 --principal "<principal>"
```

Model Serving `CAN_QUERY` does not grant access to a model service, and the
legacy endpoint's rate limits, budgets, guardrails, usage tracking and inference
tables do not carry over: set them on the model service.

### Migrating an existing deployment

1. Pick the model service (`system.ai.<model>`, or your own
   `<catalog>.<schema>.<service>`) and check the grants above.
2. Replace the app's `serving-endpoint` resource with the model service
   (`app.yaml` now reads `LLM_ENDPOINT` from `model-service`):

   ```bash
   databricks apps get <app> -o json   # copy the current "resources"
   # in update.json: drop "serving-endpoint" and add
   #   {"name": "model-service", "uc_securable": {"securable_type": "MODEL_SERVICE",
   #     "securable_full_name": "system.ai.claude-sonnet-4-5", "permission": "EXECUTE"}}
   databricks apps create-update <app> --json @update.json
   ```

3. Add the `ai-gateway` user API scope (*Edit app > Configure > User authorization*;
   with `databricks apps create-update`, `user_api_scopes`), then redeploy.
4. **Settings > General > AI**: an LLM endpoint saved there overrides the app's
   value. A legacy name is shown with a warning (and its `system.ai`
   replacement); clear the field to use the app's model service, or save the
   model service. The app also logs a warning at startup while a legacy
   endpoint is in use. Saving the setting updates the parameters of the
   installed compliance job.
5. Validate: ask Ontos a question, run a policy with `LLM_CHECK`, and check that
   the backend log shows `target=model_service` and
   `base_url=.../ai-gateway/mlflow/v1`. In `system.ai_gateway.usage` the calls
   appear under the model service's `service_name`; legacy calls are in
   `system.serving.endpoint_usage` (account admin).

**Rollback:** set `LLM_ENDPOINT` back to the endpoint name, in Settings or by
pointing the `model-service` resource key at a `serving_endpoint` resource
(`CAN_QUERY`). Calls go to `/serving-endpoints` again; this stops working where
**Enforce Unity Gateway** is on.

---

## Default Application Roles

On first startup, if no roles exist, the application creates default roles:

| Role | Description |
|------|-------------|
| **Admin** | Full administrative access to all features. Assigned to groups in `APP_ADMIN_DEFAULT_GROUPS`. |
| **Data Governance Officer** | Broad administrative access, typically excluding low-level system settings. |
| **Data Steward** | Read/Write access to data governance features (Products, Contracts, Glossary). |
| **Data Consumer** | Read-only access to data discovery features. |
| **Data Producer** | Read-only generally, with write access to create/manage Data Products and Contracts. |
| **Security Officer** | Administrative access to security features and Access Policies. |

These roles can be viewed and modified in **Settings → RBAC** after initial startup.

---

## Example .env File

```env
# Databricks Configuration
DATABRICKS_HOST=https://your-workspace.cloud.databricks.com
DATABRICKS_WAREHOUSE_ID=1234567890abcdef
DATABRICKS_CATALOG=main
DATABRICKS_SCHEMA=default
DATABRICKS_VOLUME=app_volume

# Database (Local Development)
POSTGRES_HOST=localhost
POSTGRES_PORT=5432
POSTGRES_USER=ontos_app_user
POSTGRES_PASSWORD=your_password
POSTGRES_DB=app_ontos
POSTGRES_DB_SCHEMA=app_ontos

# Application Settings
ENV=LOCAL
DEBUG=True
LOG_LEVEL=INFO
APP_AUDIT_LOG_DIR=audit_logs
APP_DEMO_MODE=True

# Optional: Default Admin Groups
APP_ADMIN_DEFAULT_GROUPS=["admins"]
```

---

## Next Steps

- [README.md](README.md) - Project overview
- [CONTRIBUTING.md](CONTRIBUTING.md) - Development setup and guidelines
- [User Guide](src/docs/USER-GUIDE.md) - End-user documentation

