-- ============================================================================
-- Retail Demo Data — preset=retail (default)
-- ============================================================================
-- Standalone demo pack loaded via:
--   POST /api/settings/demo-data/load              (preset defaults to 'retail')
--   POST /api/settings/demo-data/load?preset=retail
--
-- This is the default, retail-flavored demo. Each preset is fully self-contained:
-- loading this pack produces a complete demo with no dependency on other packs.
--
-- Data is inserted in FK-safe order:
-- 1. Data Domains (hierarchical, parents first)
-- 2. Teams and Team Members
-- 3. Projects and Project-Team associations
-- 4. Data Contracts and child tables
-- 5. Data Products and child tables
-- 6. Data Asset Reviews
-- 7. Notifications
-- 8. Compliance Policies and Runs
-- 9. Cost Items
-- 10. RDF Triples (demo ontology concepts)
-- 11. Semantic Links
-- 12. Metadata (notes, links, documents)
--
-- UUID Format: {type:3}{seq:5}-{dataset:4}-4000-8000-00000000000N
-- All type codes are valid hex (0-9, a-f).
--
-- Fields:
--   xxx   = entity type code (see below)
--   yyyyy = record sequence number (hex)
--   zzzz  = dataset identifier (one per preset)
--     0000 = retail (this file: demo_data_retail.sql)  — preset=retail (default)
--     0001 = HLS    (demo_data_hls.sql)                — preset=hls
--     0002 = FSI    (demo_data_fsi.sql)                — preset=fsi
--     0003 = MFG    (demo_data_mfg.sql)                — preset=mfg
--     0004 = AUTO   (demo_data_auto.sql)               — preset=auto
--   N     = record sequence (decimal, mirrors yyyyy)
--
-- Type Codes:
--   000 = data_domains
--   001 = teams
--   002 = team_members
--   003 = projects
--   004 = data_contracts
--   005 = schema_objects
--   006 = schema_properties
--   007 = data_products
--   008 = data_product_descriptions
--   009 = output_ports
--   00a = input_ports
--   00b = support_channels
--   00c = data_product_teams
--   00d = data_product_team_members
--   00e = reviews (data_asset_review_requests)
--   00f = reviewed_assets
--   010 = notifications
--   011 = compliance_policies
--   012 = compliance_runs
--   013 = compliance_results
--   014 = cost_items
--   015 = semantic_links
--   016 = rich_text_metadata
--   017 = link_metadata
--   018 = document_metadata
--   019 = mdm_configs
--   01a = mdm_source_links
--   01b = mdm_match_runs
--   01c = mdm_match_candidates
--   01d = data_contract_authoritative_definitions
--   01e = data_contract_schema_object_authoritative_definitions
--   01f = data_contract_schema_property_authoritative_definitions
--   020 = rdf_triples (demo ontology concepts)
--   030 = rdf_triples + data_contract_quality_checks (collection meta in urn:meta:sources)
--   021 = assets + entity_relationships (was: datasets — table dropped, data folded into assets)
--   022 = entity_subscriptions (was: dataset_subscriptions — table dropped)
--   023 = (retired: was dataset_tags — table dropped)
--   024 = (retired: was dataset_custom_properties — table dropped)
--   025 = assets (was: dataset_instances — table dropped, data folded into assets)
--   026 = tag_namespaces (0260% also carries migrated entity_subscriptions)
--   031 = entity_domain_associations (multi-domain assignment; replaces removed
--         single-value domain columns on teams/contracts/products/assets)
--   027 = tags
--   028 = tag_namespace_permissions
--   029 = entity_tag_associations
--   02a = process_workflows
--   02b = workflow_steps
--   02c = comments/ratings
--   02d = data_profiling_runs
--   02e = suggested_quality_checks
--   0f0 = business_roles
--   0f1 = policies (now stored as Policy assets in 0f3)
--   0f2 = asset_types
--   0f3 = assets
--   0f4 = asset_relationships
--   0f5 = policy_attachments (now stored as entity_relationships)
--   0f6 = business_owners
--   1a0 = access_audiences          (generated block at the end — from demo_access_policies.yaml)
--   1a1 = access_asset_collections
--   1a2 = access_policies
--   1a3 = access_targets
--   1a4 = access_policy_index
-- ============================================================================

BEGIN;

-- ============================================================================
-- 1. DATA DOMAINS (type=000)
-- ============================================================================
-- Hierarchical: Core first, then children

INSERT INTO data_domains (id, name, description, parent_id, created_by, created_at, updated_at) VALUES
-- Root domain
('00000001-0000-4000-8000-000000000001', 'Core', 'General, cross-company business concepts.', NULL, 'system@demo', NOW(), NOW()),

-- Level 1 children of Core
('00000002-0000-4000-8000-000000000002', 'Finance', 'Financial accounting, reporting, and metrics.', '00000001-0000-4000-8000-000000000001', 'system@demo', NOW(), NOW()),
('00000003-0000-4000-8000-000000000003', 'Sales', 'Sales processes, opportunities, leads, and performance.', '00000001-0000-4000-8000-000000000001', 'system@demo', NOW(), NOW()),
('00000004-0000-4000-8000-000000000004', 'Marketing', 'Customer acquisition, campaigns, engagement, and branding.', '00000001-0000-4000-8000-000000000001', 'system@demo', NOW(), NOW()),
('00000005-0000-4000-8000-000000000005', 'Retail', 'All data related to retail business line, including operations and analytics.', '00000001-0000-4000-8000-000000000001', 'system@demo', NOW(), NOW()),
('00000006-0000-4000-8000-000000000006', 'Supply Chain', 'Logistics, inventory management, reordering, and supplier relations.', '00000001-0000-4000-8000-000000000001', 'system@demo', NOW(), NOW()),
('00000007-0000-4000-8000-000000000007', 'Customer', 'Direct customer information, profiles, segmentation, and interactions.', '00000001-0000-4000-8000-000000000001', 'system@demo', NOW(), NOW()),
('00000008-0000-4000-8000-000000000008', 'Product', 'Product catalog, features, lifecycle, and development.', '00000001-0000-4000-8000-000000000001', 'system@demo', NOW(), NOW()),
('00000009-0000-4000-8000-000000000009', 'Human Resources', 'Human resources, employee data, payroll, and recruitment.', '00000001-0000-4000-8000-000000000001', 'system@demo', NOW(), NOW()),
('0000000a-0000-4000-8000-000000000010', 'IoT', 'Data from Internet of Things devices, sensors, and telemetry.', '00000001-0000-4000-8000-000000000001', 'system@demo', NOW(), NOW()),
('0000000b-0000-4000-8000-000000000011', 'Compliance', 'Data related to legal, regulatory, and internal compliance requirements.', '00000001-0000-4000-8000-000000000001', 'system@demo', NOW(), NOW()),

-- Level 2 children of Retail
('0000000c-0000-4000-8000-000000000012', 'Retail Operations', 'Store operations, point-of-sale (POS), inventory, and logistics.', '00000005-0000-4000-8000-000000000005', 'system@demo', NOW(), NOW()),
('0000000d-0000-4000-8000-000000000013', 'Retail Analytics', 'Analytics derived from retail operations data, including sales, demand, pricing.', '00000005-0000-4000-8000-000000000005', 'system@demo', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 2. TEAMS (type=001)
-- ============================================================================

INSERT INTO teams (id, name, title, description, extra_metadata, created_by, updated_by, created_at, updated_at) VALUES
('00100001-0000-4000-8000-000000000001', 'data-engineering', 'Data Engineering Team', 'Responsible for data pipeline development and infrastructure', '{"slack_channel": "https://company.slack.com/channels/data-eng", "lead": "john.doe@company.com"}', 'system@demo', 'system@demo', NOW(), NOW()),
('00100002-0000-4000-8000-000000000002', 'analytics-team', 'Analytics Team', 'Business analytics and reporting team', '{"slack_channel": "https://company.slack.com/channels/analytics", "tools": ["Tableau", "Power BI", "SQL"]}', 'system@demo', 'system@demo', NOW(), NOW()),
('00100003-0000-4000-8000-000000000003', 'data-science', 'Data Science Team', 'Machine learning and advanced analytics', '{"slack_channel": "https://company.slack.com/channels/data-science", "research_areas": ["NLP", "Computer Vision", "Recommendation Systems"]}', 'system@demo', 'system@demo', NOW(), NOW()),
('00100004-0000-4000-8000-000000000004', 'governance-team', 'Data Governance Team', 'Data quality, compliance, and governance oversight', '{"slack_channel": "https://company.slack.com/channels/data-governance", "responsibilities": ["Data Quality", "Privacy Compliance", "Access Control"]}', 'system@demo', 'system@demo', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 2b. TEAM MEMBERS (type=002)
-- ============================================================================

INSERT INTO team_members (id, team_id, member_type, member_identifier, app_role_override_id, added_by, created_at, updated_at) VALUES
-- Data Engineering Team
('00200001-0000-4000-8000-000000000001', '00100001-0000-4000-8000-000000000001', 'user', 'john.doe@company.com', (SELECT id FROM app_roles WHERE name = 'Data Producer'), 'system@demo', NOW(), NOW()),
('00200002-0000-4000-8000-000000000002', '00100001-0000-4000-8000-000000000001', 'group', 'data-engineers', NULL, 'system@demo', NOW(), NOW()),
('00200003-0000-4000-8000-000000000003', '00100001-0000-4000-8000-000000000001', 'user', 'jane.smith@company.com', (SELECT id FROM app_roles WHERE name = 'Data Producer'), 'system@demo', NOW(), NOW()),

-- Analytics Team
('00200004-0000-4000-8000-000000000004', '00100002-0000-4000-8000-000000000002', 'user', 'alice.johnson@company.com', (SELECT id FROM app_roles WHERE name = 'Data Consumer'), 'system@demo', NOW(), NOW()),
('00200005-0000-4000-8000-000000000005', '00100002-0000-4000-8000-000000000002', 'group', 'analysts', NULL, 'system@demo', NOW(), NOW()),

-- Data Science Team
('00200006-0000-4000-8000-000000000006', '00100003-0000-4000-8000-000000000003', 'user', 'bob.wilson@company.com', (SELECT id FROM app_roles WHERE name = 'Data Producer'), 'system@demo', NOW(), NOW()),
('00200007-0000-4000-8000-000000000007', '00100003-0000-4000-8000-000000000003', 'group', 'data-scientists', NULL, 'system@demo', NOW(), NOW()),
('00200008-0000-4000-8000-000000000008', '00100003-0000-4000-8000-000000000003', 'user', 'carol.brown@company.com', (SELECT id FROM app_roles WHERE name = 'Data Producer'), 'system@demo', NOW(), NOW()),

-- Governance Team
('00200009-0000-4000-8000-000000000009', '00100004-0000-4000-8000-000000000004', 'user', 'david.garcia@company.com', (SELECT id FROM app_roles WHERE name = 'Data Steward'), 'system@demo', NOW(), NOW()),
('0020000a-0000-4000-8000-000000000010', '00100004-0000-4000-8000-000000000004', 'group', 'data-stewards', NULL, 'system@demo', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 3. PROJECTS (type=003)
-- ============================================================================

INSERT INTO projects (id, name, title, description, project_type, owner_team_id, extra_metadata, created_by, updated_by, created_at, updated_at) VALUES
('00300001-0000-4000-8000-000000000001', 'customer-360', 'Customer 360 Initiative', 'Comprehensive customer data platform and analytics', 'TEAM', '00100002-0000-4000-8000-000000000002', '{"budget": "$500K", "timeline": "6 months", "stakeholders": ["Marketing", "Sales", "Customer Success"], "priority": "high"}', 'system@demo', 'system@demo', NOW(), NOW()),
('00300002-0000-4000-8000-000000000002', 'financial-reporting', 'Financial Reporting Modernization', 'Modernize financial reporting infrastructure and processes', 'TEAM', '00100004-0000-4000-8000-000000000004', '{"budget": "$300K", "timeline": "4 months", "compliance_requirements": ["SOX", "GAAP"], "priority": "high"}', 'system@demo', 'system@demo', NOW(), NOW()),
('00300003-0000-4000-8000-000000000003', 'ml-platform', 'Machine Learning Platform', 'Build and deploy ML infrastructure and services', 'TEAM', '00100003-0000-4000-8000-000000000003', '{"budget": "$750K", "timeline": "8 months", "technologies": ["MLflow", "Kubernetes", "TensorFlow"], "priority": "medium"}', 'system@demo', 'system@demo', NOW(), NOW()),
('00300004-0000-4000-8000-000000000004', 'data-governance-pilot', 'Data Governance Pilot Program', 'Pilot program for implementing data governance best practices', 'TEAM', '00100004-0000-4000-8000-000000000004', '{"budget": "$200K", "timeline": "3 months", "scope": ["Data Quality", "Data Lineage", "Access Control"], "priority": "medium"}', 'system@demo', 'system@demo', NOW(), NOW()),
('00300005-0000-4000-8000-000000000005', 'real-time-analytics', 'Real-time Analytics Platform', 'Build real-time streaming analytics capabilities', 'TEAM', '00100001-0000-4000-8000-000000000001', '{"budget": "$400K", "timeline": "5 months", "technologies": ["Kafka", "Spark Streaming", "Delta Lake"], "priority": "low"}', 'system@demo', 'system@demo', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 3b. PROJECT-TEAM ASSOCIATIONS
-- ============================================================================

INSERT INTO project_teams (project_id, team_id, assigned_by, assigned_at) VALUES
-- Customer 360: data-engineering, analytics-team, data-science
('00300001-0000-4000-8000-000000000001', '00100001-0000-4000-8000-000000000001', 'system@demo', NOW()),
('00300001-0000-4000-8000-000000000001', '00100002-0000-4000-8000-000000000002', 'system@demo', NOW()),
('00300001-0000-4000-8000-000000000001', '00100003-0000-4000-8000-000000000003', 'system@demo', NOW()),

-- Financial Reporting: data-engineering, analytics-team, governance-team
('00300002-0000-4000-8000-000000000002', '00100001-0000-4000-8000-000000000001', 'system@demo', NOW()),
('00300002-0000-4000-8000-000000000002', '00100002-0000-4000-8000-000000000002', 'system@demo', NOW()),
('00300002-0000-4000-8000-000000000002', '00100004-0000-4000-8000-000000000004', 'system@demo', NOW()),

-- ML Platform: data-engineering, data-science
('00300003-0000-4000-8000-000000000003', '00100001-0000-4000-8000-000000000001', 'system@demo', NOW()),
('00300003-0000-4000-8000-000000000003', '00100003-0000-4000-8000-000000000003', 'system@demo', NOW()),

-- Data Governance Pilot: governance-team, data-engineering
('00300004-0000-4000-8000-000000000004', '00100004-0000-4000-8000-000000000004', 'system@demo', NOW()),
('00300004-0000-4000-8000-000000000004', '00100001-0000-4000-8000-000000000001', 'system@demo', NOW()),

-- Real-time Analytics: data-engineering, analytics-team
('00300005-0000-4000-8000-000000000005', '00100001-0000-4000-8000-000000000001', 'system@demo', NOW()),
('00300005-0000-4000-8000-000000000005', '00100002-0000-4000-8000-000000000002', 'system@demo', NOW())

ON CONFLICT (project_id, team_id) DO NOTHING;


-- ============================================================================
-- 4. DATA CONTRACTS (type=004)
-- ============================================================================

INSERT INTO data_contracts (id, name, kind, api_version, version, status, published, owner_team_id, description_purpose, description_usage, description_limitations, publication_scope, created_by, updated_by, created_at, updated_at, version_family_id) VALUES
('00400001-0000-4000-8000-000000000001', 'Customer Data Contract', 'DataContract', 'v3.1.0', '1.0.0', 'active', true, '00100001-0000-4000-8000-000000000001', 'Core customer data contract defining customer profile, preferences, and transaction history', 'Customer master data to power user-facing apps, analytics, and marketing campaigns', 'Emails must be validated; PII must be encrypted at rest; data retention 7 years max', 'org', 'system@demo', 'system@demo', NOW(), NOW(), '00400001-0000-4000-8000-000000000001'),
('00400002-0000-4000-8000-000000000002', 'Product Catalog Contract', 'DataContract', 'v3.1.0', '1.0.0', 'deprecated', false, '00100002-0000-4000-8000-000000000002', 'Complete product catalog with categories, inventory, pricing, and vendor information', 'Power e-commerce platform, merchandising experiences, and inventory management', 'Price values must be non-negative; SKUs must be unique; inventory counts must be integers', 'none', 'system@demo', 'system@demo', NOW(), NOW(), '00400002-0000-4000-8000-000000000002'),
('00400003-0000-4000-8000-000000000003', 'Data Sharing Agreement', 'DataContract', 'v3.1.0', '2.0.0', 'active', true, '00100004-0000-4000-8000-000000000004', 'Legal agreement for data sharing between Analytics and Marketing', 'Enables sharing of aggregated analytics for campaign optimization', 'No external sharing; PII must be masked; delete after 90 days', 'org', 'system@demo', 'system@demo', NOW(), NOW(), '00400003-0000-4000-8000-000000000003'),
('00400004-0000-4000-8000-000000000004', 'IoT Device Data Contract', 'DataContract', 'v3.1.0', '1.1.0', 'active', true, '00100003-0000-4000-8000-000000000003', 'Comprehensive IoT device management and telemetry data for smart building systems', 'Monitor device health, performance, and environmental data in near real-time for predictive maintenance and energy optimization', 'Timestamps must be UTC; numeric telemetry must be within calibrated device ranges; data retention 2 years max', 'org', 'system@demo', 'system@demo', NOW(), NOW(), '00400004-0000-4000-8000-000000000004'),
('00400005-0000-4000-8000-000000000005', 'IoT Sensor Data Contract', 'DataContract', 'v3.1.0', '2.0.0', 'retired', false, '00100003-0000-4000-8000-000000000003', 'Real-time IoT sensor data from manufacturing floor', 'Stream analytics and anomaly detection', 'Primary key is (sensor_id, timestamp)', 'none', 'system@demo', 'system@demo', NOW(), NOW(), '00400005-0000-4000-8000-000000000005'),
('00400006-0000-4000-8000-000000000006', 'Financial Transactions Contract', 'DataContract', 'v3.1.0', '1.0.0', 'draft', false, '00100004-0000-4000-8000-000000000004', 'Daily financial transaction data', 'Reconciliation, accounting, and reporting', 'Amount must be >= 0; currency must be ISO-4217', 'none', 'system@demo', 'system@demo', NOW(), NOW(), '00400006-0000-4000-8000-000000000006'),
('00400007-0000-4000-8000-000000000007', 'Inventory Management Contract', 'DataContract', 'v3.1.0', '1.2.0', 'deprecated', false, '00100002-0000-4000-8000-000000000002', 'Real-time inventory levels and movements', 'Track stock levels across warehouses', 'Quantity must be integer >= 0', 'none', 'system@demo', 'system@demo', NOW(), NOW(), '00400007-0000-4000-8000-000000000007')
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 4b. DATA CONTRACT SCHEMA OBJECTS (type=005)
-- ============================================================================

INSERT INTO data_contract_schema_objects (id, contract_id, name, logical_type, physical_name, description) VALUES
-- Customer Data Contract schemas (00400001 — active)
('00500001-0000-4000-8000-000000000001', '00400001-0000-4000-8000-000000000001', 'customers', 'object', 'crm.customers_v2', 'Core customer master table'),
('00500002-0000-4000-8000-000000000002', '00400001-0000-4000-8000-000000000001', 'customer_preferences', 'object', 'crm.customer_preferences', 'Customer preference settings'),
('00500003-0000-4000-8000-000000000003', '00400001-0000-4000-8000-000000000001', 'customer_addresses', 'object', 'crm.customer_addresses', 'Customer address information'),

-- IoT Device Data Contract schemas (00400004 — active)
('00500004-0000-4000-8000-000000000004', '00400004-0000-4000-8000-000000000004', 'devices', 'object', 'iot.devices_master', 'IoT device registry'),
('00500005-0000-4000-8000-000000000005', '00400004-0000-4000-8000-000000000004', 'device_telemetry', 'object', 'iot.device_telemetry_live', 'Device telemetry readings'),
('00500006-0000-4000-8000-000000000006', '00400004-0000-4000-8000-000000000004', 'device_events', 'object', 'iot.device_events_log', 'Device events and alerts'),

-- Product Catalog Contract schemas (00400002 — deprecated)
('00500007-0000-4000-8000-000000000007', '00400002-0000-4000-8000-000000000002', 'products', 'object', 'catalog.products', 'Product master table'),
('00500008-0000-4000-8000-000000000008', '00400002-0000-4000-8000-000000000002', 'product_categories', 'object', 'catalog.product_categories', 'Product category hierarchy'),

-- IoT Sensor Data Contract schemas (00400005 — retired)
('00500009-0000-4000-8000-000000000009', '00400005-0000-4000-8000-000000000005', 'sensor_readings', 'object', 'manufacturing.sensor_readings', 'Real-time sensor readings (legacy schema)'),

-- Financial Transactions Contract schemas (00400006 — draft)
('0050000a-0000-4000-8000-000000000010', '00400006-0000-4000-8000-000000000006', 'transactions', 'object', 'finance.daily_transactions', 'Daily financial transactions'),
('0050000b-0000-4000-8000-000000000011', '00400006-0000-4000-8000-000000000006', 'currencies', 'object', 'finance.currency_rates', 'FX rates lookup table'),

-- Inventory Management Contract schemas (00400007 — deprecated)
('0050000c-0000-4000-8000-000000000012', '00400007-0000-4000-8000-000000000007', 'inventory_levels', 'object', 'supply_chain.inventory_current', 'Current stock levels per warehouse')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 4c. DATA CONTRACT SCHEMA PROPERTIES (type=006)
-- ============================================================================

INSERT INTO data_contract_schema_properties (id, object_id, name, logical_type, required, "unique", primary_key, partitioned, primary_key_position, partition_key_position, critical_data_element, description) VALUES
-- customers table properties
('00600001-0000-4000-8000-000000000001', '00500001-0000-4000-8000-000000000001', 'customer_id', 'string', true, true, true, false, 1, -1, true, 'Unique customer identifier (UUID format)'),
('00600002-0000-4000-8000-000000000002', '00500001-0000-4000-8000-000000000001', 'email', 'string', true, true, false, false, -1, -1, true, 'Customer email address (primary contact)'),
('00600003-0000-4000-8000-000000000003', '00500001-0000-4000-8000-000000000001', 'first_name', 'string', true, false, false, false, -1, -1, false, 'Customer first name'),
('00600004-0000-4000-8000-000000000004', '00500001-0000-4000-8000-000000000001', 'last_name', 'string', true, false, false, false, -1, -1, false, 'Customer last name'),
('00600005-0000-4000-8000-000000000005', '00500001-0000-4000-8000-000000000001', 'date_of_birth', 'date', false, false, false, false, -1, -1, false, 'Customer date of birth (YYYY-MM-DD)'),
('00600006-0000-4000-8000-000000000006', '00500001-0000-4000-8000-000000000001', 'phone_number', 'string', false, false, false, false, -1, -1, false, 'Primary phone number (E.164 format)'),
('00600007-0000-4000-8000-000000000007', '00500001-0000-4000-8000-000000000001', 'country_code', 'string', true, false, false, false, -1, -1, false, 'ISO 3166-1 alpha-2 country code'),
('00600008-0000-4000-8000-000000000008', '00500001-0000-4000-8000-000000000001', 'registration_date', 'timestamp', true, false, false, false, -1, -1, false, 'Account registration timestamp (UTC)'),
('00600009-0000-4000-8000-000000000009', '00500001-0000-4000-8000-000000000001', 'account_status', 'string', true, false, false, false, -1, -1, false, 'Account status (active, suspended, closed, pending_verification)'),
('0060000a-0000-4000-8000-000000000010', '00500001-0000-4000-8000-000000000001', 'email_verified', 'boolean', true, false, false, false, -1, -1, false, 'Whether email address has been verified'),

-- devices table properties
('0060000b-0000-4000-8000-000000000011', '00500004-0000-4000-8000-000000000004', 'device_id', 'string', true, true, true, false, 1, -1, true, 'Unique device identifier (UUID format)'),
('0060000c-0000-4000-8000-000000000012', '00500004-0000-4000-8000-000000000004', 'device_serial', 'string', true, true, false, false, -1, -1, false, 'Manufacturer serial number'),
('0060000d-0000-4000-8000-000000000013', '00500004-0000-4000-8000-000000000004', 'device_type', 'string', true, false, false, false, -1, -1, false, 'Device type (sensor, actuator, gateway, controller)'),
('0060000e-0000-4000-8000-000000000014', '00500004-0000-4000-8000-000000000004', 'status', 'string', true, false, false, false, -1, -1, false, 'Device status (active, inactive, maintenance, faulty, decommissioned)'),
('0060000f-0000-4000-8000-000000000015', '00500004-0000-4000-8000-000000000004', 'is_online', 'boolean', true, false, false, false, -1, -1, false, 'Current connectivity status'),

-- customer_preferences table properties (00500002)
('00600010-0000-4000-8000-000000000016', '00500002-0000-4000-8000-000000000002', 'customer_id', 'string', true, false, true, false, 1, -1, true, 'FK to customers.customer_id'),
('00600011-0000-4000-8000-000000000017', '00500002-0000-4000-8000-000000000002', 'preference_key', 'string', true, false, true, false, 2, -1, false, 'Preference name (channel, language, marketing_optin)'),
('00600012-0000-4000-8000-000000000018', '00500002-0000-4000-8000-000000000002', 'preference_value', 'string', true, false, false, false, -1, -1, false, 'Preference value as string'),
('00600013-0000-4000-8000-000000000019', '00500002-0000-4000-8000-000000000002', 'updated_at', 'timestamp', true, false, false, false, -1, -1, false, 'Last update timestamp (UTC)'),

-- customer_addresses table properties (00500003)
('00600014-0000-4000-8000-000000000020', '00500003-0000-4000-8000-000000000003', 'address_id', 'string', true, true, true, false, 1, -1, true, 'Unique address identifier (UUID)'),
('00600015-0000-4000-8000-000000000021', '00500003-0000-4000-8000-000000000003', 'customer_id', 'string', true, false, false, false, -1, -1, true, 'FK to customers.customer_id'),
('00600016-0000-4000-8000-000000000022', '00500003-0000-4000-8000-000000000003', 'address_type', 'string', true, false, false, false, -1, -1, false, 'billing | shipping | residential'),
('00600017-0000-4000-8000-000000000023', '00500003-0000-4000-8000-000000000003', 'street', 'string', true, false, false, false, -1, -1, false, 'Street address line 1'),
('00600018-0000-4000-8000-000000000024', '00500003-0000-4000-8000-000000000003', 'city', 'string', true, false, false, false, -1, -1, false, 'City'),
('00600019-0000-4000-8000-000000000025', '00500003-0000-4000-8000-000000000003', 'postal_code', 'string', true, false, false, false, -1, -1, false, 'Postal/ZIP code'),
('0060001a-0000-4000-8000-000000000026', '00500003-0000-4000-8000-000000000003', 'country_code', 'string', true, false, false, false, -1, -1, false, 'ISO 3166-1 alpha-2'),

-- device_telemetry table properties (00500005)
('0060001b-0000-4000-8000-000000000027', '00500005-0000-4000-8000-000000000005', 'reading_id', 'string', true, true, true, false, 1, -1, true, 'Unique reading identifier'),
('0060001c-0000-4000-8000-000000000028', '00500005-0000-4000-8000-000000000005', 'device_id', 'string', true, false, false, false, -1, -1, true, 'FK to devices.device_id'),
('0060001d-0000-4000-8000-000000000029', '00500005-0000-4000-8000-000000000005', 'metric_name', 'string', true, false, false, false, -1, -1, false, 'temperature | humidity | pressure | vibration'),
('0060001e-0000-4000-8000-000000000030', '00500005-0000-4000-8000-000000000005', 'metric_value', 'decimal', true, false, false, false, -1, -1, true, 'Numeric measurement value'),
('0060001f-0000-4000-8000-000000000031', '00500005-0000-4000-8000-000000000005', 'unit', 'string', true, false, false, false, -1, -1, false, 'Unit of measurement (C, %, kPa, mm/s)'),
('00600020-0000-4000-8000-000000000032', '00500005-0000-4000-8000-000000000005', 'reading_timestamp', 'timestamp', true, false, false, true, -1, 1, true, 'Reading timestamp (UTC, partition key)'),

-- device_events table properties (00500006)
('00600021-0000-4000-8000-000000000033', '00500006-0000-4000-8000-000000000006', 'event_id', 'string', true, true, true, false, 1, -1, true, 'Unique event identifier'),
('00600022-0000-4000-8000-000000000034', '00500006-0000-4000-8000-000000000006', 'device_id', 'string', true, false, false, false, -1, -1, true, 'FK to devices.device_id'),
('00600023-0000-4000-8000-000000000035', '00500006-0000-4000-8000-000000000006', 'event_type', 'string', true, false, false, false, -1, -1, false, 'alert | error | info | maintenance'),
('00600024-0000-4000-8000-000000000036', '00500006-0000-4000-8000-000000000006', 'severity', 'string', true, false, false, false, -1, -1, false, 'critical | high | medium | low'),
('00600025-0000-4000-8000-000000000037', '00500006-0000-4000-8000-000000000006', 'message', 'string', false, false, false, false, -1, -1, false, 'Event payload message'),
('00600026-0000-4000-8000-000000000038', '00500006-0000-4000-8000-000000000006', 'event_timestamp', 'timestamp', true, false, false, true, -1, 1, false, 'Event timestamp (UTC)'),

-- products table properties (00500007 — Product Catalog Contract, deprecated)
('00600027-0000-4000-8000-000000000039', '00500007-0000-4000-8000-000000000007', 'sku', 'string', true, true, true, false, 1, -1, true, 'Stock keeping unit (unique)'),
('00600028-0000-4000-8000-000000000040', '00500007-0000-4000-8000-000000000007', 'product_name', 'string', true, false, false, false, -1, -1, false, 'Display name'),
('00600029-0000-4000-8000-000000000041', '00500007-0000-4000-8000-000000000007', 'category_id', 'string', true, false, false, false, -1, -1, false, 'FK to product_categories'),
('0060002a-0000-4000-8000-000000000042', '00500007-0000-4000-8000-000000000007', 'list_price', 'decimal', true, false, false, false, -1, -1, true, 'List price in store currency'),
('0060002b-0000-4000-8000-000000000043', '00500007-0000-4000-8000-000000000007', 'is_active', 'boolean', true, false, false, false, -1, -1, false, 'Active in catalog'),

-- product_categories table properties (00500008)
('0060002c-0000-4000-8000-000000000044', '00500008-0000-4000-8000-000000000008', 'category_id', 'string', true, true, true, false, 1, -1, true, 'Unique category identifier'),
('0060002d-0000-4000-8000-000000000045', '00500008-0000-4000-8000-000000000008', 'name', 'string', true, false, false, false, -1, -1, false, 'Category display name'),
('0060002e-0000-4000-8000-000000000046', '00500008-0000-4000-8000-000000000008', 'parent_category_id', 'string', false, false, false, false, -1, -1, false, 'Parent (for hierarchy)'),

-- sensor_readings table properties (00500009 — IoT Sensor Contract, retired)
('0060002f-0000-4000-8000-000000000047', '00500009-0000-4000-8000-000000000009', 'sensor_id', 'string', true, false, true, false, 1, -1, true, 'Sensor identifier (composite PK with timestamp)'),
('00600030-0000-4000-8000-000000000048', '00500009-0000-4000-8000-000000000009', 'reading_timestamp', 'timestamp', true, false, true, true, 2, 1, true, 'Reading time (composite PK, partition)'),
('00600031-0000-4000-8000-000000000049', '00500009-0000-4000-8000-000000000009', 'value', 'decimal', true, false, false, false, -1, -1, false, 'Measured value'),
('00600032-0000-4000-8000-000000000050', '00500009-0000-4000-8000-000000000009', 'unit', 'string', true, false, false, false, -1, -1, false, 'Unit of measurement'),

-- transactions table properties (0050000a — Financial Transactions, draft)
('00600033-0000-4000-8000-000000000051', '0050000a-0000-4000-8000-000000000010', 'transaction_id', 'string', true, true, true, false, 1, -1, true, 'Unique transaction identifier'),
('00600034-0000-4000-8000-000000000052', '0050000a-0000-4000-8000-000000000010', 'account_id', 'string', true, false, false, false, -1, -1, true, 'Internal account identifier'),
('00600035-0000-4000-8000-000000000053', '0050000a-0000-4000-8000-000000000010', 'amount', 'decimal', true, false, false, false, -1, -1, true, 'Transaction amount (>= 0)'),
('00600036-0000-4000-8000-000000000054', '0050000a-0000-4000-8000-000000000010', 'currency', 'string', true, false, false, false, -1, -1, true, 'ISO-4217 currency code'),
('00600037-0000-4000-8000-000000000055', '0050000a-0000-4000-8000-000000000010', 'transaction_date', 'date', true, false, false, true, -1, 1, false, 'Transaction date (partition key)'),
('00600038-0000-4000-8000-000000000056', '0050000a-0000-4000-8000-000000000010', 'transaction_type', 'string', true, false, false, false, -1, -1, false, 'debit | credit | transfer'),

-- currencies table properties (0050000b)
('00600039-0000-4000-8000-000000000057', '0050000b-0000-4000-8000-000000000011', 'currency_code', 'string', true, false, true, false, 1, -1, true, 'ISO-4217 code (composite PK with date)'),
('0060003a-0000-4000-8000-000000000058', '0050000b-0000-4000-8000-000000000011', 'rate_date', 'date', true, false, true, false, 2, -1, true, 'Rate effective date (composite PK)'),
('0060003b-0000-4000-8000-000000000059', '0050000b-0000-4000-8000-000000000011', 'rate_to_usd', 'decimal', true, false, false, false, -1, -1, false, 'FX rate to USD on the given date'),

-- inventory_levels table properties (0050000c — Inventory Management Contract, deprecated)
('0060003c-0000-4000-8000-000000000060', '0050000c-0000-4000-8000-000000000012', 'product_id', 'string', true, false, true, false, 1, -1, true, 'FK to products.sku (composite PK with warehouse_id)'),
('0060003d-0000-4000-8000-000000000061', '0050000c-0000-4000-8000-000000000012', 'warehouse_id', 'string', true, false, true, false, 2, -1, true, 'Warehouse identifier (composite PK)'),
('0060003e-0000-4000-8000-000000000062', '0050000c-0000-4000-8000-000000000012', 'quantity_on_hand', 'integer', true, false, false, false, -1, -1, true, 'Current quantity on hand (>= 0)'),
('0060003f-0000-4000-8000-000000000063', '0050000c-0000-4000-8000-000000000012', 'reorder_point', 'integer', false, false, false, false, -1, -1, false, 'Quantity at which reorder is triggered'),
('00600040-0000-4000-8000-000000000064', '0050000c-0000-4000-8000-000000000012', 'last_updated', 'timestamp', true, false, false, false, -1, -1, false, 'Last stock update timestamp (UTC)')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 4d. DATA CONTRACT QUALITY CHECKS (type=030)
-- ============================================================================
-- ODCS quality checks — object-level (table) and property-level (column).
-- Demonstrates not-null, uniqueness, range, regex, and freshness rules.

INSERT INTO data_contract_quality_checks (id, object_id, property_id, level, name, description, dimension, business_impact, severity, type, rule, must_be, must_not_be, must_be_gt, must_be_ge, must_be_lt, must_be_le, must_be_between_min, must_be_between_max, query, engine, implementation, schedule, scheduler) VALUES
-- Customers table — 00500001
('03000001-0000-4000-8000-000000000001', '00500001-0000-4000-8000-000000000001', NULL,                                       'object',   'row_count_min',         'Customers table should have at least 1,000 rows in production', 'completeness', 'operational', 'error',   'library', 'rowCountCheck',     NULL, NULL, NULL, '1000', NULL, NULL, NULL, NULL, NULL, NULL, NULL, '0 6 * * *',    'airflow'),
('03000002-0000-4000-8000-000000000002', '00500001-0000-4000-8000-000000000001', '00600001-0000-4000-8000-000000000001',     'property', 'customer_id_not_null',  'customer_id must never be NULL',                                'completeness', 'regulatory',  'error',   'library', 'notNull',           NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, '@hourly',      'airflow'),
('03000003-0000-4000-8000-000000000003', '00500001-0000-4000-8000-000000000001', '00600001-0000-4000-8000-000000000001',     'property', 'customer_id_unique',    'customer_id must be unique across the customers table',         'uniqueness',   'regulatory',  'error',   'library', 'unique',            NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, '@daily',       'airflow'),
('03000004-0000-4000-8000-000000000004', '00500001-0000-4000-8000-000000000001', '00600002-0000-4000-8000-000000000002',     'property', 'email_format',          'email must match RFC-5322 simple regex',                        'conformity',   'operational', 'warning', 'library', 'regex',             '^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$', NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, '@daily', 'airflow'),
('03000005-0000-4000-8000-000000000005', '00500001-0000-4000-8000-000000000001', '00600007-0000-4000-8000-000000000007',     'property', 'country_code_iso',      'country_code must be ISO 3166-1 alpha-2 (length=2 uppercase)',  'conformity',   'operational', 'warning', 'library', 'regex',             '^[A-Z]{2}$', NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, '@daily',       'airflow'),
('03000006-0000-4000-8000-000000000006', '00500001-0000-4000-8000-000000000001', '00600009-0000-4000-8000-000000000009',     'property', 'account_status_values', 'account_status must be one of the allowed values',              'conformity',   'operational', 'error',   'library', 'enumValues',        'active,suspended,closed,pending_verification', NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, '@hourly', 'airflow'),

-- Devices table — 00500004
('03000007-0000-4000-8000-000000000007', '00500004-0000-4000-8000-000000000004', '0060000b-0000-4000-8000-000000000011',     'property', 'device_id_not_null',    'device_id must never be NULL',                                  'completeness', 'operational', 'error',   'library', 'notNull',           NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, '@hourly',      'airflow'),
('03000008-0000-4000-8000-000000000008', '00500004-0000-4000-8000-000000000004', '0060000b-0000-4000-8000-000000000011',     'property', 'device_id_unique',      'device_id must be globally unique',                             'uniqueness',   'operational', 'error',   'library', 'unique',            NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, '@daily',       'airflow'),
('03000009-0000-4000-8000-000000000009', '00500004-0000-4000-8000-000000000004', '0060000e-0000-4000-8000-000000000014',     'property', 'status_values',         'status must be one of the allowed device states',               'conformity',   'operational', 'warning', 'library', 'enumValues',        'active,inactive,maintenance,faulty,decommissioned', NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, '@hourly', 'airflow'),

-- Device telemetry table — 00500005
('0300000a-0000-4000-8000-000000000010', '00500005-0000-4000-8000-000000000005', '0060001e-0000-4000-8000-000000000030',     'property', 'metric_value_range',    'metric_value must be in plausible sensor range [-100, 10000]',  'accuracy',     'operational', 'warning', 'library', 'rangeCheck',        NULL, NULL, NULL, NULL, NULL, NULL, '-100', '10000', NULL, NULL, NULL, '@hourly', 'airflow'),
('0300000b-0000-4000-8000-000000000011', '00500005-0000-4000-8000-000000000005', NULL,                                       'object',   'freshness_30min',       'Telemetry table must have rows within last 30 minutes',         'timeliness',   'operational', 'error',   'sql',     NULL,                NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, 'SELECT MAX(reading_timestamp) > NOW() - INTERVAL ''30 minutes'' FROM iot.device_telemetry_live', 'spark', NULL, '*/15 * * * *', 'airflow'),

-- Financial Transactions (draft contract — 0050000a)
('0300000c-0000-4000-8000-000000000012', '0050000a-0000-4000-8000-000000000010', '00600035-0000-4000-8000-000000000053',     'property', 'amount_non_negative',   'amount must be >= 0',                                           'accuracy',     'regulatory',  'error',   'library', 'rangeCheck',        NULL, NULL, NULL, '0',  NULL, NULL, NULL, NULL, NULL, NULL, NULL, '@hourly',      'airflow'),
('0300000d-0000-4000-8000-000000000013', '0050000a-0000-4000-8000-000000000010', '00600036-0000-4000-8000-000000000054',     'property', 'currency_iso4217',      'currency must be ISO-4217 (length=3 uppercase)',                'conformity',   'regulatory',  'error',   'library', 'regex',             '^[A-Z]{3}$', NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, '@daily',       'airflow'),
('0300000e-0000-4000-8000-000000000014', '0050000a-0000-4000-8000-000000000010', '00600033-0000-4000-8000-000000000051',     'property', 'transaction_id_unique', 'transaction_id must be unique',                                 'uniqueness',   'regulatory',  'error',   'library', 'unique',            NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, '@daily',       'airflow'),

-- Inventory levels (deprecated contract — 0050000c)
('0300000f-0000-4000-8000-000000000015', '0050000c-0000-4000-8000-000000000012', '0060003e-0000-4000-8000-000000000062',     'property', 'qty_non_negative',      'quantity_on_hand must be an integer >= 0',                      'accuracy',     'operational', 'error',   'library', 'rangeCheck',        NULL, NULL, NULL, '0',  NULL, NULL, NULL, NULL, NULL, NULL, NULL, '@daily',       'airflow')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 5. DATA PRODUCTS (type=007)
-- ============================================================================

INSERT INTO data_products (id, api_version, kind, status, name, version, tenant, owner_team_id, max_level_inheritance, published, publication_scope, created_at, updated_at, version_family_id) VALUES
('00700001-0000-4000-8000-000000000001', 'v1.0.0', 'DataProduct', 'active', 'POS Transaction Stream v1', '1.0.0', 'retail-demo', '00100001-0000-4000-8000-000000000001', 99, true, 'org', NOW(), NOW(), '00700001-0000-4000-8000-000000000001'),
('00700002-0000-4000-8000-000000000002', 'v1.0.0', 'DataProduct', 'active', 'Prepared Sales Transactions v1', '1.0.0', 'retail-demo', '00100001-0000-4000-8000-000000000001', 99, true, 'org', NOW(), NOW(), '00700002-0000-4000-8000-000000000002'),
('00700003-0000-4000-8000-000000000003', 'v1.0.0', 'DataProduct', 'active', 'Demand Forecast Model Output v1', '1.0.0', 'retail-demo', '00100002-0000-4000-8000-000000000002', 99, true, 'org', NOW(), NOW(), '00700003-0000-4000-8000-000000000003'),
('00700004-0000-4000-8000-000000000004', 'v1.0.0', 'DataProduct', 'active', 'Inventory Optimization Recommendations v1', '1.0.0', 'retail-demo', '00100001-0000-4000-8000-000000000001', 99, true, 'org', NOW(), NOW(), '00700004-0000-4000-8000-000000000004'),
('00700005-0000-4000-8000-000000000005', 'v1.0.0', 'DataProduct', 'active', 'Price Optimization Model Output v1', '1.0.0', 'retail-demo', '00100002-0000-4000-8000-000000000002', 99, true, 'org', NOW(), NOW(), '00700005-0000-4000-8000-000000000005'),
('00700006-0000-4000-8000-000000000006', 'v1.0.0', 'DataProduct', 'active', 'Customer Marketing Recommendations v1', '1.0.0', 'retail-demo', '00100004-0000-4000-8000-000000000004', 99, true, 'org', NOW(), NOW(), '00700006-0000-4000-8000-000000000006'),
('00700007-0000-4000-8000-000000000007', 'v1.0.0', 'DataProduct', 'active', 'Retail Performance Dashboard Data v1', '1.0.0', 'retail-demo', '00100002-0000-4000-8000-000000000002', 99, true, 'org', NOW(), NOW(), '00700007-0000-4000-8000-000000000007')
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 5b. DATA PRODUCT DESCRIPTIONS (type=008)
-- ============================================================================

INSERT INTO data_product_descriptions (id, product_id, purpose, usage, limitations) VALUES
('00800001-0000-4000-8000-000000000001', '00700001-0000-4000-8000-000000000001', 'Provide real-time point-of-sale transaction data from store systems for downstream analytics and operational use cases.', 'Consume this stream for real-time fraud detection, inventory tracking, or as a foundation for prepared analytics datasets.', 'Raw data format may contain system-specific codes. Some transactions may have delayed timestamps.'),
('00800002-0000-4000-8000-000000000002', '00700002-0000-4000-8000-000000000002', 'Provide cleaned, validated, and standardized sales transaction data ready for analytics consumption.', 'Use for BI reporting, demand forecasting, customer analytics, and other downstream analytical use cases.', 'Data is batch-processed with 1-hour lag. PII fields are masked according to data governance policies.'),
('00800003-0000-4000-8000-000000000003', '00700003-0000-4000-8000-000000000003', 'Provide predicted demand for products at various locations based on historical sales and external factors.', 'Use for inventory planning, supply chain optimization, and promotional planning.', 'Forecasts are updated daily. Accuracy degrades beyond 30-day horizon.'),
('00800004-0000-4000-8000-000000000004', '00700004-0000-4000-8000-000000000004', 'Provide automated inventory reordering recommendations based on demand forecasts and current stock levels.', 'API consumed by inventory management system to trigger automated reorders.', 'Recommendations assume lead times from supplier contracts.'),
('00800005-0000-4000-8000-000000000005', '00700005-0000-4000-8000-000000000005', 'Provide data-driven pricing recommendations based on demand elasticity and competitive positioning.', 'Review recommendations weekly and apply to pricing systems via bulk import.', 'Model excludes promotional pricing. Recommendations should be reviewed by category managers.'),
('00800006-0000-4000-8000-000000000006', '00700006-0000-4000-8000-000000000006', 'Provide targeted customer segments and personalized product recommendations for marketing campaigns.', 'Export customer lists weekly for email campaigns. Use real-time API for website personalization.', 'Contains PII - restricted access. Email frequency caps applied per GDPR.'),
('00800007-0000-4000-8000-000000000007', '00700007-0000-4000-8000-000000000007', 'Provide aggregated, denormalized data optimized for executive-level retail performance dashboards.', 'Connect BI tools directly via provided connection string. Data refreshes nightly at 2 AM EST.', 'Historical data limited to 2 years rolling window.')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 5c. DATA PRODUCT OUTPUT PORTS (type=009)
-- ============================================================================

INSERT INTO data_product_output_ports (id, product_id, name, version, description, port_type, status, contract_id, contains_pii, auto_approve, server) VALUES
('00900001-0000-4000-8000-000000000001', '00700001-0000-4000-8000-000000000001', 'POS Kafka Stream', '1.0.0', 'Real-time feed of raw POS transaction events', 'kafka', 'active', 'pos-transaction-contract-v1', false, false, '{"host": "kafka.example.com", "topic": "pos-transactions-raw-v1"}'),
('00900002-0000-4000-8000-000000000002', '00700002-0000-4000-8000-000000000002', 'prepared_sales_delta', '1.0.0', 'Delta table containing cleaned sales transactions', 'table', 'active', 'prepared-sales-contract-v1', true, false, '{"location": "s3://data-lake/prepared/retail/sales/v1", "format": "delta"}'),
('00900003-0000-4000-8000-000000000003', '00700003-0000-4000-8000-000000000003', 'demand_forecast_table', '1.0.0', 'Delta table containing product demand forecasts', 'table', 'active', 'demand-forecast-contract-v1', false, true, '{"location": "s3://data-analytics/retail/forecast/v1", "format": "delta"}'),
('00900004-0000-4000-8000-000000000004', '00700004-0000-4000-8000-000000000004', 'Inventory Reorder API', '1.0.0', 'API endpoint for inventory management system', 'api', 'active', NULL, false, false, '{"location": "https://api.example.com/inventory/reorder/v1"}'),
('00900005-0000-4000-8000-000000000005', '00700005-0000-4000-8000-000000000005', 'price_recommendations_table', '1.0.0', 'Delta table with optimal price recommendations', 'table', 'active', 'price-recommendations-contract-v1', false, false, '{"location": "s3://data-analytics/retail/pricing/v1", "format": "delta"}'),
('00900006-0000-4000-8000-000000000006', '00700006-0000-4000-8000-000000000006', 'marketing_campaign_list', '1.0.0', 'CSV file with customer IDs and recommended campaigns', 'file', 'active', NULL, true, false, '{"location": "s3://data-marketing/retail/campaigns/v1/targets.csv", "format": "csv"}'),
('00900007-0000-4000-8000-000000000007', '00700007-0000-4000-8000-000000000007', 'BI Tool Connection', '1.0.0', 'Direct connection endpoint for BI tool consumption', 'dashboard', 'active', NULL, false, true, '{"location": "https://bi.example.com/dashboards/retail-perf-v1"}')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 5d. DATA PRODUCT INPUT PORTS (type=00a)
-- ============================================================================

INSERT INTO data_product_input_ports (id, product_id, name, version, contract_id) VALUES
('00a00001-0000-4000-8000-000000000001', '00700002-0000-4000-8000-000000000002', 'Raw POS Stream', '1.0.0', 'pos-transaction-contract-v1'),
('00a00002-0000-4000-8000-000000000002', '00700003-0000-4000-8000-000000000003', 'Prepared Sales Data', '1.0.0', 'prepared-sales-contract-v1'),
('00a00003-0000-4000-8000-000000000003', '00700004-0000-4000-8000-000000000004', 'Demand Forecast Data', '1.0.0', 'demand-forecast-contract-v1'),
('00a00004-0000-4000-8000-000000000004', '00700005-0000-4000-8000-000000000005', 'Demand Forecast Data', '1.0.0', 'demand-forecast-contract-v1'),
('00a00005-0000-4000-8000-000000000005', '00700005-0000-4000-8000-000000000005', 'Competitor Pricing Feed', '1.0.0', 'competitor-pricing-contract-v1'),
('00a00006-0000-4000-8000-000000000006', '00700006-0000-4000-8000-000000000006', 'Prepared Sales Data', '1.0.0', 'prepared-sales-contract-v1'),
('00a00007-0000-4000-8000-000000000007', '00700006-0000-4000-8000-000000000006', 'Customer Profile Data', '1.0.0', 'customer-profile-contract-v1'),
('00a00008-0000-4000-8000-000000000008', '00700007-0000-4000-8000-000000000007', 'Prepared Sales Data', '1.0.0', 'prepared-sales-contract-v1'),
('00a00009-0000-4000-8000-000000000009', '00700007-0000-4000-8000-000000000007', 'Demand Forecast Data', '1.0.0', 'demand-forecast-contract-v1'),
('00a0000a-0000-4000-8000-000000000010', '00700007-0000-4000-8000-000000000007', 'Inventory Snapshot', '1.0.0', 'inventory-snapshot-contract-v1')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 5e. DATA PRODUCT SUPPORT CHANNELS (type=00b)
-- ============================================================================

INSERT INTO data_product_support_channels (id, product_id, channel, url, tool, scope, description) VALUES
('00b00001-0000-4000-8000-000000000001', '00700001-0000-4000-8000-000000000001', 'pos-stream-support', 'https://slack.com/channels/pos-stream-support', 'slack', 'interactive', '24/7 support channel for POS stream issues'),
('00b00002-0000-4000-8000-000000000002', '00700002-0000-4000-8000-000000000002', 'prepared-data-support', 'https://slack.com/channels/prepared-data-support', 'slack', 'issues', NULL),
('00b00003-0000-4000-8000-000000000003', '00700003-0000-4000-8000-000000000003', 'ml-support', 'https://teams.com/channels/ml-support', 'teams', 'interactive', NULL),
('00b00004-0000-4000-8000-000000000004', '00700004-0000-4000-8000-000000000004', 'inventory-ops-support', 'https://jira.example.com/projects/INV', 'ticket', 'issues', 'JIRA project for inventory optimization issues'),
('00b00005-0000-4000-8000-000000000005', '00700005-0000-4000-8000-000000000005', 'pricing-team', 'https://slack.com/channels/pricing-team', 'slack', 'interactive', NULL),
('00b00006-0000-4000-8000-000000000006', '00700006-0000-4000-8000-000000000006', 'marketing-ops', 'https://slack.com/channels/marketing-ops', 'slack', 'announcements', 'Campaign launch announcements and coordination'),
('00b00007-0000-4000-8000-000000000007', '00700007-0000-4000-8000-000000000007', 'bi-support', 'https://teams.com/channels/bi-support', 'teams', 'interactive', NULL)

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 5f. DATA PRODUCT TEAMS (type=00c)
-- ============================================================================

INSERT INTO data_product_teams (id, product_id, name, description) VALUES
('00c00001-0000-4000-8000-000000000001', '00700001-0000-4000-8000-000000000001', 'Data Engineering', NULL),
('00c00002-0000-4000-8000-000000000002', '00700002-0000-4000-8000-000000000002', 'Data Engineering', NULL),
('00c00003-0000-4000-8000-000000000003', '00700003-0000-4000-8000-000000000003', 'Analytics Team', NULL),
('00c00004-0000-4000-8000-000000000004', '00700004-0000-4000-8000-000000000004', 'Operations Team', NULL),
('00c00005-0000-4000-8000-000000000005', '00700005-0000-4000-8000-000000000005', 'Analytics Team', NULL),
('00c00006-0000-4000-8000-000000000006', '00700006-0000-4000-8000-000000000006', 'Marketing Team', NULL),
('00c00007-0000-4000-8000-000000000007', '00700007-0000-4000-8000-000000000007', 'Analytics Team', NULL)

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 5g. DATA PRODUCT TEAM MEMBERS (type=00d)
-- ============================================================================

INSERT INTO data_product_team_members (id, team_id, username, name, role) VALUES
('00d00001-0000-4000-8000-000000000001', '00c00001-0000-4000-8000-000000000001', 'eng-lead@example.com', 'Alice Engineer', 'owner'),
('00d00002-0000-4000-8000-000000000002', '00c00002-0000-4000-8000-000000000002', 'eng-lead@example.com', 'Alice Engineer', 'owner'),
('00d00003-0000-4000-8000-000000000003', '00c00002-0000-4000-8000-000000000002', 'data-steward@example.com', 'Bob Steward', 'data steward'),
('00d00004-0000-4000-8000-000000000004', '00c00003-0000-4000-8000-000000000003', 'ml-lead@example.com', 'Charlie ML', 'owner'),
('00d00005-0000-4000-8000-000000000005', '00c00003-0000-4000-8000-000000000003', 'data-scientist@example.com', 'Dana Scientist', 'contributor'),
('00d00006-0000-4000-8000-000000000006', '00c00004-0000-4000-8000-000000000004', 'ops-lead@example.com', 'Eve Operations', 'owner'),
('00d00007-0000-4000-8000-000000000007', '00c00005-0000-4000-8000-000000000005', 'pricing-analyst@example.com', 'Frank Analyst', 'owner'),
('00d00008-0000-4000-8000-000000000008', '00c00006-0000-4000-8000-000000000006', 'marketing-lead@example.com', 'Grace Marketing', 'owner'),
('00d00009-0000-4000-8000-000000000009', '00c00007-0000-4000-8000-000000000007', 'bi-dev@example.com', 'Henry BI', 'owner')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 6. DATA ASSET REVIEWS (type=00e)
-- ============================================================================

INSERT INTO data_asset_review_requests (id, requester_email, reviewer_email, status, notes, created_at, updated_at) VALUES
('00e00001-0000-4000-8000-000000000001', 'data.user@example.com', 'data.steward@example.com', 'queued', 'Initial review request for core sales data.', NOW(), NOW()),
('00e00002-0000-4000-8000-000000000002', 'analyst@example.com', 'data.steward@example.com', 'in_review', 'Checking staging data before promotion.', NOW(), NOW()),
('00e00003-0000-4000-8000-000000000003', 'data.user@example.com', 'security.officer@example.com', 'approved', 'Security review completed and approved.', NOW(), NOW()),
('00e00004-0000-4000-8000-000000000004', 'trainee@example.com', 'data.steward@example.com', 'needs_review', 'Please clarify the view logic and data sources.', NOW(), NOW()),
('00e00005-0000-4000-8000-000000000005', 'data.engineer@example.com', 'data.architect@example.com', 'queued', 'Review new utility function and its associated storage volume.', NOW(), NOW()),
('00e00006-0000-4000-8000-000000000006', 'data.scientist@example.com', 'lead.data.scientist@example.com', 'in_review', 'Please review this new exploratory analysis notebook for PII and best practices.', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 6b. REVIEWED ASSETS (type=00f)
-- ============================================================================

INSERT INTO reviewed_assets (id, review_request_id, asset_fqn, asset_type, status, comments, updated_at) VALUES
('00f00001-0000-4000-8000-000000000001', '00e00001-0000-4000-8000-000000000001', 'main.sales.orders', 'table', 'pending', NULL, NOW()),
('00f00002-0000-4000-8000-000000000002', '00e00001-0000-4000-8000-000000000001', 'main.marketing.campaign_view', 'view', 'pending', NULL, NOW()),
('00f00003-0000-4000-8000-000000000003', '00e00002-0000-4000-8000-000000000002', 'dev.staging.customer_data', 'table', 'approved', 'Looks good. Ready for prod.', NOW()),
('00f00004-0000-4000-8000-000000000004', '00e00002-0000-4000-8000-000000000002', 'dev.staging.udf_process_customer', 'function', 'pending', NULL, NOW()),
('00f00005-0000-4000-8000-000000000005', '00e00003-0000-4000-8000-000000000003', 'sensitive.hr.employee_pii', 'table', 'approved', 'Access restricted. PII confirmed.', NOW()),
('00f00006-0000-4000-8000-000000000006', '00e00004-0000-4000-8000-000000000004', 'main.finance.quarterly_report_view', 'view', 'needs_clarification', 'What is the source for column X? The calculation seems off.', NOW()),
('00f00007-0000-4000-8000-000000000007', '00e00005-0000-4000-8000-000000000005', 'utils.common.fn_clean_string', 'function', 'pending', NULL, NOW()),
('00f00008-0000-4000-8000-000000000008', '00e00005-0000-4000-8000-000000000005', 'utils.common.raw_uploads', 'volume', 'pending', 'Check access permissions and naming convention for this volume.', NOW()),
('00f00009-0000-4000-8000-000000000009', '00e00006-0000-4000-8000-000000000006', '/Repos/shared/exploratory_analysis/customer_segmentation_v1', 'notebook', 'pending', 'Focus on commands 3 and 5 regarding data handling.', NOW())

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 7. NOTIFICATIONS (type=010)
-- ============================================================================

INSERT INTO notifications (id, type, title, subtitle, description, created_at, read, can_delete, recipient) VALUES
('01000001-0000-4000-8000-000000000001', 'success', 'Data Contract Approved', 'Contract: Customer360', 'The data contract for Customer360 has been approved by all stakeholders', NOW() - INTERVAL '1 day', false, true, NULL),
('01000002-0000-4000-8000-000000000002', 'warning', 'Compliance Policy Alert', 'PII Products Under GDPR Controls', 'Some data products tagged pii are not tagged gdpr. Check Compliance dashboard for details.', NOW() - INTERVAL '1 day 1 hour', false, true, NULL),
('01000003-0000-4000-8000-000000000003', 'info', 'New Business Term Added', 'Customer Lifetime Value', 'A new business term has been added to the Finance glossary', NOW() - INTERVAL '2 days', true, true, NULL),
('01000004-0000-4000-8000-000000000004', 'error', 'Security Feature Disabled', 'Column Encryption', 'Column encryption for customer_data.pii_table has been disabled unexpectedly', NOW() - INTERVAL '2 days 2 hours', false, false, NULL),
('01000005-0000-4000-8000-000000000005', 'info', 'System Maintenance', 'Scheduled Downtime', 'System maintenance scheduled for Saturday 20:00 UTC', NOW() - INTERVAL '2 days 4 hours', true, true, NULL)

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 8. COMPLIANCE POLICIES (type=011)
-- ============================================================================

INSERT INTO compliance_policies (id, name, description, failure_message, rule, category, severity, is_active, created_at, updated_at) VALUES
('01100001-0000-4000-8000-000000000001', 'Naming Conventions', 'Verify that all objects follow corporate naming conventions', 
'Names must use snake_case format (lowercase letters with underscores). For example: "customer_orders" is valid, but "CustomerOrders" or "customer-orders" are not. Views must be prefixed with "v_".', 
E'MATCH (obj:Object)\nWHERE obj.type IN [''catalog'', ''schema'', ''table'', ''view'']\nASSERT \n  CASE obj.type\n    WHEN ''catalog'' THEN obj.name MATCHES ''^[a-z][a-z0-9_]*$''\n    WHEN ''schema'' THEN obj.name MATCHES ''^[a-z][a-z0-9_]*$''\n    WHEN ''table'' THEN obj.name MATCHES ''^[a-z][a-z0-9_]*$''\n    WHEN ''view'' THEN obj.name MATCHES ''^v_[a-z][a-z0-9_]*$''\n  END', 'Governance', 'high', true, NOW(), NOW()),
('01100002-0000-4000-8000-000000000002', 'PII Products Under GDPR Controls', 'Ensure data products tagged pii are also tagged gdpr',
'Data product contains PII but is not tagged gdpr. All products with Personally Identifiable Information must follow GDPR controls, including encryption at rest.',
'MATCH (p:data_product) WHERE HAS_TAG(''pii'') ASSERT HAS_TAG(''gdpr'')', 'Security', 'critical', true, NOW(), NOW()),
('01100003-0000-4000-8000-000000000003', 'Contract Purpose Described', 'Ensure active data contracts describe their purpose in at least 70 characters',
'Active data contract has a short purpose description (under 70 characters). Describe what the data is for and its quality expectations before consumers rely on it.',
'MATCH (c:data_contract) WHERE c.status = ''active'' ASSERT LENGTH(c.description) >= 70', 'Data Quality', 'high', true, NOW(), NOW()),
('01100004-0000-4000-8000-000000000004', 'Confidential Contracts Restricted', 'Verify data contracts tagged confidential are also tagged restricted',
'Confidential data contract is not tagged restricted. Confidential data must have restricted access so only authorized groups can read it.',
'MATCH (c:data_contract) WHERE HAS_TAG(''confidential'') ASSERT HAS_TAG(''restricted'')', 'Security', 'critical', true, NOW(), NOW()),
('01100005-0000-4000-8000-000000000005', 'No Deprecated or Retired Contracts', 'Ensure data contracts in use are not deprecated or retired',
'Data contract is deprecated or retired. Move consumers to the replacement contract and stop publishing data under it.',
'MATCH (c:data_contract) ASSERT c.status != ''deprecated'' AND c.status != ''retired''', 'Data Quality', 'medium', true, NOW(), NOW())

ON CONFLICT (id) DO NOTHING;

-- Installs that loaded an earlier version of this preset keep their policy rows
-- (ON CONFLICT DO NOTHING above). Upgrade those rows in place, but only while
-- the rule is still the one shipped before, and only the texts that still have
-- their shipped value, so policies an admin edited are left alone.
UPDATE compliance_policies SET
  name = CASE WHEN name = 'PII Data Encryption'
    THEN 'PII Products Under GDPR Controls' ELSE name END,
  description = CASE WHEN description = 'Ensure all PII data is encrypted at rest'
    THEN 'Ensure data products tagged pii are also tagged gdpr' ELSE description END,
  failure_message = CASE WHEN failure_message = 'All datasets containing Personally Identifiable Information (PII) must be encrypted using AES-256 encryption. Please enable encryption on the table or contact your security team for assistance.'
    THEN 'Data product contains PII but is not tagged gdpr. All products with Personally Identifiable Information must follow GDPR controls, including encryption at rest.' ELSE failure_message END,
  rule = 'MATCH (p:data_product) WHERE HAS_TAG(''pii'') ASSERT HAS_TAG(''gdpr'')',
  updated_at = NOW()
WHERE id = '01100002-0000-4000-8000-000000000002'
  AND rule = 'MATCH (d:Dataset) WHERE d.contains_pii = true ASSERT d.encryption = ''AES256''';

UPDATE compliance_policies SET
  name = CASE WHEN name = 'Data Quality Thresholds'
    THEN 'Contract Purpose Described' ELSE name END,
  description = CASE WHEN description = 'Maintain data quality metrics above defined thresholds'
    THEN 'Ensure active data contracts describe their purpose in at least 70 characters' ELSE description END,
  failure_message = CASE WHEN failure_message = 'Data quality must meet minimum standards: completeness > 95% and accuracy > 98%. Review the data pipeline for missing or incorrect values before publishing.'
    THEN 'Active data contract has a short purpose description (under 70 characters). Describe what the data is for and its quality expectations before consumers rely on it.' ELSE failure_message END,
  rule = 'MATCH (c:data_contract) WHERE c.status = ''active'' ASSERT LENGTH(c.description) >= 70',
  updated_at = NOW()
WHERE id = '01100003-0000-4000-8000-000000000003'
  AND rule = 'MATCH (d:Dataset) ASSERT d.completeness > 0.95 AND d.accuracy > 0.98';

UPDATE compliance_policies SET
  name = CASE WHEN name = 'Access Control'
    THEN 'Confidential Contracts Restricted' ELSE name END,
  description = CASE WHEN description = 'Verify proper access controls on sensitive data'
    THEN 'Verify data contracts tagged confidential are also tagged restricted' ELSE description END,
  failure_message = CASE WHEN failure_message = 'High-sensitivity datasets must have restricted access controls configured. Please set access_level to "restricted" and ensure only authorized groups have access.'
    THEN 'Confidential data contract is not tagged restricted. Confidential data must have restricted access so only authorized groups can read it.' ELSE failure_message END,
  rule = 'MATCH (c:data_contract) WHERE HAS_TAG(''confidential'') ASSERT HAS_TAG(''restricted'')',
  updated_at = NOW()
WHERE id = '01100004-0000-4000-8000-000000000004'
  AND rule = 'MATCH (d:Dataset) WHERE d.sensitivity = ''high'' ASSERT d.access_level = ''restricted''';

UPDATE compliance_policies SET
  name = CASE WHEN name = 'Data Freshness'
    THEN 'No Deprecated or Retired Contracts' ELSE name END,
  description = CASE WHEN description = 'Ensure data is updated within defined timeframes'
    THEN 'Ensure data contracts in use are not deprecated or retired' ELSE description END,
  failure_message = CASE WHEN failure_message = 'Data appears to be stale (not updated within the last 24 hours). Check the data pipeline status and ensure scheduled jobs are running correctly.'
    THEN 'Data contract is deprecated or retired. Move consumers to the replacement contract and stop publishing data under it.' ELSE failure_message END,
  rule = 'MATCH (c:data_contract) ASSERT c.status != ''deprecated'' AND c.status != ''retired''',
  updated_at = NOW()
WHERE id = '01100005-0000-4000-8000-000000000005'
  AND rule = 'MATCH (d:Dataset) ASSERT d.last_updated > datetime() - duration(''P1D'')';



-- ============================================================================
-- 8b. COMPLIANCE RUNS (type=012)
-- ============================================================================

INSERT INTO compliance_runs (id, policy_id, status, started_at, finished_at, success_count, failure_count, score) VALUES
('01200001-0000-4000-8000-000000000001', '01100001-0000-4000-8000-000000000001', 'succeeded', NOW() - INTERVAL '1 day', NOW() - INTERVAL '1 day' + INTERVAL '1 minute', 4, 2, 66.7),
('01200002-0000-4000-8000-000000000002', '01100001-0000-4000-8000-000000000001', 'succeeded', NOW() - INTERVAL '2 days', NOW() - INTERVAL '2 days' + INTERVAL '2 minutes', 5, 1, 83.3),
('01200003-0000-4000-8000-000000000003', '01100002-0000-4000-8000-000000000002', 'succeeded', NOW() - INTERVAL '1 day', NOW() - INTERVAL '1 day' + INTERVAL '40 seconds', 1, 1, 50),
('01200004-0000-4000-8000-000000000004', '01100003-0000-4000-8000-000000000003', 'succeeded', NOW() - INTERVAL '3 days', NOW() - INTERVAL '3 days' + INTERVAL '1 minute 10 seconds', 2, 1, 66.67),
('01200005-0000-4000-8000-000000000005', '01100004-0000-4000-8000-000000000004', 'succeeded', NOW() - INTERVAL '4 days', NOW() - INTERVAL '4 days' + INTERVAL '35 seconds', 1, 1, 50),
('01200006-0000-4000-8000-000000000006', '01100005-0000-4000-8000-000000000005', 'succeeded', NOW() - INTERVAL '5 days', NOW() - INTERVAL '5 days' + INTERVAL '28 seconds', 4, 3, 57.14)
ON CONFLICT (id) DO UPDATE SET status = EXCLUDED.status, success_count = EXCLUDED.success_count,
  failure_count = EXCLUDED.failure_count, score = EXCLUDED.score;


-- ============================================================================
-- 8c. COMPLIANCE RESULTS (type=013)
-- ============================================================================

-- Sample results of a real run of each policy above. A load replaces the ones an earlier
-- version of this preset inserted for the same sample runs.
DELETE FROM compliance_results WHERE run_id IN ('01200003-0000-4000-8000-000000000003', '01200004-0000-4000-8000-000000000004', '01200005-0000-4000-8000-000000000005', '01200006-0000-4000-8000-000000000006');

INSERT INTO compliance_results (id, run_id, object_type, object_id, object_name, passed, message, created_at) VALUES
('01300001-0000-4000-8000-000000000001', '01200001-0000-4000-8000-000000000001', 'catalog', 'analytics', 'analytics', true, NULL, NOW()),
('01300002-0000-4000-8000-000000000002', '01200001-0000-4000-8000-000000000001', 'schema', 'customer_360', 'customer_360', true, NULL, NOW()),
('01300003-0000-4000-8000-000000000003', '01200001-0000-4000-8000-000000000001', 'table', 'Orders', 'Orders', false, 'Expected name to match ^[a-z][a-z0-9_]*$', NOW()),
('01300004-0000-4000-8000-000000000004', '01200001-0000-4000-8000-000000000001', 'view', 'orders_view', 'orders_view', false, 'Views must start with v_', NOW()),
('01300005-0000-4000-8000-000000000005', '01200003-0000-4000-8000-000000000003', 'data_product', '00700006-0000-4000-8000-000000000006', 'Customer Marketing Recommendations v1', true, NULL, NOW()),
('01300006-0000-4000-8000-000000000006', '01200003-0000-4000-8000-000000000003', 'data_product', '00700002-0000-4000-8000-000000000002', 'Prepared Sales Transactions v1', false, 'Assertion failed for data_product Prepared Sales Transactions v1', NOW()),
('01300007-0000-4000-8000-000000000007', '01200004-0000-4000-8000-000000000004', 'data_contract', '00400001-0000-4000-8000-000000000001', 'Customer Data Contract', true, NULL, NOW()),
('01300008-0000-4000-8000-000000000008', '01200004-0000-4000-8000-000000000004', 'data_contract', '00400003-0000-4000-8000-000000000003', 'Data Sharing Agreement', false, 'Assertion failed for data_contract Data Sharing Agreement', NOW()),
('01300009-0000-4000-8000-000000000009', '01200004-0000-4000-8000-000000000004', 'data_contract', '00400004-0000-4000-8000-000000000004', 'IoT Device Data Contract', true, NULL, NOW()),
('0130000a-0000-4000-8000-000000000010', '01200005-0000-4000-8000-000000000005', 'data_contract', '00400001-0000-4000-8000-000000000001', 'Customer Data Contract', false, 'Assertion failed for data_contract Customer Data Contract', NOW()),
('0130000b-0000-4000-8000-000000000011', '01200005-0000-4000-8000-000000000005', 'data_contract', '00400006-0000-4000-8000-000000000006', 'Financial Transactions Contract', true, NULL, NOW()),
('0130000c-0000-4000-8000-000000000012', '01200006-0000-4000-8000-000000000006', 'data_contract', '00400001-0000-4000-8000-000000000001', 'Customer Data Contract', true, NULL, NOW()),
('0130000d-0000-4000-8000-000000000013', '01200006-0000-4000-8000-000000000006', 'data_contract', '00400003-0000-4000-8000-000000000003', 'Data Sharing Agreement', true, NULL, NOW()),
('0130000e-0000-4000-8000-000000000014', '01200006-0000-4000-8000-000000000006', 'data_contract', '00400006-0000-4000-8000-000000000006', 'Financial Transactions Contract', true, NULL, NOW()),
('0130000f-0000-4000-8000-000000000015', '01200006-0000-4000-8000-000000000006', 'data_contract', '00400007-0000-4000-8000-000000000007', 'Inventory Management Contract', false, 'Assertion failed for data_contract Inventory Management Contract', NOW()),
('01300010-0000-4000-8000-000000000016', '01200006-0000-4000-8000-000000000006', 'data_contract', '00400004-0000-4000-8000-000000000004', 'IoT Device Data Contract', true, NULL, NOW()),
('01300011-0000-4000-8000-000000000017', '01200006-0000-4000-8000-000000000006', 'data_contract', '00400005-0000-4000-8000-000000000005', 'IoT Sensor Data Contract', false, 'Assertion failed for data_contract IoT Sensor Data Contract', NOW()),
('01300012-0000-4000-8000-000000000018', '01200006-0000-4000-8000-000000000006', 'data_contract', '00400002-0000-4000-8000-000000000002', 'Product Catalog Contract', false, 'Assertion failed for data_contract Product Catalog Contract', NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 9. COST ITEMS (type=014)
-- ============================================================================
-- Note: cost_items.id is UUID type, so we use valid hex UUIDs

INSERT INTO cost_items (id, entity_type, entity_id, title, description, cost_center, custom_center_name, amount_cents, currency, start_month, created_by, created_at, updated_at) VALUES
('01400001-0000-4000-8000-000000000001', 'data_product', '00700001-0000-4000-8000-000000000001', 'Staff', 'Monthly HR cost for developers', 'HR', NULL, 450000, 'USD', '2025-10-01', 'system@demo', NOW(), NOW()),
('01400002-0000-4000-8000-000000000002', 'data_product', '00700001-0000-4000-8000-000000000001', 'Consulting', 'External support', 'OTHER', '3343', 250000, 'USD', '2025-10-01', 'system@demo', NOW(), NOW()),
('01400003-0000-4000-8000-000000000003', 'data_product', '00700001-0000-4000-8000-000000000001', 'Storage', 'Table storage and retention', 'STORAGE', NULL, 120000, 'USD', '2025-10-01', 'system@demo', NOW(), NOW()),
('01400004-0000-4000-8000-000000000004', 'data_product', '00700001-0000-4000-8000-000000000001', 'Maintenance', 'Tooling subscriptions and upkeep', 'MAINTENANCE', NULL, 80000, 'USD', '2025-10-01', 'system@demo', NOW(), NOW()),
('01400005-0000-4000-8000-000000000005', 'data_product', '00700001-0000-4000-8000-000000000001', 'Infra', 'Databricks serverless usage (synced)', 'INFRASTRUCTURE', NULL, 300000, 'USD', '2025-10-01', 'system@demo', NOW(), NOW()),
('01400006-0000-4000-8000-000000000006', 'data_product', '00700002-0000-4000-8000-000000000002', 'Infra', 'Databricks serverless usage (synced)', 'INFRASTRUCTURE', NULL, 220000, 'USD', '2025-10-01', 'system@demo', NOW(), NOW()),
('01400007-0000-4000-8000-000000000007', 'data_product', '00700002-0000-4000-8000-000000000002', 'Staff', 'Data engineer on-call', 'HR', NULL, 350000, 'USD', '2025-10-01', 'system@demo', NOW(), NOW()),
('01400008-0000-4000-8000-000000000008', 'data_product', '00700002-0000-4000-8000-000000000002', 'Storage', 'Delta tables', 'STORAGE', NULL, 90000, 'USD', '2025-10-01', 'system@demo', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 10. RDF TRIPLES - Demo Ontology Concepts (type=020)
-- ============================================================================
-- These define the demo business concepts that are referenced by entity_semantic_links.
-- Without these, clicking on semantic links in the UI would find no matching concepts.
-- Uses the demo namespace: http://demo.ontos.app/concepts#

INSERT INTO rdf_triples (id, subject_uri, predicate_uri, object_value, object_is_uri, context_name, source_type, source_identifier, created_by, created_at) VALUES
-- Domain Concepts (rdf:type skos:Concept)
('02000001-0000-4000-8000-000000000001', 'http://demo.ontos.app/concepts#CustomerDomain', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000002-0000-4000-8000-000000000002', 'http://demo.ontos.app/concepts#CustomerDomain', 'http://www.w3.org/2000/01/rdf-schema#label', 'Customer Domain', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000003-0000-4000-8000-000000000003', 'http://demo.ontos.app/concepts#FinancialDomain', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000004-0000-4000-8000-000000000004', 'http://demo.ontos.app/concepts#FinancialDomain', 'http://www.w3.org/2000/01/rdf-schema#label', 'Financial Domain', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000005-0000-4000-8000-000000000005', 'http://demo.ontos.app/concepts#SalesDomain', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000006-0000-4000-8000-000000000006', 'http://demo.ontos.app/concepts#SalesDomain', 'http://www.w3.org/2000/01/rdf-schema#label', 'Sales Domain', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000007-0000-4000-8000-000000000007', 'http://demo.ontos.app/concepts#MarketingDomain', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000008-0000-4000-8000-000000000008', 'http://demo.ontos.app/concepts#MarketingDomain', 'http://www.w3.org/2000/01/rdf-schema#label', 'Marketing Domain', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000009-0000-4000-8000-000000000009', 'http://demo.ontos.app/concepts#RetailDomain', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200000a-0000-4000-8000-00000000000a', 'http://demo.ontos.app/concepts#RetailDomain', 'http://www.w3.org/2000/01/rdf-schema#label', 'Retail Domain', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200000b-0000-4000-8000-00000000000b', 'http://demo.ontos.app/concepts#ProductDomain', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200000c-0000-4000-8000-00000000000c', 'http://demo.ontos.app/concepts#ProductDomain', 'http://www.w3.org/2000/01/rdf-schema#label', 'Product Domain', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200000d-0000-4000-8000-00000000000d', 'http://demo.ontos.app/concepts#EmployeeDomain', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200000e-0000-4000-8000-00000000000e', 'http://demo.ontos.app/concepts#EmployeeDomain', 'http://www.w3.org/2000/01/rdf-schema#label', 'Employee Domain', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),

-- Business Concepts (for Data Products)
('0200000f-0000-4000-8000-00000000000f', 'http://demo.ontos.app/concepts#Sale', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000010-0000-4000-8000-000000000010', 'http://demo.ontos.app/concepts#Sale', 'http://www.w3.org/2000/01/rdf-schema#label', 'Sale', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000011-0000-4000-8000-000000000011', 'http://demo.ontos.app/concepts#Transaction', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000012-0000-4000-8000-000000000012', 'http://demo.ontos.app/concepts#Transaction', 'http://www.w3.org/2000/01/rdf-schema#label', 'Transaction', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000013-0000-4000-8000-000000000013', 'http://demo.ontos.app/concepts#Customer', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000014-0000-4000-8000-000000000014', 'http://demo.ontos.app/concepts#Customer', 'http://www.w3.org/2000/01/rdf-schema#label', 'Customer', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000015-0000-4000-8000-000000000015', 'http://demo.ontos.app/concepts#Inventory', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000016-0000-4000-8000-000000000016', 'http://demo.ontos.app/concepts#Inventory', 'http://www.w3.org/2000/01/rdf-schema#label', 'Inventory', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000017-0000-4000-8000-000000000017', 'http://demo.ontos.app/concepts#Product', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000018-0000-4000-8000-000000000018', 'http://demo.ontos.app/concepts#Product', 'http://www.w3.org/2000/01/rdf-schema#label', 'Product', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),

-- Glossary Terms (for Data Contracts and Schemas)
('02000019-0000-4000-8000-000000000019', 'http://demo.ontos.app/glossary#Customer', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200001a-0000-4000-8000-00000000001a', 'http://demo.ontos.app/glossary#Customer', 'http://www.w3.org/2000/01/rdf-schema#label', 'Customer', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200001b-0000-4000-8000-00000000001b', 'http://demo.ontos.app/glossary#PersonalData', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200001c-0000-4000-8000-00000000001c', 'http://demo.ontos.app/glossary#PersonalData', 'http://www.w3.org/2000/01/rdf-schema#label', 'Personal Data', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200001d-0000-4000-8000-00000000001d', 'http://demo.ontos.app/glossary#Product', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200001e-0000-4000-8000-00000000001e', 'http://demo.ontos.app/glossary#Product', 'http://www.w3.org/2000/01/rdf-schema#label', 'Product', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200001f-0000-4000-8000-00000000001f', 'http://demo.ontos.app/glossary#Inventory', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000020-0000-4000-8000-000000000020', 'http://demo.ontos.app/glossary#Inventory', 'http://www.w3.org/2000/01/rdf-schema#label', 'Inventory', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000021-0000-4000-8000-000000000021', 'http://demo.ontos.app/glossary#Device', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000022-0000-4000-8000-000000000022', 'http://demo.ontos.app/glossary#Device', 'http://www.w3.org/2000/01/rdf-schema#label', 'Device', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000023-0000-4000-8000-000000000023', 'http://demo.ontos.app/glossary#Telemetry', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000024-0000-4000-8000-000000000024', 'http://demo.ontos.app/glossary#Telemetry', 'http://www.w3.org/2000/01/rdf-schema#label', 'Telemetry', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000025-0000-4000-8000-000000000025', 'http://demo.ontos.app/glossary#Transaction', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000026-0000-4000-8000-000000000026', 'http://demo.ontos.app/glossary#Transaction', 'http://www.w3.org/2000/01/rdf-schema#label', 'Transaction', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000027-0000-4000-8000-000000000027', 'http://demo.ontos.app/glossary#FinancialRecord', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000028-0000-4000-8000-000000000028', 'http://demo.ontos.app/glossary#FinancialRecord', 'http://www.w3.org/2000/01/rdf-schema#label', 'Financial Record', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),

-- Schema-level glossary terms
('02000029-0000-4000-8000-000000000029', 'http://demo.ontos.app/glossary#CustomerProfile', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200002a-0000-4000-8000-00000000002a', 'http://demo.ontos.app/glossary#CustomerProfile', 'http://www.w3.org/2000/01/rdf-schema#label', 'Customer Profile', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200002b-0000-4000-8000-00000000002b', 'http://demo.ontos.app/glossary#MasterData', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200002c-0000-4000-8000-00000000002c', 'http://demo.ontos.app/glossary#MasterData', 'http://www.w3.org/2000/01/rdf-schema#label', 'Master Data', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200002d-0000-4000-8000-00000000002d', 'http://demo.ontos.app/glossary#CustomerPreference', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200002e-0000-4000-8000-00000000002e', 'http://demo.ontos.app/glossary#CustomerPreference', 'http://www.w3.org/2000/01/rdf-schema#label', 'Customer Preference', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200002f-0000-4000-8000-00000000002f', 'http://demo.ontos.app/glossary#Address', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000030-0000-4000-8000-000000000030', 'http://demo.ontos.app/glossary#Address', 'http://www.w3.org/2000/01/rdf-schema#label', 'Address', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000031-0000-4000-8000-000000000031', 'http://demo.ontos.app/glossary#ContactInformation', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000032-0000-4000-8000-000000000032', 'http://demo.ontos.app/glossary#ContactInformation', 'http://www.w3.org/2000/01/rdf-schema#label', 'Contact Information', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000033-0000-4000-8000-000000000033', 'http://demo.ontos.app/glossary#IoTDevice', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000034-0000-4000-8000-000000000034', 'http://demo.ontos.app/glossary#IoTDevice', 'http://www.w3.org/2000/01/rdf-schema#label', 'IoT Device', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000035-0000-4000-8000-000000000035', 'http://demo.ontos.app/glossary#AssetRegistry', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000036-0000-4000-8000-000000000036', 'http://demo.ontos.app/glossary#AssetRegistry', 'http://www.w3.org/2000/01/rdf-schema#label', 'Asset Registry', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000037-0000-4000-8000-000000000037', 'http://demo.ontos.app/glossary#SensorReading', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000038-0000-4000-8000-000000000038', 'http://demo.ontos.app/glossary#SensorReading', 'http://www.w3.org/2000/01/rdf-schema#label', 'Sensor Reading', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000039-0000-4000-8000-000000000039', 'http://demo.ontos.app/glossary#DeviceEvent', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200003a-0000-4000-8000-00000000003a', 'http://demo.ontos.app/glossary#DeviceEvent', 'http://www.w3.org/2000/01/rdf-schema#label', 'Device Event', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200003b-0000-4000-8000-00000000003b', 'http://demo.ontos.app/glossary#Alert', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200003c-0000-4000-8000-00000000003c', 'http://demo.ontos.app/glossary#Alert', 'http://www.w3.org/2000/01/rdf-schema#label', 'Alert', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),

-- Property-level glossary terms
('0200003d-0000-4000-8000-00000000003d', 'http://demo.ontos.app/glossary#CustomerId', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200003e-0000-4000-8000-00000000003e', 'http://demo.ontos.app/glossary#CustomerId', 'http://www.w3.org/2000/01/rdf-schema#label', 'Customer ID', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200003f-0000-4000-8000-00000000003f', 'http://demo.ontos.app/glossary#UniqueIdentifier', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000040-0000-4000-8000-000000000040', 'http://demo.ontos.app/glossary#UniqueIdentifier', 'http://www.w3.org/2000/01/rdf-schema#label', 'Unique Identifier', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000041-0000-4000-8000-000000000041', 'http://demo.ontos.app/glossary#EmailAddress', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000042-0000-4000-8000-000000000042', 'http://demo.ontos.app/glossary#EmailAddress', 'http://www.w3.org/2000/01/rdf-schema#label', 'Email Address', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000043-0000-4000-8000-000000000043', 'http://demo.ontos.app/glossary#PII', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000044-0000-4000-8000-000000000044', 'http://demo.ontos.app/glossary#PII', 'http://www.w3.org/2000/01/rdf-schema#label', 'PII', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000045-0000-4000-8000-000000000045', 'http://demo.ontos.app/glossary#FirstName', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000046-0000-4000-8000-000000000046', 'http://demo.ontos.app/glossary#FirstName', 'http://www.w3.org/2000/01/rdf-schema#label', 'First Name', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000047-0000-4000-8000-000000000047', 'http://demo.ontos.app/glossary#LastName', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000048-0000-4000-8000-000000000048', 'http://demo.ontos.app/glossary#LastName', 'http://www.w3.org/2000/01/rdf-schema#label', 'Last Name', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000049-0000-4000-8000-000000000049', 'http://demo.ontos.app/glossary#DateOfBirth', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200004a-0000-4000-8000-00000000004a', 'http://demo.ontos.app/glossary#DateOfBirth', 'http://www.w3.org/2000/01/rdf-schema#label', 'Date of Birth', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200004b-0000-4000-8000-00000000004b', 'http://demo.ontos.app/glossary#PhoneNumber', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200004c-0000-4000-8000-00000000004c', 'http://demo.ontos.app/glossary#PhoneNumber', 'http://www.w3.org/2000/01/rdf-schema#label', 'Phone Number', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200004d-0000-4000-8000-00000000004d', 'http://demo.ontos.app/glossary#CountryCode', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200004e-0000-4000-8000-00000000004e', 'http://demo.ontos.app/glossary#CountryCode', 'http://www.w3.org/2000/01/rdf-schema#label', 'Country Code', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('0200004f-0000-4000-8000-00000000004f', 'http://demo.ontos.app/glossary#AccountStatus', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000050-0000-4000-8000-000000000050', 'http://demo.ontos.app/glossary#AccountStatus', 'http://www.w3.org/2000/01/rdf-schema#label', 'Account Status', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000051-0000-4000-8000-000000000051', 'http://demo.ontos.app/glossary#DeviceId', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000052-0000-4000-8000-000000000052', 'http://demo.ontos.app/glossary#DeviceId', 'http://www.w3.org/2000/01/rdf-schema#label', 'Device ID', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000053-0000-4000-8000-000000000053', 'http://demo.ontos.app/glossary#DeviceType', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000054-0000-4000-8000-000000000054', 'http://demo.ontos.app/glossary#DeviceType', 'http://www.w3.org/2000/01/rdf-schema#label', 'Device Type', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000055-0000-4000-8000-000000000055', 'http://demo.ontos.app/glossary#DeviceStatus', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://www.w3.org/2004/02/skos/core#Concept', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
('02000056-0000-4000-8000-000000000056', 'http://demo.ontos.app/glossary#DeviceStatus', 'http://www.w3.org/2000/01/rdf-schema#label', 'Device Status', false, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),

-- Hierarchy Relationships (skos:broader) - Business Concepts under their Domains
-- Sale -> SalesDomain
('02000101-0000-4000-8000-000000000101', 'http://demo.ontos.app/concepts#Sale', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/concepts#SalesDomain', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- Transaction -> FinancialDomain
('02000102-0000-4000-8000-000000000102', 'http://demo.ontos.app/concepts#Transaction', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/concepts#FinancialDomain', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- Customer -> CustomerDomain
('02000103-0000-4000-8000-000000000103', 'http://demo.ontos.app/concepts#Customer', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/concepts#CustomerDomain', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- Inventory -> ProductDomain
('02000104-0000-4000-8000-000000000104', 'http://demo.ontos.app/concepts#Inventory', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/concepts#ProductDomain', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- Product -> ProductDomain
('02000105-0000-4000-8000-000000000105', 'http://demo.ontos.app/concepts#Product', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/concepts#ProductDomain', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),

-- Glossary Terms under their parent concepts/domains
-- Customer glossary term -> Customer concept
('02000111-0000-4000-8000-000000000111', 'http://demo.ontos.app/glossary#Customer', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/concepts#Customer', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- PersonalData -> CustomerDomain
('02000112-0000-4000-8000-000000000112', 'http://demo.ontos.app/glossary#PersonalData', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/concepts#CustomerDomain', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- Product glossary term -> Product concept
('02000113-0000-4000-8000-000000000113', 'http://demo.ontos.app/glossary#Product', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/concepts#Product', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- Inventory glossary term -> Inventory concept
('02000114-0000-4000-8000-000000000114', 'http://demo.ontos.app/glossary#Inventory', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/concepts#Inventory', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- Device -> ProductDomain
('02000115-0000-4000-8000-000000000115', 'http://demo.ontos.app/glossary#Device', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/concepts#ProductDomain', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- Telemetry -> Device
('02000116-0000-4000-8000-000000000116', 'http://demo.ontos.app/glossary#Telemetry', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/glossary#Device', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- Transaction glossary term -> Transaction concept
('02000117-0000-4000-8000-000000000117', 'http://demo.ontos.app/glossary#Transaction', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/concepts#Transaction', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- FinancialRecord -> FinancialDomain
('02000118-0000-4000-8000-000000000118', 'http://demo.ontos.app/glossary#FinancialRecord', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/concepts#FinancialDomain', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- CustomerProfile -> Customer glossary
('02000119-0000-4000-8000-000000000119', 'http://demo.ontos.app/glossary#CustomerProfile', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/glossary#Customer', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- MasterData -> CustomerDomain
('0200011a-0000-4000-8000-00000000011a', 'http://demo.ontos.app/glossary#MasterData', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/concepts#CustomerDomain', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- CustomerPreference -> CustomerProfile
('0200011b-0000-4000-8000-00000000011b', 'http://demo.ontos.app/glossary#CustomerPreference', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/glossary#CustomerProfile', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- Address -> CustomerProfile
('0200011c-0000-4000-8000-00000000011c', 'http://demo.ontos.app/glossary#Address', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/glossary#CustomerProfile', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- ContactInformation -> CustomerProfile
('0200011d-0000-4000-8000-00000000011d', 'http://demo.ontos.app/glossary#ContactInformation', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/glossary#CustomerProfile', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- IoTDevice -> Device
('0200011e-0000-4000-8000-00000000011e', 'http://demo.ontos.app/glossary#IoTDevice', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/glossary#Device', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- AssetRegistry -> Device
('0200011f-0000-4000-8000-00000000011f', 'http://demo.ontos.app/glossary#AssetRegistry', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/glossary#Device', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- SensorReading -> Telemetry
('02000120-0000-4000-8000-000000000120', 'http://demo.ontos.app/glossary#SensorReading', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/glossary#Telemetry', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- DeviceEvent -> Telemetry
('02000121-0000-4000-8000-000000000121', 'http://demo.ontos.app/glossary#DeviceEvent', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/glossary#Telemetry', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- Alert -> DeviceEvent
('02000122-0000-4000-8000-000000000122', 'http://demo.ontos.app/glossary#Alert', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/glossary#DeviceEvent', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- CustomerId -> Customer glossary
('02000123-0000-4000-8000-000000000123', 'http://demo.ontos.app/glossary#CustomerId', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/glossary#Customer', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- UniqueIdentifier -> MasterData
('02000124-0000-4000-8000-000000000124', 'http://demo.ontos.app/glossary#UniqueIdentifier', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/glossary#MasterData', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- EmailAddress -> ContactInformation
('02000125-0000-4000-8000-000000000125', 'http://demo.ontos.app/glossary#EmailAddress', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/glossary#ContactInformation', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- PII -> PersonalData
('02000126-0000-4000-8000-000000000126', 'http://demo.ontos.app/glossary#PII', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/glossary#PersonalData', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- FirstName -> PII
('02000127-0000-4000-8000-000000000127', 'http://demo.ontos.app/glossary#FirstName', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/glossary#PII', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- LastName -> PII
('02000128-0000-4000-8000-000000000128', 'http://demo.ontos.app/glossary#LastName', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/glossary#PII', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- DateOfBirth -> PII
('02000129-0000-4000-8000-000000000129', 'http://demo.ontos.app/glossary#DateOfBirth', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/glossary#PII', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- PhoneNumber -> ContactInformation
('0200012a-0000-4000-8000-00000000012a', 'http://demo.ontos.app/glossary#PhoneNumber', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/glossary#ContactInformation', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- CountryCode -> Address
('0200012b-0000-4000-8000-00000000012b', 'http://demo.ontos.app/glossary#CountryCode', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/glossary#Address', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- AccountStatus -> Customer glossary
('0200012c-0000-4000-8000-00000000012c', 'http://demo.ontos.app/glossary#AccountStatus', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/glossary#Customer', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- DeviceId -> Device
('0200012d-0000-4000-8000-00000000012d', 'http://demo.ontos.app/glossary#DeviceId', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/glossary#Device', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- DeviceType -> Device
('0200012e-0000-4000-8000-00000000012e', 'http://demo.ontos.app/glossary#DeviceType', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/glossary#Device', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW()),
-- DeviceStatus -> Device
('0200012f-0000-4000-8000-00000000012f', 'http://demo.ontos.app/glossary#DeviceStatus', 'http://www.w3.org/2004/02/skos/core#broader', 'http://demo.ontos.app/glossary#Device', true, 'urn:demo', 'demo', 'demo_data_retail.sql', 'system@demo', NOW())

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 10b. KNOWLEDGE COLLECTIONS (Collection Metadata in urn:meta:sources)
-- ============================================================================
-- Register the demo RDF context as a KnowledgeCollection with hierarchy.
-- Uses ontos: namespace for collection properties.
-- Type codes: 030 = knowledge_collection_meta

INSERT INTO rdf_triples (id, subject_uri, predicate_uri, object_value, object_is_uri, context_name, source_type, source_identifier, created_by, created_at) VALUES
-- Enterprise Glossary Collection (parent collection)
('03000001-0000-4000-8000-000000000001', 'urn:glossary:enterprise', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://ontos.app/ontology#KnowledgeCollection', true, 'urn:meta:sources', 'collection', 'urn:glossary:enterprise', 'system@demo', NOW()),
('03000002-0000-4000-8000-000000000002', 'urn:glossary:enterprise', 'http://www.w3.org/2000/01/rdf-schema#label', 'Enterprise Glossary', false, 'urn:meta:sources', 'collection', 'urn:glossary:enterprise', 'system@demo', NOW()),
('03000003-0000-4000-8000-000000000003', 'urn:glossary:enterprise', 'http://www.w3.org/2000/01/rdf-schema#comment', 'Company-wide business terms and definitions used across all domains', false, 'urn:meta:sources', 'collection', 'urn:glossary:enterprise', 'system@demo', NOW()),
('03000004-0000-4000-8000-000000000004', 'urn:glossary:enterprise', 'http://ontos.app/ontology#collectionType', 'glossary', false, 'urn:meta:sources', 'collection', 'urn:glossary:enterprise', 'system@demo', NOW()),
('03000005-0000-4000-8000-000000000005', 'urn:glossary:enterprise', 'http://ontos.app/ontology#scopeLevel', 'enterprise', false, 'urn:meta:sources', 'collection', 'urn:glossary:enterprise', 'system@demo', NOW()),
('03000006-0000-4000-8000-000000000006', 'urn:glossary:enterprise', 'http://ontos.app/ontology#sourceType', 'custom', false, 'urn:meta:sources', 'collection', 'urn:glossary:enterprise', 'system@demo', NOW()),
('03000007-0000-4000-8000-000000000007', 'urn:glossary:enterprise', 'http://ontos.app/ontology#isEditable', 'true', false, 'urn:meta:sources', 'collection', 'urn:glossary:enterprise', 'system@demo', NOW()),
('03000008-0000-4000-8000-000000000008', 'urn:glossary:enterprise', 'http://ontos.app/ontology#status', 'active', false, 'urn:meta:sources', 'collection', 'urn:glossary:enterprise', 'system@demo', NOW()),

-- Demo Collection (child of Enterprise Glossary - contains the demo concepts)
('03000011-0000-4000-8000-000000000011', 'urn:demo', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://ontos.app/ontology#KnowledgeCollection', true, 'urn:meta:sources', 'collection', 'urn:demo', 'system@demo', NOW()),
('03000012-0000-4000-8000-000000000012', 'urn:demo', 'http://www.w3.org/2000/01/rdf-schema#label', 'Demo Business Concepts', false, 'urn:meta:sources', 'collection', 'urn:demo', 'system@demo', NOW()),
('03000013-0000-4000-8000-000000000013', 'urn:demo', 'http://www.w3.org/2000/01/rdf-schema#comment', 'Demo business concepts and glossary terms for retail operations', false, 'urn:meta:sources', 'collection', 'urn:demo', 'system@demo', NOW()),
('03000014-0000-4000-8000-000000000014', 'urn:demo', 'http://ontos.app/ontology#collectionType', 'glossary', false, 'urn:meta:sources', 'collection', 'urn:demo', 'system@demo', NOW()),
('03000015-0000-4000-8000-000000000015', 'urn:demo', 'http://ontos.app/ontology#scopeLevel', 'domain', false, 'urn:meta:sources', 'collection', 'urn:demo', 'system@demo', NOW()),
('03000016-0000-4000-8000-000000000016', 'urn:demo', 'http://ontos.app/ontology#parentCollection', 'urn:glossary:enterprise', true, 'urn:meta:sources', 'collection', 'urn:demo', 'system@demo', NOW()),
('03000017-0000-4000-8000-000000000017', 'urn:demo', 'http://ontos.app/ontology#sourceType', 'custom', false, 'urn:meta:sources', 'collection', 'urn:demo', 'system@demo', NOW()),
('03000018-0000-4000-8000-000000000018', 'urn:demo', 'http://ontos.app/ontology#isEditable', 'true', false, 'urn:meta:sources', 'collection', 'urn:demo', 'system@demo', NOW()),
('03000019-0000-4000-8000-000000000019', 'urn:demo', 'http://ontos.app/ontology#status', 'active', false, 'urn:meta:sources', 'collection', 'urn:demo', 'system@demo', NOW()),

-- Customer Domain Glossary (child of Demo - specific to customer domain)
('03000021-0000-4000-8000-000000000021', 'urn:glossary:customer-domain', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://ontos.app/ontology#KnowledgeCollection', true, 'urn:meta:sources', 'collection', 'urn:glossary:customer-domain', 'system@demo', NOW()),
('03000022-0000-4000-8000-000000000022', 'urn:glossary:customer-domain', 'http://www.w3.org/2000/01/rdf-schema#label', 'Customer Domain Glossary', false, 'urn:meta:sources', 'collection', 'urn:glossary:customer-domain', 'system@demo', NOW()),
('03000023-0000-4000-8000-000000000023', 'urn:glossary:customer-domain', 'http://www.w3.org/2000/01/rdf-schema#comment', 'Business terms specific to customer data and CRM operations', false, 'urn:meta:sources', 'collection', 'urn:glossary:customer-domain', 'system@demo', NOW()),
('03000024-0000-4000-8000-000000000024', 'urn:glossary:customer-domain', 'http://ontos.app/ontology#collectionType', 'glossary', false, 'urn:meta:sources', 'collection', 'urn:glossary:customer-domain', 'system@demo', NOW()),
('03000025-0000-4000-8000-000000000025', 'urn:glossary:customer-domain', 'http://ontos.app/ontology#scopeLevel', 'domain', false, 'urn:meta:sources', 'collection', 'urn:glossary:customer-domain', 'system@demo', NOW()),
('03000026-0000-4000-8000-000000000026', 'urn:glossary:customer-domain', 'http://ontos.app/ontology#parentCollection', 'urn:glossary:enterprise', true, 'urn:meta:sources', 'collection', 'urn:glossary:customer-domain', 'system@demo', NOW()),
('03000027-0000-4000-8000-000000000027', 'urn:glossary:customer-domain', 'http://ontos.app/ontology#sourceType', 'custom', false, 'urn:meta:sources', 'collection', 'urn:glossary:customer-domain', 'system@demo', NOW()),
('03000028-0000-4000-8000-000000000028', 'urn:glossary:customer-domain', 'http://ontos.app/ontology#isEditable', 'true', false, 'urn:meta:sources', 'collection', 'urn:glossary:customer-domain', 'system@demo', NOW()),
('03000029-0000-4000-8000-000000000029', 'urn:glossary:customer-domain', 'http://ontos.app/ontology#status', 'active', false, 'urn:meta:sources', 'collection', 'urn:glossary:customer-domain', 'system@demo', NOW()),

-- IoT Domain Glossary (child of Demo - specific to IoT domain)
('03000031-0000-4000-8000-000000000031', 'urn:glossary:iot-domain', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://ontos.app/ontology#KnowledgeCollection', true, 'urn:meta:sources', 'collection', 'urn:glossary:iot-domain', 'system@demo', NOW()),
('03000032-0000-4000-8000-000000000032', 'urn:glossary:iot-domain', 'http://www.w3.org/2000/01/rdf-schema#label', 'IoT Domain Glossary', false, 'urn:meta:sources', 'collection', 'urn:glossary:iot-domain', 'system@demo', NOW()),
('03000033-0000-4000-8000-000000000033', 'urn:glossary:iot-domain', 'http://www.w3.org/2000/01/rdf-schema#comment', 'Business terms for IoT devices, sensors, and telemetry data', false, 'urn:meta:sources', 'collection', 'urn:glossary:iot-domain', 'system@demo', NOW()),
('03000034-0000-4000-8000-000000000034', 'urn:glossary:iot-domain', 'http://ontos.app/ontology#collectionType', 'glossary', false, 'urn:meta:sources', 'collection', 'urn:glossary:iot-domain', 'system@demo', NOW()),
('03000035-0000-4000-8000-000000000035', 'urn:glossary:iot-domain', 'http://ontos.app/ontology#scopeLevel', 'domain', false, 'urn:meta:sources', 'collection', 'urn:glossary:iot-domain', 'system@demo', NOW()),
('03000036-0000-4000-8000-000000000036', 'urn:glossary:iot-domain', 'http://ontos.app/ontology#parentCollection', 'urn:glossary:enterprise', true, 'urn:meta:sources', 'collection', 'urn:glossary:iot-domain', 'system@demo', NOW()),
('03000037-0000-4000-8000-000000000037', 'urn:glossary:iot-domain', 'http://ontos.app/ontology#sourceType', 'custom', false, 'urn:meta:sources', 'collection', 'urn:glossary:iot-domain', 'system@demo', NOW()),
('03000038-0000-4000-8000-000000000038', 'urn:glossary:iot-domain', 'http://ontos.app/ontology#isEditable', 'true', false, 'urn:meta:sources', 'collection', 'urn:glossary:iot-domain', 'system@demo', NOW()),
('03000039-0000-4000-8000-000000000039', 'urn:glossary:iot-domain', 'http://ontos.app/ontology#status', 'active', false, 'urn:meta:sources', 'collection', 'urn:glossary:iot-domain', 'system@demo', NOW()),

-- Finance Domain Glossary
('03000041-0000-4000-8000-000000000041', 'urn:glossary:finance-domain', 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type', 'http://ontos.app/ontology#KnowledgeCollection', true, 'urn:meta:sources', 'collection', 'urn:glossary:finance-domain', 'system@demo', NOW()),
('03000042-0000-4000-8000-000000000042', 'urn:glossary:finance-domain', 'http://www.w3.org/2000/01/rdf-schema#label', 'Finance Domain Glossary', false, 'urn:meta:sources', 'collection', 'urn:glossary:finance-domain', 'system@demo', NOW()),
('03000043-0000-4000-8000-000000000043', 'urn:glossary:finance-domain', 'http://www.w3.org/2000/01/rdf-schema#comment', 'Financial terms, metrics, and reporting concepts', false, 'urn:meta:sources', 'collection', 'urn:glossary:finance-domain', 'system@demo', NOW()),
('03000044-0000-4000-8000-000000000044', 'urn:glossary:finance-domain', 'http://ontos.app/ontology#collectionType', 'glossary', false, 'urn:meta:sources', 'collection', 'urn:glossary:finance-domain', 'system@demo', NOW()),
('03000045-0000-4000-8000-000000000045', 'urn:glossary:finance-domain', 'http://ontos.app/ontology#scopeLevel', 'domain', false, 'urn:meta:sources', 'collection', 'urn:glossary:finance-domain', 'system@demo', NOW()),
('03000046-0000-4000-8000-000000000046', 'urn:glossary:finance-domain', 'http://ontos.app/ontology#parentCollection', 'urn:glossary:enterprise', true, 'urn:meta:sources', 'collection', 'urn:glossary:finance-domain', 'system@demo', NOW()),
('03000047-0000-4000-8000-000000000047', 'urn:glossary:finance-domain', 'http://ontos.app/ontology#sourceType', 'custom', false, 'urn:meta:sources', 'collection', 'urn:glossary:finance-domain', 'system@demo', NOW()),
('03000048-0000-4000-8000-000000000048', 'urn:glossary:finance-domain', 'http://ontos.app/ontology#isEditable', 'true', false, 'urn:meta:sources', 'collection', 'urn:glossary:finance-domain', 'system@demo', NOW()),
('03000049-0000-4000-8000-000000000049', 'urn:glossary:finance-domain', 'http://ontos.app/ontology#status', 'active', false, 'urn:meta:sources', 'collection', 'urn:glossary:finance-domain', 'system@demo', NOW())

-- The application bootstraps a baseline of urn:meta:sources collection metadata
-- at startup with random UUIDs, so this idempotent demo block must defer to the
-- logical (subject_uri, predicate_uri, object_value, ..., context_name) unique
-- constraint instead of just the (id) primary key.
ON CONFLICT DO NOTHING;


-- ============================================================================
-- 11. SEMANTIC LINKS (type=015)
-- ============================================================================

INSERT INTO entity_semantic_links (id, entity_id, entity_type, iri, label, created_by, created_at) VALUES
-- Data Domains (link to demo.ontos.app concepts defined in rdf_triples above)
('01500001-0000-4000-8000-000000000001', '00000007-0000-4000-8000-000000000007', 'data_domain', 'http://demo.ontos.app/concepts#CustomerDomain', 'Customer Domain', 'system@demo', NOW()),
('01500002-0000-4000-8000-000000000002', '00000002-0000-4000-8000-000000000002', 'data_domain', 'http://demo.ontos.app/concepts#FinancialDomain', 'Financial Domain', 'system@demo', NOW()),
('01500003-0000-4000-8000-000000000003', '00000003-0000-4000-8000-000000000003', 'data_domain', 'http://demo.ontos.app/concepts#SalesDomain', 'Sales Domain', 'system@demo', NOW()),
('01500004-0000-4000-8000-000000000004', '00000004-0000-4000-8000-000000000004', 'data_domain', 'http://demo.ontos.app/concepts#MarketingDomain', 'Marketing Domain', 'system@demo', NOW()),
('01500005-0000-4000-8000-000000000005', '00000005-0000-4000-8000-000000000005', 'data_domain', 'http://demo.ontos.app/concepts#RetailDomain', 'Retail Domain', 'system@demo', NOW()),
('01500006-0000-4000-8000-000000000006', '00000008-0000-4000-8000-000000000008', 'data_domain', 'http://demo.ontos.app/concepts#ProductDomain', 'Product Domain', 'system@demo', NOW()),
('01500007-0000-4000-8000-000000000007', '00000009-0000-4000-8000-000000000009', 'data_domain', 'http://demo.ontos.app/concepts#EmployeeDomain', 'Employee Domain', 'system@demo', NOW()),

-- Data Products (link to demo.ontos.app concepts)
('01500008-0000-4000-8000-000000000008', '00700001-0000-4000-8000-000000000001', 'data_product', 'http://demo.ontos.app/concepts#Sale', 'Sale', 'system@demo', NOW()),
('01500009-0000-4000-8000-000000000009', '00700002-0000-4000-8000-000000000002', 'data_product', 'http://demo.ontos.app/concepts#Transaction', 'Transaction', 'system@demo', NOW()),
('0150000a-0000-4000-8000-000000000010', '00700006-0000-4000-8000-000000000006', 'data_product', 'http://demo.ontos.app/concepts#Customer', 'Customer', 'system@demo', NOW()),
('0150000b-0000-4000-8000-000000000011', '00700007-0000-4000-8000-000000000007', 'data_product', 'http://demo.ontos.app/concepts#Sale', 'Sale', 'system@demo', NOW()),
('0150000c-0000-4000-8000-000000000012', '00700004-0000-4000-8000-000000000004', 'data_product', 'http://demo.ontos.app/concepts#Inventory', 'Inventory', 'system@demo', NOW()),
('0150000d-0000-4000-8000-000000000013', '00700005-0000-4000-8000-000000000005', 'data_product', 'http://demo.ontos.app/concepts#Product', 'Product', 'system@demo', NOW()),

-- Data Contracts (link to demo.ontos.app glossary terms)
('0150000e-0000-4000-8000-000000000014', '00400001-0000-4000-8000-000000000001', 'data_contract', 'http://demo.ontos.app/glossary#Customer', 'Customer', 'system@demo', NOW()),
('0150000f-0000-4000-8000-000000000015', '00400001-0000-4000-8000-000000000001', 'data_contract', 'http://demo.ontos.app/glossary#PersonalData', 'Personal Data', 'system@demo', NOW()),
('01500010-0000-4000-8000-000000000016', '00400002-0000-4000-8000-000000000002', 'data_contract', 'http://demo.ontos.app/glossary#Product', 'Product', 'system@demo', NOW()),
('01500011-0000-4000-8000-000000000017', '00400002-0000-4000-8000-000000000002', 'data_contract', 'http://demo.ontos.app/glossary#Inventory', 'Inventory', 'system@demo', NOW()),
('01500012-0000-4000-8000-000000000018', '00400004-0000-4000-8000-000000000004', 'data_contract', 'http://demo.ontos.app/glossary#Device', 'Device', 'system@demo', NOW()),
('01500013-0000-4000-8000-000000000019', '00400004-0000-4000-8000-000000000004', 'data_contract', 'http://demo.ontos.app/glossary#Telemetry', 'Telemetry', 'system@demo', NOW()),
('01500014-0000-4000-8000-000000000020', '00400006-0000-4000-8000-000000000006', 'data_contract', 'http://demo.ontos.app/glossary#Transaction', 'Transaction', 'system@demo', NOW()),
('01500015-0000-4000-8000-000000000021', '00400006-0000-4000-8000-000000000006', 'data_contract', 'http://demo.ontos.app/glossary#FinancialRecord', 'Financial Record', 'system@demo', NOW()),

-- Schema Objects - use entity_id = contractId#schemaName, entity_type = data_contract_schema
-- Customer Data Contract (00400001...) schemas: customers, customer_preferences, customer_addresses
('01500016-0000-4000-8000-000000000022', '00400001-0000-4000-8000-000000000001#customers', 'data_contract_schema', 'http://demo.ontos.app/glossary#CustomerProfile', 'Customer Profile', 'system@demo', NOW()),
('01500017-0000-4000-8000-000000000023', '00400001-0000-4000-8000-000000000001#customers', 'data_contract_schema', 'http://demo.ontos.app/glossary#MasterData', 'Master Data', 'system@demo', NOW()),
('01500018-0000-4000-8000-000000000024', '00400001-0000-4000-8000-000000000001#customer_preferences', 'data_contract_schema', 'http://demo.ontos.app/glossary#CustomerPreference', 'Customer Preference', 'system@demo', NOW()),
('01500019-0000-4000-8000-000000000025', '00400001-0000-4000-8000-000000000001#customer_addresses', 'data_contract_schema', 'http://demo.ontos.app/glossary#Address', 'Address', 'system@demo', NOW()),
('0150001a-0000-4000-8000-000000000026', '00400001-0000-4000-8000-000000000001#customer_addresses', 'data_contract_schema', 'http://demo.ontos.app/glossary#ContactInformation', 'Contact Information', 'system@demo', NOW()),
-- IoT Device Registry Contract (00400004...) schemas: devices, sensor_readings, device_events
('0150001b-0000-4000-8000-000000000027', '00400004-0000-4000-8000-000000000004#devices', 'data_contract_schema', 'http://demo.ontos.app/glossary#IoTDevice', 'IoT Device', 'system@demo', NOW()),
('0150001c-0000-4000-8000-000000000028', '00400004-0000-4000-8000-000000000004#devices', 'data_contract_schema', 'http://demo.ontos.app/glossary#AssetRegistry', 'Asset Registry', 'system@demo', NOW()),
('0150001d-0000-4000-8000-000000000029', '00400004-0000-4000-8000-000000000004#sensor_readings', 'data_contract_schema', 'http://demo.ontos.app/glossary#SensorReading', 'Sensor Reading', 'system@demo', NOW()),
('0150001e-0000-4000-8000-000000000030', '00400004-0000-4000-8000-000000000004#device_events', 'data_contract_schema', 'http://demo.ontos.app/glossary#DeviceEvent', 'Device Event', 'system@demo', NOW()),
('0150001f-0000-4000-8000-000000000031', '00400004-0000-4000-8000-000000000004#device_events', 'data_contract_schema', 'http://demo.ontos.app/glossary#Alert', 'Alert', 'system@demo', NOW()),

-- Schema Properties - use entity_id = contractId#schemaName#propertyName, entity_type = data_contract_property
-- Customer Data Contract > customers schema properties
('01500020-0000-4000-8000-000000000032', '00400001-0000-4000-8000-000000000001#customers#customer_id', 'data_contract_property', 'http://demo.ontos.app/glossary#CustomerId', 'customerId', 'system@demo', NOW()),
('01500021-0000-4000-8000-000000000033', '00400001-0000-4000-8000-000000000001#customers#customer_id', 'data_contract_property', 'http://demo.ontos.app/glossary#UniqueIdentifier', 'Unique Identifier', 'system@demo', NOW()),
('01500022-0000-4000-8000-000000000034', '00400001-0000-4000-8000-000000000001#customers#email', 'data_contract_property', 'http://demo.ontos.app/glossary#EmailAddress', 'emailAddress', 'system@demo', NOW()),
('01500023-0000-4000-8000-000000000035', '00400001-0000-4000-8000-000000000001#customers#email', 'data_contract_property', 'http://demo.ontos.app/glossary#PII', 'PII', 'system@demo', NOW()),
('01500024-0000-4000-8000-000000000036', '00400001-0000-4000-8000-000000000001#customers#first_name', 'data_contract_property', 'http://demo.ontos.app/glossary#FirstName', 'firstName', 'system@demo', NOW()),
('01500025-0000-4000-8000-000000000037', '00400001-0000-4000-8000-000000000001#customers#last_name', 'data_contract_property', 'http://demo.ontos.app/glossary#LastName', 'lastName', 'system@demo', NOW()),
('01500026-0000-4000-8000-000000000038', '00400001-0000-4000-8000-000000000001#customers#date_of_birth', 'data_contract_property', 'http://demo.ontos.app/glossary#DateOfBirth', 'dateOfBirth', 'system@demo', NOW()),
('01500027-0000-4000-8000-000000000039', '00400001-0000-4000-8000-000000000001#customers#phone_number', 'data_contract_property', 'http://demo.ontos.app/glossary#PhoneNumber', 'phoneNumber', 'system@demo', NOW()),
('01500028-0000-4000-8000-000000000040', '00400001-0000-4000-8000-000000000001#customers#country_code', 'data_contract_property', 'http://demo.ontos.app/glossary#CountryCode', 'countryCode', 'system@demo', NOW()),
('01500029-0000-4000-8000-000000000041', '00400001-0000-4000-8000-000000000001#customers#account_status', 'data_contract_property', 'http://demo.ontos.app/glossary#AccountStatus', 'accountStatus', 'system@demo', NOW()),
-- IoT Device Registry Contract > devices schema properties
('0150002a-0000-4000-8000-000000000042', '00400004-0000-4000-8000-000000000004#devices#device_id', 'data_contract_property', 'http://demo.ontos.app/glossary#DeviceId', 'deviceId', 'system@demo', NOW()),
('0150002b-0000-4000-8000-000000000043', '00400004-0000-4000-8000-000000000004#devices#device_type', 'data_contract_property', 'http://demo.ontos.app/glossary#DeviceType', 'deviceType', 'system@demo', NOW()),
('0150002c-0000-4000-8000-000000000044', '00400004-0000-4000-8000-000000000004#devices#status', 'data_contract_property', 'http://demo.ontos.app/glossary#DeviceStatus', 'deviceStatus', 'system@demo', NOW()),

-- Datasets (link to demo.ontos.app concepts) — entity_type='Dataset' (asset-backed)
('0150002d-0000-4000-8000-000000000045', '02100001-0000-4000-8000-000000000001', 'Dataset', 'http://demo.ontos.app/concepts#CustomerDomain', 'Customer Domain', 'system@demo', NOW()),
('0150002e-0000-4000-8000-000000000046', '02100001-0000-4000-8000-000000000001', 'Dataset', 'http://demo.ontos.app/glossary#CustomerProfile', 'Customer Profile', 'system@demo', NOW()),
('0150002f-0000-4000-8000-000000000047', '02100004-0000-4000-8000-000000000004', 'Dataset', 'http://demo.ontos.app/glossary#IoTDevice', 'IoT Device', 'system@demo', NOW()),
('01500030-0000-4000-8000-000000000048', '02100005-0000-4000-8000-000000000005', 'Dataset', 'http://demo.ontos.app/glossary#Telemetry', 'Telemetry', 'system@demo', NOW()),
('01500031-0000-4000-8000-000000000049', '02100007-0000-4000-8000-000000000007', 'Dataset', 'http://demo.ontos.app/concepts#SalesDomain', 'Sales Domain', 'system@demo', NOW()),
('01500032-0000-4000-8000-000000000050', '02100007-0000-4000-8000-000000000007', 'Dataset', 'http://demo.ontos.app/concepts#RetailDomain', 'Retail Domain', 'system@demo', NOW())

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 11. METADATA (Notes, Links, Documents)
-- ============================================================================

-- Rich Text Notes (type=016)
INSERT INTO rich_text_metadata (id, entity_id, entity_type, title, short_description, content_markdown, is_shared, level, inheritable, created_by, created_at, updated_at) VALUES
('01600001-0000-4000-8000-000000000001', '00000004-0000-4000-8000-000000000004', 'data_domain', 'About the Marketing Domain', 'Scope, key concepts, and stakeholders for Marketing.', E'# Marketing Domain\n\nThe Marketing domain focuses on customer engagement, personalization, and campaign\neffectiveness. Typical assets include customer profiles, segmentation models,\npropensity and uplift scores, and activation datasets for outbound channels.\n\nCore concepts often used across data products:\n- Customer identity and householding\n- Consent and channel preferences\n- Campaign taxonomy and lifecycle\n- Response and attribution measures\n\nGovernance highlights include consent management and PII handling standards.', false, 50, true, 'system@demo', NOW(), NOW()),
('01600002-0000-4000-8000-000000000002', '00700006-0000-4000-8000-000000000006', 'data_product', 'Overview', 'What this product offers and who should use it.', E'# Customer Marketing Recommendations v1\n\nThis product provides targeted customer recommendations to support lifecycle and\npromotional campaigns. It merges prepared sales signals, customer profile\nattributes, and model outputs to produce actionable target lists.\n\nService levels and ownership:\n- Data Owner: Marketing Team\n- SLOs: Daily build by 06:00 UTC; refresh-on-demand supported\n- Data Quality: Monitored via rules on coverage, deduplication, and eligibility', false, 50, true, 'system@demo', NOW(), NOW()),
('01600003-0000-4000-8000-000000000003', '00700006-0000-4000-8000-000000000006', 'data_product', 'Architecture & Flow', 'Inputs, transformations, and outputs at a glance.', E'## Architecture and Flow\n\nInputs include prepared sales transactions and CRM profile data. Core steps:\n1. Feature assembly and feature freshness checks\n2. Inference using latest recommendation model\n3. Eligibility filtering (consent, channel, recency)\n4. Packaging outputs for activation channels', false, 50, true, 'system@demo', NOW(), NOW()),
-- Dataset metadata (entity_type='Dataset' — asset-backed)
('01600004-0000-4000-8000-000000000004', '02100001-0000-4000-8000-000000000001', 'Dataset', 'Customer Profile Dataset', 'Production-ready customer profile data.', E'# Customer Profile Dataset\n\nThis dataset contains production customer profile data consolidated from multiple source systems.\n\n## Key Features\n- Unified customer identifiers across channels\n- Enriched with demographic attributes\n- Daily refresh cycle\n- PII masking applied\n\n## Usage Notes\nConsumers should use the `customer_id` column as the primary key for joins.', false, 50, true, 'system@demo', NOW(), NOW()),
('01600005-0000-4000-8000-000000000005', '02100005-0000-4000-8000-000000000005', 'Dataset', 'IoT Telemetry Overview', 'Real-time telemetry from IoT devices.', E'# IoT Device Telemetry\n\nThis dataset captures streaming telemetry from connected IoT devices.\n\n## Data Characteristics\n- Near real-time ingestion (latency < 5s)\n- Partitioned by device_id and event_date\n- Retention policy: 90 days hot, 2 years cold storage\n\n## Schema Notes\nThe `payload` column contains device-specific JSON data.', false, 50, true, 'system@demo', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;

-- Data Product rich text notes
INSERT INTO rich_text_metadata (id, entity_id, entity_type, title, short_description, content_markdown, is_shared, level, inheritable, created_by, created_at, updated_at) VALUES
('01600006-0000-4000-8000-000000000006', '00700001-0000-4000-8000-000000000001', 'data_product', 'Overview', 'Real-time POS event streaming for retail analytics.', E'# POS Transaction Stream v1\n\nReal-time point-of-sale transaction feed from all retail locations. Provides sub-second\nevent streaming of every transaction for inventory, analytics, and fraud detection.\n\n## Key Capabilities\n- Sub-second latency from POS terminal to Kafka topic\n- Guaranteed at-least-once delivery with idempotency keys\n- Schema evolution support via Avro with registry\n\n## Service Levels\n- Data Owner: Store Operations Team\n- SLO: 99.9% uptime, p99 latency < 500ms\n- Recovery: Replay from source within 4 hours', false, 50, true, 'system@demo', NOW(), NOW()),
('01600007-0000-4000-8000-000000000007', '00700002-0000-4000-8000-000000000002', 'data_product', 'Overview', 'Cleaned and enriched sales data for analytics.', E'# Prepared Sales Transactions v1\n\nCleaned and enriched sales transaction data combining POS events with product master,\nstore hierarchy, and promotion calendars. Foundation for all downstream analytics.\n\n## Transformations Applied\n- Deduplication and late-arrival handling\n- Product hierarchy enrichment (SKU to Category to Department)\n- Promotion matching and discount attribution\n- Currency normalization to USD\n\n## Refresh Schedule\nDaily batch by 04:00 UTC; intraday micro-batch every 15 minutes.', false, 50, true, 'system@demo', NOW(), NOW()),
('01600008-0000-4000-8000-000000000008', '00700003-0000-4000-8000-000000000003', 'data_product', 'Overview', 'ML-generated demand forecasts for replenishment.', E'# Demand Forecast Model Output v1\n\nML-generated demand forecasts at SKU x Store x Day granularity using a gradient-boosted\ntree ensemble trained on 3 years of sales history with seasonal decomposition.\n\n## Model Details\n- Algorithm: LightGBM with custom loss function\n- Features: Sales history, promotions, weather, events, holidays\n- Horizon: 14-day rolling forecast, updated daily\n- Accuracy: MAPE ~12%% (grocery), ~18%% (general merchandise)\n\n## Consuming This Product\nUse the `forecast_date` and `confidence_interval` columns to assess prediction\nreliability before automated ordering.', false, 50, true, 'system@demo', NOW(), NOW()),
('01600009-0000-4000-8000-000000000009', '00700004-0000-4000-8000-000000000004', 'data_product', 'Overview', 'Replenishment and rebalancing recommendations.', E'# Inventory Optimization Recommendations v1\n\nActionable inventory replenishment and rebalancing recommendations generated by\ncombining demand forecasts with current stock levels, lead times, and safety stock policies.\n\n## Outputs\n- Daily replenishment orders by DC-to-Store lane\n- Rebalancing suggestions between stores in same region\n- Safety stock adjustment recommendations (quarterly)\n\n## Integration Points\n- ERP: SAP MM module for PO generation\n- WMS: Warehouse task creation via API\n- Planning: Weekly review dashboard for planners', false, 50, true, 'system@demo', NOW(), NOW()),
('0160000a-0000-4000-8000-000000000010', '00700005-0000-4000-8000-000000000005', 'data_product', 'Overview', 'Elasticity-based pricing recommendations.', E'# Price Optimization Model Output v1\n\nElasticity-based pricing recommendations for regular and promotional prices. Uses a\ndemand-price response model calibrated weekly per category-market combination.\n\n## Methodology\n- Base price elasticity estimation using log-log regression\n- Cross-elasticity for substitute SKUs within category\n- Promotional lift curves from historical A/B tests\n- Margin and revenue optimization under business constraints\n\n## Guardrails\nAll recommendations are subject to competitive price floors, MAP policies, and\npromotional calendar constraints before execution.', false, 50, true, 'system@demo', NOW(), NOW()),
('0160000b-0000-4000-8000-000000000011', '00700007-0000-4000-8000-000000000007', 'data_product', 'Overview', 'Pre-aggregated KPIs for executive dashboards.', E'# Retail Performance Dashboard Data v1\n\nPre-aggregated KPI dataset powering the executive retail performance dashboards.\nCombines sales, inventory, labor, and customer metrics into a single star schema.\n\n## KPIs Included\n- Sales: Revenue, units, ATV, UPT, conversion rate\n- Inventory: GMROI, weeks of supply, sell-through, shrink\n- Labor: Sales per labor hour, schedule adherence\n- Customer: NPS, repeat rate, basket composition\n\n## Refresh and Access\nRefreshed daily by 06:00 UTC. Available via SQL endpoint and Databricks dashboard.', false, 50, true, 'system@demo', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;


-- Link Metadata (type=017)
INSERT INTO link_metadata (id, entity_id, entity_type, title, short_description, url, is_shared, level, inheritable, created_by, created_at, updated_at) VALUES
('01700001-0000-4000-8000-000000000001', '00000004-0000-4000-8000-000000000004', 'data_domain', 'Domain Operating Model', 'Roles, responsibilities, workflows.', 'https://wiki.example.com/domains/marketing/operating-model', false, 50, true, 'system@demo', NOW(), NOW()),
('01700002-0000-4000-8000-000000000002', '00700006-0000-4000-8000-000000000006', 'data_product', 'Runbook', 'Operational procedures and on-call.', 'https://runbooks.example.com/marketing/customer-recs-v1', false, 50, true, 'system@demo', NOW(), NOW()),
('01700003-0000-4000-8000-000000000003', '00700006-0000-4000-8000-000000000006', 'data_product', 'Dashboard', 'Quality and volume tracking.', 'https://bi.example.com/dashboards/customer-recs-quality', false, 50, true, 'system@demo', NOW(), NOW()),
('01700004-0000-4000-8000-000000000004', '00700006-0000-4000-8000-000000000006', 'data_product', 'Design Doc', 'Detailed design and decisions.', 'https://docs.example.com/design/customer-recs-v1', false, 50, true, 'system@demo', NOW(), NOW()),
-- Dataset links (entity_type='Dataset' — asset-backed)
('01700005-0000-4000-8000-000000000005', '02100001-0000-4000-8000-000000000001', 'Dataset', 'Data Catalog Entry', 'View in Unity Catalog.', 'https://catalog.example.com/prod/customer/profiles', false, 50, true, 'system@demo', NOW(), NOW()),
('01700006-0000-4000-8000-000000000006', '02100001-0000-4000-8000-000000000001', 'Dataset', 'Data Lineage', 'Explore upstream and downstream dependencies.', 'https://lineage.example.com/datasets/customer-profile-prod', false, 50, true, 'system@demo', NOW(), NOW()),
('01700007-0000-4000-8000-000000000007', '02100005-0000-4000-8000-000000000005', 'Dataset', 'IoT Device Dashboard', 'Real-time device monitoring.', 'https://iot.example.com/dashboards/telemetry', false, 50, true, 'system@demo', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;

-- Data Product link metadata
INSERT INTO link_metadata (id, entity_id, entity_type, title, short_description, url, is_shared, level, inheritable, created_by, created_at, updated_at) VALUES
('01700008-0000-4000-8000-000000000008', '00700001-0000-4000-8000-000000000001', 'data_product', 'Runbook', 'Operational procedures and incident response.', 'https://runbooks.example.com/retail/pos-stream-v1', false, 50, true, 'system@demo', NOW(), NOW()),
('01700009-0000-4000-8000-000000000009', '00700001-0000-4000-8000-000000000001', 'data_product', 'Stream Health Dashboard', 'Kafka lag and throughput monitoring.', 'https://bi.example.com/dashboards/pos-stream-health', false, 50, true, 'system@demo', NOW(), NOW()),
('0170000a-0000-4000-8000-000000000010', '00700002-0000-4000-8000-000000000002', 'data_product', 'Runbook', 'Operational procedures and on-call.', 'https://runbooks.example.com/retail/sales-prep-v1', false, 50, true, 'system@demo', NOW(), NOW()),
('0170000b-0000-4000-8000-000000000011', '00700002-0000-4000-8000-000000000002', 'data_product', 'Data Quality Dashboard', 'Quality metrics and anomaly tracking.', 'https://bi.example.com/dashboards/sales-data-quality', false, 50, true, 'system@demo', NOW(), NOW()),
('0170000c-0000-4000-8000-000000000012', '00700003-0000-4000-8000-000000000003', 'data_product', 'Model Card', 'Model training, features, and performance.', 'https://mlflow.example.com/models/demand-forecast-v1', false, 50, true, 'system@demo', NOW(), NOW()),
('0170000d-0000-4000-8000-000000000013', '00700003-0000-4000-8000-000000000003', 'data_product', 'Forecast Accuracy Dashboard', 'MAPE and bias tracking by category.', 'https://bi.example.com/dashboards/forecast-accuracy', false, 50, true, 'system@demo', NOW(), NOW()),
('0170000e-0000-4000-8000-000000000014', '00700004-0000-4000-8000-000000000004', 'data_product', 'Runbook', 'Replenishment pipeline operations.', 'https://runbooks.example.com/supply-chain/inventory-opt-v1', false, 50, true, 'system@demo', NOW(), NOW()),
('0170000f-0000-4000-8000-000000000015', '00700004-0000-4000-8000-000000000004', 'data_product', 'Optimization Dashboard', 'Fill rate and stockout metrics.', 'https://bi.example.com/dashboards/inventory-optimization', false, 50, true, 'system@demo', NOW(), NOW()),
('01700010-0000-4000-8000-000000000016', '00700005-0000-4000-8000-000000000005', 'data_product', 'Model Card', 'Elasticity model documentation.', 'https://mlflow.example.com/models/price-optimization-v1', false, 50, true, 'system@demo', NOW(), NOW()),
('01700011-0000-4000-8000-000000000017', '00700005-0000-4000-8000-000000000005', 'data_product', 'Pricing Strategy Wiki', 'Business rules and guardrails.', 'https://wiki.example.com/pricing/strategy-and-constraints', false, 50, true, 'system@demo', NOW(), NOW()),
('01700012-0000-4000-8000-000000000018', '00700007-0000-4000-8000-000000000007', 'data_product', 'Executive Dashboard', 'Live retail performance view.', 'https://bi.example.com/dashboards/retail-performance-v1', false, 50, true, 'system@demo', NOW(), NOW()),
('01700013-0000-4000-8000-000000000019', '00700007-0000-4000-8000-000000000007', 'data_product', 'Data Catalog Entry', 'View in Unity Catalog.', 'https://catalog.example.com/prod/analytics/retail-performance', false, 50, true, 'system@demo', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;


-- Document Metadata (type=018)
INSERT INTO document_metadata (id, entity_id, entity_type, title, short_description, original_filename, storage_path, is_shared, level, inheritable, created_by, created_at, updated_at) VALUES
('01800001-0000-4000-8000-000000000001', '00700006-0000-4000-8000-000000000006', 'data_product', 'Overview', 'Product overview visual.', 'customer_recs_overview.svg', 'images/customer_marketing_recos/overview.svg', false, 50, true, 'system@demo', NOW(), NOW()),
('01800002-0000-4000-8000-000000000002', '00700006-0000-4000-8000-000000000006', 'data_product', 'Data Flow', 'High-level data flow.', 'customer_recs_flow.svg', 'images/customer_marketing_recos/flow.svg', false, 50, true, 'system@demo', NOW(), NOW()),
-- Dataset documents (entity_type='Dataset' — asset-backed)
('01800003-0000-4000-8000-000000000003', '02100001-0000-4000-8000-000000000001', 'Dataset', 'ERD Diagram', 'Entity relationship diagram.', 'customer_profile_erd.svg', 'images/datasets/customer_profile_erd.svg', false, 50, true, 'system@demo', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 12. MDM CONFIGURATIONS (type=019)
-- ============================================================================
-- MDM configs link master contracts to source contracts for entity matching
-- Columns: id, master_contract_id, name, description, entity_type, status, matching_rules, survivorship_rules, project_id, created_at, updated_at, created_by, updated_by

INSERT INTO mdm_configs (id, master_contract_id, name, description, entity_type, status, matching_rules, survivorship_rules, project_id, created_by, updated_by, created_at, updated_at) VALUES
-- Customer MDM: Customer Data Contract as master
('01900001-0000-4000-8000-000000000001', '00400001-0000-4000-8000-000000000001', 'Customer Master Data', 'Unified customer master record from CRM and IoT device registrations', 'customer', 'active', 
'[{"name": "email_exact", "type": "deterministic", "fields": ["email"], "weight": 1.0, "threshold": 1.0}, {"name": "name_fuzzy", "type": "probabilistic", "fields": ["first_name", "last_name"], "weight": 0.6, "threshold": 0.85, "algorithm": "jaro_winkler"}, {"name": "phone_match", "type": "deterministic", "fields": ["phone_number"], "weight": 0.8, "threshold": 1.0}]',
'[{"field": "email", "strategy": "most_recent"}, {"field": "phone_number", "strategy": "most_complete"}, {"field": "first_name", "strategy": "source_priority", "priority": ["crm", "iot"]}, {"field": "last_name", "strategy": "source_priority", "priority": ["crm", "iot"]}]',
'00300001-0000-4000-8000-000000000001', 'system@demo', 'system@demo', NOW(), NOW()),

-- Product MDM: Product Catalog Contract as master
('01900002-0000-4000-8000-000000000002', '00400002-0000-4000-8000-000000000002', 'Product Master Data', 'Consolidated product catalog from multiple inventory sources', 'product', 'active',
'[{"name": "sku_exact", "type": "deterministic", "fields": ["sku"], "weight": 1.0, "threshold": 1.0}, {"name": "name_fuzzy", "type": "probabilistic", "fields": ["product_name"], "weight": 0.7, "threshold": 0.90, "algorithm": "levenshtein"}, {"name": "upc_exact", "type": "deterministic", "fields": ["upc"], "weight": 0.9, "threshold": 1.0}]',
'[{"field": "product_name", "strategy": "most_complete"}, {"field": "price", "strategy": "most_recent"}, {"field": "inventory_count", "strategy": "source_wins"}]',
'00300004-0000-4000-8000-000000000004', 'system@demo', 'system@demo', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 12b. MDM SOURCE LINKS (type=01a)
-- ============================================================================
-- Links source contracts to MDM configurations
-- Columns: id, config_id, source_contract_id, key_column, column_mapping, priority, status, last_sync_at, created_at, updated_at

INSERT INTO mdm_source_links (id, config_id, source_contract_id, key_column, column_mapping, priority, status, last_sync_at, created_at, updated_at) VALUES
-- Customer MDM sources
('01a00001-0000-4000-8000-000000000001', '01900001-0000-4000-8000-000000000001', '00400004-0000-4000-8000-000000000004', 'device_id',
'{"device_id": "customer_id", "device_serial": "external_id", "status": "account_status"}',
2, 'active', NOW() - INTERVAL '2 hours', NOW(), NOW()),

-- Product MDM sources
('01a00002-0000-4000-8000-000000000002', '01900002-0000-4000-8000-000000000002', '00400007-0000-4000-8000-000000000007', 'sku',
'{"sku": "product_id", "item_name": "product_name", "quantity": "inventory_count", "warehouse_id": "location_id"}',
1, 'active', NOW() - INTERVAL '4 hours', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 12c. MDM MATCH RUNS (type=01b)
-- ============================================================================
-- Tracks MDM matching job runs
-- Columns: id, config_id, source_link_id, status, databricks_run_id, total_source_records, total_master_records, matches_found, new_records, started_at, completed_at, error_message, triggered_by

INSERT INTO mdm_match_runs (id, config_id, source_link_id, status, databricks_run_id, total_source_records, total_master_records, matches_found, new_records, started_at, completed_at, error_message, triggered_by) VALUES
-- Customer MDM run (completed successfully)
('01b00001-0000-4000-8000-000000000001', '01900001-0000-4000-8000-000000000001', '01a00001-0000-4000-8000-000000000001', 'completed', 'run-demo-cust-001', 1500, 10000, 1423, 77, NOW() - INTERVAL '3 hours', NOW() - INTERVAL '2 hours 45 minutes', NULL, 'system@demo'),

-- Customer MDM run (older, also completed)
('01b00002-0000-4000-8000-000000000002', '01900001-0000-4000-8000-000000000001', '01a00001-0000-4000-8000-000000000001', 'completed', 'run-demo-cust-002', 1200, 9500, 1180, 20, NOW() - INTERVAL '1 day 3 hours', NOW() - INTERVAL '1 day 2 hours 50 minutes', NULL, 'data.engineer@example.com'),

-- Product MDM run (completed)
('01b00003-0000-4000-8000-000000000003', '01900002-0000-4000-8000-000000000002', '01a00002-0000-4000-8000-000000000002', 'completed', 'run-demo-prod-001', 800, 5000, 750, 50, NOW() - INTERVAL '5 hours', NOW() - INTERVAL '4 hours 40 minutes', NULL, 'system@demo'),

-- Product MDM run (failed example)
('01b00004-0000-4000-8000-000000000004', '01900002-0000-4000-8000-000000000002', '01a00002-0000-4000-8000-000000000002', 'failed', 'run-demo-prod-002', 0, 0, 0, 0, NOW() - INTERVAL '6 hours', NOW() - INTERVAL '5 hours 55 minutes', 'Source table not accessible: permission denied on catalog.schema.inventory', 'ops-lead@example.com')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 12d. MDM MATCH CANDIDATES (type=01c)
-- ============================================================================
-- Individual match candidates awaiting review or processed
-- Columns: id, run_id, master_record_id, source_record_id, source_contract_id, confidence_score, match_type, matched_fields, review_request_id, reviewed_asset_id, status, master_record_data, source_record_data, merged_record_data, reviewed_at, reviewed_by, merged_at

INSERT INTO mdm_match_candidates (id, run_id, master_record_id, source_record_id, source_contract_id, confidence_score, match_type, matched_fields, status, master_record_data, source_record_data) VALUES
-- Customer matches from run 01b00001
('01c00001-0000-4000-8000-000000000001', '01b00001-0000-4000-8000-000000000001', 'CUST-M-001', 'DEV-S-001', '00400004-0000-4000-8000-000000000004', 0.98, 'exact', 
'["email", "phone_number"]',
'approved', 
'{"customer_id": "CUST-M-001", "email": "john.smith@example.com", "first_name": "John", "last_name": "Smith", "phone_number": "+1-555-123-4567"}',
'{"device_id": "DEV-S-001", "device_serial": "IOT-2024-001", "status": "active"}'),

('01c00002-0000-4000-8000-000000000002', '01b00001-0000-4000-8000-000000000001', 'CUST-M-002', 'DEV-S-002', '00400004-0000-4000-8000-000000000004', 0.87, 'fuzzy',
'["first_name", "last_name"]',
'pending',
'{"customer_id": "CUST-M-002", "email": "jane.doe@example.com", "first_name": "Jane", "last_name": "Doe", "phone_number": "+1-555-987-6543"}',
'{"device_id": "DEV-S-002", "device_serial": "IOT-2024-002", "status": "active"}'),

('01c00003-0000-4000-8000-000000000003', '01b00001-0000-4000-8000-000000000001', NULL, 'DEV-S-003', '00400004-0000-4000-8000-000000000004', 0.0, 'new',
'[]',
'pending',
NULL,
'{"device_id": "DEV-S-003", "device_serial": "IOT-2024-003", "status": "inactive"}'),

-- Product matches from run 01b00003
('01c00004-0000-4000-8000-000000000004', '01b00003-0000-4000-8000-000000000003', 'PROD-M-001', 'INV-S-001', '00400007-0000-4000-8000-000000000007', 1.0, 'exact',
'["sku"]',
'merged',
'{"product_id": "PROD-M-001", "product_name": "Widget Pro", "sku": "WGT-PRO-001", "price": 29.99}',
'{"sku": "WGT-PRO-001", "item_name": "Widget Professional", "quantity": 150, "warehouse_id": "WH-EAST-01"}'),

('01c00005-0000-4000-8000-000000000005', '01b00003-0000-4000-8000-000000000003', 'PROD-M-002', 'INV-S-002', '00400007-0000-4000-8000-000000000007', 0.91, 'fuzzy',
'["product_name"]',
'rejected',
'{"product_id": "PROD-M-002", "product_name": "Gadget Deluxe", "sku": "GDG-DLX-002", "price": 49.99}',
'{"sku": "GDG-DELUXE-02", "item_name": "Gadget De Luxe", "quantity": 75, "warehouse_id": "WH-WEST-01"}')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 13. AUTHORITATIVE DEFINITIONS (Business Term Assignments)
-- ============================================================================

-- 13a. Contract-level authoritative definitions (type=01d)
-- Links business terms to entire data contracts
INSERT INTO data_contract_authoritative_definitions (id, contract_id, url, type) VALUES
-- Customer Data Contract business terms
('01d00001-0000-4000-8000-000000000001', '00400001-0000-4000-8000-000000000001', 'http://glossary.example.com/terms/Customer', 'businessTerm'),
('01d00002-0000-4000-8000-000000000002', '00400001-0000-4000-8000-000000000001', 'http://glossary.example.com/terms/PersonalData', 'businessTerm'),
('01d00003-0000-4000-8000-000000000003', '00400001-0000-4000-8000-000000000001', 'https://gdpr.eu/article-4/', 'regulation'),

-- Product Catalog Contract business terms
('01d00004-0000-4000-8000-000000000004', '00400002-0000-4000-8000-000000000002', 'http://glossary.example.com/terms/Product', 'businessTerm'),
('01d00005-0000-4000-8000-000000000005', '00400002-0000-4000-8000-000000000002', 'http://glossary.example.com/terms/Inventory', 'businessTerm'),

-- IoT Device Data Contract business terms
('01d00006-0000-4000-8000-000000000006', '00400004-0000-4000-8000-000000000004', 'http://glossary.example.com/terms/Device', 'businessTerm'),
('01d00007-0000-4000-8000-000000000007', '00400004-0000-4000-8000-000000000004', 'http://glossary.example.com/terms/Telemetry', 'businessTerm'),

-- Financial Transactions Contract
('01d00008-0000-4000-8000-000000000008', '00400006-0000-4000-8000-000000000006', 'http://glossary.example.com/terms/Transaction', 'businessTerm'),
('01d00009-0000-4000-8000-000000000009', '00400006-0000-4000-8000-000000000006', 'http://glossary.example.com/terms/FinancialRecord', 'businessTerm')

ON CONFLICT (id) DO NOTHING;


-- 13b. Schema object-level authoritative definitions (type=01e)
-- Links business terms to schema objects (tables/views)
INSERT INTO data_contract_schema_object_authoritative_definitions (id, schema_object_id, url, type) VALUES
-- customers table (00500001)
('01e00001-0000-4000-8000-000000000001', '00500001-0000-4000-8000-000000000001', 'http://glossary.example.com/terms/CustomerProfile', 'businessTerm'),
('01e00002-0000-4000-8000-000000000002', '00500001-0000-4000-8000-000000000001', 'http://glossary.example.com/terms/MasterData', 'businessTerm'),

-- customer_preferences table (00500002)
('01e00003-0000-4000-8000-000000000003', '00500002-0000-4000-8000-000000000002', 'http://glossary.example.com/terms/CustomerPreference', 'businessTerm'),

-- customer_addresses table (00500003)
('01e00004-0000-4000-8000-000000000004', '00500003-0000-4000-8000-000000000003', 'http://glossary.example.com/terms/Address', 'businessTerm'),
('01e00005-0000-4000-8000-000000000005', '00500003-0000-4000-8000-000000000003', 'http://glossary.example.com/terms/ContactInformation', 'businessTerm'),

-- devices table (00500004)
('01e00006-0000-4000-8000-000000000006', '00500004-0000-4000-8000-000000000004', 'http://glossary.example.com/terms/IoTDevice', 'businessTerm'),
('01e00007-0000-4000-8000-000000000007', '00500004-0000-4000-8000-000000000004', 'http://glossary.example.com/terms/AssetRegistry', 'businessTerm'),

-- device_telemetry table (00500005)
('01e00008-0000-4000-8000-000000000008', '00500005-0000-4000-8000-000000000005', 'http://glossary.example.com/terms/SensorReading', 'businessTerm'),

-- device_events table (00500006)
('01e00009-0000-4000-8000-000000000009', '00500006-0000-4000-8000-000000000006', 'http://glossary.example.com/terms/DeviceEvent', 'businessTerm'),
('01e0000a-0000-4000-8000-000000000010', '00500006-0000-4000-8000-000000000006', 'http://glossary.example.com/terms/Alert', 'businessTerm')

ON CONFLICT (id) DO NOTHING;


-- 13c. Schema property-level authoritative definitions (type=01f)
-- Links business terms to individual columns/properties
INSERT INTO data_contract_schema_property_authoritative_definitions (id, property_id, url, type) VALUES
-- customers.customer_id (00600001)
('01f00001-0000-4000-8000-000000000001', '00600001-0000-4000-8000-000000000001', 'http://glossary.example.com/terms/CustomerId', 'businessTerm'),
('01f00002-0000-4000-8000-000000000002', '00600001-0000-4000-8000-000000000001', 'http://glossary.example.com/terms/UniqueIdentifier', 'businessTerm'),

-- customers.email (00600002)
('01f00003-0000-4000-8000-000000000003', '00600002-0000-4000-8000-000000000002', 'http://glossary.example.com/terms/EmailAddress', 'businessTerm'),
('01f00004-0000-4000-8000-000000000004', '00600002-0000-4000-8000-000000000002', 'http://glossary.example.com/terms/PII', 'classification'),

-- customers.first_name (00600003)
('01f00005-0000-4000-8000-000000000005', '00600003-0000-4000-8000-000000000003', 'http://glossary.example.com/terms/FirstName', 'businessTerm'),
('01f00006-0000-4000-8000-000000000006', '00600003-0000-4000-8000-000000000003', 'http://glossary.example.com/terms/PersonalName', 'businessTerm'),

-- customers.last_name (00600004)
('01f00007-0000-4000-8000-000000000007', '00600004-0000-4000-8000-000000000004', 'http://glossary.example.com/terms/LastName', 'businessTerm'),
('01f00008-0000-4000-8000-000000000008', '00600004-0000-4000-8000-000000000004', 'http://glossary.example.com/terms/FamilyName', 'businessTerm'),

-- customers.date_of_birth (00600005)
('01f00009-0000-4000-8000-000000000009', '00600005-0000-4000-8000-000000000005', 'http://glossary.example.com/terms/DateOfBirth', 'businessTerm'),
('01f0000a-0000-4000-8000-000000000010', '00600005-0000-4000-8000-000000000005', 'http://glossary.example.com/terms/SensitivePII', 'classification'),

-- customers.phone_number (00600006)
('01f0000b-0000-4000-8000-000000000011', '00600006-0000-4000-8000-000000000006', 'http://glossary.example.com/terms/PhoneNumber', 'businessTerm'),
('01f0000c-0000-4000-8000-000000000012', '00600006-0000-4000-8000-000000000006', 'http://glossary.example.com/terms/ContactPhone', 'businessTerm'),

-- customers.country_code (00600007)
('01f0000d-0000-4000-8000-000000000013', '00600007-0000-4000-8000-000000000007', 'http://glossary.example.com/terms/CountryCode', 'businessTerm'),
('01f0000e-0000-4000-8000-000000000014', '00600007-0000-4000-8000-000000000007', 'https://www.iso.org/iso-3166-country-codes.html', 'standard'),

-- customers.account_status (00600009)
('01f0000f-0000-4000-8000-000000000015', '00600009-0000-4000-8000-000000000009', 'http://glossary.example.com/terms/AccountStatus', 'businessTerm'),

-- devices.device_id (0060000b)
('01f00010-0000-4000-8000-000000000016', '0060000b-0000-4000-8000-000000000011', 'http://glossary.example.com/terms/DeviceId', 'businessTerm'),
('01f00011-0000-4000-8000-000000000017', '0060000b-0000-4000-8000-000000000011', 'http://glossary.example.com/terms/AssetIdentifier', 'businessTerm'),

-- devices.device_type (0060000d)
('01f00012-0000-4000-8000-000000000018', '0060000d-0000-4000-8000-000000000013', 'http://glossary.example.com/terms/DeviceType', 'businessTerm'),
('01f00013-0000-4000-8000-000000000019', '0060000d-0000-4000-8000-000000000013', 'http://glossary.example.com/terms/IoTClassification', 'businessTerm'),

-- devices.status (0060000e)
('01f00014-0000-4000-8000-000000000020', '0060000e-0000-4000-8000-000000000014', 'http://glossary.example.com/terms/DeviceStatus', 'businessTerm'),
('01f00015-0000-4000-8000-000000000021', '0060000e-0000-4000-8000-000000000014', 'http://glossary.example.com/terms/OperationalState', 'businessTerm')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 14. DATA CONTRACT SERVERS
-- ============================================================================
-- Server definitions for contracts (needed for dataset instances)
-- Servers define where contract data can be physically implemented

INSERT INTO data_contract_servers (id, contract_id, server, type, description, environment) VALUES
-- Customer Data Contract servers
('srv00001-0000-4000-8000-000000000001', '00400001-0000-4000-8000-000000000001', 'uc-dev-workspace', 'databricks', 'Development Unity Catalog workspace', 'dev'),
('srv00002-0000-4000-8000-000000000002', '00400001-0000-4000-8000-000000000001', 'uc-prod-workspace', 'databricks', 'Production Unity Catalog workspace', 'prod'),
('srv00003-0000-4000-8000-000000000003', '00400001-0000-4000-8000-000000000001', 'snowflake-analytics', 'snowflake', 'Snowflake analytics warehouse', 'prod'),

-- IoT Device Data Contract servers
('srv00004-0000-4000-8000-000000000004', '00400004-0000-4000-8000-000000000004', 'uc-iot-dev', 'databricks', 'IoT development environment', 'dev'),
('srv00005-0000-4000-8000-000000000005', '00400004-0000-4000-8000-000000000004', 'uc-iot-prod', 'databricks', 'IoT production environment', 'prod'),

-- Financial Transactions Contract servers
('srv00006-0000-4000-8000-000000000006', '00400006-0000-4000-8000-000000000006', 'finance-dev', 'databricks', 'Finance dev workspace', 'dev'),
('srv00007-0000-4000-8000-000000000007', '00400006-0000-4000-8000-000000000006', 'finance-prod', 'databricks', 'Finance production workspace', 'prod'),
('srv00008-0000-4000-8000-000000000008', '00400006-0000-4000-8000-000000000006', 'bq-finance-reporting', 'bigquery', 'BigQuery finance reporting', 'prod')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 15. DATASETS → ASSETS (type=021, migrated to asset system)
-- ============================================================================
-- Datasets are now stored as Asset rows with asset_type = 'Dataset'.
-- Custom properties are merged into the properties JSON.
-- IDs are preserved from the original dataset IDs for backward compatibility
-- with polymorphic references (semantic_links, metadata, tags).

INSERT INTO assets (id, name, description, asset_type_id, platform, location, properties, status, created_by, created_at, updated_at) VALUES
('02100001-0000-4000-8000-000000000001', 'Customer Master Data',
 'Customer master data including profiles, preferences, and segmentation',
 (SELECT id FROM asset_types WHERE name = 'Dataset' LIMIT 1), NULL, NULL,
 '{"version": "1.0.0", "published": true, "contract_id": "00400001-0000-4000-8000-000000000001", "owner_team_id": "00100001-0000-4000-8000-000000000001", "project_id": "00300001-0000-4000-8000-000000000001", "data_classification": "confidential", "retention_days": "2555", "refresh_schedule": "daily"}', 'active', 'system@demo', NOW(), NOW()),
('02100002-0000-4000-8000-000000000002', 'Customer Engagement Analytics',
 'Customer engagement metrics and preferences aggregation',
 (SELECT id FROM asset_types WHERE name = 'Dataset' LIMIT 1), NULL, NULL,
 '{"version": "2.0.0", "published": false, "contract_id": "00400001-0000-4000-8000-000000000001", "owner_team_id": "00100001-0000-4000-8000-000000000001", "project_id": "00300001-0000-4000-8000-000000000001"}', 'active', 'system@demo', NOW(), NOW()),
('02100003-0000-4000-8000-000000000003', 'Customer Preferences',
 'Aggregated customer preferences across channels',
 (SELECT id FROM asset_types WHERE name = 'Dataset' LIMIT 1), NULL, NULL,
 '{"version": "1.0.0", "published": true, "contract_id": "00400001-0000-4000-8000-000000000001", "owner_team_id": "00100002-0000-4000-8000-000000000002", "project_id": "00300001-0000-4000-8000-000000000001"}', 'active', 'system@demo', NOW(), NOW()),
('02100004-0000-4000-8000-000000000004', 'IoT Device Management',
 'Registry and management of all IoT devices and configurations',
 (SELECT id FROM asset_types WHERE name = 'Dataset' LIMIT 1), NULL, NULL,
 '{"version": "1.1.0", "published": true, "contract_id": "00400004-0000-4000-8000-000000000004", "owner_team_id": "00100003-0000-4000-8000-000000000003", "project_id": "00300003-0000-4000-8000-000000000003"}', 'active', 'system@demo', NOW(), NOW()),
('02100005-0000-4000-8000-000000000005', 'IoT Telemetry',
 'Real-time and historical telemetry data from IoT devices',
 (SELECT id FROM asset_types WHERE name = 'Dataset' LIMIT 1), NULL, NULL,
 '{"version": "1.1.0", "published": true, "contract_id": "00400004-0000-4000-8000-000000000004", "owner_team_id": "00100003-0000-4000-8000-000000000003", "project_id": "00300003-0000-4000-8000-000000000003", "partition_by": "date", "retention_days": "730", "compression": "zstd"}', 'active', 'system@demo', NOW(), NOW()),
('02100006-0000-4000-8000-000000000006', 'Financial Transactions',
 'Daily financial transactions for analytics and reporting',
 (SELECT id FROM asset_types WHERE name = 'Dataset' LIMIT 1), NULL, NULL,
 '{"version": "1.0.0-alpha", "published": false, "contract_id": "00400006-0000-4000-8000-000000000006", "owner_team_id": "00100004-0000-4000-8000-000000000004", "project_id": "00300002-0000-4000-8000-000000000002"}', 'draft', 'system@demo', NOW(), NOW()),
('02100007-0000-4000-8000-000000000007', 'Sales Analytics',
 'Aggregated sales analytics for BI dashboards and reporting',
 (SELECT id FROM asset_types WHERE name = 'Dataset' LIMIT 1), NULL, NULL,
 '{"version": "2.0.0", "published": true, "owner_team_id": "00100002-0000-4000-8000-000000000002", "project_id": "00300005-0000-4000-8000-000000000005", "materialized": "true", "refresh_schedule": "hourly"}', 'active', 'system@demo', NOW(), NOW()),
('02100008-0000-4000-8000-000000000008', 'Inventory Levels',
 'Current inventory levels across warehouses and regions',
 (SELECT id FROM asset_types WHERE name = 'Dataset' LIMIT 1), NULL, NULL,
 '{"version": "1.2.0", "published": false, "contract_id": "00400007-0000-4000-8000-000000000007", "owner_team_id": "00100001-0000-4000-8000-000000000001", "project_id": "00300005-0000-4000-8000-000000000005"}', 'deprecated', 'system@demo', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 15b. DATASET INSTANCES → ASSETS (Table / View)
-- ============================================================================
-- Physical implementations are now stored as Asset rows with the appropriate
-- physical type. Relationships to parent Dataset assets are in entity_relationships.

INSERT INTO assets (id, name, description, asset_type_id, platform, location, properties, status, created_by, created_at, updated_at) VALUES
('02500001-0000-4000-8000-000000000001', 'Customers Master Table',
 'Primary production instance in Unity Catalog',
 (SELECT id FROM asset_types WHERE name = 'Table' LIMIT 1), 'Databricks', 'prod_catalog.crm.customers_master',
 '{"environment": "prod", "tableRole": "main", "physicalPath": "prod_catalog.crm.customers_master", "originalAssetType": "uc_table"}', 'active', 'system@demo', NOW(), NOW()),
('02500002-0000-4000-8000-000000000002', 'Snowflake Customers Replica',
 'Snowflake replica for analytics workloads',
 (SELECT id FROM asset_types WHERE name = 'Table' LIMIT 1), 'Snowflake', 'ANALYTICS_DB.CRM.CUSTOMERS_MASTER',
 '{"environment": "prod", "tableRole": "main", "physicalPath": "ANALYTICS_DB.CRM.CUSTOMERS_MASTER", "originalAssetType": "snowflake_table"}', 'active', 'system@demo', NOW(), NOW()),
('0250000a-0000-4000-8000-000000000010', 'Customer Addresses',
 'Customer address dimension table',
 (SELECT id FROM asset_types WHERE name = 'Table' LIMIT 1), 'Databricks', 'prod_catalog.crm.customer_addresses',
 '{"environment": "prod", "tableRole": "dimension", "physicalPath": "prod_catalog.crm.customer_addresses", "originalAssetType": "uc_table"}', 'active', 'system@demo', NOW(), NOW()),
('0250000b-0000-4000-8000-000000000011', 'Countries Lookup',
 'Country reference/lookup table',
 (SELECT id FROM asset_types WHERE name = 'Table' LIMIT 1), 'Databricks', 'prod_catalog.reference.countries',
 '{"environment": "prod", "tableRole": "lookup", "physicalPath": "prod_catalog.reference.countries", "originalAssetType": "uc_table"}', 'active', 'system@demo', NOW(), NOW()),
('02500003-0000-4000-8000-000000000003', 'Dev Customers Table',
 'Development instance for testing new features',
 (SELECT id FROM asset_types WHERE name = 'Table' LIMIT 1), 'Databricks', 'dev_catalog.crm.customers_master',
 '{"environment": "dev", "tableRole": "main", "physicalPath": "dev_catalog.crm.customers_master", "originalAssetType": "uc_table"}', 'active', 'system@demo', NOW(), NOW()),
('02500004-0000-4000-8000-000000000004', 'Customer Preferences View',
 'Production view aggregating customer preferences',
 (SELECT id FROM asset_types WHERE name = 'View' LIMIT 1), 'Databricks', 'prod_catalog.crm.v_customer_preferences',
 '{"environment": "prod", "tableRole": "main", "physicalPath": "prod_catalog.crm.v_customer_preferences", "originalAssetType": "uc_view"}', 'active', 'system@demo', NOW(), NOW()),
('02500005-0000-4000-8000-000000000005', 'Device Registry',
 'Production IoT device registry',
 (SELECT id FROM asset_types WHERE name = 'Table' LIMIT 1), 'Databricks', 'iot_catalog.devices.device_registry',
 '{"environment": "prod", "tableRole": "main", "physicalPath": "iot_catalog.devices.device_registry", "originalAssetType": "uc_table"}', 'active', 'system@demo', NOW(), NOW()),
('02500006-0000-4000-8000-000000000006', 'Dev Device Registry',
 'Development IoT device registry for testing',
 (SELECT id FROM asset_types WHERE name = 'Table' LIMIT 1), 'Databricks', 'iot_dev.devices.device_registry',
 '{"environment": "dev", "tableRole": "main", "physicalPath": "iot_dev.devices.device_registry", "originalAssetType": "uc_table"}', 'active', 'system@demo', NOW(), NOW()),
('0250000c-0000-4000-8000-000000000012', 'Device Types',
 'Device type dimension table',
 (SELECT id FROM asset_types WHERE name = 'Table' LIMIT 1), 'Databricks', 'iot_catalog.devices.device_types',
 '{"environment": "prod", "tableRole": "dimension", "physicalPath": "iot_catalog.devices.device_types", "originalAssetType": "uc_table"}', 'active', 'system@demo', NOW(), NOW()),
('0250000d-0000-4000-8000-000000000013', 'Raw Device Data',
 'Staging streaming table for incoming device data',
 (SELECT id FROM asset_types WHERE name = 'Table' LIMIT 1), 'Databricks', 'iot_staging.devices.device_raw',
 '{"environment": "prod", "tableRole": "staging", "physicalPath": "iot_staging.devices.device_raw", "originalAssetType": "uc_streaming_table"}', 'active', 'system@demo', NOW(), NOW()),
('02500007-0000-4000-8000-000000000007', 'Device Readings',
 'Production streaming telemetry data',
 (SELECT id FROM asset_types WHERE name = 'Table' LIMIT 1), 'Databricks', 'iot_catalog.telemetry.device_readings',
 '{"environment": "prod", "tableRole": "main", "physicalPath": "iot_catalog.telemetry.device_readings", "originalAssetType": "uc_streaming_table"}', 'active', 'system@demo', NOW(), NOW()),
('02500008-0000-4000-8000-000000000008', 'Daily Transactions',
 'Development instance for financial testing',
 (SELECT id FROM asset_types WHERE name = 'Table' LIMIT 1), 'Databricks', 'finance_dev.transactions.daily_transactions',
 '{"environment": "dev", "tableRole": "main", "physicalPath": "finance_dev.transactions.daily_transactions", "originalAssetType": "uc_table"}', 'active', 'system@demo', NOW(), NOW()),
('02500009-0000-4000-8000-000000000009', 'Current Inventory',
 'Legacy inventory table - migrating to new schema',
 (SELECT id FROM asset_types WHERE name = 'Table' LIMIT 1), 'Databricks', 'analytics_catalog.supply_chain.inventory_current',
 '{"environment": "prod", "tableRole": "main", "physicalPath": "analytics_catalog.supply_chain.inventory_current", "originalAssetType": "uc_table"}', 'deprecated', 'system@demo', NOW(), NOW()),
('0250000e-0000-4000-8000-000000000014', 'Retail Events Stream',
 'Kafka topic for real-time retail events',
 (SELECT id FROM asset_types WHERE name = 'Table' LIMIT 1), 'Kafka', 'retail-events',
 '{"environment": "prod", "tableRole": "main", "physicalPath": "retail-events", "originalAssetType": "kafka_topic"}', 'active', 'system@demo', NOW(), NOW()),
('0250000f-0000-4000-8000-000000000015', 'Sales Metrics MV',
 'Materialized view for sales KPIs',
 (SELECT id FROM asset_types WHERE name = 'View' LIMIT 1), 'Databricks', 'prod_catalog.analytics.sales_metrics',
 '{"environment": "prod", "tableRole": "reference", "physicalPath": "prod_catalog.analytics.sales_metrics", "originalAssetType": "uc_materialized_view"}', 'active', 'system@demo', NOW(), NOW()),
('02500010-0000-4000-8000-000000000016', 'Customer 360 Dashboard',
 'Lakeview dashboard for customer insights',
 (SELECT id FROM asset_types WHERE name = 'View' LIMIT 1), 'Databricks', 'prod_catalog.crm.customer_360_dashboard',
 '{"environment": "prod", "tableRole": "reference", "physicalPath": "prod_catalog.crm.customer_360_dashboard", "originalAssetType": "uc_dashboard"}', 'active', 'system@demo', NOW(), NOW()),
('02500011-0000-4000-8000-000000000017', 'PowerBI Customer Dataset',
 'Power BI semantic model for customer analytics',
 (SELECT id FROM asset_types WHERE name = 'View' LIMIT 1), 'Power BI', 'workspace://Workspaces/Analytics/Customer_Analysis',
 '{"environment": "prod", "tableRole": "reference", "physicalPath": "workspace://Workspaces/Analytics/Customer_Analysis", "originalAssetType": "powerbi_dataset"}', 'active', 'system@demo', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 15c. DATASET → TABLE/VIEW RELATIONSHIPS (entity_relationships)
-- ============================================================================
-- Connect Dataset assets to their Table/View children

INSERT INTO entity_relationships (id, source_type, source_id, target_type, target_id, relationship_type, created_by, created_at) VALUES
-- Customer Master Data → tables
('02150001-0000-4000-8000-000000000001', 'Dataset', '02100001-0000-4000-8000-000000000001', 'Table', '02500001-0000-4000-8000-000000000001', 'hasTable', 'system@demo', NOW()),
('02150002-0000-4000-8000-000000000002', 'Dataset', '02100001-0000-4000-8000-000000000001', 'Table', '02500002-0000-4000-8000-000000000002', 'hasTable', 'system@demo', NOW()),
('02150003-0000-4000-8000-000000000003', 'Dataset', '02100001-0000-4000-8000-000000000001', 'Table', '0250000a-0000-4000-8000-000000000010', 'hasTable', 'system@demo', NOW()),
('02150004-0000-4000-8000-000000000004', 'Dataset', '02100001-0000-4000-8000-000000000001', 'Table', '0250000b-0000-4000-8000-000000000011', 'hasTable', 'system@demo', NOW()),
('02150020-0000-4000-8000-000000000020', 'Dataset', '02100001-0000-4000-8000-000000000001', 'View', '02500010-0000-4000-8000-000000000016', 'hasView', 'system@demo', NOW()),
('02150021-0000-4000-8000-000000000021', 'Dataset', '02100001-0000-4000-8000-000000000001', 'View', '02500011-0000-4000-8000-000000000017', 'hasView', 'system@demo', NOW()),

-- Customer Engagement Analytics → tables
('02150005-0000-4000-8000-000000000005', 'Dataset', '02100002-0000-4000-8000-000000000002', 'Table', '02500003-0000-4000-8000-000000000003', 'hasTable', 'system@demo', NOW()),

-- Customer Preferences → views
('02150006-0000-4000-8000-000000000006', 'Dataset', '02100003-0000-4000-8000-000000000003', 'View', '02500004-0000-4000-8000-000000000004', 'hasView', 'system@demo', NOW()),

-- IoT Device Management → tables
('02150007-0000-4000-8000-000000000007', 'Dataset', '02100004-0000-4000-8000-000000000004', 'Table', '02500005-0000-4000-8000-000000000005', 'hasTable', 'system@demo', NOW()),
('02150008-0000-4000-8000-000000000008', 'Dataset', '02100004-0000-4000-8000-000000000004', 'Table', '02500006-0000-4000-8000-000000000006', 'hasTable', 'system@demo', NOW()),
('02150009-0000-4000-8000-000000000009', 'Dataset', '02100004-0000-4000-8000-000000000004', 'Table', '0250000c-0000-4000-8000-000000000012', 'hasTable', 'system@demo', NOW()),
('02150010-0000-4000-8000-000000000010', 'Dataset', '02100004-0000-4000-8000-000000000004', 'Table', '0250000d-0000-4000-8000-000000000013', 'hasTable', 'system@demo', NOW()),

-- IoT Telemetry → tables
('02150011-0000-4000-8000-000000000011', 'Dataset', '02100005-0000-4000-8000-000000000005', 'Table', '02500007-0000-4000-8000-000000000007', 'hasTable', 'system@demo', NOW()),

-- Financial Transactions → tables
('02150012-0000-4000-8000-000000000012', 'Dataset', '02100006-0000-4000-8000-000000000006', 'Table', '02500008-0000-4000-8000-000000000008', 'hasTable', 'system@demo', NOW()),

-- Inventory Levels → tables
('02150013-0000-4000-8000-000000000013', 'Dataset', '02100008-0000-4000-8000-000000000008', 'Table', '02500009-0000-4000-8000-000000000009', 'hasTable', 'system@demo', NOW()),

-- Sales Analytics → tables
('02150014-0000-4000-8000-000000000014', 'Dataset', '02100007-0000-4000-8000-000000000007', 'Table', '0250000e-0000-4000-8000-000000000014', 'hasTable', 'system@demo', NOW()),
('02150015-0000-4000-8000-000000000015', 'Dataset', '02100007-0000-4000-8000-000000000007', 'View', '0250000f-0000-4000-8000-000000000015', 'hasView', 'system@demo', NOW()),

-- Dataset → DataContract (governedBy) relationships
('02150030-0000-4000-8000-000000000030', 'Dataset', '02100001-0000-4000-8000-000000000001', 'DataContract', '00400001-0000-4000-8000-000000000001', 'governedBy', 'system@demo', NOW()),
('02150031-0000-4000-8000-000000000031', 'Dataset', '02100002-0000-4000-8000-000000000002', 'DataContract', '00400001-0000-4000-8000-000000000001', 'governedBy', 'system@demo', NOW()),
('02150032-0000-4000-8000-000000000032', 'Dataset', '02100003-0000-4000-8000-000000000003', 'DataContract', '00400001-0000-4000-8000-000000000001', 'governedBy', 'system@demo', NOW()),
('02150033-0000-4000-8000-000000000033', 'Dataset', '02100004-0000-4000-8000-000000000004', 'DataContract', '00400004-0000-4000-8000-000000000004', 'governedBy', 'system@demo', NOW()),
('02150034-0000-4000-8000-000000000034', 'Dataset', '02100005-0000-4000-8000-000000000005', 'DataContract', '00400004-0000-4000-8000-000000000004', 'governedBy', 'system@demo', NOW()),
('02150035-0000-4000-8000-000000000035', 'Dataset', '02100006-0000-4000-8000-000000000006', 'DataContract', '00400006-0000-4000-8000-000000000006', 'governedBy', 'system@demo', NOW()),
('02150036-0000-4000-8000-000000000036', 'Dataset', '02100008-0000-4000-8000-000000000008', 'DataContract', '00400007-0000-4000-8000-000000000007', 'governedBy', 'system@demo', NOW())

ON CONFLICT DO NOTHING;


-- ============================================================================
-- 15c2. DATA PRODUCT → DATASET RELATIONSHIPS (entity_relationships)
-- ============================================================================
-- Connect Data Products to their Dataset assets via hasDataset.
-- This establishes the DP > Dataset > Table > Column hierarchy.
-- Mapping based on domain context and data product purpose.

INSERT INTO entity_relationships (id, source_type, source_id, target_type, target_id, relationship_type, created_by, created_at) VALUES
-- Customer Marketing Recommendations (007...006) → Customer Master Data + Customer Preferences
('02150040-0000-4000-8000-000000000040', 'DataProduct', '00700006-0000-4000-8000-000000000006', 'Dataset', '02100001-0000-4000-8000-000000000001', 'hasDataset', 'system@demo', NOW()),
('02150041-0000-4000-8000-000000000041', 'DataProduct', '00700006-0000-4000-8000-000000000006', 'Dataset', '02100003-0000-4000-8000-000000000003', 'hasDataset', 'system@demo', NOW()),
('02150042-0000-4000-8000-000000000042', 'DataProduct', '00700006-0000-4000-8000-000000000006', 'Dataset', '02100002-0000-4000-8000-000000000002', 'hasDataset', 'system@demo', NOW()),

-- Retail Performance Dashboard Data (007...007) → Sales Analytics
('02150043-0000-4000-8000-000000000043', 'DataProduct', '00700007-0000-4000-8000-000000000007', 'Dataset', '02100007-0000-4000-8000-000000000007', 'hasDataset', 'system@demo', NOW()),

-- POS Transaction Stream (007...001) → Sales Analytics
('02150044-0000-4000-8000-000000000044', 'DataProduct', '00700001-0000-4000-8000-000000000001', 'Dataset', '02100007-0000-4000-8000-000000000007', 'hasDataset', 'system@demo', NOW()),

-- Prepared Sales Transactions (007...002) → Sales Analytics
('02150045-0000-4000-8000-000000000045', 'DataProduct', '00700002-0000-4000-8000-000000000002', 'Dataset', '02100007-0000-4000-8000-000000000007', 'hasDataset', 'system@demo', NOW()),

-- Demand Forecast Model Output (007...003) → Inventory Levels + IoT Telemetry
('02150046-0000-4000-8000-000000000046', 'DataProduct', '00700003-0000-4000-8000-000000000003', 'Dataset', '02100008-0000-4000-8000-000000000008', 'hasDataset', 'system@demo', NOW()),
('02150047-0000-4000-8000-000000000047', 'DataProduct', '00700003-0000-4000-8000-000000000003', 'Dataset', '02100005-0000-4000-8000-000000000005', 'hasDataset', 'system@demo', NOW()),

-- Inventory Optimization Recommendations (007...004) → Inventory Levels + IoT Device Management
('02150048-0000-4000-8000-000000000048', 'DataProduct', '00700004-0000-4000-8000-000000000004', 'Dataset', '02100008-0000-4000-8000-000000000008', 'hasDataset', 'system@demo', NOW()),
('02150049-0000-4000-8000-000000000049', 'DataProduct', '00700004-0000-4000-8000-000000000004', 'Dataset', '02100004-0000-4000-8000-000000000004', 'hasDataset', 'system@demo', NOW()),

-- Price Optimization Model Output (007...005) → Sales Analytics + Financial Transactions
('0215004a-0000-4000-8000-000000000050', 'DataProduct', '00700005-0000-4000-8000-000000000005', 'Dataset', '02100007-0000-4000-8000-000000000007', 'hasDataset', 'system@demo', NOW()),
('0215004b-0000-4000-8000-000000000051', 'DataProduct', '00700005-0000-4000-8000-000000000005', 'Dataset', '02100006-0000-4000-8000-000000000006', 'hasDataset', 'system@demo', NOW())

ON CONFLICT DO NOTHING;


-- ============================================================================
-- 15e. COLUMN ASSETS + hasColumn RELATIONSHIPS (Tables/Views in 15b)
-- ============================================================================
-- Every Table and View in section 15b gets a representative set of Column
-- assets and hasColumn relationships so the asset detail UI can render its
-- "columns" tree. Locations include the parent path + ".<column>" to satisfy
-- the assets uq_asset_identity (name, asset_type_id, platform, location)
-- unique constraint.

INSERT INTO assets (id, name, description, asset_type_id, platform, location, properties, status, created_by, created_at, updated_at) VALUES
('0f520001-0000-4000-8000-000000000001', 'customer_id',       'Unique customer identifier (UUID)',                            (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'prod_catalog.crm.customers_master.customer_id', '{"data_type": "STRING",    "nullable": false, "is_primary_key": true}',         'active', 'system@demo', NOW(), NOW()),
('0f520002-0000-4000-8000-000000000002', 'email',             'Customer email address',                                       (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'prod_catalog.crm.customers_master.email', '{"data_type": "STRING",    "nullable": false}',                'active', 'system@demo', NOW(), NOW()),
('0f520003-0000-4000-8000-000000000003', 'first_name',        'Customer first name',                                          (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'prod_catalog.crm.customers_master.first_name', '{"data_type": "STRING",    "nullable": false}',                'active', 'system@demo', NOW(), NOW()),
('0f520004-0000-4000-8000-000000000004', 'last_name',         'Customer last name',                                           (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'prod_catalog.crm.customers_master.last_name', '{"data_type": "STRING",    "nullable": false}',                'active', 'system@demo', NOW(), NOW()),
('0f520005-0000-4000-8000-000000000005', 'registration_date', 'Account registration timestamp (UTC)',                         (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'prod_catalog.crm.customers_master.registration_date', '{"data_type": "TIMESTAMP", "nullable": false}',                     'active', 'system@demo', NOW(), NOW()),
('0f520011-0000-4000-8000-000000000011', 'CUSTOMER_ID',       'Unique customer identifier (UUID, Snowflake replica)',         (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Snowflake',  'ANALYTICS_DB.CRM.CUSTOMERS_MASTER.CUSTOMER_ID', '{"data_type": "VARCHAR",   "nullable": false, "is_primary_key": true}', 'active', 'system@demo', NOW(), NOW()),
('0f520012-0000-4000-8000-000000000012', 'EMAIL',             'Customer email (Snowflake replica)',                           (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Snowflake',  'ANALYTICS_DB.CRM.CUSTOMERS_MASTER.EMAIL', '{"data_type": "VARCHAR",   "nullable": false}',   'active', 'system@demo', NOW(), NOW()),
('0f520013-0000-4000-8000-000000000013', 'FIRST_NAME',        'Customer first name (Snowflake replica)',                      (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Snowflake',  'ANALYTICS_DB.CRM.CUSTOMERS_MASTER.FIRST_NAME', '{"data_type": "VARCHAR",   "nullable": false}',   'active', 'system@demo', NOW(), NOW()),
('0f520014-0000-4000-8000-000000000014', 'REGISTRATION_DATE', 'Registration date (Snowflake replica)',                        (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Snowflake',  'ANALYTICS_DB.CRM.CUSTOMERS_MASTER.REGISTRATION_DATE', '{"data_type": "TIMESTAMP_NTZ", "nullable": false}',          'active', 'system@demo', NOW(), NOW()),
('0f520021-0000-4000-8000-000000000021', 'customer_id',       'Unique customer identifier (dev)',                             (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'dev_catalog.crm.customers_master.customer_id', '{"data_type": "STRING",    "nullable": false, "is_primary_key": true}',         'active', 'system@demo', NOW(), NOW()),
('0f520022-0000-4000-8000-000000000022', 'email',             'Customer email (dev)',                                         (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'dev_catalog.crm.customers_master.email', '{"data_type": "STRING",    "nullable": true }',                'active', 'system@demo', NOW(), NOW()),
('0f520023-0000-4000-8000-000000000023', 'first_name',        'Customer first name (dev)',                                    (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'dev_catalog.crm.customers_master.first_name', '{"data_type": "STRING",    "nullable": true }',                'active', 'system@demo', NOW(), NOW()),
('0f520024-0000-4000-8000-000000000024', 'last_name',         'Customer last name (dev)',                                     (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'dev_catalog.crm.customers_master.last_name', '{"data_type": "STRING",    "nullable": true }',                'active', 'system@demo', NOW(), NOW()),
('0f520031-0000-4000-8000-000000000031', 'customer_id',       'FK to customers.customer_id',                                  (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'prod_catalog.crm.v_customer_preferences.customer_id', '{"data_type": "STRING",    "nullable": false}',                 'active', 'system@demo', NOW(), NOW()),
('0f520032-0000-4000-8000-000000000032', 'preference_key',    'Preference name (channel, language, marketing_optin)',         (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'prod_catalog.crm.v_customer_preferences.preference_key','{"data_type": "STRING",    "nullable": false}',                     'active', 'system@demo', NOW(), NOW()),
('0f520033-0000-4000-8000-000000000033', 'preference_value',  'Preference value (string)',                                    (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'prod_catalog.crm.v_customer_preferences.preference_value','{"data_type": "STRING", "nullable": false}',                     'active', 'system@demo', NOW(), NOW()),
('0f520034-0000-4000-8000-000000000034', 'updated_at',        'Last update timestamp (UTC)',                                  (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'prod_catalog.crm.v_customer_preferences.updated_at', '{"data_type": "TIMESTAMP", "nullable": false}',                     'active', 'system@demo', NOW(), NOW()),
('0f520041-0000-4000-8000-000000000041', 'device_id',         'Unique device identifier',                                     (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'iot_catalog.devices.device_registry.device_id', '{"data_type": "STRING",    "nullable": false, "is_primary_key": true}',         'active', 'system@demo', NOW(), NOW()),
('0f520042-0000-4000-8000-000000000042', 'device_serial',     'Manufacturer serial number',                                   (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'iot_catalog.devices.device_registry.device_serial', '{"data_type": "STRING",    "nullable": false}',                'active', 'system@demo', NOW(), NOW()),
('0f520043-0000-4000-8000-000000000043', 'device_type',       'sensor | actuator | gateway | controller',                     (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'iot_catalog.devices.device_registry.device_type', '{"data_type": "STRING",    "nullable": false}',                'active', 'system@demo', NOW(), NOW()),
('0f520044-0000-4000-8000-000000000044', 'status',            'Operational state',                                            (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'iot_catalog.devices.device_registry.status', '{"data_type": "STRING",    "nullable": false}',                'active', 'system@demo', NOW(), NOW()),
('0f520051-0000-4000-8000-000000000051', 'device_id',         'Unique device identifier (dev)',                               (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'iot_dev.devices.device_registry.device_id', '{"data_type": "STRING",    "nullable": false, "is_primary_key": true}',         'active', 'system@demo', NOW(), NOW()),
('0f520052-0000-4000-8000-000000000052', 'device_serial',     'Manufacturer serial number (dev)',                             (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'iot_dev.devices.device_registry.device_serial', '{"data_type": "STRING",    "nullable": true }',         'active', 'system@demo', NOW(), NOW()),
('0f520053-0000-4000-8000-000000000053', 'device_type',       'Device type (dev)',                                            (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'iot_dev.devices.device_registry.device_type', '{"data_type": "STRING",    "nullable": true }',         'active', 'system@demo', NOW(), NOW()),
('0f520061-0000-4000-8000-000000000061', 'reading_id',        'Unique reading identifier',                                    (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'iot_catalog.telemetry.device_readings.reading_id', '{"data_type": "STRING",    "nullable": false, "is_primary_key": true}','active','system@demo', NOW(), NOW()),
('0f520062-0000-4000-8000-000000000062', 'device_id',         'FK to devices.device_id',                                      (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'iot_catalog.telemetry.device_readings.device_id', '{"data_type": "STRING",    "nullable": false}','active', 'system@demo', NOW(), NOW()),
('0f520063-0000-4000-8000-000000000063', 'metric_value',      'Numeric measurement value',                                    (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'iot_catalog.telemetry.device_readings.metric_value', '{"data_type": "DECIMAL(10,4)", "nullable": false}',   'active', 'system@demo', NOW(), NOW()),
('0f520064-0000-4000-8000-000000000064', 'reading_timestamp', 'Reading timestamp (UTC)',                                      (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'iot_catalog.telemetry.device_readings.reading_timestamp', '{"data_type": "TIMESTAMP", "nullable": false, "partition_key": true}', 'active', 'system@demo', NOW(), NOW()),
('0f520071-0000-4000-8000-000000000071', 'transaction_id',    'Unique transaction identifier',                                (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'finance_dev.transactions.daily_transactions.transaction_id', '{"data_type": "STRING",    "nullable": false, "is_primary_key": true}',     'active', 'system@demo', NOW(), NOW()),
('0f520072-0000-4000-8000-000000000072', 'account_id',        'Internal account identifier',                                  (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'finance_dev.transactions.daily_transactions.account_id', '{"data_type": "STRING",    "nullable": false}',      'active', 'system@demo', NOW(), NOW()),
('0f520073-0000-4000-8000-000000000073', 'amount',            'Transaction amount (>= 0)',                                    (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'finance_dev.transactions.daily_transactions.amount', '{"data_type": "DECIMAL(18,2)", "nullable": false}',  'active', 'system@demo', NOW(), NOW()),
('0f520074-0000-4000-8000-000000000074', 'currency',          'ISO-4217 currency code',                                       (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'finance_dev.transactions.daily_transactions.currency', '{"data_type": "STRING",    "nullable": false}',            'active', 'system@demo', NOW(), NOW()),
('0f520075-0000-4000-8000-000000000075', 'transaction_date',  'Transaction date (partition key)',                             (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'finance_dev.transactions.daily_transactions.transaction_date','{"data_type": "DATE",      "nullable": false, "partition_key": true}','active','system@demo', NOW(), NOW()),
('0f520081-0000-4000-8000-000000000081', 'product_id',        'FK to products.sku',                                           (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'analytics_catalog.supply_chain.inventory_current.product_id', '{"data_type": "STRING",    "nullable": false, "is_primary_key": true}', 'deprecated', 'system@demo', NOW(), NOW()),
('0f520082-0000-4000-8000-000000000082', 'warehouse_id',      'Warehouse identifier',                                         (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'analytics_catalog.supply_chain.inventory_current.warehouse_id', '{"data_type": "STRING",    "nullable": false}',         'deprecated', 'system@demo', NOW(), NOW()),
('0f520083-0000-4000-8000-000000000083', 'quantity_on_hand',  'Current quantity on hand (>= 0)',                              (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'analytics_catalog.supply_chain.inventory_current.quantity_on_hand','{"data_type": "INT",     "nullable": false}',         'deprecated', 'system@demo', NOW(), NOW()),
('0f520084-0000-4000-8000-000000000084', 'last_updated',      'Last stock update timestamp (UTC)',                            (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'analytics_catalog.supply_chain.inventory_current.last_updated', '{"data_type": "TIMESTAMP", "nullable": false}',         'deprecated', 'system@demo', NOW(), NOW()),
('0f520091-0000-4000-8000-000000000091', 'address_id',        'Unique address identifier (UUID)',                             (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'prod_catalog.crm.customer_addresses.address_id', '{"data_type": "STRING",    "nullable": false, "is_primary_key": true}',         'active', 'system@demo', NOW(), NOW()),
('0f520092-0000-4000-8000-000000000092', 'customer_id',       'FK to customers.customer_id',                                  (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'prod_catalog.crm.customer_addresses.customer_id', '{"data_type": "STRING",    "nullable": false}',          'active', 'system@demo', NOW(), NOW()),
('0f520093-0000-4000-8000-000000000093', 'street',            'Street address line 1',                                        (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'prod_catalog.crm.customer_addresses.street', '{"data_type": "STRING",    "nullable": false}',                'active', 'system@demo', NOW(), NOW()),
('0f520094-0000-4000-8000-000000000094', 'city',              'City',                                                         (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'prod_catalog.crm.customer_addresses.city', '{"data_type": "STRING",    "nullable": false}',                'active', 'system@demo', NOW(), NOW()),
('0f520095-0000-4000-8000-000000000095', 'country_code',      'ISO 3166-1 alpha-2',                                           (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'prod_catalog.crm.customer_addresses.country_code', '{"data_type": "STRING",    "nullable": false}',                     'active', 'system@demo', NOW(), NOW()),
('0f5200a1-0000-4000-8000-0000000000a1', 'country_code',      'ISO 3166-1 alpha-2 (PK)',                                      (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'prod_catalog.reference.countries.country_code', '{"data_type": "STRING",    "nullable": false, "is_primary_key": true}',   'active', 'system@demo', NOW(), NOW()),
('0f5200a2-0000-4000-8000-0000000000a2', 'country_name',      'Official country name',                                        (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'prod_catalog.reference.countries.country_name', '{"data_type": "STRING",    "nullable": false}',          'active', 'system@demo', NOW(), NOW()),
('0f5200a3-0000-4000-8000-0000000000a3', 'continent',         'Continent (Europe, Asia, ...)',                                (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'prod_catalog.reference.countries.continent', '{"data_type": "STRING",    "nullable": false}',          'active', 'system@demo', NOW(), NOW()),
('0f5200b1-0000-4000-8000-0000000000b1', 'type_id',           'Type identifier (PK)',                                         (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'iot_catalog.devices.device_types.type_id', '{"data_type": "STRING",    "nullable": false, "is_primary_key": true}','active','system@demo', NOW(), NOW()),
('0f5200b2-0000-4000-8000-0000000000b2', 'type_name',         'Display name',                                                 (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'iot_catalog.devices.device_types.type_name', '{"data_type": "STRING",    "nullable": false}',   'active', 'system@demo', NOW(), NOW()),
('0f5200b3-0000-4000-8000-0000000000b3', 'manufacturer',      'Hardware manufacturer',                                        (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'iot_catalog.devices.device_types.manufacturer', '{"data_type": "STRING",    "nullable": true }',   'active', 'system@demo', NOW(), NOW()),
('0f5200b4-0000-4000-8000-0000000000b4', 'capabilities',      'JSON-encoded device capabilities map',                         (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'iot_catalog.devices.device_types.capabilities', '{"data_type": "STRING",    "nullable": true,  "format": "json"}',   'active', 'system@demo', NOW(), NOW()),
('0f5200c1-0000-4000-8000-0000000000c1', 'event_id',          'Raw event ID (UUID)',                                          (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'iot_staging.devices.device_raw.event_id', '{"data_type": "STRING",    "nullable": false, "is_primary_key": true}','active', 'system@demo', NOW(), NOW()),
('0f5200c2-0000-4000-8000-0000000000c2', 'device_id',         'Originating device',                                           (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'iot_staging.devices.device_raw.device_id', '{"data_type": "STRING",    "nullable": false}','active','system@demo', NOW(), NOW()),
('0f5200c3-0000-4000-8000-0000000000c3', 'payload',           'Raw event payload (JSON)',                                     (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'iot_staging.devices.device_raw.payload', '{"data_type": "STRING",    "nullable": false, "format": "json"}',     'active', 'system@demo', NOW(), NOW()),
('0f5200c4-0000-4000-8000-0000000000c4', 'ingest_timestamp',  'Bronze ingest timestamp (UTC)',                                (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'iot_staging.devices.device_raw.ingest_timestamp', '{"data_type": "TIMESTAMP", "nullable": false, "partition_key": true}',     'active', 'system@demo', NOW(), NOW()),
('0f5200d1-0000-4000-8000-0000000000d1', 'customer_id',       'FK to customers.customer_id',                                  (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'prod_catalog.crm.customer_360_dashboard.customer_id', '{"data_type": "STRING",    "nullable": false}',       'active', 'system@demo', NOW(), NOW()),
('0f5200d2-0000-4000-8000-0000000000d2', 'ltv',               'Lifetime value (USD)',                                         (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'prod_catalog.crm.customer_360_dashboard.ltv', '{"data_type": "DECIMAL(18,2)", "nullable": true }','active', 'system@demo', NOW(), NOW()),
('0f5200d3-0000-4000-8000-0000000000d3', 'total_orders',      'Cumulative order count',                                       (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'prod_catalog.crm.customer_360_dashboard.total_orders', '{"data_type": "INT",       "nullable": false}','active', 'system@demo', NOW(), NOW()),
('0f5200d4-0000-4000-8000-0000000000d4', 'last_purchase_date','Most recent purchase date',                                    (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'prod_catalog.crm.customer_360_dashboard.last_purchase_date','{"data_type": "DATE",     "nullable": true }',       'active', 'system@demo', NOW(), NOW()),
('0f5200e1-0000-4000-8000-0000000000e1', 'CustomerKey',       'Surrogate key into the customer dimension',                    (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Power BI',   'workspace://Workspaces/Analytics/Customer_Analysis.CustomerKey', '{"data_type": "Int64",    "nullable": false, "is_primary_key": true}',     'active', 'system@demo', NOW(), NOW()),
('0f5200e2-0000-4000-8000-0000000000e2', 'Email',             'Email (PowerBI semantic model)',                               (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Power BI',   'workspace://Workspaces/Analytics/Customer_Analysis.Email', '{"data_type": "Text",     "nullable": false}',     'active', 'system@demo', NOW(), NOW()),
('0f5200e3-0000-4000-8000-0000000000e3', 'Segment',           'Marketing segment label',                                      (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Power BI',   'workspace://Workspaces/Analytics/Customer_Analysis.Segment', '{"data_type": "Text",     "nullable": false}',            'active', 'system@demo', NOW(), NOW()),
('0f5200e4-0000-4000-8000-0000000000e4', 'LifetimeValue',     'Computed CLV measure (USD)',                                   (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Power BI',   'workspace://Workspaces/Analytics/Customer_Analysis.LifetimeValue', '{"data_type": "Decimal",  "nullable": true,  "is_measure": true}',     'active', 'system@demo', NOW(), NOW()),
('0f5200f1-0000-4000-8000-0000000000f1', 'invoice_id',        'Unique invoice identifier',                                    (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.finance.curated.invoices.invoice_id', '{"data_type": "STRING",    "nullable": false, "is_primary_key": true}',     'active', 'system@demo', NOW(), NOW()),
('0f5200f2-0000-4000-8000-0000000000f2', 'customer_id',       'FK to customers.customer_id',                                  (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.finance.curated.invoices.customer_id', '{"data_type": "STRING",    "nullable": false}',      'active', 'system@demo', NOW(), NOW()),
('0f5200f3-0000-4000-8000-0000000000f3', 'total_amount',      'Invoice total in invoice currency (>= 0)',                     (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.finance.curated.invoices.total_amount', '{"data_type": "DECIMAL(18,2)", "nullable": false}',  'active', 'system@demo', NOW(), NOW()),
('0f5200f4-0000-4000-8000-0000000000f4', 'currency',          'ISO-4217 currency code',                                       (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.finance.curated.invoices.currency', '{"data_type": "STRING",    "nullable": false}',            'active', 'system@demo', NOW(), NOW()),
('0f5200f5-0000-4000-8000-0000000000f5', 'invoice_date',      'Invoice issue date (partition key)',                           (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.finance.curated.invoices.invoice_date', '{"data_type": "DATE",      "nullable": false, "partition_key": true}','active','system@demo', NOW(), NOW()),
('0f520201-0000-4000-8000-000000000201', 'device_id',         'FK to devices.device_id',                                       (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Confluent Kafka', 'kafka://broker.internal:9092/iot-device-telemetry.device_id', '{"data_type": "STRING",    "nullable": false}',     'active', 'system@demo', NOW(), NOW()),
('0f520202-0000-4000-8000-000000000202', 'metric_name',       'Metric name (temperature, humidity, ...)',                      (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Confluent Kafka', 'kafka://broker.internal:9092/iot-device-telemetry.metric_name', '{"data_type": "STRING",    "nullable": false}',           'active', 'system@demo', NOW(), NOW()),
('0f520203-0000-4000-8000-000000000203', 'metric_value',      'Numeric measurement value',                                     (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Confluent Kafka', 'kafka://broker.internal:9092/iot-device-telemetry.metric_value', '{"data_type": "DECIMAL(10,4)", "nullable": false}',           'active', 'system@demo', NOW(), NOW()),
('0f520204-0000-4000-8000-000000000204', 'unit',              'Unit of measurement (C, %, kPa, ...)',                          (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Confluent Kafka', 'kafka://broker.internal:9092/iot-device-telemetry.unit', '{"data_type": "STRING",    "nullable": false}',           'active', 'system@demo', NOW(), NOW()),
('0f520205-0000-4000-8000-000000000205', 'reading_timestamp', 'Reading timestamp (UTC)',                                       (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Confluent Kafka', 'kafka://broker.internal:9092/iot-device-telemetry.reading_timestamp', '{"data_type": "TIMESTAMP", "nullable": false}',           'active', 'system@demo', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;


-- hasColumn relationships for all the Tables/Views above
INSERT INTO entity_relationships (id, source_type, source_id, target_type, target_id, relationship_type, properties, created_by, created_at) VALUES
-- 02500001 Customers Master Table → 5 columns
('0f620001-0000-4000-8000-000000000001', 'Table', '02500001-0000-4000-8000-000000000001', 'Column', '0f520001-0000-4000-8000-000000000001', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620002-0000-4000-8000-000000000002', 'Table', '02500001-0000-4000-8000-000000000001', 'Column', '0f520002-0000-4000-8000-000000000002', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620003-0000-4000-8000-000000000003', 'Table', '02500001-0000-4000-8000-000000000001', 'Column', '0f520003-0000-4000-8000-000000000003', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620004-0000-4000-8000-000000000004', 'Table', '02500001-0000-4000-8000-000000000001', 'Column', '0f520004-0000-4000-8000-000000000004', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620005-0000-4000-8000-000000000005', 'Table', '02500001-0000-4000-8000-000000000001', 'Column', '0f520005-0000-4000-8000-000000000005', 'hasColumn', NULL, 'system@demo', NOW()),

-- 02500002 Snowflake Customers Replica → 4 columns
('0f620011-0000-4000-8000-000000000011', 'Table', '02500002-0000-4000-8000-000000000002', 'Column', '0f520011-0000-4000-8000-000000000011', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620012-0000-4000-8000-000000000012', 'Table', '02500002-0000-4000-8000-000000000002', 'Column', '0f520012-0000-4000-8000-000000000012', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620013-0000-4000-8000-000000000013', 'Table', '02500002-0000-4000-8000-000000000002', 'Column', '0f520013-0000-4000-8000-000000000013', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620014-0000-4000-8000-000000000014', 'Table', '02500002-0000-4000-8000-000000000002', 'Column', '0f520014-0000-4000-8000-000000000014', 'hasColumn', NULL, 'system@demo', NOW()),

-- 02500003 Dev Customers Table → 4 columns
('0f620021-0000-4000-8000-000000000021', 'Table', '02500003-0000-4000-8000-000000000003', 'Column', '0f520021-0000-4000-8000-000000000021', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620022-0000-4000-8000-000000000022', 'Table', '02500003-0000-4000-8000-000000000003', 'Column', '0f520022-0000-4000-8000-000000000022', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620023-0000-4000-8000-000000000023', 'Table', '02500003-0000-4000-8000-000000000003', 'Column', '0f520023-0000-4000-8000-000000000023', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620024-0000-4000-8000-000000000024', 'Table', '02500003-0000-4000-8000-000000000003', 'Column', '0f520024-0000-4000-8000-000000000024', 'hasColumn', NULL, 'system@demo', NOW()),

-- 02500004 Customer Preferences View → 4 columns
('0f620031-0000-4000-8000-000000000031', 'View',  '02500004-0000-4000-8000-000000000004', 'Column', '0f520031-0000-4000-8000-000000000031', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620032-0000-4000-8000-000000000032', 'View',  '02500004-0000-4000-8000-000000000004', 'Column', '0f520032-0000-4000-8000-000000000032', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620033-0000-4000-8000-000000000033', 'View',  '02500004-0000-4000-8000-000000000004', 'Column', '0f520033-0000-4000-8000-000000000033', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620034-0000-4000-8000-000000000034', 'View',  '02500004-0000-4000-8000-000000000004', 'Column', '0f520034-0000-4000-8000-000000000034', 'hasColumn', NULL, 'system@demo', NOW()),

-- 02500005 Device Registry → 4 columns
('0f620041-0000-4000-8000-000000000041', 'Table', '02500005-0000-4000-8000-000000000005', 'Column', '0f520041-0000-4000-8000-000000000041', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620042-0000-4000-8000-000000000042', 'Table', '02500005-0000-4000-8000-000000000005', 'Column', '0f520042-0000-4000-8000-000000000042', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620043-0000-4000-8000-000000000043', 'Table', '02500005-0000-4000-8000-000000000005', 'Column', '0f520043-0000-4000-8000-000000000043', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620044-0000-4000-8000-000000000044', 'Table', '02500005-0000-4000-8000-000000000005', 'Column', '0f520044-0000-4000-8000-000000000044', 'hasColumn', NULL, 'system@demo', NOW()),

-- 02500006 Dev Device Registry → 3 columns
('0f620051-0000-4000-8000-000000000051', 'Table', '02500006-0000-4000-8000-000000000006', 'Column', '0f520051-0000-4000-8000-000000000051', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620052-0000-4000-8000-000000000052', 'Table', '02500006-0000-4000-8000-000000000006', 'Column', '0f520052-0000-4000-8000-000000000052', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620053-0000-4000-8000-000000000053', 'Table', '02500006-0000-4000-8000-000000000006', 'Column', '0f520053-0000-4000-8000-000000000053', 'hasColumn', NULL, 'system@demo', NOW()),

-- 02500007 Device Readings → 4 columns
('0f620061-0000-4000-8000-000000000061', 'Table', '02500007-0000-4000-8000-000000000007', 'Column', '0f520061-0000-4000-8000-000000000061', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620062-0000-4000-8000-000000000062', 'Table', '02500007-0000-4000-8000-000000000007', 'Column', '0f520062-0000-4000-8000-000000000062', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620063-0000-4000-8000-000000000063', 'Table', '02500007-0000-4000-8000-000000000007', 'Column', '0f520063-0000-4000-8000-000000000063', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620064-0000-4000-8000-000000000064', 'Table', '02500007-0000-4000-8000-000000000007', 'Column', '0f520064-0000-4000-8000-000000000064', 'hasColumn', NULL, 'system@demo', NOW()),

-- 02500008 Daily Transactions → 5 columns
('0f620071-0000-4000-8000-000000000071', 'Table', '02500008-0000-4000-8000-000000000008', 'Column', '0f520071-0000-4000-8000-000000000071', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620072-0000-4000-8000-000000000072', 'Table', '02500008-0000-4000-8000-000000000008', 'Column', '0f520072-0000-4000-8000-000000000072', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620073-0000-4000-8000-000000000073', 'Table', '02500008-0000-4000-8000-000000000008', 'Column', '0f520073-0000-4000-8000-000000000073', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620074-0000-4000-8000-000000000074', 'Table', '02500008-0000-4000-8000-000000000008', 'Column', '0f520074-0000-4000-8000-000000000074', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620075-0000-4000-8000-000000000075', 'Table', '02500008-0000-4000-8000-000000000008', 'Column', '0f520075-0000-4000-8000-000000000075', 'hasColumn', NULL, 'system@demo', NOW()),

-- 02500009 Current Inventory (deprecated) → 4 columns
('0f620081-0000-4000-8000-000000000081', 'Table', '02500009-0000-4000-8000-000000000009', 'Column', '0f520081-0000-4000-8000-000000000081', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620082-0000-4000-8000-000000000082', 'Table', '02500009-0000-4000-8000-000000000009', 'Column', '0f520082-0000-4000-8000-000000000082', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620083-0000-4000-8000-000000000083', 'Table', '02500009-0000-4000-8000-000000000009', 'Column', '0f520083-0000-4000-8000-000000000083', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620084-0000-4000-8000-000000000084', 'Table', '02500009-0000-4000-8000-000000000009', 'Column', '0f520084-0000-4000-8000-000000000084', 'hasColumn', NULL, 'system@demo', NOW()),

-- 0250000a Customer Addresses → 5 columns
('0f620091-0000-4000-8000-000000000091', 'Table', '0250000a-0000-4000-8000-000000000010', 'Column', '0f520091-0000-4000-8000-000000000091', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620092-0000-4000-8000-000000000092', 'Table', '0250000a-0000-4000-8000-000000000010', 'Column', '0f520092-0000-4000-8000-000000000092', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620093-0000-4000-8000-000000000093', 'Table', '0250000a-0000-4000-8000-000000000010', 'Column', '0f520093-0000-4000-8000-000000000093', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620094-0000-4000-8000-000000000094', 'Table', '0250000a-0000-4000-8000-000000000010', 'Column', '0f520094-0000-4000-8000-000000000094', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620095-0000-4000-8000-000000000095', 'Table', '0250000a-0000-4000-8000-000000000010', 'Column', '0f520095-0000-4000-8000-000000000095', 'hasColumn', NULL, 'system@demo', NOW()),

-- 0250000b Countries Lookup → 3 columns
('0f6200a1-0000-4000-8000-0000000000a1', 'Table', '0250000b-0000-4000-8000-000000000011', 'Column', '0f5200a1-0000-4000-8000-0000000000a1', 'hasColumn', NULL, 'system@demo', NOW()),
('0f6200a2-0000-4000-8000-0000000000a2', 'Table', '0250000b-0000-4000-8000-000000000011', 'Column', '0f5200a2-0000-4000-8000-0000000000a2', 'hasColumn', NULL, 'system@demo', NOW()),
('0f6200a3-0000-4000-8000-0000000000a3', 'Table', '0250000b-0000-4000-8000-000000000011', 'Column', '0f5200a3-0000-4000-8000-0000000000a3', 'hasColumn', NULL, 'system@demo', NOW()),

-- 0250000c Device Types → 4 columns
('0f6200b1-0000-4000-8000-0000000000b1', 'Table', '0250000c-0000-4000-8000-000000000012', 'Column', '0f5200b1-0000-4000-8000-0000000000b1', 'hasColumn', NULL, 'system@demo', NOW()),
('0f6200b2-0000-4000-8000-0000000000b2', 'Table', '0250000c-0000-4000-8000-000000000012', 'Column', '0f5200b2-0000-4000-8000-0000000000b2', 'hasColumn', NULL, 'system@demo', NOW()),
('0f6200b3-0000-4000-8000-0000000000b3', 'Table', '0250000c-0000-4000-8000-000000000012', 'Column', '0f5200b3-0000-4000-8000-0000000000b3', 'hasColumn', NULL, 'system@demo', NOW()),
('0f6200b4-0000-4000-8000-0000000000b4', 'Table', '0250000c-0000-4000-8000-000000000012', 'Column', '0f5200b4-0000-4000-8000-0000000000b4', 'hasColumn', NULL, 'system@demo', NOW()),

-- 0250000d Raw Device Data → 4 columns
('0f6200c1-0000-4000-8000-0000000000c1', 'Table', '0250000d-0000-4000-8000-000000000013', 'Column', '0f5200c1-0000-4000-8000-0000000000c1', 'hasColumn', NULL, 'system@demo', NOW()),
('0f6200c2-0000-4000-8000-0000000000c2', 'Table', '0250000d-0000-4000-8000-000000000013', 'Column', '0f5200c2-0000-4000-8000-0000000000c2', 'hasColumn', NULL, 'system@demo', NOW()),
('0f6200c3-0000-4000-8000-0000000000c3', 'Table', '0250000d-0000-4000-8000-000000000013', 'Column', '0f5200c3-0000-4000-8000-0000000000c3', 'hasColumn', NULL, 'system@demo', NOW()),
('0f6200c4-0000-4000-8000-0000000000c4', 'Table', '0250000d-0000-4000-8000-000000000013', 'Column', '0f5200c4-0000-4000-8000-0000000000c4', 'hasColumn', NULL, 'system@demo', NOW()),

-- 02500010 Customer 360 Dashboard view → 4 columns
('0f6200d1-0000-4000-8000-0000000000d1', 'View',  '02500010-0000-4000-8000-000000000016', 'Column', '0f5200d1-0000-4000-8000-0000000000d1', 'hasColumn', NULL, 'system@demo', NOW()),
('0f6200d2-0000-4000-8000-0000000000d2', 'View',  '02500010-0000-4000-8000-000000000016', 'Column', '0f5200d2-0000-4000-8000-0000000000d2', 'hasColumn', NULL, 'system@demo', NOW()),
('0f6200d3-0000-4000-8000-0000000000d3', 'View',  '02500010-0000-4000-8000-000000000016', 'Column', '0f5200d3-0000-4000-8000-0000000000d3', 'hasColumn', NULL, 'system@demo', NOW()),
('0f6200d4-0000-4000-8000-0000000000d4', 'View',  '02500010-0000-4000-8000-000000000016', 'Column', '0f5200d4-0000-4000-8000-0000000000d4', 'hasColumn', NULL, 'system@demo', NOW()),

-- 02500011 PowerBI Customer Dataset → 4 columns
('0f6200e1-0000-4000-8000-0000000000e1', 'View',  '02500011-0000-4000-8000-000000000017', 'Column', '0f5200e1-0000-4000-8000-0000000000e1', 'hasColumn', NULL, 'system@demo', NOW()),
('0f6200e2-0000-4000-8000-0000000000e2', 'View',  '02500011-0000-4000-8000-000000000017', 'Column', '0f5200e2-0000-4000-8000-0000000000e2', 'hasColumn', NULL, 'system@demo', NOW()),
('0f6200e3-0000-4000-8000-0000000000e3', 'View',  '02500011-0000-4000-8000-000000000017', 'Column', '0f5200e3-0000-4000-8000-0000000000e3', 'hasColumn', NULL, 'system@demo', NOW()),
('0f6200e4-0000-4000-8000-0000000000e4', 'View',  '02500011-0000-4000-8000-000000000017', 'Column', '0f5200e4-0000-4000-8000-0000000000e4', 'hasColumn', NULL, 'system@demo', NOW()),

-- 0f300006 Invoices → 5 columns
('0f6200f1-0000-4000-8000-0000000000f1', 'Table', '0f300006-0000-4000-8000-000000000006', 'Column', '0f5200f1-0000-4000-8000-0000000000f1', 'hasColumn', NULL, 'system@demo', NOW()),
('0f6200f2-0000-4000-8000-0000000000f2', 'Table', '0f300006-0000-4000-8000-000000000006', 'Column', '0f5200f2-0000-4000-8000-0000000000f2', 'hasColumn', NULL, 'system@demo', NOW()),
('0f6200f3-0000-4000-8000-0000000000f3', 'Table', '0f300006-0000-4000-8000-000000000006', 'Column', '0f5200f3-0000-4000-8000-0000000000f3', 'hasColumn', NULL, 'system@demo', NOW()),
('0f6200f4-0000-4000-8000-0000000000f4', 'Table', '0f300006-0000-4000-8000-000000000006', 'Column', '0f5200f4-0000-4000-8000-0000000000f4', 'hasColumn', NULL, 'system@demo', NOW()),
('0f6200f5-0000-4000-8000-0000000000f5', 'Table', '0f300006-0000-4000-8000-000000000006', 'Column', '0f5200f5-0000-4000-8000-0000000000f5', 'hasColumn', NULL, 'system@demo', NOW()),

-- 0f30000b iot-device-telemetry (Stream — Kafka topic) → 5 columns
('0f6200b1-0000-4000-8000-0000000000b9', 'Stream', '0f30000b-0000-4000-8000-000000000011', 'Column', '0f520201-0000-4000-8000-000000000201', 'hasColumn', NULL, 'system@demo', NOW()),
('0f6200b2-0000-4000-8000-0000000000ba', 'Stream', '0f30000b-0000-4000-8000-000000000011', 'Column', '0f520202-0000-4000-8000-000000000202', 'hasColumn', NULL, 'system@demo', NOW()),
('0f6200b3-0000-4000-8000-0000000000bb', 'Stream', '0f30000b-0000-4000-8000-000000000011', 'Column', '0f520203-0000-4000-8000-000000000203', 'hasColumn', NULL, 'system@demo', NOW()),
('0f6200b4-0000-4000-8000-0000000000bc', 'Stream', '0f30000b-0000-4000-8000-000000000011', 'Column', '0f520204-0000-4000-8000-000000000204', 'hasColumn', NULL, 'system@demo', NOW()),
('0f6200b5-0000-4000-8000-0000000000bd', 'Stream', '0f30000b-0000-4000-8000-000000000011', 'Column', '0f520205-0000-4000-8000-000000000205', 'hasColumn', NULL, 'system@demo', NOW())

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 15d. DATASET SUBSCRIPTIONS → ENTITY SUBSCRIPTIONS
-- ============================================================================

INSERT INTO entity_subscriptions (id, entity_type, entity_id, subscriber_email, subscription_reason, created_at) VALUES
-- Customer Master Data subscribers
('02200001-0000-4000-8000-000000000001', 'Dataset', '02100001-0000-4000-8000-000000000001', 'alice.johnson@company.com', 'Analytics team lead - need updates for customer 360 project', NOW() - INTERVAL '30 days'),
('02200002-0000-4000-8000-000000000002', 'Dataset', '02100001-0000-4000-8000-000000000001', 'marketing-lead@example.com', 'Campaign targeting use case', NOW() - INTERVAL '20 days'),
('02200003-0000-4000-8000-000000000003', 'Dataset', '02100001-0000-4000-8000-000000000001', 'data.steward@example.com', 'Governance oversight', NOW() - INTERVAL '15 days'),
('02600001-0000-4000-8000-000000000001', 'Dataset', '02100001-0000-4000-8000-000000000001', 'alice.analyst@example.com', 'Needed for marketing dashboards', NOW() - INTERVAL '30 days'),
('02600002-0000-4000-8000-000000000002', 'Dataset', '02100001-0000-4000-8000-000000000001', 'bob.scientist@example.com', 'ML model training data', NOW() - INTERVAL '25 days'),
('02600003-0000-4000-8000-000000000003', 'Dataset', '02100001-0000-4000-8000-000000000001', 'carol.engineer@example.com', 'Data pipeline integration', NOW() - INTERVAL '20 days'),

-- IoT dataset subscribers
('02200004-0000-4000-8000-000000000004', 'Dataset', '02100004-0000-4000-8000-000000000004', 'bob.wilson@company.com', 'ML model training data source', NOW() - INTERVAL '10 days'),
('02200005-0000-4000-8000-000000000005', 'Dataset', '02100005-0000-4000-8000-000000000005', 'bob.wilson@company.com', 'Anomaly detection pipeline', NOW() - INTERVAL '10 days'),
('02600004-0000-4000-8000-000000000004', 'Dataset', '02100005-0000-4000-8000-000000000005', 'david.ops@example.com', 'Real-time monitoring dashboards', NOW() - INTERVAL '15 days'),
('02600005-0000-4000-8000-000000000005', 'Dataset', '02100005-0000-4000-8000-000000000005', 'eve.developer@example.com', 'IoT analytics application', NOW() - INTERVAL '10 days'),

-- Sales Analytics subscribers
('02200006-0000-4000-8000-000000000006', 'Dataset', '02100007-0000-4000-8000-000000000007', 'analyst@example.com', 'Weekly reporting', NOW() - INTERVAL '5 days'),
('02600006-0000-4000-8000-000000000006', 'Dataset', '02100007-0000-4000-8000-000000000007', 'frank.finance@example.com', 'Revenue reporting', NOW() - INTERVAL '5 days'),
('02600007-0000-4000-8000-000000000007', 'Dataset', '02100007-0000-4000-8000-000000000007', 'alice.analyst@example.com', 'Sales trend analysis', NOW() - INTERVAL '3 days')

ON CONFLICT DO NOTHING;


-- ============================================================================
-- 16. TAG NAMESPACES (type=026)
-- ============================================================================
-- Centralized tag namespaces for organizing tags across the platform

-- Note: 'default' namespace is auto-created at startup, so we use 'general' for demo general-purpose tags
INSERT INTO tag_namespaces (id, name, description, created_by, created_at, updated_at) VALUES
('02600100-0000-4000-8000-000000000001', 'general', 'General-purpose tags for common use cases', 'system@demo', NOW(), NOW()),
('02600101-0000-4000-8000-000000000002', 'governance', 'Data governance classifications and sensitivity labels', 'system@demo', NOW(), NOW()),
('02600102-0000-4000-8000-000000000003', 'technical', 'Technical metadata tags for data processing characteristics', 'system@demo', NOW(), NOW()),
('02600103-0000-4000-8000-000000000004', 'business', 'Business domain and functional area tags', 'system@demo', NOW(), NOW()),
('02600104-0000-4000-8000-000000000005', 'compliance', 'Regulatory and compliance requirement tags', 'system@demo', NOW(), NOW())

ON CONFLICT (name) DO NOTHING;


-- ============================================================================
-- 17. TAGS (type=027)
-- ============================================================================
-- Tags within each namespace for categorizing and labeling entities

INSERT INTO tags (id, name, description, possible_values, status, version, namespace_id, parent_id, created_by, created_at, updated_at) VALUES
-- General namespace tags (priority and lifecycle)
('02700001-0000-4000-8000-000000000001', 'priority-high', 'High priority item requiring immediate attention', NULL, 'active', 'v1.0', '02600100-0000-4000-8000-000000000001', NULL, 'system@demo', NOW(), NOW()),
('02700002-0000-4000-8000-000000000002', 'priority-medium', 'Medium priority item for standard processing', NULL, 'active', 'v1.0', '02600100-0000-4000-8000-000000000001', NULL, 'system@demo', NOW(), NOW()),
('02700003-0000-4000-8000-000000000003', 'priority-low', 'Low priority item for deferred handling', NULL, 'active', 'v1.0', '02600100-0000-4000-8000-000000000001', NULL, 'system@demo', NOW(), NOW()),
('02700004-0000-4000-8000-000000000004', 'deprecated', 'Marked for deprecation or removal', NULL, 'active', 'v1.0', '02600100-0000-4000-8000-000000000001', NULL, 'system@demo', NOW(), NOW()),

-- Governance namespace tags (data classification)
('02700005-0000-4000-8000-000000000005', 'pii', 'Contains Personally Identifiable Information', NULL, 'active', 'v1.0', '02600101-0000-4000-8000-000000000002', NULL, 'system@demo', NOW(), NOW()),
('02700006-0000-4000-8000-000000000006', 'confidential', 'Confidential data with restricted access', NULL, 'active', 'v1.0', '02600101-0000-4000-8000-000000000002', NULL, 'system@demo', NOW(), NOW()),
('02700007-0000-4000-8000-000000000007', 'public', 'Publicly available data with no restrictions', NULL, 'active', 'v1.0', '02600101-0000-4000-8000-000000000002', NULL, 'system@demo', NOW(), NOW()),
('02700008-0000-4000-8000-000000000008', 'internal', 'Internal use only within the organization', NULL, 'active', 'v1.0', '02600101-0000-4000-8000-000000000002', NULL, 'system@demo', NOW(), NOW()),
('02700009-0000-4000-8000-000000000009', 'restricted', 'Highly restricted data requiring special authorization', NULL, 'active', 'v1.0', '02600101-0000-4000-8000-000000000002', NULL, 'system@demo', NOW(), NOW()),

-- Technical namespace tags (processing characteristics)
('0270000a-0000-4000-8000-000000000010', 'real-time', 'Real-time or streaming data processing', NULL, 'active', 'v1.0', '02600102-0000-4000-8000-000000000003', NULL, 'system@demo', NOW(), NOW()),
('0270000b-0000-4000-8000-000000000011', 'batch', 'Batch processing data pipeline', NULL, 'active', 'v1.0', '02600102-0000-4000-8000-000000000003', NULL, 'system@demo', NOW(), NOW()),
('0270000c-0000-4000-8000-000000000012', 'streaming', 'Streaming data source or sink', NULL, 'active', 'v1.0', '02600102-0000-4000-8000-000000000003', NULL, 'system@demo', NOW(), NOW()),
('0270000d-0000-4000-8000-000000000013', 'delta-table', 'Stored as Delta Lake table format', NULL, 'active', 'v1.0', '02600102-0000-4000-8000-000000000003', NULL, 'system@demo', NOW(), NOW()),
('0270000e-0000-4000-8000-000000000014', 'archived', 'Archived or cold storage data', NULL, 'active', 'v1.0', '02600102-0000-4000-8000-000000000003', NULL, 'system@demo', NOW(), NOW()),

-- Business namespace tags (functional areas)
('0270000f-0000-4000-8000-000000000015', 'customer-facing', 'Data used for customer-facing applications', NULL, 'active', 'v1.0', '02600103-0000-4000-8000-000000000004', NULL, 'system@demo', NOW(), NOW()),
('02700010-0000-4000-8000-000000000016', 'internal-ops', 'Data for internal operations and processes', NULL, 'active', 'v1.0', '02600103-0000-4000-8000-000000000004', NULL, 'system@demo', NOW(), NOW()),
('02700011-0000-4000-8000-000000000017', 'analytics', 'Data primarily used for analytics purposes', NULL, 'active', 'v1.0', '02600103-0000-4000-8000-000000000004', NULL, 'system@demo', NOW(), NOW()),
('02700012-0000-4000-8000-000000000018', 'reporting', 'Data used for business reporting', NULL, 'active', 'v1.0', '02600103-0000-4000-8000-000000000004', NULL, 'system@demo', NOW(), NOW()),

-- Compliance namespace tags (regulatory requirements)
('02700013-0000-4000-8000-000000000019', 'gdpr', 'Subject to GDPR requirements', NULL, 'active', 'v1.0', '02600104-0000-4000-8000-000000000005', NULL, 'system@demo', NOW(), NOW()),
('02700014-0000-4000-8000-000000000020', 'ccpa', 'Subject to CCPA requirements', NULL, 'active', 'v1.0', '02600104-0000-4000-8000-000000000005', NULL, 'system@demo', NOW(), NOW()),
('02700015-0000-4000-8000-000000000021', 'sox', 'Subject to SOX compliance', NULL, 'active', 'v1.0', '02600104-0000-4000-8000-000000000005', NULL, 'system@demo', NOW(), NOW()),
('02700016-0000-4000-8000-000000000022', 'hipaa', 'Subject to HIPAA requirements', NULL, 'active', 'v1.0', '02600104-0000-4000-8000-000000000005', NULL, 'system@demo', NOW(), NOW()),
('02700017-0000-4000-8000-000000000023', 'pci-dss', 'Subject to PCI-DSS requirements', NULL, 'active', 'v1.0', '02600104-0000-4000-8000-000000000005', NULL, 'system@demo', NOW(), NOW())

ON CONFLICT DO NOTHING;


-- ============================================================================
-- 18. TAG NAMESPACE PERMISSIONS (type=028)
-- ============================================================================
-- Access control for tag namespaces by group

INSERT INTO tag_namespace_permissions (id, namespace_id, group_id, access_level, created_by, created_at, updated_at) VALUES
-- General namespace permissions (everyone can read, stewards can write)
('02800001-0000-4000-8000-000000000001', '02600100-0000-4000-8000-000000000001', 'data-engineers', 'read_write', 'system@demo', NOW(), NOW()),
('02800002-0000-4000-8000-000000000002', '02600100-0000-4000-8000-000000000001', 'analysts', 'read_only', 'system@demo', NOW(), NOW()),
('02800003-0000-4000-8000-000000000003', '02600100-0000-4000-8000-000000000001', 'data-stewards', 'admin', 'system@demo', NOW(), NOW()),
('02800004-0000-4000-8000-000000000004', '02600100-0000-4000-8000-000000000001', 'data-scientists', 'read_write', 'system@demo', NOW(), NOW()),

-- Governance namespace permissions (stewards have full control)
('02800005-0000-4000-8000-000000000005', '02600101-0000-4000-8000-000000000002', 'data-stewards', 'admin', 'system@demo', NOW(), NOW()),
('02800006-0000-4000-8000-000000000006', '02600101-0000-4000-8000-000000000002', 'data-engineers', 'read_only', 'system@demo', NOW(), NOW()),
('02800007-0000-4000-8000-000000000007', '02600101-0000-4000-8000-000000000002', 'analysts', 'read_only', 'system@demo', NOW(), NOW()),

-- Technical namespace permissions (engineers can write)
('02800008-0000-4000-8000-000000000008', '02600102-0000-4000-8000-000000000003', 'data-engineers', 'admin', 'system@demo', NOW(), NOW()),
('02800009-0000-4000-8000-000000000009', '02600102-0000-4000-8000-000000000003', 'data-scientists', 'read_write', 'system@demo', NOW(), NOW()),
('0280000a-0000-4000-8000-000000000010', '02600102-0000-4000-8000-000000000003', 'analysts', 'read_only', 'system@demo', NOW(), NOW()),

-- Business namespace permissions (analysts have more access)
('0280000b-0000-4000-8000-000000000011', '02600103-0000-4000-8000-000000000004', 'analysts', 'read_write', 'system@demo', NOW(), NOW()),
('0280000c-0000-4000-8000-000000000012', '02600103-0000-4000-8000-000000000004', 'data-stewards', 'admin', 'system@demo', NOW(), NOW()),
('0280000d-0000-4000-8000-000000000013', '02600103-0000-4000-8000-000000000004', 'data-engineers', 'read_only', 'system@demo', NOW(), NOW()),

-- Compliance namespace permissions (stewards only)
('0280000e-0000-4000-8000-000000000014', '02600104-0000-4000-8000-000000000005', 'data-stewards', 'admin', 'system@demo', NOW(), NOW()),
('0280000f-0000-4000-8000-000000000015', '02600104-0000-4000-8000-000000000005', 'data-engineers', 'read_only', 'system@demo', NOW(), NOW()),
('02800010-0000-4000-8000-000000000016', '02600104-0000-4000-8000-000000000005', 'analysts', 'read_only', 'system@demo', NOW(), NOW())

ON CONFLICT (namespace_id, group_id) DO NOTHING;


-- ============================================================================
-- 19. ENTITY TAG ASSOCIATIONS (type=029)
-- ============================================================================
-- Links tags to entities (data products, contracts, datasets)

INSERT INTO entity_tag_associations (id, tag_id, entity_id, entity_type, assigned_value, assigned_by, assigned_at) VALUES
-- Data Product tags
-- POS Transaction Stream (00700001) - real-time streaming product
('02900001-0000-4000-8000-000000000001', '0270000a-0000-4000-8000-000000000010', '00700001-0000-4000-8000-000000000001', 'data_product', NULL, 'system@demo', NOW()),
('02900002-0000-4000-8000-000000000002', '0270000c-0000-4000-8000-000000000012', '00700001-0000-4000-8000-000000000001', 'data_product', NULL, 'system@demo', NOW()),
('02900003-0000-4000-8000-000000000003', '02700001-0000-4000-8000-000000000001', '00700001-0000-4000-8000-000000000001', 'data_product', NULL, 'system@demo', NOW()),

-- Prepared Sales Transactions (00700002) - batch analytics product with PII
('02900004-0000-4000-8000-000000000004', '0270000b-0000-4000-8000-000000000011', '00700002-0000-4000-8000-000000000002', 'data_product', NULL, 'system@demo', NOW()),
('02900005-0000-4000-8000-000000000005', '02700005-0000-4000-8000-000000000005', '00700002-0000-4000-8000-000000000002', 'data_product', NULL, 'system@demo', NOW()),
('02900006-0000-4000-8000-000000000006', '02700011-0000-4000-8000-000000000017', '00700002-0000-4000-8000-000000000002', 'data_product', NULL, 'system@demo', NOW()),

-- Customer Marketing Recommendations (00700006) - customer-facing with GDPR
('02900007-0000-4000-8000-000000000007', '0270000f-0000-4000-8000-000000000015', '00700006-0000-4000-8000-000000000006', 'data_product', NULL, 'system@demo', NOW()),
('02900008-0000-4000-8000-000000000008', '02700005-0000-4000-8000-000000000005', '00700006-0000-4000-8000-000000000006', 'data_product', NULL, 'system@demo', NOW()),
('02900009-0000-4000-8000-000000000009', '02700013-0000-4000-8000-000000000019', '00700006-0000-4000-8000-000000000006', 'data_product', NULL, 'system@demo', NOW()),

-- Data Contract tags
-- Customer Data Contract (00400001) - PII, confidential, GDPR
('0290000a-0000-4000-8000-000000000010', '02700005-0000-4000-8000-000000000005', '00400001-0000-4000-8000-000000000001', 'data_contract', NULL, 'system@demo', NOW()),
('0290000b-0000-4000-8000-000000000011', '02700006-0000-4000-8000-000000000006', '00400001-0000-4000-8000-000000000001', 'data_contract', NULL, 'system@demo', NOW()),
('0290000c-0000-4000-8000-000000000012', '02700013-0000-4000-8000-000000000019', '00400001-0000-4000-8000-000000000001', 'data_contract', NULL, 'system@demo', NOW()),
('0290000d-0000-4000-8000-000000000013', '02700001-0000-4000-8000-000000000001', '00400001-0000-4000-8000-000000000001', 'data_contract', NULL, 'system@demo', NOW()),

-- Product Catalog Contract (00400002) - internal, deprecated
('0290000e-0000-4000-8000-000000000014', '02700008-0000-4000-8000-000000000008', '00400002-0000-4000-8000-000000000002', 'data_contract', NULL, 'system@demo', NOW()),
('0290000f-0000-4000-8000-000000000015', '02700004-0000-4000-8000-000000000004', '00400002-0000-4000-8000-000000000002', 'data_contract', NULL, 'system@demo', NOW()),

-- IoT Device Data Contract (00400004) - real-time, technical
('02900010-0000-4000-8000-000000000016', '0270000a-0000-4000-8000-000000000010', '00400004-0000-4000-8000-000000000004', 'data_contract', NULL, 'system@demo', NOW()),
('02900011-0000-4000-8000-000000000017', '02700008-0000-4000-8000-000000000008', '00400004-0000-4000-8000-000000000004', 'data_contract', NULL, 'system@demo', NOW()),

-- Financial Transactions Contract (00400006) - SOX compliance
('02900012-0000-4000-8000-000000000018', '02700006-0000-4000-8000-000000000006', '00400006-0000-4000-8000-000000000006', 'data_contract', NULL, 'system@demo', NOW()),
('02900013-0000-4000-8000-000000000019', '02700015-0000-4000-8000-000000000021', '00400006-0000-4000-8000-000000000006', 'data_contract', NULL, 'system@demo', NOW()),
('02900014-0000-4000-8000-000000000020', '02700009-0000-4000-8000-000000000009', '00400006-0000-4000-8000-000000000006', 'data_contract', NULL, 'system@demo', NOW()),

-- Dataset tags (entity_type='Dataset' — asset-backed)
-- Customer Master - Production (02100001) - PII, GDPR, delta-table
('02900015-0000-4000-8000-000000000021', '02700005-0000-4000-8000-000000000005', '02100001-0000-4000-8000-000000000001', 'Dataset', NULL, 'system@demo', NOW()),
('02900016-0000-4000-8000-000000000022', '02700013-0000-4000-8000-000000000019', '02100001-0000-4000-8000-000000000001', 'Dataset', NULL, 'system@demo', NOW()),
('02900017-0000-4000-8000-000000000023', '0270000d-0000-4000-8000-000000000013', '02100001-0000-4000-8000-000000000001', 'Dataset', NULL, 'system@demo', NOW()),
('02900018-0000-4000-8000-000000000024', '02700001-0000-4000-8000-000000000001', '02100001-0000-4000-8000-000000000001', 'Dataset', NULL, 'system@demo', NOW()),

-- IoT Telemetry Stream (02100005) - real-time, streaming
('02900019-0000-4000-8000-000000000025', '0270000a-0000-4000-8000-000000000010', '02100005-0000-4000-8000-000000000005', 'Dataset', NULL, 'system@demo', NOW()),
('0290001a-0000-4000-8000-000000000026', '0270000c-0000-4000-8000-000000000012', '02100005-0000-4000-8000-000000000005', 'Dataset', NULL, 'system@demo', NOW()),
('0290001b-0000-4000-8000-000000000027', '0270000d-0000-4000-8000-000000000013', '02100005-0000-4000-8000-000000000005', 'Dataset', NULL, 'system@demo', NOW()),

-- Sales Analytics Summary (02100007) - analytics, reporting, batch
('0290001c-0000-4000-8000-000000000028', '02700011-0000-4000-8000-000000000017', '02100007-0000-4000-8000-000000000007', 'Dataset', NULL, 'system@demo', NOW()),
('0290001d-0000-4000-8000-000000000029', '02700012-0000-4000-8000-000000000018', '02100007-0000-4000-8000-000000000007', 'Dataset', NULL, 'system@demo', NOW()),
('0290001e-0000-4000-8000-000000000030', '0270000b-0000-4000-8000-000000000011', '02100007-0000-4000-8000-000000000007', 'Dataset', NULL, 'system@demo', NOW()),

-- Inventory Levels (02100008) - deprecated, archived
('0290001f-0000-4000-8000-000000000031', '02700004-0000-4000-8000-000000000004', '02100008-0000-4000-8000-000000000008', 'Dataset', NULL, 'system@demo', NOW()),
('02900020-0000-4000-8000-000000000032', '0270000e-0000-4000-8000-000000000014', '02100008-0000-4000-8000-000000000008', 'Dataset', NULL, 'system@demo', NOW()),

-- Dataset Instance tags (imported from Unity Catalog)
-- Customer Master Production - Main Table (02500001) - delta, partitioned
('02900021-0000-4000-8000-000000000033', '0270000d-0000-4000-8000-000000000013', '02500001-0000-4000-8000-000000000001', 'dataset_instance', NULL, 'system@demo', NOW()),
('02900022-0000-4000-8000-000000000034', '02700010-0000-4000-8000-000000000016', '02500001-0000-4000-8000-000000000001', 'dataset_instance', NULL, 'system@demo', NOW()),

-- Customer Addresses Dimension (0250000a) - delta
('02900023-0000-4000-8000-000000000035', '0270000d-0000-4000-8000-000000000013', '0250000a-0000-4000-8000-000000000010', 'dataset_instance', NULL, 'system@demo', NOW()),

-- IoT Device Registry - Main Table (02500005) - delta, partitioned
('02900024-0000-4000-8000-000000000036', '0270000d-0000-4000-8000-000000000013', '02500005-0000-4000-8000-000000000005', 'dataset_instance', NULL, 'system@demo', NOW()),
('02900025-0000-4000-8000-000000000037', '02700010-0000-4000-8000-000000000016', '02500005-0000-4000-8000-000000000005', 'dataset_instance', NULL, 'system@demo', NOW()),

-- IoT Device Types Dimension (0250000c) - delta
('02900026-0000-4000-8000-000000000038', '0270000d-0000-4000-8000-000000000013', '0250000c-0000-4000-8000-000000000012', 'dataset_instance', NULL, 'system@demo', NOW()),

-- IoT Raw Device Staging (0250000d) - staging table
('02900027-0000-4000-8000-000000000039', '02700008-0000-4000-8000-000000000008', '0250000d-0000-4000-8000-000000000013', 'dataset_instance', NULL, 'system@demo', NOW()),

-- IoT Telemetry Main (02500007) - streaming, real-time
('02900028-0000-4000-8000-000000000040', '0270000a-0000-4000-8000-000000000010', '02500007-0000-4000-8000-000000000007', 'dataset_instance', NULL, 'system@demo', NOW()),
('02900029-0000-4000-8000-000000000041', '0270000c-0000-4000-8000-000000000012', '02500007-0000-4000-8000-000000000007', 'dataset_instance', NULL, 'system@demo', NOW())

ON CONFLICT (tag_id, entity_id, entity_type) DO NOTHING;


-- ============================================================================
-- 20. PROCESS WORKFLOWS (type=02a)
-- ============================================================================
-- Pre-creation validation workflows using policy_check steps that reference
-- the compliance policies defined above (01100001-01100005)

INSERT INTO process_workflows (id, name, description, trigger_config, scope_config, is_active, is_default, version, created_by, updated_by, created_at, updated_at) VALUES
-- Pre-creation compliance validation for catalogs/schemas/tables
('02a00001-0000-4000-8000-000000000001', 'Pre-Creation Compliance Validation', 'Validates naming conventions before asset creation. Blocks creation if validation fails.', 
'{"type": "before_create", "entity_types": ["catalog", "schema", "table"]}',
'{"type": "all"}',
true, true, 1, 'system@demo', 'system@demo', NOW(), NOW()),

-- Contract purpose validation on contract updates. Shipped disabled: its policy check
-- cannot pass inside a workflow (#1149).
('02a00002-0000-4000-8000-000000000002', 'Contract Purpose Gate', 'Checks that active data contracts describe their purpose (policy Contract Purpose Described) before contract updates. Disabled until #1149 is fixed.', 
'{"type": "before_update", "entity_types": ["data_contract"]}',
'{"type": "all"}',
false, true, 1, 'system@demo', 'system@demo', NOW(), NOW()),

-- Security compliance workflow for sensitive data
('02a00003-0000-4000-8000-000000000003', 'PII Data Security Check', 'Validates that PII data products are tagged gdpr and confidential data contracts are tagged restricted.', 
'{"type": "on_create", "entity_types": ["data_product", "data_contract"]}',
'{"type": "all"}',
true, true, 1, 'system@demo', 'system@demo', NOW(), NOW()),

-- Contract lifecycle monitoring workflow
('02a00004-0000-4000-8000-000000000004', 'Contract Lifecycle Monitor', 'Checks daily that no data contract is deprecated or retired and notifies the owner when one is.', 
'{"type": "scheduled", "schedule": "0 0 6 * * ?"}',
'{"type": "all"}',
false, false, 1, 'system@demo', 'system@demo', NOW(), NOW()),

-- Full governance workflow with multiple checks
('02a00005-0000-4000-8000-000000000005', 'Full Governance Pre-Check', 'Comprehensive pre-creation validation including naming, GDPR controls for PII products, and restricted access for confidential contracts.', 
'{"type": "before_create", "entity_types": ["table"]}',
'{"type": "project", "ids": ["00300001-0000-4000-8000-000000000001"]}',
true, false, 1, 'system@demo', 'system@demo', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 20b. WORKFLOW STEPS (type=02b)
-- ============================================================================
-- Steps reference compliance policies by ID using the policy_check step type

INSERT INTO workflow_steps (id, workflow_id, step_id, name, step_type, config, on_pass, on_fail, "order", position, created_at, updated_at) VALUES
-- Pre-Creation Compliance Validation workflow steps (02a00001)
-- Uses policy 01100001 (Naming Conventions)
('02b00001-0000-4000-8000-000000000001', '02a00001-0000-4000-8000-000000000001', 'check-naming', 'Check Naming Conventions', 'policy_check', 
'{"policy_id": "01100001-0000-4000-8000-000000000001"}',
'naming-pass', 'naming-fail', 1, '{"x": 250, "y": 150}', NOW(), NOW()),

('02b00002-0000-4000-8000-000000000002', '02a00001-0000-4000-8000-000000000001', 'naming-pass', 'Naming Valid', 'pass', 
'{}',
NULL, NULL, 2, '{"x": 150, "y": 300}', NOW(), NOW()),

('02b00003-0000-4000-8000-000000000003', '02a00001-0000-4000-8000-000000000001', 'naming-fail', 'Naming Invalid', 'fail', 
'{"message": "Asset name does not follow naming conventions"}',
NULL, NULL, 3, '{"x": 350, "y": 300}', NOW(), NOW()),

-- Contract Purpose Gate workflow steps (02a00002)
-- Uses policy 01100003 (Contract Purpose Described)
('02b00004-0000-4000-8000-000000000004', '02a00002-0000-4000-8000-000000000002', 'check-quality', 'Check Contract Purpose', 'policy_check', 
'{"policy_id": "01100003-0000-4000-8000-000000000003"}',
'quality-pass', 'quality-fail', 1, '{"x": 250, "y": 150}', NOW(), NOW()),

('02b00005-0000-4000-8000-000000000005', '02a00002-0000-4000-8000-000000000002', 'quality-pass', 'Purpose Check Passed', 'pass', 
'{}',
NULL, NULL, 2, '{"x": 150, "y": 300}', NOW(), NOW()),

('02b00006-0000-4000-8000-000000000006', '02a00002-0000-4000-8000-000000000002', 'quality-fail', 'Purpose Check Failed', 'notification', 
'{"recipients": "owner", "template": "validation_failed"}',
NULL, NULL, 3, '{"x": 350, "y": 300}', NOW(), NOW()),

-- PII Data Security Check workflow steps (02a00003)
-- Uses policies 01100002 (PII Products Under GDPR Controls) and 01100004 (Confidential Contracts Restricted)
('02b00007-0000-4000-8000-000000000007', '02a00003-0000-4000-8000-000000000003', 'check-pii', 'Check PII Products Under GDPR', 'policy_check', 
'{"policy_id": "01100002-0000-4000-8000-000000000002"}',
'check-access', 'notify-pii-fail', 1, '{"x": 250, "y": 100}', NOW(), NOW()),

('02b00008-0000-4000-8000-000000000008', '02a00003-0000-4000-8000-000000000003', 'check-access', 'Check Confidential Contracts Restricted', 'policy_check', 
'{"policy_id": "01100004-0000-4000-8000-000000000004"}',
'security-pass', 'notify-access-fail', 2, '{"x": 250, "y": 220}', NOW(), NOW()),

('02b00009-0000-4000-8000-000000000009', '02a00003-0000-4000-8000-000000000003', 'security-pass', 'Security Validated', 'pass', 
'{}',
NULL, NULL, 3, '{"x": 150, "y": 340}', NOW(), NOW()),

('02b0000a-0000-4000-8000-000000000010', '02a00003-0000-4000-8000-000000000003', 'notify-pii-fail', 'Notify PII Product Without GDPR', 'notification', 
'{"recipients": "domain_owners", "template": "validation_failed"}',
NULL, NULL, 4, '{"x": 350, "y": 340}', NOW(), NOW()),

('02b0000b-0000-4000-8000-000000000011', '02a00003-0000-4000-8000-000000000003', 'notify-access-fail', 'Notify Unrestricted Confidential Contract', 'notification', 
'{"recipients": "domain_owners", "template": "validation_failed"}',
NULL, NULL, 5, '{"x": 450, "y": 340}', NOW(), NOW()),

-- Contract Lifecycle Monitor workflow steps (02a00004)
-- Uses policy 01100005 (No Deprecated or Retired Contracts)
('02b0000c-0000-4000-8000-000000000012', '02a00004-0000-4000-8000-000000000004', 'check-freshness', 'Check Contract Lifecycle', 'policy_check', 
'{"policy_id": "01100005-0000-4000-8000-000000000005"}',
'freshness-ok', 'freshness-stale', 1, '{"x": 250, "y": 150}', NOW(), NOW()),

('02b0000d-0000-4000-8000-000000000013', '02a00004-0000-4000-8000-000000000004', 'freshness-ok', 'No Deprecated or Retired Contracts', 'pass', 
'{}',
NULL, NULL, 2, '{"x": 150, "y": 300}', NOW(), NOW()),

('02b0000e-0000-4000-8000-000000000014', '02a00004-0000-4000-8000-000000000004', 'freshness-stale', 'Notify Deprecated or Retired Contract', 'notification', 
'{"recipients": "owner", "template": "validation_failed"}',
NULL, NULL, 3, '{"x": 350, "y": 300}', NOW(), NOW()),

-- Full Governance Pre-Check workflow steps (02a00005)
-- Uses multiple policies: Naming (01100001), PII (01100002), Access (01100004)
('02b0000f-0000-4000-8000-000000000015', '02a00005-0000-4000-8000-000000000005', 'step-naming', 'Check Naming', 'policy_check', 
'{"policy_id": "01100001-0000-4000-8000-000000000001"}',
'step-pii', 'fail-naming', 1, '{"x": 250, "y": 80}', NOW(), NOW()),

('02b00010-0000-4000-8000-000000000016', '02a00005-0000-4000-8000-000000000005', 'step-pii', 'Check PII Products Under GDPR', 'policy_check', 
'{"policy_id": "01100002-0000-4000-8000-000000000002"}',
'step-access', 'fail-pii', 2, '{"x": 250, "y": 180}', NOW(), NOW()),

('02b00011-0000-4000-8000-000000000017', '02a00005-0000-4000-8000-000000000005', 'step-access', 'Check Confidential Contracts Restricted', 'policy_check', 
'{"policy_id": "01100004-0000-4000-8000-000000000004"}',
'all-passed', 'fail-access', 3, '{"x": 250, "y": 280}', NOW(), NOW()),

('02b00012-0000-4000-8000-000000000018', '02a00005-0000-4000-8000-000000000005', 'all-passed', 'All Checks Passed', 'pass', 
'{}',
NULL, NULL, 4, '{"x": 150, "y": 400}', NOW(), NOW()),

('02b00013-0000-4000-8000-000000000019', '02a00005-0000-4000-8000-000000000005', 'fail-naming', 'Naming Failed', 'fail', 
'{"message": "Asset does not follow naming conventions"}',
NULL, NULL, 5, '{"x": 400, "y": 130}', NOW(), NOW()),

('02b00014-0000-4000-8000-000000000020', '02a00005-0000-4000-8000-000000000005', 'fail-pii', 'GDPR Check Failed', 'fail', 
'{"message": "PII data products must be tagged gdpr"}',
NULL, NULL, 6, '{"x": 400, "y": 230}', NOW(), NOW()),

('02b00015-0000-4000-8000-000000000021', '02a00005-0000-4000-8000-000000000005', 'fail-access', 'Restricted Access Check Failed', 'fail', 
'{"message": "Confidential data contracts must be tagged restricted"}',
NULL, NULL, 7, '{"x": 400, "y": 330}', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;

-- Installs that loaded an earlier version of this preset keep their workflow rows
-- (ON CONFLICT DO NOTHING above). Rename those in place, but only the texts that
-- still have their shipped value, so a workflow or step an admin renamed is left alone.
UPDATE process_workflows SET name = CASE
  WHEN id = '02a00002-0000-4000-8000-000000000002' AND name = 'Data Quality Gate' THEN 'Contract Purpose Gate'
  WHEN id = '02a00004-0000-4000-8000-000000000004' AND name = 'Data Freshness Monitor' THEN 'Contract Lifecycle Monitor'
  ELSE name END
WHERE id IN ('02a00002-0000-4000-8000-000000000002', '02a00004-0000-4000-8000-000000000004');

UPDATE process_workflows SET description = CASE
  WHEN id = '02a00002-0000-4000-8000-000000000002' AND description = 'Ensures data quality thresholds are met before allowing dataset updates.' THEN 'Checks that active data contracts describe their purpose (policy Contract Purpose Described) before contract updates. Disabled until #1149 is fixed.'
  WHEN id = '02a00002-0000-4000-8000-000000000002' AND description = 'Checks that active data contracts describe their purpose (policy Contract Purpose Described) before dataset updates. Disabled until #1149 is fixed.' THEN 'Checks that active data contracts describe their purpose (policy Contract Purpose Described) before contract updates. Disabled until #1149 is fixed.'
  WHEN id = '02a00003-0000-4000-8000-000000000003' AND description = 'Validates PII encryption and access controls for sensitive data products.' THEN 'Validates that PII data products are tagged gdpr and confidential data contracts are tagged restricted.'
  WHEN id = '02a00004-0000-4000-8000-000000000004' AND description = 'Monitors data freshness and notifies stakeholders when data becomes stale.' THEN 'Checks daily that no data contract is deprecated or retired and notifies the owner when one is.'
  WHEN id = '02a00005-0000-4000-8000-000000000005' AND description = 'Comprehensive pre-creation validation including naming, access control, and PII checks.' THEN 'Comprehensive pre-creation validation including naming, GDPR controls for PII products, and restricted access for confidential contracts.'
  ELSE description END
WHERE id IN ('02a00002-0000-4000-8000-000000000002', '02a00003-0000-4000-8000-000000000003', '02a00004-0000-4000-8000-000000000004', '02a00005-0000-4000-8000-000000000005');

-- Disable the Contract Purpose Gate in installs that still hold the shipped gate: its
-- trigger (before_update on dataset) never fires. A row an admin renamed, re-triggered or
-- already deactivated is left alone.
UPDATE process_workflows SET is_active = false
WHERE id = '02a00002-0000-4000-8000-000000000002'
  AND name IN ('Data Quality Gate', 'Contract Purpose Gate')
  AND trigger_config = '{"type": "before_update", "entity_types": ["dataset"]}'
  AND is_active = true;

-- Earlier installs hold triggers on entity types no code fires a workflow for: "view" (no
-- before_create site) and the removed "dataset". Only a row whose trigger still has its
-- shipped value is changed, so a trigger an admin edited is left alone. The Contract
-- Purpose Gate is deactivated above first, so it moves to data contracts inactive.
UPDATE process_workflows
SET trigger_config = '{"type": "before_create", "entity_types": ["catalog", "schema", "table"]}'
WHERE id = '02a00001-0000-4000-8000-000000000001'
  AND trigger_config = '{"type": "before_create", "entity_types": ["catalog", "schema", "table", "view"]}';

UPDATE process_workflows
SET trigger_config = '{"type": "before_update", "entity_types": ["data_contract"]}'
WHERE id = '02a00002-0000-4000-8000-000000000002'
  AND name IN ('Data Quality Gate', 'Contract Purpose Gate')
  AND trigger_config = '{"type": "before_update", "entity_types": ["dataset"]}'
  AND is_active = false;

UPDATE process_workflows
SET trigger_config = '{"type": "before_create", "entity_types": ["table"]}'
WHERE id = '02a00005-0000-4000-8000-000000000005'
  AND trigger_config = '{"type": "before_create", "entity_types": ["table", "view"]}';

UPDATE workflow_steps SET name = CASE
  WHEN id = '02b00004-0000-4000-8000-000000000004' AND name = 'Check Data Quality' THEN 'Check Contract Purpose'
  WHEN id = '02b00005-0000-4000-8000-000000000005' AND name = 'Quality Check Passed' THEN 'Purpose Check Passed'
  WHEN id = '02b00006-0000-4000-8000-000000000006' AND name = 'Quality Check Failed' THEN 'Purpose Check Failed'
  WHEN id = '02b00007-0000-4000-8000-000000000007' AND name = 'Check PII Encryption' THEN 'Check PII Products Under GDPR'
  WHEN id = '02b00008-0000-4000-8000-000000000008' AND name = 'Check Access Control' THEN 'Check Confidential Contracts Restricted'
  WHEN id = '02b0000a-0000-4000-8000-000000000010' AND name = 'Notify PII Failure' THEN 'Notify PII Product Without GDPR'
  WHEN id = '02b0000b-0000-4000-8000-000000000011' AND name = 'Notify Access Failure' THEN 'Notify Unrestricted Confidential Contract'
  WHEN id = '02b0000c-0000-4000-8000-000000000012' AND name = 'Check Data Freshness' THEN 'Check Contract Lifecycle'
  WHEN id = '02b0000d-0000-4000-8000-000000000013' AND name = 'Data is Fresh' THEN 'No Deprecated or Retired Contracts'
  WHEN id = '02b0000e-0000-4000-8000-000000000014' AND name = 'Notify Stale Data' THEN 'Notify Deprecated or Retired Contract'
  WHEN id = '02b00010-0000-4000-8000-000000000016' AND name = 'Check PII Encryption' THEN 'Check PII Products Under GDPR'
  WHEN id = '02b00011-0000-4000-8000-000000000017' AND name = 'Check Access Control' THEN 'Check Confidential Contracts Restricted'
  WHEN id = '02b00014-0000-4000-8000-000000000020' AND name = 'PII Check Failed' THEN 'GDPR Check Failed'
  WHEN id = '02b00015-0000-4000-8000-000000000021' AND name = 'Access Check Failed' THEN 'Restricted Access Check Failed'
  ELSE name END
WHERE id IN ('02b00004-0000-4000-8000-000000000004', '02b00005-0000-4000-8000-000000000005', '02b00006-0000-4000-8000-000000000006', '02b00007-0000-4000-8000-000000000007', '02b00008-0000-4000-8000-000000000008', '02b0000a-0000-4000-8000-000000000010', '02b0000b-0000-4000-8000-000000000011', '02b0000c-0000-4000-8000-000000000012', '02b0000d-0000-4000-8000-000000000013', '02b0000e-0000-4000-8000-000000000014', '02b00010-0000-4000-8000-000000000016', '02b00011-0000-4000-8000-000000000017', '02b00014-0000-4000-8000-000000000020', '02b00015-0000-4000-8000-000000000021');

UPDATE workflow_steps SET config = CASE
  WHEN id = '02b00014-0000-4000-8000-000000000020' AND config = '{"message": "PII data must be encrypted"}' THEN '{"message": "PII data products must be tagged gdpr"}'
  WHEN id = '02b00015-0000-4000-8000-000000000021' AND config = '{"message": "Access controls must be properly configured"}' THEN '{"message": "Confidential data contracts must be tagged restricted"}'
  ELSE config END
WHERE id IN ('02b00014-0000-4000-8000-000000000020', '02b00015-0000-4000-8000-000000000021');


-- ============================================================================
-- 20c. REQUEST-BASED WORKFLOWS (type=02d)
-- ============================================================================
-- Workflows that handle request triggers (on_request_review, on_request_access, etc.)
-- These demonstrate the new request/approval workflow pattern.

INSERT INTO process_workflows (id, name, description, trigger_config, scope_config, is_active, is_default, version, created_by, updated_by, created_at, updated_at) VALUES
-- Contract Review Request with Multi-Level Approval
('02d00001-0000-4000-8000-000000000001', 'Contract Review - Multi-Level Approval', 
'Advanced contract review workflow with validation, steward approval, and domain owner sign-off.', 
'{"type": "on_request_review", "entity_types": ["data_contract"]}',
'{"type": "all"}',
true, false, 1, 'system@demo', 'system@demo', NOW(), NOW()),

-- Access Request with Policy Check
('02d00002-0000-4000-8000-000000000002', 'Access Request with Compliance Check', 
'Access grant workflow that validates compliance policies before approval.', 
'{"type": "on_request_access", "entity_types": ["access_grant"]}',
'{"type": "all"}',
true, false, 1, 'system@demo', 'system@demo', NOW(), NOW()),

-- Data Product Publish with Delivery
('02d00003-0000-4000-8000-000000000003', 'Product Publish with Delivery', 
'Data product status change workflow that triggers delivery on approval.', 
'{"type": "on_request_status_change", "entity_types": ["data_product"], "from_status": "under_review", "to_status": "active"}',
'{"type": "all"}',
false, false, 1, 'system@demo', 'system@demo', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 20d. REQUEST WORKFLOW STEPS (type=02e)
-- ============================================================================

INSERT INTO workflow_steps (id, workflow_id, step_id, name, step_type, config, on_pass, on_fail, "order", position, created_at, updated_at) VALUES
-- Contract Review - Multi-Level Approval (02d00001)
('02e00001-0000-4000-8000-000000000001', '02d00001-0000-4000-8000-000000000001', 'notify-receipt', 'Confirm Request Received', 'notification',
'{"recipients": "requester", "template": "request_submitted", "custom_message": "Your data contract review request has been submitted. It will go through a multi-level approval process."}',
'validate-schema', NULL, 1, '{"x": 250, "y": 50}', NOW(), NOW()),

('02e00002-0000-4000-8000-000000000002', '02d00001-0000-4000-8000-000000000001', 'validate-schema', 'Validate Schema Completeness', 'validation',
'{"rule": "MATCH (obj:Object) ASSERT LENGTH(obj.schema) > 10 ON_FAIL FAIL ''Schema must be defined''"}',
'steward-approval', 'fail-validation', 2, '{"x": 250, "y": 150}', NOW(), NOW()),

('02e00003-0000-4000-8000-000000000003', '02d00001-0000-4000-8000-000000000001', 'steward-approval', 'Data Steward Approval', 'approval',
'{"approvers": "DataSteward", "timeout_days": 5, "require_all": false}',
'domain-approval', 'notify-steward-reject', 3, '{"x": 250, "y": 250}', NOW(), NOW()),

('02e00004-0000-4000-8000-000000000004', '02d00001-0000-4000-8000-000000000001', 'domain-approval', 'Domain Owner Sign-off', 'approval',
'{"approvers": "DomainOwner", "timeout_days": 3, "require_all": false}',
'notify-approved', 'notify-domain-reject', 4, '{"x": 250, "y": 350}', NOW(), NOW()),

('02e00005-0000-4000-8000-000000000005', '02d00001-0000-4000-8000-000000000001', 'notify-approved', 'Notify Full Approval', 'notification',
'{"recipients": "requester", "template": "request_approved", "custom_message": "Your data contract has been approved by both the data steward and domain owner."}',
'success', NULL, 5, '{"x": 250, "y": 450}', NOW(), NOW()),

('02e00006-0000-4000-8000-000000000006', '02d00001-0000-4000-8000-000000000001', 'notify-steward-reject', 'Notify Steward Rejection', 'notification',
'{"recipients": "requester", "template": "request_rejected", "custom_message": "Your data contract was not approved by the data steward. Please review their feedback."}',
'fail-rejected', NULL, 6, '{"x": 100, "y": 350}', NOW(), NOW()),

('02e00007-0000-4000-8000-000000000007', '02d00001-0000-4000-8000-000000000001', 'notify-domain-reject', 'Notify Domain Rejection', 'notification',
'{"recipients": "requester", "template": "request_rejected", "custom_message": "Your data contract was approved by the steward but rejected by the domain owner."}',
'fail-rejected', NULL, 7, '{"x": 400, "y": 400}', NOW(), NOW()),

('02e00008-0000-4000-8000-000000000008', '02d00001-0000-4000-8000-000000000001', 'fail-validation', 'Schema Validation Failed', 'fail',
'{"message": "Contract schema validation failed"}',
NULL, NULL, 8, '{"x": 400, "y": 200}', NOW(), NOW()),

('02e00009-0000-4000-8000-000000000009', '02d00001-0000-4000-8000-000000000001', 'success', 'Contract Approved', 'pass',
'{}',
NULL, NULL, 9, '{"x": 250, "y": 550}', NOW(), NOW()),

('02e0000a-0000-4000-8000-000000000010', '02d00001-0000-4000-8000-000000000001', 'fail-rejected', 'Contract Rejected', 'fail',
'{"message": "Contract review was rejected"}',
NULL, NULL, 10, '{"x": 100, "y": 450}', NOW(), NOW()),

-- Access Request with Compliance Check (02d00002)
('02e0000b-0000-4000-8000-000000000011', '02d00002-0000-4000-8000-000000000002', 'notify-receipt', 'Confirm Access Request', 'notification',
'{"recipients": "requester", "template": "request_submitted", "custom_message": "Your access request is being processed and will undergo compliance verification."}',
'check-compliance', NULL, 1, '{"x": 250, "y": 50}', NOW(), NOW()),

('02e0000c-0000-4000-8000-000000000012', '02d00002-0000-4000-8000-000000000002', 'check-compliance', 'Check Access Policies', 'conditional',
'{"condition": "obj.permission_level != ''ADMIN'' OR obj.reason != ''''"}',
'admin-approval', 'fail-compliance', 2, '{"x": 250, "y": 150}', NOW(), NOW()),

('02e0000d-0000-4000-8000-000000000013', '02d00002-0000-4000-8000-000000000002', 'admin-approval', 'Admin Approval Required', 'approval',
'{"approvers": "Admin", "timeout_days": 2, "require_all": false}',
'notify-approved', 'notify-rejected', 3, '{"x": 250, "y": 250}', NOW(), NOW()),

('02e0000e-0000-4000-8000-000000000014', '02d00002-0000-4000-8000-000000000002', 'notify-approved', 'Notify Access Granted', 'notification',
'{"recipients": "requester", "template": "request_approved", "custom_message": "Your access request has been approved. You now have access to the requested resource."}',
'success', NULL, 4, '{"x": 250, "y": 350}', NOW(), NOW()),

('02e0000f-0000-4000-8000-000000000015', '02d00002-0000-4000-8000-000000000002', 'notify-rejected', 'Notify Access Denied', 'notification',
'{"recipients": "requester", "template": "request_rejected", "custom_message": "Your access request was denied. Contact an administrator for more information."}',
'fail-rejected', NULL, 5, '{"x": 400, "y": 300}', NOW(), NOW()),

('02e00010-0000-4000-8000-000000000016', '02d00002-0000-4000-8000-000000000002', 'fail-compliance', 'Compliance Check Failed', 'fail',
'{"message": "Access request does not meet compliance requirements"}',
NULL, NULL, 6, '{"x": 400, "y": 200}', NOW(), NOW()),

('02e00011-0000-4000-8000-000000000017', '02d00002-0000-4000-8000-000000000002', 'success', 'Access Granted', 'pass',
'{}',
NULL, NULL, 7, '{"x": 250, "y": 450}', NOW(), NOW()),

('02e00012-0000-4000-8000-000000000018', '02d00002-0000-4000-8000-000000000002', 'fail-rejected', 'Access Denied', 'fail',
'{"message": "Access request was denied"}',
NULL, NULL, 8, '{"x": 400, "y": 400}', NOW(), NOW()),

-- Product Publish with Delivery (02d00003)
('02e00013-0000-4000-8000-000000000019', '02d00003-0000-4000-8000-000000000003', 'notify-receipt', 'Confirm Publish Request', 'notification',
'{"recipients": "requester", "template": "request_submitted", "custom_message": "Your data product publish request is being processed."}',
'domain-approval', NULL, 1, '{"x": 250, "y": 50}', NOW(), NOW()),

('02e00014-0000-4000-8000-000000000020', '02d00003-0000-4000-8000-000000000003', 'domain-approval', 'Domain Owner Approval', 'approval',
'{"approvers": "DomainOwner", "timeout_days": 5, "require_all": false}',
'trigger-delivery', 'notify-rejected', 2, '{"x": 250, "y": 150}', NOW(), NOW()),

('02e00015-0000-4000-8000-000000000021', '02d00003-0000-4000-8000-000000000003', 'trigger-delivery', 'Execute Delivery', 'delivery',
'{"change_type": "publish", "modes": ["direct"]}',
'notify-published', 'notify-delivery-failed', 3, '{"x": 250, "y": 250}', NOW(), NOW()),

('02e00016-0000-4000-8000-000000000022', '02d00003-0000-4000-8000-000000000003', 'notify-published', 'Notify Publication Success', 'notification',
'{"recipients": "requester", "template": "request_approved", "custom_message": "Your data product has been published and is now available in the marketplace."}',
'success', NULL, 4, '{"x": 250, "y": 350}', NOW(), NOW()),

('02e00017-0000-4000-8000-000000000023', '02d00003-0000-4000-8000-000000000003', 'notify-rejected', 'Notify Publish Rejected', 'notification',
'{"recipients": "requester", "template": "request_rejected", "custom_message": "Your publish request was rejected by the domain owner."}',
'fail-rejected', NULL, 5, '{"x": 400, "y": 200}', NOW(), NOW()),

('02e00018-0000-4000-8000-000000000024', '02d00003-0000-4000-8000-000000000003', 'notify-delivery-failed', 'Notify Delivery Failed', 'notification',
'{"recipients": "requester", "template": "validation_failed", "custom_message": "Publication was approved but delivery failed. An administrator has been notified."}',
'fail-delivery', NULL, 6, '{"x": 400, "y": 300}', NOW(), NOW()),

('02e00019-0000-4000-8000-000000000025', '02d00003-0000-4000-8000-000000000003', 'success', 'Product Published', 'pass',
'{}',
NULL, NULL, 7, '{"x": 250, "y": 450}', NOW(), NOW()),

('02e0001a-0000-4000-8000-000000000026', '02d00003-0000-4000-8000-000000000003', 'fail-rejected', 'Publish Rejected', 'fail',
'{"message": "Data product publish request was rejected"}',
NULL, NULL, 8, '{"x": 400, "y": 400}', NOW(), NOW()),

('02e0001b-0000-4000-8000-000000000027', '02d00003-0000-4000-8000-000000000003', 'fail-delivery', 'Delivery Failed', 'fail',
'{"message": "Data product delivery failed"}',
NULL, NULL, 9, '{"x": 400, "y": 500}', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 21. RATINGS (Comments with rating type) (type=02c)
-- ============================================================================
-- Star ratings for data products and datasets in the marketplace

INSERT INTO comments (id, entity_type, entity_id, comment, comment_type, rating, status, created_by, created_at, updated_at) VALUES
-- Data Product ratings
-- POS Transaction Stream (00700001) - 3 ratings, avg ~4.3
('02c00001-0000-4000-8000-000000000001', 'data_product', '00700001-0000-4000-8000-000000000001', 'Excellent real-time data quality and low latency.', 'rating', 5, 'active', 'alice.johnson@company.com', NOW() - INTERVAL '20 days', NOW() - INTERVAL '20 days'),
('02c00002-0000-4000-8000-000000000002', 'data_product', '00700001-0000-4000-8000-000000000001', 'Good stream but documentation could be better.', 'rating', 4, 'active', 'bob.wilson@company.com', NOW() - INTERVAL '15 days', NOW() - INTERVAL '15 days'),
('02c00003-0000-4000-8000-000000000003', 'data_product', '00700001-0000-4000-8000-000000000001', 'Works well for our use case.', 'rating', 4, 'active', 'carol.brown@company.com', NOW() - INTERVAL '10 days', NOW() - INTERVAL '10 days'),

-- Prepared Sales Transactions (00700002) - 4 ratings, avg 4.0
('02c00004-0000-4000-8000-000000000004', 'data_product', '00700002-0000-4000-8000-000000000002', 'Clean data, easy to integrate.', 'rating', 5, 'active', 'alice.johnson@company.com', NOW() - INTERVAL '25 days', NOW() - INTERVAL '25 days'),
('02c00005-0000-4000-8000-000000000005', 'data_product', '00700002-0000-4000-8000-000000000002', 'Useful for analytics but 1-hour lag is limiting.', 'rating', 3, 'active', 'david.garcia@company.com', NOW() - INTERVAL '18 days', NOW() - INTERVAL '18 days'),
('02c00006-0000-4000-8000-000000000006', 'data_product', '00700002-0000-4000-8000-000000000002', 'Great for BI reporting.', 'rating', 4, 'active', 'bob.wilson@company.com', NOW() - INTERVAL '12 days', NOW() - INTERVAL '12 days'),
('02c00007-0000-4000-8000-000000000007', 'data_product', '00700002-0000-4000-8000-000000000002', 'Solid data product.', 'rating', 4, 'active', 'jane.smith@company.com', NOW() - INTERVAL '5 days', NOW() - INTERVAL '5 days'),

-- Demand Forecast Model Output (00700003) - 2 ratings, avg 3.5
('02c00008-0000-4000-8000-000000000008', 'data_product', '00700003-0000-4000-8000-000000000003', 'Forecasts are helpful but accuracy degrades after 2 weeks.', 'rating', 3, 'active', 'ops-lead@example.com', NOW() - INTERVAL '14 days', NOW() - INTERVAL '14 days'),
('02c00009-0000-4000-8000-000000000009', 'data_product', '00700003-0000-4000-8000-000000000003', 'Good for inventory planning.', 'rating', 4, 'active', 'analyst@example.com', NOW() - INTERVAL '7 days', NOW() - INTERVAL '7 days'),

-- Inventory Optimization Recommendations (00700004) - 1 rating
('02c0000a-0000-4000-8000-000000000010', 'data_product', '00700004-0000-4000-8000-000000000004', 'API integrates well with our systems.', 'rating', 4, 'active', 'ops-lead@example.com', NOW() - INTERVAL '21 days', NOW() - INTERVAL '21 days'),

-- Price Optimization Model Output (00700005) - 2 ratings, avg 4.5
('02c0000b-0000-4000-8000-000000000011', 'data_product', '00700005-0000-4000-8000-000000000005', 'Pricing recommendations are spot on!', 'rating', 5, 'active', 'pricing-analyst@example.com', NOW() - INTERVAL '16 days', NOW() - INTERVAL '16 days'),
('02c0000c-0000-4000-8000-000000000012', 'data_product', '00700005-0000-4000-8000-000000000005', 'Good model, needs more competitive data.', 'rating', 4, 'active', 'analyst@example.com', NOW() - INTERVAL '8 days', NOW() - INTERVAL '8 days'),

-- Customer Marketing Recommendations (00700006) - 3 ratings, avg ~4.7
('02c0000d-0000-4000-8000-000000000013', 'data_product', '00700006-0000-4000-8000-000000000006', 'Exactly what we needed for campaign targeting!', 'rating', 5, 'active', 'marketing-lead@example.com', NOW() - INTERVAL '19 days', NOW() - INTERVAL '19 days'),
('02c0000e-0000-4000-8000-000000000014', 'data_product', '00700006-0000-4000-8000-000000000006', 'Great recommendations, API works well.', 'rating', 5, 'active', 'alice.johnson@company.com', NOW() - INTERVAL '11 days', NOW() - INTERVAL '11 days'),
('02c0000f-0000-4000-8000-000000000015', 'data_product', '00700006-0000-4000-8000-000000000006', 'Good segmentation, occasional misses.', 'rating', 4, 'active', 'carol.brown@company.com', NOW() - INTERVAL '3 days', NOW() - INTERVAL '3 days'),

-- Retail Performance Dashboard Data (00700007) - 2 ratings, avg 5.0
('02c00010-0000-4000-8000-000000000016', 'data_product', '00700007-0000-4000-8000-000000000007', 'Perfect for executive dashboards.', 'rating', 5, 'active', 'analyst@example.com', NOW() - INTERVAL '13 days', NOW() - INTERVAL '13 days'),
('02c00011-0000-4000-8000-000000000017', 'data_product', '00700007-0000-4000-8000-000000000007', 'Love the data freshness and aggregations.', 'rating', 5, 'active', 'bi-dev@example.com', NOW() - INTERVAL '4 days', NOW() - INTERVAL '4 days'),

-- Dataset ratings (entity_type='Dataset' — asset-backed)
-- Customer Master Data (02100001) - 4 ratings, avg ~4.5
('02c00012-0000-4000-8000-000000000018', 'Dataset', '02100001-0000-4000-8000-000000000001', 'Comprehensive customer data, well maintained.', 'rating', 5, 'active', 'alice.johnson@company.com', NOW() - INTERVAL '28 days', NOW() - INTERVAL '28 days'),
('02c00013-0000-4000-8000-000000000019', 'Dataset', '02100001-0000-4000-8000-000000000001', 'Great data quality and documentation.', 'rating', 5, 'active', 'bob.wilson@company.com', NOW() - INTERVAL '22 days', NOW() - INTERVAL '22 days'),
('02c00014-0000-4000-8000-000000000020', 'Dataset', '02100001-0000-4000-8000-000000000001', 'Useful for ML training.', 'rating', 4, 'active', 'carol.brown@company.com', NOW() - INTERVAL '15 days', NOW() - INTERVAL '15 days'),
('02c00015-0000-4000-8000-000000000021', 'Dataset', '02100001-0000-4000-8000-000000000001', 'Solid customer master data.', 'rating', 4, 'active', 'data.scientist@example.com', NOW() - INTERVAL '6 days', NOW() - INTERVAL '6 days'),

-- Customer Engagement Analytics (02100002) - 1 rating
('02c00016-0000-4000-8000-000000000022', 'Dataset', '02100002-0000-4000-8000-000000000002', 'Good engagement metrics.', 'rating', 4, 'active', 'marketing-lead@example.com', NOW() - INTERVAL '17 days', NOW() - INTERVAL '17 days'),

-- Customer Preferences (02100003) - 2 ratings, avg 4.0
('02c00017-0000-4000-8000-000000000023', 'Dataset', '02100003-0000-4000-8000-000000000003', 'Useful preference aggregations.', 'rating', 4, 'active', 'alice.johnson@company.com', NOW() - INTERVAL '12 days', NOW() - INTERVAL '12 days'),
('02c00018-0000-4000-8000-000000000024', 'Dataset', '02100003-0000-4000-8000-000000000003', 'Good for personalization.', 'rating', 4, 'active', 'marketing-lead@example.com', NOW() - INTERVAL '5 days', NOW() - INTERVAL '5 days'),

-- IoT Device Management (02100004) - 2 ratings, avg 4.5
('02c00019-0000-4000-8000-000000000025', 'Dataset', '02100004-0000-4000-8000-000000000004', 'Complete device registry, well structured.', 'rating', 5, 'active', 'bob.wilson@company.com', NOW() - INTERVAL '18 days', NOW() - INTERVAL '18 days'),
('02c0001a-0000-4000-8000-000000000026', 'Dataset', '02100004-0000-4000-8000-000000000004', 'Good for device tracking.', 'rating', 4, 'active', 'carol.brown@company.com', NOW() - INTERVAL '9 days', NOW() - INTERVAL '9 days'),

-- IoT Telemetry (02100005) - 3 ratings, avg ~4.3
('02c0001b-0000-4000-8000-000000000027', 'Dataset', '02100005-0000-4000-8000-000000000005', 'Real-time data is accurate and reliable.', 'rating', 5, 'active', 'bob.wilson@company.com', NOW() - INTERVAL '24 days', NOW() - INTERVAL '24 days'),
('02c0001c-0000-4000-8000-000000000028', 'Dataset', '02100005-0000-4000-8000-000000000005', 'Works well for anomaly detection.', 'rating', 4, 'active', 'david.garcia@company.com', NOW() - INTERVAL '14 days', NOW() - INTERVAL '14 days'),
('02c0001d-0000-4000-8000-000000000029', 'Dataset', '02100005-0000-4000-8000-000000000005', 'Good streaming data quality.', 'rating', 4, 'active', 'data.engineer@example.com', NOW() - INTERVAL '4 days', NOW() - INTERVAL '4 days'),

-- Sales Analytics (02100007) - 3 ratings, avg ~4.7
('02c0001e-0000-4000-8000-000000000030', 'Dataset', '02100007-0000-4000-8000-000000000007', 'Excellent for sales trend analysis.', 'rating', 5, 'active', 'analyst@example.com', NOW() - INTERVAL '20 days', NOW() - INTERVAL '20 days'),
('02c0001f-0000-4000-8000-000000000031', 'Dataset', '02100007-0000-4000-8000-000000000007', 'Good aggregations, easy to consume.', 'rating', 5, 'active', 'frank.finance@example.com', NOW() - INTERVAL '10 days', NOW() - INTERVAL '10 days'),
('02c00020-0000-4000-8000-000000000032', 'Dataset', '02100007-0000-4000-8000-000000000007', 'Reliable for weekly reporting.', 'rating', 4, 'active', 'alice.johnson@company.com', NOW() - INTERVAL '2 days', NOW() - INTERVAL '2 days'),

-- Inventory Levels (02100008) - deprecated, 1 old rating
('02c00021-0000-4000-8000-000000000033', 'Dataset', '02100008-0000-4000-8000-000000000008', 'Was useful, now deprecated.', 'rating', 3, 'active', 'ops-lead@example.com', NOW() - INTERVAL '45 days', NOW() - INTERVAL '45 days')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 13. DATA PROFILING RUNS (type=02d)
-- ============================================================================
-- Track DQX profiling runs that generate quality check suggestions

INSERT INTO data_profiling_runs (id, contract_id, source, schema_names, status, summary_stats, run_id, started_at, completed_at, error_message, triggered_by) VALUES
-- Completed DQX run for Customer Data Contract - generated suggestions
('02d00001-0000-4000-8000-000000000001', '00400001-0000-4000-8000-000000000001', 'dqx', '["customers"]', 'completed', '{"rows_profiled": 150000, "columns_analyzed": 10, "suggestions_generated": 6}', 'run_abc123', NOW() - INTERVAL '2 days', NOW() - INTERVAL '2 days' + INTERVAL '15 minutes', NULL, 'data.steward@example.com'),

-- Completed DQX run for IoT Device Data Contract - generated suggestions
('02d00002-0000-4000-8000-000000000002', '00400004-0000-4000-8000-000000000004', 'dqx', '["devices"]', 'completed', '{"rows_profiled": 25000, "columns_analyzed": 5, "suggestions_generated": 4}', 'run_def456', NOW() - INTERVAL '1 day', NOW() - INTERVAL '1 day' + INTERVAL '8 minutes', NULL, 'iot.admin@example.com'),

-- Failed DQX run for illustration
('02d00003-0000-4000-8000-000000000003', '00400006-0000-4000-8000-000000000006', 'dqx', '["transactions"]', 'failed', NULL, 'run_ghi789', NOW() - INTERVAL '3 hours', NOW() - INTERVAL '3 hours' + INTERVAL '2 minutes', 'Connection timeout: Unable to access catalog finance.transactions_raw', 'finance.analyst@example.com')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 14. SUGGESTED QUALITY CHECKS (type=02e)
-- ============================================================================
-- DQX-generated quality check suggestions pending review

INSERT INTO suggested_quality_checks (id, profile_run_id, contract_id, source, schema_name, property_name, status, name, description, level, dimension, severity, type, rule, confidence_score, rationale, created_at) VALUES
-- Customer Data Contract suggestions (from run 02d00001)
-- email column checks
('02e00001-0000-4000-8000-000000000001', '02d00001-0000-4000-8000-000000000001', '00400001-0000-4000-8000-000000000001', 'dqx', 'customers', 'email', 'pending', 'Email Format Validation', 'Validate that email addresses match standard email format', 'property', 'conformity', 'error', 'library', 'is_email', '0.95', 'Column contains email addresses. 99.2% of sampled values match email pattern. Recommend enforcing email format validation.', NOW() - INTERVAL '2 days'),

('02e00002-0000-4000-8000-000000000002', '02d00001-0000-4000-8000-000000000001', '00400001-0000-4000-8000-000000000001', 'dqx', 'customers', 'email', 'pending', 'Email Not Null', 'Ensure email field is never null', 'property', 'completeness', 'error', 'library', 'is_not_null', '0.98', 'Email is marked as required. 0 null values found in 150,000 rows sampled. Recommend adding not-null constraint.', NOW() - INTERVAL '2 days'),

-- phone_number column check
('02e00003-0000-4000-8000-000000000003', '02d00001-0000-4000-8000-000000000001', '00400001-0000-4000-8000-000000000001', 'dqx', 'customers', 'phone_number', 'pending', 'Phone E.164 Format', 'Validate phone numbers follow E.164 international format', 'property', 'conformity', 'warning', 'library', 'matches_regex', '0.82', 'Phone numbers should follow E.164 format. 82% of non-null values match pattern. Some legacy records may need migration.', NOW() - INTERVAL '2 days'),

-- country_code column check
('02e00004-0000-4000-8000-000000000004', '02d00001-0000-4000-8000-000000000001', '00400001-0000-4000-8000-000000000001', 'dqx', 'customers', 'country_code', 'pending', 'ISO 3166-1 Alpha-2 Code', 'Validate country codes are valid ISO 3166-1 alpha-2 codes', 'property', 'conformity', 'error', 'library', 'is_in_list', '0.91', 'Detected 2-letter country codes. 99.8% match ISO 3166-1 alpha-2 standard. Recommend enforcing allowed values list.', NOW() - INTERVAL '2 days'),

-- date_of_birth column check
('02e00005-0000-4000-8000-000000000005', '02d00001-0000-4000-8000-000000000001', '00400001-0000-4000-8000-000000000001', 'dqx', 'customers', 'date_of_birth', 'pending', 'Reasonable Birth Date Range', 'Ensure birth dates fall within reasonable range (1900-present, age >= 13)', 'property', 'accuracy', 'warning', 'library', 'is_between', '0.88', 'Date of birth values span wide range. Recommend constraining to reasonable bounds for customer age validation.', NOW() - INTERVAL '2 days'),

-- account_status column check (already accepted)
('02e00006-0000-4000-8000-000000000006', '02d00001-0000-4000-8000-000000000001', '00400001-0000-4000-8000-000000000001', 'dqx', 'customers', 'account_status', 'accepted', 'Account Status Enum Values', 'Validate account_status contains only allowed values', 'property', 'conformity', 'error', 'library', 'is_in_list', '0.99', 'Detected enum-like values: active, suspended, closed, pending_verification. 100% of values match expected set.', NOW() - INTERVAL '2 days'),

-- IoT Device Data Contract suggestions (from run 02d00002)
-- device_serial uniqueness check
('02e00007-0000-4000-8000-000000000007', '02d00002-0000-4000-8000-000000000002', '00400004-0000-4000-8000-000000000004', 'dqx', 'devices', 'device_serial', 'pending', 'Serial Number Uniqueness', 'Ensure device serial numbers are unique across all devices', 'property', 'uniqueness', 'error', 'library', 'is_unique', '0.97', 'Device serial numbers should be unique identifiers. 0 duplicates found in 25,000 devices sampled.', NOW() - INTERVAL '1 day'),

-- device_type enum check
('02e00008-0000-4000-8000-000000000008', '02d00002-0000-4000-8000-000000000002', '00400004-0000-4000-8000-000000000004', 'dqx', 'devices', 'device_type', 'pending', 'Device Type Enum Values', 'Validate device_type contains only allowed values: sensor, actuator, gateway, controller', 'property', 'conformity', 'error', 'library', 'is_in_list', '0.99', 'Detected 4 distinct device types matching expected categories. Recommend enforcing enum constraint.', NOW() - INTERVAL '1 day'),

-- status enum check
('02e00009-0000-4000-8000-000000000009', '02d00002-0000-4000-8000-000000000002', '00400004-0000-4000-8000-000000000004', 'dqx', 'devices', 'status', 'pending', 'Device Status Enum Values', 'Validate status contains only allowed values: active, inactive, maintenance, faulty, decommissioned', 'property', 'conformity', 'error', 'library', 'is_in_list', '0.99', 'Detected 5 distinct status values matching expected device lifecycle states.', NOW() - INTERVAL '1 day'),

-- Table-level row count check
('02e0000a-0000-4000-8000-000000000010', '02d00002-0000-4000-8000-000000000002', '00400004-0000-4000-8000-000000000004', 'dqx', 'devices', NULL, 'pending', 'Minimum Row Count', 'Ensure devices table has at least 1 row (not empty)', 'object', 'completeness', 'warning', 'library', 'row_count', '0.75', 'Table contains 25,000 rows. Recommend adding minimum row count check to detect empty table scenarios.', NOW() - INTERVAL '1 day')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 22. BUSINESS ROLES (type=0f0)
-- ============================================================================
-- Named roles that can be assigned as ownership roles across all object types.

INSERT INTO business_roles (id, name, description, category, is_system, is_approver, status, created_by, created_at, updated_at) VALUES
-- Governance roles
('0f000001-0000-4000-8000-000000000001', 'Data Owner',           'Accountable for the quality, integrity, and lifecycle of a data asset or product.',                     'governance',   true,  true,  'active', 'system@demo', NOW(), NOW()),
('0f000002-0000-4000-8000-000000000002', 'Domain Owner',         'Responsible for all data products and standards within a data domain.',                                'governance',   true,  true,  'active', 'system@demo', NOW(), NOW()),
('0f000003-0000-4000-8000-000000000003', 'Data Steward',         'Maintains metadata quality, enforces governance policies, and resolves data issues.',                   'governance',   true,  true,  'active', 'system@demo', NOW(), NOW()),
('0f000004-0000-4000-8000-000000000004', 'Business Term Owner',  'Defines and maintains business glossary terms and their relationships.',                               'governance',   true,  false, 'active', 'system@demo', NOW(), NOW()),

-- Technical roles
('0f000005-0000-4000-8000-000000000005', 'Technical Owner',      'Responsible for the technical implementation, pipelines, and infrastructure of a data product.',        'technical',    true,  true,  'active', 'system@demo', NOW(), NOW()),
('0f000006-0000-4000-8000-000000000006', 'Pipeline Owner',       'Owns and operates the ETL/ELT pipelines that produce or transform data.',                              'technical',    false, false, 'active', 'system@demo', NOW(), NOW()),

-- Business roles
('0f000007-0000-4000-8000-000000000007', 'Business Sponsor',     'Executive or senior stakeholder sponsoring a data product or initiative.',                              'business',     true,  true,  'active', 'system@demo', NOW(), NOW()),
('0f000008-0000-4000-8000-000000000008', 'Subject Matter Expert','Provides domain expertise for defining schemas, quality rules, and business logic.',                    'business',     false, false, 'active', 'system@demo', NOW(), NOW()),

-- Operational roles
('0f000009-0000-4000-8000-000000000009', 'SLA Manager',          'Monitors and enforces service-level agreements for data products.',                                    'operational',  false, false, 'active', 'system@demo', NOW(), NOW()),
('0f00000a-0000-4000-8000-000000000010', 'Compliance Officer',   'Ensures data products and assets comply with regulatory and internal policies.',                       'operational',  true,  true,  'active', 'system@demo', NOW(), NOW()),

-- Deprecated example
('0f00000b-0000-4000-8000-000000000011', 'Data Custodian',       'Legacy role replaced by Data Steward. Kept for historical ownership records.',                         'governance',   false, false, 'deprecated', 'system@demo', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;



-- ============================================================================
-- 23b. DELIVERY METHODS (type=0f4)
-- ============================================================================
-- Defines how an output port (deliverable) delivers data to consumers.

INSERT INTO delivery_methods (id, name, description, category, is_system, status, created_by, created_at, updated_at) VALUES
-- Access-based delivery
('0f400001-0000-4000-8000-000000000001', 'Table Access',       'Grants SELECT privileges on underlying tables in Unity Catalog.',                              'access',    true,  'active', 'system@demo', NOW(), NOW()),
('0f400002-0000-4000-8000-000000000002', 'View Access',        'Grants SELECT privileges on a curated view layer.',                                            'access',    true,  'active', 'system@demo', NOW(), NOW()),
('0f400003-0000-4000-8000-000000000003', 'Data Share',         'Shares data via Delta Sharing or Databricks-to-Databricks sharing.',                           'access',    true,  'active', 'system@demo', NOW(), NOW()),

-- Endpoint-based delivery
('0f400004-0000-4000-8000-000000000004', 'Serving Endpoint',   'Exposes an ML model or feature via a Databricks Model Serving endpoint.',                      'endpoint',  true,  'active', 'system@demo', NOW(), NOW()),
('0f400005-0000-4000-8000-000000000005', 'API Endpoint',       'Delivers data through a REST or GraphQL API.',                                                 'endpoint',  true,  'active', 'system@demo', NOW(), NOW()),
('0f400006-0000-4000-8000-000000000006', 'Dashboard',          'Provides data via an interactive dashboard (e.g., Databricks SQL Dashboard, Lakeview).',       'endpoint',  true,  'active', 'system@demo', NOW(), NOW()),

-- Export-based delivery
('0f400007-0000-4000-8000-000000000007', 'File Export',        'Delivers data as exported files (CSV, Parquet, JSON) to a cloud storage location.',            'export',    true,  'active', 'system@demo', NOW(), NOW()),

-- Streaming delivery
('0f400008-0000-4000-8000-000000000008', 'Streaming',          'Delivers data via a streaming channel (e.g., Kafka topic, Delta Live Tables streaming).',      'streaming', true,  'active', 'system@demo', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 24. ASSET TYPES — removed (now synced from ontos-ontology.ttl at startup)
-- ============================================================================


-- ============================================================================
-- 25. ASSETS (type=0f3)
-- ============================================================================
-- Concrete cataloged objects linked to asset types, domains, and data products.

INSERT INTO assets (id, name, description, asset_type_id, platform, location, properties, status, created_by, created_at, updated_at) VALUES
('0f300001-0000-4000-8000-000000000001',
 'Databricks Lakehouse',
 'Primary Databricks workspace for all lakehouse tables and pipelines.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'System' LIMIT 1), '0f200009-0000-4000-8000-000000000009'), 'Databricks', 'https://adb-1234567890.azuredatabricks.net',
 '{"type": "lakehouse", "environment": "production", "cloud": "Azure"}',
 'active', 'system@demo', NOW(), NOW()),
('0f300002-0000-4000-8000-000000000002',
 'Power BI Service',
 'Enterprise Power BI tenant for dashboards and reports.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'System' LIMIT 1), '0f200009-0000-4000-8000-000000000009'), 'Power BI', 'https://app.powerbi.com/groups/retail-analytics',
 '{"type": "bi_platform", "environment": "production"}',
 'active', 'system@demo', NOW(), NOW()),
('0f300003-0000-4000-8000-000000000003',
 'lakehouse.retail.curated.pos_transactions',
 'Curated POS transaction table with validated, deduplicated retail transactions.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Table' LIMIT 1), '0f200001-0000-4000-8000-000000000001'), 'Databricks', 'lakehouse.retail.curated.pos_transactions',
 '{"catalog": "lakehouse", "schema": "retail_curated", "table_name": "pos_transactions", "row_count": 12500000, "format": "delta"}',
 'active', 'system@demo', NOW(), NOW()),
('0f300004-0000-4000-8000-000000000004',
 'lakehouse.retail.curated.inventory_levels',
 'Current and historical inventory levels by store, SKU, and date.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Table' LIMIT 1), '0f200001-0000-4000-8000-000000000001'), 'Databricks', 'lakehouse.retail.curated.inventory_levels',
 '{"catalog": "lakehouse", "schema": "retail_curated", "table_name": "inventory_levels", "row_count": 3200000, "format": "delta"}',
 'active', 'system@demo', NOW(), NOW()),
('0f300006-0000-4000-8000-000000000006',
 'lakehouse.finance.curated.invoices',
 'Validated invoice records for financial reporting and compliance.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Table' LIMIT 1), '0f200001-0000-4000-8000-000000000001'), 'Databricks', 'lakehouse.finance.curated.invoices',
 '{"catalog": "lakehouse", "schema": "finance_curated", "table_name": "invoices", "row_count": 2100000, "format": "delta"}',
 'active', 'system@demo', NOW(), NOW()),
('0f300007-0000-4000-8000-000000000007',
 'Retail Performance Overview',
 'Executive dashboard showing daily KPIs: revenue, transactions, basket size, conversion.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Dashboard' LIMIT 1), '0f200004-0000-4000-8000-000000000004'), 'Power BI', 'https://app.powerbi.com/groups/retail-analytics/reports/rpt-001',
 '{"tool": "Power BI", "workspace": "retail-analytics", "report_id": "rpt-001"}',
 'active', 'system@demo', NOW(), NOW()),
('0f300008-0000-4000-8000-000000000008',
 'Customer Lifetime Value Overview',
 'Dashboard showing CLV metrics, segmentation, and churn prediction outputs.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Dashboard' LIMIT 1), '0f200004-0000-4000-8000-000000000004'), 'Power BI', 'https://app.powerbi.com/groups/customer-analytics/reports/rpt-002',
 '{"tool": "Power BI", "workspace": "customer-analytics", "report_id": "rpt-002"}',
 'active', 'system@demo', NOW(), NOW()),
('0f300009-0000-4000-8000-000000000009',
 'POST /v1/customers/search',
 'Customer search API endpoint for internal applications.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'API Endpoint' LIMIT 1), '0f200005-0000-4000-8000-000000000005'), 'Internal API', 'https://api.internal.example.com/v1/customers/search',
 '{"method": "POST", "path": "/v1/customers/search", "auth_scheme": "OAuth2", "version": "v1"}',
 'active', 'system@demo', NOW(), NOW()),
('0f30000a-0000-4000-8000-000000000010',
 'Marketing Raw Clickstream Events',
 'Raw clickstream parquet files from web analytics, partitioned by date.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Dataset' LIMIT 1), '0f200006-0000-4000-8000-000000000006'), 'Azure ADLS', 'abfss://raw@datalake.dfs.core.windows.net/marketing/clickstream/',
 '{"storage_path": "abfss://raw@datalake.dfs.core.windows.net/marketing/clickstream/", "format": "parquet", "partition_keys": ["date"]}',
 'active', 'system@demo', NOW(), NOW()),
('0f30000b-0000-4000-8000-000000000011',
 'iot-device-telemetry',
 'Kafka topic receiving real-time IoT device sensor readings.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Stream' LIMIT 1), '0f200008-0000-4000-8000-000000000008'), 'Confluent Kafka', 'kafka://broker.internal:9092/iot-device-telemetry',
 '{"stream_name": "iot-device-telemetry", "platform": "Confluent Kafka", "partitions": 12, "retention_hours": 168}',
 'active', 'system@demo', NOW(), NOW()),
('0f30000c-0000-4000-8000-000000000012',
 'demand-forecast-v3',
 'XGBoost demand forecasting model registered in Unity Catalog.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'ML Model' LIMIT 1), '0f200007-0000-4000-8000-000000000007'), 'Databricks', 'models:/demand-forecast-v3/Production',
 '{"model_name": "demand-forecast-v3", "framework": "xgboost", "version": "3", "stage": "Production", "metrics": {"rmse": 12.4, "mape": 0.08}}',
 'active', 'system@demo', NOW(), NOW()),
('0f500001-0000-4000-8000-000000000001',
 'transaction_id', 'Unique transaction identifier',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), '0f20000a-0000-4000-8000-000000000010'), 'Databricks', 'lakehouse.retail.curated.pos_transactions.transaction_id',
 '{"data_type": "STRING", "nullable": false, "is_primary_key": true}', 'active', 'system@demo', NOW(), NOW()),
('0f500002-0000-4000-8000-000000000002',
 'store_id', 'Store where the transaction occurred',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), '0f20000a-0000-4000-8000-000000000010'), 'Databricks', 'lakehouse.retail.curated.pos_transactions.store_id',
 '{"data_type": "STRING", "nullable": false}', 'active', 'system@demo', NOW(), NOW()),
('0f500003-0000-4000-8000-000000000003',
 'transaction_amount', 'Total transaction amount in local currency',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), '0f20000a-0000-4000-8000-000000000010'), 'Databricks', 'lakehouse.retail.curated.pos_transactions.transaction_amount',
 '{"data_type": "DECIMAL(10,2)", "nullable": false}', 'active', 'system@demo', NOW(), NOW()),
('0f500004-0000-4000-8000-000000000004',
 'transaction_timestamp', 'When the transaction was recorded',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), '0f20000a-0000-4000-8000-000000000010'), 'Databricks', 'lakehouse.retail.curated.pos_transactions.transaction_timestamp',
 '{"data_type": "TIMESTAMP", "nullable": false}', 'active', 'system@demo', NOW(), NOW()),
('0f500005-0000-4000-8000-000000000005',
 'product_id', 'SKU identifier for the product',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), '0f20000a-0000-4000-8000-000000000010'), 'Databricks', 'lakehouse.retail.curated.inventory_levels.product_id',
 '{"data_type": "STRING", "nullable": false, "is_primary_key": true}', 'active', 'system@demo', NOW(), NOW()),
('0f500006-0000-4000-8000-000000000006',
 'warehouse_id', 'Warehouse or distribution center identifier',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), '0f20000a-0000-4000-8000-000000000010'), 'Databricks', 'lakehouse.retail.curated.inventory_levels.warehouse_id',
 '{"data_type": "STRING", "nullable": false}', 'active', 'system@demo', NOW(), NOW()),
('0f500007-0000-4000-8000-000000000007',
 'quantity', 'Current inventory quantity on hand',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), '0f20000a-0000-4000-8000-000000000010'), 'Databricks', 'lakehouse.retail.curated.inventory_levels.quantity',
 '{"data_type": "INT", "nullable": false}', 'active', 'system@demo', NOW(), NOW()),
('0f500008-0000-4000-8000-000000000008',
 'last_updated', 'Timestamp of last inventory update',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), '0f20000a-0000-4000-8000-000000000010'), 'Databricks', 'lakehouse.retail.curated.inventory_levels.last_updated',
 '{"data_type": "TIMESTAMP", "nullable": true}', 'active', 'system@demo', NOW(), NOW()),
('0f500009-0000-4000-8000-000000000009',
 'event_id', 'Unique event identifier',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), '0f20000a-0000-4000-8000-000000000010'), 'Databricks', 'lakehouse.retail.events.retail_events_stream.event_id',
 '{"data_type": "STRING", "nullable": false, "is_primary_key": true}', 'active', 'system@demo', NOW(), NOW()),
('0f50000a-0000-4000-8000-000000000010',
 'store_id', 'Originating store for the retail event',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), '0f20000a-0000-4000-8000-000000000010'), 'Databricks', 'lakehouse.retail.events.retail_events_stream.store_id',
 '{"data_type": "STRING", "nullable": false}', 'active', 'system@demo', NOW(), NOW()),
('0f50000b-0000-4000-8000-000000000011',
 'transaction_amount', 'Event transaction amount',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), '0f20000a-0000-4000-8000-000000000010'), 'Databricks', 'lakehouse.retail.events.retail_events_stream.transaction_amount',
 '{"data_type": "DECIMAL(10,2)", "nullable": false}', 'active', 'system@demo', NOW(), NOW()),
('0f50000c-0000-4000-8000-000000000012',
 'event_timestamp', 'When the retail event occurred',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), '0f20000a-0000-4000-8000-000000000010'), 'Databricks', 'lakehouse.retail.events.retail_events_stream.event_timestamp',
 '{"data_type": "TIMESTAMP", "nullable": false}', 'active', 'system@demo', NOW(), NOW()),
('0f50000d-0000-4000-8000-000000000013',
 'total_revenue', 'Aggregated total revenue',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), '0f20000a-0000-4000-8000-000000000010'), 'Databricks', 'lakehouse.retail.analytics.sales_metrics_mv.total_revenue',
 '{"data_type": "DECIMAL(15,2)", "nullable": false}', 'active', 'system@demo', NOW(), NOW()),
('0f50000e-0000-4000-8000-000000000014',
 'avg_order_value', 'Average order value metric',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), '0f20000a-0000-4000-8000-000000000010'), 'Databricks', 'lakehouse.retail.analytics.sales_metrics_mv.avg_order_value',
 '{"data_type": "DECIMAL(10,2)", "nullable": false}', 'active', 'system@demo', NOW(), NOW()),
('0f50000f-0000-4000-8000-000000000015',
 'transaction_count', 'Total number of transactions',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), '0f20000a-0000-4000-8000-000000000010'), 'Databricks', 'lakehouse.retail.analytics.sales_metrics_mv.transaction_count',
 '{"data_type": "BIGINT", "nullable": false}', 'active', 'system@demo', NOW(), NOW()),
('0f500010-0000-4000-8000-000000000016',
 'period_start', 'Start of the aggregation period',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), '0f20000a-0000-4000-8000-000000000010'), 'Databricks', 'lakehouse.retail.analytics.sales_metrics_mv.period_start',
 '{"data_type": "DATE", "nullable": false}', 'active', 'system@demo', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 25b. BUSINESS TERM ASSETS (type=0f7)
-- ============================================================================
-- Legacy Business Term assets (BusinessTerm retired, #970) for the business lineage CUJ.

INSERT INTO assets (id, name, description, asset_type_id, platform, location, properties, status, created_by, created_at, updated_at) VALUES
('0f700001-0000-4000-8000-000000000001',
 'Customer', 'A party who has purchased or is eligible to purchase goods or services from the company.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Legacy Business Term' LIMIT 1), '00000000-0000-0000-0000-000000000000'), NULL, NULL,
 '{"definition": "A party who has purchased or is eligible to purchase goods or services from the company. Includes both B2C end-consumers and B2B accounts.", "synonyms": "Client, Account, Buyer", "examples": "Retail customer with loyalty card, Enterprise account with MSA"}', 'active', 'system@demo', NOW(), NOW()),
('0f700002-0000-4000-8000-000000000002',
 'Customer Lifetime Value', 'Predicted total net profit attributed to the entire future relationship with a customer.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Legacy Business Term' LIMIT 1), '00000000-0000-0000-0000-000000000000'), NULL, NULL,
 '{"definition": "Predicted total net profit attributed to the entire future relationship with a customer. Calculated using RFM model and historical purchase data.", "synonyms": "CLV, CLTV, LTV", "examples": "A customer with CLV of $2,500 is a high-value segment target"}', 'active', 'system@demo', NOW(), NOW()),
('0f700003-0000-4000-8000-000000000003',
 'Active Customer', 'A customer who has completed at least one transaction within the last 12 months.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Legacy Business Term' LIMIT 1), '00000000-0000-0000-0000-000000000000'), NULL, NULL,
 '{"definition": "A customer who has completed at least one purchase transaction within the trailing 12-month window.", "synonyms": "Current Customer, Engaged Customer", "examples": "Customers in the active segment for marketing campaigns"}', 'active', 'system@demo', NOW(), NOW()),
('0f700004-0000-4000-8000-000000000004',
 'Transaction', 'A financial exchange event recording the purchase of goods or services.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Legacy Business Term' LIMIT 1), '00000000-0000-0000-0000-000000000000'), NULL, NULL,
 '{"definition": "A financial exchange event recording the purchase of goods or services at a point of sale or online.", "synonyms": "Purchase, Sale, Order", "examples": "POS receipt #12345, Online order #ORD-67890"}', 'active', 'system@demo', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 25c. LOGICAL ENTITY & ATTRIBUTE ASSETS (type=0f8)
-- ============================================================================
-- Logical model entities bridging business terms to physical implementations.

INSERT INTO assets (id, name, description, asset_type_id, platform, location, properties, status, created_by, created_at, updated_at) VALUES
('0f800001-0000-4000-8000-000000000001',
 'Customer', 'Logical entity representing a customer in the conceptual data model.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Logical Entity' LIMIT 1), '00000000-0000-0000-0000-000000000000'), NULL, NULL,
 '{"entityDomain": "Customer", "entitySupertype": "Party"}', 'active', 'system@demo', NOW(), NOW()),
('0f800002-0000-4000-8000-000000000002',
 'Transaction', 'Logical entity representing a sales/purchase transaction.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Logical Entity' LIMIT 1), '00000000-0000-0000-0000-000000000000'), NULL, NULL,
 '{"entityDomain": "Sales", "entitySupertype": "Event"}', 'active', 'system@demo', NOW(), NOW()),
('0f810001-0000-4000-8000-000000000001',
 'Customer.Id', 'Unique business identifier for a customer.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Logical Attribute' LIMIT 1), '00000000-0000-0000-0000-000000000000'), NULL, NULL,
 '{"attributeDataType": "String", "isIdentifier": true, "sensitivityLevel": "internal"}', 'active', 'system@demo', NOW(), NOW()),
('0f810002-0000-4000-8000-000000000002',
 'Customer.Name', 'Full legal name of the customer.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Logical Attribute' LIMIT 1), '00000000-0000-0000-0000-000000000000'), NULL, NULL,
 '{"attributeDataType": "String", "isIdentifier": false, "sensitivityLevel": "pii"}', 'active', 'system@demo', NOW(), NOW()),
('0f810003-0000-4000-8000-000000000003',
 'Customer.Email', 'Primary email address of the customer.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Logical Attribute' LIMIT 1), '00000000-0000-0000-0000-000000000000'), NULL, NULL,
 '{"attributeDataType": "String", "isIdentifier": false, "sensitivityLevel": "pii"}', 'active', 'system@demo', NOW(), NOW()),
('0f810004-0000-4000-8000-000000000004',
 'Customer.Phone', 'Primary phone number of the customer.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Logical Attribute' LIMIT 1), '00000000-0000-0000-0000-000000000000'), NULL, NULL,
 '{"attributeDataType": "String", "isIdentifier": false, "sensitivityLevel": "pii"}', 'active', 'system@demo', NOW(), NOW()),
('0f810005-0000-4000-8000-000000000005',
 'Transaction.Id', 'Unique business identifier for a transaction.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Logical Attribute' LIMIT 1), '00000000-0000-0000-0000-000000000000'), NULL, NULL,
 '{"attributeDataType": "String", "isIdentifier": true, "sensitivityLevel": "internal"}', 'active', 'system@demo', NOW(), NOW()),
('0f810006-0000-4000-8000-000000000006',
 'Transaction.Amount', 'Monetary value of the transaction.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Logical Attribute' LIMIT 1), '00000000-0000-0000-0000-000000000000'), NULL, NULL,
 '{"attributeDataType": "Decimal", "isIdentifier": false, "sensitivityLevel": "internal"}', 'active', 'system@demo', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 25d. DELIVERY CHANNEL ASSETS (type=0f9)
-- ============================================================================
-- Delivery channels through which data products expose data.

INSERT INTO assets (id, name, description, asset_type_id, platform, location, properties, status, created_by, created_at, updated_at) VALUES
('0f900001-0000-4000-8000-000000000001',
 'Customer 360 API', 'REST API serving unified customer profile data to downstream applications.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Delivery Channel' LIMIT 1), '00000000-0000-0000-0000-000000000000'), 'Databricks', 'https://api.example.com/v1/customers',
 '{"channelType": "api", "channelUrl": "https://api.example.com/v1/customers", "channelFormat": "json", "refreshFrequency": "real_time"}', 'active', 'system@demo', NOW(), NOW()),
('0f900002-0000-4000-8000-000000000002',
 'CLV Dashboard', 'Interactive dashboard showing customer lifetime value trends and segmentation.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Delivery Channel' LIMIT 1), '00000000-0000-0000-0000-000000000000'), 'Databricks', 'https://dashboards.example.com/clv',
 '{"channelType": "dashboard", "channelUrl": "https://dashboards.example.com/clv", "channelFormat": "html", "refreshFrequency": "daily"}', 'active', 'system@demo', NOW(), NOW()),
('0f900003-0000-4000-8000-000000000003',
 'Daily Revenue Report', 'Automated daily revenue summary report delivered to finance stakeholders.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Delivery Channel' LIMIT 1), '00000000-0000-0000-0000-000000000000'), 'Databricks', NULL,
 '{"channelType": "report", "channelFormat": "pdf", "refreshFrequency": "daily"}', 'active', 'system@demo', NOW(), NOW()),
('0f900004-0000-4000-8000-000000000004',
 'Partner Data Feed', 'Nightly Parquet export of anonymized sales data for partner analytics.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Delivery Channel' LIMIT 1), '00000000-0000-0000-0000-000000000000'), 'Databricks', 's3://partner-data/exports/',
 '{"channelType": "file_export", "channelFormat": "parquet", "refreshFrequency": "daily"}', 'active', 'system@demo', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 25e. POLICY ASSETS (type=0f1)
-- ============================================================================
-- Formal, reusable rules for data access, usage, protection, and management.
-- Previously stored in a dedicated policies table, now modeled as Policy assets.

INSERT INTO assets (id, name, description, asset_type_id, platform, location, properties, status, created_by, created_at, updated_at) VALUES
('0f100001-0000-4000-8000-000000000001',
 'Customer PII Protection Policy',
 'Customer personally identifiable information must not be visible in any external-facing output. Only users with the Customer Analytics role may view unmasked email and phone fields.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Policy' LIMIT 1), '00000000-0000-0000-0000-000000000000'), NULL, NULL,
 '{"policyType": "access_privacy", "enforcementLevel": "mandatory", "policyContent": "## Scope\nApplies to all assets and data products in the Customer domain.\n\n## Rules\n1. Columns classified as PII (email, phone, address, SSN) MUST be masked in external dashboards and APIs.\n2. Only users with the **Customer Analytics** group may access unmasked PII columns.\n3. Row-level security must filter customer data to the originating region.\n\n## Enforcement\n- Column masking policies in Unity Catalog.\n- Row-level filters on customer_region.", "version": "v1.0", "regulation": "GDPR, CCPA"}',
 'active', 'system@demo', NOW() - INTERVAL '90 days', NOW() - INTERVAL '5 days'),
('0f100002-0000-4000-8000-000000000002',
 'Employee Data Access Policy',
 'Employee HR data is restricted to HR department members and authorized managers.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Policy' LIMIT 1), '00000000-0000-0000-0000-000000000000'), NULL, NULL,
 '{"policyType": "access_privacy", "enforcementLevel": "mandatory", "policyContent": "## Scope\nHuman Resources domain.\n\n## Rules\n1. Salary, SSN, and performance review data are restricted to HR group members.\n2. Managers may view direct-report summaries only.\n3. No bulk export of employee PII without VP-level approval.", "version": "v1.1", "regulation": "SOX, internal HR policy"}',
 'active', 'system@demo', NOW() - INTERVAL '120 days', NOW() - INTERVAL '10 days'),
('0f100003-0000-4000-8000-000000000003',
 'Finance Zero-Null Key Fields Policy',
 'For all Finance domain products, key fields (Invoice.Id, Booking.Amount) must have 0% nulls in production outputs, and data must be refreshed at least once per day.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Policy' LIMIT 1), '00000000-0000-0000-0000-000000000000'), NULL, NULL,
 '{"policyType": "data_quality", "enforcementLevel": "automated", "policyContent": "## Scope\nFinance domain — all production data products.\n\n## Rules\n1. Primary key fields must have null_rate = 0%.\n2. Amount/currency fields must have null_rate = 0%.\n3. Freshness SLA: data must be updated within 24 hours.\n4. Duplicate rate for key fields must be < 0.01%.\n\n## Enforcement\nEncoded as expectations in ODCS contracts. Validated by nightly compliance runs.", "version": "v2.0", "freshness_hours": 24}',
 'active', 'system@demo', NOW() - INTERVAL '60 days', NOW() - INTERVAL '2 days'),
('0f100004-0000-4000-8000-000000000004',
 'Retail Transactions Completeness Policy',
 'POS transaction data must be complete — no missing store_id, transaction_id, or amount fields in curated layers.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Policy' LIMIT 1), '00000000-0000-0000-0000-000000000000'), NULL, NULL,
 '{"policyType": "data_quality", "enforcementLevel": "automated", "policyContent": "## Scope\nRetail Operations and Retail Analytics domains.\n\n## Rules\n1. store_id, transaction_id, timestamp, and amount are mandatory.\n2. Null rate for these fields must be 0% in curated/gold layers.\n3. Raw/bronze layers may have up to 0.1% nulls with alerting.\n\n## Enforcement\nGreat Expectations suites attached to pipeline output.", "version": "v1.0"}',
 'active', 'system@demo', NOW() - INTERVAL '45 days', NOW() - INTERVAL '7 days'),
('0f100005-0000-4000-8000-000000000005',
 'Marketing Raw Events 90-Day Retention',
 'Raw event data in the Marketing domain must be retained for 90 days, then aggregated and anonymized.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Policy' LIMIT 1), '00000000-0000-0000-0000-000000000000'), NULL, NULL,
 '{"policyType": "retention_lifecycle", "enforcementLevel": "automated", "policyContent": "## Scope\nMarketing domain — raw/bronze event tables.\n\n## Rules\n1. Raw clickstream and campaign event data retained for 90 days.\n2. After 90 days, data must be aggregated to daily granularity and anonymized (remove user identifiers).\n3. Aggregated data retained for 3 years.\n4. Deletion jobs must run weekly.\n\n## Enforcement\nScheduled Databricks job manages TTL and aggregation.", "version": "v1.0", "retention_days": 90}',
 'active', 'system@demo', NOW() - INTERVAL '30 days', NOW() - INTERVAL '3 days'),
('0f100006-0000-4000-8000-000000000006',
 'IoT Telemetry Data Lifecycle',
 'IoT sensor readings retained at full resolution for 30 days, downsampled to 1-minute averages for 1 year, then purged.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Policy' LIMIT 1), '00000000-0000-0000-0000-000000000000'), NULL, NULL,
 '{"policyType": "retention_lifecycle", "enforcementLevel": "advisory", "policyContent": "## Scope\nIoT domain.\n\n## Rules\n1. Full-resolution telemetry: 30-day retention.\n2. 1-minute downsampled averages: 1-year retention.\n3. Device metadata retained indefinitely.\n4. Alert/anomaly events retained for 2 years.\n\n## Enforcement\nPending automation — currently manual.", "version": "v0.9"}',
 'draft', 'system@demo', NOW() - INTERVAL '15 days', NOW() - INTERVAL '1 day'),
('0f100007-0000-4000-8000-000000000007',
 'EU Customer Data ML Training Restriction',
 'EU customer data may not be used to train models for targeted advertising without explicit consent.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Policy' LIMIT 1), '00000000-0000-0000-0000-000000000000'), NULL, NULL,
 '{"policyType": "usage_purpose", "enforcementLevel": "mandatory", "policyContent": "## Scope\nCustomer and Marketing domains — datasets labeled as \"training datasets\" or \"ML outputs\".\n\n## Rules\n1. Datasets containing EU customer records (country in EU member states) MUST NOT be fed into advertising ML pipelines.\n2. Exception: explicit opt-in consent flag (consent_marketing_ml = true) is present and validated.\n3. All ML training jobs must log data lineage for audit.\n\n## Enforcement\nPipeline pre-checks validate consent flags before training.", "version": "v1.0", "regulation": "GDPR Art. 22"}',
 'active', 'system@demo', NOW() - INTERVAL '75 days', NOW() - INTERVAL '20 days'),
('0f100008-0000-4000-8000-000000000008',
 'Cross-Domain Data Sharing Approval',
 'Any data product shared across domain boundaries requires written approval from both domain owners.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Policy' LIMIT 1), '00000000-0000-0000-0000-000000000000'), NULL, NULL,
 '{"policyType": "custom", "enforcementLevel": "mandatory", "policyContent": "## Scope\nAll domains.\n\n## Rules\n1. Cross-domain data product subscriptions require approval from the source domain owner AND the consuming domain owner.\n2. Approval must be recorded in the system with justification.\n3. Re-approval required annually or when the data product version changes significantly.\n\n## Enforcement\nWorkflow-based approval in Ontos.", "version": "v1.0"}',
 'active', 'system@demo', NOW() - INTERVAL '40 days', NOW() - INTERVAL '8 days')
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 26. ENTITY RELATIONSHIPS (migrated from deprecated asset_relationships)
-- ============================================================================
-- Directed relationships between entities using the ontology-driven model.

INSERT INTO entity_relationships (id, source_type, source_id, target_type, target_id, relationship_type, properties, created_by, created_at) VALUES
-- Tables belong to Databricks Lakehouse system
('0f400001-0000-4000-8000-000000000001', 'Table', '0f300003-0000-4000-8000-000000000003', 'System', '0f300001-0000-4000-8000-000000000001', 'belongsToSystem', NULL, 'system@demo', NOW()),
('0f400002-0000-4000-8000-000000000002', 'Table', '0f300004-0000-4000-8000-000000000004', 'System', '0f300001-0000-4000-8000-000000000001', 'belongsToSystem', NULL, 'system@demo', NOW()),
('0f400003-0000-4000-8000-000000000003', 'Table', '02500001-0000-4000-8000-000000000001', 'System', '0f300001-0000-4000-8000-000000000001', 'belongsToSystem', NULL, 'system@demo', NOW()),
('0f400004-0000-4000-8000-000000000004', 'Table', '0f300006-0000-4000-8000-000000000006', 'System', '0f300001-0000-4000-8000-000000000001', 'belongsToSystem', NULL, 'system@demo', NOW()),

-- Dashboards belong to Power BI system
('0f400005-0000-4000-8000-000000000005', 'Dashboard', '0f300007-0000-4000-8000-000000000007', 'System', '0f300002-0000-4000-8000-000000000002', 'belongsToSystem', NULL, 'system@demo', NOW()),
('0f400006-0000-4000-8000-000000000006', 'Dashboard', '0f300008-0000-4000-8000-000000000008', 'System', '0f300002-0000-4000-8000-000000000002', 'belongsToSystem', NULL, 'system@demo', NOW()),

-- Dashboard consumes table data (business lineage)
('0f400007-0000-4000-8000-000000000007', 'Dashboard', '0f300007-0000-4000-8000-000000000007', 'Table', '0f300003-0000-4000-8000-000000000003', 'consumesFrom', '{"lineage_type": "business"}', 'system@demo', NOW()),
('0f400008-0000-4000-8000-000000000008', 'Dashboard', '0f300008-0000-4000-8000-000000000008', 'Table', '02500001-0000-4000-8000-000000000001', 'consumesFrom', '{"lineage_type": "business"}', 'system@demo', NOW()),

-- ML model consumes table
('0f400009-0000-4000-8000-000000000009', 'MLModel', '0f30000c-0000-4000-8000-000000000012', 'Table', '0f300003-0000-4000-8000-000000000003', 'consumesFrom', '{"purpose": "training"}', 'system@demo', NOW()),
('0f40000a-0000-4000-8000-000000000010', 'MLModel', '0f30000c-0000-4000-8000-000000000012', 'Table', '0f300004-0000-4000-8000-000000000004', 'consumesFrom', '{"purpose": "feature_store"}', 'system@demo', NOW()),

-- Stream feeds into table
('0f40000b-0000-4000-8000-000000000011', 'Stream', '0f30000b-0000-4000-8000-000000000011', 'Table', '0f300003-0000-4000-8000-000000000003', 'producesTo', '{"processing": "streaming_ingest"}', 'system@demo', NOW()),

-- Deprecated table replaced by new one — demonstrates the "replacedBy" pattern.
-- 02500009 ("Current Inventory", status=deprecated, analytics_catalog.supply_chain.inventory_current)
-- has been superseded by the curated 0f300004 ("lakehouse.retail.curated.inventory_levels").
('0f40000c-0000-4000-8000-000000000012', 'Table', '02500009-0000-4000-8000-000000000009', 'Table', '0f300004-0000-4000-8000-000000000004', 'replacedBy', '{"reason": "Migrated from analytics_catalog supply chain table to curated retail inventory_levels"}', 'system@demo', NOW()),

-- DataProducts deployed on systems
('0f40000d-0000-4000-8000-000000000013', 'DataProduct', '00700001-0000-4000-8000-000000000001', 'System', '0f300001-0000-4000-8000-000000000001', 'deployedOnSystem', NULL, 'system@demo', NOW()),
('0f40000e-0000-4000-8000-000000000014', 'DataProduct', '00700002-0000-4000-8000-000000000002', 'System', '0f300001-0000-4000-8000-000000000001', 'deployedOnSystem', NULL, 'system@demo', NOW()),
('0f40000f-0000-4000-8000-000000000015', 'DataProduct', '00700003-0000-4000-8000-000000000003', 'System', '0f300001-0000-4000-8000-000000000001', 'deployedOnSystem', NULL, 'system@demo', NOW()),
('0f400010-0000-4000-8000-000000000016', 'DataProduct', '00700004-0000-4000-8000-000000000004', 'System', '0f300001-0000-4000-8000-000000000001', 'deployedOnSystem', NULL, 'system@demo', NOW()),
('0f400011-0000-4000-8000-000000000017', 'DataProduct', '00700005-0000-4000-8000-000000000005', 'System', '0f300001-0000-4000-8000-000000000001', 'deployedOnSystem', NULL, 'system@demo', NOW()),
('0f400012-0000-4000-8000-000000000018', 'DataProduct', '00700006-0000-4000-8000-000000000006', 'System', '0f300001-0000-4000-8000-000000000001', 'deployedOnSystem', NULL, 'system@demo', NOW()),
('0f400013-0000-4000-8000-000000000019', 'DataProduct', '00700007-0000-4000-8000-000000000007', 'System', '0f300002-0000-4000-8000-000000000002', 'deployedOnSystem', NULL, 'system@demo', NOW()),

-- Datasets belong to Databricks Lakehouse system
('0f400014-0000-4000-8000-000000000020', 'Dataset', '02100001-0000-4000-8000-000000000001', 'System', '0f300001-0000-4000-8000-000000000001', 'belongsToSystem', NULL, 'system@demo', NOW()),
('0f400015-0000-4000-8000-000000000021', 'Dataset', '02100004-0000-4000-8000-000000000004', 'System', '0f300001-0000-4000-8000-000000000001', 'belongsToSystem', NULL, 'system@demo', NOW()),
('0f400016-0000-4000-8000-000000000022', 'Dataset', '02100007-0000-4000-8000-000000000007', 'System', '0f300001-0000-4000-8000-000000000001', 'belongsToSystem', NULL, 'system@demo', NOW()),

-- Stream belongs to Databricks Lakehouse system
('0f400017-0000-4000-8000-000000000023', 'Stream', '0f30000b-0000-4000-8000-000000000011', 'System', '0f300001-0000-4000-8000-000000000001', 'belongsToSystem', NULL, 'system@demo', NOW()),

-- ML Model belongs to Databricks Lakehouse system
('0f400018-0000-4000-8000-000000000024', 'MLModel', '0f30000c-0000-4000-8000-000000000012', 'System', '0f300001-0000-4000-8000-000000000001', 'belongsToSystem', NULL, 'system@demo', NOW()),

-- API Endpoint belongs to Databricks Lakehouse system
('0f400019-0000-4000-8000-000000000025', 'APIEndpoint', '0f300009-0000-4000-8000-000000000009', 'System', '0f300001-0000-4000-8000-000000000001', 'belongsToSystem', NULL, 'system@demo', NOW()),

-- hasColumn: pos_transactions (0f300003) columns
('0f600001-0000-4000-8000-000000000001', 'Table', '0f300003-0000-4000-8000-000000000003', 'Column', '0f500001-0000-4000-8000-000000000001', 'hasColumn', NULL, 'system@demo', NOW()),
('0f600002-0000-4000-8000-000000000002', 'Table', '0f300003-0000-4000-8000-000000000003', 'Column', '0f500002-0000-4000-8000-000000000002', 'hasColumn', NULL, 'system@demo', NOW()),
('0f600003-0000-4000-8000-000000000003', 'Table', '0f300003-0000-4000-8000-000000000003', 'Column', '0f500003-0000-4000-8000-000000000003', 'hasColumn', NULL, 'system@demo', NOW()),
('0f600004-0000-4000-8000-000000000004', 'Table', '0f300003-0000-4000-8000-000000000003', 'Column', '0f500004-0000-4000-8000-000000000004', 'hasColumn', NULL, 'system@demo', NOW()),

-- hasColumn: inventory_levels (0f300004) columns
('0f600005-0000-4000-8000-000000000005', 'Table', '0f300004-0000-4000-8000-000000000004', 'Column', '0f500005-0000-4000-8000-000000000005', 'hasColumn', NULL, 'system@demo', NOW()),
('0f600006-0000-4000-8000-000000000006', 'Table', '0f300004-0000-4000-8000-000000000004', 'Column', '0f500006-0000-4000-8000-000000000006', 'hasColumn', NULL, 'system@demo', NOW()),
('0f600007-0000-4000-8000-000000000007', 'Table', '0f300004-0000-4000-8000-000000000004', 'Column', '0f500007-0000-4000-8000-000000000007', 'hasColumn', NULL, 'system@demo', NOW()),
('0f600008-0000-4000-8000-000000000008', 'Table', '0f300004-0000-4000-8000-000000000004', 'Column', '0f500008-0000-4000-8000-000000000008', 'hasColumn', NULL, 'system@demo', NOW()),

-- hasColumn: Retail Events Stream (0250000e) columns
('0f600009-0000-4000-8000-000000000009', 'Table', '0250000e-0000-4000-8000-000000000014', 'Column', '0f500009-0000-4000-8000-000000000009', 'hasColumn', NULL, 'system@demo', NOW()),
('0f60000a-0000-4000-8000-000000000010', 'Table', '0250000e-0000-4000-8000-000000000014', 'Column', '0f50000a-0000-4000-8000-000000000010', 'hasColumn', NULL, 'system@demo', NOW()),
('0f60000b-0000-4000-8000-000000000011', 'Table', '0250000e-0000-4000-8000-000000000014', 'Column', '0f50000b-0000-4000-8000-000000000011', 'hasColumn', NULL, 'system@demo', NOW()),
('0f60000c-0000-4000-8000-000000000012', 'Table', '0250000e-0000-4000-8000-000000000014', 'Column', '0f50000c-0000-4000-8000-000000000012', 'hasColumn', NULL, 'system@demo', NOW()),

-- hasColumn: Sales Metrics MV (0250000f) columns
('0f60000d-0000-4000-8000-000000000013', 'View', '0250000f-0000-4000-8000-000000000015', 'Column', '0f50000d-0000-4000-8000-000000000013', 'hasColumn', NULL, 'system@demo', NOW()),
('0f60000e-0000-4000-8000-000000000014', 'View', '0250000f-0000-4000-8000-000000000015', 'Column', '0f50000e-0000-4000-8000-000000000014', 'hasColumn', NULL, 'system@demo', NOW()),
('0f60000f-0000-4000-8000-000000000015', 'View', '0250000f-0000-4000-8000-000000000015', 'Column', '0f50000f-0000-4000-8000-000000000015', 'hasColumn', NULL, 'system@demo', NOW()),
('0f600010-0000-4000-8000-000000000016', 'View', '0250000f-0000-4000-8000-000000000015', 'Column', '0f500010-0000-4000-8000-000000000016', 'hasColumn', NULL, 'system@demo', NOW()),

-- ============================================================================
-- 26b. BUSINESS LINEAGE RELATIONSHIPS
-- ============================================================================

-- BusinessTerm "Customer" relates to LogicalEntity "Customer"
('0fa00001-0000-4000-8000-000000000001', 'LegacyBusinessTerm', '0f700001-0000-4000-8000-000000000001', 'LogicalEntity', '0f800001-0000-4000-8000-000000000001', 'relatesTo', NULL, 'system@demo', NOW()),
-- BusinessTerm "Transaction" relates to LogicalEntity "Transaction"
('0fa00002-0000-4000-8000-000000000002', 'LegacyBusinessTerm', '0f700004-0000-4000-8000-000000000004', 'LogicalEntity', '0f800002-0000-4000-8000-000000000002', 'relatesTo', NULL, 'system@demo', NOW()),
-- BusinessTerm "Customer Lifetime Value" relates to LogicalEntity "Customer"
('0fa00003-0000-4000-8000-000000000003', 'LegacyBusinessTerm', '0f700002-0000-4000-8000-000000000002', 'LogicalEntity', '0f800001-0000-4000-8000-000000000001', 'relatesTo', NULL, 'system@demo', NOW()),

-- LogicalEntity "Customer" has attributes
('0fa00010-0000-4000-8000-000000000010', 'LogicalEntity', '0f800001-0000-4000-8000-000000000001', 'LogicalAttribute', '0f810001-0000-4000-8000-000000000001', 'hasLogicalAttribute', NULL, 'system@demo', NOW()),
('0fa00011-0000-4000-8000-000000000011', 'LogicalEntity', '0f800001-0000-4000-8000-000000000001', 'LogicalAttribute', '0f810002-0000-4000-8000-000000000002', 'hasLogicalAttribute', NULL, 'system@demo', NOW()),
('0fa00012-0000-4000-8000-000000000012', 'LogicalEntity', '0f800001-0000-4000-8000-000000000001', 'LogicalAttribute', '0f810003-0000-4000-8000-000000000003', 'hasLogicalAttribute', NULL, 'system@demo', NOW()),
('0fa00013-0000-4000-8000-000000000013', 'LogicalEntity', '0f800001-0000-4000-8000-000000000001', 'LogicalAttribute', '0f810004-0000-4000-8000-000000000004', 'hasLogicalAttribute', NULL, 'system@demo', NOW()),

-- LogicalEntity "Transaction" has attributes
('0fa00014-0000-4000-8000-000000000014', 'LogicalEntity', '0f800002-0000-4000-8000-000000000002', 'LogicalAttribute', '0f810005-0000-4000-8000-000000000005', 'hasLogicalAttribute', NULL, 'system@demo', NOW()),
('0fa00015-0000-4000-8000-000000000015', 'LogicalEntity', '0f800002-0000-4000-8000-000000000002', 'LogicalAttribute', '0f810006-0000-4000-8000-000000000006', 'hasLogicalAttribute', NULL, 'system@demo', NOW()),

-- LogicalAttribute "Customer.Id" implemented by Customer Master Data Dataset
('0fa00020-0000-4000-8000-000000000020', 'LogicalAttribute', '0f810001-0000-4000-8000-000000000001', 'Dataset', '02100001-0000-4000-8000-000000000001', 'implementedBy', NULL, 'system@demo', NOW()),
-- LogicalAttribute "Customer.Email" implemented by Customer Master Data Dataset
('0fa00021-0000-4000-8000-000000000021', 'LogicalAttribute', '0f810003-0000-4000-8000-000000000003', 'Dataset', '02100001-0000-4000-8000-000000000001', 'implementedBy', NULL, 'system@demo', NOW()),
-- LogicalAttribute "Transaction.Id" implemented by Sales Analytics Dataset
('0fa00022-0000-4000-8000-000000000022', 'LogicalAttribute', '0f810005-0000-4000-8000-000000000005', 'Dataset', '02100004-0000-4000-8000-000000000004', 'implementedBy', NULL, 'system@demo', NOW()),
-- LogicalAttribute "Transaction.Amount" implemented by Sales Analytics Dataset
('0fa00023-0000-4000-8000-000000000023', 'LogicalAttribute', '0f810006-0000-4000-8000-000000000006', 'Dataset', '02100004-0000-4000-8000-000000000004', 'implementedBy', NULL, 'system@demo', NOW()),

-- DataProduct "Customer Marketing Recommendations" exposes delivery channels
('0fa00030-0000-4000-8000-000000000030', 'DataProduct', '00700006-0000-4000-8000-000000000006', 'DeliveryChannel', '0f900001-0000-4000-8000-000000000001', 'exposes', NULL, 'system@demo', NOW()),
('0fa00031-0000-4000-8000-000000000031', 'DataProduct', '00700006-0000-4000-8000-000000000006', 'DeliveryChannel', '0f900002-0000-4000-8000-000000000002', 'exposes', NULL, 'system@demo', NOW()),
-- DataProduct "Retail Performance Dashboard" exposes delivery channels
('0fa00032-0000-4000-8000-000000000032', 'DataProduct', '00700002-0000-4000-8000-000000000002', 'DeliveryChannel', '0f900003-0000-4000-8000-000000000003', 'exposes', NULL, 'system@demo', NOW()),
-- DataProduct "Prepared Sales Transactions" exposes delivery channels
('0fa00033-0000-4000-8000-000000000033', 'DataProduct', '00700003-0000-4000-8000-000000000003', 'DeliveryChannel', '0f900004-0000-4000-8000-000000000004', 'exposes', NULL, 'system@demo', NOW()),

-- DataProduct dependencies (depends_on)
-- "Customer Marketing Recommendations" depends on "Prepared Sales Transactions"
('0fa00040-0000-4000-8000-000000000040', 'DataProduct', '00700006-0000-4000-8000-000000000006', 'DataProduct', '00700003-0000-4000-8000-000000000003', 'dependsOn', NULL, 'system@demo', NOW()),
-- "Retail Performance Dashboard" depends on "POS Transaction Stream"
('0fa00041-0000-4000-8000-000000000041', 'DataProduct', '00700002-0000-4000-8000-000000000002', 'DataProduct', '00700001-0000-4000-8000-000000000001', 'dependsOn', NULL, 'system@demo', NOW()),
-- "Demand Forecast" depends on "Inventory Optimization"
('0fa00042-0000-4000-8000-000000000042', 'DataProduct', '00700004-0000-4000-8000-000000000004', 'DataProduct', '00700005-0000-4000-8000-000000000005', 'dependsOn', NULL, 'system@demo', NOW()),

-- Policy "Customer PII Policy" applies to BusinessTerm "Customer" and LogicalAttributes
('0fa00050-0000-4000-8000-000000000050', 'Policy', '0f100001-0000-4000-8000-000000000001', 'LegacyBusinessTerm', '0f700001-0000-4000-8000-000000000001', 'appliesTo', NULL, 'system@demo', NOW()),
('0fa00051-0000-4000-8000-000000000051', 'Policy', '0f100001-0000-4000-8000-000000000001', 'LogicalAttribute', '0f810003-0000-4000-8000-000000000003', 'appliesTo', NULL, 'system@demo', NOW()),
('0fa00052-0000-4000-8000-000000000052', 'Policy', '0f100001-0000-4000-8000-000000000001', 'LogicalAttribute', '0f810004-0000-4000-8000-000000000004', 'appliesTo', NULL, 'system@demo', NOW()),

-- Delivery channels belong to systems
('0fa00060-0000-4000-8000-000000000060', 'DeliveryChannel', '0f900001-0000-4000-8000-000000000001', 'System', '0f300001-0000-4000-8000-000000000001', 'belongsToSystem', NULL, 'system@demo', NOW()),
('0fa00061-0000-4000-8000-000000000061', 'DeliveryChannel', '0f900002-0000-4000-8000-000000000002', 'System', '0f300001-0000-4000-8000-000000000001', 'belongsToSystem', NULL, 'system@demo', NOW()),

-- Policy attachments (migrated from policy_attachments table to entity_relationships)
-- Customer PII Policy → Customer domain, customer360 table, customer search API
('0f500001-0000-4000-8000-000000000051', 'Policy', '0f100001-0000-4000-8000-000000000001', 'DataDomain', '00000007-0000-4000-8000-000000000007', 'appliesTo', '{"notes": "Applies to all assets in the Customer domain"}', 'system@demo', NOW()),
('0f500002-0000-4000-8000-000000000052', 'Table', '02500001-0000-4000-8000-000000000001', 'Policy', '0f100001-0000-4000-8000-000000000001', 'attachedPolicy', '{"notes": "PII masking required for email, phone columns"}', 'system@demo', NOW()),
('0f500003-0000-4000-8000-000000000053', 'APIEndpoint', '0f300009-0000-4000-8000-000000000009', 'Policy', '0f100001-0000-4000-8000-000000000001', 'attachedPolicy', '{"notes": "API must enforce PII filtering"}', 'system@demo', NOW()),
-- Employee Data Access Policy → HR domain
('0f500004-0000-4000-8000-000000000054', 'Policy', '0f100002-0000-4000-8000-000000000002', 'DataDomain', '00000009-0000-4000-8000-000000000009', 'appliesTo', NULL, 'system@demo', NOW()),
-- Finance Zero-Null Policy → Finance domain, invoices table
('0f500005-0000-4000-8000-000000000055', 'Policy', '0f100003-0000-4000-8000-000000000003', 'DataDomain', '00000002-0000-4000-8000-000000000002', 'appliesTo', NULL, 'system@demo', NOW()),
('0f500006-0000-4000-8000-000000000056', 'Table', '0f300006-0000-4000-8000-000000000006', 'Policy', '0f100003-0000-4000-8000-000000000003', 'attachedPolicy', '{"notes": "Invoice.Id and Booking.Amount must be non-null"}', 'system@demo', NOW()),
-- Retail Completeness Policy → Retail Operations domain, POS transactions table, POS Transaction Stream DP
('0f500007-0000-4000-8000-000000000057', 'Policy', '0f100004-0000-4000-8000-000000000004', 'DataDomain', '0000000c-0000-4000-8000-000000000012', 'appliesTo', NULL, 'system@demo', NOW()),
('0f500008-0000-4000-8000-000000000058', 'Table', '0f300003-0000-4000-8000-000000000003', 'Policy', '0f100004-0000-4000-8000-000000000004', 'attachedPolicy', NULL, 'system@demo', NOW()),
('0f500009-0000-4000-8000-000000000059', 'Policy', '0f100004-0000-4000-8000-000000000004', 'DataProduct', '00700001-0000-4000-8000-000000000001', 'appliesTo', '{"notes": "Completeness validation on output port"}', 'system@demo', NOW()),
-- Marketing Retention Policy → Marketing domain, clickstream dataset
('0f50000a-0000-4000-8000-000000000060', 'Policy', '0f100005-0000-4000-8000-000000000005', 'DataDomain', '00000004-0000-4000-8000-000000000004', 'appliesTo', NULL, 'system@demo', NOW()),
('0f50000b-0000-4000-8000-000000000061', 'Dataset', '0f30000a-0000-4000-8000-000000000010', 'Policy', '0f100005-0000-4000-8000-000000000005', 'attachedPolicy', '{"notes": "Subject to 90-day TTL"}', 'system@demo', NOW()),
-- EU ML Training Restriction → Customer domain, Marketing domain
('0f50000c-0000-4000-8000-000000000062', 'Policy', '0f100007-0000-4000-8000-000000000007', 'DataDomain', '00000007-0000-4000-8000-000000000007', 'appliesTo', '{"notes": "EU customer data subject to consent checks"}', 'system@demo', NOW()),
('0f50000d-0000-4000-8000-000000000063', 'Policy', '0f100007-0000-4000-8000-000000000007', 'DataDomain', '00000004-0000-4000-8000-000000000004', 'appliesTo', '{"notes": "Training datasets in Marketing must check consent"}', 'system@demo', NOW()),
-- Cross-Domain Sharing → Core domain
('0f50000e-0000-4000-8000-000000000064', 'Policy', '0f100008-0000-4000-8000-000000000008', 'DataDomain', '00000001-0000-4000-8000-000000000001', 'appliesTo', '{"notes": "Applies to all cross-domain data product subscriptions"}', 'system@demo', NOW())

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 28. BUSINESS OWNERS (type=0f6)
-- ============================================================================
-- Ownership assignments linking users (with a business role) to various objects.
-- Includes both active and historical (removed) assignments.

INSERT INTO business_owners (id, object_type, object_id, user_email, user_name, role_id, is_active, assigned_at, removed_at, removal_reason, created_by, created_at, updated_at) VALUES

-- Data Domain owners
('0f600001-0000-4000-8000-000000000001', 'data_domain', '00000007-0000-4000-8000-000000000007', 'alice.chen@example.com',    'Alice Chen',    '0f000002-0000-4000-8000-000000000002', true,  NOW() - INTERVAL '180 days', NULL, NULL, 'system@demo', NOW(), NOW()),
('0f600002-0000-4000-8000-000000000002', 'data_domain', '00000002-0000-4000-8000-000000000002', 'bob.martinez@example.com',  'Bob Martinez',  '0f000002-0000-4000-8000-000000000002', true,  NOW() - INTERVAL '200 days', NULL, NULL, 'system@demo', NOW(), NOW()),
('0f600003-0000-4000-8000-000000000003', 'data_domain', '0000000c-0000-4000-8000-000000000012', 'carol.wu@example.com',      'Carol Wu',      '0f000002-0000-4000-8000-000000000002', true,  NOW() - INTERVAL '150 days', NULL, NULL, 'system@demo', NOW(), NOW()),
('0f600004-0000-4000-8000-000000000004', 'data_domain', '00000004-0000-4000-8000-000000000004', 'dave.johnson@example.com',  'Dave Johnson',  '0f000002-0000-4000-8000-000000000002', true,  NOW() - INTERVAL '90 days',  NULL, NULL, 'system@demo', NOW(), NOW()),

-- Data Product owners
('0f600005-0000-4000-8000-000000000005', 'data_product', '00700001-0000-4000-8000-000000000001', 'carol.wu@example.com',     'Carol Wu',      '0f000001-0000-4000-8000-000000000001', true,  NOW() - INTERVAL '120 days', NULL, NULL, 'system@demo', NOW(), NOW()),
('0f600006-0000-4000-8000-000000000006', 'data_product', '00700001-0000-4000-8000-000000000001', 'frank.lee@example.com',    'Frank Lee',     '0f000005-0000-4000-8000-000000000005', true,  NOW() - INTERVAL '120 days', NULL, NULL, 'system@demo', NOW(), NOW()),
('0f600007-0000-4000-8000-000000000007', 'data_product', '00700002-0000-4000-8000-000000000002', 'carol.wu@example.com',     'Carol Wu',      '0f000001-0000-4000-8000-000000000001', true,  NOW() - INTERVAL '100 days', NULL, NULL, 'system@demo', NOW(), NOW()),
('0f600008-0000-4000-8000-000000000008', 'data_product', '00700003-0000-4000-8000-000000000003', 'grace.kim@example.com',    'Grace Kim',     '0f000001-0000-4000-8000-000000000001', true,  NOW() - INTERVAL '80 days',  NULL, NULL, 'system@demo', NOW(), NOW()),
('0f600009-0000-4000-8000-000000000009', 'data_product', '00700006-0000-4000-8000-000000000006', 'dave.johnson@example.com', 'Dave Johnson',  '0f000001-0000-4000-8000-000000000001', true,  NOW() - INTERVAL '60 days',  NULL, NULL, 'system@demo', NOW(), NOW()),

-- Data Product — Business Sponsor
('0f60000a-0000-4000-8000-000000000010', 'data_product', '00700001-0000-4000-8000-000000000001', 'eva.director@example.com', 'Eva Director',  '0f000007-0000-4000-8000-000000000007', true,  NOW() - INTERVAL '120 days', NULL, NULL, 'system@demo', NOW(), NOW()),

-- Policy asset owners
('0f60000b-0000-4000-8000-000000000011', 'asset', '0f100001-0000-4000-8000-000000000001', 'alice.chen@example.com',   'Alice Chen',   '0f000001-0000-4000-8000-000000000001', true,  NOW() - INTERVAL '90 days',  NULL, NULL, 'system@demo', NOW(), NOW()),
('0f60000c-0000-4000-8000-000000000012', 'asset', '0f100003-0000-4000-8000-000000000003', 'bob.martinez@example.com', 'Bob Martinez', '0f000001-0000-4000-8000-000000000001', true,  NOW() - INTERVAL '60 days',  NULL, NULL, 'system@demo', NOW(), NOW()),
('0f60000d-0000-4000-8000-000000000013', 'asset', '0f100007-0000-4000-8000-000000000007', 'alice.chen@example.com',   'Alice Chen',   '0f00000a-0000-4000-8000-000000000010', true,  NOW() - INTERVAL '75 days',  NULL, NULL, 'system@demo', NOW(), NOW()),

-- Asset owners
('0f60000e-0000-4000-8000-000000000014', 'asset', '02500001-0000-4000-8000-000000000001', 'alice.chen@example.com',    'Alice Chen',    '0f000001-0000-4000-8000-000000000001', true,  NOW() - INTERVAL '60 days',  NULL, NULL, 'system@demo', NOW(), NOW()),
('0f60000f-0000-4000-8000-000000000015', 'asset', '02500001-0000-4000-8000-000000000001', 'frank.lee@example.com',     'Frank Lee',     '0f000005-0000-4000-8000-000000000005', true,  NOW() - INTERVAL '60 days',  NULL, NULL, 'system@demo', NOW(), NOW()),
('0f600010-0000-4000-8000-000000000016', 'asset', '0f300006-0000-4000-8000-000000000006', 'bob.martinez@example.com',  'Bob Martinez',  '0f000001-0000-4000-8000-000000000001', true,  NOW() - INTERVAL '45 days',  NULL, NULL, 'system@demo', NOW(), NOW()),
('0f600011-0000-4000-8000-000000000017', 'asset', '0f300007-0000-4000-8000-000000000007', 'hank.analyst@example.com',  'Hank Analyst',  '0f000008-0000-4000-8000-000000000008', true,  NOW() - INTERVAL '30 days',  NULL, NULL, 'system@demo', NOW(), NOW()),

-- Data Steward assignments
('0f600012-0000-4000-8000-000000000018', 'data_domain', '00000007-0000-4000-8000-000000000007', 'iris.steward@example.com', 'Iris Steward',  '0f000003-0000-4000-8000-000000000003', true,  NOW() - INTERVAL '150 days', NULL, NULL, 'system@demo', NOW(), NOW()),
('0f600013-0000-4000-8000-000000000019', 'data_domain', '0000000c-0000-4000-8000-000000000012', 'iris.steward@example.com', 'Iris Steward',  '0f000003-0000-4000-8000-000000000003', true,  NOW() - INTERVAL '100 days', NULL, NULL, 'system@demo', NOW(), NOW()),

-- Historical / removed owners (tracking ownership changes)
('0f600014-0000-4000-8000-000000000020', 'data_product', '00700001-0000-4000-8000-000000000001', 'old.owner@example.com',    'Old Owner',     '0f000001-0000-4000-8000-000000000001', false, NOW() - INTERVAL '300 days', NOW() - INTERVAL '120 days', 'Transferred ownership to Carol Wu upon team restructuring', 'system@demo', NOW() - INTERVAL '300 days', NOW() - INTERVAL '120 days'),
('0f600015-0000-4000-8000-000000000021', 'data_domain', '00000004-0000-4000-8000-000000000004', 'prev.owner@example.com',   'Prev Owner',    '0f000002-0000-4000-8000-000000000002', false, NOW() - INTERVAL '365 days', NOW() - INTERVAL '90 days',  'Left the company — domain ownership reassigned to Dave Johnson', 'system@demo', NOW() - INTERVAL '365 days', NOW() - INTERVAL '90 days'),

-- SLA Manager on a data product
('0f600016-0000-4000-8000-000000000022', 'data_product', '00700002-0000-4000-8000-000000000002', 'jack.ops@example.com',     'Jack Ops',      '0f000009-0000-4000-8000-000000000009', true,  NOW() - INTERVAL '50 days',  NULL, NULL, 'system@demo', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;


COMMIT;

-- ============================================================================
-- End of Demo Data
-- ============================================================================


-- ============================================================================
-- Domain associations (multi-domain assignment; replaces removed single-value
-- domain columns on teams/data_contracts/data_products/assets). Type code 031.
-- ============================================================================
INSERT INTO entity_domain_associations (id, domain_id, entity_id, entity_type, is_primary, assigned_by, assigned_at) VALUES
('03100001-0000-4000-8000-000000000001', '00000001-0000-4000-8000-000000000001', '00100001-0000-4000-8000-000000000001', 'team', true, 'system@demo', NOW()),
('03100002-0000-4000-8000-000000000002', '0000000d-0000-4000-8000-000000000013', '00100002-0000-4000-8000-000000000002', 'team', true, 'system@demo', NOW()),
('03100003-0000-4000-8000-000000000003', '00000008-0000-4000-8000-000000000008', '00100003-0000-4000-8000-000000000003', 'team', true, 'system@demo', NOW()),
('03100004-0000-4000-8000-000000000004', '0000000b-0000-4000-8000-000000000011', '00100004-0000-4000-8000-000000000004', 'team', true, 'system@demo', NOW()),
('03100005-0000-4000-8000-000000000005', '00000007-0000-4000-8000-000000000007', '00400001-0000-4000-8000-000000000001', 'data_contract', true, 'system@demo', NOW()),
('03100006-0000-4000-8000-000000000006', '00000008-0000-4000-8000-000000000008', '00400002-0000-4000-8000-000000000002', 'data_contract', true, 'system@demo', NOW()),
('03100007-0000-4000-8000-000000000007', '0000000b-0000-4000-8000-000000000011', '00400003-0000-4000-8000-000000000003', 'data_contract', true, 'system@demo', NOW()),
('03100008-0000-4000-8000-000000000008', '0000000a-0000-4000-8000-000000000010', '00400004-0000-4000-8000-000000000004', 'data_contract', true, 'system@demo', NOW()),
('03100009-0000-4000-8000-000000000009', '0000000a-0000-4000-8000-000000000010', '00400005-0000-4000-8000-000000000005', 'data_contract', true, 'system@demo', NOW()),
('0310000a-0000-4000-8000-000000000010', '00000002-0000-4000-8000-000000000002', '00400006-0000-4000-8000-000000000006', 'data_contract', true, 'system@demo', NOW()),
('0310000b-0000-4000-8000-000000000011', '00000006-0000-4000-8000-000000000006', '00400007-0000-4000-8000-000000000007', 'data_contract', true, 'system@demo', NOW()),
('0310000c-0000-4000-8000-000000000012', '0000000c-0000-4000-8000-000000000012', '00700001-0000-4000-8000-000000000001', 'data_product', true, 'system@demo', NOW()),
('0310000d-0000-4000-8000-000000000013', '0000000d-0000-4000-8000-000000000013', '00700002-0000-4000-8000-000000000002', 'data_product', true, 'system@demo', NOW()),
('0310000e-0000-4000-8000-000000000014', '0000000d-0000-4000-8000-000000000013', '00700003-0000-4000-8000-000000000003', 'data_product', true, 'system@demo', NOW()),
('0310000f-0000-4000-8000-000000000015', '00000006-0000-4000-8000-000000000006', '00700004-0000-4000-8000-000000000004', 'data_product', true, 'system@demo', NOW()),
('03100010-0000-4000-8000-000000000016', '0000000d-0000-4000-8000-000000000013', '00700005-0000-4000-8000-000000000005', 'data_product', true, 'system@demo', NOW()),
('03100011-0000-4000-8000-000000000017', '00000004-0000-4000-8000-000000000004', '00700006-0000-4000-8000-000000000006', 'data_product', true, 'system@demo', NOW()),
('03100012-0000-4000-8000-000000000018', '0000000d-0000-4000-8000-000000000013', '00700007-0000-4000-8000-000000000007', 'data_product', true, 'system@demo', NOW()),
('03100013-0000-4000-8000-000000000019', '00000001-0000-4000-8000-000000000001', '0f300001-0000-4000-8000-000000000001', 'asset', true, 'system@demo', NOW()),
('03100014-0000-4000-8000-000000000020', '00000001-0000-4000-8000-000000000001', '0f300002-0000-4000-8000-000000000002', 'asset', true, 'system@demo', NOW()),
('03100015-0000-4000-8000-000000000021', '0000000c-0000-4000-8000-000000000012', '0f300003-0000-4000-8000-000000000003', 'asset', true, 'system@demo', NOW()),
('03100016-0000-4000-8000-000000000022', '0000000c-0000-4000-8000-000000000012', '0f300004-0000-4000-8000-000000000004', 'asset', true, 'system@demo', NOW()),
('03100017-0000-4000-8000-000000000023', '00000002-0000-4000-8000-000000000002', '0f300006-0000-4000-8000-000000000006', 'asset', true, 'system@demo', NOW()),
('03100018-0000-4000-8000-000000000024', '0000000d-0000-4000-8000-000000000013', '0f300007-0000-4000-8000-000000000007', 'asset', true, 'system@demo', NOW()),
('03100019-0000-4000-8000-000000000025', '00000007-0000-4000-8000-000000000007', '0f300008-0000-4000-8000-000000000008', 'asset', true, 'system@demo', NOW()),
('0310001a-0000-4000-8000-000000000026', '00000007-0000-4000-8000-000000000007', '0f300009-0000-4000-8000-000000000009', 'asset', true, 'system@demo', NOW()),
('0310001b-0000-4000-8000-000000000027', '00000004-0000-4000-8000-000000000004', '0f30000a-0000-4000-8000-000000000010', 'asset', true, 'system@demo', NOW()),
('0310001c-0000-4000-8000-000000000028', '0000000a-0000-4000-8000-000000000010', '0f30000b-0000-4000-8000-000000000011', 'asset', true, 'system@demo', NOW()),
('0310001d-0000-4000-8000-000000000029', '0000000d-0000-4000-8000-000000000013', '0f30000c-0000-4000-8000-000000000012', 'asset', true, 'system@demo', NOW()),
('0310001e-0000-4000-8000-000000000030', '0000000c-0000-4000-8000-000000000012', '0f500001-0000-4000-8000-000000000001', 'asset', true, 'system@demo', NOW()),
('0310001f-0000-4000-8000-000000000031', '0000000c-0000-4000-8000-000000000012', '0f500002-0000-4000-8000-000000000002', 'asset', true, 'system@demo', NOW()),
('03100020-0000-4000-8000-000000000032', '0000000c-0000-4000-8000-000000000012', '0f500003-0000-4000-8000-000000000003', 'asset', true, 'system@demo', NOW()),
('03100021-0000-4000-8000-000000000033', '0000000c-0000-4000-8000-000000000012', '0f500004-0000-4000-8000-000000000004', 'asset', true, 'system@demo', NOW()),
('03100022-0000-4000-8000-000000000034', '0000000c-0000-4000-8000-000000000012', '0f500005-0000-4000-8000-000000000005', 'asset', true, 'system@demo', NOW()),
('03100023-0000-4000-8000-000000000035', '0000000c-0000-4000-8000-000000000012', '0f500006-0000-4000-8000-000000000006', 'asset', true, 'system@demo', NOW()),
('03100024-0000-4000-8000-000000000036', '0000000c-0000-4000-8000-000000000012', '0f500007-0000-4000-8000-000000000007', 'asset', true, 'system@demo', NOW()),
('03100025-0000-4000-8000-000000000037', '0000000c-0000-4000-8000-000000000012', '0f500008-0000-4000-8000-000000000008', 'asset', true, 'system@demo', NOW()),
('03100026-0000-4000-8000-000000000038', '0000000c-0000-4000-8000-000000000012', '0f500009-0000-4000-8000-000000000009', 'asset', true, 'system@demo', NOW()),
('03100027-0000-4000-8000-000000000039', '0000000c-0000-4000-8000-000000000012', '0f50000a-0000-4000-8000-000000000010', 'asset', true, 'system@demo', NOW()),
('03100028-0000-4000-8000-000000000040', '0000000c-0000-4000-8000-000000000012', '0f50000b-0000-4000-8000-000000000011', 'asset', true, 'system@demo', NOW()),
('03100029-0000-4000-8000-000000000041', '0000000c-0000-4000-8000-000000000012', '0f50000c-0000-4000-8000-000000000012', 'asset', true, 'system@demo', NOW()),
('0310002a-0000-4000-8000-000000000042', '0000000c-0000-4000-8000-000000000012', '0f50000d-0000-4000-8000-000000000013', 'asset', true, 'system@demo', NOW()),
('0310002b-0000-4000-8000-000000000043', '0000000c-0000-4000-8000-000000000012', '0f50000e-0000-4000-8000-000000000014', 'asset', true, 'system@demo', NOW()),
('0310002c-0000-4000-8000-000000000044', '0000000c-0000-4000-8000-000000000012', '0f50000f-0000-4000-8000-000000000015', 'asset', true, 'system@demo', NOW()),
('0310002d-0000-4000-8000-000000000045', '0000000c-0000-4000-8000-000000000012', '0f500010-0000-4000-8000-000000000016', 'asset', true, 'system@demo', NOW()),
('0310002e-0000-4000-8000-000000000046', '00000007-0000-4000-8000-000000000007', '0f700001-0000-4000-8000-000000000001', 'asset', true, 'system@demo', NOW()),
('0310002f-0000-4000-8000-000000000047', '00000007-0000-4000-8000-000000000007', '0f700002-0000-4000-8000-000000000002', 'asset', true, 'system@demo', NOW()),
('03100030-0000-4000-8000-000000000048', '00000007-0000-4000-8000-000000000007', '0f700003-0000-4000-8000-000000000003', 'asset', true, 'system@demo', NOW()),
('03100031-0000-4000-8000-000000000049', '0000000c-0000-4000-8000-000000000012', '0f700004-0000-4000-8000-000000000004', 'asset', true, 'system@demo', NOW()),
('03100032-0000-4000-8000-000000000050', '00000007-0000-4000-8000-000000000007', '0f800001-0000-4000-8000-000000000001', 'asset', true, 'system@demo', NOW()),
('03100033-0000-4000-8000-000000000051', '0000000c-0000-4000-8000-000000000012', '0f800002-0000-4000-8000-000000000002', 'asset', true, 'system@demo', NOW()),
('03100034-0000-4000-8000-000000000052', '00000007-0000-4000-8000-000000000007', '0f810001-0000-4000-8000-000000000001', 'asset', true, 'system@demo', NOW()),
('03100035-0000-4000-8000-000000000053', '00000007-0000-4000-8000-000000000007', '0f810002-0000-4000-8000-000000000002', 'asset', true, 'system@demo', NOW()),
('03100036-0000-4000-8000-000000000054', '00000007-0000-4000-8000-000000000007', '0f810003-0000-4000-8000-000000000003', 'asset', true, 'system@demo', NOW()),
('03100037-0000-4000-8000-000000000055', '00000007-0000-4000-8000-000000000007', '0f810004-0000-4000-8000-000000000004', 'asset', true, 'system@demo', NOW()),
('03100038-0000-4000-8000-000000000056', '0000000c-0000-4000-8000-000000000012', '0f810005-0000-4000-8000-000000000005', 'asset', true, 'system@demo', NOW()),
('03100039-0000-4000-8000-000000000057', '0000000c-0000-4000-8000-000000000012', '0f810006-0000-4000-8000-000000000006', 'asset', true, 'system@demo', NOW()),
('0310003a-0000-4000-8000-000000000058', '00000007-0000-4000-8000-000000000007', '0f900001-0000-4000-8000-000000000001', 'asset', true, 'system@demo', NOW()),
('0310003b-0000-4000-8000-000000000059', '00000007-0000-4000-8000-000000000007', '0f900002-0000-4000-8000-000000000002', 'asset', true, 'system@demo', NOW()),
('0310003c-0000-4000-8000-000000000060', '0000000c-0000-4000-8000-000000000012', '0f900003-0000-4000-8000-000000000003', 'asset', true, 'system@demo', NOW()),
('0310003d-0000-4000-8000-000000000061', '0000000c-0000-4000-8000-000000000012', '0f900004-0000-4000-8000-000000000004', 'asset', true, 'system@demo', NOW()),
('0310003e-0000-4000-8000-000000000062', '00000007-0000-4000-8000-000000000007', '0f100001-0000-4000-8000-000000000001', 'asset', true, 'system@demo', NOW()),
('0310003f-0000-4000-8000-000000000063', '00000009-0000-4000-8000-000000000009', '0f100002-0000-4000-8000-000000000002', 'asset', true, 'system@demo', NOW()),
('03100040-0000-4000-8000-000000000064', '00000002-0000-4000-8000-000000000002', '0f100003-0000-4000-8000-000000000003', 'asset', true, 'system@demo', NOW()),
('03100041-0000-4000-8000-000000000065', '0000000c-0000-4000-8000-000000000012', '0f100004-0000-4000-8000-000000000004', 'asset', true, 'system@demo', NOW()),
('03100042-0000-4000-8000-000000000066', '00000004-0000-4000-8000-000000000004', '0f100005-0000-4000-8000-000000000005', 'asset', true, 'system@demo', NOW()),
('03100043-0000-4000-8000-000000000067', '0000000a-0000-4000-8000-000000000010', '0f100006-0000-4000-8000-000000000006', 'asset', true, 'system@demo', NOW()),
('03100044-0000-4000-8000-000000000068', '00000007-0000-4000-8000-000000000007', '0f100007-0000-4000-8000-000000000007', 'asset', true, 'system@demo', NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- ASSET TAGS (#1422): assets carry their tags on the shared tag store
-- ============================================================================

INSERT INTO tags (id, name, description, possible_values, status, version, namespace_id, parent_id, created_by, created_at, updated_at) VALUES
('82acf988-3c12-5299-bef7-94c5f5e68325', 'customer', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('bdc5c02c-31f8-515d-b6cf-e159a60e15fd', 'master-data', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('13c40cde-6875-531a-a556-6c1dababe5c0', 'preferences', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('5b433572-4e08-55ec-9c4c-052a3de0b9dc', 'iot', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('1ad3ef60-1a2c-5a28-9379-a07bc5fcca90', 'devices', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('84eb7d17-ca9a-5fa1-a172-61f709d79891', 'telemetry', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('92b96538-e750-555e-a063-79735360f361', 'finance', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('a8678f42-cc6e-569c-b21b-05c837d53c82', 'transactions', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('67f782f1-37be-5a34-bdba-d2ef50998af2', 'sales', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('8fef9de5-b04e-5a78-aec2-054735e8d414', 'retail', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('68ddd06e-0c44-525b-9aab-3ee11facb05c', 'inventory', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('28fdfe74-cc2d-57d4-9412-6380944a61a0', 'supply-chain', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('ea3916a0-a2cf-570c-a521-b7a5765a74dc', 'production', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('250ef5bf-704e-5fb9-b2e0-fe4ed67e6a78', 'crm', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('d06ef142-2a7e-5646-8ba4-37e11392b232', 'snowflake', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('89e03b31-b775-59b3-b9f0-4545b695e36d', 'dimension', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('4b649d95-018c-51fe-96ca-4e3f6fd092e5', 'lookup', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('d639bde1-1c22-5788-9523-ac6f3a62c23d', 'reference', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('41b58fd7-dc47-5430-bfbd-9078cb103ac1', 'development', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('a4663b33-dc7e-509c-8036-d481f99f0eeb', 'view', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('93a107f4-f1b0-54ee-be93-65bda46cbe23', 'staging', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('186937a2-8e73-5032-bd88-dd331d3ed130', 'legacy', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('d6574aea-b43d-5847-a0f9-8e1faea43d60', 'materialized-view', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('f898dd3b-4277-5bf2-8549-f12b8091521e', 'dashboard', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('ae55d967-34bd-5e4e-ba13-86bc83c5584b', 'powerbi', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('51cb2a3d-a2f5-5aa3-a7f3-0e09a029c5c2', 'key', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('95c3152b-cd54-549c-84ee-3c8b7c5eb008', 'dev', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('17a45bc3-8f68-5b87-9b13-e2213615dbdd', 'fk', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('9093df89-3ef9-580c-a47b-9a1adad73c15', 'partition', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('6390b0b5-290c-517d-9a46-b6e8c541b91f', 'amount', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('7f483821-35bb-5a4e-ad6d-274b24ae2efb', 'customer-360', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('efbede67-b21c-5461-a408-edf01d2f3839', 'kpi', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('0f60256f-6f34-5b22-ba14-a97ae964c6c6', 'primary', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('71fad772-cdd7-5715-b9da-0783c68e85e4', 'curated', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('0552dd6d-0a2d-5131-a770-1cbc6094ab24', 'pii-free', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('e11c8720-fb07-57b3-b0ed-a1dd56a81562', 'sox-compliant', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('6dea2cf7-bb79-5eac-81ee-35d0e25c69e4', 'executive', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('b7c720ea-18c0-544b-bf19-b8a147677205', 'ml-driven', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('85e69198-4411-5ef5-9e8c-27601670864b', 'api', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('3336c1cc-2ac4-59cc-833a-f46e95d58193', 'raw', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('027001fd-16bd-553d-a19a-4f844ca568fc', 'marketing', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('87a735d1-444e-56c0-91e1-10fa4748a879', 'clickstream', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('3a184113-6106-5867-96ba-da09020a2a99', 'ml', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('b9c2e92d-56a3-50ef-9a58-6e9c095c4a5b', 'forecasting', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('a82935fc-6c52-5ee7-9442-6b20bb990d98', 'financial', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('fd63bb80-627e-5d8e-b6b6-4ef9dfe92c2c', 'core-entity', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('c991a466-e843-576e-8bc6-596517fe04f5', 'segmentation', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('6f4d62cc-fa75-5c5b-9251-41e8a05f2588', 'cdm', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('591a3c2b-c030-5763-94ff-6a9a35fda558', 'logical-model', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('ba6e1769-d0e8-5417-ac0c-570bc4db6471', 'identifier', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('19739d3e-765e-50e5-8ef4-67deaec78a7c', 'contact', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('116e6151-0ce5-5c13-8536-595dd07e55e8', 'report', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('fdd75abc-96f1-5c5c-85a2-dacc332ddbc7', 'partner', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('80bdc321-39aa-53ab-8334-04ad79cb55b2', 'export', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('c576f5b8-8cdf-576d-b1c7-949f6860fce3', 'access-privacy', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('1a002eb6-5103-5a83-a6fd-782537c71b11', 'mandatory', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('44298f95-5b33-5915-a3f6-e6906d6d92a6', 'hr', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('c7a9ef53-8e2b-5e86-b758-e237116f1660', 'data-quality', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('0311b4cd-f7c6-5d5f-9ca8-20df1470050b', 'automated', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('9c4218c0-18e2-516f-93aa-b3bcfc1654bb', 'retention', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('2d1c7f2f-10d1-50e9-bcc2-7ca0af34e6ac', 'advisory', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('85db0750-b51b-5010-8772-09359538ffa7', 'draft', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('a069828e-652f-54a4-8877-29e724565506', 'usage-purpose', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('e3c3d067-d913-5908-a4b6-86fb7c185cb0', 'custom', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('c255e87d-5cf8-5ba6-baae-b9415eed8125', 'cross-domain', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW())
ON CONFLICT DO NOTHING;

INSERT INTO entity_tag_associations (id, tag_id, entity_id, entity_type, assigned_value, assigned_by, assigned_at) VALUES
('5979d46b-f3d3-5cff-ace0-b11936750401', (SELECT id FROM tags WHERE name = 'customer' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02100001-0000-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('8893a716-3c44-55e3-9fa0-933cd3c74cfa', (SELECT id FROM tags WHERE name = 'master-data' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02100001-0000-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('f540defe-e800-5ee8-952f-bc8db57d0be1', (SELECT id FROM tags WHERE name = 'pii' AND namespace_id = '02600101-0000-4000-8000-000000000002'), '02100001-0000-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('29d3a4a0-3424-579f-883e-f7bf304fc9a4', (SELECT id FROM tags WHERE name = 'customer' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02100002-0000-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('c3b1762b-8954-52fe-a144-ddfc510bfc1d', (SELECT id FROM tags WHERE name = 'analytics' AND namespace_id = '02600103-0000-4000-8000-000000000004'), '02100002-0000-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('26b4cb15-ee4a-5ca6-8645-e9a8a7971f24', (SELECT id FROM tags WHERE name = 'customer' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02100003-0000-4000-8000-000000000003', 'asset', NULL, 'system@demo', NOW()),
('d0c3679e-1a25-5e17-bf53-4af30bd93f97', (SELECT id FROM tags WHERE name = 'preferences' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02100003-0000-4000-8000-000000000003', 'asset', NULL, 'system@demo', NOW()),
('6a000957-ad05-546b-9f5f-0c3902be4dd2', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02100004-0000-4000-8000-000000000004', 'asset', NULL, 'system@demo', NOW()),
('3a74ad4b-9e8d-5ed0-bbad-46e52f795642', (SELECT id FROM tags WHERE name = 'devices' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02100004-0000-4000-8000-000000000004', 'asset', NULL, 'system@demo', NOW()),
('fb12964d-f84f-582e-be98-ba01fb1f4085', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02100005-0000-4000-8000-000000000005', 'asset', NULL, 'system@demo', NOW()),
('79da49ed-3007-5028-bdd1-9069c7f02d91', (SELECT id FROM tags WHERE name = 'telemetry' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02100005-0000-4000-8000-000000000005', 'asset', NULL, 'system@demo', NOW()),
('5e3b6bcc-b16e-523a-8d8a-843092b94268', (SELECT id FROM tags WHERE name = 'streaming' AND namespace_id = '02600102-0000-4000-8000-000000000003'), '02100005-0000-4000-8000-000000000005', 'asset', NULL, 'system@demo', NOW()),
('b5df2680-f3cf-555b-84c2-6e22442fd14a', (SELECT id FROM tags WHERE name = 'finance' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02100006-0000-4000-8000-000000000006', 'asset', NULL, 'system@demo', NOW()),
('db1e69f9-b369-50cc-a30f-daa4f01b79d9', (SELECT id FROM tags WHERE name = 'transactions' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02100006-0000-4000-8000-000000000006', 'asset', NULL, 'system@demo', NOW()),
('a7488e80-01e4-55f4-91c9-0af9b264010a', (SELECT id FROM tags WHERE name = 'sales' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02100007-0000-4000-8000-000000000007', 'asset', NULL, 'system@demo', NOW()),
('b5e5d0c0-98ca-50b4-9c43-51f29f16d56a', (SELECT id FROM tags WHERE name = 'analytics' AND namespace_id = '02600103-0000-4000-8000-000000000004'), '02100007-0000-4000-8000-000000000007', 'asset', NULL, 'system@demo', NOW()),
('5639665b-0717-5084-93fc-56ba01cd7eda', (SELECT id FROM tags WHERE name = 'retail' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02100007-0000-4000-8000-000000000007', 'asset', NULL, 'system@demo', NOW()),
('9e8e00b5-b948-530b-8b76-fe4662d1e6d7', (SELECT id FROM tags WHERE name = 'inventory' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02100008-0000-4000-8000-000000000008', 'asset', NULL, 'system@demo', NOW()),
('d257685d-700f-5814-b335-670bf0caf708', (SELECT id FROM tags WHERE name = 'supply-chain' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02100008-0000-4000-8000-000000000008', 'asset', NULL, 'system@demo', NOW()),
('82d25762-4068-5f69-8103-9b4d6ddcf843', (SELECT id FROM tags WHERE name = 'production' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02500001-0000-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('9897e17f-576b-5dd9-b3f2-1341a9f44faf', (SELECT id FROM tags WHERE name = 'crm' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02500001-0000-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('6214ae24-d6c9-5de9-9dcc-7f3f2a1a6234', (SELECT id FROM tags WHERE name = 'production' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02500002-0000-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('d2a61180-c977-55bb-8591-316d23abae29', (SELECT id FROM tags WHERE name = 'snowflake' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02500002-0000-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('9bfd9824-6707-5481-bb17-be56971354eb', (SELECT id FROM tags WHERE name = 'dimension' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0250000a-0000-4000-8000-000000000010', 'asset', NULL, 'system@demo', NOW()),
('4626da41-e794-5f1a-8933-2b59ea7db692', (SELECT id FROM tags WHERE name = 'crm' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0250000a-0000-4000-8000-000000000010', 'asset', NULL, 'system@demo', NOW()),
('f56b6d49-a844-5ec5-8c19-34987e675fd5', (SELECT id FROM tags WHERE name = 'lookup' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0250000b-0000-4000-8000-000000000011', 'asset', NULL, 'system@demo', NOW()),
('5e15655d-7d19-5d42-aaf3-d1765cdb7e70', (SELECT id FROM tags WHERE name = 'reference' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0250000b-0000-4000-8000-000000000011', 'asset', NULL, 'system@demo', NOW()),
('85a7d0aa-34b0-5893-864d-0427a699c0fc', (SELECT id FROM tags WHERE name = 'development' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02500003-0000-4000-8000-000000000003', 'asset', NULL, 'system@demo', NOW()),
('cbd36dce-de98-54fb-9b54-4734008e7e47', (SELECT id FROM tags WHERE name = 'crm' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02500003-0000-4000-8000-000000000003', 'asset', NULL, 'system@demo', NOW()),
('6dd51e51-b64f-5513-af1a-e1d6939e16c3', (SELECT id FROM tags WHERE name = 'production' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02500004-0000-4000-8000-000000000004', 'asset', NULL, 'system@demo', NOW()),
('489d370a-088f-5788-b33c-2733eaade4ab', (SELECT id FROM tags WHERE name = 'view' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02500004-0000-4000-8000-000000000004', 'asset', NULL, 'system@demo', NOW()),
('45483b2c-a68f-57f0-bca4-f3d82eb2d353', (SELECT id FROM tags WHERE name = 'crm' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02500004-0000-4000-8000-000000000004', 'asset', NULL, 'system@demo', NOW()),
('0c7bcd6b-0af1-529f-9b8d-7d2ba2cd4fe8', (SELECT id FROM tags WHERE name = 'production' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02500005-0000-4000-8000-000000000005', 'asset', NULL, 'system@demo', NOW()),
('52eb16bc-2054-54c4-ac2f-7c46d30c6a35', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02500005-0000-4000-8000-000000000005', 'asset', NULL, 'system@demo', NOW()),
('398630d6-1342-527d-a770-132cd3cd07d0', (SELECT id FROM tags WHERE name = 'development' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02500006-0000-4000-8000-000000000006', 'asset', NULL, 'system@demo', NOW()),
('28198b18-3504-55bf-8271-056af1aafb24', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02500006-0000-4000-8000-000000000006', 'asset', NULL, 'system@demo', NOW()),
('bcfa97aa-f005-5dd3-a9de-e3687e699b0d', (SELECT id FROM tags WHERE name = 'dimension' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0250000c-0000-4000-8000-000000000012', 'asset', NULL, 'system@demo', NOW()),
('3458aed8-a0c2-5435-a38e-1d0c063270b9', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0250000c-0000-4000-8000-000000000012', 'asset', NULL, 'system@demo', NOW()),
('0a3c6c48-3902-5550-aedf-fc5354386408', (SELECT id FROM tags WHERE name = 'staging' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0250000d-0000-4000-8000-000000000013', 'asset', NULL, 'system@demo', NOW()),
('c0fe82ea-5e01-5d8a-a522-f9f38a3272e9', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0250000d-0000-4000-8000-000000000013', 'asset', NULL, 'system@demo', NOW()),
('80e1fa7c-0ea8-5c57-9bfa-25cec58b5c8e', (SELECT id FROM tags WHERE name = 'streaming' AND namespace_id = '02600102-0000-4000-8000-000000000003'), '0250000d-0000-4000-8000-000000000013', 'asset', NULL, 'system@demo', NOW()),
('bda812d2-be09-5a7a-85e9-ff53d98b7fe7', (SELECT id FROM tags WHERE name = 'production' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02500007-0000-4000-8000-000000000007', 'asset', NULL, 'system@demo', NOW()),
('585ae45e-7e5a-5b24-8f5c-0e8301ee683f', (SELECT id FROM tags WHERE name = 'telemetry' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02500007-0000-4000-8000-000000000007', 'asset', NULL, 'system@demo', NOW()),
('fee258be-4792-5f1f-a95d-ad51a09a8597', (SELECT id FROM tags WHERE name = 'streaming' AND namespace_id = '02600102-0000-4000-8000-000000000003'), '02500007-0000-4000-8000-000000000007', 'asset', NULL, 'system@demo', NOW()),
('31f99903-27f5-511b-9ab8-eb0200838bff', (SELECT id FROM tags WHERE name = 'development' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02500008-0000-4000-8000-000000000008', 'asset', NULL, 'system@demo', NOW()),
('750bb596-8f19-5e9a-8330-25d4a7e87c45', (SELECT id FROM tags WHERE name = 'finance' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02500008-0000-4000-8000-000000000008', 'asset', NULL, 'system@demo', NOW()),
('cf297503-dfba-576a-97a8-aaa21875eeec', (SELECT id FROM tags WHERE name = 'legacy' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02500009-0000-4000-8000-000000000009', 'asset', NULL, 'system@demo', NOW()),
('3f795208-48f2-52e6-bc8f-b993a3e4e6c8', (SELECT id FROM tags WHERE name = 'supply-chain' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02500009-0000-4000-8000-000000000009', 'asset', NULL, 'system@demo', NOW()),
('767061ed-bc1d-5ab0-abdc-262a97c31013', (SELECT id FROM tags WHERE name = 'streaming' AND namespace_id = '02600102-0000-4000-8000-000000000003'), '0250000e-0000-4000-8000-000000000014', 'asset', NULL, 'system@demo', NOW()),
('b1c8920c-4641-5ee2-89eb-761996070576', (SELECT id FROM tags WHERE name = 'retail' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0250000e-0000-4000-8000-000000000014', 'asset', NULL, 'system@demo', NOW()),
('1eea03ff-e837-5266-94de-4ae5d8a96865', (SELECT id FROM tags WHERE name = 'materialized-view' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0250000f-0000-4000-8000-000000000015', 'asset', NULL, 'system@demo', NOW()),
('1d9d2303-66e5-5f98-a017-beb8ac912645', (SELECT id FROM tags WHERE name = 'analytics' AND namespace_id = '02600103-0000-4000-8000-000000000004'), '0250000f-0000-4000-8000-000000000015', 'asset', NULL, 'system@demo', NOW()),
('4b8b27e8-f8be-5bda-8669-eb85e6643fd7', (SELECT id FROM tags WHERE name = 'dashboard' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02500010-0000-4000-8000-000000000016', 'asset', NULL, 'system@demo', NOW()),
('75c79d0a-9538-51d0-acbe-8f316ccf51ef', (SELECT id FROM tags WHERE name = 'customer' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02500010-0000-4000-8000-000000000016', 'asset', NULL, 'system@demo', NOW()),
('d74ac661-92b4-5b69-9767-66e2501123ea', (SELECT id FROM tags WHERE name = 'powerbi' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '02500011-0000-4000-8000-000000000017', 'asset', NULL, 'system@demo', NOW()),
('b4bcf5b4-df31-5144-86f9-fa1d558237f7', (SELECT id FROM tags WHERE name = 'analytics' AND namespace_id = '02600103-0000-4000-8000-000000000004'), '02500011-0000-4000-8000-000000000017', 'asset', NULL, 'system@demo', NOW()),
('b54eddb5-3ab9-5c05-b6d5-bf52fe6e3ff8', (SELECT id FROM tags WHERE name = 'pii' AND namespace_id = '02600101-0000-4000-8000-000000000002'), '0f520001-0000-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('a51e049e-7688-508a-beb6-bbb6221694a2', (SELECT id FROM tags WHERE name = 'key' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520001-0000-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('dc622c07-0cdf-5cf8-be07-d80a81447051', (SELECT id FROM tags WHERE name = 'pii' AND namespace_id = '02600101-0000-4000-8000-000000000002'), '0f520002-0000-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('7aa40f3f-6a67-53a5-ba0f-116cddd7afe5', (SELECT id FROM tags WHERE name = 'pii' AND namespace_id = '02600101-0000-4000-8000-000000000002'), '0f520003-0000-4000-8000-000000000003', 'asset', NULL, 'system@demo', NOW()),
('6f31a295-d92a-5481-ab46-e4a83588c60f', (SELECT id FROM tags WHERE name = 'pii' AND namespace_id = '02600101-0000-4000-8000-000000000002'), '0f520004-0000-4000-8000-000000000004', 'asset', NULL, 'system@demo', NOW()),
('5159753a-9946-5082-89ca-84e2347a34fc', (SELECT id FROM tags WHERE name = 'pii' AND namespace_id = '02600101-0000-4000-8000-000000000002'), '0f520011-0000-4000-8000-000000000011', 'asset', NULL, 'system@demo', NOW()),
('b7c77fa3-4c2f-50f4-9baa-33d51e3cccde', (SELECT id FROM tags WHERE name = 'key' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520011-0000-4000-8000-000000000011', 'asset', NULL, 'system@demo', NOW()),
('2286698b-d588-53f5-a3fc-d7011dec20c6', (SELECT id FROM tags WHERE name = 'snowflake' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520011-0000-4000-8000-000000000011', 'asset', NULL, 'system@demo', NOW()),
('9d7bd5f2-7254-55a8-ab70-7dbabec1414f', (SELECT id FROM tags WHERE name = 'pii' AND namespace_id = '02600101-0000-4000-8000-000000000002'), '0f520012-0000-4000-8000-000000000012', 'asset', NULL, 'system@demo', NOW()),
('90ade9ca-8059-5e33-b145-43b5ee0f11fc', (SELECT id FROM tags WHERE name = 'snowflake' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520012-0000-4000-8000-000000000012', 'asset', NULL, 'system@demo', NOW()),
('9c919d50-c667-54f4-b4f3-08132f58a164', (SELECT id FROM tags WHERE name = 'pii' AND namespace_id = '02600101-0000-4000-8000-000000000002'), '0f520013-0000-4000-8000-000000000013', 'asset', NULL, 'system@demo', NOW()),
('6d209f68-8fa6-5c34-b421-6ebfd2598bc5', (SELECT id FROM tags WHERE name = 'snowflake' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520013-0000-4000-8000-000000000013', 'asset', NULL, 'system@demo', NOW()),
('c07a12e1-7cf4-5189-9b6a-071660115977', (SELECT id FROM tags WHERE name = 'snowflake' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520014-0000-4000-8000-000000000014', 'asset', NULL, 'system@demo', NOW()),
('41684c8c-01ef-535f-a5ba-08684ac2b0f5', (SELECT id FROM tags WHERE name = 'dev' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520021-0000-4000-8000-000000000021', 'asset', NULL, 'system@demo', NOW()),
('5ce435a6-a9f9-52d4-8613-ae709fe35b45', (SELECT id FROM tags WHERE name = 'key' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520021-0000-4000-8000-000000000021', 'asset', NULL, 'system@demo', NOW()),
('de423b2e-b9c7-5bc5-900e-8ff09ab6b70c', (SELECT id FROM tags WHERE name = 'dev' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520022-0000-4000-8000-000000000022', 'asset', NULL, 'system@demo', NOW()),
('c2d29196-e807-5608-92ad-9d4ffaaf8ae7', (SELECT id FROM tags WHERE name = 'dev' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520023-0000-4000-8000-000000000023', 'asset', NULL, 'system@demo', NOW()),
('b92c1013-6b0f-5c2d-b1c2-9b7685b30533', (SELECT id FROM tags WHERE name = 'dev' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520024-0000-4000-8000-000000000024', 'asset', NULL, 'system@demo', NOW()),
('0dcca1fe-543d-5ab5-a024-d6e7ad9e4d1e', (SELECT id FROM tags WHERE name = 'fk' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520031-0000-4000-8000-000000000031', 'asset', NULL, 'system@demo', NOW()),
('cdddf214-986b-5a27-ba86-da4697731ce5', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520041-0000-4000-8000-000000000041', 'asset', NULL, 'system@demo', NOW()),
('3bc1d982-11f1-5c01-8516-d811bffe9294', (SELECT id FROM tags WHERE name = 'key' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520041-0000-4000-8000-000000000041', 'asset', NULL, 'system@demo', NOW()),
('f3c1e44d-2c93-58d0-9675-2bb475ab3b9d', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520042-0000-4000-8000-000000000042', 'asset', NULL, 'system@demo', NOW()),
('dda5ff0a-c26d-5e5e-8bb3-e2ee96c72119', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520043-0000-4000-8000-000000000043', 'asset', NULL, 'system@demo', NOW()),
('099536be-20ab-5598-bb31-05d02ac473b3', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520044-0000-4000-8000-000000000044', 'asset', NULL, 'system@demo', NOW()),
('fe46e2b9-e07d-5b7b-94fc-24c08429e3c9', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520051-0000-4000-8000-000000000051', 'asset', NULL, 'system@demo', NOW()),
('c46f53a5-f16e-5640-a602-077efbec22a5', (SELECT id FROM tags WHERE name = 'dev' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520051-0000-4000-8000-000000000051', 'asset', NULL, 'system@demo', NOW()),
('fc23cf8c-3079-5e3c-939e-c657b3c23e1c', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520052-0000-4000-8000-000000000052', 'asset', NULL, 'system@demo', NOW()),
('eb1a66f4-8499-50ee-b9d4-e3c6178f68a5', (SELECT id FROM tags WHERE name = 'dev' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520052-0000-4000-8000-000000000052', 'asset', NULL, 'system@demo', NOW()),
('0de6a3b9-43ed-55c0-bd08-9751f77151ac', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520053-0000-4000-8000-000000000053', 'asset', NULL, 'system@demo', NOW()),
('a763e131-8ee2-50af-9cb5-2c7381a1292a', (SELECT id FROM tags WHERE name = 'dev' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520053-0000-4000-8000-000000000053', 'asset', NULL, 'system@demo', NOW()),
('c84b9a3f-3a6e-5a72-ae69-6d946860765e', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520061-0000-4000-8000-000000000061', 'asset', NULL, 'system@demo', NOW()),
('275e37a9-45b8-5276-a3c2-14659bfbaf26', (SELECT id FROM tags WHERE name = 'telemetry' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520061-0000-4000-8000-000000000061', 'asset', NULL, 'system@demo', NOW()),
('17eb485b-a7ab-54ac-b670-abef719c3f23', (SELECT id FROM tags WHERE name = 'key' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520061-0000-4000-8000-000000000061', 'asset', NULL, 'system@demo', NOW()),
('19fba0d4-924c-51a1-a714-4c5dbac2e20b', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520062-0000-4000-8000-000000000062', 'asset', NULL, 'system@demo', NOW()),
('d0e850e3-81fe-51eb-9d53-5c16864f6a4c', (SELECT id FROM tags WHERE name = 'telemetry' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520062-0000-4000-8000-000000000062', 'asset', NULL, 'system@demo', NOW()),
('0eec1d38-2a66-5b71-b293-89087b83e7d2', (SELECT id FROM tags WHERE name = 'fk' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520062-0000-4000-8000-000000000062', 'asset', NULL, 'system@demo', NOW()),
('9850cc5d-fcc8-5d2f-9a91-446856a01d45', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520063-0000-4000-8000-000000000063', 'asset', NULL, 'system@demo', NOW()),
('b3de2c81-173e-55d7-a29d-2ce08408da36', (SELECT id FROM tags WHERE name = 'telemetry' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520063-0000-4000-8000-000000000063', 'asset', NULL, 'system@demo', NOW()),
('8af71d83-7a87-5fcc-b246-2c5de39e5045', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520064-0000-4000-8000-000000000064', 'asset', NULL, 'system@demo', NOW()),
('36120aa3-9a05-5d03-9eda-55e4030f3769', (SELECT id FROM tags WHERE name = 'telemetry' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520064-0000-4000-8000-000000000064', 'asset', NULL, 'system@demo', NOW()),
('1a99b48c-c1ca-5661-856d-36d5a3f5f043', (SELECT id FROM tags WHERE name = 'partition' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520064-0000-4000-8000-000000000064', 'asset', NULL, 'system@demo', NOW()),
('3c77835e-f780-507c-97cc-1c21fb3837b0', (SELECT id FROM tags WHERE name = 'finance' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520071-0000-4000-8000-000000000071', 'asset', NULL, 'system@demo', NOW()),
('5b61fc31-53ac-52c4-a080-7058ae997fe9', (SELECT id FROM tags WHERE name = 'key' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520071-0000-4000-8000-000000000071', 'asset', NULL, 'system@demo', NOW()),
('9e7aed36-b1b1-58ee-b4d7-fb1a4c000e47', (SELECT id FROM tags WHERE name = 'finance' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520072-0000-4000-8000-000000000072', 'asset', NULL, 'system@demo', NOW()),
('91c6e1a0-183a-59f6-b028-7ddf4cb2c884', (SELECT id FROM tags WHERE name = 'fk' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520072-0000-4000-8000-000000000072', 'asset', NULL, 'system@demo', NOW()),
('bac22031-8521-5821-8fdc-73e457ce170b', (SELECT id FROM tags WHERE name = 'finance' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520073-0000-4000-8000-000000000073', 'asset', NULL, 'system@demo', NOW()),
('70699f6a-ca6d-57be-9300-4fc93e938c5c', (SELECT id FROM tags WHERE name = 'amount' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520073-0000-4000-8000-000000000073', 'asset', NULL, 'system@demo', NOW()),
('1da9455e-da37-5cd7-9e3a-8f65df2f3ab1', (SELECT id FROM tags WHERE name = 'finance' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520074-0000-4000-8000-000000000074', 'asset', NULL, 'system@demo', NOW()),
('6a5d47f4-9b9f-54cd-8916-a27015ff072a', (SELECT id FROM tags WHERE name = 'finance' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520075-0000-4000-8000-000000000075', 'asset', NULL, 'system@demo', NOW()),
('bfa1c929-3f47-5dca-97ef-d86da7334549', (SELECT id FROM tags WHERE name = 'partition' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520075-0000-4000-8000-000000000075', 'asset', NULL, 'system@demo', NOW()),
('0073d485-2329-51ca-9932-510c246df54e', (SELECT id FROM tags WHERE name = 'supply-chain' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520081-0000-4000-8000-000000000081', 'asset', NULL, 'system@demo', NOW()),
('3dca6f7d-1715-5ec0-8d71-bb264eb6845c', (SELECT id FROM tags WHERE name = 'deprecated' AND namespace_id = '02600100-0000-4000-8000-000000000001'), '0f520081-0000-4000-8000-000000000081', 'asset', NULL, 'system@demo', NOW()),
('6acb5e3d-9ddb-5042-a153-a19797ed568d', (SELECT id FROM tags WHERE name = 'key' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520081-0000-4000-8000-000000000081', 'asset', NULL, 'system@demo', NOW()),
('87b31d9a-6c89-54ab-b084-3c7a82213b0e', (SELECT id FROM tags WHERE name = 'supply-chain' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520082-0000-4000-8000-000000000082', 'asset', NULL, 'system@demo', NOW()),
('260fdd3e-5b79-5043-8f69-a336cb01e79a', (SELECT id FROM tags WHERE name = 'deprecated' AND namespace_id = '02600100-0000-4000-8000-000000000001'), '0f520082-0000-4000-8000-000000000082', 'asset', NULL, 'system@demo', NOW()),
('474ff4fe-91a6-5eba-9ec0-ff6a7a1dd47b', (SELECT id FROM tags WHERE name = 'supply-chain' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520083-0000-4000-8000-000000000083', 'asset', NULL, 'system@demo', NOW()),
('716be48e-86ea-55e1-975c-b58ced7387b4', (SELECT id FROM tags WHERE name = 'deprecated' AND namespace_id = '02600100-0000-4000-8000-000000000001'), '0f520083-0000-4000-8000-000000000083', 'asset', NULL, 'system@demo', NOW()),
('93982a94-5b6b-5f67-a1eb-4a581f9f4c16', (SELECT id FROM tags WHERE name = 'supply-chain' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520084-0000-4000-8000-000000000084', 'asset', NULL, 'system@demo', NOW()),
('ce297ea2-bd4b-5ec8-bb29-550440184219', (SELECT id FROM tags WHERE name = 'deprecated' AND namespace_id = '02600100-0000-4000-8000-000000000001'), '0f520084-0000-4000-8000-000000000084', 'asset', NULL, 'system@demo', NOW()),
('931ce4e0-ea95-51cb-9b3b-9b8840db4cad', (SELECT id FROM tags WHERE name = 'pii' AND namespace_id = '02600101-0000-4000-8000-000000000002'), '0f520091-0000-4000-8000-000000000091', 'asset', NULL, 'system@demo', NOW()),
('3be2b9b2-9051-54cd-aefb-2fdd08f43a4a', (SELECT id FROM tags WHERE name = 'key' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520091-0000-4000-8000-000000000091', 'asset', NULL, 'system@demo', NOW()),
('d8d471ae-fad2-5e72-8c6d-8c154f5d3ea1', (SELECT id FROM tags WHERE name = 'pii' AND namespace_id = '02600101-0000-4000-8000-000000000002'), '0f520092-0000-4000-8000-000000000092', 'asset', NULL, 'system@demo', NOW()),
('a0e25953-258b-58a1-b54a-35450c332d58', (SELECT id FROM tags WHERE name = 'fk' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520092-0000-4000-8000-000000000092', 'asset', NULL, 'system@demo', NOW()),
('9be43db6-bd40-550e-bc23-9bb3229e443d', (SELECT id FROM tags WHERE name = 'pii' AND namespace_id = '02600101-0000-4000-8000-000000000002'), '0f520093-0000-4000-8000-000000000093', 'asset', NULL, 'system@demo', NOW()),
('a3f579ca-1ac3-518d-97af-3d59def92416', (SELECT id FROM tags WHERE name = 'pii' AND namespace_id = '02600101-0000-4000-8000-000000000002'), '0f520094-0000-4000-8000-000000000094', 'asset', NULL, 'system@demo', NOW()),
('b2708ff5-3400-50f0-9b6a-d1e9784a131c', (SELECT id FROM tags WHERE name = 'reference' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200a1-0000-4000-8000-0000000000a1', 'asset', NULL, 'system@demo', NOW()),
('46f075cb-868d-5aa5-85ba-bd723bbf5c1c', (SELECT id FROM tags WHERE name = 'key' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200a1-0000-4000-8000-0000000000a1', 'asset', NULL, 'system@demo', NOW()),
('7653a66d-516a-500a-9283-cbb07eeca3a1', (SELECT id FROM tags WHERE name = 'reference' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200a2-0000-4000-8000-0000000000a2', 'asset', NULL, 'system@demo', NOW()),
('b01c0388-43eb-53a0-849c-c16f1c6b6c97', (SELECT id FROM tags WHERE name = 'reference' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200a3-0000-4000-8000-0000000000a3', 'asset', NULL, 'system@demo', NOW()),
('0ca0e5b0-34bd-5efd-8576-337ea13f2854', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200b1-0000-4000-8000-0000000000b1', 'asset', NULL, 'system@demo', NOW()),
('8a0c56e4-9aef-52a6-8187-48bfeb57f989', (SELECT id FROM tags WHERE name = 'reference' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200b1-0000-4000-8000-0000000000b1', 'asset', NULL, 'system@demo', NOW()),
('12b3652b-bad4-5f45-905f-838d595e8b16', (SELECT id FROM tags WHERE name = 'key' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200b1-0000-4000-8000-0000000000b1', 'asset', NULL, 'system@demo', NOW()),
('7d744355-6e87-5955-8afb-ae80d9db8448', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200b2-0000-4000-8000-0000000000b2', 'asset', NULL, 'system@demo', NOW()),
('79cc8244-d0e5-5e9d-bee7-b99a7dc86e6e', (SELECT id FROM tags WHERE name = 'reference' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200b2-0000-4000-8000-0000000000b2', 'asset', NULL, 'system@demo', NOW()),
('d23e65d7-d712-5b37-933b-a33723b99dc6', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200b3-0000-4000-8000-0000000000b3', 'asset', NULL, 'system@demo', NOW()),
('a67aed13-59b9-5743-be58-d23caadbc7d1', (SELECT id FROM tags WHERE name = 'reference' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200b3-0000-4000-8000-0000000000b3', 'asset', NULL, 'system@demo', NOW()),
('2aeb0b8f-75f3-568c-adba-539171b2a8b9', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200b4-0000-4000-8000-0000000000b4', 'asset', NULL, 'system@demo', NOW()),
('4ac01f02-1845-5ec7-99a5-56e59936c98e', (SELECT id FROM tags WHERE name = 'reference' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200b4-0000-4000-8000-0000000000b4', 'asset', NULL, 'system@demo', NOW()),
('db060c4c-548e-548a-bdce-2063a2bbbbc0', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200c1-0000-4000-8000-0000000000c1', 'asset', NULL, 'system@demo', NOW()),
('a649a346-4431-51b1-8d63-d5dff0122537', (SELECT id FROM tags WHERE name = 'staging' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200c1-0000-4000-8000-0000000000c1', 'asset', NULL, 'system@demo', NOW()),
('deda2544-cd35-5e4f-a77e-f61d5690be6a', (SELECT id FROM tags WHERE name = 'key' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200c1-0000-4000-8000-0000000000c1', 'asset', NULL, 'system@demo', NOW()),
('e29a9d04-b01f-506d-b597-b9752d3a6a9b', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200c2-0000-4000-8000-0000000000c2', 'asset', NULL, 'system@demo', NOW()),
('3ba46da4-9296-528c-964d-d0ac90ea1747', (SELECT id FROM tags WHERE name = 'staging' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200c2-0000-4000-8000-0000000000c2', 'asset', NULL, 'system@demo', NOW()),
('093d87cb-433f-578c-8463-60662b5fd460', (SELECT id FROM tags WHERE name = 'fk' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200c2-0000-4000-8000-0000000000c2', 'asset', NULL, 'system@demo', NOW()),
('aab39c25-6f15-5beb-938f-82cd532f8c24', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200c3-0000-4000-8000-0000000000c3', 'asset', NULL, 'system@demo', NOW()),
('5a5baf2f-8677-50fa-9518-64585f081dcd', (SELECT id FROM tags WHERE name = 'staging' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200c3-0000-4000-8000-0000000000c3', 'asset', NULL, 'system@demo', NOW()),
('52c9f725-ecfc-5587-b7e3-217fc77d7608', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200c4-0000-4000-8000-0000000000c4', 'asset', NULL, 'system@demo', NOW()),
('346b3994-e018-5ba1-bbe6-0e9d7914e220', (SELECT id FROM tags WHERE name = 'staging' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200c4-0000-4000-8000-0000000000c4', 'asset', NULL, 'system@demo', NOW()),
('c9849366-bf04-5c21-92b5-9519af869522', (SELECT id FROM tags WHERE name = 'customer-360' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200d1-0000-4000-8000-0000000000d1', 'asset', NULL, 'system@demo', NOW()),
('422f5a39-e8cf-576c-a426-30bfd7d47d1e', (SELECT id FROM tags WHERE name = 'customer-360' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200d2-0000-4000-8000-0000000000d2', 'asset', NULL, 'system@demo', NOW()),
('f6fc093d-0aef-517c-970c-92e58bdb138d', (SELECT id FROM tags WHERE name = 'kpi' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200d2-0000-4000-8000-0000000000d2', 'asset', NULL, 'system@demo', NOW()),
('017187bd-83ba-57c0-970f-656250aa7efb', (SELECT id FROM tags WHERE name = 'customer-360' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200d3-0000-4000-8000-0000000000d3', 'asset', NULL, 'system@demo', NOW()),
('52a330c1-769d-5184-a5cb-3f92f6e76bd3', (SELECT id FROM tags WHERE name = 'kpi' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200d3-0000-4000-8000-0000000000d3', 'asset', NULL, 'system@demo', NOW()),
('95f5523d-b942-5c61-96cf-81d9a778cf8e', (SELECT id FROM tags WHERE name = 'customer-360' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200d4-0000-4000-8000-0000000000d4', 'asset', NULL, 'system@demo', NOW()),
('b9b78322-7e12-5f53-ae77-bfd404c358f5', (SELECT id FROM tags WHERE name = 'powerbi' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200e1-0000-4000-8000-0000000000e1', 'asset', NULL, 'system@demo', NOW()),
('f74a884f-1953-5ac3-a086-f5bbede1901d', (SELECT id FROM tags WHERE name = 'key' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200e1-0000-4000-8000-0000000000e1', 'asset', NULL, 'system@demo', NOW()),
('2a89fad7-258c-55a4-b1db-de97a203d9ff', (SELECT id FROM tags WHERE name = 'powerbi' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200e2-0000-4000-8000-0000000000e2', 'asset', NULL, 'system@demo', NOW()),
('1012f5e8-c11b-56e9-abd1-242ebd2b8e5b', (SELECT id FROM tags WHERE name = 'pii' AND namespace_id = '02600101-0000-4000-8000-000000000002'), '0f5200e2-0000-4000-8000-0000000000e2', 'asset', NULL, 'system@demo', NOW()),
('b8663713-30a9-5dda-91b7-4a483ad371cd', (SELECT id FROM tags WHERE name = 'powerbi' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200e3-0000-4000-8000-0000000000e3', 'asset', NULL, 'system@demo', NOW()),
('ea6b1fe2-8f6a-540a-87e3-827e8ff6d629', (SELECT id FROM tags WHERE name = 'powerbi' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200e4-0000-4000-8000-0000000000e4', 'asset', NULL, 'system@demo', NOW()),
('23706dd9-1cef-5b74-ae21-2b94bdc19101', (SELECT id FROM tags WHERE name = 'kpi' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200e4-0000-4000-8000-0000000000e4', 'asset', NULL, 'system@demo', NOW()),
('35e6d83e-e071-51bb-8778-c6dcb7d71ed7', (SELECT id FROM tags WHERE name = 'finance' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200f1-0000-4000-8000-0000000000f1', 'asset', NULL, 'system@demo', NOW()),
('e76b7d4a-b010-56ff-9177-dd5da215bb01', (SELECT id FROM tags WHERE name = 'key' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200f1-0000-4000-8000-0000000000f1', 'asset', NULL, 'system@demo', NOW()),
('bb0eecbe-6f82-5db3-9374-ca472015dddc', (SELECT id FROM tags WHERE name = 'finance' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200f2-0000-4000-8000-0000000000f2', 'asset', NULL, 'system@demo', NOW()),
('46e06c06-c26d-5ea9-93b4-2e89d6550235', (SELECT id FROM tags WHERE name = 'fk' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200f2-0000-4000-8000-0000000000f2', 'asset', NULL, 'system@demo', NOW()),
('914cd27a-278f-5706-b8b5-aac7bf58bc05', (SELECT id FROM tags WHERE name = 'finance' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200f3-0000-4000-8000-0000000000f3', 'asset', NULL, 'system@demo', NOW()),
('1f3828c3-de47-5e5f-a5b7-fe463e7a0afe', (SELECT id FROM tags WHERE name = 'amount' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200f3-0000-4000-8000-0000000000f3', 'asset', NULL, 'system@demo', NOW()),
('4cb9a819-2f7e-53c4-ac6a-da628e89227f', (SELECT id FROM tags WHERE name = 'finance' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200f4-0000-4000-8000-0000000000f4', 'asset', NULL, 'system@demo', NOW()),
('88ed830b-8f06-5ad4-92da-7960dd729590', (SELECT id FROM tags WHERE name = 'finance' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200f5-0000-4000-8000-0000000000f5', 'asset', NULL, 'system@demo', NOW()),
('19be9067-fc75-518f-96fc-f431eb5c0727', (SELECT id FROM tags WHERE name = 'partition' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f5200f5-0000-4000-8000-0000000000f5', 'asset', NULL, 'system@demo', NOW()),
('b75f9ebb-aba0-5583-adbe-20e4c9c77bcc', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520201-0000-4000-8000-000000000201', 'asset', NULL, 'system@demo', NOW()),
('ff30062f-5656-541d-ab33-8bc54f78dee9', (SELECT id FROM tags WHERE name = 'streaming' AND namespace_id = '02600102-0000-4000-8000-000000000003'), '0f520201-0000-4000-8000-000000000201', 'asset', NULL, 'system@demo', NOW()),
('ada2caa7-7f8a-5b72-8386-6143afa78c20', (SELECT id FROM tags WHERE name = 'fk' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520201-0000-4000-8000-000000000201', 'asset', NULL, 'system@demo', NOW()),
('56796de2-a659-5aef-875d-23a88c763faa', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520202-0000-4000-8000-000000000202', 'asset', NULL, 'system@demo', NOW()),
('e1dcc806-7a75-5d5a-904c-3c4abd03b2af', (SELECT id FROM tags WHERE name = 'streaming' AND namespace_id = '02600102-0000-4000-8000-000000000003'), '0f520202-0000-4000-8000-000000000202', 'asset', NULL, 'system@demo', NOW()),
('ab0d1442-c4fe-5689-90b5-bc52b19428ea', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520203-0000-4000-8000-000000000203', 'asset', NULL, 'system@demo', NOW()),
('acb67efd-3b22-5fe0-aa3d-96da2dd2b59b', (SELECT id FROM tags WHERE name = 'streaming' AND namespace_id = '02600102-0000-4000-8000-000000000003'), '0f520203-0000-4000-8000-000000000203', 'asset', NULL, 'system@demo', NOW()),
('67676825-8134-5992-83c0-692b2cee9b65', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520204-0000-4000-8000-000000000204', 'asset', NULL, 'system@demo', NOW()),
('3a1100bb-6f5b-5454-bb9c-e64e021c0268', (SELECT id FROM tags WHERE name = 'streaming' AND namespace_id = '02600102-0000-4000-8000-000000000003'), '0f520204-0000-4000-8000-000000000204', 'asset', NULL, 'system@demo', NOW()),
('7e533069-ace0-583a-b3d5-28edd6193d9d', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520205-0000-4000-8000-000000000205', 'asset', NULL, 'system@demo', NOW()),
('14ed928d-7673-573a-ad8f-c0ca7be8c67a', (SELECT id FROM tags WHERE name = 'streaming' AND namespace_id = '02600102-0000-4000-8000-000000000003'), '0f520205-0000-4000-8000-000000000205', 'asset', NULL, 'system@demo', NOW()),
('b039f4f9-76a4-5dba-a6c9-54217b69f39a', (SELECT id FROM tags WHERE name = 'production' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f300001-0000-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('e0d5251e-d168-5be1-8526-c752734ab86a', (SELECT id FROM tags WHERE name = 'primary' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f300001-0000-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('fe69214f-e0db-51c4-85e1-8415b176c718', (SELECT id FROM tags WHERE name = 'analytics' AND namespace_id = '02600103-0000-4000-8000-000000000004'), '0f300002-0000-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('2c857d51-ce74-5c67-a2c5-2948516dc64b', (SELECT id FROM tags WHERE name = 'reporting' AND namespace_id = '02600103-0000-4000-8000-000000000004'), '0f300002-0000-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('f58dd36a-dca3-5787-b2e7-32a99480e868', (SELECT id FROM tags WHERE name = 'curated' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f300003-0000-4000-8000-000000000003', 'asset', NULL, 'system@demo', NOW()),
('92195218-b8c2-54b0-b527-4e412fe43aad', (SELECT id FROM tags WHERE name = 'retail' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f300003-0000-4000-8000-000000000003', 'asset', NULL, 'system@demo', NOW()),
('c5f18c7a-3852-5c79-a99c-acf9c397fad0', (SELECT id FROM tags WHERE name = 'pii-free' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f300003-0000-4000-8000-000000000003', 'asset', NULL, 'system@demo', NOW()),
('0ce45822-a881-5228-94ca-367beb66c8c1', (SELECT id FROM tags WHERE name = 'curated' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f300004-0000-4000-8000-000000000004', 'asset', NULL, 'system@demo', NOW()),
('61164cd9-2e35-5833-a6eb-13c8e707f852', (SELECT id FROM tags WHERE name = 'supply-chain' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f300004-0000-4000-8000-000000000004', 'asset', NULL, 'system@demo', NOW()),
('e0be62cf-7078-5f0c-a948-bc8f8a25195a', (SELECT id FROM tags WHERE name = 'curated' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f300006-0000-4000-8000-000000000006', 'asset', NULL, 'system@demo', NOW()),
('18356bc7-098c-540c-869b-7c373216dba9', (SELECT id FROM tags WHERE name = 'finance' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f300006-0000-4000-8000-000000000006', 'asset', NULL, 'system@demo', NOW()),
('9bd045ea-149a-5c51-aec4-b9f7d11fbe01', (SELECT id FROM tags WHERE name = 'sox-compliant' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f300006-0000-4000-8000-000000000006', 'asset', NULL, 'system@demo', NOW()),
('4badc5a8-8079-5cf3-a65f-6ce6b98885a2', (SELECT id FROM tags WHERE name = 'executive' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f300007-0000-4000-8000-000000000007', 'asset', NULL, 'system@demo', NOW()),
('6c7893ec-2798-5ab1-9024-a92860037cb2', (SELECT id FROM tags WHERE name = 'kpi' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f300007-0000-4000-8000-000000000007', 'asset', NULL, 'system@demo', NOW()),
('11786452-11f9-5160-b68c-2ef6626759a4', (SELECT id FROM tags WHERE name = 'retail' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f300007-0000-4000-8000-000000000007', 'asset', NULL, 'system@demo', NOW()),
('ae81e726-ace2-53e5-bb4b-fefd9f9f51ab', (SELECT id FROM tags WHERE name = 'analytics' AND namespace_id = '02600103-0000-4000-8000-000000000004'), '0f300008-0000-4000-8000-000000000008', 'asset', NULL, 'system@demo', NOW()),
('24d6d587-3cab-5de7-a142-ebe13e4ef2ad', (SELECT id FROM tags WHERE name = 'customer' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f300008-0000-4000-8000-000000000008', 'asset', NULL, 'system@demo', NOW()),
('f9835854-15ea-58dd-97a2-c106eaaf83cb', (SELECT id FROM tags WHERE name = 'ml-driven' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f300008-0000-4000-8000-000000000008', 'asset', NULL, 'system@demo', NOW()),
('978717bd-8839-5540-ad8a-13a3edb5def2', (SELECT id FROM tags WHERE name = 'api' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f300009-0000-4000-8000-000000000009', 'asset', NULL, 'system@demo', NOW()),
('b435e6bd-b23d-5649-8258-3cdae5899812', (SELECT id FROM tags WHERE name = 'customer' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f300009-0000-4000-8000-000000000009', 'asset', NULL, 'system@demo', NOW()),
('4b12b548-2718-5e4c-b0ff-8692eed098ef', (SELECT id FROM tags WHERE name = 'internal' AND namespace_id = '02600101-0000-4000-8000-000000000002'), '0f300009-0000-4000-8000-000000000009', 'asset', NULL, 'system@demo', NOW()),
('0f1aa636-69ab-58d9-a559-a8a8701ee388', (SELECT id FROM tags WHERE name = 'raw' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f30000a-0000-4000-8000-000000000010', 'asset', NULL, 'system@demo', NOW()),
('7f68a0dd-f481-566f-b3ed-58d180b69cf9', (SELECT id FROM tags WHERE name = 'marketing' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f30000a-0000-4000-8000-000000000010', 'asset', NULL, 'system@demo', NOW()),
('f57dc370-9fc2-59f9-9474-995779f9ab31', (SELECT id FROM tags WHERE name = 'clickstream' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f30000a-0000-4000-8000-000000000010', 'asset', NULL, 'system@demo', NOW()),
('4f2f3bff-6912-5bca-bdf2-e492156e3953', (SELECT id FROM tags WHERE name = 'streaming' AND namespace_id = '02600102-0000-4000-8000-000000000003'), '0f30000b-0000-4000-8000-000000000011', 'asset', NULL, 'system@demo', NOW()),
('c5e01816-fb55-55f2-8cd4-6eb3c89eb012', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f30000b-0000-4000-8000-000000000011', 'asset', NULL, 'system@demo', NOW()),
('683fc635-2ae5-54ef-81d8-70673f800c33', (SELECT id FROM tags WHERE name = 'real-time' AND namespace_id = '02600102-0000-4000-8000-000000000003'), '0f30000b-0000-4000-8000-000000000011', 'asset', NULL, 'system@demo', NOW()),
('ed8f5589-7ba8-5d16-8169-ef06c7326575', (SELECT id FROM tags WHERE name = 'ml' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f30000c-0000-4000-8000-000000000012', 'asset', NULL, 'system@demo', NOW()),
('3d4db6a2-6e54-51f0-a611-145ea301c008', (SELECT id FROM tags WHERE name = 'forecasting' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f30000c-0000-4000-8000-000000000012', 'asset', NULL, 'system@demo', NOW()),
('11470871-a2c8-5a88-b049-d93b591638fb', (SELECT id FROM tags WHERE name = 'production' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f30000c-0000-4000-8000-000000000012', 'asset', NULL, 'system@demo', NOW()),
('35e32636-2d0b-5bc3-a7ef-e2888b82e8b3', (SELECT id FROM tags WHERE name = 'retail' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f500001-0000-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('85b5d88f-dcd0-5b3d-87f9-644c8e8a2693', (SELECT id FROM tags WHERE name = 'retail' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f500002-0000-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('820f4f15-1eed-5801-9ac5-00360d9822fd', (SELECT id FROM tags WHERE name = 'retail' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f500003-0000-4000-8000-000000000003', 'asset', NULL, 'system@demo', NOW()),
('259e2700-5603-5cc2-ae95-5125d263062c', (SELECT id FROM tags WHERE name = 'financial' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f500003-0000-4000-8000-000000000003', 'asset', NULL, 'system@demo', NOW()),
('a394490a-340d-5990-9343-76c900d34e2a', (SELECT id FROM tags WHERE name = 'retail' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f500004-0000-4000-8000-000000000004', 'asset', NULL, 'system@demo', NOW()),
('ba9825f5-e3a8-5a0a-8097-276820889cfb', (SELECT id FROM tags WHERE name = 'supply-chain' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f500005-0000-4000-8000-000000000005', 'asset', NULL, 'system@demo', NOW()),
('e92d5292-9efd-5770-84c2-e5c7b2055ea5', (SELECT id FROM tags WHERE name = 'supply-chain' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f500006-0000-4000-8000-000000000006', 'asset', NULL, 'system@demo', NOW()),
('5c55d84a-e3b1-596b-8d31-c673b45ea230', (SELECT id FROM tags WHERE name = 'supply-chain' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f500007-0000-4000-8000-000000000007', 'asset', NULL, 'system@demo', NOW()),
('25d639f8-3409-5219-bf5d-daec43c7c1bd', (SELECT id FROM tags WHERE name = 'supply-chain' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f500008-0000-4000-8000-000000000008', 'asset', NULL, 'system@demo', NOW()),
('10f45cff-5977-59d5-b406-6ceb01ef9863', (SELECT id FROM tags WHERE name = 'retail' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f500009-0000-4000-8000-000000000009', 'asset', NULL, 'system@demo', NOW()),
('19524838-0d88-5b6e-a089-99e31e5b37ab', (SELECT id FROM tags WHERE name = 'streaming' AND namespace_id = '02600102-0000-4000-8000-000000000003'), '0f500009-0000-4000-8000-000000000009', 'asset', NULL, 'system@demo', NOW()),
('9ff9585e-0923-52e2-8e8a-d06ac58a3e79', (SELECT id FROM tags WHERE name = 'retail' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f50000a-0000-4000-8000-000000000010', 'asset', NULL, 'system@demo', NOW()),
('8721eebc-049a-5857-8da8-ce8146f85931', (SELECT id FROM tags WHERE name = 'streaming' AND namespace_id = '02600102-0000-4000-8000-000000000003'), '0f50000a-0000-4000-8000-000000000010', 'asset', NULL, 'system@demo', NOW()),
('f35a957d-b268-54c0-98cd-01fc8c39b535', (SELECT id FROM tags WHERE name = 'retail' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f50000b-0000-4000-8000-000000000011', 'asset', NULL, 'system@demo', NOW()),
('a22c91dd-a913-519a-b336-02b447e4115f', (SELECT id FROM tags WHERE name = 'streaming' AND namespace_id = '02600102-0000-4000-8000-000000000003'), '0f50000b-0000-4000-8000-000000000011', 'asset', NULL, 'system@demo', NOW()),
('ab97bfac-4370-5453-8ddd-fc4ccdcb25e8', (SELECT id FROM tags WHERE name = 'financial' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f50000b-0000-4000-8000-000000000011', 'asset', NULL, 'system@demo', NOW()),
('d437b24e-b5c1-52e6-8025-7eb6d33a372b', (SELECT id FROM tags WHERE name = 'retail' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f50000c-0000-4000-8000-000000000012', 'asset', NULL, 'system@demo', NOW()),
('4391c822-640d-5984-a042-23f2f2199978', (SELECT id FROM tags WHERE name = 'streaming' AND namespace_id = '02600102-0000-4000-8000-000000000003'), '0f50000c-0000-4000-8000-000000000012', 'asset', NULL, 'system@demo', NOW()),
('1a6cb07c-7469-5f72-a915-1578ecbfe0be', (SELECT id FROM tags WHERE name = 'retail' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f50000d-0000-4000-8000-000000000013', 'asset', NULL, 'system@demo', NOW()),
('fe5a0f58-42fb-5839-92bf-ad26934fb832', (SELECT id FROM tags WHERE name = 'analytics' AND namespace_id = '02600103-0000-4000-8000-000000000004'), '0f50000d-0000-4000-8000-000000000013', 'asset', NULL, 'system@demo', NOW()),
('3742dfb1-f3c1-5a50-a015-373064a7e543', (SELECT id FROM tags WHERE name = 'kpi' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f50000d-0000-4000-8000-000000000013', 'asset', NULL, 'system@demo', NOW()),
('53ada9b8-29f9-5d88-89c7-3ebcfef9b71d', (SELECT id FROM tags WHERE name = 'retail' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f50000e-0000-4000-8000-000000000014', 'asset', NULL, 'system@demo', NOW()),
('aafb35f9-b74b-5358-9d84-d81a3be817bd', (SELECT id FROM tags WHERE name = 'analytics' AND namespace_id = '02600103-0000-4000-8000-000000000004'), '0f50000e-0000-4000-8000-000000000014', 'asset', NULL, 'system@demo', NOW()),
('1e9bb8c9-2f82-51d8-8fc3-5edd1f76cd10', (SELECT id FROM tags WHERE name = 'kpi' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f50000e-0000-4000-8000-000000000014', 'asset', NULL, 'system@demo', NOW()),
('9d8eef88-1b1d-509f-90a3-7f007707dad4', (SELECT id FROM tags WHERE name = 'retail' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f50000f-0000-4000-8000-000000000015', 'asset', NULL, 'system@demo', NOW()),
('0a1bbb40-c60d-550d-af3a-720ada6e8bc4', (SELECT id FROM tags WHERE name = 'analytics' AND namespace_id = '02600103-0000-4000-8000-000000000004'), '0f50000f-0000-4000-8000-000000000015', 'asset', NULL, 'system@demo', NOW()),
('f246adf1-9bc5-5728-9da2-7891429a3952', (SELECT id FROM tags WHERE name = 'retail' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f500010-0000-4000-8000-000000000016', 'asset', NULL, 'system@demo', NOW()),
('5fddfd99-f78b-563b-add9-ccd97a39bec3', (SELECT id FROM tags WHERE name = 'analytics' AND namespace_id = '02600103-0000-4000-8000-000000000004'), '0f500010-0000-4000-8000-000000000016', 'asset', NULL, 'system@demo', NOW()),
('d6621334-21cb-50ef-87dd-f3df23da1476', (SELECT id FROM tags WHERE name = 'customer' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f700001-0000-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('cea1e2e3-2e84-54bb-bc7c-735f2a83faa1', (SELECT id FROM tags WHERE name = 'core-entity' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f700001-0000-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('82ad88ae-aecd-54c8-ae33-29e8926b056c', (SELECT id FROM tags WHERE name = 'pii' AND namespace_id = '02600101-0000-4000-8000-000000000002'), '0f700001-0000-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('a38f87c1-d1d9-5d5c-b946-2edf4d8c7cfb', (SELECT id FROM tags WHERE name = 'customer' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f700002-0000-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('678830e8-f1a5-52d5-b98a-4e9189847ef2', (SELECT id FROM tags WHERE name = 'analytics' AND namespace_id = '02600103-0000-4000-8000-000000000004'), '0f700002-0000-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('42768434-e243-5139-97da-286d4cadfced', (SELECT id FROM tags WHERE name = 'kpi' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f700002-0000-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('d9eb117c-2c63-5ee6-bae9-eeb9e4525e4a', (SELECT id FROM tags WHERE name = 'customer' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f700003-0000-4000-8000-000000000003', 'asset', NULL, 'system@demo', NOW()),
('6a776df2-aa87-5ba4-a42f-1dff07f49103', (SELECT id FROM tags WHERE name = 'segmentation' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f700003-0000-4000-8000-000000000003', 'asset', NULL, 'system@demo', NOW()),
('ace87ed1-38ff-5b75-8fd8-c8cca39975fb', (SELECT id FROM tags WHERE name = 'retail' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f700004-0000-4000-8000-000000000004', 'asset', NULL, 'system@demo', NOW()),
('73218b51-c0f2-5508-97b2-e69bfbbc971a', (SELECT id FROM tags WHERE name = 'financial' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f700004-0000-4000-8000-000000000004', 'asset', NULL, 'system@demo', NOW()),
('33f0cecf-7402-56cd-9349-e222fd03e5b1', (SELECT id FROM tags WHERE name = 'core-entity' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f700004-0000-4000-8000-000000000004', 'asset', NULL, 'system@demo', NOW()),
('4b615bbb-5ce4-5c38-b995-29619a8114f3', (SELECT id FROM tags WHERE name = 'customer' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f800001-0000-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('b878cb7b-65cd-5b9c-be9c-c88c9d00bce6', (SELECT id FROM tags WHERE name = 'cdm' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f800001-0000-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('8dd8fe9a-5e68-5d57-a064-28920c2d0aa7', (SELECT id FROM tags WHERE name = 'logical-model' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f800001-0000-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('09fc94dc-6f8f-58e6-9892-8f2021c4e66f', (SELECT id FROM tags WHERE name = 'retail' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f800002-0000-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('62f793cb-0a4e-5050-9cda-f9f71ff56fe5', (SELECT id FROM tags WHERE name = 'cdm' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f800002-0000-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('7bfe3d75-7aec-50be-b709-2f0f62109104', (SELECT id FROM tags WHERE name = 'logical-model' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f800002-0000-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('bd50392d-a6b1-51e9-9c29-281064a558e6', (SELECT id FROM tags WHERE name = 'customer' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f810001-0000-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('74a95ff8-d36b-50e0-94cc-9d0bdb6ef140', (SELECT id FROM tags WHERE name = 'identifier' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f810001-0000-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('c7fbab3b-509b-5667-9c9f-87065dd3ca81', (SELECT id FROM tags WHERE name = 'customer' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f810002-0000-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('86fdea10-3b91-5260-b01e-8aef4130241f', (SELECT id FROM tags WHERE name = 'pii' AND namespace_id = '02600101-0000-4000-8000-000000000002'), '0f810002-0000-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('557eeed1-5c5f-5807-ab91-9804a1e48218', (SELECT id FROM tags WHERE name = 'customer' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f810003-0000-4000-8000-000000000003', 'asset', NULL, 'system@demo', NOW()),
('ee154f2e-e341-5076-9d22-5519237af327', (SELECT id FROM tags WHERE name = 'pii' AND namespace_id = '02600101-0000-4000-8000-000000000002'), '0f810003-0000-4000-8000-000000000003', 'asset', NULL, 'system@demo', NOW()),
('7bceba63-a299-5a6a-8d9d-8bf872a04a9d', (SELECT id FROM tags WHERE name = 'contact' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f810003-0000-4000-8000-000000000003', 'asset', NULL, 'system@demo', NOW()),
('b9670856-7c0d-5728-bbe5-7b025a0c416c', (SELECT id FROM tags WHERE name = 'customer' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f810004-0000-4000-8000-000000000004', 'asset', NULL, 'system@demo', NOW()),
('5a1555a5-bbe7-505e-bdf0-cd817bad8a2c', (SELECT id FROM tags WHERE name = 'pii' AND namespace_id = '02600101-0000-4000-8000-000000000002'), '0f810004-0000-4000-8000-000000000004', 'asset', NULL, 'system@demo', NOW()),
('18ba3725-7deb-5865-896f-d154ad39c49f', (SELECT id FROM tags WHERE name = 'contact' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f810004-0000-4000-8000-000000000004', 'asset', NULL, 'system@demo', NOW()),
('0ae834b9-a0dc-5fb9-8e32-de9d71982126', (SELECT id FROM tags WHERE name = 'retail' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f810005-0000-4000-8000-000000000005', 'asset', NULL, 'system@demo', NOW()),
('46c5c968-5df2-56b2-9ecc-fad870b9e825', (SELECT id FROM tags WHERE name = 'identifier' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f810005-0000-4000-8000-000000000005', 'asset', NULL, 'system@demo', NOW()),
('d718177a-4c8f-53e9-af59-76997ada59dd', (SELECT id FROM tags WHERE name = 'retail' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f810006-0000-4000-8000-000000000006', 'asset', NULL, 'system@demo', NOW()),
('c9e84e82-75f4-5d9b-a888-0949b5d79ab1', (SELECT id FROM tags WHERE name = 'financial' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f810006-0000-4000-8000-000000000006', 'asset', NULL, 'system@demo', NOW()),
('377c3887-9fa0-5b53-8afc-f425337329b4', (SELECT id FROM tags WHERE name = 'customer' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f900001-0000-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('0a57d09e-8ab2-5c96-8008-618a39efb6c2', (SELECT id FROM tags WHERE name = 'api' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f900001-0000-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('d7b96f98-797c-552c-8c65-7f3ff9b1174f', (SELECT id FROM tags WHERE name = 'real-time' AND namespace_id = '02600102-0000-4000-8000-000000000003'), '0f900001-0000-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('308dc045-83de-5416-afa2-4e65aa42619d', (SELECT id FROM tags WHERE name = 'customer' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f900002-0000-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('3081d669-6c70-586e-8d7c-4b105668d3bd', (SELECT id FROM tags WHERE name = 'analytics' AND namespace_id = '02600103-0000-4000-8000-000000000004'), '0f900002-0000-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('cf20e81d-0e40-5b82-9bd9-e6c0f548aa17', (SELECT id FROM tags WHERE name = 'dashboard' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f900002-0000-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('3cd950a4-0e12-5dff-96ec-8543512e37f3', (SELECT id FROM tags WHERE name = 'retail' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f900003-0000-4000-8000-000000000003', 'asset', NULL, 'system@demo', NOW()),
('0722337e-b67e-5ca2-b6e5-de41bd474952', (SELECT id FROM tags WHERE name = 'finance' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f900003-0000-4000-8000-000000000003', 'asset', NULL, 'system@demo', NOW()),
('6776e25f-4bb8-5682-ac60-7b253b4b0d31', (SELECT id FROM tags WHERE name = 'report' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f900003-0000-4000-8000-000000000003', 'asset', NULL, 'system@demo', NOW()),
('56aef104-a3aa-5626-8371-874935c09752', (SELECT id FROM tags WHERE name = 'retail' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f900004-0000-4000-8000-000000000004', 'asset', NULL, 'system@demo', NOW()),
('cfd1e752-7de5-5d2a-ae67-171b444a4135', (SELECT id FROM tags WHERE name = 'partner' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f900004-0000-4000-8000-000000000004', 'asset', NULL, 'system@demo', NOW()),
('ea386368-8a24-54cd-a6bd-4b7ff2d15810', (SELECT id FROM tags WHERE name = 'export' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f900004-0000-4000-8000-000000000004', 'asset', NULL, 'system@demo', NOW()),
('24a862cd-bdf2-5981-8251-5d958c0a8780', (SELECT id FROM tags WHERE name = 'access-privacy' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f100001-0000-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('bbdb1d32-2d7e-524e-9d1b-0f429dc0f33c', (SELECT id FROM tags WHERE name = 'mandatory' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f100001-0000-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('c0d7ab6a-6046-585e-8e30-0f27a1638494', (SELECT id FROM tags WHERE name = 'pii' AND namespace_id = '02600101-0000-4000-8000-000000000002'), '0f100001-0000-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('ca75b46f-81df-5a17-89dc-3041438569d3', (SELECT id FROM tags WHERE name = 'gdpr' AND namespace_id = '02600104-0000-4000-8000-000000000005'), '0f100001-0000-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('c7bd46a0-a065-5a13-bdfa-dcebbabedd9c', (SELECT id FROM tags WHERE name = 'access-privacy' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f100002-0000-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('ef56e1d1-ab60-54b4-800b-e8a5f94adb8f', (SELECT id FROM tags WHERE name = 'mandatory' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f100002-0000-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('8587a0c9-d8ae-5551-9a59-77fb0dfc4cbb', (SELECT id FROM tags WHERE name = 'hr' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f100002-0000-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('ee4b7311-c0d8-5448-9cd9-82a4c131b07b', (SELECT id FROM tags WHERE name = 'data-quality' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f100003-0000-4000-8000-000000000003', 'asset', NULL, 'system@demo', NOW()),
('938974dd-d505-5041-aeca-1bd4de332e6c', (SELECT id FROM tags WHERE name = 'automated' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f100003-0000-4000-8000-000000000003', 'asset', NULL, 'system@demo', NOW()),
('d57fa3c0-bb91-56c3-a052-0590519bc49b', (SELECT id FROM tags WHERE name = 'finance' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f100003-0000-4000-8000-000000000003', 'asset', NULL, 'system@demo', NOW()),
('48768f05-db64-5c5f-bf81-5297db8b60c2', (SELECT id FROM tags WHERE name = 'data-quality' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f100004-0000-4000-8000-000000000004', 'asset', NULL, 'system@demo', NOW()),
('f4728d4c-047a-59ba-9112-841a1daeba2f', (SELECT id FROM tags WHERE name = 'automated' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f100004-0000-4000-8000-000000000004', 'asset', NULL, 'system@demo', NOW()),
('d707917a-c067-58ad-b1e6-bf263b39d372', (SELECT id FROM tags WHERE name = 'retail' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f100004-0000-4000-8000-000000000004', 'asset', NULL, 'system@demo', NOW()),
('bf6bee7e-1492-51ba-8d11-8b9d9c8b39e4', (SELECT id FROM tags WHERE name = 'retention' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f100005-0000-4000-8000-000000000005', 'asset', NULL, 'system@demo', NOW()),
('b5d60df4-f0b7-59ad-981c-417a40d68fa6', (SELECT id FROM tags WHERE name = 'automated' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f100005-0000-4000-8000-000000000005', 'asset', NULL, 'system@demo', NOW()),
('06f25b9e-3214-5072-81d8-1ee6cc2abbd0', (SELECT id FROM tags WHERE name = 'marketing' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f100005-0000-4000-8000-000000000005', 'asset', NULL, 'system@demo', NOW()),
('2a5b9e87-4914-53e2-97bb-461843e8c71b', (SELECT id FROM tags WHERE name = 'retention' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f100006-0000-4000-8000-000000000006', 'asset', NULL, 'system@demo', NOW()),
('0c8b888e-8dc8-5e9f-af0e-974fb8b438a6', (SELECT id FROM tags WHERE name = 'advisory' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f100006-0000-4000-8000-000000000006', 'asset', NULL, 'system@demo', NOW()),
('db0efef1-a251-5ad3-a319-e454f77ce211', (SELECT id FROM tags WHERE name = 'iot' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f100006-0000-4000-8000-000000000006', 'asset', NULL, 'system@demo', NOW()),
('a4425879-616b-5e22-8d53-316ba797625d', (SELECT id FROM tags WHERE name = 'draft' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f100006-0000-4000-8000-000000000006', 'asset', NULL, 'system@demo', NOW()),
('74f28662-c442-54cd-92ef-2ad7b925ee3f', (SELECT id FROM tags WHERE name = 'usage-purpose' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f100007-0000-4000-8000-000000000007', 'asset', NULL, 'system@demo', NOW()),
('5741b901-8efb-5b09-b340-affd8b18e874', (SELECT id FROM tags WHERE name = 'mandatory' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f100007-0000-4000-8000-000000000007', 'asset', NULL, 'system@demo', NOW()),
('866688cc-ff09-5b34-992f-99152f1c3c71', (SELECT id FROM tags WHERE name = 'gdpr' AND namespace_id = '02600104-0000-4000-8000-000000000005'), '0f100007-0000-4000-8000-000000000007', 'asset', NULL, 'system@demo', NOW()),
('25babf96-2b1f-5753-b769-89ccd4e3dcd3', (SELECT id FROM tags WHERE name = 'ml' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f100007-0000-4000-8000-000000000007', 'asset', NULL, 'system@demo', NOW()),
('eb69856a-76b4-52e2-a320-cc1d91c443d0', (SELECT id FROM tags WHERE name = 'custom' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f100008-0000-4000-8000-000000000008', 'asset', NULL, 'system@demo', NOW()),
('0d009826-7408-567a-bc75-304c2befdb14', (SELECT id FROM tags WHERE name = 'mandatory' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f100008-0000-4000-8000-000000000008', 'asset', NULL, 'system@demo', NOW()),
('7b78b61c-7a94-59be-8126-4beab5a3d070', (SELECT id FROM tags WHERE name = 'cross-domain' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f100008-0000-4000-8000-000000000008', 'asset', NULL, 'system@demo', NOW())
ON CONFLICT (tag_id, entity_id, entity_type) DO NOTHING;

-- BEGIN access policies (generated from demo_access_policies.yaml — do not edit by hand)
-- Audiences, asset collections, policies (+ index) and the UC target of the Access Policies
-- example. Source: data/demo_access_policies.yaml.

INSERT INTO access_audiences (id, uid, name, description, status, version, version_family_id, created_by, updated_by, submitted_by, approved_by, members, refinement, created_at, updated_at) VALUES
('1a000001-0000-4000-8000-000000000001', 'urn:ontos:audience:1a000001-0000-4000-8000-000000000001', 'Sales Analysts', 'Analysts who build sales dashboards and forecasts.', 'active', '1.0.0', '1a000001-0000-4000-8000-000000000001', 'system@demo', 'system@demo', 'system@demo', 'steward@demo', '["group:sales-analysts", "user:alice.chen@example.com"]', '[]', NOW(), NOW()),
('1a000002-0000-4000-8000-000000000002', 'urn:ontos:audience:1a000002-0000-4000-8000-000000000002', 'Finance Team', 'Finance controllers who maintain the general ledger.', 'active', '1.0.0', '1a000002-0000-4000-8000-000000000002', 'system@demo', 'system@demo', 'system@demo', 'steward@demo', '["group:finance"]', '[]', NOW(), NOW()),
('1a000003-0000-4000-8000-000000000003', 'urn:ontos:audience:1a000003-0000-4000-8000-000000000003', 'HR Partners', 'HR business partners with access to employee records.', 'active', '1.0.0', '1a000003-0000-4000-8000-000000000003', 'system@demo', 'system@demo', 'system@demo', 'steward@demo', '["group:hr-partners"]', '[]', NOW(), NOW()),
('1a000004-0000-4000-8000-000000000004', 'urn:ontos:audience:1a000004-0000-4000-8000-000000000004', 'Data Science', 'Data scientists working on customer features.', 'active', '1.0.0', '1a000004-0000-4000-8000-000000000004', 'system@demo', 'system@demo', 'system@demo', 'steward@demo', '["group:data-science"]', '[]', NOW(), NOW()),
('1a000005-0000-4000-8000-000000000005', 'urn:ontos:audience:1a000005-0000-4000-8000-000000000005', 'Data Stewards', 'Everyone holding the Data Steward business role (dynamic — resolved from Ontos ownership).', 'active', '1.0.0', '1a000005-0000-4000-8000-000000000005', 'system@demo', 'system@demo', 'system@demo', 'steward@demo', '[]', '[{"leftOperand": "ontos:businessRole", "operator": "eq", "rightOperand": "Data Steward"}]', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;

INSERT INTO access_asset_collections (id, uid, name, description, status, version, version_family_id, created_by, updated_by, submitted_by, approved_by, members, refinement, created_at, updated_at) VALUES
('1a100001-0000-4000-8000-000000000001', 'urn:ontos:asset-collection:1a100001-0000-4000-8000-000000000001', 'Sales data', 'Curated sales tables and the sales reporting view.', 'active', '1.0.0', '1a100001-0000-4000-8000-000000000001', 'system@demo', 'system@demo', 'system@demo', 'steward@demo', '["uc:demo_enterprise.sales", "uc:demo_analytics.reporting.v_sales_summary"]', '[]', NOW(), NOW()),
('1a100002-0000-4000-8000-000000000002', 'urn:ontos:asset-collection:1a100002-0000-4000-8000-000000000002', 'Finance ledger', 'Invoices, payments and GL accounts.', 'active', '1.0.0', '1a100002-0000-4000-8000-000000000002', 'system@demo', 'system@demo', 'system@demo', 'steward@demo', '["uc:demo_enterprise.finance"]', '[]', NOW(), NOW()),
('1a100003-0000-4000-8000-000000000003', 'urn:ontos:asset-collection:1a100003-0000-4000-8000-000000000003', 'HR records', 'Employee and department records (restricted).', 'active', '1.0.0', '1a100003-0000-4000-8000-000000000003', 'system@demo', 'system@demo', 'system@demo', 'steward@demo', '["uc:demo_enterprise.hr"]', '[]', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;

INSERT INTO access_policies (id, uid, name, description, status, version, version_family_id, created_by, updated_by, submitted_by, approved_by, policy_type, conflict, inherit_from, body, subject_entity_type, subject_entity_id, created_at, updated_at) VALUES
('1a200001-0000-4000-8000-000000000001', 'urn:ontos:policy:1a200001-0000-4000-8000-000000000001', 'Sales analytics read', 'Sales analysts read the sales data — never HR records.', 'active', '1.0.0', '1a200001-0000-4000-8000-000000000001', 'system@demo', 'system@demo', 'system@demo', 'steward@demo', 'Set', 'prohibit', '[]', '{"obligation": [], "permission": [{"action": "read", "assignee": "urn:ontos:audience:1a000001-0000-4000-8000-000000000001", "assigner": null, "constraint": [], "target": "urn:ontos:asset-collection:1a100001-0000-4000-8000-000000000001"}], "prohibition": [{"action": "read", "assignee": "urn:ontos:audience:1a000001-0000-4000-8000-000000000001", "assigner": null, "constraint": [], "target": "urn:ontos:asset-collection:1a100003-0000-4000-8000-000000000003"}]}', NULL, NULL, NOW(), NOW()),
('1a200002-0000-4000-8000-000000000002', 'urn:ontos:policy:1a200002-0000-4000-8000-000000000002', 'Finance ledger maintenance', 'Finance reads and maintains the ledger until the end of the 2027 audit cycle.', 'active', '1.0.0', '1a200002-0000-4000-8000-000000000002', 'system@demo', 'system@demo', 'system@demo', 'steward@demo', 'Set', 'prohibit', '[]', '{"obligation": [], "permission": [{"action": "read", "assignee": "urn:ontos:audience:1a000002-0000-4000-8000-000000000002", "assigner": null, "constraint": [{"leftOperand": "dateTime", "operator": "lteq", "rightOperand": "2027-12-31T23:59:59Z"}], "target": "urn:ontos:asset-collection:1a100002-0000-4000-8000-000000000002"}, {"action": "modify", "assignee": "urn:ontos:audience:1a000002-0000-4000-8000-000000000002", "assigner": null, "constraint": [{"leftOperand": "dateTime", "operator": "lteq", "rightOperand": "2027-12-31T23:59:59Z"}], "target": "urn:ontos:asset-collection:1a100002-0000-4000-8000-000000000002"}], "prohibition": []}', NULL, NULL, NOW(), NOW()),
('1a200003-0000-4000-8000-000000000003', 'urn:ontos:policy:1a200003-0000-4000-8000-000000000003', 'Steward catalog browse', 'Data stewards see every object''s metadata in the enterprise catalog.', 'active', '1.0.0', '1a200003-0000-4000-8000-000000000003', 'system@demo', 'system@demo', 'system@demo', 'steward@demo', 'Set', 'prohibit', '[]', '{"obligation": [], "permission": [{"action": "ontos:browse", "assignee": "urn:ontos:audience:1a000005-0000-4000-8000-000000000005", "assigner": null, "constraint": [], "target": "uc:demo_enterprise"}], "prohibition": []}', NULL, NULL, NOW(), NOW()),
('1a200004-0000-4000-8000-000000000004', 'urn:ontos:policy:1a200004-0000-4000-8000-000000000004', 'HR records read', 'HR partners read employee records once the HR data owner approves.', 'active', '1.0.0', '1a200004-0000-4000-8000-000000000004', 'system@demo', 'system@demo', 'system@demo', 'steward@demo', 'Set', 'prohibit', '[]', '{"obligation": [], "permission": [{"action": "read", "assignee": "urn:ontos:audience:1a000003-0000-4000-8000-000000000003", "assigner": null, "constraint": [], "duty": [{"action": "ontos:obtainApproval", "assignee": "urn:ontos:audience:1a000003-0000-4000-8000-000000000003", "assigner": null, "constraint": [], "target": null}], "target": "urn:ontos:asset-collection:1a100003-0000-4000-8000-000000000003"}], "prohibition": []}', NULL, NULL, NOW(), NOW()),
('1a200005-0000-4000-8000-000000000005', 'urn:ontos:policy:1a200005-0000-4000-8000-000000000005', 'Prepared sales — terms of use', 'Terms every consumer of the Prepared Sales Transactions product agrees to.', 'active', '1.0.0', '1a200005-0000-4000-8000-000000000005', 'system@demo', 'system@demo', 'system@demo', 'steward@demo', 'Offer', 'prohibit', '[]', '{"obligation": [], "permission": [{"action": "read", "assignee": null, "assigner": "user:john.doe@company.com", "constraint": [], "duty": [{"action": "ontos:acknowledgeTerms", "assignee": null, "assigner": "user:john.doe@company.com", "constraint": [], "target": null}], "target": "uc:demo_enterprise.sales.orders"}], "prohibition": [{"action": "modify", "assignee": null, "assigner": "user:john.doe@company.com", "constraint": [], "target": "uc:demo_enterprise.sales.orders"}]}', 'data_product', '00700002-0000-4000-8000-000000000002', NOW(), NOW()),
('1a200006-0000-4000-8000-000000000006', 'urn:ontos:policy:1a200006-0000-4000-8000-000000000006', 'Customer features for data science', 'Draft — data scientists read the customer feature view (under discussion).', 'draft', '1.0.0', '1a200006-0000-4000-8000-000000000006', 'system@demo', 'system@demo', NULL, NULL, 'Set', 'prohibit', '[]', '{"obligation": [], "permission": [{"action": "read", "assignee": "urn:ontos:audience:1a000004-0000-4000-8000-000000000004", "assigner": null, "constraint": [], "target": "uc:demo_analytics.data_science.v_customer_features"}], "prohibition": []}', NULL, NULL, NOW(), NOW())
ON CONFLICT (id) DO NOTHING;

INSERT INTO access_policy_index (id, policy_id, rule_kind, role, value)
SELECT column1, column2, column3, column4, column5 FROM (VALUES
('1a400001-0000-4000-8000-000000000001', '1a200001-0000-4000-8000-000000000001', 'permission', 'action', 'read'),
('1a400002-0000-4000-8000-000000000002', '1a200001-0000-4000-8000-000000000001', 'permission', 'assignee', 'urn:ontos:audience:1a000001-0000-4000-8000-000000000001'),
('1a400003-0000-4000-8000-000000000003', '1a200001-0000-4000-8000-000000000001', 'permission', 'target', 'urn:ontos:asset-collection:1a100001-0000-4000-8000-000000000001'),
('1a400004-0000-4000-8000-000000000004', '1a200001-0000-4000-8000-000000000001', 'prohibition', 'action', 'read'),
('1a400005-0000-4000-8000-000000000005', '1a200001-0000-4000-8000-000000000001', 'prohibition', 'assignee', 'urn:ontos:audience:1a000001-0000-4000-8000-000000000001'),
('1a400006-0000-4000-8000-000000000006', '1a200001-0000-4000-8000-000000000001', 'prohibition', 'target', 'urn:ontos:asset-collection:1a100003-0000-4000-8000-000000000003'),
('1a400007-0000-4000-8000-000000000007', '1a200002-0000-4000-8000-000000000002', 'permission', 'action', 'modify'),
('1a400008-0000-4000-8000-000000000008', '1a200002-0000-4000-8000-000000000002', 'permission', 'action', 'read'),
('1a400009-0000-4000-8000-000000000009', '1a200002-0000-4000-8000-000000000002', 'permission', 'assignee', 'urn:ontos:audience:1a000002-0000-4000-8000-000000000002'),
('1a40000a-0000-4000-8000-000000000010', '1a200002-0000-4000-8000-000000000002', 'permission', 'target', 'urn:ontos:asset-collection:1a100002-0000-4000-8000-000000000002'),
('1a40000b-0000-4000-8000-000000000011', '1a200003-0000-4000-8000-000000000003', 'permission', 'action', 'ontos:browse'),
('1a40000c-0000-4000-8000-000000000012', '1a200003-0000-4000-8000-000000000003', 'permission', 'assignee', 'urn:ontos:audience:1a000005-0000-4000-8000-000000000005'),
('1a40000d-0000-4000-8000-000000000013', '1a200003-0000-4000-8000-000000000003', 'permission', 'target', 'uc:demo_enterprise'),
('1a40000e-0000-4000-8000-000000000014', '1a200004-0000-4000-8000-000000000004', 'permission', 'action', 'read'),
('1a40000f-0000-4000-8000-000000000015', '1a200004-0000-4000-8000-000000000004', 'permission', 'assignee', 'urn:ontos:audience:1a000003-0000-4000-8000-000000000003'),
('1a400010-0000-4000-8000-000000000016', '1a200004-0000-4000-8000-000000000004', 'permission', 'target', 'urn:ontos:asset-collection:1a100003-0000-4000-8000-000000000003'),
('1a400011-0000-4000-8000-000000000017', '1a200005-0000-4000-8000-000000000005', 'permission', 'action', 'read'),
('1a400012-0000-4000-8000-000000000018', '1a200005-0000-4000-8000-000000000005', 'permission', 'assigner', 'user:john.doe@company.com'),
('1a400013-0000-4000-8000-000000000019', '1a200005-0000-4000-8000-000000000005', 'permission', 'target', 'uc:demo_enterprise.sales.orders'),
('1a400014-0000-4000-8000-000000000020', '1a200005-0000-4000-8000-000000000005', 'prohibition', 'action', 'modify'),
('1a400015-0000-4000-8000-000000000021', '1a200005-0000-4000-8000-000000000005', 'prohibition', 'assigner', 'user:john.doe@company.com'),
('1a400016-0000-4000-8000-000000000022', '1a200005-0000-4000-8000-000000000005', 'prohibition', 'target', 'uc:demo_enterprise.sales.orders'),
('1a400017-0000-4000-8000-000000000023', '1a200006-0000-4000-8000-000000000006', 'permission', 'action', 'read'),
('1a400018-0000-4000-8000-000000000024', '1a200006-0000-4000-8000-000000000006', 'permission', 'assignee', 'urn:ontos:audience:1a000004-0000-4000-8000-000000000004'),
('1a400019-0000-4000-8000-000000000025', '1a200006-0000-4000-8000-000000000006', 'permission', 'target', 'uc:demo_analytics.data_science.v_customer_features')
) AS v WHERE NOT EXISTS (SELECT 1 FROM access_policy_index i WHERE i.policy_id = v.column2)
ON CONFLICT (id) DO NOTHING;

INSERT INTO access_targets (id, uid, name, description, status, version, version_family_id, created_by, updated_by, submitted_by, approved_by, key, system, connection, scope, delivery_modes, reconcile_schedule, drift_policy, created_at, updated_at) VALUES
('1a300001-0000-4000-8000-000000000001', 'urn:ontos:target:1a300001-0000-4000-8000-000000000001', 'Unity Catalog — demo catalogs', 'Releases for the demo catalogs ship as a runbook or to Git; drift is checked daily.', 'active', '1.0.0', '1a300001-0000-4000-8000-000000000001', 'system@demo', 'system@demo', 'system@demo', 'steward@demo', 'uc', 'uc', '{}', '["demo_enterprise", "demo_analytics"]', '["manual", "indirect"]', '0 0 6 * * ?', 'report', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;

-- END access policies
