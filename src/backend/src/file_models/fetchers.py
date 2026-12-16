"""The fetchers of the file model types: every record of a type, for Sync All (#258).

Registered at start-up (``register_default_fetchers``); a manager can register
its own for a new type with ``FileModelRegistry.register_fetcher``.

They return personal drafts too (``draft_owner_id`` set): Sync All needs their
ids to keep their files, and skips writing them (``FileModel.is_shared``).
"""
from typing import Any, List

from sqlalchemy.orm import Session, selectinload

from src.file_models.base import FileModelRegistry


def _contracts(db: Session) -> List[Any]:
    from src.db_models.data_contracts import DataContractDb
    return db.query(DataContractDb).order_by(DataContractDb.name, DataContractDb.version).all()


def _products(db: Session) -> List[Any]:
    from src.db_models.data_products import DataProductDb
    return db.query(DataProductDb).order_by(DataProductDb.name, DataProductDb.version).all()


def _domains(db: Session) -> List[Any]:
    from src.db_models.data_domains import DataDomain
    return db.query(DataDomain).order_by(DataDomain.name).all()


def _roles(db: Session) -> List[Any]:
    from src.db_models.settings import AppRoleDb
    return db.query(AppRoleDb).order_by(AppRoleDb.name).all()


def _tag_namespaces(db: Session) -> List[Any]:
    from src.db_models.tags import TagNamespaceDb
    return (db.query(TagNamespaceDb).options(selectinload(TagNamespaceDb.tags))
            .order_by(TagNamespaceDb.name).all())


DEFAULT_FETCHERS = {
    'DataContract': _contracts,
    'DataProduct': _products,
    'DataDomain': _domains,
    'AppRole': _roles,
    'TagNamespace': _tag_namespaces,
}


def register_default_fetchers() -> None:
    """Register the fetcher of every built-in file model type (idempotent)."""
    for entity_type, fetcher in DEFAULT_FETCHERS.items():
        FileModelRegistry.register_fetcher(entity_type, fetcher)


register_default_fetchers()
