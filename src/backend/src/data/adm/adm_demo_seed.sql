-- ADM v0.4 demo dataset: fictitious data for Ontos Authority Resolution (ARF 1.2.0, #1294 slice 4).
--
-- The target schema is a placeholder: __CATALOG__ and __SCHEMA__ (in backticks) are replaced by
-- the catalog and schema you choose. Ontos does it for you: GET /api/authority/adm-schema/demo-seed
-- ?schema=catalog.schema returns the pinned DDL followed by this file, rendered for that schema.
-- By hand, run the DDL (adm_v0_4_ddl.sql, same placeholders) first, then this file.
--
-- It fills the pinned ADM subset (created first by the DDL) for the six demo
-- Authority Relations: Trade Promotion (dp:trade-promotion-*), Platform Access (grant:platform-*),
-- Ontos Role Request (request:role-*), Data Product Decommissioning (dp:decommission-*), Market
-- Compliance Clearance (market:clearance-*) and Promotion Budget Delegation (budget:delegation-*). Every
-- identity, role and figure is invented, and some rows diverge on purpose.
--
-- Grant the app service principal SELECT on the schema, then set it as the shared ADM schema
-- (or as one AR's override). Re-running the file replaces the demo data.

-- The DDL (schema and tables) is not repeated here: the demo endpoint prepends it.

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

-- Market Compliance Clearance (market:clearance-*): 60 decisions. The market rule reads market
-- against the cleared markets (DE, AT, CH). One decision in five is for the US, which is not cleared.
INSERT INTO `__CATALOG__`.`__SCHEMA__`.`observed_decision_provenance`
SELECT
  concat('obs-market-', lpad(cast(id AS STRING), 4, '0')),
  concat('bd-market-', cast(id AS STRING)),
  'approve',
  concat('market:clearance-', cast(id % 3 AS STRING)),
  CASE WHEN id % 7 = 0 THEN 'ent-unidentified-contractor' ELSE 'ent-trade-marketing-director' END,
  'APPROVER',
  current_timestamp() - make_dt_interval(cast(id % 60 AS INT), 6, 0, 0),
  current_timestamp() - make_dt_interval(cast(id % 60 AS INT), 5, 0, 0),
  NULL,
  concat('ev-market-', cast(id AS STRING)),
  NULL,
  concat('{"market": "', CASE WHEN id % 5 = 0 THEN 'US' WHEN id % 2 = 0 THEN 'AT' ELSE 'DE' END, '"}'),
  'REPORTED',
  true
FROM range(1, 61);

-- Promotion Budget Delegation (budget:delegation-*): 60 decisions. The ceiling rule reads budget_usd
-- against the regional delegation ceiling (2,000,000 USD). One decision in four is above it.
INSERT INTO `__CATALOG__`.`__SCHEMA__`.`observed_decision_provenance`
SELECT
  concat('obs-budget-', lpad(cast(id AS STRING), 4, '0')),
  concat('bd-budget-', cast(id AS STRING)),
  'approve',
  concat('budget:delegation-', cast(id % 3 AS STRING)),
  CASE WHEN id % 7 = 0 THEN 'ent-unidentified-contractor' ELSE 'ent-trade-marketing-director' END,
  'APPROVER',
  current_timestamp() - make_dt_interval(cast(id % 60 AS INT), 6, 0, 0),
  current_timestamp() - make_dt_interval(cast(id % 60 AS INT), 5, 0, 0),
  NULL,
  concat('ev-budget-', cast(id AS STRING)),
  NULL,
  concat('{"budget_usd": ', cast(CASE WHEN id % 4 = 0 THEN 2500000 ELSE 900000 + id * 1000 END AS STRING), '}'),
  'REPORTED',
  true
FROM range(1, 61);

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
