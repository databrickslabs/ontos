"""File model for Data Contracts YAML serialization."""

from typing import Any, Dict

from .base import FileModel, register_file_model
from src.db_models.data_contracts import DataContractDb


@register_file_model
class DataContractFileModel(FileModel[DataContractDb]):
    """File model for Data Contracts.
    
    Each contract is stored in its own YAML file.
    Filename format: {base_name}-{version}.yaml
    """
    
    ENTITY_TYPE = "DataContract"
    SUBDIRECTORY = "contracts"
    ONE_FILE_PER_RECORD = True
    LIFECYCLE_ENTITY_TYPE = "data_contract"
    
    @classmethod
    def get_filename(cls, entity: DataContractDb) -> str:
        """Generate filename for a data contract."""
        # Use base_name if available, otherwise use name
        base = entity.base_name or entity.name or "contract"
        # Sanitize for filesystem
        safe_base = base.lower().replace(' ', '-').replace('/', '-')
        version = entity.version or "draft"
        safe_version = version.replace('.', '-')
        return f"{safe_base}-v{safe_version}.yaml"
    
    @classmethod
    def to_yaml_dict(cls, entity: DataContractDb) -> Dict[str, Any]:
        """Use the ODCS export builder, including relationships and domain assignments.

        DeliveryService supplies a readable ORM record for both per-record delivery
        and Sync All; the outbox reads it in its own session after the save commits.
        """
        from pathlib import Path

        from sqlalchemy.orm import object_session

        from src.controller.data_contracts_manager import DataContractsManager

        return DataContractsManager(data_dir=Path('.')).build_odcs_from_db(
            entity, object_session(entity), for_export=True,
        )

    @classmethod
    def wrap_as_resource(cls, entity: DataContractDb, data: Dict[str, Any]) -> Dict[str, Any]:
        """ODCS already supplies apiVersion, kind and id, as the ODPS export does."""
        return data
