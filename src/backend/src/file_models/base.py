"""Base classes for file models providing YAML serialization."""

from abc import ABC, abstractmethod
from datetime import datetime
from pathlib import Path
import json
import re
from typing import Any, Callable, Dict, List, Optional, Type, TypeVar, Generic
import yaml

from src.common.logging import get_logger

logger = get_logger(__name__)

T = TypeVar('T')

_UNSAFE_FILENAME_CHARS = re.compile(r'[^a-z0-9._-]+')


def safe_filename_stem(name: Optional[str], fallback: str) -> str:
    """``name`` as a file name stem: lower case, every run of characters other
    than letters, digits, ``.``, ``_`` and ``-`` one ``-``, without leading or
    trailing ``-``/``.`` (so never ``..`` or a hidden file); ``fallback`` when
    nothing is left."""
    stem = _UNSAFE_FILENAME_CHARS.sub('-', (name or '').strip().lower()).strip('-.')
    return stem or fallback


def record_filename_stem(name: Optional[str], record_id: Any) -> str:
    """``safe_filename_stem`` of a record's name; a name with nothing left (one
    written only in a non-Latin script, or only in symbols) gives
    ``unnamed-<id>``, so two such records don't take the same file name."""
    stem = safe_filename_stem(name, '')
    if stem:
        return stem
    suffix = safe_filename_stem(str(record_id) if record_id is not None else '', '')
    return f"unnamed-{suffix}" if suffix else 'unnamed'


def parse_json_text(value: Any, default: Any) -> Any:
    """A column stored as JSON text (``'[]'``, ``'{}'``), parsed; ``default`` when
    it is empty or not valid JSON."""
    if value is None or value == '':
        return default
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


class FileModel(ABC, Generic[T]):
    """Base class for file models that serialize entities to YAML.
    
    Subclasses should implement:
    - ENTITY_TYPE: String identifier for the entity type
    - SUBDIRECTORY: Subdirectory in the Git repo for this entity type
    - ONE_FILE_PER_RECORD: Whether each record gets its own file
    - to_yaml_dict(): Convert entity to YAML-serializable dict
    - get_filename(): Get the filename for an entity
    """
    
    # Override in subclasses
    ENTITY_TYPE: str = ""
    SUBDIRECTORY: str = ""
    ONE_FILE_PER_RECORD: bool = True  # True = one file per record, False = all records in one file
    API_VERSION: str = "ontos/v1"
    # The file all records of the type shared before they had one each (#255), in
    # SUBDIRECTORY; a working copy that still has it is migrated (legacy_migration).
    LEGACY_SHARED_FILENAME: Optional[str] = None

    # The lifecycle entity type of a type with personal drafts (``draft_owner_id``)
    LIFECYCLE_ENTITY_TYPE: Optional[str] = None

    @classmethod
    def is_shared(cls, entity: T) -> bool:
        """May ``entity`` go to the shared Git repository? Not a personal draft
        (``version_visibility.is_personal_draft``): it is for its owner only."""
        if not getattr(entity, 'draft_owner_id', None):
            return True
        if cls.LIFECYCLE_ENTITY_TYPE is None:
            return False
        from src.common.version_visibility import is_personal_draft
        return not is_personal_draft(entity, cls.LIFECYCLE_ENTITY_TYPE)

    @classmethod
    @abstractmethod
    def to_yaml_dict(cls, entity: T) -> Dict[str, Any]:
        """Convert an entity to a YAML-serializable dictionary.
        
        Args:
            entity: The entity to convert
            
        Returns:
            Dictionary suitable for YAML serialization
        """
        pass
    
    @classmethod
    @abstractmethod
    def get_filename(cls, entity: T) -> str:
        """Get the filename for storing this entity.
        
        Args:
            entity: The entity to get filename for
            
        Returns:
            Filename (without path) for this entity
        """
        pass
    
    @classmethod
    def wrap_as_resource(cls, entity: T, data: Dict[str, Any]) -> Dict[str, Any]:
        """Wrap entity data in a Kubernetes-style resource format.
        
        Args:
            entity: The source entity
            data: The serialized entity data
            
        Returns:
            Resource-wrapped dictionary
        """
        return {
            "apiVersion": cls.API_VERSION,
            "kind": cls.ENTITY_TYPE,
            "metadata": cls._get_metadata(entity),
            "spec": data
        }
    
    @classmethod
    def _get_metadata(cls, entity: T) -> Dict[str, Any]:
        """Extract metadata from entity.
        
        Override in subclasses for entity-specific metadata extraction.
        
        Args:
            entity: The entity to extract metadata from
            
        Returns:
            Metadata dictionary
        """
        metadata: Dict[str, Any] = {}
        
        # Common metadata fields
        if hasattr(entity, 'id'):
            metadata['id'] = str(entity.id)
        if hasattr(entity, 'name'):
            metadata['name'] = entity.name
        if hasattr(entity, 'version'):
            metadata['version'] = entity.version
        if hasattr(entity, 'created_at') and entity.created_at:
            metadata['createdAt'] = entity.created_at.isoformat() if isinstance(entity.created_at, datetime) else str(entity.created_at)
        if hasattr(entity, 'updated_at') and entity.updated_at:
            metadata['updatedAt'] = entity.updated_at.isoformat() if isinstance(entity.updated_at, datetime) else str(entity.updated_at)
        
        return metadata
    
    @classmethod
    def serialize(cls, entity: T, wrap: bool = True) -> str:
        """Serialize an entity to YAML string.
        
        Args:
            entity: The entity to serialize
            wrap: Whether to wrap in resource format
            
        Returns:
            YAML string
        """
        data = cls.to_yaml_dict(entity)
        if wrap:
            data = cls.wrap_as_resource(entity, data)
        return yaml.dump(data, default_flow_style=False, sort_keys=False, allow_unicode=True)
    
    @classmethod
    def serialize_all(cls, entities: List[T], wrap: bool = True) -> str:
        """Serialize multiple entities to a YAML string.
        
        For ONE_FILE_PER_RECORD=False, this is used to create a single file.
        
        Args:
            entities: List of entities to serialize
            wrap: Whether to wrap in resource format
            
        Returns:
            YAML string containing all entities
        """
        if cls.ONE_FILE_PER_RECORD:
            # For multi-file entities, return YAML document stream
            docs = []
            for entity in entities:
                data = cls.to_yaml_dict(entity)
                if wrap:
                    data = cls.wrap_as_resource(entity, data)
                docs.append(data)
            return yaml.dump_all(docs, default_flow_style=False, sort_keys=False, allow_unicode=True)
        else:
            # For single-file entities, return a list
            items = []
            for entity in entities:
                data = cls.to_yaml_dict(entity)
                if wrap:
                    data = cls.wrap_as_resource(entity, data)
                items.append(data)
            return yaml.dump(
                {"apiVersion": cls.API_VERSION, "kind": f"{cls.ENTITY_TYPE}List", "items": items},
                default_flow_style=False,
                sort_keys=False,
                allow_unicode=True
            )


class FileModelRegistry:
    """Registry for file model classes.
    
    Provides a central place to look up file models by entity type.
    """
    
    _models: Dict[str, Type[FileModel]] = {}
    # entity type -> every record of it, read in a session (Sync All, #258)
    _fetchers: Dict[str, Callable[[Any], List[Any]]] = {}

    @classmethod
    def register_fetcher(cls, entity_type: str, fetcher: Callable[[Any], List[Any]]) -> None:
        """Register how all records of ``entity_type`` are read: ``fetcher(db)``."""
        cls._fetchers[entity_type] = fetcher

    @classmethod
    def get_fetcher(cls, entity_type: str) -> Optional[Callable[[Any], List[Any]]]:
        return cls._fetchers.get(entity_type)

    @classmethod
    def fetchers(cls) -> Dict[str, Callable[[Any], List[Any]]]:
        """The registered fetchers of the types that have a file model."""
        return {t: f for t, f in cls._fetchers.items() if t in cls._models}
    
    @classmethod
    def register(cls, model_class: Type[FileModel]) -> Type[FileModel]:
        """Register a file model class.
        
        Can be used as a decorator.
        
        Args:
            model_class: The file model class to register
            
        Returns:
            The registered class (for decorator usage)
        """
        entity_type = model_class.ENTITY_TYPE
        if entity_type:
            cls._models[entity_type] = model_class
            logger.debug(f"Registered file model for entity type: {entity_type}")
        return model_class
    
    @classmethod
    def get(cls, entity_type: str) -> Optional[Type[FileModel]]:
        """Get a file model class by entity type.
        
        Args:
            entity_type: The entity type to look up
            
        Returns:
            The file model class, or None if not found
        """
        return cls._models.get(entity_type)
    
    @classmethod
    def list_types(cls) -> List[str]:
        """List all registered entity types.
        
        Returns:
            List of entity type strings
        """
        return list(cls._models.keys())
    
    @classmethod
    def all(cls) -> Dict[str, Type[FileModel]]:
        """Get all registered file models.
        
        Returns:
            Dictionary of entity type to file model class
        """
        return dict(cls._models)


def register_file_model(cls: Type[FileModel]) -> Type[FileModel]:
    """Decorator to register a file model class."""
    return FileModelRegistry.register(cls)

