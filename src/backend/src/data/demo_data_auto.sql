-- ============================================================================
-- AUTO Demo Data — preset=auto
-- ============================================================================
-- Standalone demo pack loaded via:
--   POST /api/settings/demo-data/load?preset=auto
--
-- This pack is fully self-contained: loading it on an empty database produces
-- a complete Automotive vertical demo with no implicit content from any other
-- preset.
--
-- Dataset identifier: 0004 (second UUID group)
-- UUID Format: {type:3}{seq:5}-0004-4000-8000-00000000000N
-- ============================================================================

BEGIN;

-- ============================================================================
-- 0. SHARED PARENT ROWS (idempotent foundation)
-- ============================================================================
-- AUTO data_domains FK to base "Core" parent below. Inserted ON CONFLICT DO
-- NOTHING so it is safe to load this preset on top of an empty DB or alongside
-- other presets.

INSERT INTO data_domains (id, name, description, parent_id, created_by, created_at, updated_at) VALUES
('00000001-0000-4000-8000-000000000001', 'Core', 'General, cross-company business concepts.', NULL, 'system@demo', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 1. DATA DOMAINS (AUTO-specific, children of Core)
-- ============================================================================

INSERT INTO data_domains (id, name, description, parent_id, created_by, created_at, updated_at) VALUES
('00000001-0004-4000-8000-000000000001', 'Vehicle Engineering', 'Vehicle design, PLM, CAD data, and engineering change management.', '00000001-0000-4000-8000-000000000001', 'system@demo', NOW(), NOW()),
('00000002-0004-4000-8000-000000000002', 'Connected Vehicles', 'Telematics, OTA updates, V2X communication, and in-vehicle diagnostics.', '00000001-0000-4000-8000-000000000001', 'system@demo', NOW(), NOW()),
('00000003-0004-4000-8000-000000000003', 'Autonomous Driving', 'ADAS sensor data, perception models, HD mapping, and simulation.', '00000001-0000-4000-8000-000000000001', 'system@demo', NOW(), NOW()),
('00000004-0004-4000-8000-000000000004', 'Supply Chain & Procurement', 'Tier-N supplier management, JIT/JIS logistics, and sourcing analytics.', '00000001-0000-4000-8000-000000000001', 'system@demo', NOW(), NOW()),
('00000005-0004-4000-8000-000000000005', 'After-Sales & Warranty', 'Warranty claims, recall campaigns, dealer service, and parts logistics.', '00000001-0000-4000-8000-000000000001', 'system@demo', NOW(), NOW()),
('00000006-0004-4000-8000-000000000006', 'Vehicle Manufacturing', 'Body shop, paint, final assembly, and end-of-line testing.', '00000001-0004-4000-8000-000000000001', 'system@demo', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 2. TEAMS
-- ============================================================================

INSERT INTO teams (id, name, title, description, extra_metadata, created_by, updated_by, created_at, updated_at) VALUES
('00100001-0004-4000-8000-000000000001', 'connected-vehicle-platform', 'Connected Vehicle Platform Team', 'Telematics data platform, OTA update orchestration, and remote diagnostics', '{"slack_channel": "https://company.slack.com/channels/cv-platform", "lead": "cv.architect@oem.com"}', 'system@demo', 'system@demo', NOW(), NOW()),
('00100002-0004-4000-8000-000000000002', 'adas-engineering', 'ADAS & AD Engineering Team', 'Sensor fusion, perception model training, and autonomous driving validation', '{"slack_channel": "https://company.slack.com/channels/adas-eng", "tools": ["ROS2", "CARLA", "NVIDIA DRIVE"]}', 'system@demo', 'system@demo', NOW(), NOW()),
('00100003-0004-4000-8000-000000000003', 'supply-chain-quality', 'Supply Chain Quality Team', 'Supplier PPAP/APQP management, incoming quality, and supply risk analytics', '{"slack_channel": "https://company.slack.com/channels/scq-team", "responsibilities": ["PPAP", "APQP", "8D", "Supplier Audits"]}', 'system@demo', 'system@demo', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 2b. TEAM MEMBERS
-- ============================================================================

INSERT INTO team_members (id, team_id, member_type, member_identifier, app_role_override_id, added_by, created_at, updated_at) VALUES
('00200001-0004-4000-8000-000000000001', '00100001-0004-4000-8000-000000000001', 'user', 'cv.architect@oem.com', (SELECT id FROM app_roles WHERE name = 'Data Producer'), 'system@demo', NOW(), NOW()),
('00200002-0004-4000-8000-000000000002', '00100001-0004-4000-8000-000000000001', 'group', 'connected-vehicle-devs', NULL, 'system@demo', NOW(), NOW()),
('00200003-0004-4000-8000-000000000003', '00100002-0004-4000-8000-000000000002', 'user', 'adas.lead@oem.com', (SELECT id FROM app_roles WHERE name = 'Data Producer'), 'system@demo', NOW(), NOW()),
('00200004-0004-4000-8000-000000000004', '00100002-0004-4000-8000-000000000002', 'group', 'perception-engineers', NULL, 'system@demo', NOW(), NOW()),
('00200005-0004-4000-8000-000000000005', '00100003-0004-4000-8000-000000000003', 'user', 'sqe.manager@oem.com', (SELECT id FROM app_roles WHERE name = 'Data Steward'), 'system@demo', NOW(), NOW()),
('00200006-0004-4000-8000-000000000006', '00100003-0004-4000-8000-000000000003', 'group', 'supplier-quality-engineers', NULL, 'system@demo', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 3. PROJECTS
-- ============================================================================

INSERT INTO projects (id, name, title, description, project_type, owner_team_id, extra_metadata, created_by, updated_by, created_at, updated_at) VALUES
('00300001-0004-4000-8000-000000000001', 'sdv-data-platform', 'Software-Defined Vehicle Data Platform', 'Unified data lakehouse for vehicle telemetry, diagnostics, and OTA analytics across the global fleet', 'TEAM', '00100001-0004-4000-8000-000000000001', '{"budget": "$4.5M", "timeline": "18 months", "technologies": ["Kafka", "Spark Streaming", "Delta Lake", "Unity Catalog"], "priority": "critical"}', 'system@demo', 'system@demo', NOW(), NOW()),
('00300002-0004-4000-8000-000000000002', 'adas-data-lake', 'ADAS Training Data Pipeline', 'Petabyte-scale data pipeline for autonomous driving model training, validation, and simulation', 'TEAM', '00100002-0004-4000-8000-000000000002', '{"budget": "$6M", "timeline": "24 months", "technologies": ["Mosaic ML", "Petastorm", "Rosbag", "nuScenes"], "priority": "critical"}', 'system@demo', 'system@demo', NOW(), NOW()),
('00300003-0004-4000-8000-000000000003', 'supplier-risk-analytics', 'Supplier Risk & Quality Analytics', 'Real-time supplier risk scoring, PPAP tracking, and early warning system for supply disruptions', 'TEAM', '00100003-0004-4000-8000-000000000003', '{"budget": "$1.2M", "timeline": "10 months", "compliance": ["IATF 16949", "VDA 6.3", "AIAG"], "priority": "high"}', 'system@demo', 'system@demo', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 3b. PROJECT-TEAM ASSOCIATIONS
-- ============================================================================

INSERT INTO project_teams (project_id, team_id, assigned_by, assigned_at) VALUES
('00300001-0004-4000-8000-000000000001', '00100001-0004-4000-8000-000000000001', 'system@demo', NOW()),
('00300001-0004-4000-8000-000000000001', '00100002-0004-4000-8000-000000000002', 'system@demo', NOW()),
('00300002-0004-4000-8000-000000000002', '00100002-0004-4000-8000-000000000002', 'system@demo', NOW()),
('00300002-0004-4000-8000-000000000002', '00100001-0004-4000-8000-000000000001', 'system@demo', NOW()),
('00300003-0004-4000-8000-000000000003', '00100003-0004-4000-8000-000000000003', 'system@demo', NOW()),
('00300003-0004-4000-8000-000000000003', '00100001-0004-4000-8000-000000000001', 'system@demo', NOW())

ON CONFLICT (project_id, team_id) DO NOTHING;


-- ============================================================================
-- 4. DATA CONTRACTS
-- ============================================================================

INSERT INTO data_contracts (id, name, kind, api_version, version, status, published, owner_team_id, description_purpose, description_usage, description_limitations, publication_scope, created_by, updated_by, created_at, updated_at, version_family_id) VALUES
('00400001-0004-4000-8000-000000000001', 'Vehicle Telematics Contract', 'DataContract', 'v3.1.0', '1.0.0', 'active', true, '00100001-0004-4000-8000-000000000001', 'Standardized vehicle telemetry including CAN bus signals, diagnostic trouble codes, and driving behavior events', 'Fleet health monitoring, predictive maintenance, usage-based insurance, and OTA campaign targeting', 'CAN signal sampling rate varies by ECU (10ms-1s); DTC freeze-frame data limited to 3 snapshots; GPS accuracy ±3m in urban canyons', 'org', 'system@demo', 'system@demo', NOW(), NOW(), '00400001-0004-4000-8000-000000000001'),
('00400002-0004-4000-8000-000000000002', 'ADAS Sensor Data Contract', 'DataContract', 'v3.1.0', '2.0.0', 'active', true, '00100002-0004-4000-8000-000000000002', 'Camera, LiDAR, radar, and ultrasonic sensor recordings with synchronized timestamps and ego-vehicle pose', 'Perception model training, corner-case mining, simulation replay, and safety validation per ISO 21448 (SOTIF)', 'LiDAR point clouds at 10Hz; camera frames at 30fps; radar at 20Hz; temporal sync tolerance ±5ms; PII (faces, plates) must be anonymized before model training', 'org', 'system@demo', 'system@demo', NOW(), NOW(), '00400002-0004-4000-8000-000000000002'),
('00400003-0004-4000-8000-000000000003', 'Supplier Quality Contract', 'DataContract', 'v3.1.0', '1.0.0', 'active', true, '00100003-0004-4000-8000-000000000003', 'PPAP submissions, incoming inspection data, supplier SPC, and 8D corrective action reports', 'Supplier quality scorecard, incoming quality trends, PPAP status tracking, and risk-based audit planning', 'Supplier SPC data pushed daily via EDI; 8D reports require manual review before closure; sub-tier data limited to Tier-1 disclosures', 'org', 'system@demo', 'system@demo', NOW(), NOW(), '00400003-0004-4000-8000-000000000003'),
('00400004-0004-4000-8000-000000000004', 'Warranty Claims Contract', 'DataContract', 'v3.1.0', '1.0.0', 'active', true, '00100001-0004-4000-8000-000000000001', 'Dealer warranty claims, field failure reports, recall campaign data, and goodwill repair authorizations', 'Early warning analytics, cost-per-vehicle trending, NTF (no trouble found) reduction, and recall scope optimization', 'Claims data lags 5-10 business days from dealer submission; labor codes vary by market; goodwill claims excluded from CPV calculations', 'org', 'system@demo', 'system@demo', NOW(), NOW(), '00400004-0004-4000-8000-000000000004'),
('00400005-0004-4000-8000-000000000005', 'Vehicle Configuration & BOM Contract', 'DataContract', 'v3.1.0', '1.0.0', 'draft', false, '00100001-0004-4000-8000-000000000001', 'As-built vehicle configuration, 150% BOM, option constraint rules, and engineering change orders', 'Build-to-order scheduling, variant cost analysis, and engineering change impact assessment', 'ECO effectivity transitions may create temporary BOM inconsistencies; market-specific options encoded differently across legacy PLM systems', 'none', 'system@demo', 'system@demo', NOW(), NOW(), '00400005-0004-4000-8000-000000000005')
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 4b. DATA CONTRACT SCHEMA OBJECTS
-- ============================================================================

INSERT INTO data_contract_schema_objects (id, contract_id, name, logical_type, physical_name, description) VALUES
-- Vehicle Telematics
('00500001-0004-4000-8000-000000000001', '00400001-0004-4000-8000-000000000001', 'vehicle_signals', 'object', 'telematics.can_bus_signals', 'Decoded CAN bus signals per vehicle trip'),
('00500002-0004-4000-8000-000000000002', '00400001-0004-4000-8000-000000000001', 'diagnostic_codes', 'object', 'telematics.dtc_events', 'Diagnostic trouble code events with freeze-frame data'),
('00500003-0004-4000-8000-000000000003', '00400001-0004-4000-8000-000000000001', 'driving_events', 'object', 'telematics.driving_behavior', 'Hard braking, rapid acceleration, and cornering events'),

-- ADAS Sensor Data
('00500004-0004-4000-8000-000000000004', '00400002-0004-4000-8000-000000000002', 'sensor_recordings', 'object', 'adas.sensor_recordings', 'Multi-modal sensor recording metadata and storage references'),
('00500005-0004-4000-8000-000000000005', '00400002-0004-4000-8000-000000000002', 'annotations', 'object', 'adas.ground_truth_labels', '3D bounding box and semantic segmentation annotations'),

-- Supplier Quality
('00500006-0004-4000-8000-000000000006', '00400003-0004-4000-8000-000000000003', 'ppap_submissions', 'object', 'supply_chain.ppap_records', 'PPAP level submissions and element status'),
('00500007-0004-4000-8000-000000000007', '00400003-0004-4000-8000-000000000003', 'incoming_inspections', 'object', 'supply_chain.incoming_quality', 'Incoming material inspection results'),

-- Warranty Claims
('00500008-0004-4000-8000-000000000008', '00400004-0004-4000-8000-000000000004', 'warranty_claims', 'object', 'aftersales.warranty_claims', 'Dealer warranty claim submissions'),
('00500009-0004-4000-8000-000000000009', '00400004-0004-4000-8000-000000000004', 'recall_campaigns', 'object', 'aftersales.recall_campaigns', 'Safety and non-safety recall campaign records')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 4c. DATA CONTRACT SCHEMA PROPERTIES
-- ============================================================================

INSERT INTO data_contract_schema_properties (id, object_id, name, logical_type, required, "unique", primary_key, partitioned, primary_key_position, partition_key_position, critical_data_element, description) VALUES
-- vehicle_signals table
('00600001-0004-4000-8000-000000000001', '00500001-0004-4000-8000-000000000001', 'vin', 'string', true, false, false, false, -1, -1, true, 'Vehicle Identification Number (ISO 3779)'),
('00600002-0004-4000-8000-000000000002', '00500001-0004-4000-8000-000000000001', 'trip_id', 'string', true, false, true, false, 1, -1, true, 'Unique trip session identifier'),
('00600003-0004-4000-8000-000000000003', '00500001-0004-4000-8000-000000000001', 'signal_name', 'string', true, false, false, false, -1, -1, true, 'CAN signal name per DBC definition'),
('00600004-0004-4000-8000-000000000004', '00500001-0004-4000-8000-000000000001', 'signal_value', 'decimal', true, false, false, false, -1, -1, true, 'Decoded physical signal value'),
('00600005-0004-4000-8000-000000000005', '00500001-0004-4000-8000-000000000001', 'timestamp_utc', 'timestamp', true, false, false, true, -1, 1, true, 'Signal timestamp (UTC, millisecond precision)'),
('00600006-0004-4000-8000-000000000006', '00500001-0004-4000-8000-000000000001', 'ecu_id', 'string', true, false, false, false, -1, -1, false, 'Source ECU identifier'),

-- sensor_recordings table
('00600007-0004-4000-8000-000000000007', '00500004-0004-4000-8000-000000000004', 'recording_id', 'string', true, true, true, false, 1, -1, true, 'Unique sensor recording session ID'),
('00600008-0004-4000-8000-000000000008', '00500004-0004-4000-8000-000000000004', 'sensor_modality', 'string', true, false, false, false, -1, -1, true, 'camera, lidar, radar, ultrasonic'),
('00600009-0004-4000-8000-000000000009', '00500004-0004-4000-8000-000000000004', 'frame_count', 'integer', true, false, false, false, -1, -1, false, 'Total frames in recording'),
('0060000a-0004-4000-8000-000000000010', '00500004-0004-4000-8000-000000000004', 'storage_uri', 'string', true, false, false, false, -1, -1, false, 'Cloud storage path to raw recording'),
('0060000b-0004-4000-8000-000000000011', '00500004-0004-4000-8000-000000000004', 'recording_date', 'date', true, false, false, true, -1, 1, false, 'Recording capture date'),

-- ppap_submissions table
('0060000c-0004-4000-8000-000000000012', '00500006-0004-4000-8000-000000000006', 'ppap_id', 'string', true, true, true, false, 1, -1, true, 'Unique PPAP submission ID'),
('0060000d-0004-4000-8000-000000000013', '00500006-0004-4000-8000-000000000006', 'supplier_code', 'string', true, false, false, false, -1, -1, true, 'DUNS number or internal supplier code'),
('0060000e-0004-4000-8000-000000000014', '00500006-0004-4000-8000-000000000006', 'part_number', 'string', true, false, false, false, -1, -1, true, 'OEM part number'),
('0060000f-0004-4000-8000-000000000015', '00500006-0004-4000-8000-000000000006', 'ppap_level', 'integer', true, false, false, false, -1, -1, false, 'PPAP submission level (1-5 per AIAG)'),
('00600010-0004-4000-8000-000000000016', '00500006-0004-4000-8000-000000000006', 'disposition', 'string', true, false, false, false, -1, -1, true, 'approved, interim_approved, rejected'),

-- warranty_claims table
('00600011-0004-4000-8000-000000000017', '00500008-0004-4000-8000-000000000008', 'claim_id', 'string', true, true, true, false, 1, -1, true, 'Unique warranty claim number'),
('00600012-0004-4000-8000-000000000018', '00500008-0004-4000-8000-000000000008', 'vin', 'string', true, false, false, false, -1, -1, true, 'Vehicle Identification Number'),
('00600013-0004-4000-8000-000000000019', '00500008-0004-4000-8000-000000000008', 'failure_code', 'string', true, false, false, false, -1, -1, true, 'Standardized failure mode code'),
('00600014-0004-4000-8000-000000000020', '00500008-0004-4000-8000-000000000008', 'mileage_km', 'integer', true, false, false, false, -1, -1, false, 'Vehicle odometer at time of claim'),
('00600015-0004-4000-8000-000000000021', '00500008-0004-4000-8000-000000000008', 'claim_cost_usd', 'decimal', true, false, false, false, -1, -1, true, 'Total claim cost (parts + labor)'),

-- diagnostic_codes table (00500002 — Vehicle Telematics)
('00600016-0004-4000-8000-000000000022', '00500002-0004-4000-8000-000000000002', 'event_id', 'string', true, true, true, false, 1, -1, true, 'Unique DTC event identifier'),
('00600017-0004-4000-8000-000000000023', '00500002-0004-4000-8000-000000000002', 'vin', 'string', true, false, false, false, -1, -1, true, 'Vehicle Identification Number'),
('00600018-0004-4000-8000-000000000024', '00500002-0004-4000-8000-000000000002', 'dtc_code', 'string', true, false, false, false, -1, -1, true, 'SAE J2012 diagnostic trouble code (e.g. P0420)'),
('00600019-0004-4000-8000-000000000025', '00500002-0004-4000-8000-000000000002', 'severity', 'string', true, false, false, false, -1, -1, true, 'pending | confirmed | permanent'),
('0060001a-0004-4000-8000-000000000026', '00500002-0004-4000-8000-000000000002', 'first_seen_ts', 'timestamp', true, false, false, true, -1, 1, false, 'First occurrence timestamp (UTC)'),
('0060001b-0004-4000-8000-000000000027', '00500002-0004-4000-8000-000000000002', 'mileage_km', 'integer', true, false, false, false, -1, -1, false, 'Odometer at first occurrence'),

-- driving_events table (00500003)
('0060001c-0004-4000-8000-000000000028', '00500003-0004-4000-8000-000000000003', 'event_id', 'string', true, true, true, false, 1, -1, true, 'Unique driving event identifier'),
('0060001d-0004-4000-8000-000000000029', '00500003-0004-4000-8000-000000000003', 'vin', 'string', true, false, false, false, -1, -1, true, 'Vehicle Identification Number'),
('0060001e-0004-4000-8000-000000000030', '00500003-0004-4000-8000-000000000003', 'event_type', 'string', true, false, false, false, -1, -1, false, 'hard_brake | rapid_accel | hard_corner'),
('0060001f-0004-4000-8000-000000000031', '00500003-0004-4000-8000-000000000003', 'event_ts', 'timestamp', true, false, false, true, -1, 1, false, 'Event timestamp (UTC)'),
('00600020-0004-4000-8000-000000000032', '00500003-0004-4000-8000-000000000003', 'lat', 'decimal', true, false, false, false, -1, -1, false, 'Latitude (WGS84)'),
('00600021-0004-4000-8000-000000000033', '00500003-0004-4000-8000-000000000003', 'lon', 'decimal', true, false, false, false, -1, -1, false, 'Longitude (WGS84)'),
('00600022-0004-4000-8000-000000000034', '00500003-0004-4000-8000-000000000003', 'speed_kph', 'decimal', true, false, false, false, -1, -1, false, 'Vehicle speed at event time'),

-- annotations table (00500005 — ADAS Sensor Data)
('00600023-0004-4000-8000-000000000035', '00500005-0004-4000-8000-000000000005', 'annotation_id', 'string', true, true, true, false, 1, -1, true, 'Unique annotation identifier'),
('00600024-0004-4000-8000-000000000036', '00500005-0004-4000-8000-000000000005', 'recording_id', 'string', true, false, false, false, -1, -1, true, 'FK to sensor_recordings.recording_id'),
('00600025-0004-4000-8000-000000000037', '00500005-0004-4000-8000-000000000005', 'frame_index', 'integer', true, false, false, false, -1, -1, false, 'Frame index within the recording'),
('00600026-0004-4000-8000-000000000038', '00500005-0004-4000-8000-000000000005', 'object_class', 'string', true, false, false, false, -1, -1, false, 'vehicle | pedestrian | cyclist | traffic_sign | lane_marking'),
('00600027-0004-4000-8000-000000000039', '00500005-0004-4000-8000-000000000005', 'bbox_3d', 'string', false, false, false, false, -1, -1, false, '3D bounding box (JSON encoded)'),
('00600028-0004-4000-8000-000000000040', '00500005-0004-4000-8000-000000000005', 'labeller_id', 'string', true, false, false, false, -1, -1, false, 'Labeller / annotation tool identifier'),

-- incoming_inspections table (00500007 — Supplier Quality)
('00600029-0004-4000-8000-000000000041', '00500007-0004-4000-8000-000000000007', 'inspection_id', 'string', true, true, true, false, 1, -1, true, 'Unique inspection record identifier'),
('0060002a-0004-4000-8000-000000000042', '00500007-0004-4000-8000-000000000007', 'supplier_code', 'string', true, false, false, false, -1, -1, true, 'DUNS or internal supplier code'),
('0060002b-0004-4000-8000-000000000043', '00500007-0004-4000-8000-000000000007', 'part_number', 'string', true, false, false, false, -1, -1, true, 'OEM part number'),
('0060002c-0004-4000-8000-000000000044', '00500007-0004-4000-8000-000000000007', 'lot_size', 'integer', true, false, false, false, -1, -1, false, 'Lot size received'),
('0060002d-0004-4000-8000-000000000045', '00500007-0004-4000-8000-000000000007', 'defects_found', 'integer', true, false, false, false, -1, -1, true, 'Number of defective units'),
('0060002e-0004-4000-8000-000000000046', '00500007-0004-4000-8000-000000000007', 'inspection_date', 'date', true, false, false, true, -1, 1, false, 'Inspection date (partition key)'),

-- recall_campaigns table (00500009 — Warranty Claims)
('0060002f-0004-4000-8000-000000000047', '00500009-0004-4000-8000-000000000009', 'campaign_id', 'string', true, true, true, false, 1, -1, true, 'Unique recall campaign identifier'),
('00600030-0004-4000-8000-000000000048', '00500009-0004-4000-8000-000000000009', 'campaign_type', 'string', true, false, false, false, -1, -1, true, 'safety | non_safety | service_action'),
('00600031-0004-4000-8000-000000000049', '00500009-0004-4000-8000-000000000009', 'announced_date', 'date', true, false, false, false, -1, -1, false, 'Public announcement date'),
('00600032-0004-4000-8000-000000000050', '00500009-0004-4000-8000-000000000009', 'affected_vins', 'integer', true, false, false, false, -1, -1, true, 'Estimated affected VIN count'),
('00600033-0004-4000-8000-000000000051', '00500009-0004-4000-8000-000000000009', 'nhtsa_id', 'string', false, false, false, false, -1, -1, false, 'NHTSA recall reference (if applicable)')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 4d. DATA CONTRACT QUALITY CHECKS (Auto-specific)
-- ============================================================================

INSERT INTO data_contract_quality_checks (id, object_id, property_id, level, name, description, dimension, business_impact, severity, type, rule, must_be, must_not_be, must_be_gt, must_be_ge, must_be_lt, must_be_le, must_be_between_min, must_be_between_max, query, engine, implementation, schedule, scheduler) VALUES
-- Vehicle signals
('03000001-0004-4000-8000-000000000001', '00500001-0004-4000-8000-000000000001', '00600001-0004-4000-8000-000000000001', 'property', 'vin_format',           'VIN must be 17 alphanumeric characters (excluding I/O/Q)',  'conformity',   'regulatory',  'error',   'library', 'regex',      '^[A-HJ-NPR-Z0-9]{17}$', NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, '@daily',  'airflow'),
('03000002-0004-4000-8000-000000000002', '00500001-0004-4000-8000-000000000001', NULL,                                  'object',   'freshness_1h',         'CAN signals stream must have data within last hour',         'timeliness',   'operational', 'error',   'sql',     NULL,         NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, 'SELECT MAX(timestamp_utc) > NOW() - INTERVAL ''1 hour'' FROM telematics.can_bus_signals', 'spark', NULL, '*/10 * * * *', 'airflow'),
-- Diagnostic codes
('03000003-0004-4000-8000-000000000003', '00500002-0004-4000-8000-000000000002', '00600019-0004-4000-8000-000000000025', 'property', 'severity_values',      'severity must be one of pending/confirmed/permanent',         'conformity',   'operational', 'error',   'library', 'enumValues', 'pending,confirmed,permanent', NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, '@hourly',  'airflow'),
-- PPAP
('03000004-0004-4000-8000-000000000004', '00500006-0004-4000-8000-000000000006', '0060000f-0004-4000-8000-000000000015', 'property', 'ppap_level_range',     'PPAP level must be in range [1,5] per AIAG',                  'accuracy',     'regulatory',  'error',   'library', 'rangeCheck', NULL, NULL, NULL, NULL, NULL, NULL, '1', '5', NULL, NULL, NULL, '@daily',  'airflow'),
('03000005-0004-4000-8000-000000000005', '00500006-0004-4000-8000-000000000006', '00600010-0004-4000-8000-000000000016', 'property', 'disposition_values',   'disposition must be one of approved/interim_approved/rejected','conformity',  'regulatory',  'error',   'library', 'enumValues', 'approved,interim_approved,rejected', NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, '@daily',  'airflow'),
-- Warranty claims
('03000006-0004-4000-8000-000000000006', '00500008-0004-4000-8000-000000000008', '00600011-0004-4000-8000-000000000017', 'property', 'claim_id_unique',      'claim_id must be unique',                                     'uniqueness',   'operational', 'error',   'library', 'unique',     NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, '@daily',  'airflow'),
('03000007-0004-4000-8000-000000000007', '00500008-0004-4000-8000-000000000008', '00600015-0004-4000-8000-000000000021', 'property', 'claim_cost_non_neg',   'claim_cost_usd must be >= 0',                                  'accuracy',     'operational', 'error',   'library', 'rangeCheck', NULL, NULL, NULL, '0', NULL, NULL, NULL, NULL, NULL, NULL, NULL, '@daily',   'airflow'),
-- Recalls
('03000008-0004-4000-8000-000000000008', '00500009-0004-4000-8000-000000000009', '00600030-0004-4000-8000-000000000048', 'property', 'campaign_type_values', 'campaign_type must be safety/non_safety/service_action',      'conformity',   'regulatory',  'error',   'library', 'enumValues', 'safety,non_safety,service_action', NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, '@daily',  'airflow')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 5. DATA PRODUCTS
-- ============================================================================

INSERT INTO data_products (id, api_version, kind, status, name, version, tenant, owner_team_id, max_level_inheritance, published, publication_scope, created_at, updated_at, version_family_id) VALUES
('00700001-0004-4000-8000-000000000001', 'v1.0.0', 'DataProduct', 'active', 'Connected Vehicle Analytics v1', '1.0.0', 'auto-demo', '00100001-0004-4000-8000-000000000001', 99, true, 'org', NOW(), NOW(), '00700001-0004-4000-8000-000000000001'),
('00700002-0004-4000-8000-000000000002', 'v1.0.0', 'DataProduct', 'active', 'ADAS Training Data Pipeline v1', '1.0.0', 'auto-demo', '00100002-0004-4000-8000-000000000002', 99, true, 'org', NOW(), NOW(), '00700002-0004-4000-8000-000000000002'),
('00700003-0004-4000-8000-000000000003', 'v1.0.0', 'DataProduct', 'active', 'Supplier Quality Scorecard v1', '1.0.0', 'auto-demo', '00100003-0004-4000-8000-000000000003', 99, true, 'org', NOW(), NOW(), '00700003-0004-4000-8000-000000000003'),
('00700004-0004-4000-8000-000000000004', 'v1.0.0', 'DataProduct', 'active', 'Warranty Analytics Platform v1', '1.0.0', 'auto-demo', '00100001-0004-4000-8000-000000000001', 99, true, 'org', NOW(), NOW(), '00700004-0004-4000-8000-000000000004'),
('00700005-0004-4000-8000-000000000005', 'v1.0.0', 'DataProduct', 'active', 'Vehicle Configuration Intelligence v1', '1.0.0', 'auto-demo', '00100001-0004-4000-8000-000000000001', 99, true, 'org', NOW(), NOW(), '00700005-0004-4000-8000-000000000005')
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 5b. DATA PRODUCT DESCRIPTIONS
-- ============================================================================

INSERT INTO data_product_descriptions (id, product_id, purpose, usage, limitations) VALUES
('00800001-0004-4000-8000-000000000001', '00700001-0004-4000-8000-000000000001', 'Provide fleet-wide vehicle health analytics, driving behavior insights, and OTA campaign performance tracking from telematics data.', 'Fleet operations dashboard, usage-based insurance risk scoring, predictive maintenance alerts, and OTA update success rate monitoring.', 'Telematics data depends on cellular connectivity; rural coverage gaps cause 4-12h upload delays. DTC interpretation varies across model years.'),
('00800002-0004-4000-8000-000000000002', '00700002-0004-4000-8000-000000000002', 'Curate, label, and serve petabyte-scale multi-modal sensor data for autonomous driving perception model training and validation.', 'Data selection for model training, corner-case scenario mining, simulation-in-the-loop validation, and ISO 21448 SOTIF evidence collection.', 'Annotation throughput ~500 frames/day per labeler. LiDAR-camera calibration drift requires re-calibration every 2 weeks. Night/rain scenarios under-represented (~8% of corpus).'),
('00800003-0004-4000-8000-000000000003', '00700003-0004-4000-8000-000000000003', 'Aggregate supplier quality metrics (PPM, PPAP status, 8D closure rate) into a unified scorecard for strategic sourcing decisions.', 'Monthly supplier business reviews, new program nomination decisions, and risk-based audit scheduling.', 'Sub-tier (Tier-2+) quality data limited to what Tier-1 discloses. PPM calculations exclude NTF returns. Small-volume suppliers (<1000 parts/month) have high statistical noise.'),
('00800004-0004-4000-8000-000000000004', '00700004-0004-4000-8000-000000000004', 'Detect warranty cost spikes, identify emerging field failure patterns, and optimize recall campaign scope using claims analytics and telematics correlation.', 'Early warning dashboard for quality engineers, cost-per-vehicle trending by model/plant/supplier, and recall scope analysis with VIN-level targeting.', 'Claims data lags 5-10 days. Goodwill and policy repairs excluded from base CPV. Cross-market comparisons require labor rate normalization.'),
('00800005-0004-4000-8000-000000000005', '00700005-0004-4000-8000-000000000005', 'Unified view of vehicle configurations (as-planned, as-built, as-maintained) with full BOM resolution and option compatibility rules.', 'Build-to-order feasibility checks, engineering change impact analysis, and aftersales parts catalog enrichment.', 'Legacy models (pre-2018) have incomplete as-built data. Option constraint rules are market-specific and maintained in separate PLM instances.')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 5c. DATA PRODUCT OUTPUT PORTS
-- ============================================================================

INSERT INTO data_product_output_ports (id, product_id, name, version, description, port_type, status, contract_id, contains_pii, auto_approve, server) VALUES
('00900001-0004-4000-8000-000000000001', '00700001-0004-4000-8000-000000000001', 'vehicle_telemetry_stream', '1.0.0', 'Real-time fleet telemetry event stream', 'kafka', 'active', NULL, false, false, '{"host": "kafka.oem.com", "topic": "vehicle-telemetry-v1"}'),
('00900002-0004-4000-8000-000000000002', '00700001-0004-4000-8000-000000000001', 'fleet_health_dashboard', '1.0.0', 'Fleet health monitoring dashboard', 'dashboard', 'active', NULL, false, true, '{"location": "https://bi.oem.com/dashboards/fleet-health-v1"}'),
('00900003-0004-4000-8000-000000000003', '00700002-0004-4000-8000-000000000002', 'adas_training_dataset', '1.0.0', 'Curated and annotated sensor data for model training', 'table', 'active', NULL, false, false, '{"location": "s3://auto-lake/adas/training/v1", "format": "delta"}'),
('00900004-0004-4000-8000-000000000004', '00700003-0004-4000-8000-000000000003', 'supplier_scorecard_api', '1.0.0', 'Supplier quality scorecard REST API', 'api', 'active', NULL, false, false, '{"location": "https://api.oem.com/supply-chain/scorecard/v1"}'),
('00900005-0004-4000-8000-000000000005', '00700004-0004-4000-8000-000000000004', 'warranty_analytics_delta', '1.0.0', 'Warranty claims analytics table', 'table', 'active', NULL, true, false, '{"location": "s3://auto-lake/warranty/analytics/v1", "format": "delta"}'),
('00900006-0004-4000-8000-000000000006', '00700005-0004-4000-8000-000000000005', 'vehicle_config_api', '1.0.0', 'Vehicle configuration lookup API', 'api', 'active', NULL, false, true, '{"location": "https://api.oem.com/vehicle/config/v1"}')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 5d. DATA PRODUCT INPUT PORTS
-- ============================================================================

INSERT INTO data_product_input_ports (id, product_id, name, version, contract_id) VALUES
('00a00001-0004-4000-8000-000000000001', '00700001-0004-4000-8000-000000000001', 'CAN Bus Signals', '1.0.0', 'vehicle-telematics-contract-v1'),
('00a00002-0004-4000-8000-000000000002', '00700001-0004-4000-8000-000000000001', 'DTC Events', '1.0.0', 'vehicle-telematics-contract-v1'),
('00a00003-0004-4000-8000-000000000003', '00700002-0004-4000-8000-000000000002', 'Sensor Recordings', '1.0.0', 'adas-sensor-data-contract-v2'),
('00a00004-0004-4000-8000-000000000004', '00700002-0004-4000-8000-000000000002', 'Ground Truth Labels', '1.0.0', 'adas-sensor-data-contract-v2'),
('00a00005-0004-4000-8000-000000000005', '00700003-0004-4000-8000-000000000003', 'PPAP Records', '1.0.0', 'supplier-quality-contract-v1'),
('00a00006-0004-4000-8000-000000000006', '00700003-0004-4000-8000-000000000003', 'Incoming Inspections', '1.0.0', 'supplier-quality-contract-v1'),
('00a00007-0004-4000-8000-000000000007', '00700004-0004-4000-8000-000000000004', 'Warranty Claims', '1.0.0', 'warranty-claims-contract-v1'),
('00a00008-0004-4000-8000-000000000008', '00700004-0004-4000-8000-000000000004', 'Recall Campaigns', '1.0.0', 'warranty-claims-contract-v1'),
('00a00009-0004-4000-8000-000000000009', '00700005-0004-4000-8000-000000000005', 'Vehicle BOM', '1.0.0', 'vehicle-config-bom-contract-v1'),
('00a0000a-0004-4000-8000-000000000010', '00700005-0004-4000-8000-000000000005', 'As-Built Records', '1.0.0', 'vehicle-config-bom-contract-v1')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 5e. DATA PRODUCT SUPPORT CHANNELS
-- ============================================================================

INSERT INTO data_product_support_channels (id, product_id, channel, url, tool, scope, description) VALUES
('00b00001-0004-4000-8000-000000000001', '00700001-0004-4000-8000-000000000001', 'cv-platform-support', 'https://teams.com/channels/cv-data-ops', 'teams', 'interactive', 'Connected vehicle data pipeline support'),
('00b00002-0004-4000-8000-000000000002', '00700002-0004-4000-8000-000000000002', 'adas-data-ops', 'https://slack.com/channels/adas-data-ops', 'slack', 'issues', 'ADAS data pipeline and annotation issues'),
('00b00003-0004-4000-8000-000000000003', '00700003-0004-4000-8000-000000000003', 'supplier-quality-support', 'https://jira.oem.com/projects/SQE', 'ticket', 'issues', 'Supplier quality data and scorecard issues'),
('00b00004-0004-4000-8000-000000000004', '00700004-0004-4000-8000-000000000004', 'warranty-analytics-support', 'https://teams.com/channels/warranty-analytics', 'teams', 'interactive', NULL),
('00b00005-0004-4000-8000-000000000005', '00700005-0004-4000-8000-000000000005', 'vehicle-config-support', 'https://slack.com/channels/vehicle-config', 'slack', 'announcements', 'BOM and configuration data updates')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 5f. DATA PRODUCT TEAMS
-- ============================================================================

INSERT INTO data_product_teams (id, product_id, name, description) VALUES
('00c00001-0004-4000-8000-000000000001', '00700001-0004-4000-8000-000000000001', 'Connected Vehicle Platform', NULL),
('00c00002-0004-4000-8000-000000000002', '00700002-0004-4000-8000-000000000002', 'ADAS Data Engineering', NULL),
('00c00003-0004-4000-8000-000000000003', '00700003-0004-4000-8000-000000000003', 'Supplier Quality Engineering', NULL),
('00c00004-0004-4000-8000-000000000004', '00700004-0004-4000-8000-000000000004', 'Warranty Analytics', NULL),
('00c00005-0004-4000-8000-000000000005', '00700005-0004-4000-8000-000000000005', 'Vehicle Configuration', NULL)

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 5g. DATA PRODUCT TEAM MEMBERS
-- ============================================================================

INSERT INTO data_product_team_members (id, team_id, username, name, role) VALUES
('00d00001-0004-4000-8000-000000000001', '00c00001-0004-4000-8000-000000000001', 'cv.architect@oem.com', 'Stefan Telematik', 'owner'),
('00d00002-0004-4000-8000-000000000002', '00c00001-0004-4000-8000-000000000001', 'cv.dataeng@oem.com', 'Yuki Streaming', 'contributor'),
('00d00003-0004-4000-8000-000000000003', '00c00002-0004-4000-8000-000000000002', 'adas.lead@oem.com', 'Priya Perception', 'owner'),
('00d00004-0004-4000-8000-000000000004', '00c00003-0004-4000-8000-000000000003', 'sqe.manager@oem.com', 'Carlos Calidad', 'owner'),
('00d00005-0004-4000-8000-000000000005', '00c00004-0004-4000-8000-000000000004', 'warranty.analyst@oem.com', 'Ingrid Garantie', 'owner'),
('00d00006-0004-4000-8000-000000000006', '00c00005-0004-4000-8000-000000000005', 'config.engineer@oem.com', 'Takeshi Variant', 'owner')

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 6. COMPLIANCE POLICIES (AUTO-specific)
-- ============================================================================

INSERT INTO compliance_policies (id, name, description, failure_message, rule, category, severity, is_active, created_at, updated_at) VALUES
('01100001-0004-4000-8000-000000000001', 'UNECE R155 Scope Tagging', 'Verify connected and autonomous vehicle data products are tagged as in UNECE R155 CSMS scope',
'Connected or autonomous vehicle data product is not in R155 scope. UNECE R155 requires threat analysis and risk assessment (TARA) for all vehicle data interfaces.',
'MATCH (p:data_product) WHERE p.domain IN [''Connected Vehicles'', ''Autonomous Driving''] ASSERT HAS_TAG(''r155-in-scope'')', 'Security', 'critical', true, NOW(), NOW()),

('01100002-0004-4000-8000-000000000002', 'Supplier and BOM Contracts Active', 'Ensure supplier and BOM data contracts are active before series production',
'Supplier or BOM data contract is not active. IATF 16949 Section 8.3.4.4 requires approved PPAP data before production shipment.',
'MATCH (c:data_contract) WHERE c.name CONTAINS ''Supplier'' OR c.name CONTAINS ''BOM'' ASSERT c.status = ''active''', 'Data Quality', 'critical', true, NOW(), NOW()),

('01100003-0004-4000-8000-000000000003', 'Connected Services in R155 Scope', 'Verify connected-services data products are tagged as in R155 scope (cybersecurity and privacy controls)',
'Connected-services data product is not in R155 scope. Vehicle location traces and driving behavior linked to a VIN are personal data and need documented controls under GDPR/CCPA.',
'MATCH (p:data_product) WHERE HAS_TAG(''connected-services'') ASSERT HAS_TAG(''r155-in-scope'')', 'Governance', 'high', true, NOW(), NOW()),

('01100004-0004-4000-8000-000000000004', 'ISO 26262 ASIL Classification', 'Ensure autonomous driving data products carry an ISO 26262 ASIL classification',
'Autonomous driving data product has no ASIL classification. ISO 26262 Part 8 requires functional safety classification and traceability for ADAS training and validation data.',
'MATCH (p:data_product) WHERE p.domain = ''Autonomous Driving'' ASSERT HAS_TAG(''asil-d'') OR HAS_TAG(''asil-b'')', 'Governance', 'critical', true, NOW(), NOW())

ON CONFLICT (id) DO NOTHING;

-- Installs that loaded an earlier version of this preset keep their policy rows
-- (ON CONFLICT DO NOTHING above). Upgrade those rows in place, but only while
-- the rule is still the one shipped before, and only the texts that still have
-- their shipped value, so policies an admin edited are left alone.
UPDATE compliance_policies SET
  name = CASE WHEN name = 'UNECE R155 Cybersecurity'
    THEN 'UNECE R155 Scope Tagging' ELSE name END,
  description = CASE WHEN description = 'Verify vehicle data pipelines meet UNECE WP.29 R155 cybersecurity management system requirements'
    THEN 'Verify connected and autonomous vehicle data products are tagged as in UNECE R155 CSMS scope' ELSE description END,
  failure_message = CASE WHEN failure_message = 'Vehicle data pipeline lacks cybersecurity controls. UNECE R155 requires documented threat analysis and risk assessment (TARA) for all vehicle data interfaces.'
    THEN 'Connected or autonomous vehicle data product is not in R155 scope. UNECE R155 requires threat analysis and risk assessment (TARA) for all vehicle data interfaces.' ELSE failure_message END,
  rule = 'MATCH (p:data_product) WHERE p.domain IN [''Connected Vehicles'', ''Autonomous Driving''] ASSERT HAS_TAG(''r155-in-scope'')',
  updated_at = NOW()
WHERE id = '01100001-0004-4000-8000-000000000001'
  AND rule = 'MATCH (d:DataPipeline) WHERE d.domain IN [''Connected Vehicles'', ''Autonomous Driving''] ASSERT d.has_tara = true AND d.encryption_in_transit = true';

UPDATE compliance_policies SET
  name = CASE WHEN name = 'IATF 16949 PPAP Compliance'
    THEN 'Supplier and BOM Contracts Active' ELSE name END,
  description = CASE WHEN description = 'Ensure all production parts have approved PPAP submissions at the required level'
    THEN 'Ensure supplier and BOM data contracts are active before series production' ELSE description END,
  failure_message = CASE WHEN failure_message = 'Part is in production without approved PPAP. IATF 16949 Section 8.3.4.4 requires PPAP approval before production shipment. Interim approval requires documented containment plan.'
    THEN 'Supplier or BOM data contract is not active. IATF 16949 Section 8.3.4.4 requires approved PPAP data before production shipment.' ELSE failure_message END,
  rule = 'MATCH (c:data_contract) WHERE c.name CONTAINS ''Supplier'' OR c.name CONTAINS ''BOM'' ASSERT c.status = ''active''',
  updated_at = NOW()
WHERE id = '01100002-0004-4000-8000-000000000002'
  AND rule = 'MATCH (p:Part) WHERE p.production_status = ''active'' ASSERT p.ppap_status IN [''approved'', ''interim_approved'']';

UPDATE compliance_policies SET
  name = CASE WHEN name = 'GDPR Vehicle Data Privacy'
    THEN 'Connected Services in R155 Scope' ELSE name END,
  description = CASE WHEN description = 'Verify that vehicle telematics data containing PII is processed in compliance with GDPR/CCPA'
    THEN 'Verify connected-services data products are tagged as in R155 scope (cybersecurity and privacy controls)' ELSE description END,
  failure_message = CASE WHEN failure_message = 'Telematics dataset contains PII without proper consent tracking or anonymization. Vehicle location traces, driving behavior, and diagnostic data linked to VIN require explicit consent or pseudonymization.'
    THEN 'Connected-services data product is not in R155 scope. Vehicle location traces and driving behavior linked to a VIN are personal data and need documented controls under GDPR/CCPA.' ELSE failure_message END,
  rule = 'MATCH (p:data_product) WHERE HAS_TAG(''connected-services'') ASSERT HAS_TAG(''r155-in-scope'')',
  updated_at = NOW()
WHERE id = '01100003-0004-4000-8000-000000000003'
  AND rule = 'MATCH (d:Dataset) WHERE d.contains_vehicle_pii = true ASSERT d.consent_mechanism IS NOT NULL AND d.retention_days <= 730';

UPDATE compliance_policies SET
  name = CASE WHEN name = 'ISO 26262 Data Integrity'
    THEN 'ISO 26262 ASIL Classification' ELSE name END,
  description = CASE WHEN description = 'Ensure ADAS training and validation datasets meet ISO 26262 functional safety data integrity requirements'
    THEN 'Ensure autonomous driving data products carry an ISO 26262 ASIL classification' ELSE description END,
  failure_message = CASE WHEN failure_message = 'ADAS dataset lacks functional safety traceability. ISO 26262 Part 8 requires documented data management plans, integrity checks, and traceability for safety-relevant data used in ASIL-rated systems.'
    THEN 'Autonomous driving data product has no ASIL classification. ISO 26262 Part 8 requires functional safety classification and traceability for ADAS training and validation data.' ELSE failure_message END,
  rule = 'MATCH (p:data_product) WHERE p.domain = ''Autonomous Driving'' ASSERT HAS_TAG(''asil-d'') OR HAS_TAG(''asil-b'')',
  updated_at = NOW()
WHERE id = '01100004-0004-4000-8000-000000000004'
  AND rule = 'MATCH (d:Dataset) WHERE d.domain = ''Autonomous Driving'' AND d.safety_relevant = true ASSERT d.asil_rating IS NOT NULL AND d.integrity_checksum IS NOT NULL';



-- ============================================================================
-- 7. NOTIFICATIONS (AUTO-specific)
-- ============================================================================

INSERT INTO notifications (id, type, title, subtitle, description, created_at, read, can_delete, recipient) VALUES
('01000001-0004-4000-8000-000000000001', 'error', 'OTA Campaign Failure Spike', 'Model X 2025 - ECU FW 4.2.1', 'OTA update campaign for infotainment ECU firmware 4.2.1 has 23% failure rate across Model X fleet (expected <2%). Root cause: insufficient flash memory on early production units. Campaign paused pending engineering review.', NOW() - INTERVAL '3 hours', false, false, NULL),
('01000002-0004-4000-8000-000000000002', 'warning', 'Supplier PPAP Overdue', '4 Critical Path Suppliers', 'PPAP submissions overdue for 4 Tier-1 suppliers on the Model Z launch program. Affected parts: front camera module, battery management ECU, steering rack sensor, and brake-by-wire actuator. SOP at risk if not resolved within 30 days.', NOW() - INTERVAL '1 day', false, true, NULL),
('01000003-0004-4000-8000-000000000003', 'success', 'ADAS Validation Milestone', 'Level 3 Highway Pilot', 'Perception model v7.2 achieved 99.97% object detection recall on highway validation dataset (12M frames). Meets ISO 21448 SOTIF acceptance criteria for Level 3 highway pilot feature release.', NOW() - INTERVAL '2 days', true, true, NULL),
('01000004-0004-4000-8000-000000000004', 'info', 'Warranty Trend Alert', 'Transmission Control Module', 'Early warning system detected 3.2x warranty claim spike for transmission control module (TCM) failure code P0700 across Model Y 2024 vehicles manufactured at Plant B during weeks 12-18. 847 vehicles potentially affected.', NOW() - INTERVAL '4 days', false, true, NULL)

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 8. METADATA (Notes, Links)
-- ============================================================================

-- Rich Text Notes (type=016)
INSERT INTO rich_text_metadata (id, entity_id, entity_type, title, short_description, content_markdown, is_shared, level, inheritable, created_by, created_at, updated_at) VALUES
('01600001-0004-4000-8000-000000000001', '00700001-0004-4000-8000-000000000001', 'data_product', 'Overview', 'Fleet-wide vehicle health and driving analytics.', E'# Connected Vehicle Analytics v1\n\nFleet-wide vehicle health analytics, driving behavior insights, and OTA campaign\nperformance tracking from telematics data across the global connected fleet.\n\n## Data Pipeline\n- CAN bus signal ingestion via MQTT/Kafka (100K+ vehicles)\n- DTC event processing with freeze-frame correlation\n- Driving behavior scoring using accelerometer data\n- OTA update status tracking and rollback monitoring\n\n## Key Outputs\n- Predictive maintenance alerts (battery, brakes, HVAC)\n- Usage-based insurance risk scores\n- Fleet-wide DTC trend analysis\n- OTA campaign success rate monitoring', false, 50, true, 'system@demo', NOW(), NOW()),
('01600002-0004-4000-8000-000000000002', '00700002-0004-4000-8000-000000000002', 'data_product', 'Overview', 'Petabyte-scale sensor data for AD model training.', E'# ADAS Training Data Pipeline v1\n\nCurates, labels, and serves petabyte-scale multi-modal sensor data for autonomous driving\nperception model training and validation per ISO 21448 (SOTIF).\n\n## Data Processing\n- Camera (30fps), LiDAR (10Hz), radar (20Hz) synchronization\n- Automated PII anonymization (faces, license plates)\n- Active learning-based scenario mining for corner cases\n- Ground truth annotation pipeline (~500 frames/day/labeler)\n\n## Validation Support\n- Scenario-based testing per ISO 21448 SOTIF\n- ODD coverage tracking and gap analysis\n- Simulation replay with recorded sensor data\n- Regression testing across model versions', false, 50, true, 'system@demo', NOW(), NOW()),
('01600003-0004-4000-8000-000000000003', '00700003-0004-4000-8000-000000000003', 'data_product', 'Overview', 'Unified supplier quality metrics and scorecards.', E'# Supplier Quality Scorecard v1\n\nAggregated supplier quality metrics combining PPM rates, PPAP status, 8D closure\nperformance, and incoming inspection results into a unified scorecard.\n\n## Scorecard Dimensions\n- Quality: PPM (parts per million defective)\n- Delivery: On-time delivery rate, premium freight incidents\n- PPAP: Submission timeliness, first-pass approval rate\n- Responsiveness: 8D closure time, containment effectiveness\n\n## Business Integration\n- Monthly supplier business reviews\n- New program nomination and award decisions\n- Risk-based audit scheduling (VDA 6.3)\n- Supplier development program prioritization', false, 50, true, 'system@demo', NOW(), NOW()),
('01600004-0004-4000-8000-000000000004', '00700004-0004-4000-8000-000000000004', 'data_product', 'Overview', 'Warranty cost analytics and field failure detection.', E'# Warranty Analytics Platform v1\n\nEarly warning analytics for detecting warranty cost spikes, identifying emerging field\nfailure patterns, and optimizing recall campaign scope.\n\n## Analytics Capabilities\n- Cost-per-vehicle (CPV) trending by model/plant/supplier\n- Field failure pattern detection using NLP on technician notes\n- Telematics-warranty correlation for proactive identification\n- Recall scope optimization with VIN-level targeting\n\n## Early Warning System\n- Statistical process control on claim rates by failure code\n- Automatic alerts when CPV exceeds threshold by 2 sigma\n- Comparative analysis across manufacturing plants\n- 12-month rolling trend forecasting', false, 50, true, 'system@demo', NOW(), NOW()),
('01600005-0004-4000-8000-000000000005', '00700005-0004-4000-8000-000000000005', 'data_product', 'Overview', 'Unified vehicle configuration and BOM intelligence.', E'# Vehicle Configuration Intelligence v1\n\nUnified view of vehicle configurations (as-planned, as-built, as-maintained) with full\nBOM resolution and option compatibility rules across all model lines.\n\n## Configuration Views\n- As-Planned: 150% BOM with option constraint rules\n- As-Built: Actual vehicle build record from MES\n- As-Maintained: Service history and replaced parts\n\n## Use Cases\n- Build-to-order feasibility checking\n- Engineering change impact analysis\n- Aftersales parts catalog enrichment\n- Variant cost analysis and complexity reduction', false, 50, true, 'system@demo', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;

-- Link Metadata (type=017)
INSERT INTO link_metadata (id, entity_id, entity_type, title, short_description, url, is_shared, level, inheritable, created_by, created_at, updated_at) VALUES
('01700001-0004-4000-8000-000000000001', '00700001-0004-4000-8000-000000000001', 'data_product', 'Fleet Health Dashboard', 'Real-time fleet monitoring and alerts.', 'https://bi.oem.com/dashboards/fleet-health-v1', false, 50, true, 'system@demo', NOW(), NOW()),
('01700002-0004-4000-8000-000000000002', '00700001-0004-4000-8000-000000000001', 'data_product', 'Runbook', 'Telematics pipeline operations.', 'https://runbooks.oem.com/cv/telematics-pipeline-v1', false, 50, true, 'system@demo', NOW(), NOW()),
('01700003-0004-4000-8000-000000000003', '00700002-0004-4000-8000-000000000002', 'data_product', 'Annotation Guidelines', 'Ground truth labeling standards.', 'https://docs.oem.com/adas/annotation-guidelines-v3', false, 50, true, 'system@demo', NOW(), NOW()),
('01700004-0004-4000-8000-000000000004', '00700002-0004-4000-8000-000000000002', 'data_product', 'SOTIF Evidence Tracker', 'ISO 21448 validation coverage.', 'https://wiki.oem.com/adas/sotif-evidence-tracker', false, 50, true, 'system@demo', NOW(), NOW()),
('01700005-0004-4000-8000-000000000005', '00700003-0004-4000-8000-000000000003', 'data_product', 'Supplier Portal', 'Supplier self-service scorecard access.', 'https://suppliers.oem.com/quality/scorecard', false, 50, true, 'system@demo', NOW(), NOW()),
('01700006-0004-4000-8000-000000000006', '00700003-0004-4000-8000-000000000003', 'data_product', 'VDA 6.3 Audit Schedule', 'Upcoming supplier audit plan.', 'https://wiki.oem.com/supply-chain/vda-audit-schedule', false, 50, true, 'system@demo', NOW(), NOW()),
('01700007-0004-4000-8000-000000000007', '00700004-0004-4000-8000-000000000004', 'data_product', 'Early Warning Dashboard', 'Warranty trend alerts and CPV tracking.', 'https://bi.oem.com/dashboards/warranty-early-warning', false, 50, true, 'system@demo', NOW(), NOW()),
('01700008-0004-4000-8000-000000000008', '00700004-0004-4000-8000-000000000004', 'data_product', 'Recall Scope Analyzer', 'VIN-level recall targeting tool.', 'https://tools.oem.com/warranty/recall-scope-analyzer', false, 50, true, 'system@demo', NOW(), NOW()),
('01700009-0004-4000-8000-000000000009', '00700005-0004-4000-8000-000000000005', 'data_product', 'BOM Explorer', 'Interactive BOM navigation and search.', 'https://tools.oem.com/engineering/bom-explorer', false, 50, true, 'system@demo', NOW(), NOW()),
('0170000a-0004-4000-8000-000000000010', '00700005-0004-4000-8000-000000000005', 'data_product', 'ECO Impact Dashboard', 'Engineering change impact visualization.', 'https://bi.oem.com/dashboards/eco-impact-analysis', false, 50, true, 'system@demo', NOW(), NOW())

ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 9. BUSINESS ROLES (AUTO-specific, type=0f0)
-- ============================================================================

INSERT INTO business_roles (id, name, description, category, is_system, is_approver, status, created_by, created_at, updated_at) VALUES
('0f000001-0004-4000-8000-000000000001', 'Vehicle Program Manager',     'Owns end-to-end vehicle program data governance and milestone gates.',                                'business',    false, true,  'active', 'system@demo', NOW(), NOW()),
('0f000002-0004-4000-8000-000000000002', 'Functional Safety Manager',   'Accountable for ISO 26262 functional safety compliance for ADAS / autonomous systems.',               'governance',  false, true,  'active', 'system@demo', NOW(), NOW()),
('0f000003-0004-4000-8000-000000000003', 'Cybersecurity Officer',       'Owns UNECE R155/R156 vehicle cybersecurity management.',                                               'governance',  false, true,  'active', 'system@demo', NOW(), NOW()),
('0f000004-0004-4000-8000-000000000004', 'Quality Engineer (PPAP)',     'Manages IATF 16949 PPAP submissions for production parts approval.',                                   'governance',  false, true,  'active', 'system@demo', NOW(), NOW()),
('0f000005-0004-4000-8000-000000000005', 'Connected Services Lead',     'Owns connected vehicle telematics, OTA orchestration, and customer data privacy.',                     'business',    false, false, 'active', 'system@demo', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 10. DELIVERY METHODS (AUTO-specific, type=0f4)
-- ============================================================================

INSERT INTO delivery_methods (id, name, description, category, is_system, status, created_by, created_at, updated_at) VALUES
('0f400001-0004-4000-8000-000000000001', 'CAN Bus Telemetry',  'In-vehicle CAN/CAN-FD signals streamed via telematics control unit.',                            'streaming', false, 'active', 'system@demo', NOW(), NOW()),
('0f400002-0004-4000-8000-000000000002', 'OTA Update Channel', 'Delivers software/data assets to fleet vehicles via secure OTA.',                                 'endpoint',  false, 'active', 'system@demo', NOW(), NOW()),
('0f400003-0004-4000-8000-000000000003', 'Tier-N EDI Feed',    'Receives parts and shipment data from Tier-1/2/N suppliers via EDI / API.',                       'access',    false, 'active', 'system@demo', NOW(), NOW()),
('0f400004-0004-4000-8000-000000000004', 'Dealer Service API', 'Surfaces vehicle history and warranty data to dealer service systems.',                           'endpoint',  false, 'active', 'system@demo', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 11. VERTICAL ASSET TYPES (AUTO-specific, is_system=false)
-- ============================================================================

INSERT INTO asset_types (id, name, description, category, icon, required_fields, optional_fields, is_system, status, created_by, created_at, updated_at) VALUES
('0f200101-0004-4000-8000-000000000001', 'Vehicle Fleet',     'Logical grouping of connected vehicles (model line, region, MY).',          'data', 'truck',     NULL, NULL, false, 'active', 'system@demo', NOW(), NOW()),
('0f200102-0004-4000-8000-000000000002', 'ECU Software',      'Electronic Control Unit firmware/software image with version metadata.',    'data', 'cpu',       NULL, NULL, false, 'active', 'system@demo', NOW(), NOW()),
('0f200103-0004-4000-8000-000000000003', 'Warranty Claim',    'Individual warranty claim record with VIN, parts, and labour codes.',       'data', 'wrench',    NULL, NULL, false, 'active', 'system@demo', NOW(), NOW()),
('0f200104-0004-4000-8000-000000000004', 'PPAP Submission',   'Production Part Approval Process submission package (Level 1-5).',          'data', 'check-circle',NULL, NULL, false, 'active', 'system@demo', NOW(), NOW())
ON CONFLICT (name) DO NOTHING;


-- ============================================================================
-- 12. TAG NAMESPACES + TAGS (AUTO governance vocabulary)
-- ============================================================================

INSERT INTO tag_namespaces (id, name, description, created_by, created_at, updated_at) VALUES
('02601001-0004-4000-8000-000000000001', 'auto-safety',      'Functional safety classification (ISO 26262 ASIL).',          'system@demo', NOW(), NOW()),
('02601002-0004-4000-8000-000000000002', 'auto-cybersec',    'Vehicle cybersecurity (UNECE R155, ISO/SAE 21434).',          'system@demo', NOW(), NOW()),
('02601003-0004-4000-8000-000000000003', 'auto-program',     'Vehicle program / lifecycle stage classification.',           'system@demo', NOW(), NOW())
ON CONFLICT (name) DO NOTHING;

INSERT INTO tags (id, name, description, possible_values, status, version, namespace_id, parent_id, created_by, created_at, updated_at) VALUES
-- Functional safety (ASIL)
('02700101-0004-4000-8000-000000000001', 'asil-d',         'ASIL-D classification — highest functional safety integrity.',  NULL, 'active', 'v1.0', '02601001-0004-4000-8000-000000000001', NULL, 'system@demo', NOW(), NOW()),
('02700102-0004-4000-8000-000000000002', 'asil-b',         'ASIL-B classification — moderate functional safety integrity.', NULL, 'active', 'v1.0', '02601001-0004-4000-8000-000000000001', NULL, 'system@demo', NOW(), NOW()),
('02700103-0004-4000-8000-000000000003', 'qm-rated',       'Quality-managed (no ASIL).',                                     NULL, 'active', 'v1.0', '02601001-0004-4000-8000-000000000001', NULL, 'system@demo', NOW(), NOW()),
-- Cybersecurity
('02700104-0004-4000-8000-000000000004', 'r155-in-scope',  'In scope for UNECE R155 CSMS.',                                  NULL, 'active', 'v1.0', '02601002-0004-4000-8000-000000000002', NULL, 'system@demo', NOW(), NOW()),
('02700105-0004-4000-8000-000000000005', 'iso-21434',      'Subject to ISO/SAE 21434 cybersecurity engineering.',            NULL, 'active', 'v1.0', '02601002-0004-4000-8000-000000000002', NULL, 'system@demo', NOW(), NOW()),
-- Program lifecycle
('02700106-0004-4000-8000-000000000006', 'series-production','Vehicle in series production.',                                NULL, 'active', 'v1.0', '02601003-0004-4000-8000-000000000003', NULL, 'system@demo', NOW(), NOW()),
('02700107-0004-4000-8000-000000000007', 'pre-series',     'Pre-series / engineering build vehicles.',                       NULL, 'active', 'v1.0', '02601003-0004-4000-8000-000000000003', NULL, 'system@demo', NOW(), NOW()),
('02700108-0004-4000-8000-000000000008', 'connected-services','Subject to connected services privacy and consent flows.',     NULL, 'active', 'v1.0', '02601003-0004-4000-8000-000000000003', NULL, 'system@demo', NOW(), NOW())
ON CONFLICT DO NOTHING;

INSERT INTO tag_namespace_permissions (id, namespace_id, group_id, access_level, created_by, created_at, updated_at) VALUES
('02800101-0004-4000-8000-000000000001', '02601001-0004-4000-8000-000000000001', 'safety-team',          'admin',     'system@demo', NOW(), NOW()),
('02800102-0004-4000-8000-000000000002', '02601002-0004-4000-8000-000000000002', 'cybersec-team',        'admin',     'system@demo', NOW(), NOW()),
('02800103-0004-4000-8000-000000000003', '02601003-0004-4000-8000-000000000003', 'program-management',   'admin',     'system@demo', NOW(), NOW()),
('02800104-0004-4000-8000-000000000004', '02601001-0004-4000-8000-000000000001', 'engineering',          'read_only', 'system@demo', NOW(), NOW())
ON CONFLICT (namespace_id, group_id) DO NOTHING;


-- ============================================================================
-- 13. RDF TRIPLES — AUTO concept graph (type=020)
-- ============================================================================

INSERT INTO rdf_triples (id, subject_uri, predicate_uri, object_value, object_is_uri, context_name, source_type, source_identifier, created_by, created_at) VALUES
('02000101-0004-4000-8000-000000000001', 'http://demo.ontos.app/auto#Vehicle',          'http://www.w3.org/1999/02/22-rdf-syntax-ns#type',  'http://www.w3.org/2004/02/skos/core#Concept', true,  'urn:demo', 'demo', 'demo_data_auto.sql', 'system@demo', NOW()),
('02000102-0004-4000-8000-000000000002', 'http://demo.ontos.app/auto#Vehicle',          'http://www.w3.org/2000/01/rdf-schema#label',       'Vehicle',                                       false, 'urn:demo', 'demo', 'demo_data_auto.sql', 'system@demo', NOW()),
('02000103-0004-4000-8000-000000000003', 'http://demo.ontos.app/auto#ECU',              'http://www.w3.org/1999/02/22-rdf-syntax-ns#type',  'http://www.w3.org/2004/02/skos/core#Concept', true,  'urn:demo', 'demo', 'demo_data_auto.sql', 'system@demo', NOW()),
('02000104-0004-4000-8000-000000000004', 'http://demo.ontos.app/auto#ECU',              'http://www.w3.org/2000/01/rdf-schema#label',       'Electronic Control Unit',                       false, 'urn:demo', 'demo', 'demo_data_auto.sql', 'system@demo', NOW()),
('02000105-0004-4000-8000-000000000005', 'http://demo.ontos.app/auto#OTAUpdate',        'http://www.w3.org/1999/02/22-rdf-syntax-ns#type',  'http://www.w3.org/2004/02/skos/core#Concept', true,  'urn:demo', 'demo', 'demo_data_auto.sql', 'system@demo', NOW()),
('02000106-0004-4000-8000-000000000006', 'http://demo.ontos.app/auto#OTAUpdate',        'http://www.w3.org/2000/01/rdf-schema#label',       'Over-the-Air Update',                           false, 'urn:demo', 'demo', 'demo_data_auto.sql', 'system@demo', NOW()),
('02000107-0004-4000-8000-000000000007', 'http://demo.ontos.app/auto#WarrantyClaim',    'http://www.w3.org/1999/02/22-rdf-syntax-ns#type',  'http://www.w3.org/2004/02/skos/core#Concept', true,  'urn:demo', 'demo', 'demo_data_auto.sql', 'system@demo', NOW()),
('02000108-0004-4000-8000-000000000008', 'http://demo.ontos.app/auto#WarrantyClaim',    'http://www.w3.org/2000/01/rdf-schema#label',       'Warranty Claim',                                false, 'urn:demo', 'demo', 'demo_data_auto.sql', 'system@demo', NOW()),
('02000109-0004-4000-8000-000000000009', 'http://demo.ontos.app/auto#ADASScenario',     'http://www.w3.org/1999/02/22-rdf-syntax-ns#type',  'http://www.w3.org/2004/02/skos/core#Concept', true,  'urn:demo', 'demo', 'demo_data_auto.sql', 'system@demo', NOW()),
('0200010a-0004-4000-8000-000000000010', 'http://demo.ontos.app/auto#ADASScenario',     'http://www.w3.org/2000/01/rdf-schema#label',       'ADAS Scenario',                                 false, 'urn:demo', 'demo', 'demo_data_auto.sql', 'system@demo', NOW()),
('0200010b-0004-4000-8000-000000000011', 'http://demo.ontos.app/auto#Recall',           'http://www.w3.org/1999/02/22-rdf-syntax-ns#type',  'http://www.w3.org/2004/02/skos/core#Concept', true,  'urn:demo', 'demo', 'demo_data_auto.sql', 'system@demo', NOW()),
('0200010c-0004-4000-8000-000000000012', 'http://demo.ontos.app/auto#Recall',           'http://www.w3.org/2000/01/rdf-schema#label',       'Recall Campaign',                               false, 'urn:demo', 'demo', 'demo_data_auto.sql', 'system@demo', NOW()),
('0200010d-0004-4000-8000-000000000013', 'http://demo.ontos.app/auto#Supplier',         'http://www.w3.org/1999/02/22-rdf-syntax-ns#type',  'http://www.w3.org/2004/02/skos/core#Concept', true,  'urn:demo', 'demo', 'demo_data_auto.sql', 'system@demo', NOW()),
('0200010e-0004-4000-8000-000000000014', 'http://demo.ontos.app/auto#Supplier',         'http://www.w3.org/2000/01/rdf-schema#label',       'Supplier',                                      false, 'urn:demo', 'demo', 'demo_data_auto.sql', 'system@demo', NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 14. ENTITY SEMANTIC LINKS (type=015)
-- ============================================================================

INSERT INTO entity_semantic_links (id, entity_id, entity_type, iri, label, created_by, created_at) VALUES
('01500101-0004-4000-8000-000000000001', '00700001-0004-4000-8000-000000000001', 'data_product', 'http://demo.ontos.app/auto#Vehicle',       'Vehicle',                  'system@demo', NOW()),
('01500102-0004-4000-8000-000000000002', '00700001-0004-4000-8000-000000000001', 'data_product', 'http://demo.ontos.app/auto#ECU',           'Electronic Control Unit',  'system@demo', NOW()),
('01500103-0004-4000-8000-000000000003', '00700002-0004-4000-8000-000000000002', 'data_product', 'http://demo.ontos.app/auto#ADASScenario',  'ADAS Scenario',            'system@demo', NOW()),
('01500104-0004-4000-8000-000000000004', '00700003-0004-4000-8000-000000000003', 'data_product', 'http://demo.ontos.app/auto#Supplier',      'Supplier',                 'system@demo', NOW()),
('01500105-0004-4000-8000-000000000005', '00700004-0004-4000-8000-000000000004', 'data_product', 'http://demo.ontos.app/auto#WarrantyClaim', 'Warranty Claim',           'system@demo', NOW()),
('01500106-0004-4000-8000-000000000006', '00700005-0004-4000-8000-000000000005', 'data_product', 'http://demo.ontos.app/auto#OTAUpdate',     'Over-the-Air Update',      'system@demo', NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 15. ASSETS — AUTO catalog objects (type=0f3)
-- ============================================================================

INSERT INTO assets (id, name, description, asset_type_id, platform, location, properties, status, created_by, created_at, updated_at) VALUES
('0f300101-0004-4000-8000-000000000001',
 'fleet.evx-2026.eu',
 'EVX-2026 European fleet (~120,000 vehicles).',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Vehicle Fleet' LIMIT 1), '0f200101-0004-4000-8000-000000000001'), 'Connected Cloud', 'fleet://evx-2026/eu',
 '{"model": "EVX-2026", "region": "EU", "vehicle_count": 120000, "model_year": 2026}',
 'active', 'system@demo', NOW(), NOW()),
('0f300102-0004-4000-8000-000000000002',
 'ecu.adas.cam_perception.v4.2.1',
 'ADAS camera perception ECU firmware v4.2.1 — supports L2+ assist.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'ECU Software' LIMIT 1), '0f200102-0004-4000-8000-000000000002'), 'OTA Backend', 'ecu://adas/cam_perception/4.2.1',
 '{"ecu_id": "cam_perception", "version": "4.2.1", "asil": "ASIL-D", "release_date": "2026-04-12"}',
 'active', 'system@demo', NOW(), NOW()),
('0f300103-0004-4000-8000-000000000003',
 'lakehouse.auto.telemetry.can_signals',
 'CAN bus signal telemetry from connected vehicles (resampled to 1Hz curated grid).',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Table' LIMIT 1), '0f200001-0000-4000-8000-000000000001'), 'Databricks', 'lakehouse.auto.telemetry.can_signals',
 '{"catalog": "lakehouse", "schema": "auto_telemetry", "table_name": "can_signals", "row_count": 4500000000, "format": "delta"}',
 'active', 'system@demo', NOW(), NOW()),
('0f300104-0004-4000-8000-000000000004',
 'kafka.fleet.events.diagnostic_trouble_codes',
 'Real-time DTC stream from on-vehicle diagnostics.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Stream' LIMIT 1), '0f200001-0000-4000-8000-000000000001'), 'Kafka', 'kafka://broker.fleet:9093/events.dtc',
 '{"topic": "events.dtc", "throughput_msgs_per_sec": 9000}',
 'active', 'system@demo', NOW(), NOW()),
('0f300105-0004-4000-8000-000000000005',
 'WC-2026-EU-89432',
 'Warranty claim WC-2026-EU-89432 — replacement of suspect HV battery module pack.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Warranty Claim' LIMIT 1), '0f200103-0004-4000-8000-000000000003'), 'Dealer Portal', 'warranty://claims/WC-2026-EU-89432',
 '{"vin_prefix": "WBA****", "claim_amount_eur": 4500, "labor_hours": 8.5, "status": "approved"}',
 'active', 'system@demo', NOW(), NOW()),
('0f300106-0004-4000-8000-000000000006',
 'PPAP-2026-04-CRANK-EVX',
 'PPAP Level 3 submission for EVX-2026 crankshaft assembly (Tier-1 supplier ABC).',
 COALESCE((SELECT id FROM asset_types WHERE name = 'PPAP Submission' LIMIT 1), '0f200104-0004-4000-8000-000000000004'), 'Quality Portal', 'ppap://submissions/2026-04-CRANK-EVX',
 '{"ppap_level": 3, "supplier": "ABC", "part_number": "CRANK-EVX-001", "status": "approved"}',
 'active', 'system@demo', NOW(), NOW()),
('0f300107-0004-4000-8000-000000000007',
 'Recall Risk Dashboard',
 'Field failure trends, claim clusters, and recall risk indicators by VIN cohort.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Dashboard' LIMIT 1), '0f200002-0000-4000-8000-000000000002'), 'Databricks', 'https://bi.oem.com/dashboards/recall-risk-v1',
 '{"refresh_schedule": "daily", "audience": "quality-recall-board"}',
 'active', 'system@demo', NOW(), NOW()),
('0f300108-0004-4000-8000-000000000008',
 'lakehouse.auto.supply.tier_n_inventory',
 'Tier-1 to Tier-N supplier inventory and shipment status.',
 COALESCE((SELECT id FROM asset_types WHERE name = 'Table' LIMIT 1), '0f200001-0000-4000-8000-000000000001'), 'Databricks', 'lakehouse.auto.supply.tier_n_inventory',
 '{"catalog": "lakehouse", "schema": "auto_supply", "table_name": "tier_n_inventory", "row_count": 280000, "format": "delta"}',
 'active', 'system@demo', NOW(), NOW()),
('0f520103-0004-4000-8000-000000000003', 'vin',           'Vehicle Identification Number',                  (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.auto.telemetry.can_signals.vin', '{"data_type": "STRING",        "nullable": false}',     'active', 'system@demo', NOW(), NOW()),
('0f520104-0004-4000-8000-000000000004', 'trip_id',       'Unique trip session identifier',                  (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.auto.telemetry.can_signals.trip_id', '{"data_type": "STRING",        "nullable": false, "is_primary_key": true}',     'active', 'system@demo', NOW(), NOW()),
('0f520105-0004-4000-8000-000000000005', 'signal_name',   'CAN signal name per DBC definition',              (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.auto.telemetry.can_signals.signal_name', '{"data_type": "STRING",        "nullable": false}',            'active', 'system@demo', NOW(), NOW()),
('0f520106-0004-4000-8000-000000000006', 'signal_value',  'Decoded physical signal value',                   (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.auto.telemetry.can_signals.signal_value', '{"data_type": "DECIMAL(18,6)", "nullable": false}',            'active', 'system@demo', NOW(), NOW()),
('0f520107-0004-4000-8000-000000000007', 'timestamp_utc', 'Signal timestamp (UTC, millisecond precision)',   (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.auto.telemetry.can_signals.timestamp_utc', '{"data_type": "TIMESTAMP",     "nullable": false, "partition_key": true}','active', 'system@demo', NOW(), NOW()),
('0f520108-0004-4000-8000-000000000008', 'ecu_id',        'Source ECU identifier',                           (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.auto.telemetry.can_signals.ecu_id', '{"data_type": "STRING",        "nullable": false}',            'active', 'system@demo', NOW(), NOW()),
('0f520111-0004-4000-8000-000000000011', 'event_id',      'Unique DTC event identifier',                     (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Kafka',      'kafka.fleet.events.diagnostic_trouble_codes.event_id', '{"data_type": "STRING",     "nullable": false, "is_primary_key": true}',      'active', 'system@demo', NOW(), NOW()),
('0f520112-0004-4000-8000-000000000012', 'vin',           'Vehicle Identification Number',                   (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Kafka',      'kafka.fleet.events.diagnostic_trouble_codes.vin', '{"data_type": "STRING",     "nullable": false}',     'active', 'system@demo', NOW(), NOW()),
('0f520113-0004-4000-8000-000000000013', 'dtc_code',      'SAE J2012 diagnostic trouble code',               (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Kafka',      'kafka.fleet.events.diagnostic_trouble_codes.dtc_code', '{"data_type": "STRING",     "nullable": false}',            'active', 'system@demo', NOW(), NOW()),
('0f520114-0004-4000-8000-000000000014', 'severity',      'pending | confirmed | permanent',                  (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Kafka',      'kafka.fleet.events.diagnostic_trouble_codes.severity', '{"data_type": "STRING",     "nullable": false}',            'active', 'system@demo', NOW(), NOW()),
('0f520115-0004-4000-8000-000000000015', 'first_seen_ts', 'First occurrence timestamp (UTC)',                (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Kafka',      'kafka.fleet.events.diagnostic_trouble_codes.first_seen_ts','{"data_type": "TIMESTAMP","nullable": false}',            'active', 'system@demo', NOW(), NOW()),
('0f520121-0004-4000-8000-000000000021', 'part_number',     'OEM part number (PK)',                          (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.auto.supply.tier_n_inventory.part_number', '{"data_type": "STRING",  "nullable": false, "is_primary_key": true}',  'active', 'system@demo', NOW(), NOW()),
('0f520122-0004-4000-8000-000000000022', 'supplier_code',   'Supplier code (PK with part_number)',           (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.auto.supply.tier_n_inventory.supplier_code', '{"data_type": "STRING",  "nullable": false}',         'active', 'system@demo', NOW(), NOW()),
('0f520123-0004-4000-8000-000000000023', 'tier',            'Supplier tier (1=direct, 2/3=upstream)',         (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.auto.supply.tier_n_inventory.tier', '{"data_type": "INT",     "nullable": false}',         'active', 'system@demo', NOW(), NOW()),
('0f520124-0004-4000-8000-000000000024', 'on_hand_qty',     'Current on-hand quantity',                       (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.auto.supply.tier_n_inventory.on_hand_qty', '{"data_type": "INT",     "nullable": false}',         'active', 'system@demo', NOW(), NOW()),
('0f520125-0004-4000-8000-000000000025', 'last_shipment_ts','Last shipment timestamp (UTC)',                  (SELECT id FROM asset_types WHERE name = 'Column' LIMIT 1), 'Databricks', 'lakehouse.auto.supply.tier_n_inventory.last_shipment_ts', '{"data_type": "TIMESTAMP","nullable": true }',         'active', 'system@demo', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 15b. hasColumn RELATIONSHIPS (Auto)
-- ============================================================================
INSERT INTO entity_relationships (id, source_type, source_id, target_type, target_id, relationship_type, properties, created_by, created_at) VALUES
('0f620103-0004-4000-8000-000000000003', 'Table',  '0f300103-0004-4000-8000-000000000003', 'Column', '0f520103-0004-4000-8000-000000000003', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620104-0004-4000-8000-000000000004', 'Table',  '0f300103-0004-4000-8000-000000000003', 'Column', '0f520104-0004-4000-8000-000000000004', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620105-0004-4000-8000-000000000005', 'Table',  '0f300103-0004-4000-8000-000000000003', 'Column', '0f520105-0004-4000-8000-000000000005', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620106-0004-4000-8000-000000000006', 'Table',  '0f300103-0004-4000-8000-000000000003', 'Column', '0f520106-0004-4000-8000-000000000006', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620107-0004-4000-8000-000000000007', 'Table',  '0f300103-0004-4000-8000-000000000003', 'Column', '0f520107-0004-4000-8000-000000000007', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620108-0004-4000-8000-000000000008', 'Table',  '0f300103-0004-4000-8000-000000000003', 'Column', '0f520108-0004-4000-8000-000000000008', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620111-0004-4000-8000-000000000011', 'Stream', '0f300104-0004-4000-8000-000000000004', 'Column', '0f520111-0004-4000-8000-000000000011', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620112-0004-4000-8000-000000000012', 'Stream', '0f300104-0004-4000-8000-000000000004', 'Column', '0f520112-0004-4000-8000-000000000012', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620113-0004-4000-8000-000000000013', 'Stream', '0f300104-0004-4000-8000-000000000004', 'Column', '0f520113-0004-4000-8000-000000000013', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620114-0004-4000-8000-000000000014', 'Stream', '0f300104-0004-4000-8000-000000000004', 'Column', '0f520114-0004-4000-8000-000000000014', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620115-0004-4000-8000-000000000015', 'Stream', '0f300104-0004-4000-8000-000000000004', 'Column', '0f520115-0004-4000-8000-000000000015', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620121-0004-4000-8000-000000000021', 'Table',  '0f300108-0004-4000-8000-000000000008', 'Column', '0f520121-0004-4000-8000-000000000021', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620122-0004-4000-8000-000000000022', 'Table',  '0f300108-0004-4000-8000-000000000008', 'Column', '0f520122-0004-4000-8000-000000000022', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620123-0004-4000-8000-000000000023', 'Table',  '0f300108-0004-4000-8000-000000000008', 'Column', '0f520123-0004-4000-8000-000000000023', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620124-0004-4000-8000-000000000024', 'Table',  '0f300108-0004-4000-8000-000000000008', 'Column', '0f520124-0004-4000-8000-000000000024', 'hasColumn', NULL, 'system@demo', NOW()),
('0f620125-0004-4000-8000-000000000025', 'Table',  '0f300108-0004-4000-8000-000000000008', 'Column', '0f520125-0004-4000-8000-000000000025', 'hasColumn', NULL, 'system@demo', NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 16. ENTITY RELATIONSHIPS — AUTO lineage (type=0fa)
-- ============================================================================

INSERT INTO entity_relationships (id, source_type, source_id, target_type, target_id, relationship_type, created_by, created_at) VALUES
('0fa00101-0004-4000-8000-000000000001', 'data_product', '00700001-0004-4000-8000-000000000001', 'asset', '0f300103-0004-4000-8000-000000000003', 'derives_from', 'system@demo', NOW()),
('0fa00102-0004-4000-8000-000000000002', 'data_product', '00700001-0004-4000-8000-000000000001', 'asset', '0f300104-0004-4000-8000-000000000004', 'derives_from', 'system@demo', NOW()),
('0fa00103-0004-4000-8000-000000000003', 'data_product', '00700002-0004-4000-8000-000000000002', 'asset', '0f300102-0004-4000-8000-000000000002', 'consumes',     'system@demo', NOW()),
('0fa00104-0004-4000-8000-000000000004', 'data_product', '00700003-0004-4000-8000-000000000003', 'asset', '0f300108-0004-4000-8000-000000000008', 'derives_from', 'system@demo', NOW()),
('0fa00105-0004-4000-8000-000000000005', 'data_product', '00700003-0004-4000-8000-000000000003', 'asset', '0f300106-0004-4000-8000-000000000006', 'consumes',     'system@demo', NOW()),
('0fa00106-0004-4000-8000-000000000006', 'data_product', '00700004-0004-4000-8000-000000000004', 'asset', '0f300105-0004-4000-8000-000000000005', 'derives_from', 'system@demo', NOW()),
('0fa00107-0004-4000-8000-000000000007', 'data_product', '00700004-0004-4000-8000-000000000004', 'asset', '0f300107-0004-4000-8000-000000000007', 'produces',     'system@demo', NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 17. ENTITY TAG ASSOCIATIONS (AUTO, type=029)
-- ============================================================================

INSERT INTO entity_tag_associations (id, tag_id, entity_id, entity_type, assigned_value, assigned_by, assigned_at) VALUES
('02900101-0004-4000-8000-000000000001', '02700106-0004-4000-8000-000000000006', '00700001-0004-4000-8000-000000000001', 'data_product', NULL, 'system@demo', NOW()),
('02900102-0004-4000-8000-000000000002', '02700108-0004-4000-8000-000000000008', '00700001-0004-4000-8000-000000000001', 'data_product', NULL, 'system@demo', NOW()),
('02900103-0004-4000-8000-000000000003', '02700101-0004-4000-8000-000000000001', '00700002-0004-4000-8000-000000000002', 'data_product', NULL, 'system@demo', NOW()),
('02900104-0004-4000-8000-000000000004', '02700105-0004-4000-8000-000000000005', '00700002-0004-4000-8000-000000000002', 'data_product', NULL, 'system@demo', NOW()),
('02900105-0004-4000-8000-000000000005', '02700106-0004-4000-8000-000000000006', '00700004-0004-4000-8000-000000000004', 'data_product', NULL, 'system@demo', NOW()),
('02900106-0004-4000-8000-000000000006', '02700104-0004-4000-8000-000000000004', '00700001-0004-4000-8000-000000000001', 'data_product', NULL, 'system@demo', NOW())
ON CONFLICT (tag_id, entity_id, entity_type) DO NOTHING;


-- ============================================================================
-- 18. PROCESS WORKFLOWS + STEPS (AUTO-specific)
-- ============================================================================

INSERT INTO process_workflows (id, name, description, trigger_config, scope_config, is_active, is_default, version, created_by, updated_by, created_at, updated_at) VALUES
('02a00101-0004-4000-8000-000000000001', 'OTA / Connected Services Release Gate',
 'Multi-stage approval gate before any connected-vehicle release: cybersecurity review, functional safety sign-off, program manager approval. Example only, inactive: activate it to make publishing wait until this workflow has succeeded for the current version of the product (issue #996).',
 '{"type": "before_publish", "entity_types": ["data_product"]}',
 '{"type": "domain", "ids": ["00000002-0004-4000-8000-000000000002"]}',
 false, true, 1, 'system@demo', 'system@demo', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;

INSERT INTO workflow_steps (id, workflow_id, step_id, name, step_type, config, on_pass, on_fail, "order", position, created_at, updated_at) VALUES
('02b00101-0004-4000-8000-000000000001', '02a00101-0004-4000-8000-000000000001', 'cybersec_review', 'Cybersecurity Officer Review',
 'approval',
 '{"approvers": "business:0f000003-0004-4000-8000-000000000003"}',
 'safety_review', NULL, 1, '{"x": 100, "y": 100}', NOW(), NOW()),
('02b00102-0004-4000-8000-000000000002', '02a00101-0004-4000-8000-000000000001', 'safety_review',   'Functional Safety Sign-off',
 'approval',
 '{"approvers": "business:0f000002-0004-4000-8000-000000000002"}',
 'pgm_approval', NULL, 2, '{"x": 300, "y": 100}', NOW(), NOW()),
('02b00103-0004-4000-8000-000000000003', '02a00101-0004-4000-8000-000000000001', 'pgm_approval',    'Program Manager Approval',
 'approval',
 '{"approvers": "business:0f000001-0004-4000-8000-000000000001"}',
 NULL, NULL, 3, '{"x": 500, "y": 100}', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;

-- The pre-publish gates ship inactive (#996), so loading a pack blocks no publication.
-- In installs that still hold a shipped gate (its shipped name, trigger and description,
-- still active), deactivate it, then add the note to the description of a shipped gate
-- that is inactive. A gate an admin renamed, re-triggered,
-- re-described, or re-activated after this change is left alone.
UPDATE process_workflows SET is_active = false
WHERE id = '02a00101-0004-4000-8000-000000000001'
  AND name = 'OTA / Connected Services Release Gate'
  AND trigger_config = '{"type": "before_publish", "entity_types": ["data_product"]}'
  AND description = 'Multi-stage approval gate before any connected-vehicle release: cybersecurity review, functional safety sign-off, program manager approval.'
  AND is_active = true;

UPDATE process_workflows SET description = 'Multi-stage approval gate before any connected-vehicle release: cybersecurity review, functional safety sign-off, program manager approval. Example only, inactive: activate it to make publishing wait until this workflow has succeeded for the current version of the product (issue #996).'
WHERE id = '02a00101-0004-4000-8000-000000000001'
  AND description = 'Multi-stage approval gate before any connected-vehicle release: cybersecurity review, functional safety sign-off, program manager approval.'
  AND is_active = false;


-- The before_publish trigger exists now (#996). Installs that hold a shipped gate with the
-- earlier note get the current one, and the shipped steps' links to steps that don't
-- exist ('approve', 'reject', 'block') are cleared, so an approval or a failed check ends
-- the run. A text or link an admin changed is left alone (a link to a step an admin
-- added under that id too), and so is an active gate's text. The gates stay inactive.
UPDATE process_workflows SET description = 'Multi-stage approval gate before any connected-vehicle release: cybersecurity review, functional safety sign-off, program manager approval. Example only, inactive: activate it to make publishing wait until this workflow has succeeded for the current version of the product (issue #996).'
WHERE id = '02a00101-0004-4000-8000-000000000001'
  AND description = 'Multi-stage approval gate before any connected-vehicle release: cybersecurity review, functional safety sign-off, program manager approval. Example only, inactive: the before_publish trigger it is written for does not exist yet (a blocking pre-publish gate is planned after signed manifests, issue #997), so the workflow never runs.'
  AND is_active = false;

UPDATE workflow_steps SET on_pass = NULL WHERE id IN ('02b00101-0004-4000-8000-000000000001', '02b00102-0004-4000-8000-000000000002', '02b00103-0004-4000-8000-000000000003') AND on_pass = 'approve'
  AND NOT EXISTS (SELECT 1 FROM workflow_steps AS target
    WHERE target.workflow_id = workflow_steps.workflow_id AND target.step_id = workflow_steps.on_pass);
UPDATE workflow_steps SET on_fail = NULL WHERE id IN ('02b00101-0004-4000-8000-000000000001', '02b00102-0004-4000-8000-000000000002', '02b00103-0004-4000-8000-000000000003') AND on_fail IN ('reject', 'block')
  AND NOT EXISTS (SELECT 1 FROM workflow_steps AS target
    WHERE target.workflow_id = workflow_steps.workflow_id AND target.step_id = workflow_steps.on_fail);

-- ============================================================================
-- 19. COMPLIANCE RUNS + RESULTS (AUTO)
-- ============================================================================

INSERT INTO compliance_runs (id, policy_id, status, started_at, finished_at, success_count, failure_count, score) VALUES
('01200101-0004-4000-8000-000000000001', '01100001-0004-4000-8000-000000000001', 'succeeded', NOW() - INTERVAL '6 days', NOW() - INTERVAL '6 days' + INTERVAL '11 minutes', 1, 1, 50),
('01200102-0004-4000-8000-000000000002', '01100002-0004-4000-8000-000000000002', 'succeeded', NOW() - INTERVAL '3 days', NOW() - INTERVAL '3 days' + INTERVAL '9 minutes', 1, 1, 50),
('01200103-0004-4000-8000-000000000003', '01100004-0004-4000-8000-000000000004', 'succeeded', NOW() - INTERVAL '1 days', NOW() - INTERVAL '1 days' + INTERVAL '5 minutes', 1, 0, 100)
ON CONFLICT (id) DO UPDATE SET status = EXCLUDED.status, success_count = EXCLUDED.success_count,
  failure_count = EXCLUDED.failure_count, score = EXCLUDED.score;

-- Sample results of a real run of each policy above. A load replaces the ones an earlier
-- version of this preset inserted for the same sample runs.
DELETE FROM compliance_results WHERE run_id IN ('01200101-0004-4000-8000-000000000001', '01200102-0004-4000-8000-000000000002', '01200103-0004-4000-8000-000000000003');

INSERT INTO compliance_results (id, run_id, object_type, object_id, object_name, passed, message, created_at) VALUES
('01300101-0004-4000-8000-000000000001', '01200101-0004-4000-8000-000000000001', 'data_product', '00700002-0004-4000-8000-000000000002', 'ADAS Training Data Pipeline v1', false, 'Assertion failed for data_product ADAS Training Data Pipeline v1', NOW() - INTERVAL '6 days'),
('01300102-0004-4000-8000-000000000002', '01200101-0004-4000-8000-000000000001', 'data_product', '00700001-0004-4000-8000-000000000001', 'Connected Vehicle Analytics v1', true, NULL, NOW() - INTERVAL '6 days'),
('01300103-0004-4000-8000-000000000003', '01200102-0004-4000-8000-000000000002', 'data_contract', '00400003-0004-4000-8000-000000000003', 'Supplier Quality Contract', true, NULL, NOW() - INTERVAL '3 days'),
('01300104-0004-4000-8000-000000000004', '01200102-0004-4000-8000-000000000002', 'data_contract', '00400005-0004-4000-8000-000000000005', 'Vehicle Configuration & BOM Contract', false, 'Assertion failed for data_contract Vehicle Configuration & BOM Contract', NOW() - INTERVAL '3 days'),
('01300105-0004-4000-8000-000000000005', '01200103-0004-4000-8000-000000000003', 'data_product', '00700002-0004-4000-8000-000000000002', 'ADAS Training Data Pipeline v1', true, NULL, NOW() - INTERVAL '1 days')
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 20. COST ITEMS (AUTO)
-- ============================================================================

INSERT INTO cost_items (id, entity_type, entity_id, title, description, cost_center, custom_center_name, amount_cents, currency, start_month, created_by, created_at, updated_at) VALUES
('01400101-0004-4000-8000-000000000001', 'data_product', '00700001-0004-4000-8000-000000000001', 'Telemetry Compute',     'Daily Databricks compute for CAN telemetry curation.',           'INFRASTRUCTURE', NULL, 7600000, 'USD', '2026-01-01', 'system@demo', NOW(), NOW()),
('01400102-0004-4000-8000-000000000002', 'data_product', '00700002-0004-4000-8000-000000000002', 'Sensor Storage',         'Petabyte-scale storage for ADAS sensor logs.',                  'INFRASTRUCTURE', NULL, 5300000, 'USD', '2026-01-01', 'system@demo', NOW(), NOW()),
('01400103-0004-4000-8000-000000000003', 'data_product', '00700003-0004-4000-8000-000000000003', 'Supplier Portal License','Annual supplier collaboration portal license.',                  'OTHER',          'Tools', 1100000, 'USD', '2026-01-01', 'system@demo', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 21. COMMENTS & RATINGS (AUTO)
-- ============================================================================

INSERT INTO comments (id, entity_type, entity_id, comment, comment_type, rating, status, created_by, created_at, updated_at) VALUES
('02c00101-0004-4000-8000-000000000001', 'data_product', '00700001-0004-4000-8000-000000000001', 'Telemetry curation has solved our prior data-quality headaches.',                'rating', 5, 'active', 'connected-svcs@oem.com',  NOW() - INTERVAL '14 days', NOW() - INTERVAL '14 days'),
('02c00102-0004-4000-8000-000000000002', 'data_product', '00700002-0004-4000-8000-000000000002', 'ASIL traceability is excellent; ground-truth coverage could be deeper.',         'rating', 4, 'active', 'safety-mgr@oem.com',      NOW() - INTERVAL '9 days',  NOW() - INTERVAL '9 days'),
('02c00103-0004-4000-8000-000000000003', 'data_product', '00700004-0004-4000-8000-000000000004', 'Best warranty analytics product we''ve had — recall predictive value is high.', 'rating', 5, 'active', 'after-sales@oem.com',     NOW() - INTERVAL '5 days',  NOW() - INTERVAL '5 days'),
('02c00104-0004-4000-8000-000000000004', 'data_product', '00700003-0004-4000-8000-000000000003', 'PPAP coverage view across Tier-1/2/N suppliers is exactly what we need.',         'rating', 4, 'active', 'ppap-engineer@oem.com',   NOW() - INTERVAL '2 days',  NOW() - INTERVAL '2 days')
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 22. BUSINESS OWNERS (AUTO)
-- ============================================================================

INSERT INTO business_owners (id, object_type, object_id, user_email, user_name, role_id, is_active, assigned_at, removed_at, removal_reason, created_by, created_at, updated_at) VALUES
('0fb00101-0004-4000-8000-000000000001', 'data_product',  '00700001-0004-4000-8000-000000000001', 'connected-svcs@oem.com',  'Connected Services Lead',     '0f000005-0004-4000-8000-000000000005', true, NOW() - INTERVAL '60 days', NULL, NULL, 'system@demo', NOW(), NOW()),
('0fb00102-0004-4000-8000-000000000002', 'data_product',  '00700002-0004-4000-8000-000000000002', 'safety-mgr@oem.com',      'Functional Safety Manager',   '0f000002-0004-4000-8000-000000000002', true, NOW() - INTERVAL '60 days', NULL, NULL, 'system@demo', NOW(), NOW()),
('0fb00103-0004-4000-8000-000000000003', 'data_product',  '00700003-0004-4000-8000-000000000003', 'ppap-engineer@oem.com',   'Quality Engineer (PPAP)',     '0f000004-0004-4000-8000-000000000004', true, NOW() - INTERVAL '60 days', NULL, NULL, 'system@demo', NOW(), NOW()),
('0fb00104-0004-4000-8000-000000000004', 'data_product',  '00700004-0004-4000-8000-000000000004', 'after-sales@oem.com',     'After-Sales Director',        '0f000001-0004-4000-8000-000000000001', true, NOW() - INTERVAL '60 days', NULL, NULL, 'system@demo', NOW(), NOW()),
('0fb00105-0004-4000-8000-000000000005', 'data_product',  '00700005-0004-4000-8000-000000000005', 'cybersec@oem.com',        'Cybersecurity Officer',       '0f000003-0004-4000-8000-000000000003', true, NOW() - INTERVAL '60 days', NULL, NULL, 'system@demo', NOW(), NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- 23. ENTITY SUBSCRIPTIONS (AUTO)
-- ============================================================================

INSERT INTO entity_subscriptions (id, entity_type, entity_id, subscriber_email, subscription_reason, created_at) VALUES
('02200101-0004-4000-8000-000000000001', 'data_product', '00700001-0004-4000-8000-000000000001', 'connected-svcs@oem.com', 'owner',    NOW() - INTERVAL '60 days'),
('02200102-0004-4000-8000-000000000002', 'data_product', '00700002-0004-4000-8000-000000000002', 'safety-mgr@oem.com',     'owner',    NOW() - INTERVAL '60 days'),
('02200103-0004-4000-8000-000000000003', 'data_product', '00700005-0004-4000-8000-000000000005', 'cybersec@oem.com',       'consumer', NOW() - INTERVAL '20 days')
ON CONFLICT DO NOTHING;


COMMIT;

-- ============================================================================
-- End of AUTO Demo Data — preset=auto
-- ============================================================================


-- ============================================================================
-- Domain associations (multi-domain assignment; replaces removed single-value
-- domain columns on teams/data_contracts/data_products/assets). Type code 031.
-- ============================================================================
INSERT INTO entity_domain_associations (id, domain_id, entity_id, entity_type, is_primary, assigned_by, assigned_at) VALUES
('03100001-0004-4000-8000-000000000001', '00000002-0004-4000-8000-000000000002', '00100001-0004-4000-8000-000000000001', 'team', true, 'system@demo', NOW()),
('03100002-0004-4000-8000-000000000002', '00000003-0004-4000-8000-000000000003', '00100002-0004-4000-8000-000000000002', 'team', true, 'system@demo', NOW()),
('03100003-0004-4000-8000-000000000003', '00000004-0004-4000-8000-000000000004', '00100003-0004-4000-8000-000000000003', 'team', true, 'system@demo', NOW()),
('03100004-0004-4000-8000-000000000004', '00000002-0004-4000-8000-000000000002', '00400001-0004-4000-8000-000000000001', 'data_contract', true, 'system@demo', NOW()),
('03100005-0004-4000-8000-000000000005', '00000003-0004-4000-8000-000000000003', '00400002-0004-4000-8000-000000000002', 'data_contract', true, 'system@demo', NOW()),
('03100006-0004-4000-8000-000000000006', '00000004-0004-4000-8000-000000000004', '00400003-0004-4000-8000-000000000003', 'data_contract', true, 'system@demo', NOW()),
('03100007-0004-4000-8000-000000000007', '00000005-0004-4000-8000-000000000005', '00400004-0004-4000-8000-000000000004', 'data_contract', true, 'system@demo', NOW()),
('03100008-0004-4000-8000-000000000008', '00000001-0004-4000-8000-000000000001', '00400005-0004-4000-8000-000000000005', 'data_contract', true, 'system@demo', NOW()),
('03100009-0004-4000-8000-000000000009', '00000002-0004-4000-8000-000000000002', '00700001-0004-4000-8000-000000000001', 'data_product', true, 'system@demo', NOW()),
('0310000a-0004-4000-8000-000000000010', '00000003-0004-4000-8000-000000000003', '00700002-0004-4000-8000-000000000002', 'data_product', true, 'system@demo', NOW()),
('0310000b-0004-4000-8000-000000000011', '00000004-0004-4000-8000-000000000004', '00700003-0004-4000-8000-000000000003', 'data_product', true, 'system@demo', NOW()),
('0310000c-0004-4000-8000-000000000012', '00000005-0004-4000-8000-000000000005', '00700004-0004-4000-8000-000000000004', 'data_product', true, 'system@demo', NOW()),
('0310000d-0004-4000-8000-000000000013', '00000001-0004-4000-8000-000000000001', '00700005-0004-4000-8000-000000000005', 'data_product', true, 'system@demo', NOW()),
('0310000e-0004-4000-8000-000000000014', '00000002-0004-4000-8000-000000000002', '0f300101-0004-4000-8000-000000000001', 'asset', true, 'system@demo', NOW()),
('0310000f-0004-4000-8000-000000000015', '00000003-0004-4000-8000-000000000003', '0f300102-0004-4000-8000-000000000002', 'asset', true, 'system@demo', NOW()),
('03100010-0004-4000-8000-000000000016', '00000002-0004-4000-8000-000000000002', '0f300103-0004-4000-8000-000000000003', 'asset', true, 'system@demo', NOW()),
('03100011-0004-4000-8000-000000000017', '00000005-0004-4000-8000-000000000005', '0f300104-0004-4000-8000-000000000004', 'asset', true, 'system@demo', NOW()),
('03100012-0004-4000-8000-000000000018', '00000005-0004-4000-8000-000000000005', '0f300105-0004-4000-8000-000000000005', 'asset', true, 'system@demo', NOW()),
('03100013-0004-4000-8000-000000000019', '00000004-0004-4000-8000-000000000004', '0f300106-0004-4000-8000-000000000006', 'asset', true, 'system@demo', NOW()),
('03100014-0004-4000-8000-000000000020', '00000005-0004-4000-8000-000000000005', '0f300107-0004-4000-8000-000000000007', 'asset', true, 'system@demo', NOW()),
('03100015-0004-4000-8000-000000000021', '00000004-0004-4000-8000-000000000004', '0f300108-0004-4000-8000-000000000008', 'asset', true, 'system@demo', NOW()),
('03100016-0004-4000-8000-000000000022', '00000002-0004-4000-8000-000000000002', '0f520103-0004-4000-8000-000000000003', 'asset', true, 'system@demo', NOW()),
('03100017-0004-4000-8000-000000000023', '00000002-0004-4000-8000-000000000002', '0f520104-0004-4000-8000-000000000004', 'asset', true, 'system@demo', NOW()),
('03100018-0004-4000-8000-000000000024', '00000002-0004-4000-8000-000000000002', '0f520105-0004-4000-8000-000000000005', 'asset', true, 'system@demo', NOW()),
('03100019-0004-4000-8000-000000000025', '00000002-0004-4000-8000-000000000002', '0f520106-0004-4000-8000-000000000006', 'asset', true, 'system@demo', NOW()),
('0310001a-0004-4000-8000-000000000026', '00000002-0004-4000-8000-000000000002', '0f520107-0004-4000-8000-000000000007', 'asset', true, 'system@demo', NOW()),
('0310001b-0004-4000-8000-000000000027', '00000002-0004-4000-8000-000000000002', '0f520108-0004-4000-8000-000000000008', 'asset', true, 'system@demo', NOW()),
('0310001c-0004-4000-8000-000000000028', '00000002-0004-4000-8000-000000000002', '0f520111-0004-4000-8000-000000000011', 'asset', true, 'system@demo', NOW()),
('0310001d-0004-4000-8000-000000000029', '00000002-0004-4000-8000-000000000002', '0f520112-0004-4000-8000-000000000012', 'asset', true, 'system@demo', NOW()),
('0310001e-0004-4000-8000-000000000030', '00000002-0004-4000-8000-000000000002', '0f520113-0004-4000-8000-000000000013', 'asset', true, 'system@demo', NOW()),
('0310001f-0004-4000-8000-000000000031', '00000002-0004-4000-8000-000000000002', '0f520114-0004-4000-8000-000000000014', 'asset', true, 'system@demo', NOW()),
('03100020-0004-4000-8000-000000000032', '00000002-0004-4000-8000-000000000002', '0f520115-0004-4000-8000-000000000015', 'asset', true, 'system@demo', NOW()),
('03100021-0004-4000-8000-000000000033', '00000004-0004-4000-8000-000000000004', '0f520121-0004-4000-8000-000000000021', 'asset', true, 'system@demo', NOW()),
('03100022-0004-4000-8000-000000000034', '00000004-0004-4000-8000-000000000004', '0f520122-0004-4000-8000-000000000022', 'asset', true, 'system@demo', NOW()),
('03100023-0004-4000-8000-000000000035', '00000004-0004-4000-8000-000000000004', '0f520123-0004-4000-8000-000000000023', 'asset', true, 'system@demo', NOW()),
('03100024-0004-4000-8000-000000000036', '00000004-0004-4000-8000-000000000004', '0f520124-0004-4000-8000-000000000024', 'asset', true, 'system@demo', NOW()),
('03100025-0004-4000-8000-000000000037', '00000004-0004-4000-8000-000000000004', '0f520125-0004-4000-8000-000000000025', 'asset', true, 'system@demo', NOW())
ON CONFLICT (id) DO NOTHING;


-- ============================================================================
-- ASSET TAGS (#1422): assets carry their tags on the shared tag store
-- ============================================================================

INSERT INTO tags (id, name, description, possible_values, status, version, namespace_id, parent_id, created_by, created_at, updated_at) VALUES
('0550167d-506f-5230-9560-fa0da0a5236e', 'telematics', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('7380d837-dd2e-5ca8-bc54-403b5014a475', 'pii', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('51cb2a3d-a2f5-5aa3-a7f3-0e09a029c5c2', 'key', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('9093df89-3ef9-580c-a47b-9a1adad73c15', 'partition', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW()),
('28fdfe74-cc2d-57d4-9412-6380944a61a0', 'supply-chain', NULL, NULL, 'active', 'v1.0', (SELECT id FROM tag_namespaces WHERE name = 'default'), NULL, 'system@demo', NOW(), NOW())
ON CONFLICT DO NOTHING;

INSERT INTO entity_tag_associations (id, tag_id, entity_id, entity_type, assigned_value, assigned_by, assigned_at) VALUES
('b882e73b-9c53-52e7-bf73-6956e9cce43c', (SELECT id FROM tags WHERE name = 'series-production' AND namespace_id = '02601003-0004-4000-8000-000000000003'), '0f300101-0004-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('171034c0-03f4-5ecb-a354-a5c5437a2617', (SELECT id FROM tags WHERE name = 'connected-services' AND namespace_id = '02601003-0004-4000-8000-000000000003'), '0f300101-0004-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('6d6ff1be-56a1-5329-95c8-763491fa68ad', (SELECT id FROM tags WHERE name = 'r155-in-scope' AND namespace_id = '02601002-0004-4000-8000-000000000002'), '0f300101-0004-4000-8000-000000000001', 'asset', NULL, 'system@demo', NOW()),
('5d59f65b-577e-56da-8ae5-800d4aeef5a9', (SELECT id FROM tags WHERE name = 'asil-d' AND namespace_id = '02601001-0004-4000-8000-000000000001'), '0f300102-0004-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('e98dde52-20a5-503c-bb10-fcb6bed328bd', (SELECT id FROM tags WHERE name = 'iso-21434' AND namespace_id = '02601002-0004-4000-8000-000000000002'), '0f300102-0004-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('b5328415-aa4b-527f-be30-d5d02925195b', (SELECT id FROM tags WHERE name = 'r155-in-scope' AND namespace_id = '02601002-0004-4000-8000-000000000002'), '0f300102-0004-4000-8000-000000000002', 'asset', NULL, 'system@demo', NOW()),
('159fd018-c8a2-502d-bace-819b25b30d2e', (SELECT id FROM tags WHERE name = 'connected-services' AND namespace_id = '02601003-0004-4000-8000-000000000003'), '0f300103-0004-4000-8000-000000000003', 'asset', NULL, 'system@demo', NOW()),
('a015f5a4-5cfb-5b2a-a67f-db113d156ae9', (SELECT id FROM tags WHERE name = 'connected-services' AND namespace_id = '02601003-0004-4000-8000-000000000003'), '0f300104-0004-4000-8000-000000000004', 'asset', NULL, 'system@demo', NOW()),
('b7fc0187-0a84-551e-b3ac-f378ed37f418', (SELECT id FROM tags WHERE name = 'connected-services' AND namespace_id = '02601003-0004-4000-8000-000000000003'), '0f300107-0004-4000-8000-000000000007', 'asset', NULL, 'system@demo', NOW()),
('0e804169-51cf-53ac-9fd4-c2067a027883', (SELECT id FROM tags WHERE name = 'telematics' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520103-0004-4000-8000-000000000003', 'asset', NULL, 'system@demo', NOW()),
('e2a9ea56-af81-57d3-bc74-2f49032d339c', (SELECT id FROM tags WHERE name = 'pii' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520103-0004-4000-8000-000000000003', 'asset', NULL, 'system@demo', NOW()),
('b199c08c-d9ab-5b2d-a180-ff7ae7744794', (SELECT id FROM tags WHERE name = 'telematics' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520104-0004-4000-8000-000000000004', 'asset', NULL, 'system@demo', NOW()),
('4faec547-c423-5df8-922f-25c2ae970654', (SELECT id FROM tags WHERE name = 'key' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520104-0004-4000-8000-000000000004', 'asset', NULL, 'system@demo', NOW()),
('cb8d955f-3642-5c37-b100-6259eae562a1', (SELECT id FROM tags WHERE name = 'telematics' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520105-0004-4000-8000-000000000005', 'asset', NULL, 'system@demo', NOW()),
('138b7c44-f1d4-5182-b531-f4c7f0f9d0fa', (SELECT id FROM tags WHERE name = 'telematics' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520106-0004-4000-8000-000000000006', 'asset', NULL, 'system@demo', NOW()),
('c7b09ffe-59da-55ce-9d42-6db3c163d8bf', (SELECT id FROM tags WHERE name = 'telematics' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520107-0004-4000-8000-000000000007', 'asset', NULL, 'system@demo', NOW()),
('4df3aa1e-cde6-5a3e-95f5-744a7665cb89', (SELECT id FROM tags WHERE name = 'partition' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520107-0004-4000-8000-000000000007', 'asset', NULL, 'system@demo', NOW()),
('c058defa-cb65-59b7-8c13-40703cd35b15', (SELECT id FROM tags WHERE name = 'telematics' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520108-0004-4000-8000-000000000008', 'asset', NULL, 'system@demo', NOW()),
('bd4fced8-6f8f-5422-a653-97b07a819ebf', (SELECT id FROM tags WHERE name = 'telematics' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520111-0004-4000-8000-000000000011', 'asset', NULL, 'system@demo', NOW()),
('f75d49d2-93ac-5359-b54d-a60656376a43', (SELECT id FROM tags WHERE name = 'key' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520111-0004-4000-8000-000000000011', 'asset', NULL, 'system@demo', NOW()),
('e71c4e0c-aa94-5064-b9ea-1dc8658cc638', (SELECT id FROM tags WHERE name = 'telematics' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520112-0004-4000-8000-000000000012', 'asset', NULL, 'system@demo', NOW()),
('23970ca0-19af-5bb9-b0b5-ee7d52a401e6', (SELECT id FROM tags WHERE name = 'pii' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520112-0004-4000-8000-000000000012', 'asset', NULL, 'system@demo', NOW()),
('64a9b629-d68f-5b94-a20d-23c54f2e0bd7', (SELECT id FROM tags WHERE name = 'telematics' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520113-0004-4000-8000-000000000013', 'asset', NULL, 'system@demo', NOW()),
('d408baf3-a52a-51d7-9c6a-cc8cfa68f0a2', (SELECT id FROM tags WHERE name = 'telematics' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520114-0004-4000-8000-000000000014', 'asset', NULL, 'system@demo', NOW()),
('1d2dec59-b958-536c-b630-283a1946bbdb', (SELECT id FROM tags WHERE name = 'telematics' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520115-0004-4000-8000-000000000015', 'asset', NULL, 'system@demo', NOW()),
('b8a68f8c-8a57-575d-954c-212623b74821', (SELECT id FROM tags WHERE name = 'supply-chain' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520121-0004-4000-8000-000000000021', 'asset', NULL, 'system@demo', NOW()),
('67c6f603-b749-509a-916e-ec7c3c946462', (SELECT id FROM tags WHERE name = 'key' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520121-0004-4000-8000-000000000021', 'asset', NULL, 'system@demo', NOW()),
('4950a4ba-e1b0-5164-819f-ca9f3e41ccc2', (SELECT id FROM tags WHERE name = 'supply-chain' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520122-0004-4000-8000-000000000022', 'asset', NULL, 'system@demo', NOW()),
('62e450e8-2eaa-5b38-9628-91a17a7b40c2', (SELECT id FROM tags WHERE name = 'supply-chain' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520123-0004-4000-8000-000000000023', 'asset', NULL, 'system@demo', NOW()),
('43f4e4fb-adcf-5090-b064-637676642984', (SELECT id FROM tags WHERE name = 'supply-chain' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520124-0004-4000-8000-000000000024', 'asset', NULL, 'system@demo', NOW()),
('071ed8cc-5892-53cd-b4c6-b6b34953fc95', (SELECT id FROM tags WHERE name = 'supply-chain' AND namespace_id = (SELECT id FROM tag_namespaces WHERE name = 'default')), '0f520125-0004-4000-8000-000000000025', 'asset', NULL, 'system@demo', NOW())
ON CONFLICT (tag_id, entity_id, entity_type) DO NOTHING;
