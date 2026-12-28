"""
Pydantic models for workflow configurations.

Defines the schema for configurable workflow parameters.
"""

from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field, model_validator


class WorkflowParameterDefinition(BaseModel):
    """Definition of a configurable parameter in a workflow YAML"""
    name: str = Field(..., description="Parameter name")
    type: str = Field(..., description="Parameter type: string, integer, boolean, select, team (a team id), entity_patterns, tag_sync_configs")
    default: Optional[Any] = Field(None, description="Default value for the parameter")
    description: str = Field("", description="Human-readable description")
    required: bool = Field(False, description="Whether parameter is required")
    
    # Type-specific constraints
    options: Optional[List[str]] = Field(None, description="Available options for select type")
    min_value: Optional[float] = Field(None, description="Minimum value for integer/float types")
    max_value: Optional[float] = Field(None, description="Maximum value for integer/float types")
    pattern: Optional[str] = Field(None, description="Regex pattern for string validation")
    entity_types: Optional[List[str]] = Field(None, description="Entity types for entity_patterns type")

    class Config:
        json_schema_extra = {
            "example": {
                "name": "entity_patterns",
                "type": "entity_patterns",
                "description": "Tag patterns for discovering entities",
                "required": True,
                "entity_types": ["contract", "product", "domain"]
            }
        }


class EntityPatternConfig(BaseModel):
    """Configuration for a single entity pattern (used in entity_patterns parameter type)"""
    entity_type: str = Field(..., description="Entity type: contract, product, domain, etc.")
    enabled: bool = Field(True, description="Whether this entity type is enabled for discovery")
    
    # Filter pattern (optional, for scoping which objects to consider)
    filter_source: Optional[str] = Field(None, description="Source for filter: key or value")
    filter_pattern: Optional[str] = Field(None, description="Regex pattern for filtering")
    
    # Key pattern (required, to match tag keys)
    key_pattern: str = Field(..., description="Regex pattern to match tag keys")
    
    # Value extraction (required, to extract entity name)
    value_extraction_source: str = Field(..., description="Source for extraction: key or value")
    value_extraction_pattern: str = Field(..., description="Regex pattern with capture group to extract name")

    class Config:
        json_schema_extra = {
            "example": {
                "entity_type": "contract",
                "enabled": True,
                "key_pattern": "^data-contract-(.+)$",
                "value_extraction_source": "key",
                "value_extraction_pattern": "^data-contract-(.+)$"
            }
        }


class WorkflowConfiguration(BaseModel):
    """Workflow configuration with parameter values"""
    workflow_id: str = Field(..., description="Workflow identifier")
    configuration: Dict[str, Any] = Field(..., description="Parameter name to value mapping")

    class Config:
        json_schema_extra = {
            "example": {
                "workflow_id": "uc_bulk_import",
                "configuration": {
                    "entity_patterns": [
                        {
                            "entity_type": "contract",
                            "enabled": True,
                            "key_pattern": "^data-contract-(.+)$",
                            "value_extraction_source": "key",
                            "value_extraction_pattern": "^data-contract-(.+)$"
                        }
                    ],
                    "conflict_strategy": "skip"
                }
            }
        }


class WorkflowConfigurationSaved(WorkflowConfiguration):
    """A saved workflow configuration, with the coded warnings of the save."""
    warnings: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="Coded warnings ({code, params, message}), e.g. the installed job could "
                    "not be given new task arguments; the configuration is saved either way",
    )


class TagSyncConfig(BaseModel):
    """Configuration for a single tag sync entity type (used in tag_sync_configs parameter type)"""
    entity_type: str = Field(
        ...,
        description=(
            "Entity type: semantic_assignment, data_domain, data_contract, data_product, asset,"
            " certification"
        ),
    )
    enabled: bool = Field(True, description="Whether syncing is enabled for this entity type")
    tag_key_format: str = Field(..., description="Format string for tag key with {VARIABLE} placeholders")
    tag_value_format: str = Field(..., description="Format string for tag value with {VARIABLE} placeholders")
    mapping: Optional[str] = Field(
        None,
        description=(
            "Id of a named mapping, e.g. 'lifecycle_status' or 'maturity'. A YAML default"
            " entry with an id is added to saved configurations without an entry of that"
            " entity type and id."
        ),
    )

    min_level: Optional[int] = Field(
        None, description="certification entries: lowest certification level mapped to certified"
    )
    deprecated_statuses: Optional[List[str]] = Field(
        None, description="certification entries: lifecycle statuses mapped to deprecated"
    )
    source_of_truth: Optional[bool] = Field(
        None, description="certification entries: overwrite a different value set in Unity "
                          "Catalog (default false: report it as drift and leave it)"
    )

    @model_validator(mode="before")
    @classmethod
    def _certification_is_off_unless_enabled(cls, data: Any) -> Any:
        """A ``certification`` entry sent without ``enabled`` is off, not on like the others:
        writing the system tag is not checked on a workspace yet."""
        if (isinstance(data, dict) and data.get("entity_type") == "certification"
                and "enabled" not in data):
            return {**data, "enabled": False}
        return data

    @staticmethod
    def validate_tag_key(key: str, entity_type: Optional[str] = None) -> None:
        """Validate tag key against UC governed tag constraints.

        Tag keys cannot contain: commas, periods, colons, hyphens, forward slashes,
        backticks, equals signs, or leading/trailing spaces. The Unity Catalog system tag
        ``system.certification_status`` keeps its dot, for a ``certification`` entry only:
        no other entry may write into it.
        """
        if entity_type == "certification" and key == "system.certification_status":
            return
        invalid_chars = [',', '.', ':', '-', '/', '`', '=']
        for char in invalid_chars:
            if char in key:
                raise ValueError(f"Tag key cannot contain '{char}': {key}")
        if key != key.strip():
            raise ValueError(f"Tag key cannot have leading/trailing spaces: '{key}'")
        if not key:
            raise ValueError("Tag key cannot be empty")

    class Config:
        json_schema_extra = {
            "example": {
                "entity_type": "semantic_assignment",
                "enabled": True,
                "tag_key_format": "ontos_semantic_{LINK.SLUG}",
                "tag_value_format": "{LINK.IRI}"
            }
        }


class WorkflowConfigurationUpdate(BaseModel):
    """Update workflow configuration"""
    configuration: Dict[str, Any] = Field(..., description="Parameter name to value mapping")

    class Config:
        json_schema_extra = {
            "example": {
                "configuration": {
                    "entity_patterns": [],
                    "conflict_strategy": "update"
                }
            }
        }


class WorkflowConfigurationSave(BaseModel):
    """Save request. ``version`` is the version the client read (GET); a stale one is
    refused with 409 ``jobs_config_stale``. 0 means nothing is saved yet. It is optional
    so API clients written before it existed keep working: when absent, the save is not
    version-checked (last write wins). The Settings dialog always sends it."""
    configuration: Dict[str, Any] = Field(..., description="Parameter name to value mapping")
    version: Optional[int] = Field(
        default=None, ge=0,
        description=(
            "Version read with GET (0 if never saved). A stale one gets 409 jobs_config_stale. "
            "Optional: without it the save is not checked and the last write wins."
        ),
    )


class WorkflowConfigurationResponse(BaseModel):
    """Response model for workflow configuration"""
    id: str
    workflow_id: str
    configuration: Dict[str, Any]
    created_at: str
    updated_at: str

    class Config:
        from_attributes = True

