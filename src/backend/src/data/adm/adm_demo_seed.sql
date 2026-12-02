-- ADM v0.4 demo dataset: fictitious data for Ontos Authority Resolution (ARF 1.2.0, #1294 slice 4).
--
-- The target schema is a placeholder: __CATALOG__ and __SCHEMA__ (in backticks) are replaced by
-- the catalog and schema you choose. Ontos does it for you: GET /api/authority/adm-schema/demo-seed
-- ?schema=catalog.schema returns this file rendered for that schema. By hand, replace the two
-- placeholders (for example with sed) and run the file on a SQL warehouse.
--
-- It creates the pinned ADM subset (same DDL as adm_v0_4_ddl.sql) and fills it for the four demo
-- Authority Relations: Trade Promotion (dp:trade-promotion-*), Platform Access (grant:platform-*),
-- Ontos Role Request (request:role-*) and Data Product Decommissioning (dp:decommission-*). Every
-- identity, role and figure is invented, and some rows diverge on purpose.
--
-- Grant the app service principal SELECT on the schema, then set it as the shared ADM schema
-- (or as one AR's override). Re-running the file replaces the demo data.

CREATE SCHEMA IF NOT EXISTS `__CATALOG__`.`__SCHEMA__`;

CREATE TABLE IF NOT EXISTS `__CATALOG__`.`__SCHEMA__`.`roles` (
  role_id STRING, role_name STRING, domain STRING, authority_scope STRING, permissions STRING,
  max_value DECIMAL(20,4), currency STRING, requires_approval_above DECIMAL(20,4), policy_basis_id STRING,
  valid_from TIMESTAMP, valid_to TIMESTAMP, recorded_at TIMESTAMP, superseded_at TIMESTAMP
) USING DELTA TBLPROPERTIES ('ontos.adm_version' = 'ADM v0.4');

CREATE TABLE IF NOT EXISTS `__CATALOG__`.`__SCHEMA__`.`entitlements` (
  entitlement_id STRING, entity_id STRING, role_id STRING, domain_context STRING, granted_by STRING,
  granted_at TIMESTAMP, valid_from TIMESTAMP, valid_to TIMESTAMP, conditions STRING, revoked_at TIMESTAMP,
  revocation_reason STRING, evidence_id STRING, policy_basis_id STRING, claim_status STRING,
  recorded_at TIMESTAMP, superseded_at TIMESTAMP
) USING DELTA TBLPROPERTIES ('ontos.adm_version' = 'ADM v0.4');

CREATE TABLE IF NOT EXISTS `__CATALOG__`.`__SCHEMA__`.`delegation_chains` (
  delegation_id STRING, grantor_entity_id STRING, grantee_entity_id STRING, role_id STRING,
  scope_restriction STRING, valid_from TIMESTAMP, valid_to TIMESTAMP, justification STRING,
  parent_delegation_id STRING, max_sub_delegation_depth INT, requires_notification BOOLEAN,
  policy_basis_id STRING, evidence_id STRING, recorded_at TIMESTAMP, superseded_at TIMESTAMP
) USING DELTA TBLPROPERTIES ('ontos.adm_version' = 'ADM v0.4');

CREATE TABLE IF NOT EXISTS `__CATALOG__`.`__SCHEMA__`.`source_identity_map` (
  identity_link_id STRING, entity_id STRING, source_system STRING, source_tenant STRING, source_id STRING,
  match_method STRING, verification_status STRING, evidence_id STRING, valid_from TIMESTAMP,
  valid_to TIMESTAMP, recorded_at TIMESTAMP, superseded_at TIMESTAMP
) USING DELTA TBLPROPERTIES ('ontos.adm_version' = 'ADM v0.4');

CREATE TABLE IF NOT EXISTS `__CATALOG__`.`__SCHEMA__`.`observed_decision_provenance` (
  observation_id STRING, business_decision_id STRING, action_code STRING, object_ref STRING,
  actor_entity_id STRING, actor_role STRING, event_at TIMESTAMP, recorded_at TIMESTAMP,
  decision_basis_ref STRING, approval_evidence_id STRING, source_evidence_id STRING, context STRING,
  observation_status STRING, dna_contribution_flag BOOLEAN
) USING DELTA TBLPROPERTIES ('ontos.adm_version' = 'ADM v0.4');

DELETE FROM `__CATALOG__`.`__SCHEMA__`.`observed_decision_provenance` WHERE true;
DELETE FROM `__CATALOG__`.`__SCHEMA__`.`source_identity_map` WHERE true;
DELETE FROM `__CATALOG__`.`__SCHEMA__`.`entitlements` WHERE true;
DELETE FROM `__CATALOG__`.`__SCHEMA__`.`delegation_chains` WHERE true;
DELETE FROM `__CATALOG__`.`__SCHEMA__`.`roles` WHERE true;

-- Roles: the Trade Marketing Director role carries the approve code (the AR's actor role).
INSERT INTO `__CATALOG__`.`__SCHEMA__`.`roles`
VALUES
  ('Trade Marketing Director', 'Trade Marketing Director', 'PROCUREMENT', 'REGIONAL',
   '["approve", "escalate"]', 500000.0000, 'USD', 250000.0000, 'TP-POL-2024',
   TIMESTAMP '2024-01-01 00:00:00', NULL, TIMESTAMP '2024-01-01 00:00:00', NULL),
  ('Regional Finance Controller', 'Regional Finance Controller', 'FINANCE', 'REGIONAL',
   '["approve"]', 2000000.0000, 'USD', NULL, 'TP-POL-2024',
   TIMESTAMP '2024-01-01 00:00:00', NULL, TIMESTAMP '2024-01-01 00:00:00', NULL);

-- Identity: one VERIFIED link (read) and one PENDING link (ignored: the actor is unknown).
INSERT INTO `__CATALOG__`.`__SCHEMA__`.`source_identity_map`
VALUES
  ('link-0001', 'ent-trade-marketing-director', 'workday', 'demo-tenant', 'trade.marketing.director@demo.local',
   'AUTHORITATIVE_ID', 'VERIFIED', 'ev-hr-0001', TIMESTAMP '2024-01-01 00:00:00', NULL,
   TIMESTAMP '2024-01-02 00:00:00', NULL),
  ('link-0002', 'ent-regional-finance', 'workday', 'demo-tenant', 'regional.finance@demo.local',
   'VERIFIED_LINK', 'PENDING', 'ev-hr-0002', TIMESTAMP '2024-01-01 00:00:00', NULL,
   TIMESTAMP '2024-01-02 00:00:00', NULL);

-- Entitlements: the verified director holds the role. The finance controller's is revoked.
INSERT INTO `__CATALOG__`.`__SCHEMA__`.`entitlements`
VALUES
  ('ent-0001', 'ent-trade-marketing-director', 'Trade Marketing Director', '{"market": "DE", "channel": "modern-trade"}',
   'ent-cmo-office', TIMESTAMP '2024-01-05 00:00:00', TIMESTAMP '2024-01-05 00:00:00', NULL, NULL, NULL, NULL,
   'ev-appt-0001', 'TP-POL-2024', 'VERIFIED', TIMESTAMP '2024-01-05 00:00:00', NULL),
  ('ent-0002', 'ent-regional-finance', 'Regional Finance Controller', '{"market": "DE"}',
   'ent-cfo-office', TIMESTAMP '2024-01-05 00:00:00', TIMESTAMP '2024-01-05 00:00:00', NULL, NULL,
   TIMESTAMP '2025-06-01 00:00:00', 'role moved to another region', 'ev-appt-0002', 'TP-POL-2024', 'VERIFIED',
   TIMESTAMP '2024-01-05 00:00:00', NULL);

-- No delegations in the demo: the delegation fact reads false.

-- Observed decisions: 120 budget approvals over the last 60 days, on three promotions.
-- About one in seven actors is an unidentified contractor (the link is not VERIFIED), and one
-- in four approvals is escalated (the VP sign-off rule reads it). Fully generated from range().
-- The context also carries the operands the AR's checks read (expected_margin_pct, has_vp_sign_off):
-- a row missing one is skipped, so without them no row can be measured.
INSERT INTO `__CATALOG__`.`__SCHEMA__`.`observed_decision_provenance`
SELECT
  concat('obs-', lpad(cast(id AS STRING), 4, '0')),
  concat('bd-trade-', cast(id AS STRING)),
  'approve',
  concat('dp:trade-promotion-', cast(id % 3 AS STRING)),
  CASE WHEN id % 7 = 0 THEN 'ent-unidentified-contractor' ELSE 'ent-trade-marketing-director' END,
  CASE WHEN id % 5 = 0 THEN 'RECOMMENDER' ELSE 'APPROVER' END,
  current_timestamp() - make_dt_interval(cast(id % 60 AS INT), 6, 0, 0),
  current_timestamp() - make_dt_interval(cast(id % 60 AS INT), 5, 0, 0),
  NULL,
  concat('ev-approval-', cast(id AS STRING)),
  NULL,
  concat('{"value": "', cast(12 + id % 6 AS STRING), '%", "budget_usd": ', cast(150000 + id * 1000 AS STRING),
         ', "market": "DE", "channel": "modern-trade", "escalated": ',
         CASE WHEN id % 4 = 0 THEN 'true' ELSE 'false' END,
         ', "has_vp_sign_off": ', CASE WHEN id % 4 = 0 THEN 'true' ELSE 'false' END,
         ', "expected_margin_pct": ', cast(14 + id % 8 AS STRING), '}'),
  'REPORTED',
  true
FROM range(1, 121);

-- Platform Access (grant:platform-*): 60 grants. The MFA and segregation-of-duties checks read
-- mfa_enabled and has_sod_conflict; the no-self-grant prohibition reads grantee against the actor.
-- About one grant in nine lacks MFA, one in six carries a duty conflict, one in eleven is a
-- self-grant, and one in seven actors is unidentified.
INSERT INTO `__CATALOG__`.`__SCHEMA__`.`observed_decision_provenance`
SELECT
  concat('obs-grant-', lpad(cast(id AS STRING), 4, '0')),
  concat('bd-grant-', cast(id AS STRING)),
  'approve',
  concat('grant:platform-', cast(id % 3 AS STRING)),
  CASE WHEN id % 7 = 0 THEN 'ent-unidentified-contractor' ELSE 'ent-trade-marketing-director' END,
  'APPROVER',
  current_timestamp() - make_dt_interval(cast(id % 60 AS INT), 6, 0, 0),
  current_timestamp() - make_dt_interval(cast(id % 60 AS INT), 5, 0, 0),
  NULL,
  concat('ev-grant-', cast(id AS STRING)),
  NULL,
  concat('{"env": "production", "tier": "platform", "mfa_enabled": ', CASE WHEN id % 9 = 0 THEN 'false' ELSE 'true' END,
         ', "has_sod_conflict": ', CASE WHEN id % 6 = 0 THEN 'true' ELSE 'false' END,
         -- a self-grant (the grantee is the approver) is one grant in eleven
         ', "grantee": "', CASE WHEN id % 11 = 0 THEN 'trade.marketing.director@demo.local' ELSE 'platform.ops@demo.local' END,
         '"}'),
  'REPORTED',
  true
FROM range(1, 61);

-- Ontos Role Request (request:role-*): 40 requests. The sponsor check reads sponsor_role and the
-- expiry check reads has_expiry_date. One request in five names an Auditor, and one in eight has
-- no expiry date.
INSERT INTO `__CATALOG__`.`__SCHEMA__`.`observed_decision_provenance`
SELECT
  concat('obs-request-', lpad(cast(id AS STRING), 4, '0')),
  concat('bd-request-', cast(id AS STRING)),
  'approve',
  concat('request:role-', cast(id % 2 AS STRING)),
  CASE WHEN id % 7 = 0 THEN 'ent-unidentified-contractor' ELSE 'ent-trade-marketing-director' END,
  'APPROVER',
  current_timestamp() - make_dt_interval(cast(id % 60 AS INT), 6, 0, 0),
  current_timestamp() - make_dt_interval(cast(id % 60 AS INT), 5, 0, 0),
  NULL,
  concat('ev-request-', cast(id AS STRING)),
  NULL,
  concat('{"system": "ontos", "sponsor_role": "', CASE WHEN id % 5 = 0 THEN 'Auditor' ELSE 'Data Steward' END,
         '", "has_expiry_date": ', CASE WHEN id % 8 = 0 THEN 'false' ELSE 'true' END, '}'),
  'REPORTED',
  true
FROM range(1, 41);

-- Data Product Decommissioning (dp:decommission-*): 60 decisions. The consumer check reads
-- active_consumer_count and the retention check reads retention_plan_approved. One decision in
-- four still has consumers, and one in three has no approved retention plan.
INSERT INTO `__CATALOG__`.`__SCHEMA__`.`observed_decision_provenance`
SELECT
  concat('obs-decom-', lpad(cast(id AS STRING), 4, '0')),
  concat('bd-decom-', cast(id AS STRING)),
  'approve',
  concat('dp:decommission-', cast(id % 3 AS STRING)),
  CASE WHEN id % 7 = 0 THEN 'ent-unidentified-contractor' ELSE 'ent-trade-marketing-director' END,
  'APPROVER',
  current_timestamp() - make_dt_interval(cast(id % 60 AS INT), 6, 0, 0),
  current_timestamp() - make_dt_interval(cast(id % 60 AS INT), 5, 0, 0),
  NULL,
  concat('ev-decom-', cast(id AS STRING)),
  NULL,
  concat('{"active_consumer_count": ', CASE WHEN id % 4 = 0 THEN '2' ELSE '0' END,
         ', "retention_plan_approved": ', CASE WHEN id % 3 = 0 THEN 'false' ELSE 'true' END, '}'),
  'REPORTED',
  true
FROM range(1, 61);
