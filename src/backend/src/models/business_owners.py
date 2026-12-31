from enum import Enum
from typing import List, Optional
from uuid import UUID
from datetime import datetime

from pydantic import BaseModel, Field, model_validator


class OwnerObjectType(str, Enum):
    """Types of objects that can have business owners."""
    DATA_PRODUCT = "data_product"
    DATA_CONTRACT = "data_contract"
    DATASET = "dataset"
    DATA_DOMAIN = "data_domain"
    BUSINESS_TERM = "business_term"
    ASSET = "asset"
    TAG = "tag"
    ACCESS_POLICY = "access_policy"
    ACCESS_AUDIENCE = "access_audience"
    ACCESS_ASSET_COLLECTION = "access_asset_collection"
    ACCESS_TARGET = "access_target"
    AUTHORITY_RELATION = "authority_relation"


class OwnerPrincipalType(str, Enum):
    """Who holds an owner role: one user, or every member of a workspace group (#1795)."""
    USER = "user"
    GROUP = "group"


# --- Business Owner Models ---
class BusinessOwnerBase(BaseModel):
    object_type: OwnerObjectType = Field(..., description="Type of the owned object")
    object_id: str = Field(..., description="ID of the owned object")
    principal_type: OwnerPrincipalType = Field(
        OwnerPrincipalType.USER, description="'user' (user_email) or 'group' (a workspace group)",
    )
    user_email: Optional[str] = Field(None, description="Owner's email / identifier (users only)")
    user_name: Optional[str] = Field(
        None, description="Cached display name (a group's display name)",
    )
    role_id: UUID = Field(..., description="Business role ID")


class BusinessOwnerCreate(BusinessOwnerBase):
    group_name: Optional[str] = Field(
        None,
        description=(
            "Display name of the workspace group (principal_type 'group'). Its workspace id "
            "is looked up when the owner is saved and stored; matching uses the id."
        ),
    )

    @model_validator(mode='after')
    def _principal_fields(self):
        if self.principal_type == OwnerPrincipalType.USER:
            if not (self.user_email or '').strip():
                raise ValueError("user_email is required for a user owner")
        elif not (self.group_name or '').strip():
            raise ValueError("group_name is required for a group owner")
        return self


class BusinessOwnerUpdate(BaseModel):
    user_email: Optional[str] = None
    user_name: Optional[str] = None
    role_id: Optional[UUID] = None
    is_active: Optional[bool] = None
    removal_reason: Optional[str] = Field(None, description="Reason for removing the owner (sets is_active=False)")


class BusinessOwnerRemove(BaseModel):
    """Model for removing (deactivating) an owner with an optional reason."""
    removal_reason: Optional[str] = Field(None, description="Reason for the ownership change")


class BusinessOwnerRead(BusinessOwnerBase):
    id: UUID
    group_id: Optional[str] = Field(None, description="Workspace id of a group owner")
    is_active: bool = True
    role_name: Optional[str] = Field(None, description="Resolved business role name")
    is_owner_role: bool = Field(
        False,
        description=(
            "Whether the role makes the user an owner of the object for owner-routed "
            "approvals and owner notifications (the Data Owner and Owner roles)"
        ),
    )
    assigned_at: datetime
    removed_at: Optional[datetime] = None
    removal_reason: Optional[str] = None
    created_by: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class BusinessOwnerHistory(BaseModel):
    """View of all owners (current and past) for an object."""
    object_type: OwnerObjectType
    object_id: str
    current_owners: List[BusinessOwnerRead] = Field(default_factory=list)
    previous_owners: List[BusinessOwnerRead] = Field(default_factory=list)


# --- Bulk Import Models ---

class ImportTeamMemberMapping(BaseModel):
    """Single team member to import as a business owner."""
    username: str = Field(..., description="Username/email from the ODCS/ODPS team or Ontos Team member")
    name: Optional[str] = Field(None, description="Display name (optional)")
    role_id: UUID = Field(..., description="Business role ID to assign")


class ImportFromTeamRequest(BaseModel):
    """Bulk import request: create Business Owner records from team members."""
    object_type: OwnerObjectType = Field(..., description="Type of the target object")
    object_id: str = Field(..., description="ID of the target object")
    members: List[ImportTeamMemberMapping] = Field(..., min_length=1, description="Team members to import as owners")


class ImportFromTeamResponse(BaseModel):
    """Result of bulk import."""
    created: int = Field(0, description="Number of new owner records created")
    skipped: int = Field(0, description="Number skipped (already assigned)")
    errors: List[str] = Field(default_factory=list, description="Any error messages")
