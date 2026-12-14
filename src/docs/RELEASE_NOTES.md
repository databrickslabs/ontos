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