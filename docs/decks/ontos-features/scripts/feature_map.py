"""Module-stem → Ontos feature mapping used by extract_data.py. Order matters: the first matching rule wins."""
FEATURES = {
    # id: (label, kind)
    'products':   ('Data products', 'entity'),
    'contracts':  ('Data contracts', 'entity'),
    'assets':     ('Assets & catalog', 'entity'),
    'domains':    ('Domains', 'entity'),
    'teams':      ('Teams & owners', 'entity'),
    'projects':   ('Projects', 'entity'),
    'semantic':   ('Semantic models', 'entity'),
    'workflows':  ('Workflows', 'governance'),
    'approvals':  ('Approvals & reviews', 'governance'),
    'compliance': ('Compliance', 'governance'),
    'access':     ('Access grants', 'governance'),
    'quality':    ('Quality & maturity', 'governance'),
    'lineage':    ('Lineage', 'governance'),
    'tags':       ('Tags', 'governance'),
    'metadata':   ('Metadata & costs', 'platform'),
    'comments':   ('Comments', 'platform'),
    'notify':     ('Notifications', 'platform'),
    'audit':      ('Audit & change log', 'platform'),
    'delivery':   ('Delivery', 'platform'),
    'search':     ('Search', 'platform'),
    'settings':   ('Roles & settings', 'platform'),
    'jobs':       ('Jobs', 'platform'),
    'copilot':    ('Copilot', 'ai'),
    'mcp':        ('MCP server', 'ai'),
    'mdm':        ('MDM', 'governance'),
}
RULES = [
    ('mcp', ['mcp', 'tools/']),
    ('copilot', ['llm_', 'genie', 'chat', 'query_classifier', 'system_prompts']),
    ('mdm', ['mdm']),
    ('approvals', ['approval', 'agreement', 'data_asset_review']),
    ('jobs', ['jobs', 'workflow_installations', 'workflow_configurations', 'workflow_job_runs']),
    ('workflows', ['workflow', 'process_workflows', 'lifecycle_status']),
    ('compliance', ['compliance', 'deployment_policy', 'security_rules']),
    ('access', ['access_grant', 'entitlement', 'grant_manager', 'security_features']),
    ('quality', ['quality', 'maturity', 'certification', 'data_profiling']),
    ('lineage', ['lineage', 'entity_relationship']),
    ('tags', ['tags', 'uc_tag_sync']),
    ('metadata', ['metadata', 'costs']),
    ('comments', ['comments', 'entity_subscription']),
    ('notify', ['notification', 'email_service']),
    ('audit', ['audit', 'change_log']),
    ('delivery', ['delivery', 'deployment_dependencies', 'self_service']),
    ('search', ['search']),
    ('settings', ['settings', 'business_roles', 'users']),
    ('semantic', ['semantic', 'ontology', 'rdf_', 'concept', 'term_mapping', 'sparql', 'knowledge']),
    ('domains', ['domain']),
    ('teams', ['team', 'business_owners', 'entity_owners', 'directory']),
    ('projects', ['project']),
    ('contracts', ['data_contract', 'odcs']),
    ('products', ['data_product', 'data_products']),
    ('assets', ['asset', 'data_catalog', 'catalog_commander', 'schema_import', 'connection', 'estate', 'upload_preview', 'workspace', 'unity_catalog', 'analytics']),
]


def feature_of(path):
    """path like 'controller/data_products_manager' or 'tools/tags' → feature id, or None for shared infrastructure."""
    for fid, keys in RULES:
        if any(k in path for k in keys):
            return fid
    return None
