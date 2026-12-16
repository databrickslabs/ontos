"""File model for App Roles YAML serialization."""

from typing import Any, Dict

from .base import FileModel, parse_json_text, record_filename_stem, register_file_model
from src.db_models.settings import AppRoleDb


@register_file_model
class RoleFileModel(FileModel[AppRoleDb]):
    """File model for Application Roles.
    
    Each role is stored in its own YAML file, e.g. ``config/admin-role.yaml``.
    """
    
    ENTITY_TYPE = "AppRole"
    SUBDIRECTORY = "config"
    ONE_FILE_PER_RECORD = True
    LEGACY_SHARED_FILENAME = "roles.yaml"
    
    @classmethod
    def get_filename(cls, entity: AppRoleDb) -> str:
        """``<name>-role.yaml``: the files of several kinds share ``config/``."""
        return f"{record_filename_stem(entity.name, entity.id)}-role.yaml"
    
    @classmethod
    def to_yaml_dict(cls, entity: AppRoleDb) -> Dict[str, Any]:
        """Convert AppRole to YAML-serializable dictionary.

        The list and map columns are stored as JSON text; they are written as
        YAML lists and maps, each omitted when empty.
        """
        result: Dict[str, Any] = {
            'name': entity.name,
        }
        if entity.description:
            result['description'] = entity.description
        if entity.is_admin:
            result['isAdmin'] = True
        for key, column, default in (
            ('featurePermissions', 'feature_permissions', {}),
            ('assignedGroups', 'assigned_groups', []),
            ('assignedUsers', 'assigned_users', []),
            ('homeSections', 'home_sections', []),
            # Features hidden from the role's navigation (#1325)
            ('hiddenNavFeatures', 'hidden_nav_features', []),
            ('approvalPrivileges', 'approval_privileges', {}),
            ('deploymentPolicy', 'deployment_policy', None),
        ):
            value = parse_json_text(getattr(entity, column, None), default)
            if value:
                result[key] = value
        if entity.can_adopt_entity_ids:
            result['canAdoptEntityIds'] = True
        return result
