# Data Quality

Data quality in Ontos is split into **two parallel systems** that interact at
specific seams. Customers consistently get confused here — they assume the
quality checks on the contract are also the execution results, and they ask
where DQX-style profiling output lives. The short version: the contract
holds *definitions*; a separate per-entity store holds *measurements*; the
DQX workflow is the most-integrated execution path; everything else lands
via the `external` source.

## What you see in Ontos

### The two systems at a glance {#two-systems}

| System | What it stores | Where you see it |
|---|---|---|
| Contract quality checks | Check **definitions** — the rule, dimension, severity, threshold | Contract detail page → **Quality Rules** section: per-object and per-column check rows authored by the Steward. The contract page also has a **Profile with DQX** button (the action that generates these rules) |
| Per-entity quality measurements | Check **measurements** — score, pass/fail, when, by which engine | Data Product detail page → **Quality panel**: rolled-up scores by dimension and source |

A contract that has 12 checks defined and zero measurements is normal —
the contract is the design intent, the measurements are what actually
happened last Tuesday at 03:00.

### DQX integration — what you do, step by step {#dqx-flow}

DQX is the most-tightly-wired integration. It is a complete loop, not a
one-shot.

**Step 1 — Steward kicks off profiling.** On the contract detail page,
click the **Profile with DQX** action. This launches a background
profiling workflow.

**Step 2 — Workflow profiles a sample.** For each schema in the
contract, the workflow profiles a sample of the underlying data
(approximately 10% of rows, capped at 5,000) and proposes quality
rules from what it observes.

**Step 3 — Suggestions appear inline.** The proposed rules land as
**pending suggestions** visible on the contract's Schema tab next to
the corresponding columns. They are *not yet* real checks — they're a
draft waiting for your review.

**Step 4 — Review and accept.** From the contract's Schema tab, you see
each pending suggestion inline with the column it targets. **Accept** to
promote it to a real check; **Reject** to dismiss; or **Edit** to
modify thresholds before accepting.

**Step 5 — Periodic re-measurement.** Later runs of profiling (or any
quality engine configured against the contract) re-measure the columns
and post new measurements against the right contract source.

**Step 6 — Rollup feeds the Quality panel.** The Data Product detail
page Quality panel averages the latest measurement per dimension and
shows the overall quality score, the per-dimension breakdown, and the
per-source breakdown.

**Step 7 — Subscribers get compliance alerts.** A subscription to a
data product implicitly subscribes the consumer to compliance alerts
for the bound contracts. When a measurement at `error` severity fails,
subscribers are notified via the configured notification channels.

Profiling-run state surfaces inside Ontos — if a profiling run fails,
the contract page shows the failure status and the error so you don't
have to drill into the Databricks Workflows UI to find out what went
wrong.

### Where quality surfaces in the UI {#where-it-surfaces}

- **Data Product detail page → Quality panel.** Reads the rolled-up
  quality summary for the contracts bound to the product. Shows
  per-dimension scores and per-source breakdown. This is the "is my
  product healthy?" view.
- **Data Contract detail page → Schema tab.** Shows per-check
  *definitions* attached to each schema object / property, plus
  *suggested* checks pending review from the most recent profiling run.
  This is the "what does the contract require?" view.
- **Subscription compliance alerts.** A consumer who subscribes to a
  data product receives notifications when the bound contract's quality
  checks fail at `error` severity. The channels are configured per
  notification type.

### External quality sources {#external-sources}

Customers running their own DQ pipelines outside Ontos can still get
their results to show up in the Quality panel. The supported sources
the platform recognizes:

- **Manual** — entered by hand (a Steward filling in a one-time number).
- **dbt** — dbt test results. Supported as a source value; the dedicated
  import path is not yet shipping in the current Ontos version, so use
  the external path below in the meantime.
- **DQX** — the integrated path described above.
- **Great Expectations** — same status as dbt.
- **Soda** — same status.
- **External** — a deliberate catch-all. Custom DQ pipelines can post
  measurements through the public quality API and the rollup treats
  them like any other source.

If you have an organization-standard DQ tool that isn't on this list,
the recipe is: post your results through the external source, populate
the dimension and score, and the rollup will pick them up.

## Under the hood

### ODCS check definitions on the contract {#contract-check-definitions}

A `DataQualityCheckDb` row carries:

- **Level** — `object` (whole table) or `property` (one column). Property
  checks set `property_id`; object checks leave it null.
- **Dimension** — one of the ODCS-native dimensions: `accuracy`,
  `completeness`, `conformity`, `consistency`, `coverage`, `timeliness`,
  `uniqueness`.
- **Business impact** — `operational` or `regulatory`. Drives how a
  violation propagates: operational fires consumer alerts; regulatory
  additionally flags compliance.
- **Severity** — `info`, `warning`, or `error`. Surfaces in UI badges and
  in subscriber notifications.
- **Type** — `library` (a named reusable rule), `text` (free description
  the steward fills in), `sql` (a `query` field with a SQL predicate), or
  `custom` (with an `engine` and `implementation` field for plugging in
  external tooling).
- **A family of declarative comparator fields** — `must_be`,
  `must_not_be`, `must_be_gt`, `must_be_lt`, `must_be_between_min`,
  `must_be_between_max`, etc. These are how the steward expresses "this
  metric must be greater than 0.99" without writing SQL.

Definitions ride along with the contract through its lifecycle. They are
not executed by the contract itself. Something else has to actually
measure the column and report back — see the next section.

### Rule names, metrics and arguments {#rule-names}

A library rule names what it measures with an ODCS **metric** (ODCS
v3.1.0 on; v3.2.0 keeps the same list): `nullValues`, `missingValues`,
`invalidValues`, `duplicateValues` or `rowCount`. Its **arguments** are
an object for what the metric needs, for example
`{"validValues": ["kg", "lb"]}` for `invalidValues`, or a reference table
and column. Both are stored as they are and written back on export. The
free-text **rule** of ODCS v3.0.x (and of older Ontos rules) is
deprecated in ODCS ("use metric instead"); Ontos still reads it as a
**legacy name** and shows it with a hint in the rule form.

A legacy name means a metric only through this **alias table** (any
letter case; an ODCS metric name is accepted in any letter case too):

| Legacy name | Metric | Where the name comes from |
|---|---|---|
| `nullCheck` | `nullValues` | ODCS v3.0.x examples |
| `nullCount` | `nullValues` | Ontos demo contracts |
| `notNull`, `not_null` | `nullValues` | Ontos demo contracts, rule form |
| `is_not_null` | `nullValues` | DQX check function (profiling suggestions) |
| `duplicateCount` | `duplicateValues` | ODCS v3.0.x examples |
| `unique` | `duplicateValues` | Ontos demo contracts |
| `is_unique` | `duplicateValues` | DQX check function |
| `validValues` | `invalidValues` | ODCS v3.0.x examples |
| `rowCountCheck` | `rowCount` | Ontos demo contracts |

These names are **known but have no single metric**, because their
operator holds the value list, pattern or range that ODCS keeps in
`arguments` or in an operator with another meaning: `enumValues`,
`regex`, `pattern`, `rangeCheck`, `min_max`, `is_in`,
`is_not_null_or_empty`. They stay as they are until someone rewrites
them with a metric and arguments. Any other name is **unknown**: saving
the rule warns about it, and the contract's rule validation lists it.

On export, a v3.1.0 or v3.2.0 contract writes `metric` (the stored
metric, else the legacy name's metric through the table, else the name
as it is) and `arguments`; a v3.0.x contract writes `rule` (the legacy
name as stored, else the metric). Upgrading a contract to v3.1.0 or
later stores the metric of every aliased rule.

The database migration that added `metric` (`dq1_quality_rule_model`)
filled it for existing rules through this table and kept their legacy
names.

### Origin, fingerprint and conflicts {#rule-origin}

Every rule has an **origin**, set when it is created and kept through
saves, new versions and clones:

- `contract`: authored on the contract, imported with it or entered on
  its page (the default);
- `ontology`: derived from the ontology (SHACL shapes);
- `suggestion`: an accepted suggestion (DQX profiling suggestions too);
- `profiling`: reserved for rules a profiler writes directly.

A rule's **fingerprint** is the SHA-256 of its target (schema object and
column, any letter case) and its normalized rule: the type; for library
rules the metric (a legacy name through the alias table) and the
arguments (keys sorted, value lists as sets, JSON types kept, so the
valid values `"01"`, `"1"` and `1` are three different rules); for SQL
rules the query without its layout; for custom rules the engine and
implementation; the operators, with numbers compared as numbers (`1000`
equals `1000.0`); and the unit (`rows` when none). Name, description, severity, dimension, schedule and origin are
not part of it, so the same rule arriving from two sources gets the same
fingerprint.

The contract page lists **conflicts** between sources under *Rule
validation* (and `GET /api/data-contracts/{id}/quality-rules/validation`
returns them):

- `threshold`: the same rule on one target from two or more origins with
  different thresholds. Tiers from one origin (a warning and an error
  threshold) are not a conflict.
- `required_nullable`: a column that the contract marks required while a
  `nullValues` rule from another origin lets it be null, or a nullable
  column that such a rule requires.

For gating, the contract wins: its rule for a threshold conflict, the
column's `required` flag for the other.

### From ODCS rules to DQX checks {#odcs-to-dqx}

DQX runs a contract's rules as *check metadata*: one dict per check with a
`check` (`function` and `arguments`), a `criticality` (`error` or `warn`), a
`name` and `user_metadata`. `src/backend/src/utils/odcs_dqx_translator.py`
turns each stored rule into one or more such checks. It is pure (no database,
no DQX import), so the executor and a checks-file export share it. The mapping
follows DQX's own reading of ODCS library metrics, so a contract means the
same in Ontos and in DQX:

| Rule | DQX check |
|---|---|
| `mustBe: 0` on `nullValues`, `missingValues`, `invalidValues`, `duplicateValues` | the row-level checks `is_not_null`, `is_not_in_list` (missing values), `is_in_list` (`validValues`), `regex_match` (`pattern`), `is_unique` (a column, or the `properties` of a table rule): they point at the failing rows |
| `mustBe`, `mustNotBe`, `mustBeGreaterOrEqualTo`, `mustBeLessOrEqualTo` | `is_aggr_equal`, `is_aggr_not_equal`, `is_aggr_not_less_than`, `is_aggr_not_greater_than` over the count (`unit: rows`) or the percentage (`percent`) of bad rows, or over `COUNT(*)` for `rowCount` |
| `mustBeGreaterThan`, `mustBeLessThan`, `mustBeBetween`, `mustNotBeBetween`, and every threshold of `duplicateValues` | a dataset-level `sql_query` over `{{ input_view }}` whose `condition` is true on a violation (ranges include both ends) |
| `type: sql` | a `sql_query` comparing the query's value with each threshold; `${object}` becomes the table, `${property}` the column |
| `type: custom`, `engine: dqx` | the `check` of its `implementation` (with its `name`, `criticality` and `filter`) |

Each threshold of a rule is a check of its own. The rule's `severity` sets the
criticality: `error` (and no severity) is `error`, any other severity is `warn`.
Every check carries the rule in `user_metadata` (`check_id`, `fingerprint`,
`origin`, the target, the metric, the threshold and the dimension, the
metric's default when the rule has none), so results map back to one rule.

A rule that DQX can't run is listed with a code, never dropped silently. The
contract page shows them under *Rule validation* (`not_executable` in
`GET /api/data-contracts/{id}/quality-rules/validation`):

| Code | Why |
|---|---|
| `dqx_rule_text` | a `text` rule only describes |
| `dqx_rule_type_unsupported` | a type other than library, sql, custom or text |
| `dqx_level_contract` | a contract-level rule has no single table |
| `dqx_metric_missing`, `dqx_metric_unknown` | no metric, or a name that is neither a metric nor an alias |
| `dqx_metric_legacy` | a legacy name with no single metric (`enumValues`, `rangeCheck` ...); rewrite it with a metric and arguments |
| `dqx_metric_level` | `rowCount` on a column, or a column metric on a table (`duplicateValues` on a table needs `arguments.properties`) |
| `dqx_threshold_missing`, `dqx_threshold_invalid` | no threshold, or one that is not a number or a range smallest first |
| `dqx_unit_unsupported` | a unit other than `rows` or `percent` (`rowCount`: rows only), except with `mustBe: 0` |
| `dqx_arguments_invalid`, `dqx_pattern_invalid` | `missingValues`/`validValues`/`properties` missing or not a list of values; a pattern that isn't a regular expression or is longer than 200 characters |
| `dqx_sql_query_missing`, `dqx_sql_query_invalid`, `dqx_sql_query_unsafe` | no query; not one `SELECT` (or `${property}` on a table rule); a statement that changes data |
| `dqx_custom_engine_unsupported`, `dqx_custom_implementation_invalid` | a custom rule for another engine; an implementation without a usable `check` |

A rule is translated whole or not at all: one unusable threshold makes the
whole rule not executable.

Where ODCS leaves room, the translator reads a rule as DQX does: `missingValues`
always counts NULL, whether or not the list names it; `duplicateValues` counts
the values (or key combinations) that occur more than once, not the rows that
hold them (`[A, A, A, B, B, C]` has 2); the SQL safety check refuses the same
statement keywords DQX's `sql_query` refuses (`replace` and `use` too, so a
`REPLACE(...)` call is refused). A pattern runs as a Java regular expression in
Spark: Java syntax is fine, Python-only syntax (`(?P<name>...)`) is refused. A
`sql` rule's query must return one value; one that returns more rows or columns
fails when it runs. The tests validate the checks with DQX's own
validator, in a separate env (`hatch -e dqx run test`), since the backend
doesn't depend on DQX.

### Running the authored rules {#authored-runs}

The *Data Quality Checks* job (`data_quality_checks`) runs the rules authored
on the contracts in scope with DQX:

- **On demand:** *Run checks* in the contract's Quality Rules card, or
  `POST /api/data-contracts/{id}/quality-runs`. It needs write access to
  contracts (as *Profile with DQX*) and read access to the contract; readers get
  `403`. The job runs that contract's rules only.
- **On the job's schedule:** the contracts whose status is in the job's
  `contract_statuses` that have authored rules, next to the built-in checks.

For each contract, the rules are translated ([from ODCS rules to DQX
checks](#odcs-to-dqx)) and run per table by an **executor**. `DqxExecutor` is
the only one: it applies the checks with DQX's `apply_checks_by_metadata` and
counts the rows each rule flags. A rule fails on the rows that any of its checks
flags, each row counted once. A dataset-level check flags every row when it
fails. DQX is pinned in the job's environment only (`databricks-labs-dqx==0.17.2`).
The backend translates rules to plain dicts and doesn't import DQX.

A run writes:

- one row in `data_quality_check_runs`, with `source = 'dqx'`, `external_run_id`
  = the Databricks job run id, and who started it. Its counts are of rules:
  passed, failed, and the share passed;
- one row per rule in `data_quality_check_results`, with the rule's `check_id`,
  the failing row count and a message. A rule whose table can't be read, or
  whose check DQX can't evaluate (a missing column), gets an error result
  (`dq_table_unreadable`, `dq_check_skipped`, `dq_check_failed_to_run`) and no
  measurement;
- one measurement per rule on the contract, through the same path as
  `POST .../quality-results` ([measurements of a rule](#measurement-links)): its
  score is the share of the table's rows that pass, linked to the rule and its
  column, `source = 'dqx'`, `external_run_id` = the job run id.

A run that **succeeded** is never run again: the same job run running again
changes nothing ([runs](#runs)). A job run that runs for a run that **failed**
takes it over, and its results and measurements replace the earlier ones. That
covers a Databricks repair of a failed or cancelled job run, and a start that
timed out in the app after Databricks had started the job. A run of another job
run is not taken over, even while it is in progress. A contract save while the
checks run is seen when the run records: a rule the save deleted, or changed
under the same id, keeps its result (history) but gets no measurement; a rule
it recreated with the same definition is measured as the new rule. A run the
app ended meanwhile (lost, or its start failed) keeps no results. Schema
objects are told apart by id, so two tables of one name each run their own
rules.

A run is `pending` until its job run starts, then `running` until the job ends
it (`succeeded` or `failed`). As for profiling runs, the app also ends a run
from its job run's state when the runs are read (the Quality Rules card polls
them):

| `error_code` | Why |
|---|---|
| `quality_start_failed` | the job couldn't be started |
| `quality_run_not_started` | pending for more than 5 minutes without a job run |
| `quality_job_failed` | the job run failed (Databricks' state is in the message) |
| `quality_job_canceled` | the job run was cancelled |
| `quality_run_lost` | Databricks no longer reports the job run (deleted), 24 hours after the start |
| `quality_run_failed` | the job failed while running the rules |

A start is refused with a code: `quality_run_no_executable_rules` (400: no
rule DQX can run, see *Rule validation*), `quality_run_in_progress` (409),
`quality_run_job_not_enabled` (409), `quality_run_jobs_unavailable` (503),
`quality_run_job_start_failed` (502, the run is failed).

The built-in property checks of the job (required, unique, range, length,
pattern) keep running on its schedule, in runs without a source. Whether they
become suggestions is decided in #2237.

### Per-entity measurements and rollup {#measurements-and-rollup}

A `QualityItemDb` row is generic: scoped by `entity_type` (one of
`data_product`, `data_contract`, `asset`, `data_domain`) and `entity_id`.
Each row records one measurement at one moment by one source.

The row carries:

- `score_percent` (0–100)
- `checks_passed`, `checks_total`
- `measured_at` (timestamp)
- `dimension` — same enum as the contract-check dimension
- `source` — one of `manual`, `dbt`, `dqx`, `great_expectations`, `soda`,
  `external`. (See [external sources](#external-sources) above.)
- `external_run_id` — the source's run (optional, see [runs](#runs))

#### The rollup rule {#rollup}

One rule computes the entity summary (`GET .../quality-items/summary`) and
the product rollup (`GET /api/data-products/{id}/quality-summary`). It lives in
`src/backend/src/utils/quality_rollup.py` and is unit-tested there:

1. **Latest.** For each entity, source, dimension and rule (`check_id`; none
   for a measurement of no rule), only the latest measurement counts.
   Measurements taken at the same moment are averaged.
2. **A source's score** for a dimension of an entity is the average of its
   latest values, one per rule.
3. **A dimension's score** is the average of the source scores. Each source
   counts once per entity, however many rules it reports. One engine
   reporting a dimension after another doesn't hide the other's value:
   `dqx` at 90 % and `dbt` at 70 % give `completeness` 80 %.
4. **By source** is each source's average over its dimension scores.
5. **Overall** is the average of the dimension scores.

For a product, the rows of the product and of the contracts on its output
ports go in together. Each (entity, source) pair counts once per dimension.
The Quality panel shows the overall score, the scores by dimension (in its
tooltip) and the scores by source.

#### Runs: idempotent posts {#runs}

A measurement may carry the source's `external_run_id`. Measurements with a
run id are written per (entity, source, dimension, rule):

- **The same run posted again** changes nothing. The answer is `200` with
  the stored measurement, and no new row is written.
- **A newer run** of the source updates the source's measurement in place,
  also with `200`. Newer means its `measured_at` is not before the stored
  one, and a missing `measured_at` counts as now. An older run that arrives
  late changes nothing.
- **Sources that keep history** append one row per run instead. Re-posts of
  a run are still ignored. They are listed, comma-separated, in the
  `QUALITY_HISTORY_SOURCES` setting (e.g. `dbt,soda`). The rollup still takes
  each source's latest run.
- **Without a run id** (manual entries, and every row written before this
  existed), measurements are appended as before. A run never updates them.

A unique index (`ux_quality_items_run`) keeps a run at one row per source,
dimension and rule, even when the same run is posted twice at the same time.
Editing a measurement so that its run would get a second row is refused
with a `409` (`quality_item_run_duplicate`).
`POST /api/data-contracts/{id}/quality-results` takes an `external_run_id`
for the whole run, and the same rules apply to each rule's measurement. It
answers `201` when the run wrote a new row and `200` when it wrote none. A run
with two results for one rule and dimension is refused with a `400`
(`quality_result_check_duplicate`), since it has one measurement of each.

Deleting a rule keeps its measurements and clears their link. Such a row
keeps the rule's fingerprint and leaves the run index, so deleting several
measured rules of one run, or a contract save that recreates them, works.
A save links the rows to the recreated rules again. If two rows of one run
would go to the same rule (two rules with one fingerprint, one of them
kept), the first gets it and the other stays without a rule. Posting the
run again for a recreated rule links its old row to it, so no new row is
added.

Crucially, a data product does **not** own quality directly. The product's
Quality panel is a view over the contracts it binds. If you want quality
to show up on a product, attach a contract to one of its output ports and
let measurements flow into that contract.

### Measurements of a rule and a column {#measurement-links}

A measurement can name the rule it measured (`check_id`, a contract
quality check) and the column (`property_id`, a contract schema property),
so a score drills down to the check and the column behind it. Both are
optional:

- A rule's measurement gets the rule's column: a column rule's measurement
  has both links, a table rule's only `check_id`. A column sent with a rule
  must be that rule's column.
- The links belong to the measured entity: a contract's own rules and
  columns, or for a data product, those of the contracts on its output
  ports. Measurements of assets and domains name no rule or column.
- `check_fingerprint` keeps the rule's fingerprint
  ([origin and fingerprint](#rule-origin)) from when it was measured.
- Deleting a rule or a column keeps its measurements (they are history)
  and clears the link. The Quality panel then shows "Rule removed".
- Contract saves that recreate rules and columns keep the links: the
  editor's schema save and the page's rule list. A link follows its rule by
  row id, else by target and fingerprint, else by target and name, and the
  column by its table and column names.

A run reports its results with
`POST /api/data-contracts/{id}/quality-results`, which needs data-domains
write access and read access to the contract, like creating a quality item.
The body is `{source, measured_at, results: [...]}`. Each result names its
rule by `check_id` or `fingerprint` and gives a `score_percent`, a
`checks_passed`/`checks_total` count, or `passed`. Each result becomes one
measurement of the contract, linked to the rule and its column, with the
rule's dimension. Nothing is written when a rule isn't found or a result
has no score. The answer is a coded 400 (`quality_item_check_not_found`,
`quality_result_score_missing`).

### Data quality freshness of assets {#dq-freshness}

A table or view asset's maturity gates can read when data quality last ran on
it. The fields come from the asset's quality items
(`entity_type = 'asset'`), of any source:

- `last_dq_run_at`: the latest `measured_at`, or null;
- `days_since_last_dq_run`: whole days from then to the evaluation, or null;
- `dq_run_source`: the source of that item;
- `has_dq_run`: whether there is one.

**`measured_at` must be the run's time, not the time it was posted.** An
item posted late with an older `measured_at` doesn't move the last run back.
Anything that reports a run writes an item: an external job through
`POST /api/entities/asset/{id}/quality-items` (with an `external_run_id`, see
[runs](#runs)), or Ontos itself.

The value moves with the clock, so a level that uses it changes only when the
asset is evaluated again. That happens when one of its quality items is
created, updated or deleted, and in the nightly bulk evaluation (workflow
*Nightly Asset Maturity Evaluation*, inactive by default). A gate that fails
says why: no run was found (`maturity_dq_no_run`), or, when the run's age is
the reason, its age and source (`maturity_dq_run_stale`). Writes in a burst
(one item per dimension or rule) queue one evaluation. The asset's Quality panel shows the last run and a
*Stale* hint when such a gate fails.

Phase 1 reads only the Ontos quality store. Reading DQX results tables or Unity
Catalog data quality monitoring into it is a separate step.

### DQX workflow internals {#dqx-internals}

The Profile with DQX action launches the `dqx_profile_datasets` workflow.
For each schema in the contract, the workflow uses
`databricks.labs.dqx.profiler.profiler.DQProfiler` to profile a sample
(10% sample, capped at 5000 rows). It hands the profile to `DQGenerator`
and calls `generator.generate_dq_rules(profiles, level="error")` to
propose rules.

Each generated rule lands as a row in the `suggested_quality_checks`
table with `status = 'pending'`. Accepting a suggestion promotes it
into a real `DataQualityCheckDb` attached to the relevant
`SchemaObjectDb` or `SchemaPropertyDb`. Later periodic profiling runs
write `QualityItemDb` rows with `source = 'dqx'`.

Profiling-run state is tracked in `data_profiling_runs`. Each run has a
`status` (`running` / `completed` / `failed`) and a `summary_stats` blob.
A failed run surfaces `status = 'failed'` plus an `error_message`.

### DQX → ODCS dimension mapping {#dqx-odcs-mapping}

DQX has its own rule names. When suggestions are written, those names map
to ODCS dimensions:

| DQX rule name pattern | ODCS dimension |
|---|---|
| `is_not_null` | `completeness` |
| `is_in`, `min_max`, `pattern` | `conformity` |
| `is_unique` | `uniqueness` |
| anything else | `accuracy` (fallback) |

This means a profiling run will populate several dimensions at once for a
typical column. The fallback to `accuracy` is intentional — it ensures
every DQX rule lands somewhere on the ODCS scale even if there's no
obvious mapping.

### External source enum and write path {#external-source-internals}

The `source` enum supports `manual`, `dbt`, `dqx`, `great_expectations`,
`soda`, `external`. For the engines whose dedicated importer isn't
shipping yet (`dbt`, `great_expectations`, `soda`), the practical path
today is to write `QualityItemDb` rows via the manager with
`source='external'`, populate the dimension and score, and let the
rollup pick them up. This is the same path the integrated engines use;
the only difference is which workflow writes the rows.

## Common questions {#common-questions}

**"How do DQX checks made outside Ontos surface inside Ontos?"**

Two paths. (1) If your external DQX pipeline writes back to the
`QualityItemDb` table via the manager with `source='dqx'`, they show up in
the product's Quality panel automatically. (2) If your pipeline writes to
its own custom delta tables, those results are invisible to Ontos until
something translates them into `QualityItemDb` rows. There is no current
shipping job that reads from arbitrary external DQX delta tables.

**"If I accept 14 suggested rules from a profiling run, do they go back
into the contract YAML?"**

Yes — at least within Ontos. Accepting a suggestion promotes it from
`suggested_quality_checks` to a real `DataQualityCheckDb` row attached to
the contract's schema object or property. The contract's ODCS export
includes those checks. If you maintain a YAML copy of the contract in
your workspace (indirect-delivery via volume), the next contract version
generated by Ontos will reflect the new checks. The seam between Ontos's
DB-of-record and an externally-edited YAML is a place where teams need to
pick one as authoritative — see
[data-contract-lifecycle.md](data-contract-lifecycle.md#editor-of-record).

**"Does Ontos own DQ execution or just observe results?"**

For DQX it owns execution (the workflow runs from the contract page and
writes back). For everything else, Ontos prefers to *observe* — it
expects the engine of record (your dbt project, your Great Expectations
suite, your Soda checks) to write its results to `QualityItemDb` and lets
the rollup do its work. Customers who want Ontos to be the orchestrator
of all DQ runs are at a sharp end of the spec — the current Ontos version
is biased toward observation.

**"Where do I see a failed profiling job?"**

Inside Ontos. The `data_profiling_runs` row has a `status` field and an
`error_message`. The contract page surfaces the latest run status. The
single-pane-of-glass goal is intentional — customers shouldn't need to
chase the Databricks Workflows UI to find out why a profiling job
failed.

**"Can I import dbt test results?"**

The `source='dbt'` enum exists, so the schema is ready. But the
dedicated import workflow is not currently shipping. The pragmatic path
today is to use the `external` source and write your dbt test outcomes
through the manager. Treat this as an evolving area — first-class dbt
integration is the kind of thing that becomes a discrete shipped feature
later.

## Cross-references {#cross-references}

- [Quality check definitions on contracts](data-contract-lifecycle.md#quality-checks)
- [Subscription compliance alerts](data-product-lifecycle.md#publication-subscription)
- [QualityItem](entities-glossary.md#quality-item) and
  [Quality Check](entities-glossary.md#quality-check) in the glossary
- [Bottom-up flow Step 4](end-to-end-flows.md#flow-a-bottom-up) for where
  DQ fits in the day-to-day contract-authoring journey

_Last verified against codebase: 2026-05-28_
