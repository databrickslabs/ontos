import uuid
from datetime import datetime
from enum import Enum
from typing import List, Dict, Optional
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from src.common.features import FeatureAccessLevel, APP_FEATURES


class JobCluster(BaseModel):
    id: str
    name: str
    node_type_id: str
    autoscale: bool
    min_workers: int
    max_workers: int
    status: str
    workspace_id: str

# --- RBAC Models ---

# Enum for Home Sections (kept in sync with frontend)
class HomeSection(str, Enum):
    REQUIRED_ACTIONS = "REQUIRED_ACTIONS"
    DATA_CURATION = "DATA_CURATION"
    DISCOVERY = "DISCOVERY"
    # Journey home (#1347): Find, Understand, Trust, Publish, Maintain. Replaces the overview.
    JOURNEY = "JOURNEY"
    # Marketplace home (#1325): the marketplace banner and search box replace the home page.
    MARKETPLACE = "MARKETPLACE"

# Approval entities for route-agnostic approval privileges
class ApprovalEntity(str, Enum):
    DOMAINS = "DOMAINS"
    CONTRACTS = "CONTRACTS"
    PRODUCTS = "PRODUCTS"
    BUSINESS_TERMS = "BUSINESS_TERMS"
    ASSET_REVIEWS = "ASSET_REVIEWS"

# Deployment policy for catalog/schema restrictions
class DeploymentPolicy(BaseModel):
    """Policy defining where users can deploy contracts.
    
    Supports template variables: {username}, {email}, {team}, {domain}
    Supports wildcards: * matches anything
    Supports regex: ^pattern$ for advanced matching
    """
    allowed_catalogs: List[str] = Field(
        default_factory=list,
        description="List of allowed catalogs or patterns (e.g., 'user_{username}', 'sandbox', '*')"
    )
    allowed_schemas: List[str] = Field(
        default_factory=list,
        description="List of allowed schemas or patterns within catalogs (empty = any schema allowed)"
    )
    default_catalog: Optional[str] = Field(
        None,
        description="Default catalog to pre-fill in UI (supports templates like 'user_{username}')"
    )
    default_schema: Optional[str] = Field(
        None,
        description="Default schema to pre-fill in UI"
    )
    require_approval: bool = Field(
        default=True,
        description="Whether deployments require approval (false = deploy directly)"
    )
    can_approve_deployments: bool = Field(
        default=False,
        description="Whether users with this role can approve deployment requests from others"
    )

# Sentinel value for "no role required" in role request permissions
NO_ROLE_SENTINEL = '__NO_ROLE__'

# Base model for common fields
class AppRoleBase(BaseModel):
    name: str
    description: Optional[str] = None
    assigned_groups: List[str] = Field(default_factory=list)
    assigned_users: List[str] = Field(
        default_factory=list,
        description="Individual users (by email) assigned to this role; parallel to assigned_groups."
    )
    feature_permissions: Dict[str, FeatureAccessLevel] = Field(default_factory=dict)
    home_sections: List[HomeSection] = Field(default_factory=list, description="Home sections visible for this role")
    hidden_nav_features: List[str] = Field(
        default_factory=list,
        description=(
            "Feature ids hidden from this role's navigation (sidebar, home quick actions, "
            "About). Visibility only: access levels are unchanged. Empty = all shown."
        ),
    )
    approval_privileges: Dict[ApprovalEntity, bool] = Field(default_factory=dict, description="Entity-level approval capabilities")
    deployment_policy: Optional[DeploymentPolicy] = Field(None, description="Policy for catalog/schema deployment restrictions")
    is_admin: bool = Field(default=False, description="Whether this role is the admin role")
    can_adopt_entity_ids: bool = Field(
        default=False,
        description="Import privilege (#853 review): may this role adopt an entity's UUID from an imported file as the primary key?",
    )
    # Role hierarchy fields
    requestable_by_roles: List[str] = Field(
        default_factory=list,
        description="Role IDs that can request this role. Use '__NO_ROLE__' for users without any role."
    )
    approver_roles: List[str] = Field(
        default_factory=list,
        description="Role IDs that can approve access requests for this role."
    )

    @field_validator('hidden_nav_features', mode='before')
    @classmethod
    def _dedupe_hidden_nav_features(cls, v):
        """Strip and dedupe feature ids (preserve order); unknown ids are refused by the manager."""
        if v is None or not isinstance(v, list):
            return v  # None = unchanged on update; let Pydantic raise the type error otherwise
        out: List[str] = []
        for entry in v:
            fid = entry.strip() if isinstance(entry, str) else entry
            if fid not in out:
                out.append(fid)
        return out

    @field_validator('assigned_users', mode='before')
    @classmethod
    def _normalize_assigned_users(cls, v):
        """Normalize emails: strip whitespace, lowercase, drop empties, dedupe (preserve order)."""
        if v is None:
            return []
        if not isinstance(v, list):
            return v  # let Pydantic raise the type error
        seen = set()
        out: List[str] = []
        for entry in v:
            if not isinstance(entry, str):
                continue
            normalized = entry.strip().lower()
            if normalized and normalized not in seen:
                seen.add(normalized)
                out.append(normalized)
        return out

# Model for creating a new role (input)
class AppRoleCreate(AppRoleBase):
    # Inherits name, description, assigned_groups, feature_permissions
    # No id, created_at, updated_at needed here
    pass

# Model for updating a role (input, allows partial updates)
class AppRoleUpdate(AppRoleBase):
    # Make fields optional for partial updates
    name: Optional[str] = None
    description: Optional[str] = None
    assigned_groups: Optional[List[str]] = None
    assigned_users: Optional[List[str]] = None
    feature_permissions: Optional[Dict[str, FeatureAccessLevel]] = None
    home_sections: Optional[List[HomeSection]] = None
    hidden_nav_features: Optional[List[str]] = None
    approval_privileges: Optional[Dict[ApprovalEntity, bool]] = None
    deployment_policy: Optional[DeploymentPolicy] = None
    is_admin: Optional[bool] = None
    can_adopt_entity_ids: Optional[bool] = None
    requestable_by_roles: Optional[List[str]] = None
    approver_roles: Optional[List[str]] = None

# Model representing a role as returned by the API (output)
class AppRole(AppRoleBase):
    id: UUID # Required field for output
    # An Ontos admin's explicit override to rename the role (#1872); never stored or returned
    allow_rename: bool = Field(default=False, exclude=True)
    # Inherits name, description, assigned_groups, feature_permissions
    # Add created_at and updated_at if they are in your DB model and you want to return them
    # created_at: Optional[datetime] = None
    # updated_at: Optional[datetime] = None

    model_config = {
        "from_attributes": True # Enable ORM mode (formerly orm_mode)
    }

# --- Role Request Handling Model --- 

class RoleAccessRequest(BaseModel):
    """Model for the request body when a user requests access to a role."""
    message: Optional[str] = Field(None, description="Optional message/reason from the user explaining why they need this role.")

class HandleRoleRequest(BaseModel):
    """Model for the request body when handling a role access request."""
    requester_email: str = Field(..., description="Email address of the user who requested the role.")
    role_id: str = Field(..., description="ID of the role being requested.")
    approved: bool = Field(..., description="Whether the request was approved or denied.")
    message: Optional[str] = Field(None, description="Optional message from the admin to the requester.")


# --- Email & Notification Channel Configuration ---

class EmailProvider(str, Enum):
    SMTP = "smtp"
    SENDGRID = "sendgrid"
    WEBHOOK = "webhook"


class EmailConfig(BaseModel):
    """Email delivery configuration."""
    enabled: bool = False
    provider: EmailProvider = EmailProvider.SMTP
    from_address: str = ""
    from_name: str = "Ontos Notifications"
    # SMTP settings
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_use_tls: bool = True
    # API provider settings
    api_key: str = ""
    api_endpoint: str = ""


class NotificationChannelDefaults(BaseModel):
    """Global default channels for workflow notifications."""
    channels: List[str] = Field(
        default_factory=lambda: ["in_app"],
        description="Default notification channels: in_app, email, webhook"
    )
