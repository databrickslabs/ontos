# Release Notes - Unreleased


## ⚠️ Upgrade Notes

- **assets**: asset tags live on the shared tag store, like every other entity (#1422). A migration moves each asset's tags onto the tag assignments (matched by name in the default namespace, `namespace/name` otherwise, created when missing) and drops the `assets.tags` column; there is no read-only release. API: `tags` on assets is now a list of assigned tags (`tag_id`, `tag_name`, `namespace_name`, `fully_qualified_name`, `assigned_value`, ...) instead of a list of strings. Create and update take `tags` as `{tag_fqn, assigned_value}` (as products do); omitting `tags` leaves them unchanged, an empty list clears them. An unknown tag namespace answers 422, and so does a tag the request would create with a name a tag can't have (letters, digits, `_` and `-`); an existing tag is accepted whatever its name. CSV import/export: the `tags` cell is `name` (default namespace) or `namespace/name`, with `=value` for a value, separated by `;`; in a value, `\;` is a `;` and `\\` a backslash (export writes them so; any other backslash reads as itself). The migration logs, with its value, an asset `tags` value that isn't a JSON list, since the column is dropped. The asset edit dialog and asset detail page use the shared tags panel and picker, with values, on every asset type (Column, Logical Entity, Logical Attribute and Delivery Channel included). Automation reading `assets.tags` or the `tags` strings of `GET /api/assets` must read the assignments instead.
- **ontology**: the `BusinessTerm` class is retired (#970); concepts and semantic links are the one way to describe an entity with a business concept. On upgrade, every `Business Term` asset moves to the built-in asset type **Legacy Business Term** with the same id, tags, owners, metadata and relationships (the relationship rows now name the type `LegacyBusinessTerm`). Nothing is deleted. The legacy type is retired: not offered in asset-type pickers, and new assets or retypes to it are refused. Existing assets stay readable and editable in the UI and API; bulk import updates them (an exported file re-imports), but a new row of the legacy type, or a row that moves an asset to it, is refused with `asset_type_retired`, and the ontology refuses new relationships from or to a legacy term because the class is gone. Installs without term assets get the same empty, hidden type. Asset types the ontology drops in future are kept as retired while they still have assets, instead of being deleted with them. `hasTerm` and `relatesTo` can no longer be created; existing rows still count. The maturity gate "Business terms linked" (`business_term_count`, the key stored rules use) now counts a product's semantic links and "Has Concepts" links; legacy term links still count, so scores do not drop on upgrade, but new term links cannot be created, so a product needs a concept link to gain that point. `belongsToDomain` now also applies to Logical Attribute, Dashboard, ML Model, API Endpoint, Stream and Notebook.
- **tags**: a value assigned to a tag that defines `possible_values` must be one of them. `tags:set`, `tags:add` and the entity create and update routes answer 422 otherwise and save nothing. Stored values are not re-checked on saves that leave them unchanged, and an empty value still clears the stored one. In Settings > Tags, emptying the possible values of a tag now clears them (before, the old list was kept). What to check: entities whose tag value is outside the tag's list; change the value or extend the list. The 422 `detail` is an object, `{code: "tag_value_not_allowed", message, params: {tag, value, allowed}}`, not a string.
- **data-domains**: the tags and their values sent on a data domain's create and update are now saved through the shared tag store (before, they were dropped without an error, and the domain dialog's value editors had no effect). A value outside a tag's possible values answers 422 and writes nothing (before, it was a 500 on create and update). Omitting `tags` keeps the stored tags; `[]` clears them. What to check: domains whose tags you expected to be saved by the dialog; re-add them once.
- **compliance**: compliance runs read data products and data contracts with the same fields as workflow rules (one entity builder), so `has_owner`, the counts, `quality_check_count`, `certification_level`, `is_published`, `entity_type` and `maturity_level_order` now exist in runs too. New fields: `owner_team_name`, `owner_emails`, `domain_name`, `domain_id`, `concepts`, `concept_iris`, `concept_labels`, `concept_count` and `has_concepts` (for products, contracts and domains); new function `HAS_CONCEPT(iri_or_label)`. Keys that changed in compliance runs: `domain` on a data contract was always null and is now the primary domain's name (before it read a removed column); `domain` on a product stays the primary domain name. `description` of a workflow policy check is the purpose text, as in runs. `owner` is unchanged (the owning team's id); the DSL reference said it was an email, and now says it is the team id. What to check: policies on a contract's `domain`, and workflow rules on `description`.

- **assets**: `POST /api/assets` and `PUT /api/assets/{id}` now check `properties` against the JSON schema of the asset type (from the ontology). Before, these routes did not run that check. An asset that violates the schema now gets a 422 with `Asset properties validation failed for type '<type>'` when it is created or edited; its properties must be fixed first. Bulk import checks each row the same way: a violating row is an error in the preview and in the import and is not written. What to check: the types with a schema that stored assets may not match, and the bulk-import files that set `properties` on those types. After upgrade, run `POST /api/search/rebuild-index` once: assets created, renamed or deleted through `/api/assets`, and assets written by bulk import, before this release may be missing from or still present in global search.

- **costs**: cost centers are now limited to Infrastructure, HR, Storage, Maintenance and Other. During upgrade, casing and surrounding whitespace are normalized. Existing non-standard values move to Other without losing their classification: the old value becomes the custom center name, or prefixes an existing custom name (for example `tools` plus `Licences` becomes `Tools: Licences`); combined names are truncated to the API's 255-character limit. A database check constraint rejects non-standard values after migration. Asset cost items are no longer accepted by the API or UI; existing asset cost rows remain stored but are unreachable. What to check: integrations that write cost items must use a data domain, data product or data contract and send one of the supported cost-center values.
- **teams / permissions**: team role overrides now add to a member's other roles instead of replacing them (#1245). Each feature gets the highest level that any of the user's roles grant: group roles, direct email assignment, and every team entry that applies to the user. Before, the first override found replaced all group roles. A user entry applies to that user; a group entry applies to every member of that group, not only to users who are also listed on that team by name. Feature permission checks resolve permissions the same way: `PermissionChecker`, `enforce_feature_permission`, `is_user_feature_admin`, in-handler feature checks (`user_has_feature_level`), `/api/user/permissions`, the navigation menus, search and the assistant tools. So a role granted through a team also shows in the UI. `/api/user/actual-permissions` stays based on groups and email. Team overrides grant feature permissions only: approval privileges, `can_adopt_entity_ids` (with its Admin-on-the-feature fallback), deployment policies and the Ontos admin check use only the roles the user holds directly, by group or by email. The menus follow the same rule: an `is_admin` role reached only through a team override no longer shows every menu; the user sees the menus their roles' feature grants and hidden-menu settings give. Before, it lifted all hidden menus. Without an applied role override, effective feature levels can only go up, with one exception: team entries now match by type, so a user entry whose identifier names a group no longer applies to that group's members. An applied role override (the role switcher's "act as role") still replaces everything; if its role no longer exists, the user's own roles are used. Role override changes on team entries are validated against the caller's permissions: a new override may grant at most the caller's levels and must name an existing role (403 / 422); changing or removing an override whose role grants more than the caller holds needs that role's levels or admin access to teams; setting, changing or removing a group entry's override needs admin access to teams. `PUT /api/teams/{id}/members` accepts at most 1000 members per request. What to check: any automation that changes team role overrides needs an account with enough access.
- **teams**: a team member's role override is stored by role id (`app_role_override_id`, a foreign key to the app role, cleared when the role is deleted) instead of the role name (#1453). Renaming a role keeps its overrides; before, a rename dropped them, and a role created later under the old name picked them up. Migration `ap1_team_override_role_id` maps each stored name to the role with that exact name (after trimming). A name that matches no role leaves the override empty and is logged. The migration also trims surrounding whitespace from team member identifiers (the override lookup is now an indexed `lower(member_identifier)` match). The Admin Team (and Admin Project) is seeded only once the Admin role exists, so its admin group entries always carry the Admin override; a startup without the role logs a warning and seeds them at a later startup. Team member responses add `app_role_override_id`; `app_role_override` still returns the role name. Creating or updating a member, or replacing a team's members, with a role name that matches no role is refused (422). Role matching for `role:<name>` comment audience tokens resolves the name to the role's current id. What to check: after upgrade, the warning in the migration or startup log for any override that matched no role, and the team entries that should keep a role after a rename.
- **teams**: team group entries that carry a role override become active for every member of the group on upgrade (#1245). User entries with a role override apply only to that user; one whose identifier names a group (saved with the user type) no longer applies to the group's members. At startup the backend logs one warning listing the group entries with an override, and one listing user entries with an override whose identifier isn't an email (team, identifier, role), each with a count. Nothing is changed. What to check: review the group entries in Settings > Teams, and change the type of user entries that name a group to group.
- **metadata**: the Markdown import (Settings > Domains > Import Markdown) copies each file's text into the app database. Readers then see it without access to the source volume: in search, and in the document view if they have Read-only on the entity's feature (`data-domains`, `assets` or `semantic-models`). This copy is intended: the importer decides what to publish to the readers of the entities their files name. What to check: who has Read/Write on Data Domains (they can import), and the folders they import from. The import always reads the volume as the user: a request without the user's Databricks token is refused (403 `user_token_required`), also with `ENV=LOCAL*` or `OBO_ALLOW_SP_FALLBACK=true`, where other features fall back to the app's own client, so a file only the app can read is never copied. The search index keeps the first 16,000 characters of an imported document (the document view serves the full text). A file whose path is over 1,024 bytes fails alone (`path_too_long`).

- **assets**: `POST /api/assets` and `PUT /api/assets/{id}` now check `properties` against the JSON schema of the asset type (from the ontology). Before, these routes did not run that check. An asset that violates the schema now gets a 422 with `Asset properties validation failed for type '<type>'` when it is created or edited; its properties must be fixed first. Bulk import checks each row the same way: a violating row is an error in the preview and in the import and is not written. What to check: the types with a schema that stored assets may not match, and the bulk-import files that set `properties` on those types. After upgrade, run `POST /api/search/rebuild-index` once: assets created, renamed or deleted through `/api/assets`, and assets written by bulk import, before this release may be missing from or still present in global search.
- **settings / jobs**: the Compliance Checks job now receives the app's effective LLM settings (`LLM_ENABLED`, `LLM_ENDPOINT`, and the per-run call budget of `LLM_CHECK`, #1479) as job parameters, so scheduled runs use the LLM settings saved in Settings, not only the job's own environment. A job installed before this release has no task arguments for them. Saving the general settings with a changed LLM setting updates such a job once: it redeploys the job's code and adds the arguments to the job's own compliance task, keeping its cluster, retries, other tasks and schedule. If the app lacks permission on the job, or the job no longer has its compliance task, the save shows a warning and the job keeps the old settings; reinstall it then. `PUT /api/settings` now runs off the event loop, so a save that installs, removes or updates jobs no longer blocks other requests, and its answer has a new `warnings` list (`{code, params, message}`). What to check: after upgrading, save the LLM settings once if scheduled compliance runs should use them, and look for a warning.

- **assets**: with the Unity Catalog description setting on (`UC_DESCRIPTION_WRITEBACK_ENABLED`, off by default), a save or a bulk import replaces a table, view or column comment only when the comment is empty, equal to the new description, or equal to the description before the save. Any other comment, such as one written in Unity Catalog, is kept, and the save or row gets a `uc_description_existing_comment` warning. Before, the first save replaced it. Writing a comment needs both `SELECT` and `MODIFY` on the table or view (or its ownership): Unity Catalog refuses `COMMENT ON` without `SELECT`, and the warning says so. Turning the setting on needs the admin role (`settings-general` ADMIN). Turning it off, or saving it unchanged, does not. A save or import with an empty description removes the Unity Catalog comment, as an empty description in the form already did; before, an empty CSV cell left it. Metric views are not written. Unity Catalog has no compare-and-set for comments, so a comment written there between Ontos's read and its write is replaced silently (the read-back after the write only catches a comment written after it, and a customer's edit in that short window is lost); Ontos reads the comment back after the write, and the audit records the comment before and after (a comment that changed right after the write is kept and gets the same warning). When the comment can't be read back after a write (timeout or error), the write is reported as unverified (`uc_description_write_unverified`) and the asset shows as not in sync until a later save checks it; the audit records `verified: false`. A new asset's description is written on create too, not only on update and import. A bulk import spends at most 120 seconds on Unity Catalog calls; rows after that get a `uc_description_import_time_budget` warning. The budget can be overrun by the first request of a statement (it has no timeout of its own) and about a second of polling per row. Comments are compared with line endings and trailing blanks ignored, so a comment Unity Catalog normalised still counts as the one Ontos wrote. A single save waits at most 10 seconds for each of the two reads of the comment (before the write and the read-back, while the asset row is locked); the read-back that times out leaves the write unverified. A Column's entry in its table's column snapshot follows only a description that reached Unity Catalog. Import preview reads the Unity Catalog comments as the user, within the import's row and time limits, and flags each row whose import would write a comment (`uc_description_import_writes_uc`), replace one (`uc_description_import_replaces_uc`) or keep another one (`uc_description_import_keeps_uc`); metric views are not flagged.
- **workflows**: rules on `tag_count`, `has_tags` and `HAS_TAG` / `TAG` now see the tags assigned to data products and data contracts. Before, the rule object of a product or contract counted assignments under `DataProduct` / `DataContract`, while tags are stored under `data_product` / `data_contract`, and it had no `tags` field: `tag_count` was always 0, `has_tags` always false and `HAS_TAG(...)` always false. This applies to workflow validation steps that read the stored product or contract (all triggers except `before_create`, `before_update` and `on_delete`) and to maturity gates. Results can change in both directions on upgrade: a rule that requires tags (`HAS_TAG('owner')`, `obj.tag_count > 0`) can now pass, so its `ON_FAIL` branch (for example an auto-assign tag step) stops running where the tag exists; a rule that requires no tags (`NOT HAS_TAG(...)`, `obj.tag_count = 0`, `obj.has_tags = false`) can now fail and fire its `ON_FAIL` branch; maturity levels with the "Tags assigned" gate can go up. What to check: in Settings > Workflows, review the active workflows on data products and contracts whose validation steps use these fields, and the maturity gates that use them.
- **workflows**: rules on `quality_check_count` and `has_quality_checks` now see the quality items of data products and data contracts. Before, the rule object looked them up under `DataProduct` / `DataContract`, while quality items are stored under `data_product` / `data_contract`, so the count was always 0 and `has_quality_checks` always false, in workflow validation steps that read the stored product or contract and in maturity gates. Results can change in both directions on upgrade, as for tags above: a rule that requires quality checks can now pass (and its `ON_FAIL` branch stops running), one that requires none can now fail, and maturity levels with the "Quality checks active" gate (`obj.quality_check_count > 0`) can go up. What to check: the active workflows and maturity gates that use these fields.
- **workflows**: stored workflows whose trigger lists an entity type that matches no event (a type that no longer exists, such as `dataset`, or a type the trigger never fires for, such as `before_update` on `data_product`) are kept as stored and not deactivated. At startup the backend logs one warning per such workflow (id, name, trigger type, entity types), and `GET /api/workflows` and `GET /api/workflows/{id}` list them in `trigger_warnings` (codes `stored_entity_type_unknown` and `stored_entity_type_unsupported`). What to check: the startup log, then pick a supported entity type for those workflows or delete them.
- **workflows**: `policy_check` steps now select entities as a compliance run does. A policy whose `MATCH` type is not the step's entity type, or whose `WHERE` doesn't select the entity, no longer applies: the step passes with `not_applicable` (and `reason: match_type` or `where`) in its result data, and the workflow follows `on_pass`. Before, only the `ASSERT` was evaluated, on the trigger payload and the stored product or contract, so such a step usually failed (for example a data contract policy on a data product workflow, or the retail "Contract Purpose Described" policy on draft contracts). A `WHERE` that can't be evaluated (for example a string compared with a number) fails the step with the error code `rule_where_evaluation_failed`, so it doesn't let a gate pass. On `before_update` gates the `WHERE` sees the stored contract with the proposed change over it, and the `ASSERT` still sees only the proposed change. `MATCH (r:review)` and `MATCH (r:data_asset_review)` both select review workflows. For data products, data contracts, domains and reviews, `WHERE` and `ASSERT` now see the entity as a compliance run does (`description` is the purpose text, `owner`, `tags` as `{name: value}`). What to check: in Settings > Workflows, the active workflows with policy checks, especially gates (`before_status_change`, `before_update`) whose policy's `MATCH` type differs from the trigger's entity types: they now pass where they used to fail.
- **compliance**: compliance runs see two corrected keys. A data product's `description` is now its purpose text (`None` when it has no description); before, it was the ODPS description row, so `LENGTH(p.description)` was an evaluation error and a rule on `p.description` could pass on an empty purpose. A review's `reviewer` and `requester` are now its reviewer and requester emails; before, they were always `None`. The review keys `asset_id` and `asset_type`, always `None`, are removed. Results can change in both directions on the next run: rules on a product's description that errored or passed on an empty purpose can now pass or fail on the purpose text, and rules on a review's `reviewer` / `requester` now see values. What to check: in Compliance, the policies that read a data product's `description` or a review's `reviewer`, `requester`, `asset_id` or `asset_type`.
- **compliance**: Unity Catalog views are now loaded as `view` entities (#1346). Before, the loader compared the SDK's table type with the string `VIEW`, which never matched, so every view, materialized view and metric view was a `table`. Existing `MATCH (t:table)` rules stop seeing views, and `MATCH (v:view)` rules start matching them; `MATCH (obj:Object)` with `obj.type IN ['table', 'view']` covers both. Materialized and metric views count as views, and `table_type` keeps the exact type. Tables and views also gain column fields for rules: `columns`, `column_count`, `columns_without_comment_count`, `column_comment_ratio` (null when there are no columns), `partition_column_count` and `partition_columns_without_comment_count`. What to check: in Compliance, review the policies that use `MATCH (t:table)` and are meant to cover views, and the results of policies on `MATCH (v:view)`, which may now report findings for the first time.
- **data-products**: the write routes now answer with the same keys as `GET /api/data-products/{id}`. This affects `POST /api/data-products`, `POST /api/data-products/from-contract`, `POST /api/data-products/{product_id}/versions`, `PUT /api/data-products/{product_id}` and `POST /api/data-products/{product_id}/clone-for-editing`. Before, their response body used the aliases of the data product model, which differ from the `GET` keys, so an API client had to read one key on write and another on read. The request bodies are unchanged. Keys that change in the response (old, then new): on the product, `api_version` to `apiVersion`, `authoritative_definitions` to `authoritativeDefinitions`, `custom_properties` to `customProperties`, `input_ports` to `inputPorts`, `output_ports` to `outputPorts`, `management_ports` to `managementPorts`, `support_channels` to `support`, `product_created_ts` to `productCreatedTs`, `draftOwnerId` to `draft_owner_id`, and the versioning keys `parentProductId`, `versionFamilyId`, `baseName`, `changeSummary` and `versionCount` to `parent_product_id`, `version_family_id`, `base_name`, `change_summary` and `version_count`. In each input port: `contract_id`, `contract_name`, `asset_type`, `asset_identifier` to `contractId`, `contractName`, `assetType`, `assetIdentifier`. In each output port: `port_type`, `contract_id`, `contract_name`, `input_contracts`, `delivery_method_id`, `asset_type`, `asset_identifier`, `contains_pii`, `auto_approve` to `type`, `contractId`, `contractName`, `inputContracts`, `deliveryMethodId`, `assetType`, `assetIdentifier`, `containsPii`, `autoApprove`; in each of its input contracts `contract_id` and `contract_version` to `id` and `version`; in each of its servers `schema` to `schema_name`. In each management port `port_type` to `type`; in each support channel `invitation_url` to `invitationUrl`; in each team member `date_in`, `date_out`, `replaced_by_username` to `dateIn`, `dateOut`, `replacedByUsername`. The UI only reads `id` from these responses and is not affected. What to check: scripts and integrations that read a product from the response of one of these routes (for example `output_ports` after `POST /api/data-products`) and update them to the `GET` keys, or read the product with `GET` after writing.

- **compliance**: the `NOTIFY` action now sends in-app notifications. Before, every `NOTIFY` in a policy run failed (no notification service was passed to the run), silently. Each recipient gets **one notification per run**: the run's failed and passed totals, up to 10 of the entities its NOTIFY actions ran for, and a link to the run results. It doesn't send one notification per entity. Recipients resolve as in workflow notification steps (emails, groups, roles, `entity_owner`; `owner` now means the entity's owners). Who a `NOTIFY` may reach depends on the policy's author. An admin (compliance ADMIN, the feature level the app resolves for the user; a role's `is_admin` flag doesn't count) may notify any target. Anyone else with compliance write access may notify `self` (the policy's author), the entity's owners, and the Notification Recipients their roles are allowed to use; any other target is refused when the rule is saved, and fails its NOTIFY action when the policy runs. What to check: in Compliance, the active policies with `NOTIFY`, especially those run by the compliance-checks job. Their recipients start receiving notifications on the next run. A notification names only the entities its recipient can read (for a role or a group, the published ones) and counts the others. Saving any change to a policy with `NOTIFY`, its name included, checks its targets against the editor, who becomes the author. Policies saved before this release have no recorded author: until an admin saves them again, only the entity's owners are allowed for them.
- **compliance**: Notification Recipients (Settings > Notification Recipients, admins only). A recipient is a named target (users, groups as `group:<name>`, app roles, and the entity's owners as `owner` or `entity_owner`, resolved per entity) with the app roles allowed to use it. Admins curate recipients, so a recipient's `owner` may reach a Unity Catalog owner that is a group; the other run-dependent keywords (`requester`, `reviewer`, `self`, domain and asset owners) can't be recipient targets. A policy refers to one as `NOTIFY recipient:'Name'`, and the rule editor offers the recipients the author may use. Disabling a recipient, or removing a role from its allowed roles, fails the NOTIFY actions that name it, with a reason; the policy stays saved. Recipient changes are in the audit log. New table `notification_recipients` and columns `compliance_policies.rule_author_email` / `rule_author_groups` (migration `s3_notification_recipients`). Groups are written `group:<name>` in a recipient and in a rule; keywords match without case, spaces and underscores (`Owner`, `Entity Owner`); a bare name that is not an email, a group or an app role fails the action (*not a known recipient*).
- **compliance**: `ASSIGN_TAG` and `REMOVE_TAG` accept a quoted fully qualified key (`ASSIGN_TAG 'governance/classification': 'confidential'`) and `ASSIGN_TAG` accepts a key without a value (`ASSIGN_TAG 'pii'`). A key-only assignment keeps the value an entity already has; `''` clears it. A value outside the tag's possible values now fails the action (*value not allowed*); before, any value was stored. Existing rules (`ASSIGN_TAG key: 'value'`) work unchanged. The run details page lists each entity's tag and notification actions and why one failed.
- **workflows**: **Reload All Defaults** keeps default workflows that a user edited, and never changes whether a workflow is active. Before, it reset every default to the shipped definition, including edits and the active flag, without asking. The page now asks first and offers an option to also reset edited defaults. New column `process_workflows.is_customized` (migration `s1_workflow_is_customized`); existing defaults last updated by a user (`updated_by` other than `system`) are marked customized, including ones that were only switched on or off. Tick the option once to bring those back to the shipped definition. Automation that calls `POST /api/workflows/load-defaults?update_existing=true` to reset defaults should add `include_edited=true` if it relied on overwriting edits.
- **workflows**: Pass and Fail steps now end a process workflow's run. Workflows built with designers before v1.1.0 can hold a link out of a Pass or Fail step that the canvas never drew; the executor followed it, so a run could go on from its Pass step into a Fail step and end as failed. That link is now ignored, reported by `POST /api/workflows/validate` as the warning `terminal_step_has_next`, and removed when the workflow is saved. Approval (wizard) workflows are unchanged. What to check: Recent Executions of workflows that ended on a Fail step right after a Pass step; they now end as succeeded.
- **workflows**: a conditional step whose condition could be evaluated now succeeds, true or false, and records `result` and `branch` (`"true"` / `"false"`). The result still picks `on_pass` (true) or `on_fail` (false), but a false condition is no longer counted as a failure, and a false condition with no step on `on_fail` ends the run as **succeeded** (before: failed). A condition that can't be evaluated fails the step and ends the run as failed; before, it followed `on_fail` like a false condition. `${step_results.<id>.passed}` of a conditional is now true whenever it was evaluated; use `${step_results.<id>.branch}`. Validation warns about a conditional without a step on one of its branches (`conditional_branch_missing`). What to check: gates (`before_*` triggers) with a conditional step that has no `on_fail`: they used to refuse the change when the condition was false and now let it through; add a Fail step on the false branch to keep refusing it.
- **uc-tag-sync**: the first full run of the UC tag sync job after upgrade changes which Unity Catalog tags Ontos manages. A tag is now removed only when the job's delivery state recorded it on that object and the tag still has the recorded value. A tag under a configured key that the job didn't record (for example an `ontos_domain` set by hand) or whose value was changed outside Ontos is kept. Before, the job matched tags by one prefix computed from the enabled tag keys (`x_ontos_` when they shared none): with keys such as `ontos_domain` and `agent_readable` it no longer saw the tags it had written, and with a single key such as `ontos_domain` it also matched user tags such as `ontos_domain_team`. On that first run, recorded tags that are no longer desired are removed from linked objects, unchanged tags are no longer rewritten, and a tag write that fails is no longer recorded as delivered. An error on one object no longer stops the run, and a run that stops part way still records what it wrote. A delivery state that doesn't parse is copied to the `app_settings` key `uc_tag_sync_delivery_state.corrupt-<timestamp>` before it is replaced. While the delivery state can't be read or doesn't parse, a tag that already has the desired value is not recorded as the job's: it may have been set by hand. The cost is that a tag the job wrote before the state was lost stays on its object once that object loses its link. Tags the old logic wrote to objects that had already lost their last link are not in the delivery state and stay. What to check: run the job once with `dry_run=true` and read the `[DRY-RUN]` lines: `remove (recorded, will remove)` lists what the next run removes, `kept (customer-owned)` what it leaves alone. The job also warns when two enabled configs produce the same tag key.
- **uc-tag-sync**: a linked Unity Catalog object that doesn't exist (dropped table, schema, catalog or column) is now skipped and reported instead of failing the run, so runs that were red only because of stale links now end green. A run where none of the linked objects is found (for example a renamed or deleted catalog) still fails, with a banner. A read the job isn't allowed to do (no `USE CATALOG`) still fails the object, also when it happens while removing the tags of an object that lost its link, and when the legacy tag scan can't read a catalog (those runs end red now). The delivery state is saved every 50 objects and on any abort, but a SIGKILL (for example an out-of-memory kill) can still lose the records of up to 49 objects, which the next run then treats as unrecorded. A skipped object keeps its delivery record; after 14 full runs in a row without finding it, the record is dropped with a log line, and tags it recorded are left as they are if the object comes back. The `Summary:` line gained `missing=<not found>/<linked objects tried>`, `failed_objects=` and `warnings=`; update anything that parses it. What to check: the `Skipped ... not found in Unity Catalog` lines of the next run, which list the links to fix or remove.
- **workflows**: the Workflow Designer shows problems, not only errors. **Check** (next to Save) runs the validation without saving and lists its errors and warnings in a panel; a step a warning is about gets an amber ring, and clicking the entry selects it. Warnings don't block a save: `terminal_step_has_next`, `conditional_branch_missing` (a conditional with no step on a branch) and `unreachable_steps`. The stored trigger warnings (`stored_entity_type_unknown`, `stored_entity_type_unsupported`) show on the trigger node. The workflows list marks a workflow whose stored trigger has warnings. What to check: open the workflows with the badge, or Check the gates whose conditionals have no Fail step.
- **audit**: a data product deprecated or retired through Ask Ontos or MCP (`update_data_product` with a status) is now audited as `DEPRECATE` / `RETIRE`, as the `change-status` route does; `DEPRECATE` carries the deprecation reason, sunset date and replacement. Before, the tool always wrote `CHANGE_STATUS` with only the product id and the new status, so audit log filters or alerts on `DEPRECATE` / `RETIRE` missed those changes. Other transitions are still `CHANGE_STATUS`.
- **mcp**: the team, project, domain and tag tools (MCP and Ask Ontos) now apply the read rules of their REST routes to the caller. `search_teams` and `get_team` need Read-only on Teams, `search_domains` and `get_domain` Read-only on Data Domains, and `search_tags`, `get_tag` and `list_entity_tags` Read-only on Tags, as the matching `GET` routes; without it, the search tools return nothing and the get tools answer "not found". `search_projects` and `get_project` need Read-only on Projects and return only the projects `GET /api/projects` lists for the caller: everything for the admin groups, else the projects without an owning team or whose owning team has no domain, the projects assigned to one of the caller's teams, and those whose owning team shares a domain with one of the caller's teams. `global_search` drops the same projects and, as `/api/search`, keeps only rows of features the caller has Read-only on through their resolved roles: groups, email and team-role assignments, or the applied role override alone. A user without groups now gets what their other roles grant. Before, these tools answered any token with the tool's scope. An MCP client that calls with an API key and no forwarded user token has no user, so it now gets no projects, as `GET /api/projects` without a user; its other reads still follow its token's scopes. What to check: MCP integrations that list projects with an API key only (forward the user's token, on-behalf-of, instead), and roles without Read-only on Teams, Projects, Data Domains or Tags whose users rely on these tools in Ask Ontos.
- **data-products, data-contracts, domains, compliance policies, concepts, collections**: deleting a product, contract, domain, policy, concept or collection now also deletes its notes, links, documents (and their volume files), cost items and tags, in the same transaction (#1431). Before, these rows stayed behind and a new entity that reused the id inherited them. Also, `tags: []` on a product or contract update now removes every tag (#1435). Before, `[]` was treated as no change, so a client that sent `"tags": []` to mean "leave the tags alone" now clears them; omit `tags` instead (a missing `tags` keeps the stored tags). What to check: integrations that delete these entities and expect their notes, links or documents to remain, and clients that send `"tags": []` on a product or contract update.
- **workflows**: the two tags the shipped default workflows assign, `owner` (Naming Convention Validation, Data Contract Schema Validation) and `contains_pii` (PII Detection and Classification), are now created in the default tag namespace at startup, with the description the defaults use. Before, on an install without them, those Assign Tag steps found no tag and only updated the run context, so nothing was assigned. An existing tag with the same name is left as it is; on an existing install, check that the two tags in the default namespace have the description and status you expect.
- **workflows**: an **Assign Tag** step whose tag is not in the tag catalog now fails with `tag_not_found`, leaves the entity unchanged and stores nothing; so does an Assign Tag step whose tag lookup or write errors. Before, they passed as *(context only)* and the tag went only into the run context, so a typo in the key or a database error looked like a successful assignment. Validate and Save now also warn about an Assign Tag key that is not in the catalog. What to check: Recent Executions of workflows with Assign Tag steps; add the missing tags to the catalog or fix the key.
- **projects**: the project routes now apply the visibility of `GET /api/projects`. `GET /api/projects/{project_id}` and `GET /api/projects/{project_id}/teams`, `PUT` and `DELETE /api/projects/{project_id}`, `POST /api/projects/{project_id}/teams`, `DELETE /api/projects/{project_id}/teams/{team_id}` and `POST /api/user/request-project-access` answer 404, as for a missing project, when the caller doesn't see the project on the list; the write routes answer it before checking the caller's feature level, and an access request for such a project notifies nobody. `GET /api/projects/summary` (the project chooser's list of projects to join) leaves those projects out. `POST /api/user/request-project-access` also answers 404 for a missing project and 409 for a conflict, where it answered 500. A non-admin sees the projects without an owning team or whose owning team has no domain, the projects assigned to one of their teams, and those whose owning team shares a domain with one of their teams. A project whose owning team has no domain is now visible to every user also when no team in the workspace has a domain; before, such a project was then visible only to its teams' members, on the list, in `/api/search` and in the MCP project tools. `GET /api/user/projects` now returns every project only to the admin groups in `APP_ADMIN_DEFAULT_GROUPS`; before, any group whose name contained "admin" (for example `billing-admin-viewers`) got every project there, and `GET /api/data-products` and `GET /api/data-products/{product_id}/assets`, which take the caller's projects from the same place, gave such users the products of every project, versions not yet published included. The MCP tools `update_project` and `delete_project` (and Ask Ontos) refuse a project the caller doesn't see on the list with "not found", as the REST routes. What to check: users who request access to projects from the chooser outside their teams' domains; users with Admin on Projects through a role but not in `APP_ADMIN_DEFAULT_GROUPS`, who no longer read, edit or delete the projects they don't see on the list (add them to an admin group or to a project team); and users who relied on an "admin"-named group that isn't in `APP_ADMIN_DEFAULT_GROUPS`.
- **roles**: new home section `JOURNEY` ("Journey home"). A role that has it gets the Find, Understand, Trust, Publish and Maintain home instead of the full overview; no existing role has it, so nothing changes until an admin selects it under Settings > Roles > Privileges > Home Sections. The role editor does not combine it with other home sections; for a role or group union that has it together with Data Curation or Discovery, those sections render below the journey. Clients that validate `home_sections` against a fixed list of values must accept `JOURNEY`. `GET /api/access-grants/my-requests` also takes an optional `status` filter (`total` counts the matching requests).
- **data-contracts**: `primaryDomainId` sent alone on `PUT /api/data-contracts/{id}` now makes one of the contract's domains primary; before, it cleared every domain. A blank domain id (`primaryDomainId: ""`, `domainId: ""`, `""` in `domainIds`) is now refused with a 400 and the code `invalid_domain_identifier`, on create and update; before, it could clear the contract's domains. A `primaryDomainId` that is not one of the `domainIds` is now refused with a 400 and the code `primary_domain_not_in_domains` (before, it fell back silently to the first domain), and so is one sent alone that is not one of the contract's domains. `POST /api/data-contracts` now reads the camelCase fields of the create body (`apiVersion`, `domainIds`, `primaryDomainId`, `dataProduct`, `descriptionUsage`, `descriptionPurpose`, `descriptionLimitations`) as well as their snake_case aliases; before, only the snake_case aliases were read and the camelCase fields were dropped silently, so automation that sends them now gets a different stored value (for example, `apiVersion: 3.0.2` used to store the default `v3.1.0`). A create or update body that sends a field under both spellings (`domainIds` and `domain_ids`) now reads the camelCase one; before, the snake_case one won. What to check: automation that sends `primaryDomainId` alone to clear a contract's domains (send `domainIds: []` instead), that sends a blank id or a primary outside `domainIds`, or that creates contracts with camelCase fields.
- **data-products, data-contracts, domains, assets, compliance policies, concepts, collections**: deleting one of them (discarding a personal draft of a product or contract too) now also deletes its comments (ratings and timeline entries too), entity subscriptions, quality items, maturity snapshots and semantic links (a contract's schema and property links too; their triples leave the knowledge graph), in the same transaction (#1483, #1384). The delete's change-log entry keeps the counts of what was removed (`removed`). Its agreement wizard sessions and term mapping suggestions are deleted too, and so are the entity relationships of a deleted product (and its output ports), contract, domain or asset (either end). Access is ended, never deleted: active access grants on it are revoked (the grantee is told after the commit, as on a manual revoke) and pending access requests are cancelled, so the rows stay as the audit. The change log and signed agreements stay. Not covered yet: deleting a team, a project or a review request leaves what is stored for it as before (a follow-up). What to check: reports or integrations that read comments, ratings, subscriptions, quality or maturity history, relationships or term mapping suggestions of deleted entities (export them before deleting), and anything that counts active grants of an entity being deleted.
- **workflows**: a workflow's scope is now applied (#1118). A workflow scoped to domains, projects or catalogs runs only for entities inside one of them: a product or contract by its assigned domains and its project, an asset by its domains and catalog, a catalog, schema, table or view by its catalog. A domain scope covers the domain's whole subtree: entities of its child domains, at any depth, are in it too. An entity with no domain (project, catalog) no longer runs the workflows scoped by it, including `before_*` gates. Before, the scope was saved but every scoped workflow fired for every entity matching its trigger. What to check: workflows with a scope other than **all**, which now fire less, and gates that must also guard entities with no domain (scope them to **all**).

- **assets**: new built-in asset type **Metric View**, a subtype of View (#1260). The startup sync creates it; no migration. A Unity Catalog import now registers a metric view as Metric View, and a re-import converts an existing View asset that Unity Catalog reports as a metric view (its relationships move with it; a failed conversion is counted as an item error and the asset stays a View). A metric view and each of its dimensions and measures can be linked to concepts, and the asset page shows its definition. The definition is read with the viewing user's token: without it the card answers 403 `user_token_required`, unless `ENV=LOCAL` or `OBO_ALLOW_SP_FALLBACK=true` (default `false`). The Unity Catalog tag sync still tags Metric View assets like views, but skips the fields of a metric view (no column tag DDL exists for them) and reports them as skipped. What to check: re-run the Unity Catalog import to convert existing metric views.
- **metric-views**: Ontos keeps a baseline of each metric view's definition and compares every definition it reads with it (#1270). New table `metric_view_baselines` (migration `c6_metric_view_baselines`, no backfill). The first definition read becomes the baseline. Drift is checked only when the definition is read (asset page, `GET /api/assets/{id}/metric-view`); there is no job. That route now also returns `baseline`, `drift` (`in_sync`, `drifted`, `unknown`) and, for a materialized metric view, `refresh` (the status of its pipeline's latest update, read with the user's token). When the definition changes in Unity Catalog, each owner of the asset gets one in-app notification per detected change. Ontos never changes the definition.
- **metric-views**: KPI consistency: Ontos fingerprints each measure of a metric view and compares the measures linked to the same concept (#1275). No migration and no setting. The parsed definition and the fingerprints are stored in the Metric View asset's `properties.metric_view` at import, at re-import and the first time the definition is read afterwards, so existing assets get them when their page is opened. That property is left out of asset reads, product dataset views and bulk export. New routes: `GET /api/metric-views/consistency` (by `concept_iri` or `asset_id`) and `GET /api/metric-views/consistency/link-check`, with Read-only on `semantic-models`. A definition is shown only if the user can read the view in Unity Catalog. The concept page and the metric view card list the groups; linking a concept to a measure shows warnings when it creates a conflict, but is never blocked.
- **metric-views**: change requests for a metric view's definition (#1276). New table `metric_view_change_requests` (migration `c7_metric_view_change_requests`). A user with Read-write on `assets` drafts a new YAML on the asset page and submits it; Ontos does not apply it to Unity Catalog. Submitting starts the new default workflow **Metric View Change Request** (trigger `on_request_definition_change`), created active on upgrade like the other request workflows: the asset's owners other than the requester approve it, else the Data Stewards and admins; the requester cannot decide their own request, and a submit is refused (the request stays a draft) if no active workflow asks for an approval. After an approval, Manual delivery notifies the owners with the `ALTER VIEW` statement (`DELIVERY_MODE_MANUAL`, default `true`); with `DELIVERY_MODE_INDIRECT=true` (default `false`, needs the Git repository) Ontos also writes `metric_views/<fqn>.yaml` and `.sql` to the Git working copy. `DELIVERY_MODE_DIRECT` is not used for this. The baseline moves only when Unity Catalog is read back with the approved definition. What to check: the approvers of the new workflow in the Workflows page if you manage request workflows.
- **uc-tag-sync**: new opt-in mapping that tags tables with the presence tag of their Unity Catalog domains (#2111). Off by default; saved configurations get the entry added, disabled, and build the same tags as before. Turn it on with the **Unity Catalog domain tags** card on the Data Domain tab of the job's tag configuration. When on, each table gets the key-only tag `SET TAGS ('<domain name>')` for every primary and additional domain linked to a Unity Catalog domain (`uc_domain_id` set); the key is the exact domain name. A name that can't be a tag key (it has `, . : - / = '`, a backtick or a backslash, outer spaces, or is over 255 characters) is skipped and named in the run output. Tables only; schemas and catalogs get no domain tag. What to check: run the job with `dry_run=true` before turning it on.
- **data-products**: the Link Asset picker of an output port now takes its asset types from the ontology, not from a fixed list in the UI (#2116). `GET /api/ontology/entity-types/relationships` returns `target_asset_types` for each outgoing relationship (additive). A port can now link Metric View, API Endpoint and ML Model assets; the old list named the last two `APIEndpoint` and `MLModel`, which match no asset type. The 422 gate of `POST /api/entity-relationships` is unchanged. If the types can't be loaded, the Link Asset button is disabled and the port shows an error with a retry.
- **connectors**: experimental, read-only Open Data Fabric (ODF) connector, **off by default** (#2131). Set `ODF_ADAPTER_ENABLED=true` (default `false`) to register it; only then does "Open Data Fabric (experimental)" appear as a connection type in Settings > Connectors. It adds no migration, job or permission. A connection points at the HTTP(S) repository of one dataset and registers it as an `ODF Dataset` asset. Ontos only reads: it checks the SHA3-256 hash of every block against the head the repository reports, which does not prove who wrote the blocks (ODF blocks carry no signature). Hosts resolving to link-local, unspecified or multicast addresses are refused; loopback and private addresses are allowed. The one part that is always on, whatever the flag: a new asset type `ODF Dataset` (subtype of Asset) that the startup sync adds to the ontology and asset-type list. Lineage and manifest evidence are not part of this release.

# Release Notes - v1.1.1

Ontos v1.1.1 is a patch release on v1.1.0 with 88 bug fixes. It adds no new features. Upgrading from v1.1.0 runs database migrations automatically.

## ⚠️ Upgrade notes

### Permissions and access

- Team role overrides add to a user's other roles instead of replacing them. Each feature gets the highest level that any of the user's roles grant, including roles granted through a team. Feature checks, `/api/user/permissions`, search and the assistant tools use the same resolution. A team group entry with a role override applies to every member of that group, and a user entry whose identifier names a group no longer applies. Changing an override needs enough access, or the call answers 403 or 422. `PUT /api/teams/{id}/members` accepts at most 1000 members per request. **What to check:** in Settings > Teams, review the group entries with an override. The backend logs them at startup, along with user entries whose identifier is not an email. Change user entries that name a group to type group. (#1452)
- Routes that call Databricks as the user (Data Catalog, Catalog Commander, schema import, Ask Ontos, the ontology generator, asset review content) answer 403 `user_token_required` when the request has no user token. They no longer fall back to the app's service principal. With on-behalf-of (OBO) authentication enabled nothing changes. **What to check:** a deployment without OBO sets `OBO_ALLOW_SP_FALLBACK=true` to keep the old behaviour. (#1257)
- An asset's notes, links, documents, costs and attachments follow the asset's access rules instead of `data-domains`. Reading them needs `assets` READ_WRITE, or a link to a data product the user can access. Changing them needs `assets` READ_WRITE, and attaching also needs `data-domains` READ. Merged metadata and attachment lists leave out rows of assets the user can't read. Search hides asset hits and their documents from users with `assets` READ_ONLY, unless the asset links to a published product they can access. Refusals are coded: `asset_read_denied`, `asset_write_denied`, `asset_not_found`. Attaching an unknown or unreadable row answers 404 `metadata_row_not_found`. The `{entity_type}` in `/api/entities/{entity_type}/...` must be one of `data_domain`, `data_product`, `data_contract`, `dataset`, `asset`, `compliance_policy`, `concept` or `collection`. Other values, including `Asset`, get 422 `entity_type_not_supported`. Data Stewards and Data Consumers lose asset metadata unless the asset links to a product they can access. **What to check:** in Settings > Roles, give `assets` READ_WRITE to the roles that should keep editing asset metadata. Find rows stored under other entity types with `SELECT entity_type, count(*) FROM metadata_attachments WHERE entity_type NOT IN ('data_domain', 'data_product', 'data_contract', 'dataset', 'asset', 'compliance_policy', 'concept', 'collection') GROUP BY entity_type`, and run the same on `rich_text_metadata`, `link_metadata`, `cost_items` and `document_metadata`. Move rows stored under another casing with `UPDATE ... SET entity_type = lower(trim(entity_type))`. (#1354)
- MCP and Ask Ontos team, project, domain and tag tools apply the REST read rules. `search_teams` and `get_team` need Read-only on Teams. `search_domains` and `get_domain` need Read-only on Data Domains. `search_tags`, `get_tag` and `list_entity_tags` need Read-only on Tags. `search_projects` and `get_project` need Read-only on Projects, and return only the projects `GET /api/projects` lists for the caller. Without the level, the search tools return nothing and the get tools answer "not found". `global_search` keeps only rows of features the caller has Read-only on through their resolved roles. A user without groups gets what their email or team roles grant. It also drops the projects the caller can't see. An API-key-only MCP client has no user, so it gets no projects. **What to check:** roles without Read-only on Teams, Projects, Data Domains or Tags whose users rely on Ask Ontos or MCP search. MCP integrations that list projects with an API key only should forward the user's token (on-behalf-of) instead. (#1465, #1799)
- Project routes apply the visibility of `GET /api/projects`. `GET`, `PUT` and `DELETE /api/projects/{project_id}`, its `/teams` routes and `POST /api/user/request-project-access` answer 404 for a project the caller doesn't see on the list. `GET /api/projects/summary` leaves those projects out. A project whose owning team has no domain is visible to every user, also when no team in the workspace has a domain. `GET /api/user/projects` returns every project only to the groups in `APP_ADMIN_DEFAULT_GROUPS`. Before, any group with "admin" in its name got them all. Data product listings take their projects from the same place. MCP `update_project` and `delete_project` refuse invisible projects with "not found". **What to check:** users with Admin on Projects through a role who are not in `APP_ADMIN_DEFAULT_GROUPS`, and users who relied on an "admin"-named group that is not listed there. (#1476)

### Workflows and approvals

- Pass and Fail steps end a process workflow's run. A link out of a Pass or Fail step that the canvas never drew is ignored. `POST /api/workflows/validate` reports it as the warning `terminal_step_has_next`, and the link is removed on save. Approval (wizard) workflows are unchanged. **What to check:** Recent Executions of workflows that failed right after a Pass step. They now end as succeeded. (#1436)
- A conditional step whose condition can be evaluated now succeeds, true or false. It records `result` and `branch` (`"true"` or `"false"`). A false condition with no `on_fail` step ends the run as succeeded. A condition that can't be evaluated fails the step and ends the run as failed. `${step_results.<id>.passed}` of a conditional is true whenever it was evaluated, so use `${step_results.<id>.branch}`. Validation warns about a missing branch with `conditional_branch_missing`. **What to check:** `before_*` gates with a conditional step that has no `on_fail` now let a change through when the condition is false. Add a Fail step on the false branch to keep refusing it. (#1436)
- Reload All Defaults keeps edited default workflows and never changes whether a workflow is active. The page asks first and offers to reset edited defaults too. New column `process_workflows.is_customized` (migration `v111_s1_workflow_customized`). Defaults last updated by a user, not `system`, are marked customized. `POST /api/workflows/load-defaults?update_existing=true` needs `include_edited=true` to overwrite edits. **What to check:** tick the option once to bring marked defaults back to the shipped definition. Automation that relied on overwriting edits must add `include_edited=true`. (#1456)
- Runs paused at an approval before the upgrade resume with the trigger's tags. Runs paused after the upgrade keep the tags their steps set. Approval decision times (`at`), assign-tag `timestamp` values and notification `handled_at` are ISO times with a UTC offset (`+00:00`). Notifications and job rows are stamped with aware UTC times. Rows stored before the upgrade keep times shifted by the server's UTC offset. The data contract freshness check now compares UTC with UTC, so a table that passed only because of the offset can start to fail. **What to check:** API clients that parse `at`, `timestamp` or `handled_at`, and old notifications that show times off by the server's offset. (#1467)
- Approvers who aren't Ontos admins can't decide their own access request or grant more than was requested (a longer duration or a higher level). `POST /api/access-grants/handle` answers 403 `own_access_request_approval`, or 400 `access_terms_*`. Ontos admins can do both, within the entity type's allowed durations (at most 365 days when the type has no duration settings). The audit entry records `override: true` with what was overridden. A request decided meanwhile answers 409 `access_request_already_decided`. A workflow decision grants or denies the access request itself. If that can't be recorded, the approval answers with a `warning` (`access_decision_failed`), and the decision is retried at the next approval or when the app restarts. **What to check:** approvers who decide their own requests, and scripts that call `POST /api/access-grants/handle`. (#1687)
- On a require-all approval step, a group or role approval leaves My actions and the bell for a member who already decided the step through another target. It no longer answers 409 `approval_already_decided`. Decisions taken before the upgrade are not backfilled. **What to check:** on a step already paused at upgrade, such a member keeps the row and the 409 until the target is filled or the step ends. (#1553)
- The shipped default workflows assign two tags, `owner` and `contains_pii`. They are now created in the default tag namespace at startup, with the descriptions the defaults use. An existing tag with the same name is left as it is. **What to check:** the two tags in the default namespace have the description and status you expect. (#1443)

### Data contracts

- Infer from Asset sets each column's ODCS logical type from its physical type. `DATE` maps to `date`, `TIMESTAMP` to `timestamp`, `INT` and `BIGINT` to `integer`, `DOUBLE` and `DECIMAL` to `number`, `BOOLEAN` to `boolean`, `ARRAY` to `array`, and `STRUCT` and `MAP` to `object`. BigQuery types are mapped too. A stored logical type that is an ODCS type still wins. Below v3.1.0 (`apiVersion` v3.0.x or v2.2.x), `timestamp` columns are inferred as `date` and `time` columns as `string`. Infer from Catalog stores the same types, so Unity Catalog type names such as `LONG` no longer reach the contract as logical types. `GET /api/assets/{id}/infer-schema` takes `api_version` (default `v3.1.0`). **What to check:** contracts built before this release keep their stored values; re-run inference to get the new types. Pass the contract's `apiVersion` for v3.0.x contracts. (#1548)
- Catalog Commander schema imports type `TIMESTAMP` and `TIMESTAMP_NTZ` columns as `timestamp` (before: `date`), `TIME` as `time`, and `INTERVAL` as `string` (before: `integer`). **What to check:** a schema imported now differs from one imported before for those columns. (#1548)
- The ODCS export no longer writes `timezone` on a `date` column or `customFormat`, because neither is an ODCS key. The values stay stored in Ontos. For v3.1.0 and later, and for v3.0.x, a column's type options (`format`, `timezone`, `maxLength` and so on) are written under `logicalTypeOptions`, not flat on the column. An array's item type is written as `items.logicalType` instead of `itemType`. An option that ODCS doesn't define for the column's type is written as the custom property `ontos.<option>`. Ontos imports both shapes. The export does not yet validate against the ODCS v3.1.0 schema; type options are tracked in #1635. **What to check:** tools that read flat type options, `itemType`, `timezone` or `customFormat` from an exported contract. (#1597, #1657)
- `timezone` on a `timestamp` or `time` column is a boolean, as in ODCS v3.1 `logicalTypeOptions.timezone`. `PUT` and `POST` accept `true` and `false` there. Saving a column in the schema property editor drops a zone name stored in `timezone` on a `timestamp` or `time` column. Put the zone in `defaultTimezone`. A `date` column keeps its zone name. **What to check:** contracts with a `timezone` string on a `timestamp` or `time` column. (#1551)
- A contract's `apiVersion` is stored and exported in the ODCS spelling: `3.0.2` becomes `v3.0.2`. This applies to `POST` and `PUT` (`apiVersion` or `api_version`, where the camelCase one wins), to ODCS file and text imports, and to self-service creation. The ODCS export writes `v<version>` for contracts stored without the `v`; the stored row is not changed. The contract Edit dialog no longer sends `apiVersion`, so saving a v3.0.x contract keeps v3.0.x. **What to check:** scripts that compare `apiVersion` with a value that has no `v`. (#1550)
- The ODCS export of a v3.x contract stored with `apiVersion` `3.0.2` (no `v`, as older builds stored it) writes its column type options under `logicalTypeOptions`, as for `v3.0.2`, and a contract stored as `3.1.0` gets the v3.1.0 option rules. Before, the options were written flat on the column, and the exported document failed the v3.0.2 schema. (#1806)
- `POST /api/data-contracts` reads the camelCase create fields (`apiVersion`, `domainIds`, `primaryDomainId`, `dataProduct`, `descriptionUsage`, `descriptionPurpose`, `descriptionLimitations`) as well as their snake_case aliases. The camelCase one wins when both are sent. On `PUT /api/data-contracts/{id}`, `primaryDomainId` sent alone makes one of the contract's domains primary. Before, it cleared all domains. `domainIds: []` clears the domains. A blank domain id is refused with 400 `invalid_domain_identifier`. A primary domain that is not in `domainIds` is refused with 400 `primary_domain_not_in_domains`. **What to check:** automation that clears domains with `primaryDomainId` alone (send `domainIds: []` instead), sends blank ids, or sends camelCase create fields, which now take effect. (#1522)
- Domain parents: setting a data domain's parent to itself or to one of its descendants is refused with a clear error. On ODCS export, an imported domain that matches no domain in Ontos is written as the contract's `domain`, and authoritative definitions given under `description` are imported. **What to check:** scripts that set domain parents, and ODCS consumers that read `domain` from exports. (#1667)

### Data products and assets

- The write routes `POST /api/data-products`, `POST /api/data-products/from-contract`, `POST /api/data-products/{product_id}/versions`, `PUT /api/data-products/{product_id}` and `POST /api/data-products/{product_id}/clone-for-editing` now answer with the keys of `GET /api/data-products/{id}`. For example `api_version` becomes `apiVersion`, `output_ports` becomes `outputPorts`, `input_ports` becomes `inputPorts`, and `support_channels` becomes `support`. Nested port, contract and team keys follow the `GET` response too. Request bodies are unchanged. **What to check:** scripts that read a product from a write response. Read it with `GET` after writing. (#1371)
- `PUT` with `"tags": []` on a data product or contract now removes every tag. Before, `[]` meant no change. Deleting a product, contract, domain, compliance policy, concept or collection also deletes its notes, links, documents (and their volume files), cost items and tags, in the same transaction. A new entity that reuses the id no longer inherits them. **What to check:** clients that send `"tags": []` to mean "leave the tags alone" should omit `tags`; a missing `tags` keeps the stored tags. Integrations that delete these entities and expect their notes, links or documents to remain need a change. (#1482)
- A `PUT` with `"tags": null` keeps the tags, as an omitted `tags` does. A `PUT` or `POST` with a tag entry that is neither a string nor an object answers 422, where it answered 500. A contract update through MCP or Ask Ontos with an unreadable tag entry is refused with `invalid_tag_entry` and keeps the stored tags. A failed tag write no longer aborts the rest of a contract update. **What to check:** clients that send malformed tag entries. (#1470)
- `POST /api/assets` and `PUT /api/assets/{id}` check `properties` against the JSON schema of the asset type. A violation answers 422 `Asset properties validation failed for type '<type>'`. An edit checks only the properties it changes. `PUT /api/assets/{id}` with `"properties": null` acts like `{}`: it clears the public properties and keeps internal ones, such as a metric view's definition. Bulk import checks each row the same way. A violating row is an error in the preview and is not written. An empty properties cell in bulk import keeps the stored properties. **What to check:** types with a schema that stored assets don't match, and bulk-import files that set `properties` on those types. Run `POST /api/search/rebuild-index` once after the upgrade. Assets created, renamed or deleted through `/api/assets`, and assets written by bulk import before this release may be missing from or still present in global search. (#1464, #1549)
- `POST /api/entities/{entity_type}/rich-texts` and `/links` ignore `is_shared` in the body. The row always belongs to the entity. Create shared notes and links with `POST /api/metadata/shared/rich-texts` and `/links`. Migration `v111_o3_unshare_metadata_rows` clears `is_shared` on rows stored on an entity. Those rows now show on their entity under its access rules and leave the shared library. Attachments that point at them are kept. **What to check:** before upgrading, list the rows the migration changes with `SELECT id, entity_type, entity_id FROM rich_text_metadata WHERE is_shared AND entity_id <> '__shared__'`, and run the same on `link_metadata` and `document_metadata`. (#1354)
- Documents uploaded before this release with the same file name on one entity, or in the shared library, share one file, and all of them download the last upload. This can't be repaired automatically. A shared file is deleted only when the last document pointing to it is deleted. New uploads get their own file. **What to check:** run `SELECT storage_path, count(*) FROM document_metadata GROUP BY storage_path HAVING count(*) > 1;` and upload the affected documents again. (#1709)
- Documents uploaded with "Shared asset" ticked before this release were stored without the shared flag, so they were in neither the shared library nor on their entity. Migration `v111_o4_shared_library_docs` lists them in the shared library. Their level and inheritable values are the defaults (50, true). **What to check:** the shared library's documents, and their level and inheritable values. (#1692)
- `on_unpublish` fires only when the product was published. A failing `on_unpublish` workflow is logged, and the unpublish answers 200 instead of 500. **What to check:** monitoring that relies on a 500 from a failing unpublish trigger. (#1273)
- Cost centers are limited to Infrastructure, HR, Storage, Maintenance and Other. Casing and surrounding whitespace are normalised during upgrade. A non-standard value moves to Other. The old value becomes the custom center name, or prefixes an existing custom name (for example `tools` plus `Licences` becomes `Tools: Licences`), truncated to 255 characters. A database check constraint rejects other values. Asset cost items are no longer accepted by the API or UI. Existing asset cost rows stay stored but are unreachable. **What to check:** integrations that write cost items use a data domain, data product or data contract and one of the five cost centers. (#1577)

### Notifications

- The bell and My actions list every pending approval, request and delivery addressed to you, newest first, plus the newest 500 of the other notifications. Before, the first 1,000 rows were read unordered. A request or delivery counts as decided by its `handled` (or `completed`) marker, which its decision now writes. Migration `v111_s3_notif_requests_handled` adds `handled` to every read `action_required` notification with an action type, except approvals. A request that was only opened before the upgrade is marked handled too. **What to check:** users who relied on informational or decided notifications beyond the newest 500 won't see them. A request to enable a background job is decided when the job is installed. On SQLite (development and tests only) the marker match is case-insensitive; Postgres matches it exactly. (#1527)

### Compliance

- The `NOTIFY` action sends in-app notifications. Each recipient gets one notification per run, with the run's failed and passed totals, up to 10 of the entities, and a link to the run results. Recipients resolve as in workflow notification steps, and `owner` now means the entity's owners. Saving or running a policy with `NOTIFY` needs admin access to compliance. A failed `NOTIFY` send is only logged; the run still succeeds, with no run warning. **What to check:** active policies with `NOTIFY`, especially those run by the compliance-checks job. Their recipients get notifications from the next run. Users with only compliance write access can no longer change the rule of such a policy. (#1448)
- `ASSIGN_TAG` and `REMOVE_TAG` accept a quoted, fully qualified key. `ASSIGN_TAG` also accepts a key without a value, which keeps the entity's current value; `''` clears it. A value outside the tag's possible values now fails the action with "value not allowed". **What to check:** rules that assign values outside a tag's allowed values now fail. The run details page lists each entity's tag and notification actions, and why one failed. (#1448)
- Unity Catalog views load as `view` entities. Before, every view, materialized view and metric view was loaded as a `table`. `MATCH (t:table)` rules stop seeing views, and `MATCH (v:view)` rules start matching them. `MATCH (obj:Object)` with `obj.type IN ['table', 'view']` covers both. Tables and views gain column fields for rules: `columns`, `column_count`, `columns_without_comment_count`, `column_comment_ratio` (null without columns), `partition_column_count` and `partition_columns_without_comment_count`. `table_type` keeps the exact type. **What to check:** policies on `MATCH (t:table)` that should cover views, and results of `MATCH (v:view)` policies, which may report findings for the first time. (#1371)

### Unity Catalog tag sync

- The first full run of the tag sync job after upgrade changes which Unity Catalog tags Ontos manages. A tag is removed only when the job's delivery state recorded it on that object and the tag still has the recorded value. A tag under a configured key that the job didn't record, or whose value was changed outside Ontos, is kept. Recorded tags that are no longer desired are removed from linked objects on that run. Unchanged tags are no longer rewritten, and a failed tag write is no longer recorded as delivered. An unreadable delivery state is copied to the `app_settings` key `uc_tag_sync_delivery_state.corrupt-<timestamp>` before it is replaced. The job warns when two enabled configs produce the same tag key. **What to check:** run the job once with `dry_run=true`. Read the `[DRY-RUN]` lines: `remove (recorded, will remove)` lists what the next run removes, and `kept (customer-owned)` lists what it leaves alone. (#1433)
- A linked Unity Catalog object that doesn't exist (dropped table, schema, catalog or column) is skipped and reported instead of failing the run. A run where none of the linked objects is found still fails, with a banner. A read the job isn't allowed to do (no `USE CATALOG`) still fails that object. A skipped object keeps its delivery record. After 14 full runs in a row without finding it, the record is dropped, and the tags it recorded stay. While the delivery state can't be read, a tag that already has the desired value is not recorded as the job's. The `Summary:` line gains `missing=<not found>/<linked objects tried>`, `failed_objects=` and `warnings=`. The delivery state is saved every 50 objects and on any abort. **What to check:** the `Skipped ... not found in Unity Catalog` lines of the next run, which list links to fix or remove. Update anything that parses the `Summary:` line. (#1473)

### MCP and Ask Ontos

- A contract or product tool run through Ask Ontos or MCP runs the contract workflows (`before_update` gates, `on_update`, `on_status_change`) and writes the same audit entries as the REST routes. A product status change is audited as `CHANGE_STATUS`. **What to check:** `before_update` gates now apply to changes made through Ask Ontos and MCP. (#1305)

### Settings and deployment

- `POST /api/settings/demo-data/load` and `DELETE /api/settings/demo-data` require the `ADMIN` permission on `settings-general`. Before, any app user could load or clear demo data. The optional `DEMO_SETUP_TOKEN` setting lets a request through when it sends the value in the `X-Demo-Setup-Token` header. The value must be at least 32 characters. A shorter value is ignored, and startup logs an error that names the setting, not the value. The audit entry records `"via": "setup_token"` or `"admin"`. **What to check:** leave `DEMO_SETUP_TOKEN` unset unless callers without the Admin role need it, and unset it once the demo data is loaded. (#1219, #1370)
- Saving Settings > General refuses a volume that can't name a Unity Catalog volume (`/Volumes/<catalog>/<schema>/<volume>` or `<catalog>.<schema>.<volume>`). `PUT /api/settings` answers 400 `volume_invalid` and stores nothing from that save. A local absolute path outside `/Volumes` is still accepted for Git exports, but document uploads with it answer 400 `volume_invalid`. A `/volumes/` path in another casing is refused as malformed. Stored values are trimmed, and repeated or trailing slashes are removed at startup. Clearing the volume takes effect at once: the app uses the `DATABRICKS_VOLUME` value it started with. Document uploads with no volume answer 400 `volume_not_configured`. **What to check:** a malformed stored volume value. Fix it in Settings > General. (#1471)

### Other

- Business Lineage: the Entities, Structure and Fields detail level now also applies to a focused path. Entities shows cards only, and Structure shows only the selected row. **What to check:** focused paths opened at Entities or Structure level. (#1585)

## 🐛 Bug fixes

### Permissions and access

- Team role overrides add to a user's other roles, and roles granted through a team now apply in feature checks (#1452).
- Follow-ups to the team role override review (#1544).
- Routes that call Databricks as the user no longer use the app's service principal when no user token is sent (#1257).
- User-token workspace clients are built without editing `os.environ` (#1255).
- Asset review content runs as the user, and token errors are translated (#1271).
- Asset notes, links, documents, costs and their change log follow the asset's access rules (#1354).
- Project routes apply the visibility of the project list (#1476).
- Non-admins see the right products, assets, home items, pickers and search results (#1673).
- Pending reviewers can read what they review, and the review queue is scoped to them (#1306).
- By-id read routes follow the same rules as the lists (#1248).
- Home cards show a 403 as empty, and the approvals queue opens for product readers (#1416).

### Workflows and approvals

- Pass and Fail steps end a run, and a false condition is a branch instead of a failure (#1436).
- Reload All Defaults keeps edited default workflows and their active flag (#1456).
- The designer keeps its layout, adds Rearrange, and tag steps assign a fixed value or none (#1451).
- A late designer load no longer drops new steps (#1445).
- `require_all` approval steps are enforced, and their refusal messages are translated (#1307).
- Step results survive an approval resume, and timestamps are stored with a UTC offset (#1481, #1467).
- Decided workflow approvals leave My actions (#1344).
- Shared approvals leave the bell and My actions for members who already decided (#1553).
- Access request approvals: owner role picker, decisions go through the workflow, with self-approval and terms checks (#1687).
- Wizard session endpoints are scoped to the session owner (#1543).
- The default workflows' `owner` and `contains_pii` tags are created at startup, so the Assign Tag steps assign them (#1443).

### Data contracts

- Infer from Asset and Infer from Catalog give each column its ODCS logical type (#1548).
- The ODCS export leaves out keys that are not ODCS keys (#1597).
- Column type options are written under `logicalTypeOptions` in the ODCS export (#1657).
- Domains picked when a contract is created are saved (#1522).
- A contract's `apiVersion` is stored and exported as `v<version>` (#1550).
- The ODCS export of a contract stored with `apiVersion` `3.0.2` or `3.1.0` (no `v`) writes its column type options as for `v3.x`, so the document validates (#1806).
- The contract picker is translated, and time columns get the date format options (#1551).
- Self-service contract deploys apply the sandbox catalog allowlist (#1272).
- Contracts created with tags keep one tag set (#1488).
- Domain parent errors are coded, and the ODCS root domain is exported (#1667).

### Data products and assets

- A product update keeps the port type (#1410).
- Maturity "Has output contracts" is evaluated on port contracts (#1412).
- Published family versions that keep a draft owner are listed (#1304).
- Tags are kept on new product versions (#1490).
- Tag values and project tags are kept when an entity's tags are saved (#1434).
- Removing the last tag of a contract or product sticks (#1470).
- Deleting an entity also deletes its notes, links, documents, cost items and tags (#1482).
- Deleting an asset removes its notes, links, documents and costs with it (#1353).
- Creating, renaming and deleting an asset update the search index again, and the asset routes use the startup-wired manager (#1464).
- An asset keeps its stored properties when it is edited (#1549).
- The asset entity type is accepted by the metadata and cost panels (#1313).
- Documents uploaded to the shared library are listed there (#1692).
- Each uploaded document gets a file of its own (#1709).
- A document upload whose change-log entry fails keeps the file its stored row points to (#1822).
- Cost centers are limited to the five supported values (#1577).
- The requester of a product status change is notified, and only the stored requester is a recipient (#1361).
- Product details show all of a product's domains (#1576).
- Relationships pick domains and concepts as targets, with one stored type name (#1454).

### Notifications

- Pending approvals stay listed past 1,000 rows (#1527).
- Notifications and job rows are stamped with aware UTC times (#1449).

### Compliance

- `NOTIFY` sends in-app notifications (#1448).
- `ASSIGN_TAG` and `REMOVE_TAG` accept quoted, namespaced tag keys (#1448).
- Unity Catalog views are loaded as `view` entities (#1371).

### Unity Catalog tag sync

- The tag sync manages the tag keys each config produces, and keeps user tags that share a spelling (#1433).
- Missing Unity Catalog objects are skipped and reported instead of failing the run (#1473).

### MCP and Ask Ontos

- `global_search` returns results to users without groups, as `/api/search` does (#1799).
- Team, project, domain and tag tools apply the REST read rules (#1465).
- The contract read rule's lookups run in a savepoint (#1457).
- The product and contract read rules apply in the tools (#1250).
- Assistant tool calls match the REST routes (#1249).
- `update_data_contract` returns the updated contract (#1253).
- The product owner rule and audit apply in the product tools (#1273).
- Contract and product tools run the contract workflows and write audit entries (#1305).
- Genie Space instructions include contract notes (#1350).
- The Unity Catalog client is built only when a tool uses it (#1256).
- Only the answer text of reasoning-model replies is read (#1201).
- The safety check has room for reasoning, and refusals are surfaced (#1369).

### Search and UI

- The team display title is indexed for search (#1357).
- Concept and property SPARQL searches bind the search text (#1485).
- Concept views are localized and use skeleton loaders (#1365).
- Concept labels show `prefLabel` or `rdfs:label` instead of IRI local names (#1670).
- Popovers inside dialogs are clickable (#1547).
- Project dialog scrolling, the products filter and CUJ fixes (#1364).
- Loading states: the self-service team check, the timeline placeholder and the knowledge graph detail error (#1654).
- The Schema Importer breadcrumb shows where it was opened from again, and the Ontology Generator breadcrumb is translated (#1583).
- Portuguese and Dutch locale parity is complete (#1285).
- List views no longer silently truncate at 100 rows (#1447).
- Assigned assets open on their detail page (#1514).
- Business Lineage arrows attach to their rows, and System nodes are drawn (#1585, #1669).
- Marketplace graph filters and simpler cards: a node click replaces the domain filter, the active filter is shown, one trust badge, people instead of emails (#1668).
- A graph domain click replaces the filter instead of adding to it (#1581).
- The app stops keeping every `TagsManager` in the searchable registry (#1530).
- Entitlements `GrantManager` works with `databricks-sdk` 0.148 (#1694).

### Settings and deployment

- Loading or clearing demo data is admin-only, with an optional setup token (#1219, #1370).
- The volume is validated on save (#1471).
- The v1.1 lock files match the Databricks Apps constraints (#1578).
- The backend lockfile's `starlette` pin matches the source lockfile (#1408).

### Other

- Two routes that always failed with 500 now work (#1274).

## Known issues

- **#1361:** on 1.1.x, any user with Read/Write on data products can approve or deny a product status change directly through `POST /api/data-products/{id}/handle-status-change`. Fixed in 1.2.0.


# Release Notes - v1.0.0 (2026-06-22)


## ✨ Features

- **tags**: the shared tag picker sets a value per tag: a select from the tag's possible values, free text otherwise. Only edited values are sent, so untouched tags keep their stored values.
- **lists**: list views keep their search, column filters, page and page size when you open an item and come back (Back, or a reload). Stored per list in the browser's localStorage, next to the sort order. The Data Products and Data Contracts "Show all versions" toggle and the Data Products "My Subscriptions" toggle, and the Asset Explorer name filter and page, are kept the same way. Stored filters for columns that no longer exist are dropped, and a stored page past the last page is clamped. Settings > Roles and Tags/Permissions, and Asset Reviews, now remember their sort order too (#966)
- **compliance-templates**: field keys and reference ids derived from a label keep accented letters (`Limitações conhecidas` gives `limitacoes-conhecidas`, not `limita-es-conhecidas`), and ß, ł, ø, æ and đ are spelled out (`Straße` gives `strasse`; also ı, ð, ħ, ŋ). Existing fields keep their ids. The template dialog flags two fields with the same reference id before saving.
- **compliance-templates**: a data product's template values travel in ODPS files as the `ontosComplianceValues` custom property (reference id to value). The export includes it only for users who may read the values, and answers 404 for a product the caller can't read, like the product page. Importing writes the values to the fields of the active data product template when the importer may fill them on that product: compliance values read/write, and admin or owner of the product (draft owner, owning team, project member), as in the UI; nulls are skipped. With the values right, what isn't written (no active template, unknown reference id, a value that doesn't fit the field, a product the importer doesn't own) is kept as `ontosComplianceValuesUnmatched`, which a later import never writes as values, the product API shows only to users who may read the values, and only a values writer can change through a product edit; without the right it is dropped. The import dialog says which values weren't written and why. Git files of a product carry both entries, so a round trip or a restore keeps them. ODCS files carry no template values.
- **maturity**: add configurable multi-level maturity assessment for data products and contracts
- **term-mapping**: ontology term suggestion, AR-based review, inline suggester
- **semantic-models**: humanize RDF source labels across UI
- **auth**: add DATABRICKS_CONFIG_PROFILE OAuth U2M fallback for local dev
- **asset-reviews**: give review requests a human-readable title
- **copilot**: make Ask Ontos sidebar resizable and align header
- **workflows**: add on_behalf_of + consumer_principals descriptors; UX polish
- **copilot**: instruct the LLM on multi-language handling (#280)
- **copilot**: ground Ask Ontos in concept docs (#280)
- **marketplace**: add Go to Details button to info dialog
- **frontend**: add webhook template-variable inspector to workflow designer
- **workflows**: add template-variable inspector endpoint and registry
- **workflows**: enrich DP trigger entity_data with output_ports + catalogs
- **approvals**: surface request details in notifications and approval dialog
- **semantic-links**: support linking concepts/properties to Assets
- **ui**: bespoke skeletons for home, settings, canvas pages (refs #297, part 4/4)
- **ui**: extend skeleton library with layout-matched helpers (refs #297, part 1/4)
- **ontology**: async generation with DB-persisted run history (#338)
- **marketplace**: add data quality badge to product tiles
- **ui**: runtime-configurable display name and favicon (#240)
- consolidate Team and Ownership model (PRD implementation)
- **roles**: seed default group bindings to match test personas
- **versioning**: role-aware family collapse, family-latest resolver, EntityVersionPicker (PRD #442 phase 3) (#467)
- **versioning**: list-view collapse with include_history toggle (Phase 2) (#447)
- **versioning**: unified version family for contracts and products
- **testing**: runtime user-persona impersonation via X-Test-* headers
- **settings**: clean up Jobs page, drop dead toggle, POC dirty-tracking action bar
- **comments**: post-time project picker in composer (#326 follow-up)
- **comments**: role audience parity with workflows (#326)
- **workflows**: KeyValueEditor UX — explicit add/edit + validation (#401 follow-up)
- **workflows**: unified workflow list + Process/Approval clarity (#279, #277)
- **workflows**: webhook step extra parameters for UC HTTPConnection (#401)
- **workflows**: filter approver roles by approval_entity (#161)
- **directory**: Phase 4 — Workflow Designer custom principals + DC wizard wiring
- **directory**: add Lakebase + File providers
- **directory**: Phase 3 — Reviews / MDM / Tags / Teams / DP+DC team-member
- **directory**: Phase 2 — Roles + Entitlements + Comments
- **workflows**: preview wizard + tame Recent Executions error column
- **directory**: Phase 1 frontend — Settings tab + PrincipalPicker
- **directory**: backend foundation for Phase 1 (Directory + Entra)
- **settings**: granular per-subpage permissions and grouped permissions UI
- **e2e**: add 104-test CUJ regression suite with multi-persona support
- **concepts**: full-page browser/detail, links, neighbourhood, robust ontology save
- **data-catalog**: server-side pagination, asset columns, hierarchy filters, expanded search
- **data-products**: scope list + update by project/team/draft-owner ownership
- **alembic**: add workflow_version migration for agreements
- **access-grants**: enrich entity_data with underlying-DP fields at trigger time
- **workflows**: trigger picker shows required permission inline
- **workflows**: rename picker labels (Fires on / Applies to) + access_grant display override
- **workflows**: trigger-picker UX polish
- **workflows**: grouped trigger picker + entity-type multiselect
- **workflows**: canonical trigger labels in workflow-labels.ts
- **workflows**: add GET /api/workflows/trigger-types catalog endpoint
- **workflows**: wire unified primary editor + scroll the step config sheet
- **workflows**: unify Primary field into required-fields editor + validate
- **workflows**: in-UI editor for user_action required_fields
- **workflows**: portable workspace dropdown via options_endpoint on user_action
- **workflows**: wire approval wizard for all for_request_* triggers (Path B)
- **assets**: scope Data Consumer asset visibility to DP-linked assets (#347)
- **knowledge-graph**: add interactive controls for layout density and labels
- **demo-data**: split demo data into 5 standalone vertical presets
- **workflows**: on_first_access trigger + per-user consent (replaces welcome disclaimer)
- **workflows**: on_behalf_of as in-wizard step type for clean audit trail
- **workflows**: subscribe on behalf of group/SP + consumer_groups + resolver fix
- **settings**: configurable welcome disclaimer with browser-flag tracking
- **workflows**: conditional field visibility in schema-driven panels
- **workflows**: complete all 25 PRD #242 user stories
- **workflows**: real PDF generation, clean tab filters, UI polish
- **workflows**: PDF download + in_app delivery for approval agreements
- **workflows**: add type badge to execution rows in Recent Executions
- **workflows**: show approval sessions on workflows page
- **workflows**: clickable stat cards + type badge on new workflows
- **workflows**: non-visual step handlers + default subscription workflow (#242)
- **workflows**: cross-workflow variable propagation (#291)
- **workflows**: immutable workflow snapshot on approval sessions (#242)
- **workflows**: wizard renderers + validation for new approval step types (#242)
- **workflows**: add grant_permissions step type (#292)
- **workflows**: approval step catalog with 6 new step types (#242)
- **workflows**: unified list with type filter, designer type selection (#279)
- **workflows**: UX clarity for process vs approval workflows
- **frontend**: grouped role dropdown and is_approver toggle for business roles
- **backend**: add business roles to workflow approver/recipient resolution
- **frontend**: add UI validation for unsupported trigger-entity combinations
- **backend**: wire missing workflow triggers across entity lifecycle
- **semantic-models**: RDF display titles, serialization, and graph i18n
- **knowledge-graph**: add label toggle, property shapes, and language-aware labels
- **contracts**: persist and surface ODCS v3.1.0 relationships, team metadata, and stable IDs
- **startup**: graceful degradation for database and workspace client failures
- **frontend**: add edge selection, deletion, and reconnection in workflow editor
- **lakebase**: support autoscale Lakebase OAuth alongside provisioned instances
- **contracts**: adopt ODCS v3.1.0 JSON schema
- **i18n**: add locale-aware formatting for ontology-derived labels
- **lifecycle**: wire certification and publication into request dialogs, workflows, and marketplace
- **lifecycle**: decouple status, certification, and publication into orthogonal dimensions
- **home**: improve Discovery section with working subscriptions
- **home**: reorganize My Actions section with grouped quick actions
- **home**: enhance Concepts tile with collection breakdown and reorder overview tiles
- **home**: add status breakdowns and compliance trend to overview tiles

## 🐛 Bug Fixes

- **home**: the Self-Service buttons on the home page stay disabled until the user's teams have loaded. Before, a click during loading skipped the team membership check and opened the dialog.
- **comments**: the comment and change timeline shows a placeholder until it has loaded, instead of briefly showing "No comments yet". It also no longer shows the previous entity's entries while another entity's load.
- **search**: in the knowledge graph search, the resource details show an error when they can't be loaded. Before, they stayed on "Loading…".
- **data-contracts**: the Self-Service dialog's Create button no longer shows "Working…" while the dialog loads its default catalog and schema.
- **ui**: lists and pickers that open from a popover inside a dialog can be clicked again, such as the contract list of a deliverable's **Link contract** dialog. Before, the list showed over the dialog but clicks went to the dialog under it: the lockfile held several copies of `@radix-ui/react-dismissable-layer`, and a dialog only lets through the layers of its own copy. The frontend now pins one copy, 1.1.19, with an npm override. Components that used another copy now use 1.1.19 too: DropdownMenu and NavigationMenu (1.1.11 before), Dialog, Toast and Tooltip (1.1.17 before)
- **assets, concepts**: the Schema Importer breadcrumb shows where it was opened from again: Assets for `/schema-importer`, Concepts > Define for `/concepts/import`. Before, it showed only Home > Schema Importer. The Ontology Generator breadcrumb is now translated.
- **assets**: creating, renaming or deleting an asset through `/api/assets` updates the global search index again. The routes used an AssetsManager without the search manager, so the index was not updated until a rebuild. Bulk import now indexes the assets it wrote, in one batch after the import commits, and a failed import leaves no index entries.
- **workflows**: decided workflow approvals leave My actions on the home page, also when the approver had opened the notification or the approval was resumed or cancelled elsewhere. A reviewer's read access to the entity through an approval ends once that approval is decided (on a require-all step, only the targets still pending keep it)
- **data-contracts**: the domains picked when creating a contract are saved. Before, the create request dropped them (`domainIds` / `primaryDomainId` were read only under their snake_case names). `POST /api/data-contracts` now reads every field of the create body by its name as well as by its snake_case alias, so `dataProduct` and `apiVersion` sent by name are stored too (before, they were dropped and `apiVersion` defaulted to `v3.1.0`). Contracts created from **Link contract > Create New Contract** now get `apiVersion` `v3.1.0` (the dialog sent `3.0.2`, without the `v`). On `PUT /api/data-contracts/{id}`, `apiVersion` and the domain fields omitted or `null` keep the stored value, and `domainIds: []` clears the domains; `primaryDomainId` sent alone now makes one of the contract's domains primary (before, it cleared all of them) and is refused (400) for a domain the contract doesn't have. A domain field counts as sent when it is present and not `null`: an empty identifier (`primaryDomainId: ""`, `domainId: ""`, `""` in `domainIds`) is refused with a 400 and the code `invalid_domain_identifier` instead of clearing the contract's domains, and the modern fields win over the legacy `domainId` (`domainIds: []` with a `domainId` clears the domains; `domainIds` or `primaryDomainId` with a `domainId` ignore the `domainId`). A `primaryDomainId` that is not one of the `domainIds` is refused with a 400 and the code `primary_domain_not_in_domains` (before, it fell back to the first domain, or to none for `[]`), as when it is sent alone, and a blank legacy `domain` name is refused like the other identifiers. These checks apply to the REST create and update (and the assistant's tools); the ODCS file upload and import keeps its lenient reading of `domainIds`, `domainId` and `domain` (an empty value counts as not sent there)
- **settings**: redact secret-shaped keys in update_settings log line (#557)
- **data-products**: surface proposed products in the steward review queue (#556)
- **data-products**: actually gate consumer reads of unpublished products (#554)
- **ontology**: persist concept_type and property metadata in RDF (#540)
- **data-products**: transition status on request-certify (#549)
- **contracts**: hide New Contract action for Data Consumer (#546)
- **catalog-commander**: allow applying a tag to a selected table (#545)
- **connectors**: Snowflake connector credential fields (#544)
- **estate-manager**: estate detail route 404 (#543)
- **contracts**: require a schema before proposing a contract for review (ONT-NEG-005) (#534)
- **semantic-models**: hide internal graphs from RDF Sources (#524)
- **compliance**: drop id requirement from POST body (#235) (#537)
- **semantic-models**: switch concept_iri routes to ?iri= to survive %2F%2F path collapse (#536)
- **data-products**: gate direct reads of unpublished products (NEG-011) (#535)
- **contracts**: reject a duplicate contract name within the same domain (#533)
- **data-products**: require a deliverable before requesting certification (#532)
- **data-products**: make products editable by creator and feature admins (#531)
- **contracts**: allow approving a contract directly from proposed (#530)
- **contracts**: surface proposed contracts to stewards; drop dead review stub (#529)
- **contracts**: persist column-level data quality rules (#528)
- **contracts**: make a creator's own draft discoverable (#527)
- **glossary**: allow choosing collection in Create Concept dialog (#526)
- **rbac**: unblock default-role seeding for tightened implicit features
- **ci**: repair type-check and backend/frontend test failures on main
- clear quick-win + test-cleanup SonarQube criticals
- resolve all 11 SonarQube blocker issues
- **alembic**: merge aa1_term_mapping, c1_maturity, g3_review_title heads
- **term-mapping**: surface inline suggestions in concept picker
- **term-mapping**: asset entity_type accepts cleanly + dialog pre-checks Databricks taxonomy when no customer ontologies are loaded
- **term-mapping**: FK types must match data_asset_reviews String PKs
- **databricks**: serialize catalog type enums as values
- **concepts**: remove duplicate Create buttons and dead Upload button
- restore upstream list_products(include_history) + expand groups in FE test
- **copilot**: replace undefined _DEFAULT_HANDBOOK_DIR in resolve-failure log
- **copilot**: stop echoing the user's question at the start of responses
- **copilot**: hide three-tier confidence labels from user-visible response
- **copilot**: strip internal citation comments from user-visible response
- **copilot**: make search_ontos_concepts path resolution layout-agnostic
- **ui**: interpolate shortName in LLM Search title (refs #240)
- **frontend**: add search + fix copy button overlap in template-vars inspector
- **workflows**: key on_request_access descriptors on access_grant not data_product
- repair failing CI checks (type-check, backend event loop, pr-title-lint) (#503)
- **ui**: replace spinners and loading text with skeletons (refs #297, part 3/4)
- **ui**: tune column counts and migrated detail skeletons (refs #297, part 2/4)
- **ui**: recover from stuck Radix body pointer-events lock
- **ui**: unify skeleton placeholders to match rendered content shape (#297)
- **demo-data**: complete schemas, add Column assets, dedupe, and add DQ checks
- **alembic**: rebase g2 ontology_generation_runs onto j1 head
- **frontend**: handle DB-down in dev + fix root layout horizontal overflow
- **demo-data**: add version_family_id to data_contracts/data_products seeds
- **authz**: decouple Ontos admin from settings:ADMIN (#404) (#458)
- **contracts**: make DataContractRead.model_validate accept ORM rows (#455) (#457)
- **security**: revert PermissionChecker on demo-data endpoints
- **security**: close residual auth gaps in settings / connections / tags / schema-import
- **workflows**: apply path_suffix in inline webhook mode (#401 follow-up)
- **workflows**: revert inline tab subtitles + sync trigger node with picker state
- **contracts**: accept ODCS v3.1.0 transformSourceObjects array
- **navigation**: keep Home link visible on home page (#425)
- **e2e**: seed certification levels on fresh DB and route workflow-editor tests to a typed designer (#423)
- **alembic**: create process_workflows tables if missing on old DBs
- **e2e**: resolve all pre-existing test failures to run clean locally
- **test**: add pytest-asyncio to dev env (#415)
- **data-catalog**: drop unused Database icon import
- **workflows**: relax handle-approval outer gate to notifications:READ_ONLY
- **workflows**: per-execution authz on handle-approval; gate -> notifications:RW
- **data-products**: admin cascade-bypass uses Ontos role, not just workspace group
- **data-products**: clone_product_for_new_version — repair schema drift
- **workflows**: resolve business-role approvers via underlying entity for proxy triggers
- **workflows**: dispatch single-workflow GET by trigger + wizard uses it
- **perms**: drop two read-only gates that 403 the wizard for end users
- **settings**: tolerate stale feature_ids in role permissions
- **workflows**: per-trigger permission dispatch on wizard endpoints
- **data-products**: exclude_unset on PUT so partial updates preserve unmodified fields
- **data-products**: declare draft_owner_id / base_name / change_summary on Create + Update schemas
- **data-products**: coerce UUID -> str on OutputPort.deliveryMethodId
- **data-products**: preserve project_id on POST /api/data-products
- **data-products**: preserve output-port delivery_method_id on partial updates
- **roles**: membership-scoped role switcher + backend hardening
- **schema-importer**: expand functions/MVs/streaming tables; preserve source-system labels
- **settings**: restore skipped accumulator and demo-foundation DELETEs in clear_demo_data
- **data-products**: restrict Link Asset picker to ontology-supported deliverable types
- **auth**: diagnose why deployed app falls back to SP path; add OBO scopes to manifest
- **auth**: explicitly request groups attribute on SCIM users.list
- **test**: non-null assert PUT init arg in data-product-create-dialog test
- **auth**: resolve real SCIM groups in /api/user/details, not just email
- **workflows**: expose on_first_access trigger in designer dropdown + fix SelectContent overflow
- **data-products**: wire ConsumerGroupsPicker into the live edit/create dialog
- **workflows**: document and harden business-role resolution in recipient display
- **workflows**: map for_* triggers in SUPPORTED_TRIGGER_ENTITY_MAP
- **data-products**: hoist wizard fields to top-level payload before submit
- **data-products**: hide form fields when wizard is configured for request
- **data-products**: null-safety in change-impact analyzer for products without team/description/support
- **settings**: make clear_demo_data resilient to dropped legacy tables (#342)
- **data-products**: default request-type to 'access' via configurable prop
- **alembic**: revert h1 body + add h3 for consumer_principals rename
- **alembic**: correct g1 down_revision phantom parent
- **workflows**: on_subscribe entity_type=DATA_PRODUCT, not SUBSCRIPTION
- **pdf**: render co-signers as readable text instead of dict repr
- **workflows**: smart-skip /agreements auto-append when path already ends in it
- **workflows**: close PRD #242 gaps — checklist cap + co_signers delivery
- **workflows**: thread on_behalf_of through wizard auto-subscribe path
- **welcome-disclaimer**: change title to 'Before you continue'
- **workflows**: mirror volume-write fix on PDF download endpoint
- **workflows**: persist agreement PDFs to UC Volumes via Files API
- **workflows**: hide email channel from UI + non-blocking validator (out of scope v1)
- **workflows**: PDF writes to Volume from step config, shows version
- **workflows**: show workflow version in PDF title and signature block
- **workflows**: flatten approval result_data for intuitive variable paths
- **workflows**: grant_permissions — fix target resolution + SDK compat
- **workflows**: add descriptions to generate_pdf + persist_agreement schemas
- **workflows**: add user-friendly tooltips to grant_permissions schema
- **workflows**: Default Workflows count respects type filter
- **workflows**: Recent Failures filter includes cancelled/abandoned sessions
- **workflows**: only expose PDF download for workflows with generate_pdf step
- **workflows**: convert fpdf2 bytearray to bytes for Response
- **deps**: add defusedxml hash for fpdf2 transitive dependency
- **workflows**: remove always-visible tab subtitles
- **workflows**: descriptive spinner messages + grant_permissions banner
- **workflows**: PDF downloads as file, excludes non-visual steps
- **workflows**: defer onComplete until user closes completion screen
- **workflows**: auto-detect scroll-to-end for short legal documents
- **workflows**: wizard completion UX — progress dots, PDF download, notification link
- **workflows**: PDF download button, markdown rendering, grey-out gaps
- **workflows**: show Complete button on last visual step before pass/fail
- **alembic**: merge both aa9/e2 head revisions in g1 snapshot migration
- **auth**: include user email as implicit group for role matching
- style tweaks + remove mock user + add LAKEBASE_INSTANCE_NAME
- **migrations**: guard quality_items migration against duplicate table
- **database**: resolve Lakebase endpoint from branch in fallback path
- **config**: add LAKEBASE_INSTANCE_NAME fallback for SDK compat
- **database**: Lakebase SDK compat + LAKEBASE_INSTANCE_NAME fallback + IF NOT EXISTS
- commit singleton session mutations to prevent data loss on restart
- **settings**: use requester_email in role-request decision audit (#66)
- **frontend**: webhook Mode dropdown shows correct value after selecting UC Connection
- **schema-importer**: stop recursive schema listing under table nodes
- **alembic**: merge aa9_is_approver and e2_semantic_display_name heads
- **frontend**: remove internal helper text from approvers dropdown
- deployment fixes for Lakebase Autoscaling and app permissions (#236)
- **apps**: use postgres_spec for Lakebase Autoscaling manifest
- **frontend**: add onConnect handler for workflow edge creation in editor
- **demo-data**: add missing publication_scope column to INSERT statements
- **schema-importer**: prevent full catalog import and add ancestor controls
- **workflows**: fix script step handlers and add tests (#83)
- **workflows**: fix tag step handlers and add tests (#82)
- **ci**: add TESTING env var for backend static dir skip, cache Playwright browsers
- remove unused Page import in cuj-0-setup.spec.ts
- **tests**: update wizard dialog tests for InferFromAssetDialog refactor
- **frontend**: resolve remaining TypeScript errors and update test for renamed button
- resolve 7 TypeScript errors from main merge
- **frontend**: resolve all TypeScript errors and failing tests
- **frontend**: resolve TypeScript errors breaking vite build

## 📚 Documentation

- **prds**: add four new product requirement drafts
- **term-mapping**: cross-link PRD known-gaps to filed follow-up issues (#485, #486)
- **term-mapping**: i18n the 4 new components + canonical post-impl PRD
- **concepts**: add installation-and-troubleshooting corpus (#280)
- **concepts**: add grounding corpus for Ask Ontos (#280)
- **alembic**: document <letter><number> revision-id convention
- trim and realign CLAUDE.md and .cursor/rules/
- **security**: clarify why /api/health/retry is intentionally ungated
- correct repository URL to databrickslabs/ontos
- **directory**: ship sample principals CSV + contributor docs for file provider
- **setup**: fix broken TOC and inline anchor links
- **prd**: add Governance Event Stream PRD
- **prd**: amend Entra PRD with Directory abstraction + multi-provider scope
- **contributing**: document private npm mirror lockfile workflow (#411)
- **plan**: add directory lookup and principal picker plan
- **workflows**: add reference grant_permissions seed for on_request_access
- add coverage and CI status badges to README (#346)
- **deploy**: document UC grants required for app SP for Volume PDF writes
- add approvals inbox gap to v1 design decisions
- add approval workflows v1 design decisions and scope
- **prds**: add batch of PRDs for upcoming features (#336)
- add troubleshooting for OAuth scope change issues (#288)
- add setup guide

## ⚡ Performance

- **e2e**: move demo-data load/clear to playwright global hooks (#426)
- **data-catalog**: eliminate N+1 in _get_asset_child_columns
- **workflows**: client-side type filtering for instant tab switching

## ♻️ Refactoring

- **rbac**: consolidate role permissions and restructure role editor
- **copilot**: rename concepts → handbook to free up the "Concept" namespace (#280)
- **copilot**: move system_prompts to tools/ (#280)
- **details**: consolidate entity details header band
- **workflows**: rename previewWorkflow → previewingWorkflow
- **data-catalog**: address review nits
- **assets**: move DP asset-scoping into manager + repos
- **data-products**: consumer_groups → consumer_principals (typed)
- **routes,executor**: move business logic out of routes into managers
- **workflows**: fire on_subscribe trigger from manager, not route
- **workflows**: merge approval sessions into Recent Executions
- **backend**: extract fire_trigger_safe helper to eliminate repetitive try/except blocks
- **home**: hide home button and breadcrumbs on home page

## 🧪 Testing

- **fixtures**: add ODCS/ODPS test data matrix with Ontos extensions (#525)
- raise frontend coverage past 10% and fix coverage badge resolution (#506)
- **workflows**: cover entity_data enrichment, registry, and inspector
- **comments**: update audience.test.ts for the new ParsedAudience shape
- **workflows**: extract preview walker as pure helper + add unit tests
- **data-catalog**: cover merge/dedup, search matcher, pagination, filters
- **workflows**: pin TriggerType enum wire values
- **data-products**: extract pure helpers and add tests to clear 25% function-coverage gate
- move wizard_manager tests to CI-discovered testpath
- add unit tests for AgreementWizardManager read methods
- **e2e**: prod-like coverage for subscribe-on-behalf + on_behalf_of step (real groups, full chain)
- **e2e**: fix nested-JSON haystack + extend webhook poll to 30s
- **e2e**: correct cross-workflow wiring step shape + subscribers route
- **e2e**: codify approval -> process workflow wiring
- **e2e**: comprehensive E2E for approval workflows v1 UX (PRD #242)
- **e2e**: fix PDF tests for FlateDecode compressed content
- **e2e**: update PDF test for real PDF output via fpdf2
- **e2e**: add 7 more tests for PDF, agreements, delivery, defaults
- **e2e**: expand approval workflow tests to full step coverage
- **e2e**: add approval workflow E2E tests + fix snapshot migration
- **backend**: add unit tests for business role approver resolution
- **backend**: add trigger wiring integration tests
- **frontend**: add unit and E2E tests for workflow edge management
- **workflows**: add end-to-end integration tests for workflow pipeline
- **workflows**: add notification channels and email tests (#81)
- **workflows**: add message templating tests (#80)
- **workflows**: add publish/unpublish trigger tests (#79)
- **workflows**: add status transition gating tests (#78)
- **mcp**: add end-to-end test script for MCP server endpoint

## 🔧 Maintenance

- hide alpha surfaces and mockup connectors from V1 UI (#553)
- **deps**: bump amannn/action-semantic-pull-request (#501)
- **term-mapping**: unblock CI + add review-spawn notification + tests
- **tests**: scrub customer name from test docstrings
- ignore local docs/research folder
- **deps**: bump codecov/codecov-action from 6.0.1 to 7.0.0 (#510)
- **deps**: bump actions/checkout from 6.0.2 to 6.0.3 (#500)
- **deps**: bump astral-sh/setup-uv from 8.1.0 to 8.2.0 (#502)
- **ui**: remove unused Loader2/t imports after skeleton migration
- **deps**: bundle frontend dependency bumps (#468)
- **deps**: bump codecov/codecov-action from 5.5.4 to 6.0.1 (#381)
- **deps**: bump @hookform/resolvers in /src/frontend (#386)
- drop accidental node_modules symlink from prior commit
- **deps**: bump databricks-sql-connector from 4.2.5 to 4.2.6 in /src (#305)
- **deps**: bump psycopg2-binary from 2.9.11 to 2.9.12 in /src (#364)
- **deps**: bump zustand from 5.0.5 to 5.0.13 in /src/frontend (#361)
- **deps**: bump filelock from 3.25.2 to 3.29.0 in /src (#363)
- **deps**: bump @radix-ui/react-dialog in /src/frontend (#360)
- update yarn.lock for @radix-ui/react-slider
- **deps**: bump @radix-ui/react-popover in /src/frontend (#359)
- **deps**: bump python-multipart from 0.0.24 to 0.0.27 in /src (#307)
- **settings**: extract ROLE_NOT_FOUND constant
- regenerate requirements lockfiles
- genericize developer-specific defaults in E2E test scripts
- **p3**: drop redundant SCIM cache, lower settings-load logs to DEBUG, doc clarifications
- scrub customer-identifying references
- **deps**: bump uvicorn from 0.44.0 to 0.46.0 in /src (#308)
- **deps**: bump pydantic from 2.7.4 to 2.13.3 in /src (#304)
- **deps**: bump @radix-ui/react-scroll-area in /src/frontend (#320)
- **deps**: bump react-dropzone from 14.3.8 to 15.0.0 in /src/frontend (#319)
- **deps**: bump @emotion/styled in /src/frontend (#321)
- **deps**: bump @types/node from 20.17.51 to 25.6.0 in /src/frontend (#322)
- **deps**: bump @headless-tree/core in /src/frontend (#306)
- **deps**: bump @radix-ui/react-progress in /src/frontend (#302)
- **deps**: bump recharts from 2.15.3 to 2.15.4 in /src/frontend (#301)
- **deps**: bump @radix-ui/react-slot in /src/frontend (#299)
- **deps**: bump react-syntax-highlighter in /src/frontend (#298)
- **deps**: regenerate transitive lockfiles for Python 3.10 (#276)
- **deps**: bump numpy from 2.2.6 to 2.4.4 in /src (#274)
- batch dependency updates + fix yarn.lock registry URLs for CI (#228)
- remove binary artefact
- fix wrongly named section header
- set version to v0.6.1

## 🔄 Other

- pin actions/checkout to full commit SHA in back-merge workflow (#552)
- add back-merge workflow to sync main into development (#548)
- run required checks on merge_group for merge queue (#538)
- add CODECOV_TOKEN to coverage uploads on protected branches (#512)
- pin action-semantic-pull-request to v5.5.3 SHA
- lint pull-request titles against Conventional Commits
- **ci**: enforce single-head Alembic migration history on PRs
- extract JFrog auth + Python/Node setup into composite actions (#372)
- **codecov**: fix flag path mapping so frontend coverage is reported (#370)
- **coverage**: collect backend/src/tests/unit/ and ratchet gate to 30% (#344)
- drop [skip ci], use PAT so auto-commit re-triggers CI (#314)
- auto-commit regenerated lockfiles on PRs instead of failing (#313)
- enable 80% coverage gates (frontend + backend) (#309)
- **e2e**: run Playwright with 2 workers to avoid 20-min timeout (#310)
- pin all transitive Python deps with SHA-256 hashes (#227)
- use protected runner group, pin remaining deps
- pin Python dependencies to exact versions
- remediate GHA supply chain security findings
- Merge pull request #105 from dfanesiDB/main
- Add CODEOWNERS requiring ontos-maintain review on all PRs
- refactor!: remove legacy Dataset entity in favor of ontology-driven Assets
- restrict E2E to main-only, skip failing tests in CI, fix static dir error
- enable E2E tests in GitHub Actions with PostgreSQL and mock workspace client
- add frontend build check to catch broken builds
- Fix React Hooks violation in tile rendering
- Remove mock data from ComplianceTrendMini component
- Add proper empty state fallbacks for all tile customData
- Implement modular Overview tiles architecture
