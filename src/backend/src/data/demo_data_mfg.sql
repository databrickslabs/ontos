-- ============================================================================
-- MFG Demo Data — preset=mfg
-- ============================================================================
-- Standalone demo pack loaded via:
--   POST /api/settings/demo-data/load?preset=mfg
--
-- This pack is fully self-contained: loading it on an empty database produces
-- a complete Manufacturing vertical demo with no implicit content from any
-- other preset.
--
-- Dataset identifier: 0003 (second UUID group)
-- UUID Format: {type:3}{seq:5}-0003-4000-8000-00000000000N
-- ============================================================================

BEGIN;

-- ============================================================================
-- 0. SHARED PARENT ROWS (idempotent foundation)
-- ============================================================================
-- MFG data_domains FK to base "Core" and "Supply Chain" parents below.
-- Inserted ON CONFLICT DO NOTHING so it is safe to load this preset on top of
-- an empty DB or alongside other presets.

INSERT INTO data_domains (id, name, description, parent_id, created_by, created_at, updated_at) VALUES
('00000001-0000-4000-8000-000000000001', 'Core', 'General, cross-company business concepts.', NULL, 'system@demo', NOW(), NOW()),
('00000006-0000-4000-8000-000000000006', 'Supply Chain', 'Logistics, inventory management, reordering, and supplier relations.', '00000001-0000-4000-8000-000000000001', 'system@demo', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 1. DATA DOMAINS (MFG-specific, children of Core)
-- ============================================================================

INSERT INTO data_domains (id, name, description, parent_id, created_by, created_at, updated_at) VALUES
('00000001-0003-4000-8000-000000000001', 'Production', 'Manufacturing execution, work orders, and production line data.', '00000001-0000-4000-8000-000000000001', 'system@demo', NOW(), NOW()),
('00000002-0003-4000-8000-000000000002', 'Quality', 'Quality control, inspections, non-conformance reports, and CAPA.', '00000001-0000-4000-8000-000000000001', 'system@demo', NOW(), NOW()),
('00000003-0003-4000-8000-000000000003', 'Maintenance', 'Equipment maintenance, predictive analytics, and asset lifecycle.', '00000001-0000-4000-8000-000000000001', 'system@demo', NOW(), NOW()),
('00000004-0003-4000-8000-000000000004', 'Safety & EHS', 'Environmental, health, safety incidents, and regulatory compliance.', '00000001-0000-4000-8000-000000000001', 'system@demo', NOW(), NOW()),
('00000005-0003-4000-8000-000000000005', 'Process Engineering', 'Process parameters, SPC data, and recipe management.', '00000001-0003-4000-8000-000000000001', 'system@demo', NOW(), NOW()),
('00000006-0003-4000-8000-000000000006', 'Warehouse & Logistics', 'Warehouse management, material handling, and shipment tracking.', '00000006-0000-4000-8000-000000000006', 'system@demo', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 2. TEAMS
-- ============================================================================

INSERT INTO teams (id, name, title, description, extra_metadata, created_by, updated_by, created_at, updated_at) VALUES
('00100001-0003-4000-8000-000000000001', 'production-engineering', 'Production Engineering Team', 'MES integration, production optimization, and OEE improvement', '{"slack_channel": "https://company.slack.com/channels/prod-eng", "lead": "plant.manager@factory.com"}', 'system@demo', 'system@demo', NOW(), NOW()),
('00100002-0003-4000-8000-000000000002', 'quality-assurance', 'Quality Assurance Team', 'Incoming/in-process/final inspection, SPC analysis, and CAPA management', '{"slack_channel": "https://company.slack.com/channels/qa-team", "tools": ["Minitab", "JMP", "InfinityQS"]}', 'system@demo', 'system@demo', NOW(), NOW()),
('00100003-0003-4000-8000-000000000003', 'predictive-maintenance', 'Predictive Maintenance Team', 'Vibration analysis, thermal imaging, and ML-based failure prediction', '{"slack_channel": "https://company.slack.com/channels/pred-maint", "responsibilities": ["Condition Monitoring", "CMMS", "Spare Parts Optimization"]}', 'system@demo', 'system@demo', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 2b. TEAM MEMBERS
-- ============================================================================

INSERT INTO team_members (id, team_id, member_type, member_identifier, app_role_override_id, added_by, created_at, updated_at) VALUES
('00200001-0003-4000-8000-000000000001', '00100001-0003-4000-8000-000000000001', 'user', 'plant.manager@factory.com', (SELECT id FROM app_roles WHERE name = 'Data Producer'), 'system@demo', NOW(), NOW()),
('00200002-0003-4000-8000-000000000002', '00100001-0003-4000-8000-000000000001', 'group', 'production-engineers', NULL, 'system@demo', NOW(), NOW()),
('00200003-0003-4000-8000-000000000003', '00100002-0003-4000-8000-000000000002', 'user', 'qa.director@factory.com', (SELECT id FROM app_roles WHERE name = 'Data Producer'), 'system@demo', NOW(), NOW()),
('00200004-0003-4000-8000-000000000004', '00100002-0003-4000-8000-000000000002', 'group', 'quality-inspectors', NULL, 'system@demo', NOW(), NOW()),
('00200005-0003-4000-8000-000000000005', '00100003-0003-4000-8000-000000000003', 'user', 'reliability.eng@factory.com', (SELECT id FROM app_roles WHERE name = 'Data Producer'), 'system@demo', NOW(), NOW()),
('00200006-0003-4000-8000-000000000006', '00100003-0003-4000-8000-000000000003', 'group', 'maintenance-technicians', NULL, 'system@demo', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 3. PROJECTS
-- ============================================================================

INSERT INTO projects (id, name, title, description, project_type, owner_team_id, extra_metadata, created_by, updated_by, created_at, updated_at) VALUES
('00300001-0003-4000-8000-000000000001', 'smart-factory', 'Smart Factory Initiative', 'Industry 4.0 digital twin, real-time OEE tracking, and AI-driven production scheduling', 'TEAM', '00100001-0003-4000-8000-000000000001', '{"budget": "$1.8M", "timeline": "15 months", "technologies": ["Azure IoT", "Digital Twin", "Edge Computing"], "priority": "high"}', 'system@demo', 'system@demo', NOW(), NOW()),
('00300002-0003-4000-8000-000000000002', 'zero-defects', 'Zero Defects Program', 'AI-powered visual inspection, real-time SPC, and automated root cause analysis', 'TEAM', '00100002-0003-4000-8000-000000000002', '{"budget": "$900K", "timeline": "8 months", "compliance": ["ISO 9001", "IATF 16949"], "priority": "high"}', 'system@demo', 'system@demo', NOW(), NOW()),
('00300003-0003-4000-8000-000000000003', 'predictive-maintenance-rollout', 'Predictive Maintenance Rollout', 'Deploy vibration and thermal sensors across critical assets with ML failure prediction', 'TEAM', '00100003-0003-4000-8000-000000000003', '{"budget": "$650K", "timeline": "6 months", "target_uptime": "99.2%", "priority": "medium"}', 'system@demo', 'system@demo', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 3b. PROJECT-TEAM ASSOCIATIONS
-- ============================================================================

INSERT INTO project_teams (project_id, team_id, assigned_by, assigned_at) VALUES
('00300001-0003-4000-8000-000000000001', '00100001-0003-4000-8000-000000000001', 'system@demo', NOW()),
('00300001-0003-4000-8000-000000000001', '00100003-0003-4000-8000-000000000003', 'system@demo', NOW()),
('00300002-0003-4000-8000-000000000002', '00100002-0003-4000-8000-000000000002', 'system@demo', NOW()),
('00300002-0003-4000-8000-000000000002', '00100001-0003-4000-8000-000000000001', 'system@demo', NOW()),
('00300003-0003-4000-8000-000000000003', '00100003-0003-4000-8000-000000000003', 'system@demo', NOW()),
('00300003-0003-4000-8000-000000000003', '00100001-0003-4000-8000-000000000001', 'system@demo', NOW())

ON CONFLICT (project_id, team_id) DO NOTHING;


-- ============================================================================
-- 4. DATA CONTRACTS
-- ============================================================================

INSERT INTO data_contracts (id, name, kind, api_version, version, status, published, owner_team_id, description_purpose, description_usage, description_limitations, publication_scope, created_by, updated_by, created_at, updated_at, version_family_id) VALUES
('00400001-0003-4000-8000-000000000001', 'Production Line Data Contract', 'DataContract', 'v3.1.0', '1.0.0', 'active', true, '00100001-0003-4000-8000-000000000001', 'Real-time production line data from MES including work orders, cycle times, and machine states', 'OEE calculation, production scheduling optimization, and bottleneck analysis', 'PLC data sampled at 1s intervals; MES timestamps may drift ±500ms; downtime codes require operator confirmation', 'org', 'system@demo', 'system@demo', NOW(), NOW(), '00400001-0003-4000-8000-000000000001'),
('00400002-0003-4000-8000-000000000002', 'Quality Inspection Contract', 'DataContract', 'v3.1.0', '1.0.0', 'active', true, '00100002-0003-4000-8000-000000000002', 'In-process and final inspection measurements, defect classifications, and SPC control chart data', 'Real-time quality dashboards, Cpk/Ppk tracking, and automated non-conformance routing', 'CMM measurement uncertainty ±0.005mm; visual inspection results are categorical; SPC rules per AIAG manual', 'org', 'system@demo', 'system@demo', NOW(), NOW(), '00400002-0003-4000-8000-000000000002'),
('00400003-0003-4000-8000-000000000003', 'Equipment Health Contract', 'DataContract', 'v3.1.0', '2.0.0', 'active', true, '00100003-0003-4000-8000-000000000003', 'Vibration, temperature, pressure, and current sensor data from critical production equipment', 'Predictive maintenance models, remaining useful life estimation, and maintenance work order prioritization', 'Sensor data sampled at 10Hz for vibration, 1Hz for temperature; edge gateway buffers up to 1h during connectivity loss', 'org', 'system@demo', 'system@demo', NOW(), NOW(), '00400003-0003-4000-8000-000000000003'),
('00400004-0003-4000-8000-000000000004', 'EHS Incident Contract', 'DataContract', 'v3.1.0', '1.0.0', 'active', true, '00100002-0003-4000-8000-000000000002', 'Safety incidents, near-misses, environmental monitoring, and OSHA recordable events', 'Safety trend analysis, leading indicator dashboards, and regulatory reporting (OSHA 300 log)', 'Incident severity classification per ANSI Z16.1; near-miss reporting is voluntary and likely under-reported', 'org', 'system@demo', 'system@demo', NOW(), NOW(), '00400004-0003-4000-8000-000000000004'),
('00400005-0003-4000-8000-000000000005', 'Bill of Materials Contract', 'DataContract', 'v3.1.0', '1.0.0', 'draft', false, '00100001-0003-4000-8000-000000000001', 'Engineering and manufacturing BOMs with revision history and where-used relationships', 'Cost roll-up, material requirements planning, and engineering change impact analysis', 'BOM effectivity dates may overlap during ECN transitions; phantom assemblies excluded from cost roll-up', 'none', 'system@demo', 'system@demo', NOW(), NOW(), '00400005-0003-4000-8000-000000000005')
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 4b. DATA CONTRACT SCHEMA OBJECTS
-- ============================================================================

INSERT INTO data_contract_schema_objects (id, contract_id, name, logical_type, physical_name, description) VALUES
-- Production Line
('00500001-0003-4000-8000-000000000001', '00400001-0003-4000-8000-000000000001', 'work_orders', 'object', 'mes.work_orders', 'Production work orders and batch records'),
('00500002-0003-4000-8000-000000000002', '00400001-0003-4000-8000-000000000001', 'machine_states', 'object', 'mes.machine_state_log', 'Machine state transitions (running, idle, down, changeover)'),
('00500003-0003-4000-8000-000000000003', '00400001-0003-4000-8000-000000000001', 'cycle_times', 'object', 'mes.cycle_time_actuals', 'Actual vs. standard cycle time measurements'),

-- Quality Inspection
('00500004-0003-4000-8000-000000000004', '00400002-0003-4000-8000-000000000002', 'inspections', 'object', 'quality.inspection_results', 'Dimensional and visual inspection measurements'),
('00500005-0003-4000-8000-000000000005', '00400002-0003-4000-8000-000000000002', 'defects', 'object', 'quality.defect_log', 'Defect classifications and dispositions'),
('00500006-0003-4000-8000-000000000006', '00400002-0003-4000-8000-000000000002', 'spc_data', 'object', 'quality.spc_measurements', 'Statistical process control data points'),

-- Equipment Health
('00500007-0003-4000-8000-000000000007', '00400003-0003-4000-8000-000000000003', 'sensor_readings', 'object', 'maintenance.sensor_timeseries', 'Equipment sensor time-series data'),
('00500008-0003-4000-8000-000000000008', '00400003-0003-4000-8000-000000000003', 'maintenance_records', 'object', 'maintenance.work_orders', 'Maintenance work orders and completion records'),

-- EHS
('00500009-0003-4000-8000-000000000009', '00400004-0003-4000-8000-000000000004', 'incidents', 'object', 'ehs.safety_incidents', 'Safety incidents and near-miss reports'),
('0050000a-0003-4000-8000-000000000010', '00400004-0003-4000-8000-000000000004', 'environmental_readings', 'object', 'ehs.environmental_monitoring', 'Emissions, noise, and waste monitoring')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 4c. DATA CONTRACT SCHEMA PROPERTIES
-- ============================================================================

INSERT INTO data_contract_schema_properties (id, object_id, name, logical_type, required, "unique", primary_key, partitioned, primary_key_position, partition_key_position, critical_data_element, description) VALUES
-- work_orders table
('00600001-0003-4000-8000-000000000001', '00500001-0003-4000-8000-000000000001', 'work_order_id', 'string', true, true, true, false, 1, -1, true, 'MES work order number'),
('00600002-0003-4000-8000-000000000002', '00500001-0003-4000-8000-000000000001', 'part_number', 'string', true, false, false, false, -1, -1, true, 'Manufactured part number'),
('00600003-0003-4000-8000-000000000003', '00500001-0003-4000-8000-000000000001', 'quantity_planned', 'integer', true, false, false, false, -1, -1, false, 'Planned production quantity'),
('00600004-0003-4000-8000-000000000004', '00500001-0003-4000-8000-000000000001', 'quantity_produced', 'integer', true, false, false, false, -1, -1, true, 'Actual good parts produced'),
('00600005-0003-4000-8000-000000000005', '00500001-0003-4000-8000-000000000001', 'scrap_count', 'integer', true, false, false, false, -1, -1, true, 'Number of scrapped parts'),
('00600006-0003-4000-8000-000000000006', '00500001-0003-4000-8000-000000000001', 'start_time', 'timestamp', true, false, false, true, -1, 1, false, 'Work order start timestamp'),

-- inspections table
('00600007-0003-4000-8000-000000000007', '00500004-0003-4000-8000-000000000004', 'inspection_id', 'string', true, true, true, false, 1, -1, true, 'Unique inspection record ID'),
('00600008-0003-4000-8000-000000000008', '00500004-0003-4000-8000-000000000004', 'part_number', 'string', true, false, false, false, -1, -1, true, 'Inspected part number'),
('00600009-0003-4000-8000-000000000009', '00500004-0003-4000-8000-000000000004', 'characteristic', 'string', true, false, false, false, -1, -1, false, 'Measured characteristic name'),
('0060000a-0003-4000-8000-000000000010', '00500004-0003-4000-8000-000000000004', 'measured_value', 'decimal', true, false, false, false, -1, -1, true, 'Actual measured value'),
('0060000b-0003-4000-8000-000000000011', '00500004-0003-4000-8000-000000000004', 'upper_spec', 'decimal', true, false, false, false, -1, -1, false, 'Upper specification limit'),
('0060000c-0003-4000-8000-000000000012', '00500004-0003-4000-8000-000000000004', 'lower_spec', 'decimal', true, false, false, false, -1, -1, false, 'Lower specification limit'),
('0060000d-0003-4000-8000-000000000013', '00500004-0003-4000-8000-000000000004', 'disposition', 'string', true, false, false, false, -1, -1, true, 'accept, reject, rework, use_as_is'),

-- sensor_readings table
('0060000e-0003-4000-8000-000000000014', '00500007-0003-4000-8000-000000000007', 'asset_id', 'string', true, false, false, false, -1, -1, true, 'Equipment asset tag'),
('0060000f-0003-4000-8000-000000000015', '00500007-0003-4000-8000-000000000007', 'sensor_type', 'string', true, false, false, false, -1, -1, false, 'vibration, temperature, pressure, current'),
('00600010-0003-4000-8000-000000000016', '00500007-0003-4000-8000-000000000007', 'reading_value', 'decimal', true, false, false, false, -1, -1, true, 'Sensor reading value in SI units'),
('00600011-0003-4000-8000-000000000017', '00500007-0003-4000-8000-000000000007', 'reading_ts', 'timestamp', true, false, false, true, -1, 1, false, 'Reading timestamp (UTC)'),
('00600012-0003-4000-8000-000000000018', '00500007-0003-4000-8000-000000000007', 'health_score', 'decimal', false, false, false, false, -1, -1, true, 'ML-derived equipment health score (0-100)'),

-- machine_states table (00500002 — Production Line)
('00600013-0003-4000-8000-000000000019', '00500002-0003-4000-8000-000000000002', 'asset_id', 'string', true, false, true, false, 1, -1, true, 'Machine asset tag (composite PK with state_ts)'),
('00600014-0003-4000-8000-000000000020', '00500002-0003-4000-8000-000000000002', 'state_ts', 'timestamp', true, false, true, true, 2, 1, true, 'State change timestamp (UTC, partition)'),
('00600015-0003-4000-8000-000000000021', '00500002-0003-4000-8000-000000000002', 'state', 'string', true, false, false, false, -1, -1, true, 'running | idle | down | changeover'),
('00600016-0003-4000-8000-000000000022', '00500002-0003-4000-8000-000000000002', 'reason_code', 'string', false, false, false, false, -1, -1, false, 'Operator-confirmed downtime reason code'),

-- cycle_times table (00500003)
('00600017-0003-4000-8000-000000000023', '00500003-0003-4000-8000-000000000003', 'cycle_id', 'string', true, true, true, false, 1, -1, true, 'Unique cycle identifier'),
('00600018-0003-4000-8000-000000000024', '00500003-0003-4000-8000-000000000003', 'work_order_id', 'string', true, false, false, false, -1, -1, true, 'FK to work_orders.work_order_id'),
('00600019-0003-4000-8000-000000000025', '00500003-0003-4000-8000-000000000003', 'standard_seconds', 'decimal', true, false, false, false, -1, -1, false, 'Standard cycle time (seconds)'),
('0060001a-0003-4000-8000-000000000026', '00500003-0003-4000-8000-000000000003', 'actual_seconds', 'decimal', true, false, false, false, -1, -1, true, 'Actual cycle time (seconds)'),
('0060001b-0003-4000-8000-000000000027', '00500003-0003-4000-8000-000000000003', 'measured_at', 'timestamp', true, false, false, true, -1, 1, false, 'Cycle measurement time'),

-- defects table (00500005 — Quality Inspection)
('0060001c-0003-4000-8000-000000000028', '00500005-0003-4000-8000-000000000005', 'defect_id', 'string', true, true, true, false, 1, -1, true, 'Unique defect identifier'),
('0060001d-0003-4000-8000-000000000029', '00500005-0003-4000-8000-000000000005', 'inspection_id', 'string', true, false, false, false, -1, -1, true, 'FK to inspections.inspection_id'),
('0060001e-0003-4000-8000-000000000030', '00500005-0003-4000-8000-000000000005', 'defect_code', 'string', true, false, false, false, -1, -1, true, 'Standardized defect classification code'),
('0060001f-0003-4000-8000-000000000031', '00500005-0003-4000-8000-000000000005', 'severity', 'string', true, false, false, false, -1, -1, false, 'minor | major | critical'),
('00600020-0003-4000-8000-000000000032', '00500005-0003-4000-8000-000000000005', 'disposition', 'string', true, false, false, false, -1, -1, true, 'rework | scrap | use_as_is | return_to_supplier'),

-- spc_data table (00500006)
('00600021-0003-4000-8000-000000000033', '00500006-0003-4000-8000-000000000006', 'spc_id', 'string', true, true, true, false, 1, -1, true, 'Unique SPC point identifier'),
('00600022-0003-4000-8000-000000000034', '00500006-0003-4000-8000-000000000006', 'characteristic', 'string', true, false, false, false, -1, -1, true, 'Characteristic under control'),
('00600023-0003-4000-8000-000000000035', '00500006-0003-4000-8000-000000000006', 'measurement', 'decimal', true, false, false, false, -1, -1, true, 'Measured value'),
('00600024-0003-4000-8000-000000000036', '00500006-0003-4000-8000-000000000006', 'subgroup_id', 'string', false, false, false, false, -1, -1, false, 'Subgroup grouping for X-bar charts'),
('00600025-0003-4000-8000-000000000037', '00500006-0003-4000-8000-000000000006', 'measured_ts', 'timestamp', true, false, false, true, -1, 1, false, 'Measurement timestamp'),

-- maintenance_records table (00500008 — Equipment Health)
('00600026-0003-4000-8000-000000000038', '00500008-0003-4000-8000-000000000008', 'wo_id', 'string', true, true, true, false, 1, -1, true, 'Maintenance work order identifier'),
('00600027-0003-4000-8000-000000000039', '00500008-0003-4000-8000-000000000008', 'asset_id', 'string', true, false, false, false, -1, -1, true, 'FK to equipment asset'),
('00600028-0003-4000-8000-000000000040', '00500008-0003-4000-8000-000000000008', 'maintenance_type', 'string', true, false, false, false, -1, -1, false, 'preventive | predictive | corrective'),
('00600029-0003-4000-8000-000000000041', '00500008-0003-4000-8000-000000000008', 'completed_ts', 'timestamp', false, false, false, false, -1, -1, false, 'Completion timestamp (NULL until done)'),
('0060002a-0003-4000-8000-000000000042', '00500008-0003-4000-8000-000000000008', 'labor_hours', 'decimal', true, false, false, false, -1, -1, false, 'Labor hours expended'),

-- incidents table (00500009 — EHS)
('0060002b-0003-4000-8000-000000000043', '00500009-0003-4000-8000-000000000009', 'incident_id', 'string', true, true, true, false, 1, -1, true, 'Unique incident identifier'),
('0060002c-0003-4000-8000-000000000044', '00500009-0003-4000-8000-000000000009', 'incident_type', 'string', true, false, false, false, -1, -1, true, 'injury | near_miss | environmental | property_damage'),
('0060002d-0003-4000-8000-000000000045', '00500009-0003-4000-8000-000000000009', 'severity', 'string', true, false, false, false, -1, -1, true, 'Severity per ANSI Z16.1'),
('0060002e-0003-4000-8000-000000000046', '00500009-0003-4000-8000-000000000009', 'reported_at', 'timestamp', true, false, false, true, -1, 1, false, 'Incident reported timestamp'),
('0060002f-0003-4000-8000-000000000047', '00500009-0003-4000-8000-000000000009', 'osha_recordable', 'boolean', true, false, false, false, -1, -1, true, 'Whether incident is OSHA-recordable'),

-- environmental_readings table (0050000a)
('00600030-0003-4000-8000-000000000048', '0050000a-0003-4000-8000-000000000010', 'reading_id', 'string', true, true, true, false, 1, -1, true, 'Unique environmental reading identifier'),
('00600031-0003-4000-8000-000000000049', '0050000a-0003-4000-8000-000000000010', 'metric_type', 'string', true, false, false, false, -1, -1, true, 'emissions | noise | waste'),
('00600032-0003-4000-8000-000000000050', '0050000a-0003-4000-8000-000000000010', 'metric_value', 'decimal', true, false, false, false, -1, -1, true, 'Measured value (units depend on metric_type)'),
('00600033-0003-4000-8000-000000000051', '0050000a-0003-4000-8000-000000000010', 'unit', 'string', true, false, false, false, -1, -1, false, 'Unit of measurement (ppm, dB, kg, ...)'),
('00600034-0003-4000-8000-000000000052', '0050000a-0003-4000-8000-000000000010', 'measured_at', 'timestamp', true, false, false, true, -1, 1, false, 'Measurement timestamp')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 4d. DATA CONTRACT QUALITY CHECKS (Manufacturing-specific)
-- ============================================================================

INSERT INTO data_contract_quality_checks (id, object_id, property_id, level, name, description, dimension, business_impact, severity, type, rule, must_be, must_not_be, must_be_gt, must_be_ge, must_be_lt, must_be_le, must_be_between_min, must_be_between_max, query, engine, implementation, schedule, scheduler) VALUES
-- Work orders
('03000001-0003-4000-8000-000000000001', '00500001-0003-4000-8000-000000000001', '00600005-0003-4000-8000-000000000005', 'property', 'scrap_non_negative',  'scrap_count must be >= 0',                                       'accuracy',     'operational', 'error',   'library', 'rangeCheck', NULL, NULL, NULL, '0', NULL, NULL, NULL, NULL, NULL, NULL, NULL, '@hourly',  'airflow'),
('03000002-0003-4000-8000-000000000002', '00500001-0003-4000-8000-000000000001', '00600004-0003-4000-8000-000000000004', 'property', 'qty_non_negative',    'quantity_produced must be >= 0',                                 'accuracy',     'operational', 'error',   'library', 'rangeCheck', NULL, NULL, NULL, '0', NULL, NULL, NULL, NULL, NULL, NULL, NULL, '@hourly',  'airflow'),
-- Machine states
('03000003-0003-4000-8000-000000000003', '00500002-0003-4000-8000-000000000002', '00600015-0003-4000-8000-000000000021', 'property', 'state_values',        'state must be one of running/idle/down/changeover',              'conformity',   'operational', 'error',   'library', 'enumValues', 'running,idle,down,changeover', NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, '@hourly',  'airflow'),
-- Inspections
('03000004-0003-4000-8000-000000000004', '00500004-0003-4000-8000-000000000004', '0060000d-0003-4000-8000-000000000013', 'property', 'disposition_values',  'disposition must be one of accept/reject/rework/use_as_is',      'conformity',   'regulatory',  'error',   'library', 'enumValues', 'accept,reject,rework,use_as_is', NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, '@hourly',  'airflow'),
('03000005-0003-4000-8000-000000000005', '00500004-0003-4000-8000-000000000004', NULL,                                  'object',   'spec_consistency',    'upper_spec must be > lower_spec for all rows',                   'consistency',  'operational', 'warning', 'sql',     NULL,         NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, 'SELECT MIN(upper_spec - lower_spec) > 0 FROM quality.inspection_results', 'spark', NULL, '@daily', 'airflow'),
-- Sensor readings
('03000006-0003-4000-8000-000000000006', '00500007-0003-4000-8000-000000000007', '00600012-0003-4000-8000-000000000018', 'property', 'health_score_range',  'health_score must be in [0, 100]',                               'accuracy',     'operational', 'warning', 'library', 'rangeCheck', NULL, NULL, NULL, NULL, NULL, NULL, '0', '100', NULL, NULL, NULL, '@hourly',  'airflow'),
('03000007-0003-4000-8000-000000000007', '00500007-0003-4000-8000-000000000007', NULL,                                  'object',   'freshness_15min',     'sensor_readings must have rows within last 15 minutes',          'timeliness',   'operational', 'error',   'sql',     NULL,         NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, 'SELECT MAX(reading_ts) > NOW() - INTERVAL ''15 minutes'' FROM maintenance.sensor_timeseries', 'spark', NULL, '*/5 * * * *', 'airflow'),
-- EHS incidents
('03000008-0003-4000-8000-000000000008', '00500009-0003-4000-8000-000000000009', '0060002c-0003-4000-8000-000000000044', 'property', 'incident_type_values', 'incident_type must be one of injury/near_miss/environmental/property_damage', 'conformity', 'regulatory', 'error', 'library', 'enumValues', 'injury,near_miss,environmental,property_damage', NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, '@hourly', 'airflow')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 5. DATA PRODUCTS
-- ============================================================================

INSERT INTO data_products (id, api_version, kind, status, name, version, tenant, owner_team_id, max_level_inheritance, published, publication_scope, created_at, updated_at, version_family_id) VALUES
('00700001-0003-4000-8000-000000000001', 'v1.0.0', 'DataProduct', 'active', 'Production KPI Dashboard v1', '1.0.0', 'mfg-demo', '00100001-0003-4000-8000-000000000001', 99, true, 'org', NOW(), NOW(), '00700001-0003-4000-8000-000000000001'),
('00700002-0003-4000-8000-000000000002', 'v1.0.0', 'DataProduct', 'active', 'Quality Analytics Platform v1', '1.0.0', 'mfg-demo', '00100002-0003-4000-8000-000000000002', 99, true, 'org', NOW(), NOW(), '00700002-0003-4000-8000-000000000002'),
('00700003-0003-4000-8000-000000000003', 'v1.0.0', 'DataProduct', 'active', 'Predictive Maintenance v1', '1.0.0', 'mfg-demo', '00100003-0003-4000-8000-000000000003', 99, true, 'org', NOW(), NOW(), '00700003-0003-4000-8000-000000000003'),
('00700004-0003-4000-8000-000000000004', 'v1.0.0', 'DataProduct', 'active', 'Supply Chain Visibility v1', '1.0.0', 'mfg-demo', '00100001-0003-4000-8000-000000000001', 99, true, 'org', NOW(), NOW(), '00700004-0003-4000-8000-000000000004'),
('00700005-0003-4000-8000-000000000005', 'v1.0.0', 'DataProduct', 'active', 'EHS Safety Analytics v1', '1.0.0', 'mfg-demo', '00100002-0003-4000-8000-000000000002', 99, true, 'org', NOW(), NOW(), '00700005-0003-4000-8000-000000000005')
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 5b. DATA PRODUCT DESCRIPTIONS
-- ============================================================================

INSERT INTO data_product_descriptions (id, product_id, purpose, usage, limitations) VALUES
('00800001-0003-4000-8000-000000000001', '00700001-0003-4000-8000-000000000001', 'Provide real-time OEE, throughput, cycle time, and downtime KPIs across all production lines and shifts.', 'Shop floor TV dashboards, shift handoff reports, and plant manager weekly reviews. Drill-down to line, station, and operator level.', 'OEE calculation excludes planned maintenance windows. Short stops (<2 min) may be under-reported on legacy PLCs.'),
('00800002-0003-4000-8000-000000000002', '00700002-0003-4000-8000-000000000002', 'Provide real-time SPC charts, Cpk trends, Pareto analysis of defect types, and automated CAPA routing.', 'Quality engineering dashboards, customer audit packages, and supplier quality scorecards. Integrates with QMS for NCR workflow.', 'CMM measurement data has 15-minute batch upload delay. Vision system defect images retained 90 days only.'),
('00800003-0003-4000-8000-000000000003', '00700003-0003-4000-8000-000000000003', 'Predict equipment failures 7-30 days ahead using vibration analysis, thermal trending, and ML models trained on historical CMMS data.', 'Maintenance planning optimization, spare parts pre-staging, and production schedule de-risking. API integration with SAP PM.', 'Model accuracy ~87% for bearing failures, ~72% for electrical faults. Requires minimum 30 days of baseline sensor data per asset.'),
('00800004-0003-4000-8000-000000000004', '00700004-0003-4000-8000-000000000004', 'End-to-end supply chain visibility from raw material receipt through finished goods shipment with real-time WIP tracking.', 'Material shortage alerts, supplier on-time delivery tracking, and finished goods inventory optimization.', 'EDI data from suppliers has 4-hour lag. Container tracking updates depend on port infrastructure availability.'),
('00800005-0003-4000-8000-000000000005', '00700005-0003-4000-8000-000000000005', 'Safety leading and lagging indicator analytics including near-miss trends, TRIR, DART rate, and hazard heat maps.', 'Monthly safety committee reviews, OSHA 300 log automation, and contractor safety qualification tracking.', 'Near-miss data is self-reported and subject to reporting bias. Environmental sensor data gaps during calibration windows.')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 5c. DATA PRODUCT OUTPUT PORTS
-- ============================================================================

INSERT INTO data_product_output_ports (id, product_id, name, version, description, port_type, status, contract_id, contains_pii, auto_approve, server) VALUES
('00900001-0003-4000-8000-000000000001', '00700001-0003-4000-8000-000000000001', 'production_kpi_stream', '1.0.0', 'Real-time OEE and throughput metrics', 'kafka', 'active', NULL, false, true, '{"host": "kafka.factory.com", "topic": "production-kpis-v1"}'),
('00900002-0003-4000-8000-000000000002', '00700001-0003-4000-8000-000000000001', 'production_kpi_dashboard', '1.0.0', 'Shop floor dashboard connection', 'dashboard', 'active', NULL, false, true, '{"location": "https://bi.factory.com/dashboards/oee-v1"}'),
('00900003-0003-4000-8000-000000000003', '00700002-0003-4000-8000-000000000002', 'quality_analytics_delta', '1.0.0', 'Inspection and SPC data lake table', 'table', 'active', NULL, false, false, '{"location": "s3://mfg-lake/quality/analytics/v1", "format": "delta"}'),
('00900004-0003-4000-8000-000000000004', '00700003-0003-4000-8000-000000000003', 'maintenance_predictions_api', '1.0.0', 'Equipment failure prediction API for CMMS', 'api', 'active', NULL, false, false, '{"location": "https://api.factory.com/maintenance/predict/v1"}'),
('00900005-0003-4000-8000-000000000005', '00700004-0003-4000-8000-000000000004', 'supply_chain_visibility_table', '1.0.0', 'End-to-end material tracking table', 'table', 'active', NULL, false, true, '{"location": "s3://mfg-lake/supply-chain/visibility/v1", "format": "delta"}'),
('00900006-0003-4000-8000-000000000006', '00700005-0003-4000-8000-000000000005', 'ehs_dashboard', '1.0.0', 'Safety analytics dashboard connection', 'dashboard', 'active', NULL, false, true, '{"location": "https://bi.factory.com/dashboards/safety-v1"}')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 5d. DATA PRODUCT INPUT PORTS
-- ============================================================================

INSERT INTO data_product_input_ports (id, product_id, name, version, contract_id) VALUES
('00a00001-0003-4000-8000-000000000001', '00700001-0003-4000-8000-000000000001', 'MES Work Orders', '1.0.0', 'production-line-contract-v1'),
('00a00002-0003-4000-8000-000000000002', '00700001-0003-4000-8000-000000000001', 'Machine State Log', '1.0.0', 'production-line-contract-v1'),
('00a00003-0003-4000-8000-000000000003', '00700002-0003-4000-8000-000000000002', 'Inspection Results', '1.0.0', 'quality-inspection-contract-v1'),
('00a00004-0003-4000-8000-000000000004', '00700002-0003-4000-8000-000000000002', 'SPC Measurements', '1.0.0', 'quality-inspection-contract-v1'),
('00a00005-0003-4000-8000-000000000005', '00700003-0003-4000-8000-000000000003', 'Sensor Time-Series', '1.0.0', 'equipment-health-contract-v2'),
('00a00006-0003-4000-8000-000000000006', '00700003-0003-4000-8000-000000000003', 'CMMS History', '1.0.0', 'equipment-health-contract-v2'),
('00a00007-0003-4000-8000-000000000007', '00700004-0003-4000-8000-000000000004', 'WMS Data', '1.0.0', 'production-line-contract-v1'),
('00a00008-0003-4000-8000-000000000008', '00700004-0003-4000-8000-000000000004', 'EDI Supplier Feed', '1.0.0', 'production-line-contract-v1'),
('00a00009-0003-4000-8000-000000000009', '00700005-0003-4000-8000-000000000005', 'Safety Incidents', '1.0.0', 'ehs-incident-contract-v1'),
('00a0000a-0003-4000-8000-000000000010', '00700005-0003-4000-8000-000000000005', 'Environmental Sensors', '1.0.0', 'ehs-incident-contract-v1')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 5e. DATA PRODUCT SUPPORT CHANNELS
-- ============================================================================

INSERT INTO data_product_support_channels (id, product_id, channel, url, tool, scope, description) VALUES
('00b00001-0003-4000-8000-000000000001', '00700001-0003-4000-8000-000000000001', 'production-data-ops', 'https://teams.com/channels/prod-data-ops', 'teams', 'interactive', 'Production data pipeline support'),
('00b00002-0003-4000-8000-000000000002', '00700002-0003-4000-8000-000000000002', 'quality-data-support', 'https://slack.com/channels/quality-data', 'slack', 'issues', NULL),
('00b00003-0003-4000-8000-000000000003', '00700003-0003-4000-8000-000000000003', 'pred-maint-support', 'https://jira.factory.com/projects/PREDMAINT', 'ticket', 'issues', 'JIRA project for predictive maintenance model issues'),
('00b00004-0003-4000-8000-000000000004', '00700004-0003-4000-8000-000000000004', 'supply-chain-ops', 'https://teams.com/channels/sc-visibility', 'teams', 'interactive', NULL),
('00b00005-0003-4000-8000-000000000005', '00700005-0003-4000-8000-000000000005', 'ehs-data-support', 'https://slack.com/channels/ehs-analytics', 'slack', 'announcements', 'Safety data updates and incident alerts')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 5f. DATA PRODUCT TEAMS
-- ============================================================================

INSERT INTO data_product_teams (id, product_id, name, description) VALUES
('00c00001-0003-4000-8000-000000000001', '00700001-0003-4000-8000-000000000001', 'Production Engineering', NULL),
('00c00002-0003-4000-8000-000000000002', '00700002-0003-4000-8000-000000000002', 'Quality Engineering', NULL),
('00c00003-0003-4000-8000-000000000003', '00700003-0003-4000-8000-000000000003', 'Reliability Engineering', NULL),
('00c00004-0003-4000-8000-000000000004', '00700004-0003-4000-8000-000000000004', 'Supply Chain Analytics', NULL),
('00c00005-0003-4000-8000-000000000005', '00700005-0003-4000-8000-000000000005', 'EHS Analytics', NULL)

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 5g. DATA PRODUCT TEAM MEMBERS
-- ============================================================================

INSERT INTO data_product_team_members (id, team_id, username, name, role) VALUES
('00d00001-0003-4000-8000-000000000001', '00c00001-0003-4000-8000-000000000001', 'plant.manager@factory.com', 'Mike Plant', 'owner'),
('00d00002-0003-4000-8000-000000000002', '00c00001-0003-4000-8000-000000000001', 'mes.engineer@factory.com', 'Nina MES', 'contributor'),
('00d00003-0003-4000-8000-000000000003', '00c00002-0003-4000-8000-000000000002', 'qa.director@factory.com', 'Oscar QA', 'owner'),
('00d00004-0003-4000-8000-000000000004', '00c00003-0003-4000-8000-000000000003', 'reliability.eng@factory.com', 'Paula Reliability', 'owner'),
('00d00005-0003-4000-8000-000000000005', '00c00004-0003-4000-8000-000000000004', 'sc.analyst@factory.com', 'Quinn SupplyChain', 'owner'),
('00d00006-0003-4000-8000-000000000006', '00c00005-0003-4000-8000-000000000005', 'ehs.manager@factory.com', 'Rachel EHS', 'owner')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 6. COMPLIANCE POLICIES (MFG-specific)
-- ============================================================================

INSERT INTO compliance_policies (id, name, description, failure_message, rule, category, severity, is_active, created_at, updated_at) VALUES
('01100001-0003-4000-8000-000000000001', 'ISO 9001 Scope Tagging', 'Verify production and quality data products are tagged as under ISO 9001 traceability',
'Production or quality data product is not under ISO 9001. Section 8.5.2 requires lot-level traceability for all manufactured products.',
'MATCH (p:data_product) WHERE p.domain IN [''Production'', ''Quality''] ASSERT HAS_TAG(''iso-9001'')', 'Data Quality', 'critical', true, NOW(), NOW()),

('01100002-0003-4000-8000-000000000002', 'Quality Products Under SPC', 'Ensure quality data products are tagged as under statistical process control',
'Quality data product is not SPC-controlled. Process characteristics must be monitored with SPC control charts so out-of-control conditions trigger a production hold.',
'MATCH (p:data_product) WHERE p.domain = ''Quality'' ASSERT HAS_TAG(''spc-controlled'')', 'Data Quality', 'high', true, NOW(), NOW()),

('01100003-0003-4000-8000-000000000003', 'Maintenance Data from IIoT Equipment', 'Ensure maintenance data products are tagged as coming from instrumented (IIoT) equipment',
'Maintenance data product is not IIoT-instrumented. Calibration and condition data must come from instrumented equipment with current calibration certificates.',
'MATCH (p:data_product) WHERE p.domain = ''Maintenance'' ASSERT HAS_TAG(''iiot-instrumented'')', 'Governance', 'critical', true, NOW(), NOW()),

('01100004-0003-4000-8000-000000000004', 'OSHA Recordable Tagging', 'Ensure safety data products are tagged as tracking OSHA recordable incidents',
'Safety data product is not marked OSHA-recordable. Per 29 CFR 1904, the OSHA 300 log must be updated within 7 calendar days of an incident.',
'MATCH (p:data_product) WHERE p.domain = ''Safety & EHS'' ASSERT HAS_TAG(''osha-recordable'')', 'Governance', 'high', true, NOW(), NOW())

ON CONFLICT (id) DO NOTHING;

-- Installs that loaded an earlier version of this preset keep their policy rows
-- (ON CONFLICT DO NOTHING above). Upgrade those rows in place, but only while
-- the rule is still the one shipped before, and only the texts that still have
-- their shipped value, so policies an admin edited are left alone.
UPDATE compliance_policies SET
  name = CASE WHEN name = 'ISO 9001 Traceability'
    THEN 'ISO 9001 Scope Tagging' ELSE name END,
  description = CASE WHEN description = 'Verify lot/serial traceability from raw material to finished goods per ISO 9001:2015'
    THEN 'Verify production and quality data products are tagged as under ISO 9001 traceability' ELSE description END,
  failure_message = CASE WHEN failure_message = 'Product lot lacks complete material traceability. ISO 9001 Section 8.5.2 requires lot-level traceability for all manufactured products.'
    THEN 'Production or quality data product is not under ISO 9001. Section 8.5.2 requires lot-level traceability for all manufactured products.' ELSE failure_message END,
  rule = 'MATCH (p:data_product) WHERE p.domain IN [''Production'', ''Quality''] ASSERT HAS_TAG(''iso-9001'')',
  updated_at = NOW()
WHERE id = '01100001-0003-4000-8000-000000000001'
  AND rule = 'MATCH (p:Product) ASSERT p.has_lot_traceability = true AND p.genealogy_complete = true';

UPDATE compliance_policies SET
  name = CASE WHEN name = 'SPC Out-of-Control Detection'
    THEN 'Quality Products Under SPC' ELSE name END,
  description = CASE WHEN description = 'Flag processes where SPC control charts indicate out-of-control conditions'
    THEN 'Ensure quality data products are tagged as under statistical process control' ELSE description END,
  failure_message = CASE WHEN failure_message = 'Process characteristic is out of statistical control. Western Electric rules violations detected. Production hold and engineering review required.'
    THEN 'Quality data product is not SPC-controlled. Process characteristics must be monitored with SPC control charts so out-of-control conditions trigger a production hold.' ELSE failure_message END,
  rule = 'MATCH (p:data_product) WHERE p.domain = ''Quality'' ASSERT HAS_TAG(''spc-controlled'')',
  updated_at = NOW()
WHERE id = '01100002-0003-4000-8000-000000000002'
  AND rule = 'MATCH (c:Characteristic) ASSERT c.spc_status = ''in_control''';

UPDATE compliance_policies SET
  name = CASE WHEN name = 'Equipment Calibration Currency'
    THEN 'Maintenance Data from IIoT Equipment' ELSE name END,
  description = CASE WHEN description = 'Ensure all measurement equipment has current calibration certification'
    THEN 'Ensure maintenance data products are tagged as coming from instrumented (IIoT) equipment' ELSE description END,
  failure_message = CASE WHEN failure_message = 'Measurement equipment calibration is overdue. All gages, CMMs, and test equipment must have valid calibration certificates per the calibration schedule.'
    THEN 'Maintenance data product is not IIoT-instrumented. Calibration and condition data must come from instrumented equipment with current calibration certificates.' ELSE failure_message END,
  rule = 'MATCH (p:data_product) WHERE p.domain = ''Maintenance'' ASSERT HAS_TAG(''iiot-instrumented'')',
  updated_at = NOW()
WHERE id = '01100003-0003-4000-8000-000000000003'
  AND rule = 'MATCH (e:Equipment) WHERE e.type = ''measurement'' ASSERT e.calibration_due_date > datetime()';

UPDATE compliance_policies SET
  name = CASE WHEN name = 'OSHA Recordable Reporting'
    THEN 'OSHA Recordable Tagging' ELSE name END,
  description = CASE WHEN description = 'Ensure OSHA recordable incidents are documented within 7 calendar days'
    THEN 'Ensure safety data products are tagged as tracking OSHA recordable incidents' ELSE description END,
  failure_message = CASE WHEN failure_message = 'OSHA recordable incident not documented within required timeframe. Per 29 CFR 1904, OSHA 300 log must be updated within 7 calendar days of incident.'
    THEN 'Safety data product is not marked OSHA-recordable. Per 29 CFR 1904, the OSHA 300 log must be updated within 7 calendar days of an incident.' ELSE failure_message END,
  rule = 'MATCH (p:data_product) WHERE p.domain = ''Safety & EHS'' ASSERT HAS_TAG(''osha-recordable'')',
  updated_at = NOW()
WHERE id = '01100004-0003-4000-8000-000000000004'
  AND rule = 'MATCH (i:Incident) WHERE i.is_osha_recordable = true ASSERT i.days_to_document <= 7';



-- ============================================================================
-- 7. NOTIFICATIONS (MFG-specific)
-- ============================================================================

INSERT INTO notifications (id, type, title, subtitle, description, created_at, read, can_delete, recipient) VALUES
('01000001-0003-4000-8000-000000000001', 'error', 'SPC Out of Control', 'Line 3 - Bore Diameter', 'Western Electric Rule 1 violation: Single point beyond 3-sigma on bore diameter for part P-4521. Production hold initiated pending engineering review.', NOW() - INTERVAL '2 hours', false, false, NULL),
('01000002-0003-4000-8000-000000000002', 'warning', 'Predictive Maintenance Alert', 'CNC Mill M-207', 'Spindle bearing health score dropped to 34/100. Predicted failure window: 7-14 days. Recommend scheduling PM during next planned downtime.', NOW() - INTERVAL '8 hours', false, true, NULL),
('01000003-0003-4000-8000-000000000003', 'success', 'OEE Target Achieved', 'Plant A - December', 'Plant A achieved 87.3% OEE for December, exceeding the 85% target. Top performing line: Assembly Line 1 at 91.2%.', NOW() - INTERVAL '1 day', true, true, NULL),
('01000004-0003-4000-8000-000000000004', 'info', 'Calibration Due', '12 Instruments', '12 measurement instruments are due for calibration in the next 14 days. View calibration schedule for details.', NOW() - INTERVAL '2 days', false, true, NULL)

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 8. METADATA (Notes, Links)
-- ============================================================================

-- Rich Text Notes (type=016)
INSERT INTO rich_text_metadata (id, entity_id, entity_type, title, short_description, content_markdown, is_shared, level, inheritable, created_by, created_at, updated_at) VALUES
('01600001-0003-4000-8000-000000000001', '00700001-0003-4000-8000-000000000001', 'data_product', 'Overview', 'Real-time OEE and production KPIs across all lines.', E'# Production KPI Dashboard v1\n\nReal-time OEE, throughput, cycle time, and downtime KPIs across all production lines\nand shifts. Powers shop floor TV dashboards and management reviews.\n\n## OEE Calculation\n- Availability: Actual run time vs. planned production time\n- Performance: Actual cycle time vs. ideal cycle time\n- Quality: Good parts vs. total parts produced\n- World-class target: 85% OEE\n\n## Drill-Down Hierarchy\nPlant > Line > Station > Operator with shift-level filtering.\nDowntime Pareto analysis by category (mechanical, electrical, changeover, material).', false, 50, true, 'system@demo', NOW(), NOW()),
('01600002-0003-4000-8000-000000000002', '00700002-0003-4000-8000-000000000002', 'data_product', 'Overview', 'Real-time SPC charts and quality analytics.', E'# Quality Analytics Platform v1\n\nReal-time SPC control charts, Cpk/Ppk trends, defect Pareto analysis, and automated\nCAPA routing for manufacturing quality management.\n\n## SPC Capabilities\n- X-bar/R, X-bar/S, and individual/moving range charts\n- Western Electric and Nelson rules for out-of-control detection\n- Automated Cpk/Ppk calculation with trend alerts\n- Multi-variate control using Hotelling T-squared\n\n## Integration\n- QMS: Automated NCR creation on SPC rule violations\n- CMM: Direct measurement import from Zeiss/Hexagon\n- Vision: Defect image capture and classification\n- ERP: Quality hold and disposition workflow', false, 50, true, 'system@demo', NOW(), NOW()),
('01600003-0003-4000-8000-000000000003', '00700003-0003-4000-8000-000000000003', 'data_product', 'Overview', 'ML-based equipment failure prediction.', E'# Predictive Maintenance v1\n\nPredicts equipment failures 7-30 days ahead using vibration analysis, thermal trending,\nand ML models trained on historical CMMS data.\n\n## Model Performance\n- Bearing failures: ~87% accuracy, 14-day lead time\n- Motor winding: ~82% accuracy, 21-day lead time\n- Hydraulic leaks: ~79% accuracy, 7-day lead time\n- Electrical faults: ~72% accuracy, 10-day lead time\n\n## Sensor Infrastructure\n- Vibration: 10Hz sampling on spindles, bearings, gearboxes\n- Temperature: 1Hz on motors, hydraulic systems\n- Current: 1Hz on main drives\n- Minimum 30 days baseline data required per asset', false, 50, true, 'system@demo', NOW(), NOW()),
('01600004-0003-4000-8000-000000000004', '00700004-0003-4000-8000-000000000004', 'data_product', 'Overview', 'End-to-end material and WIP tracking.', E'# Supply Chain Visibility v1\n\nEnd-to-end supply chain visibility from raw material receipt through finished goods\nshipment with real-time work-in-process tracking.\n\n## Tracking Coverage\n- Inbound: Supplier shipments, receiving, and incoming quality\n- WIP: Work order progress, station-level tracking\n- Outbound: Finished goods, shipping, and delivery confirmation\n- Inventory: Bin-level accuracy, cycle count discrepancy alerts\n\n## Alert System\n- Material shortage predictions (72-hour horizon)\n- Supplier on-time delivery SLA violations\n- WIP bottleneck detection and aging alerts\n- Safety stock threshold breaches', false, 50, true, 'system@demo', NOW(), NOW()),
('01600005-0003-4000-8000-000000000005', '00700005-0003-4000-8000-000000000005', 'data_product', 'Overview', 'Safety leading and lagging indicator analytics.', E'# EHS Safety Analytics v1\n\nSafety leading and lagging indicator analytics including near-miss trends, TRIR, DART\nrate, and hazard heat maps for all manufacturing facilities.\n\n## Metrics Tracked\n- Lagging: TRIR, DART, severity rate, lost workday rate\n- Leading: Near-miss reports, safety observations, training compliance\n- Environmental: Emissions, waste generation, water usage\n- Compliance: OSHA 300 log, inspection findings\n\n## Reporting\n- Monthly safety committee review package\n- OSHA 300/300A automated log generation\n- Contractor safety qualification tracking\n- Incident investigation 5-Why and fishbone templates', false, 50, true, 'system@demo', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;

-- Link Metadata (type=017)
INSERT INTO link_metadata (id, entity_id, entity_type, title, short_description, url, is_shared, level, inheritable, created_by, created_at, updated_at) VALUES
('01700001-0003-4000-8000-000000000001', '00700001-0003-4000-8000-000000000001', 'data_product', 'Shop Floor Dashboard', 'Live OEE and production metrics.', 'https://bi.factory.com/dashboards/oee-v1', false, 50, true, 'system@demo', NOW(), NOW()),
('01700002-0003-4000-8000-000000000002', '00700001-0003-4000-8000-000000000001', 'data_product', 'Runbook', 'MES data pipeline operations.', 'https://runbooks.factory.com/production/kpi-dashboard-v1', false, 50, true, 'system@demo', NOW(), NOW()),
('01700003-0003-4000-8000-000000000003', '00700002-0003-4000-8000-000000000002', 'data_product', 'SPC Rules Reference', 'Western Electric and Nelson rules guide.', 'https://wiki.factory.com/quality/spc-rules-reference', false, 50, true, 'system@demo', NOW(), NOW()),
('01700004-0003-4000-8000-000000000004', '00700002-0003-4000-8000-000000000002', 'data_product', 'Quality Dashboard', 'Cpk trends and defect Pareto.', 'https://bi.factory.com/dashboards/quality-analytics-v1', false, 50, true, 'system@demo', NOW(), NOW()),
('01700005-0003-4000-8000-000000000005', '00700003-0003-4000-8000-000000000003', 'data_product', 'Model Performance Dashboard', 'Prediction accuracy and lead times.', 'https://bi.factory.com/dashboards/pred-maint-accuracy', false, 50, true, 'system@demo', NOW(), NOW()),
('01700006-0003-4000-8000-000000000006', '00700003-0003-4000-8000-000000000003', 'data_product', 'Sensor Deployment Guide', 'Sensor types, placement, and calibration.', 'https://wiki.factory.com/maintenance/sensor-deployment-guide', false, 50, true, 'system@demo', NOW(), NOW()),
('01700007-0003-4000-8000-000000000007', '00700004-0003-4000-8000-000000000004', 'data_product', 'Runbook', 'Supply chain data pipeline operations.', 'https://runbooks.factory.com/supply-chain/visibility-v1', false, 50, true, 'system@demo', NOW(), NOW()),
('01700008-0003-4000-8000-000000000008', '00700004-0003-4000-8000-000000000004', 'data_product', 'Inventory Dashboard', 'Stock levels and shortage alerts.', 'https://bi.factory.com/dashboards/inventory-visibility', false, 50, true, 'system@demo', NOW(), NOW()),
('01700009-0003-4000-8000-000000000009', '00700005-0003-4000-8000-000000000005', 'data_product', 'Safety Dashboard', 'TRIR, near-miss trends, and heat maps.', 'https://bi.factory.com/dashboards/safety-analytics-v1', false, 50, true, 'system@demo', NOW(), NOW()),
('0170000a-0003-4000-8000-000000000010', '00700005-0003-4000-8000-000000000005', 'data_product', 'OSHA Compliance Wiki', 'Recordkeeping and reporting requirements.', 'https://wiki.factory.com/ehs/osha-compliance-guide', false, 50, true, 'system@demo', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 9. BUSINESS ROLES (MFG-specific, type=0f0)
-- ============================================================================

INSERT INTO business_roles (id, name, description, category, is_system, is_approver, status, created_by, created_at, updated_at) VALUES
('0f000001-0003-4000-8000-000000000001', 'Plant Manager',           'Site leader accountable for production volume, quality, and safety.',                          'business',    false, true,  'active', 'system@demo', NOW(), NOW()),
('0f000002-0003-4000-8000-000000000002', 'Quality Manager',         'Owns SPC, NCR/CAPA processes, and ISO 9001 compliance.',                                       'governance',  false, true,  'active', 'system@demo', NOW(), NOW()),
('0f000003-0003-4000-8000-000000000003', 'Maintenance Engineer',    'Owns asset health, predictive maintenance models, and CMMS data quality.',                     'technical',   false, true,  'active', 'system@demo', NOW(), NOW()),
('0f000004-0003-4000-8000-000000000004', 'EHS Officer',             'Environmental, Health and Safety leadership — incident reporting, OSHA compliance.',           'governance',  false, true,  'active', 'system@demo', NOW(), NOW()),
('0f000005-0003-4000-8000-000000000005', 'Supply Chain Coordinator','Ensures material availability, supplier OTD performance, and WIP flow.',                       'operational', false, false, 'active', 'system@demo', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 10. DELIVERY METHODS (MFG-specific, type=0f4)
-- ============================================================================

INSERT INTO delivery_methods (id, name, description, category, is_system, status, created_by, created_at, updated_at) VALUES
('0f400001-0003-4000-8000-000000000001', 'OPC UA Telemetry',  'Streams equipment telemetry from PLCs/SCADA via OPC UA.',                                 'streaming', false, 'active', 'system@demo', NOW(), NOW()),
('0f400002-0003-4000-8000-000000000002', 'MES Integration',   'Pulls work orders, routings, and run data from the Manufacturing Execution System.',     'access',    false, 'active', 'system@demo', NOW(), NOW()),
('0f400003-0003-4000-8000-000000000003', 'CMMS Feed',         'Synchronises asset events from the Computerised Maintenance Management System.',          'access',    false, 'active', 'system@demo', NOW(), NOW()),
('0f400004-0003-4000-8000-000000000004', 'Shop Floor Display','Renders KPIs to plant-floor TVs and Andon boards.',                                       'endpoint',  false, 'active', 'system@demo', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 11. VERTICAL ASSET TYPES (MFG-specific, is_system=false)
-- ============================================================================

INSERT INTO asset_types (id, name, description, category, icon, required_fields, optional_fields, is_system, status, created_by, created_at, updated_at) VALUES
('0f200101-0003-4000-8000-000000000001', 'Production Line',     'Physical production line composed of stations and equipment.',          'data', 'factory',     NULL, NULL, false, 'active', 'system@demo', NOW(), NOW()),
('0f200102-0003-4000-8000-000000000002', 'Equipment Asset',     'Physical machine, motor, robot, or test cell with sensor telemetry.',   'data', 'cog',         NULL, NULL, false, 'active', 'system@demo', NOW(), NOW()),
('0f200103-0003-4000-8000-000000000003', 'Quality Inspection',  'Discrete quality inspection record (CMM, vision, manual).',             'data', 'check-circle',NULL, NULL, false, 'active', 'system@demo', NOW(), NOW())
ON CONFLICT (name) DO NOTHING;


-- ============================================================================
-- 12. TAG NAMESPACES + TAGS (MFG governance vocabulary)
-- ============================================================================

INSERT INTO tag_namespaces (id, name, description, created_by, created_at, updated_at) VALUES
('02601001-0003-4000-8000-000000000001', 'mfg-quality',  'Quality system terms (SPC, NCR, CAPA, ISO).',         'system@demo', NOW(), NOW()),
('02601002-0003-4000-8000-000000000002', 'mfg-asset',    'Asset health and maintenance lifecycle.',             'system@demo', NOW(), NOW()),
('02601003-0003-4000-8000-000000000003', 'mfg-ehs',      'Environment, Health and Safety classification.',      'system@demo', NOW(), NOW())
ON CONFLICT (name) DO NOTHING;

INSERT INTO tags (id, name, description, possible_values, status, version, namespace_id, parent_id, created_by, created_at, updated_at) VALUES
-- Quality
('02700101-0003-4000-8000-000000000001', 'iso-9001',       'Subject to ISO 9001 QMS scope.',                              NULL, 'active', 'v1.0', '02601001-0003-4000-8000-000000000001', NULL, 'system@demo', NOW(), NOW()),
('02700102-0003-4000-8000-000000000002', 'spc-controlled', 'Operates under Statistical Process Control.',                NULL, 'active', 'v1.0', '02601001-0003-4000-8000-000000000001', NULL, 'system@demo', NOW(), NOW()),
('02700103-0003-4000-8000-000000000003', 'capa-source',    'Generates CAPA / NCR records.',                               NULL, 'active', 'v1.0', '02601001-0003-4000-8000-000000000001', NULL, 'system@demo', NOW(), NOW()),
-- Asset
('02700104-0003-4000-8000-000000000004', 'critical-asset', 'Critical asset for production continuity.',                   NULL, 'active', 'v1.0', '02601002-0003-4000-8000-000000000002', NULL, 'system@demo', NOW(), NOW()),
('02700105-0003-4000-8000-000000000005', 'pm-eligible',    'Eligible for predictive maintenance modelling.',              NULL, 'active', 'v1.0', '02601002-0003-4000-8000-000000000002', NULL, 'system@demo', NOW(), NOW()),
('02700106-0003-4000-8000-000000000006', 'iiot-instrumented','Has IIoT sensor instrumentation.',                          NULL, 'active', 'v1.0', '02601002-0003-4000-8000-000000000002', NULL, 'system@demo', NOW(), NOW()),
-- EHS
('02700107-0003-4000-8000-000000000007', 'osha-recordable','Records relevant to OSHA 300 reporting.',                     NULL, 'active', 'v1.0', '02601003-0003-4000-8000-000000000003', NULL, 'system@demo', NOW(), NOW()),
('02700108-0003-4000-8000-000000000008', 'iso-14001',      'Subject to ISO 14001 environmental scope.',                   NULL, 'active', 'v1.0', '02601003-0003-4000-8000-000000000003', NULL, 'system@demo', NOW(), NOW())
ON CONFLICT DO NOTHING;

INSERT INTO tag_namespace_permissions (id, namespace_id, group_id, access_level, created_by, created_at, updated_at) VALUES
('02800101-0003-4000-8000-000000000001', '02601001-0003-4000-8000-000000000001', 'quality-team',  'admin',     'system@demo', NOW(), NOW()),
('02800102-0003-4000-8000-000000000002', '02601002-0003-4000-8000-000000000002', 'maintenance',   'admin',     'system@demo', NOW(), NOW()),
('02800103-0003-4000-8000-000000000003', '02601003-0003-4000-8000-000000000003', 'ehs-team',      'admin',     'system@demo', NOW(), NOW()),
('02800104-0003-4000-8000-000000000004', '02601001-0003-4000-8000-000000000001', 'plant-ops',     'read_only', 'system@demo', NOW(), NOW())
ON CONFLICT (namespace_id, group_id) DO NOTHING;


-- ============================================================================
-- 13. RDF TRIPLES — MFG concept graph (type=020)
-- ============================================================================

INSERT INTO rdf_triples (id, subject_uri, predicate_uri, object_value, object_is_uri, context_name, source_type, source_identifier, created_by, created_at) VALUES
('02000101-0003-4000-8000-000000000001', 'http://demo.ontos.app/mfg#WorkOrder',     'http://www.w3.org/1999/02/22-rdf-syntax-ns#type',  'http://www.w3.org/2004/02/skos/core#Concept', true,  'urn:demo', 'demo', 'demo_data_mfg.sql', 'system@demo', NOW()),
('02000102-0003-4000-8000-000000000002', 'http://demo.ontos.app/mfg#WorkOrder',     'http://www.w3.org/2000/01/rdf-schema#label',       'Work Order',                                    false, 'urn:demo', 'demo', 'demo_data_mfg.sql', 'system@demo', NOW()),
('02000103-0003-4000-8000-000000000003', 'http://demo.ontos.app/mfg#Equipment',     'http://www.w3.org/1999/02/22-rdf-syntax-ns#type',  'http://www.w3.org/2004/02/skos/core#Concept', true,  'urn:demo', 'demo', 'demo_data_mfg.sql', 'system@demo', NOW()),
('02000104-0003-4000-8000-000000000004', 'http://demo.ontos.app/mfg#Equipment',     'http://www.w3.org/2000/01/rdf-schema#label',       'Equipment',                                     false, 'urn:demo', 'demo', 'demo_data_mfg.sql', 'system@demo', NOW()),
('02000105-0003-4000-8000-000000000005', 'http://demo.ontos.app/mfg#OEE',           'http://www.w3.org/1999/02/22-rdf-syntax-ns#type',  'http://www.w3.org/2004/02/skos/core#Concept', true,  'urn:demo', 'demo', 'demo_data_mfg.sql', 'system@demo', NOW()),
('02000106-0003-4000-8000-000000000006', 'http://demo.ontos.app/mfg#OEE',           'http://www.w3.org/2000/01/rdf-schema#label',       'Overall Equipment Effectiveness',                false, 'urn:demo', 'demo', 'demo_data_mfg.sql', 'system@demo', NOW()),
('02000107-0003-4000-8000-000000000007', 'http://demo.ontos.app/mfg#Defect',        'http://www.w3.org/1999/02/22-rdf-syntax-ns#type',  'http://www.w3.org/2004/02/skos/core#Concept', true,  'urn:demo', 'demo', 'demo_data_mfg.sql', 'system@demo', NOW()),
('02000108-0003-4000-8000-000000000008', 'http://demo.ontos.app/mfg#Defect',        'http://www.w3.org/2000/01/rdf-schema#label',       'Defect',                                        false, 'urn:demo', 'demo', 'demo_data_mfg.sql', 'system@demo', NOW()),
('02000109-0003-4000-8000-000000000009', 'http://demo.ontos.app/mfg#NCR',           'http://www.w3.org/1999/02/22-rdf-syntax-ns#type',  'http://www.w3.org/2004/02/skos/core#Concept', true,  'urn:demo', 'demo', 'demo_data_mfg.sql', 'system@demo', NOW()),
('0200010a-0003-4000-8000-000000000010', 'http://demo.ontos.app/mfg#NCR',           'http://www.w3.org/2000/01/rdf-schema#label',       'Non-Conformance Report',                        false, 'urn:demo', 'demo', 'demo_data_mfg.sql', 'system@demo', NOW()),
('0200010b-0003-4000-8000-000000000011', 'http://demo.ontos.app/mfg#SafetyIncident','http://www.w3.org/1999/02/22-rdf-syntax-ns#type',  'http://www.w3.org/2004/02/skos/core#Concept', true,  'urn:demo', 'demo', 'demo_data_mfg.sql', 'system@demo', NOW()),
('0200010c-0003-4000-8000-000000000012', 'http://demo.ontos.app/mfg#SafetyIncident','http://www.w3.org/2000/01/rdf-schema#label',       'Safety Incident',                               false, 'urn:demo', 'demo', 'demo_data_mfg.sql', 'system@demo', NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 14. ENTITY SEMANTIC LINKS (type=015)
-- ============================================================================

INSERT INTO entity_semantic_links (id, entity_id, entity_type, iri, label, created_by, created_at) VALUES
('01500101-0003-4000-8000-000000000001', '00700001-0003-4000-8000-000000000001', 'data_product', 'http://demo.ontos.app/mfg#OEE',            'OEE',                       'system@demo', NOW()),
('01500102-0003-4000-8000-000000000002', '00700001-0003-4000-8000-000000000001', 'data_product', 'http://demo.ontos.app/mfg#WorkOrder',      'Work Order',                'system@demo', NOW()),
('01500103-0003-4000-8000-000000000003', '00700002-0003-4000-8000-000000000002', 'data_product', 'http://demo.ontos.app/mfg#Defect',         'Defect',                    'system@demo', NOW()),
('01500104-0003-4000-8000-000000000004', '00700002-0003-4000-8000-000000000002', 'data_product', 'http://demo.ontos.app/mfg#NCR',            'Non-Conformance Report',    'system@demo', NOW()),
('01500105-0003-4000-8000-000000000005', '00700003-0003-4000-8000-000000000003', 'data_product', 'http://demo.ontos.app/mfg#Equipment',      'Equipment',                 'system@demo', NOW()),
('01500106-0003-4000-8000-000000000006', '00700005-0003-4000-8000-000000000005', 'data_product', 'http://demo.ontos.app/mfg#SafetyIncident', 'Safety Incident',           'system@demo', NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 15. ASSETS — MFG catalog objects (type=0f3)
-- ============================================================================

INSERT INTO assets (id, name, description, asset_type_id, platform, location, properties, status, created_by, created_at, updated_at) VALUES
('0f300101-0003-4000-8000-000000000001',
 'plant.detroit.line.assembly_3',
 'Assembly line 3 at Detroit plant — engine sub-assembly.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Production Line' LIMIT 1), '0f200101-0003-4000-8000-000000000001'), 'MES', 'plant://detroit/line/assembly_3',
 '{"plant": "detroit", "line_id": "assembly_3", "shift_pattern": "3x8", "design_capacity_per_hr": 320}',
 'active', 'system@demo', NOW(), NOW()),
('0f300102-0003-4000-8000-000000000002',
 'eq.detroit.cnc_42',
 'CNC mill #42 — high-precision crankshaft machining.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Equipment Asset' LIMIT 1), '0f200102-0003-4000-8000-000000000002'), 'CMMS', 'cmms://eq/cnc_42',
 '{"equipment_id": "CNC_42", "manufacturer": "DMG Mori", "install_year": 2019, "vibration_sensor": true}',
 'active', 'system@demo', NOW(), NOW()),
('0f300103-0003-4000-8000-000000000003',
 'qi.detroit.cmm.batch-2026-04-30',
 'CMM inspection batch April 30 2026 — crankshaft dimensional checks.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Quality Inspection' LIMIT 1), '0f200103-0003-4000-8000-000000000003'), 'CMM', 'cmm://detroit/batch/2026-04-30',
 '{"batch_id": "2026-04-30-A", "parts_inspected": 320, "defects_found": 2, "Cpk": 1.62}',
 'active', 'system@demo', NOW(), NOW()),
('0f300104-0003-4000-8000-000000000004',
 'kafka.factory.telemetry.equipment',
 'Real-time OPC UA equipment telemetry stream (vibration, temperature, current).',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Stream' LIMIT 1), '0f200001-0000-4000-8000-000000000001'), 'Kafka', 'kafka://broker.factory:9092/telemetry.equipment',
 '{"topic": "telemetry.equipment", "throughput_msgs_per_sec": 18000}',
 'active', 'system@demo', NOW(), NOW()),
('0f300105-0003-4000-8000-000000000005',
 'lakehouse.mfg.wip.work_orders',
 'Work-in-process work orders with current station and status.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Table' LIMIT 1), '0f200001-0000-4000-8000-000000000001'), 'Databricks', 'lakehouse.mfg.wip.work_orders',
 '{"catalog": "lakehouse", "schema": "mfg_wip", "table_name": "work_orders", "row_count": 86000, "format": "delta"}',
 'active', 'system@demo', NOW(), NOW()),
('0f300106-0003-4000-8000-000000000006',
 'lakehouse.mfg.quality.defect_log',
 'Defect log with classification, root cause, and CAPA linkage.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Table' LIMIT 1), '0f200001-0000-4000-8000-000000000001'), 'Databricks', 'lakehouse.mfg.quality.defect_log',
 '{"catalog": "lakehouse", "schema": "mfg_quality", "table_name": "defect_log", "row_count": 9400, "format": "delta"}',
 'active', 'system@demo', NOW(), NOW()),
('0f300107-0003-4000-8000-000000000007',
 'Plant OEE Dashboard',
 'Live OEE by plant, line, and shift with downtime Pareto.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Dashboard' LIMIT 1), '0f200002-0000-4000-8000-000000000002'), 'Databricks', 'https://bi.factory.com/dashboards/oee-v1',
 '{"refresh_schedule": "1 minute", "audience": "plant-ops"}',
 'active', 'system@demo', NOW(), NOW()),
('0f300108-0003-4000-8000-000000000008',
 'lakehouse.mfg.ehs.incidents',
 'EHS incident reports including near-miss observations.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Table' LIMIT 1), '0f200001-0000-4000-8000-000000000001'), 'Databricks', 'lakehouse.mfg.ehs.incidents',
 '{"catalog": "lakehouse", "schema": "mfg_ehs", "table_name": "incidents", "row_count": 1280, "format": "delta"}',
 'active', 'system@demo', NOW(), NOW()),
('0f520104-0003-4000-8000-000000000004', 'asset_id',     'Equipment asset tag',                              (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Kafka',      'kafka.factory.telemetry.equipment.asset_id', '{"data_type": "STRING",   "nullable": false}',           'active', 'system@demo', NOW(), NOW()),
('0f520105-0003-4000-8000-000000000005', 'sensor_type',  'vibration | temperature | pressure | current',     (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Kafka',      'kafka.factory.telemetry.equipment.sensor_type', '{"data_type": "STRING",   "nullable": false}',           'active', 'system@demo', NOW(), NOW()),
('0f520106-0003-4000-8000-000000000006', 'reading_value','Sensor value (SI units)',                          (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Kafka',      'kafka.factory.telemetry.equipment.reading_value', '{"data_type": "DECIMAL(18,6)", "nullable": false}',           'active', 'system@demo', NOW(), NOW()),
('0f520107-0003-4000-8000-000000000007', 'reading_ts',   'Reading timestamp (UTC)',                          (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Kafka',      'kafka.factory.telemetry.equipment.reading_ts', '{"data_type": "TIMESTAMP","nullable": false}',           'active', 'system@demo', NOW(), NOW()),
('0f520108-0003-4000-8000-000000000008', 'health_score', 'ML-derived equipment health score (0-100)',        (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Kafka',      'kafka.factory.telemetry.equipment.health_score', '{"data_type": "DECIMAL(6,2)","nullable": true }',     'active', 'system@demo', NOW(), NOW()),
('0f520111-0003-4000-8000-000000000011', 'work_order_id',     'MES work order number',                       (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.mfg.wip.work_orders.work_order_id', '{"data_type": "STRING",   "nullable": false, "is_primary_key": true}',          'active', 'system@demo', NOW(), NOW()),
('0f520112-0003-4000-8000-000000000012', 'part_number',       'Manufactured part number',                    (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.mfg.wip.work_orders.part_number', '{"data_type": "STRING",   "nullable": false}',                 'active', 'system@demo', NOW(), NOW()),
('0f520113-0003-4000-8000-000000000013', 'quantity_planned',  'Planned quantity',                            (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.mfg.wip.work_orders.quantity_planned', '{"data_type": "INT",      "nullable": false}',                 'active', 'system@demo', NOW(), NOW()),
('0f520114-0003-4000-8000-000000000014', 'quantity_produced', 'Good quantity produced',                       (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.mfg.wip.work_orders.quantity_produced', '{"data_type": "INT",      "nullable": false}',          'active', 'system@demo', NOW(), NOW()),
('0f520115-0003-4000-8000-000000000015', 'scrap_count',       'Scrap count',                                  (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.mfg.wip.work_orders.scrap_count', '{"data_type": "INT",      "nullable": false}',          'active', 'system@demo', NOW(), NOW()),
('0f520116-0003-4000-8000-000000000016', 'start_time',        'Work order start timestamp (partition)',        (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.mfg.wip.work_orders.start_time', '{"data_type": "TIMESTAMP","nullable": false, "partition_key": true}',    'active', 'system@demo', NOW(), NOW()),
('0f520121-0003-4000-8000-000000000021', 'defect_id',     'Unique defect identifier',                        (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.mfg.quality.defect_log.defect_id', '{"data_type": "STRING",   "nullable": false, "is_primary_key": true}',       'active', 'system@demo', NOW(), NOW()),
('0f520122-0003-4000-8000-000000000022', 'inspection_id', 'FK to inspections.inspection_id',                 (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.mfg.quality.defect_log.inspection_id', '{"data_type": "STRING",   "nullable": false}',        'active', 'system@demo', NOW(), NOW()),
('0f520123-0003-4000-8000-000000000023', 'defect_code',   'Standardized defect classification',              (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.mfg.quality.defect_log.defect_code', '{"data_type": "STRING",   "nullable": false}',              'active', 'system@demo', NOW(), NOW()),
('0f520124-0003-4000-8000-000000000024', 'severity',      'minor | major | critical',                         (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.mfg.quality.defect_log.severity', '{"data_type": "STRING",   "nullable": false}',              'active', 'system@demo', NOW(), NOW()),
('0f520125-0003-4000-8000-000000000025', 'capa_ref',      'CAPA reference number (NULL if none)',            (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.mfg.quality.defect_log.capa_ref', '{"data_type": "STRING",   "nullable": true }',              'active', 'system@demo', NOW(), NOW()),
('0f520131-0003-4000-8000-000000000031', 'incident_id',     'Unique incident identifier',                    (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.mfg.ehs.incidents.incident_id', '{"data_type": "STRING",   "nullable": false, "is_primary_key": true}',           'active', 'system@demo', NOW(), NOW()),
('0f520132-0003-4000-8000-000000000032', 'incident_type',   'injury | near_miss | environmental | property_damage', (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.mfg.ehs.incidents.incident_type', '{"data_type": "STRING",   "nullable": false}','active', 'system@demo', NOW(), NOW()),
('0f520133-0003-4000-8000-000000000033', 'severity',        'Severity per ANSI Z16.1',                        (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.mfg.ehs.incidents.severity', '{"data_type": "STRING",   "nullable": false}',                  'active', 'system@demo', NOW(), NOW()),
('0f520134-0003-4000-8000-000000000034', 'reported_at',     'Incident reported timestamp (partition)',        (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.mfg.ehs.incidents.reported_at', '{"data_type": "TIMESTAMP","nullable": false, "partition_key": true}',     'active', 'system@demo', NOW(), NOW()),
('0f520135-0003-4000-8000-000000000035', 'osha_recordable', 'Whether incident is OSHA-recordable',           (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.mfg.ehs.incidents.osha_recordable', '{"data_type": "BOOLEAN",  "nullable": false}','active', 'system@demo', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 15b. hasColumn RELATIONSHIPS (MFG)
-- ============================================================================
INSERT INTO entity_relationships (id, source_type, source_id, target_type, target_id, relationship_type, properties, created_by, created_at) VALUES
-- 0f300104 stream → 5 columns
('0f620104-0003-4000-8000-000000000004', 'Stream', '0f300104-0003-4000-8000-000000000004', 'Column', '0f520104-0003-4000-8000-000000000004', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620105-0003-4000-8000-000000000005', 'Stream', '0f300104-0003-4000-8000-000000000004', 'Column', '0f520105-0003-4000-8000-000000000005', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620106-0003-4000-8000-000000000006', 'Stream', '0f300104-0003-4000-8000-000000000004', 'Column', '0f520106-0003-4000-8000-000000000006', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620107-0003-4000-8000-000000000007', 'Stream', '0f300104-0003-4000-8000-000000000004', 'Column', '0f520107-0003-4000-8000-000000000007', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620108-0003-4000-8000-000000000008', 'Stream', '0f300104-0003-4000-8000-000000000004', 'Column', '0f520108-0003-4000-8000-000000000008', 'hasColumn', NULL, 'system@demo', NOW()),
-- 0f300105 work_orders → 6 columns
('0f620111-0003-4000-8000-000000000011', 'Table',  '0f300105-0003-4000-8000-000000000005', 'Column', '0f520111-0003-4000-8000-000000000011', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620112-0003-4000-8000-000000000012', 'Table',  '0f300105-0003-4000-8000-000000000005', 'Column', '0f520112-0003-4000-8000-000000000012', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620113-0003-4000-8000-000000000013', 'Table',  '0f300105-0003-4000-8000-000000000005', 'Column', '0f520113-0003-4000-8000-000000000013', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620114-0003-4000-8000-000000000014', 'Table',  '0f300105-0003-4000-8000-000000000005', 'Column', '0f520114-0003-4000-8000-000000000014', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620115-0003-4000-8000-000000000015', 'Table',  '0f300105-0003-4000-8000-000000000005', 'Column', '0f520115-0003-4000-8000-000000000015', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620116-0003-4000-8000-000000000016', 'Table',  '0f300105-0003-4000-8000-000000000005', 'Column', '0f520116-0003-4000-8000-000000000016', 'hasColumn', NULL, 'system@demo', NOW()),
-- 0f300106 defect_log → 5 columns
('0f620121-0003-4000-8000-000000000021', 'Table',  '0f300106-0003-4000-8000-000000000006', 'Column', '0f520121-0003-4000-8000-000000000021', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620122-0003-4000-8000-000000000022', 'Table',  '0f300106-0003-4000-8000-000000000006', 'Column', '0f520122-0003-4000-8000-000000000022', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620123-0003-4000-8000-000000000023', 'Table',  '0f300106-0003-4000-8000-000000000006', 'Column', '0f520123-0003-4000-8000-000000000023', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620124-0003-4000-8000-000000000024', 'Table',  '0f300106-0003-4000-8000-000000000006', 'Column', '0f520124-0003-4000-8000-000000000024', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620125-0003-4000-8000-000000000025', 'Table',  '0f300106-0003-4000-8000-000000000006', 'Column', '0f520125-0003-4000-8000-000000000025', 'hasColumn', NULL, 'system@demo', NOW()),
-- 0f300108 ehs.incidents → 5 columns
('0f620131-0003-4000-8000-000000000031', 'Table',  '0f300108-0003-4000-8000-000000000008', 'Column', '0f520131-0003-4000-8000-000000000031', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620132-0003-4000-8000-000000000032', 'Table',  '0f300108-0003-4000-8000-000000000008', 'Column', '0f520132-0003-4000-8000-000000000032', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620133-0003-4000-8000-000000000033', 'Table',  '0f300108-0003-4000-8000-000000000008', 'Column', '0f520133-0003-4000-8000-000000000033', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620134-0003-4000-8000-000000000034', 'Table',  '0f300108-0003-4000-8000-000000000008', 'Column', '0f520134-0003-4000-8000-000000000034', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620135-0003-4000-8000-000000000035', 'Table',  '0f300108-0003-4000-8000-000000000008', 'Column', '0f520135-0003-4000-8000-000000000035', 'hasColumn', NULL, 'system@demo', NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 16. ENTITY RELATIONSHIPS — MFG lineage (type=0fa)
-- ============================================================================

INSERT INTO entity_relationships (id, source_type, source_id, target_type, target_id, relationship_type, created_by, created_at) VALUES
('0fa00101-0003-4000-8000-000000000001', 'data_product', '00700001-0003-4000-8000-000000000001', 'asset', '0f300101-0003-4000-8000-000000000001', 'derives_from', 'system@demo', NOW()),
('0fa00102-0003-4000-8000-000000000002', 'data_product', '00700001-0003-4000-8000-000000000001', 'asset', '0f300105-0003-4000-8000-000000000005', 'derives_from', 'system@demo', NOW()),
('0fa00103-0003-4000-8000-000000000003', 'data_product', '00700002-0003-4000-8000-000000000002', 'asset', '0f300103-0003-4000-8000-000000000003', 'derives_from', 'system@demo', NOW()),
('0fa00104-0003-4000-8000-000000000004', 'data_product', '00700002-0003-4000-8000-000000000002', 'asset', '0f300106-0003-4000-8000-000000000006', 'derives_from', 'system@demo', NOW()),
('0fa00105-0003-4000-8000-000000000005', 'data_product', '00700003-0003-4000-8000-000000000003', 'asset', '0f300102-0003-4000-8000-000000000002', 'consumes',     'system@demo', NOW()),
('0fa00106-0003-4000-8000-000000000006', 'data_product', '00700003-0003-4000-8000-000000000003', 'asset', '0f300104-0003-4000-8000-000000000004', 'derives_from', 'system@demo', NOW()),
('0fa00107-0003-4000-8000-000000000007', 'data_product', '00700005-0003-4000-8000-000000000005', 'asset', '0f300108-0003-4000-8000-000000000008', 'derives_from', 'system@demo', NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 17. ENTITY TAG ASSOCIATIONS (MFG, type=029)
-- ============================================================================

INSERT INTO entity_tag_associations (id, tag_id, entity_id, entity_type, assigned_value, assigned_by, assigned_at) VALUES
('02900101-0003-4000-8000-000000000001', '02700101-0003-4000-8000-000000000001', '00700001-0003-4000-8000-000000000001', 'data_product', NULL, 'system@demo', NOW()),
('02900102-0003-4000-8000-000000000002', '02700102-0003-4000-8000-000000000002', '00700002-0003-4000-8000-000000000002', 'data_product', NULL, 'system@demo', NOW()),
('02900103-0003-4000-8000-000000000003', '02700103-0003-4000-8000-000000000003', '00700002-0003-4000-8000-000000000002', 'data_product', NULL, 'system@demo', NOW()),
('02900104-0003-4000-8000-000000000004', '02700105-0003-4000-8000-000000000005', '00700003-0003-4000-8000-000000000003', 'data_product', NULL, 'system@demo', NOW()),
('02900105-0003-4000-8000-000000000005', '02700106-0003-4000-8000-000000000006', '00700003-0003-4000-8000-000000000003', 'data_product', NULL, 'system@demo', NOW()),
('02900106-0003-4000-8000-000000000006', '02700107-0003-4000-8000-000000000007', '00700005-0003-4000-8000-000000000005', 'data_product', NULL, 'system@demo', NOW()),
('02900107-0003-4000-8000-000000000007', '02700108-0003-4000-8000-000000000008', '00700005-0003-4000-8000-000000000005', 'data_product', NULL, 'system@demo', NOW())
ON CONFLICT (tag_id, entity_id, entity_type) DO NOTHING;


-- ============================================================================
-- 18. PROCESS WORKFLOWS + STEPS (MFG-specific)
-- ============================================================================

INSERT INTO process_workflows (id, name, description, trigger_config, scope_config, is_active, is_default, version, created_by, updated_by, created_at, updated_at) VALUES
('02a00101-0003-4000-8000-000000000001', 'Quality Hold Approval',
 'Routes a NCR-driven quality hold to Quality Manager and Plant Manager for approval.',
 '{"type": "on_create", "entity_types": ["data_product"]}',
 '{"type": "domain", "ids": ["00000002-0003-4000-8000-000000000002"]}',
 true, true, 1, 'system@demo', 'system@demo', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;

INSERT INTO workflow_steps (id, workflow_id, step_id, name, step_type, config, on_pass, on_fail, "order", position, created_at, updated_at) VALUES
('02b00101-0003-4000-8000-000000000001', '02a00101-0003-4000-8000-000000000001', 'qm_review',    'Quality Manager Review',
 'approval',
 '{"approvers": "business:0f000002-0003-4000-8000-000000000002"}',
 'pm_review', 'reject', 1, '{"x": 100, "y": 100}', NOW(), NOW()),
('02b00102-0003-4000-8000-000000000002', '02a00101-0003-4000-8000-000000000001', 'pm_review',    'Plant Manager Approval',
 'approval',
 '{"approvers": "business:0f000001-0003-4000-8000-000000000001"}',
 'approve', 'reject', 2, '{"x": 300, "y": 100}', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 19. COMPLIANCE RUNS + RESULTS (MFG)
-- ============================================================================

INSERT INTO compliance_runs (id, policy_id, status, started_at, finished_at, success_count, failure_count, score) VALUES
('01200101-0003-4000-8000-000000000001', '01100001-0003-4000-8000-000000000001', 'succeeded', NOW() - INTERVAL '3 days', NOW() - INTERVAL '3 days' + INTERVAL '7 minutes', 1, 1, 50),
('01200102-0003-4000-8000-000000000002', '01100002-0003-4000-8000-000000000002', 'succeeded', NOW() - INTERVAL '1 days', NOW() - INTERVAL '1 days' + INTERVAL '5 minutes', 1, 0, 100)
ON CONFLICT (id) DO UPDATE SET status = EXCLUDED.status, success_count = EXCLUDED.success_count,
  failure_count = EXCLUDED.failure_count, score = EXCLUDED.score;

-- Sample results of a real run of each policy above. A load replaces the ones an earlier
-- version of this preset inserted for the same sample runs.
DELETE FROM compliance_results WHERE run_id IN ('01200101-0003-4000-8000-000000000001', '01200102-0003-4000-8000-000000000002');

INSERT INTO compliance_results (id, run_id, object_type, object_id, object_name, passed, message, created_at) VALUES
('01300101-0003-4000-8000-000000000001', '01200101-0003-4000-8000-000000000001', 'data_product', '00700001-0003-4000-8000-000000000001', 'Production KPI Dashboard v1', true, NULL, NOW() - INTERVAL '3 days'),
('01300102-0003-4000-8000-000000000002', '01200101-0003-4000-8000-000000000001', 'data_product', '00700002-0003-4000-8000-000000000002', 'Quality Analytics Platform v1', false, 'Assertion failed for data_product Quality Analytics Platform v1', NOW() - INTERVAL '3 days'),
('01300103-0003-4000-8000-000000000003', '01200102-0003-4000-8000-000000000002', 'data_product', '00700002-0003-4000-8000-000000000002', 'Quality Analytics Platform v1', true, NULL, NOW() - INTERVAL '1 days')
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 20. COST ITEMS (MFG)
-- ============================================================================

INSERT INTO cost_items (id, entity_type, entity_id, title, description, cost_center, custom_center_name, amount_cents, currency, start_month, created_by, created_at, updated_at) VALUES
('01400101-0003-4000-8000-000000000001', 'data_product', '00700001-0003-4000-8000-000000000001', 'MES Integration FTE', 'Two FTE for MES connectivity and master data alignment.', 'HR',             NULL, 3600000, 'USD', '2026-01-01', 'system@demo', NOW(), NOW()),
('01400102-0003-4000-8000-000000000002', 'data_product', '00700003-0003-4000-8000-000000000003', 'IIoT Sensor Refresh', 'Annual sensor refresh and calibration programme.',        'INFRASTRUCTURE', NULL, 1500000, 'USD', '2026-01-01', 'system@demo', NOW(), NOW()),
('01400103-0003-4000-8000-000000000003', 'data_product', '00700004-0003-4000-8000-000000000004', 'Supply Chain Tooling','Annual SCM platform license and integrations.',           'OTHER',          'Tools', 1200000, 'USD', '2026-01-01', 'system@demo', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 21. COMMENTS & RATINGS (MFG)
-- ============================================================================

INSERT INTO comments (id, entity_type, entity_id, comment, comment_type, rating, status, created_by, created_at, updated_at) VALUES
('02c00101-0003-4000-8000-000000000001', 'data_product', '00700001-0003-4000-8000-000000000001', 'Best OEE dashboard we''ve had on the floor — drilldown to station is fast.',     'rating', 5, 'active', 'pm-detroit@factory.com',  NOW() - INTERVAL '11 days', NOW() - INTERVAL '11 days'),
('02c00102-0003-4000-8000-000000000002', 'data_product', '00700002-0003-4000-8000-000000000002', 'SPC visualisation is excellent; would like CMM image integration.',              'rating', 4, 'active', 'qm-detroit@factory.com',  NOW() - INTERVAL '7 days',  NOW() - INTERVAL '7 days'),
('02c00103-0003-4000-8000-000000000003', 'data_product', '00700003-0003-4000-8000-000000000003', 'Predictive lead times exceed expectations on the bearing models.',                 'rating', 5, 'active', 'maint-eng@factory.com',   NOW() - INTERVAL '4 days',  NOW() - INTERVAL '4 days'),
('02c00104-0003-4000-8000-000000000004', 'data_product', '00700005-0003-4000-8000-000000000005', 'Near-miss reporting trends are very actionable.',                                  'rating', 4, 'active', 'ehs-officer@factory.com', NOW() - INTERVAL '2 days',  NOW() - INTERVAL '2 days')
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 22. BUSINESS OWNERS (MFG)
-- ============================================================================

INSERT INTO business_owners (id, object_type, object_id, user_email, user_name, role_id, is_active, assigned_at, removed_at, removal_reason, created_by, created_at, updated_at) VALUES
('0fb00101-0003-4000-8000-000000000001', 'data_product',  '00700001-0003-4000-8000-000000000001', 'pm-detroit@factory.com',  'Plant Manager (Detroit)',     '0f000001-0003-4000-8000-000000000001', true, NOW() - INTERVAL '60 days', NULL, NULL, 'system@demo', NOW(), NOW()),
('0fb00102-0003-4000-8000-000000000002', 'data_product',  '00700002-0003-4000-8000-000000000002', 'qm-detroit@factory.com',  'Quality Manager (Detroit)',   '0f000002-0003-4000-8000-000000000002', true, NOW() - INTERVAL '60 days', NULL, NULL, 'system@demo', NOW(), NOW()),
('0fb00103-0003-4000-8000-000000000003', 'data_product',  '00700003-0003-4000-8000-000000000003', 'maint-eng@factory.com',   'Maintenance Engineer Lead',   '0f000003-0003-4000-8000-000000000003', true, NOW() - INTERVAL '60 days', NULL, NULL, 'system@demo', NOW(), NOW()),
('0fb00104-0003-4000-8000-000000000004', 'data_product',  '00700005-0003-4000-8000-000000000005', 'ehs-officer@factory.com', 'EHS Officer',                 '0f000004-0003-4000-8000-000000000004', true, NOW() - INTERVAL '60 days', NULL, NULL, 'system@demo', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 23. ENTITY SUBSCRIPTIONS (MFG)
-- ============================================================================

INSERT INTO entity_subscriptions (id, entity_type, entity_id, subscriber_email, subscription_reason, created_at) VALUES
('02200101-0003-4000-8000-000000000001', 'data_product', '00700001-0003-4000-8000-000000000001', 'pm-detroit@factory.com', 'owner',    NOW() - INTERVAL '60 days'),
('02200102-0003-4000-8000-000000000002', 'data_product', '00700002-0003-4000-8000-000000000002', 'qm-detroit@factory.com', 'owner',    NOW() - INTERVAL '60 days'),
('02200103-0003-4000-8000-000000000003', 'data_product', '00700003-0003-4000-8000-000000000003', 'maint-eng@factory.com',  'owner',    NOW() - INTERVAL '60 days')
ON CONFLICT DO NOTHING;


COMMIT;

-- ============================================================================
-- End of MFG Demo Data — preset=mfg
-- ============================================================================


-- ============================================================================
-- Domain associations (multi-domain assignment; replaces removed single-value
-- domain columns on teams/data_contracts/data_products/assets). Type code 031.
-- ============================================================================
INSERT INTO entity_domain_associations (id, domain_id, entity_id, entity_type, is_primary, assigned_by, assigned_at) VALUES
('03100001-0003-4000-8000-000000000001', '00000001-0003-4000-8000-000000000001', '00100001-0003-4000-8000-000000000001', 'team', true, 'system@demo', NOW()),
('03100002-0003-4000-8000-000000000002', '00000002-0003-4000-8000-000000000002', '00100002-0003-4000-8000-000000000002', 'team', true, 'system@demo', NOW()),
('03100003-0003-4000-8000-000000000003', '00000003-0003-4000-8000-000000000003', '00100003-0003-4000-8000-000000000003', 'team', true, 'system@demo', NOW()),
('03100004-0003-4000-8000-000000000004', '00000001-0003-4000-8000-000000000001', '00400001-0003-4000-8000-000000000001', 'data_contract', true, 'system@demo', NOW()),
('03100005-0003-4000-8000-000000000005', '00000002-0003-4000-8000-000000000002', '00400002-0003-4000-8000-000000000002', 'data_contract', true, 'system@demo', NOW()),
('03100006-0003-4000-8000-000000000006', '00000003-0003-4000-8000-000000000003', '00400003-0003-4000-8000-000000000003', 'data_contract', true, 'system@demo', NOW()),
('03100007-0003-4000-8000-000000000007', '00000004-0003-4000-8000-000000000004', '00400004-0003-4000-8000-000000000004', 'data_contract', true, 'system@demo', NOW()),
('03100008-0003-4000-8000-000000000008', '00000001-0003-4000-8000-000000000001', '00400005-0003-4000-8000-000000000005', 'data_contract', true, 'system@demo', NOW()),
('03100009-0003-4000-8000-000000000009', '00000001-0003-4000-8000-000000000001', '00700001-0003-4000-8000-000000000001', 'data_product', true, 'system@demo', NOW()),
('0310000a-0003-4000-8000-000000000010', '00000002-0003-4000-8000-000000000002', '00700002-0003-4000-8000-000000000002', 'data_product', true, 'system@demo', NOW()),
('0310000b-0003-4000-8000-000000000011', '00000003-0003-4000-8000-000000000003', '00700003-0003-4000-8000-000000000003', 'data_product', true, 'system@demo', NOW()),
('0310000c-0003-4000-8000-000000000012', '00000006-0000-4000-8000-000000000006', '00700004-0003-4000-8000-000000000004', 'data_product', true, 'system@demo', NOW()),
('0310000d-0003-4000-8000-000000000013', '00000004-0003-4000-8000-000000000004', '00700005-0003-4000-8000-000000000005', 'data_product', true, 'system@demo', NOW()),
('0310000e-0003-4000-8000-000000000014', '00000001-0003-4000-8000-000000000001', '0f300101-0003-4000-8000-000000000001', 'asset', true, 'system@demo', NOW()),
('0310000f-0003-4000-8000-000000000015', '00000003-0003-4000-8000-000000000003', '0f300102-0003-4000-8000-000000000002', 'asset', true, 'system@demo', NOW()),
('03100010-0003-4000-8000-000000000016', '00000002-0003-4000-8000-000000000002', '0f300103-0003-4000-8000-000000000003', 'asset', true, 'system@demo', NOW()),
('03100011-0003-4000-8000-000000000017', '00000003-0003-4000-8000-000000000003', '0f300104-0003-4000-8000-000000000004', 'asset', true, 'system@demo', NOW()),
('03100012-0003-4000-8000-000000000018', '00000001-0003-4000-8000-000000000001', '0f300105-0003-4000-8000-000000000005', 'asset', true, 'system@demo', NOW()),
('03100013-0003-4000-8000-000000000019', '00000002-0003-4000-8000-000000000002', '0f300106-0003-4000-8000-000000000006', 'asset', true, 'system@demo', NOW()),
('03100014-0003-4000-8000-000000000020', '00000001-0003-4000-8000-000000000001', '0f300107-0003-4000-8000-000000000007', 'asset', true, 'system@demo', NOW()),
('03100015-0003-4000-8000-000000000021', '00000004-0003-4000-8000-000000000004', '0f300108-0003-4000-8000-000000000008', 'asset', true, 'system@demo', NOW()),
('03100016-0003-4000-8000-000000000022', '00000003-0003-4000-8000-000000000003', '0f520104-0003-4000-8000-000000000004', 'asset', true, 'system@demo', NOW()),
('03100017-0003-4000-8000-000000000023', '00000003-0003-4000-8000-000000000003', '0f520105-0003-4000-8000-000000000005', 'asset', true, 'system@demo', NOW()),
('03100018-0003-4000-8000-000000000024', '00000003-0003-4000-8000-000000000003', '0f520106-0003-4000-8000-000000000006', 'asset', true, 'system@demo', NOW()),
('03100019-0003-4000-8000-000000000025', '00000003-0003-4000-8000-000000000003', '0f520107-0003-4000-8000-000000000007', 'asset', true, 'system@demo', NOW()),
('0310001a-0003-4000-8000-000000000026', '00000003-0003-4000-8000-000000000003', '0f520108-0003-4000-8000-000000000008', 'asset', true, 'system@demo', NOW()),
('0310001b-0003-4000-8000-000000000027', '00000001-0003-4000-8000-000000000001', '0f520111-0003-4000-8000-000000000011', 'asset', true, 'system@demo', NOW()),
('0310001c-0003-4000-8000-000000000028', '00000001-0003-4000-8000-000000000001', '0f520112-0003-4000-8000-000000000012', 'asset', true, 'system@demo', NOW()),
('0310001d-0003-4000-8000-000000000029', '00000001-0003-4000-8000-000000000001', '0f520113-0003-4000-8000-000000000013', 'asset', true, 'system@demo', NOW()),
('0310001e-0003-4000-8000-000000000030', '00000001-0003-4000-8000-000000000001', '0f520114-0003-4000-8000-000000000014', 'asset', true, 'system@demo', NOW()),
('0310001f-0003-4000-8000-000000000031', '00000001-0003-4000-8000-000000000001', '0f520115-0003-4000-8000-000000000015', 'asset', true, 'system@demo', NOW()),
('03100020-0003-4000-8000-000000000032', '00000001-0003-4000-8000-000000000001', '0f520116-0003-4000-8000-000000000016', 'asset', true, 'system@demo', NOW()),
('03100021-0003-4000-8000-000000000033', '00000002-0003-4000-8000-000000000002', '0f520121-0003-4000-8000-000000000021', 'asset', true, 'system@demo', NOW()),
('03100022-0003-4000-8000-000000000034', '00000002-0003-4000-8000-000000000002', '0f520122-0003-4000-8000-000000000022', 'asset', true, 'system@demo', NOW()),
('03100023-0003-4000-8000-000000000035', '00000002-0003-4000-8000-000000000002', '0f520123-0003-4000-8000-000000000023', 'asset', true, 'system@demo', NOW()),
('03100024-0003-4000-8000-000000000036', '00000002-0003-4000-8000-000000000002', '0f520124-0003-4000-8000-000000000024', 'asset', true, 'system@demo', NOW()),
('03100025-0003-4000-8000-000000000037', '00000002-0003-4000-8000-000000000002', '0f520125-0003-4000-8000-000000000025', 'asset', true, 'system@demo', NOW()),
('03100026-0003-4000-8000-000000000038', '00000004-0003-4000-8000-000000000004', '0f520131-0003-4000-8000-000000000031', 'asset', true, 'system@demo', NOW()),
('03100027-0003-4000-8000-000000000039', '00000004-0003-4000-8000-000000000004', '0f520132-0003-4000-8000-000000000032', 'asset', true, 'system@demo', NOW()),
('03100028-0003-4000-8000-000000000040', '00000004-0003-4000-8000-000000000004', '0f520133-0003-4000-8000-000000000033', 'asset', true, 'system@demo', NOW()),
('03100029-0003-4000-8000-000000000041', '00000004-0003-4000-8000-000000000004', '0f520134-0003-4000-8000-000000000034', 'asset', true, 'system@demo', NOW()),
('0310002a-0003-4000-8000-000000000042', '00000004-0003-4000-8000-000000000004', '0f520135-0003-4000-8000-000000000035', 'asset', true, 'system@demo', NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- ASSET TAGS (#1422): assets carry their tags on the shared tag store
-- ============================================================================

INSERT INTO tags (id, name, description, possible_values, status, version, namespace_id, parent_id, created_by, created_at, updated_at) VALUES
('84eb7d17-ca9a-5fa1-a172-61f709d79891', 'telemetry', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('3a184113-6106-5867-96ba-da09020a2a99', 'ml', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('a52ca82b-79bf-578d-90e8-0f9c71cfad24', 'mes', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('51cb2a3d-a2f5-5aa3-a7f3-0e09a029c5c2', 'key', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('efbede67-b21c-5461-a408-edf01d2f3839', 'kpi', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('9093df89-3ef9-580c-a47b-9a1adad73c15', 'partition', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('d10fab06-08ae-522d-976a-e85137f97e12', 'quality', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('17a45bc3-8f68-5b87-9b13-e2213615dbdd', 'fk', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('5a7be1d0-7850-58e2-b3e0-a4e67d4270de', 'ehs', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW())
ON CONFLICT DO NOTHING;

INSERT INTO entity_tag_associations (id, tag_id, entity_id, entity_type, assigned_value, assigned_by, assigned_at) VALUES
('fab211b7-bc41-5159-a661-8042536e8c9b', (SELECT id FROM tags WHERE name = 'spc-controlled' AND namespace_id = '02601001-0003-4000-8000-000000000001'), '0f300101-0003-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('f0ffa3ca-fa78-59c4-a2f6-5eceaab479c5', (SELECT id FROM tags WHERE name = 'iso-9001' AND namespace_id = '02601001-0003-4000-8000-000000000001'), '0f300101-0003-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('01dbca43-c489-5a43-8b28-0fac58677b72', (SELECT id FROM tags WHERE name = 'critical-asset' AND namespace_id = '02601002-0003-4000-8000-000000000002'), '0f300102-0003-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('540db43c-e26e-5315-a647-aca845128898', (SELECT id FROM tags WHERE name = 'pm-eligible' AND namespace_id = '02601002-0003-4000-8000-000000000002'), '0f300102-0003-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('1c0eb91f-d8db-5da1-b8ff-9d9a6bd77160', (SELECT id FROM tags WHERE name = 'iiot-instrumented' AND namespace_id = '02601002-0003-4000-8000-000000000002'), '0f300102-0003-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('f3067e38-d16d-5582-b3ca-a2de01820b9b', (SELECT id FROM tags WHERE name = 'spc-controlled' AND namespace_id = '02601001-0003-4000-8000-000000000001'), '0f300103-0003-4000-8000-000000000003', 'asset', NULL, 'system@demo', NOW()),
('e9a04dd8-e366-592d-b87f-9c26ac13b894', (SELECT id FROM tags WHERE name = 'capa-source' AND namespace_id = '02601001-0003-4000-8000-000000000001'), '0f300103-0003-4000-8000-000000000003', 'asset', NULL, 'system@demo', NOW()),
('4d411adc-7bf3-531f-95f2-e7c881b040ab', (SELECT id FROM tags WHERE name = 'iiot-instrumented' AND namespace_id = '02601002-0003-4000-8000-000000000002'), '0f300104-0003-4000-8000-000000000004', 'asset', NULL, 'system@demo', NOW()),
('727266f1-6640-59f6-8a95-9eb3ce9001e2', (SELECT id FROM tags WHERE name = 'iso-9001' AND namespace_id = '02601001-0003-4000-8000-000000000001'), '0f300105-0003-4000-8000-000000000005', 'asset', NULL, 'system@demo', NOW()),
('7dfe4b14-b897-5bd3-a5af-ec2a37b6d088', (SELECT id FROM tags WHERE name = 'spc-controlled' AND namespace_id = '02601001-0003-4000-8000-000000000001'), '0f300106-0003-4000-8000-000000000006', 'asset', NULL, 'system@demo', NOW()),
('ee8767e6-917d-5f46-b026-c7c5ed65781c', (SELECT id FROM tags WHERE name = 'capa-source' AND namespace_id = '02601001-0003-4000-8000-000000000001'), '0f300106-0003-4000-8000-000000000006', 'asset', NULL, 'system@demo', NOW()),
('0212cf7d-2382-5b17-a4ce-42f9447193a4', (SELECT id FROM tags WHERE name = 'osha-recordable' AND namespace_id = '02601003-0003-4000-8000-000000000003'), '0f300108-0003-4000-8000-000000000008', 'asset', NULL, 'system@demo', NOW()),
('819efdd8-fa9f-5891-87ca-5828a906b677', (SELECT id FROM tags WHERE name = 'iso-14001' AND namespace_id = '02601003-0003-4000-8000-000000000003'), '0f300108-0003-4000-8000-000000000008', 'asset', NULL, 'system@demo', NOW()),
('4fc0713d-7096-54ad-b4ca-a2229ad134fb', (SELECT id FROM tags WHERE name = 'telemetry' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520104-0003-4000-8000-000000000004', 'asset', NULL, 'system@demo', NOW()),
('2b48c9a0-3714-56f1-a6c1-be13189d0e51', (SELECT id FROM tags WHERE name = 'telemetry' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520105-0003-4000-8000-000000000005', 'asset', NULL, 'system@demo', NOW()),
('4cbc25aa-975f-5ec3-b830-f6915a744f9f', (SELECT id FROM tags WHERE name = 'telemetry' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520106-0003-4000-8000-000000000006', 'asset', NULL, 'system@demo', NOW()),
('985389e5-3c2b-593d-97ba-598c3c87c2fc', (SELECT id FROM tags WHERE name = 'telemetry' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520107-0003-4000-8000-000000000007', 'asset', NULL, 'system@demo', NOW()),
('ad8b51d4-1e9c-549d-83b8-15e7b37a1bd4', (SELECT id FROM tags WHERE name = 'telemetry' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520108-0003-4000-8000-000000000008', 'asset', NULL, 'system@demo', NOW()),
('7952ce72-886b-5f2d-9662-4f215573ee23', (SELECT id FROM tags WHERE name = 'ml' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520108-0003-4000-8000-000000000008', 'asset', NULL, 'system@demo', NOW()),
('e1cf63f5-6a59-5b5b-9687-569e652a490d', (SELECT id FROM tags WHERE name = 'mes' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520111-0003-4000-8000-000000000011', 'asset', NULL, 'system@demo', NOW()),
('af84ec21-96d8-5e06-9c8e-ccfc622ed15c', (SELECT id FROM tags WHERE name = 'key' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520111-0003-4000-8000-000000000011', 'asset', NULL, 'system@demo', NOW()),
('cd3f841a-6864-5a90-9ab1-2209f30ab839', (SELECT id FROM tags WHERE name = 'mes' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520112-0003-4000-8000-000000000012', 'asset', NULL, 'system@demo', NOW()),
('35b23565-9240-515d-9b63-bafde2e796b8', (SELECT id FROM tags WHERE name = 'mes' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520113-0003-4000-8000-000000000013', 'asset', NULL, 'system@demo', NOW()),
('936e6e18-35db-57c3-a7da-d82bdcc4e0f5', (SELECT id FROM tags WHERE name = 'mes' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520114-0003-4000-8000-000000000014', 'asset', NULL, 'system@demo', NOW()),
('f9b2ab74-4b63-58d6-afea-9dd6540129ae', (SELECT id FROM tags WHERE name = 'kpi' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520114-0003-4000-8000-000000000014', 'asset', NULL, 'system@demo', NOW()),
('7546e750-f93e-528b-a2a1-2b44739fc4d1', (SELECT id FROM tags WHERE name = 'mes' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520115-0003-4000-8000-000000000015', 'asset', NULL, 'system@demo', NOW()),
('5e409621-6fc3-533a-a1df-a2022391ffec', (SELECT id FROM tags WHERE name = 'kpi' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520115-0003-4000-8000-000000000015', 'asset', NULL, 'system@demo', NOW()),
('4afd8ec9-7a50-5e71-ae4f-3cab2d58ddde', (SELECT id FROM tags WHERE name = 'mes' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520116-0003-4000-8000-000000000016', 'asset', NULL, 'system@demo', NOW()),
('de71f507-e389-542f-94f3-3f1397db2eab', (SELECT id FROM tags WHERE name = 'partition' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520116-0003-4000-8000-000000000016', 'asset', NULL, 'system@demo', NOW()),
('c92c8809-09b9-51e0-bfba-530afb2ecaef', (SELECT id FROM tags WHERE name = 'quality' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520121-0003-4000-8000-000000000021', 'asset', NULL, 'system@demo', NOW()),
('18d7b23c-589e-541d-80ab-a7b39e502cea', (SELECT id FROM tags WHERE name = 'key' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520121-0003-4000-8000-000000000021', 'asset', NULL, 'system@demo', NOW()),
('bc724de7-57a2-592f-a633-b726c303e75f', (SELECT id FROM tags WHERE name = 'quality' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520122-0003-4000-8000-000000000022', 'asset', NULL, 'system@demo', NOW()),
('9e7ff8d8-196d-53e7-a7f8-dd893f3b4ab6', (SELECT id FROM tags WHERE name = 'fk' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520122-0003-4000-8000-000000000022', 'asset', NULL, 'system@demo', NOW()),
('c8964725-6cd0-5d4a-b39f-533182803fee', (SELECT id FROM tags WHERE name = 'quality' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520123-0003-4000-8000-000000000023', 'asset', NULL, 'system@demo', NOW()),
('895955f0-f0d2-5c43-8d32-4cc16a60d24c', (SELECT id FROM tags WHERE name = 'quality' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520124-0003-4000-8000-000000000024', 'asset', NULL, 'system@demo', NOW()),
('7af46da8-265c-5883-9168-f1328ec1cea2', (SELECT id FROM tags WHERE name = 'quality' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520125-0003-4000-8000-000000000025', 'asset', NULL, 'system@demo', NOW()),
('e64a3f40-e78e-5697-bebb-efea5a2431c4', (SELECT id FROM tags WHERE name = 'ehs' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520131-0003-4000-8000-000000000031', 'asset', NULL, 'system@demo', NOW()),
('8af4baf1-1b30-59d8-9a4c-4c222b2a308b', (SELECT id FROM tags WHERE name = 'key' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520131-0003-4000-8000-000000000031', 'asset', NULL, 'system@demo', NOW()),
('0f679c86-ecc6-5385-aec1-8468396f0780', (SELECT id FROM tags WHERE name = 'ehs' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520132-0003-4000-8000-000000000032', 'asset', NULL, 'system@demo', NOW()),
('1cf3150d-34d9-5d74-8c65-5fc5e743898b', (SELECT id FROM tags WHERE name = 'osha-recordable' AND namespace_id = '02601003-0003-4000-8000-000000000003'), '0f520132-0003-4000-8000-000000000032', 'asset', NULL, 'system@demo', NOW()),
('692f1e0b-22fd-52f6-824f-184158fe4705', (SELECT id FROM tags WHERE name = 'ehs' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520133-0003-4000-8000-000000000033', 'asset', NULL, 'system@demo', NOW()),
('4315aac0-c353-5445-9616-4673201edc2a', (SELECT id FROM tags WHERE name = 'ehs' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520134-0003-4000-8000-000000000034', 'asset', NULL, 'system@demo', NOW()),
('c25b3982-7e78-59df-bc78-63e5a50212fb', (SELECT id FROM tags WHERE name = 'partition' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520134-0003-4000-8000-000000000034', 'asset', NULL, 'system@demo', NOW()),
('502bea28-df87-59a2-8c52-ab69968955d7', (SELECT id FROM tags WHERE name = 'ehs' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520135-0003-4000-8000-000000000035', 'asset', NULL, 'system@demo', NOW()),
('edb89bdd-1a51-50a3-a3f9-a6e70761cfee', (SELECT id FROM tags WHERE name = 'osha-recordable' AND namespace_id = '02601003-0003-4000-8000-000000000003'), '0f520135-0003-4000-8000-000000000035', 'asset', NULL, 'system@demo', NOW())
ON CONFLICT (tag_id, entity_id, entity_type) DO NOTHING;
