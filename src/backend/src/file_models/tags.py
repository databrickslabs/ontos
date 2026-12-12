"""File model for Tags YAML serialization."""

from typing import Any, Dict, List

from .base import FileModel, record_filename_stem, register_file_model
from src.db_models.tags import TagNamespaceDb, TagDb


@register_file_model
class TagFileModel(FileModel[TagNamespaceDb]):
    """File model for Tag Namespaces and their Tags.
    
    Each tag namespace is stored in its own YAML file with its tags, e.g.
    ``config/classification-namespace.yaml``.
    """
    
    ENTITY_TYPE = "TagNamespace"
    SUBDIRECTORY = "config"
    ONE_FILE_PER_RECORD = True
    LEGACY_SHARED_FILENAME = "tags.yaml"
    
    @classmethod
    def get_filename(cls, entity: TagNamespaceDb) -> str:
        """``<name>-namespace.yaml``: the files of several kinds share ``config/``."""
        return f"{record_filename_stem(entity.name, entity.id)}-namespace.yaml"
    
    @classmethod
    def to_yaml_dict(cls, entity: TagNamespaceDb) -> Dict[str, Any]:
        """Convert TagNamespace to YAML-serializable dictionary."""
        result: Dict[str, Any] = {
            'name': entity.name,
        }
        if entity.description:
            result['description'] = entity.description
        if entity.created_by:
            result['createdBy'] = entity.created_by
        if entity.tags:
            result['tags'] = cls._serialize_tags(entity.tags)
        return result

    @classmethod
    def _serialize_tags(cls, tags: List[TagDb]) -> List[Dict[str, Any]]:
        """Serialize the tags of a namespace, by name (a stable order for diffs)."""
        by_id = {tag.id: tag for tag in tags}
        result = []
        for tag in sorted(tags, key=lambda t: t.name or ''):
            t: Dict[str, Any] = {
                'name': tag.name,
            }
            if tag.description:
                t['description'] = tag.description
            if tag.possible_values:
                t['possibleValues'] = list(tag.possible_values)
            if tag.status:
                t['status'] = tag.status
            if tag.version:
                t['version'] = tag.version
            parent = by_id.get(tag.parent_id) if tag.parent_id else None
            if parent is not None:
                t['parent'] = parent.name
            result.append(t)
        return result
