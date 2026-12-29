---
sidebar_position: 3
---

# Local Database Setup

Ontos can be installed in your local environment as an application and connected to a local PostgreSQL database. The next section explains how to configure and run PostgreSQL on your machine.

### Install PostgreSQL

**macOS (Homebrew):**
```bash
brew install postgresql@16
brew services start postgresql@16
```

After installation, add to your PATH:
```bash
export PATH="/opt/homebrew/opt/postgresql@16/bin:$PATH"
```

### Create Database and User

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

### Configure Environment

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

### Optional: DB-backed search

Locally search runs in memory by default. Deployed apps run it on Postgres (`SEARCH_BACKEND=postgres` in `app.yaml`). To do the same locally, add:

```env
SEARCH_BACKEND=postgres
SEARCH_ENGINE=auto                # auto | pg | lakebase
SEARCH_TRGM_THRESHOLD=0.45        # typo fallback; lower = more permissive
SEARCH_BACKFILL_WAIT_SECONDS=30   # first boot only: how long startup waits for the backfill
SEARCH_BACKFILL_BATCH_SIZE=500    # rows per upsert transaction
```

At startup the app checks which extensions the database has and logs the engine it picked. Locally that's the portable `pg` engine. The `lakebase` engine is only selected on a Lakebase project with Lakebase Search enabled.

With the Postgres backend, search reads from the `search_documents` table; there is no in-memory index. Every boot reconciles that table with the current entities. Entities are read at startup, and the table is written in a background thread:

- It upserts every entity in small batches, writing only rows whose content changed. Then it removes rows for entities that no longer exist.
  - If any manager fails, the removal step is skipped.
  - An entity type that no manager returned is never removed.
  - Either way, a broken manager can't empty its part of the index.
- Edits and deletions made from when the snapshot is read until the reconcile finishes win over it. This is tracked per process: with several replicas, a change made on another replica during a reconcile can still be overwritten by it until the next reconcile.
- Engine detection and index creation run in the startup connection probe. A failed probe is retried (after 1s and 3s), then search falls back to the in-memory backend.
  - The fallback is shown with its reason on `/api/health` (`search` section) and in Settings > Search, along with the last probe time and outcome.
  - A background re-probe runs with backoff (30s, doubling, up to 5 minutes). On success, the next search or write reconciles the table and switches back to Postgres.
  - The in-memory index is built from the same entities, so while the database is down it is empty until Postgres returns.
- If the table is empty (first boot), startup waits up to `SEARCH_BACKFILL_WAIT_SECONDS`, then serves from the partial index while the backfill finishes. Otherwise search answers from the existing rows straight away.
- With several replicas, only one reconciles at a time (Postgres advisory lock). All replicas read and write the same table.
- The search locks (reconcile, full rebuild, index builds and the reindex job) are per schema: several Ontos instances can share one database, each in its own `PGSCHEMA`, without waiting for each other.
  - **Upgrade note:** versions before this one took database-wide locks, in another lock space. While a replica on the old version and one on the new version run side by side, they don't exclude each other. Upgrade all replicas of an instance together, and don't run the reindex job during the upgrade. There is no compatibility mode that also takes the old locks, because it would bring back the waits between instances that share a database.
- Progress is logged as `Search reconcile: …`. `POST /api/search/rebuild-index` starts a reconcile on demand.

To roll back, set `SEARCH_BACKEND=memory` and restart: the in-memory index is rebuilt from the entities, nothing is lost.

**Upgrade note:** deployed apps now use DB-backed search by default (`SEARCH_BACKEND=postgres` in `app.yaml` and `databricks.yaml`). If Postgres isn't usable at startup, search falls back to the in-memory backend, with the reason shown on health and Settings. The `SEARCH_BACKEND` default in the code is still `memory`, so local runs and tests stay on memory unless the variable is set.

**Search Index Reindex job** (Settings → Jobs → `search_index_reindex`): maintenance on `search_documents` only; it never re-reads entities. On the `lakebase` engine it rebuilds the BM25 indexes so their corpus statistics catch up with edits. The startup reconcile only rebuilds them when documents were added or removed. `reindex_all` also rebuilds the full-text and trigram indexes. Every run ends with `ANALYZE` and logs a `SEARCH_REINDEX_SUMMARY {…}` line with the engine, row count and per-index seconds. The YAML schedule (daily 02:30 UTC) is installed unpaused, because on the `lakebase` engine the job is what keeps BM25 statistics current after edits.
  - Setting `schedule_cron` (Quartz, e.g. `0 30 2 * * ?`) in the job's configuration applies that schedule, unpaused, to the installed job immediately. Clearing it restores the default.
  - Saving the configuration only pushes what changed, so an unrelated change never resets the schedule.
  - Install and update set the job's parameter defaults to the app's database connection and the saved configuration, and a configuration save that changes a job parameter sets them again. Scheduled runs, which only get those defaults, therefore reach the right database and schema. A save that changes no job parameter and no schedule doesn't touch the job (it needs no service principal); after the app's database or schema changes, install the job again to refresh its defaults.

- **`pg_trgm`** (typo-tolerant fallback when a query has no matches) ships with Postgres. It's a trusted extension, so the app creates it itself when the app user has `CREATE` on the database, which the grants above include.
- **`pgvector`** (semantic search on the `pg` engine) needs a separate install: `brew install pgvector`.
- **Lakebase Search** (`lakebase` engine only): the app creates `lakebase_text` and `lakebase_vector` (with `CASCADE`, which pulls in `vector`) once Lakebase Search is enabled on the project. It then builds one `lakebase_bm25` index per field (title, description, tags/domains/owner). Keyword results still come from the Settings-driven ranking; BM25 is an extra ranked list that hybrid fusion will combine with it. BM25 corpus statistics only update on a rebuild or `VACUUM`, so they can lag behind the rows:
  - A startup reconcile rebuilds the indexes when it added or removed documents.
  - Autovacuum refreshes them after enough writes. The table is set to vacuum after a fixed number of inserts, as Lakebase recommends for text search.
  - Edits between those points leave the statistics slightly stale. New and edited rows are still found; only their relative BM25 scores drift.

**Semantic search** (embeddings) is off until `SEARCH_EMBEDDING_ENDPOINT` names a Databricks embedding serving endpoint, for example `databricks-gte-large-en`. It also needs a vector index: `lakebase_ann` on the `lakebase` engine, or pgvector HNSW on the `pg` engine.
  - **Settings:** `SEARCH_EMBEDDING_DIM` must match the endpoint's output size (1024 for `databricks-gte-large-en`). `SEARCH_EMBEDDING_BATCH_SIZE` sets the documents per request (default 32).
  - **Permission:** a deployed app's service principal needs `CAN_QUERY` on the endpoint. Add the endpoint as an app resource.
  - **Background embedding:** documents are embedded off the request path. Writes only mark a row as changed, and a background worker embeds rows whose text changed. A row whose text hash is unchanged is just marked current, with no endpoint call. Backfill of an existing catalog is the same loop, so it resumes after a restart. Replicas share the work.
  - **Failures:** endpoint errors leave rows pending and back off. Search keeps answering lexically meanwhile.
    - 401, 403, 404, 408 and 429 defer the whole batch at once. They say nothing about the text.
    - A 5xx or connection error is retried per row. It counts against the row only when the endpoint answers right after it, for the next row or for a one-word probe. Otherwise the endpoint is treated as down and the rows stay pending.
    - A 4xx input rejection sets the row aside until its text or the model changes.
  - **Changing the model:** rows are pending per endpoint name plus the optional `SEARCH_EMBEDDING_MODEL_VERSION`. Pointing `SEARCH_EMBEDDING_ENDPOINT` at another model re-embeds every document, even at the same size.
    - A new model version behind the same endpoint name isn't detected on its own. Set or bump `SEARCH_EMBEDDING_MODEL_VERSION` (any label, for example `2` or the served model's version) and restart: every document is re-embedded in the background. Give every replica the same value: replicas with different versions re-embed each other's rows.
    - Unset, the key is the endpoint name alone, so documents embedded before the setting existed stay current. Removing a version you set re-embeds too, because the key changes back.
    - **During the re-embed** (after a version bump, or a switch to an endpoint of the same size), semantic search keeps ranking by the old vectors until the backfill ends: a document not re-embedded yet is ranked by its old vector, against a query embedded by the new model. This is intended. Semantic results stay available instead of going empty or partial while the backfill runs, and keyword and BM25 results don't change. The backfill resumes after a restart; once no rows are pending, the ranking is fully on the new model.
    - A document the new model rejects, or that fails too often, loses its old vector and drops out of the semantic list until its text or the model changes, as for any other rejected or skipped row. Keyword search still finds it.
  - **Changing the embedding size:** a database whose vector column has a different size turns semantic search off, with a warning, instead of mixing sizes.
  - **Ranking:** the semantic ranking is one of the lists hybrid search fuses (below).

**Hybrid search** fuses the ranked lists with Reciprocal Rank Fusion: each document scores `sum(weight / (rrf_k + rank))` over the lists it appears in.
  - **Lists:** the Settings-driven keyword ranking (every match), the semantic list (the `candidate_limit` nearest documents with at least `min_vector_similarity`), and BM25 on the `lakebase` engine.
  - **Defaults** come from the evaluation below. Keyword weight 0.7 and `rrf_k` 20 sit in the middle of a flat optimum (keyword weight 0.3–0.7, `rrf_k` 5–30).
  - **BM25 is off** (`bm25_weight: 0`). On the evaluation catalog, BM25 alone scored below the Settings ranking, and any weight above 0 lowered hybrid recall. Its corpus statistics are weak on short texts, so try it on large catalogs with long descriptions and check with the evaluation.
  - **Settings:** Settings → Search → Hybrid, or the `hybrid` block of `search_config.yaml`. They apply on the next search.
  - **Mode:** `auto` (default) is hybrid when semantic search is on, keyword-only otherwise. `lexical`, `semantic` and `hybrid` force one.
  - **Results:** `total_count` and facets cover every keyword match plus the documents only the other lists found. Pagination is exact. `relevance_score` is the fused score. List queries (`*`, empty) and `tag:` queries are unchanged.
  - **Similarity floor:** `min_vector_similarity` depends on the embedding model. 0.55 is calibrated for `databricks-gte-large-en`, so that nonsense queries return nothing. Re-check it with the evaluation below when changing models.

**Search evaluation** (`backend/src/tests/eval`): 38 labeled queries over the retail demo catalog, in four kinds: exact names, plain language, zero-overlap paraphrases and typos. `test_search_hybrid_eval_pg.py` reports recall@5 and MRR per mode and category. The embeddings are real `databricks-gte-large-en` vectors recorded in `search_eval_embeddings.json`, so CI needs no endpoint. After changing the catalog, the queries or the embedding text, re-record them:

```bash
cd src/backend
hatch -e dev run python -m src.tests.eval.search_eval record --profile <databricks-profile>
```

To run the Postgres search tests against your local server:

```bash
cd src
SEARCH_TEST_PG_URL="postgresql+psycopg2:///postgres?host=/tmp" \
  hatch -e dev run pytest backend/src/tests/integration/test_search_*_pg.py
```

The tests create and drop their own throwaway schema.

The `lakebase` engine tests also need a Lakebase branch with Lakebase Search enabled. Use a throwaway branch, never the app's `production` branch. The password is a short-lived OAuth token from `databricks postgres generate-database-credential <endpoint>`, URL-encoded together with the user name:

```bash
SEARCH_TEST_LAKEBASE_URL="postgresql+psycopg2://<user>:<token>@<endpoint-host>/databricks_postgres?sslmode=require" \
  hatch -e dev run pytest backend/src/tests/integration/test_search_bm25_pg.py backend/src/tests/integration/test_search_engine_pg.py
```

The semantic-search tests use a deterministic fake embedder and need pgvector (or the Lakebase URL above). To also check the real endpoint, set `SEARCH_TEST_EMBEDDING_PROFILE` to a Databricks CLI profile; `SEARCH_TEST_EMBEDDING_ENDPOINT` defaults to `databricks-gte-large-en`:

```bash
SEARCH_TEST_PG_URL=... SEARCH_TEST_EMBEDDING_PROFILE=<profile> \
  hatch -e dev run pytest backend/src/tests/integration/test_search_embeddings_pg.py
```