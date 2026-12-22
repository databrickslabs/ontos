# Makes api/db_models a package.
# Import all model modules so that every table is registered with Base.metadata
# (used by database.py, Alembic, and schema introspection).

from . import app_settings
from . import access_grants
from . import access_policies
from . import agreement_wizard_sessions
from . import agreements
from . import audit_log
from . import change_log
from . import comments
from . import compliance
from . import concept_versions
from . import compliance_templates
from . import connections
from . import costs
from . import data_asset_reviews
from . import data_contract_validations
from . import data_contracts
from . import data_domains
from . import domain_associations
from . import data_products
from . import data_quality_checks
from . import genie_spaces
from . import llm_sessions
from . import mcp_tokens
from . import mdm
from . import metadata as metadata_db
from . import notifications
from . import notification_recipients
from . import process_workflows
from . import projects
from . import quality
from . import rdf_triples
from . import scheduler_claims
from . import semantic_links
from . import semantic_models
from . import settings
from . import upload_preview
from . import tags
from . import teams
from . import assets
from . import business_roles
from . import business_owners
from . import delivery_methods
from . import delivery_outbox
from . import entity_relationships
from . import entity_subscriptions
from . import estates
from . import certification_levels
from . import data_product_types
from . import lifecycle_stage_groups
from . import maturity
from . import workflow_configurations
from . import workflow_installations
from . import workflow_job_runs
from . import ontology_generation_runs
from . import schema_import_runs
from . import term_mappings
from . import authority_resolution
from . import authority_policy
from . import metadata_generation
from . import search_documents
from . import metric_view_baselines
from . import metric_view_change_requests
from . import uc_bulk_import_sources

