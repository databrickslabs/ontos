"""File model for Data Domains YAML serialization."""

from typing import Any, Dict

from .base import FileModel, record_filename_stem, register_file_model
from src.db_models.data_domains import DataDomain


@register_file_model
class DataDomainFileModel(FileModel[DataDomain]):
    """File model for Data Domains.
    
    Each domain is stored in its own YAML file, e.g. ``config/hr-domain.yaml``.
    """
    
    ENTITY_TYPE = "DataDomain"
    SUBDIRECTORY = "config"
    ONE_FILE_PER_RECORD = True
    LEGACY_SHARED_FILENAME = "domains.yaml"
    
    @classmethod
    def get_filename(cls, entity: DataDomain) -> str:
        """``<name>-domain.yaml``: the files of several kinds share ``config/``."""
        return f"{record_filename_stem(entity.name, entity.id)}-domain.yaml"
    
    @classmethod
    def to_yaml_dict(cls, entity: DataDomain) -> Dict[str, Any]:
        """Convert DataDomain to YAML-serializable dictionary."""
        result: Dict[str, Any] = {
            'name': entity.name,
        }
        if entity.description:
            result['description'] = entity.description
        if entity.parent_id:
            result['parentId'] = str(entity.parent_id)
        if entity.created_by:
            result['createdBy'] = entity.created_by
        return result
