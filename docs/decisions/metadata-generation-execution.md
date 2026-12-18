# Metadata Generation — Execution Model

**Date**: 2026-10-22
**PRD**: [`docs/prds/prd-metadata-generation.md`](../prds/prd-metadata-generation.md)

## Decision

Generation Runs execute [dbxmetagen](https://github.com/databricks-industry-solutions/dbxmetagen) as an Ontos background job (`src/backend/src/workflows/metagen_generate/`), not inside the app process. The job pins dbxmetagen to a reviewed commit (it is not on PyPI), runs it with `apply_ddl=false`, lets it write its own Delta output into the app's deploy-time catalog and schema (those of the app volume, else `DATABRICKS_CATALOG`.`DATABRICKS_SCHEMA`), and finally writes normalized rows to a Delta staging table `metagen_results` keyed by the Ontos run id.

The **app** — not the job — ingests `metagen_results` into its own `metagen_suggestions` table via the SQL warehouse, and derives run status from the Jobs API. The job never connects to the Ontos database.

## Alternatives considered

- **Native in-app LLM loop** (as the Ontology Generator does). Rejected: duplicates dbxmetagen's prompt engineering, batching and sampling logic, and forfeits its improvements; dbxmetagen depends on Spark, which the app does not have.
- **Job writes directly to Lakebase** (as `dqx_profile_datasets` does). Rejected: couples the job to the Ontos schema, fails in local development where the database is not reachable from Databricks compute, and leaves no durable copy of raw results in Unity Catalog.
- **Ingest from a customer-deployed dbxmetagen bundle.** Rejected: no control over versions, run correlation or permissions; two deployments to operate.

## Consequences

- The dbxmetagen output-format adapter lives in one place (the job's normalization step); a dbxmetagen upgrade only touches the job.
- Run status is only as fresh as the last Jobs API refresh: the run page refreshes on demand while open, and the `JobsManager` background poller is the backstop.
- `ingest_results(run_id)` must be idempotent because both paths can call it.
- A SQL warehouse (`DATABRICKS_WAREHOUSE_ID`) is required for ingestion.
- The app service principal needs write access on the app schema and `SELECT` on target tables (see `uc-grants-for-app-sp.md`).
- dbxmetagen is under the Databricks License, the same as Ontos; it is credited in `NOTICE` and installed at runtime, not bundled.

## Run scope and limits (v1.2)

- **The job gets exactly the caller's tables.** At start, the selection is resolved with the caller's own (OBO) UC access into the `catalog.schema.table` names the caller can read. The job, which runs as the app SP, receives them as a JSON array in its `table_names` parameter and takes only 3-part entries; it never expands a catalog or schema name itself. A JSON array keeps a comma, which UC allows in names, inside its name. dbxmetagen takes its tables as one comma-joined string, so the job skips a table whose name contains a comma rather than hand it on.
- **Parameter cap.** The JSON array may be at most 10,000 characters; a larger selection is refused with `metadata_generation_selection_too_large`. A run covers at most **199 tables** (`metadata_generation_too_many_tables` beyond): the longest realistic name is 47 characters (three 15-character parts and two dots), each entry adds 3 (quotes and a comma), and (10,000 − 1) // 50 = 199. A run's table list passed through a table the job reads (no size cap) is planned for v1.3.
- **Overlap lock.** dbxmetagen's log has no run id, so the job attributes its output by table and time. A run is therefore refused (`metadata_generation_overlapping_run`, or `metadata_generation_overlapping_own_run` for the caller's own run) while another active run's selection covers any of its objects, including a cancelled run whose job hasn't ended yet. The lock is per selected object: a run over a whole catalog blocks every other run in that catalog until its job ends (at most the job's 2-hour timeout). The caller's UC access is checked first, so the refusal never concerns an object the caller can't read, and another user's run is not named. A finer-grained lock is planned after v1.2.
- **Concurrency.** The job allows 3 concurrent runs (`max_concurrent_runs`) and has queueing enabled, so a further run waits in the job queue instead of being skipped. Time in the queue doesn't count towards giving up on a run whose job status can't be read. A run is only started when the job's installation is `installed`.
- **Cancel** is refused with `metadata_generation_run_ingesting` once the job has succeeded or a results load was attempted (`ingest_attempts > 0`): the generated descriptions are loaded instead of being discarded.
- **Visibility.** A user sees their own runs and their suggestions; a `metadata-generation` feature admin sees all runs.
