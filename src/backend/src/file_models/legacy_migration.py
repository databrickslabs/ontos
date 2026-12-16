"""One-off migration of the shared files of domains, roles and tags (#255).

Before #255, all data domains, app roles and tag namespaces each went to one file
(``config/domains.yaml``, ``config/roles.yaml``, ``config/tags.yaml``), and a change
overwrote that file with the changed record alone (as a raw dump of the ORM object).
Those files never held the full set, so they aren't read back: the records are
written again from the database, one file each, and the shared file is removed.
The changes stay in the working copy, uncommitted, like every delivery.

A working copy without a shared file is left alone, so running it again (each
start, clone and pull) does nothing once a repository is migrated. It runs only
while the indirect delivery is on (nothing else wrote those files), and a file of
that name that isn't one the delivery wrote (a top-level ``entity:`` key) is left
alone too.
"""
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy.orm import Session, selectinload

from src.common.logging import get_logger
from src.file_models.base import FileModel, FileModelRegistry

logger = get_logger(__name__)

# What the delivery wrote to a shared file: ``{'entity': <record>}``, dumped
_LEGACY_SHAPE = re.compile(r'^entity:', re.MULTILINE)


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


# The records of each entity type that had a shared file
_RECORDS: Dict[str, Callable[[Session], List[Any]]] = {
    'DataDomain': _domains,
    'AppRole': _roles,
    'TagNamespace': _tag_namespaces,
}


@dataclass
class LegacyMigrationResult:
    """The shared files removed, the record files written, and what failed."""

    migrated: List[str] = field(default_factory=list)
    written: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {"migrated": self.migrated, "written": self.written, "errors": self.errors}


def migrate_legacy_shared_files(git_service: Any, db: Session) -> LegacyMigrationResult:
    """Replace each shared file still in the working copy by one file per record.

    A shared file is removed only once every record of its type is written; when
    one isn't, the shared file stays (and the next run tries again).
    """
    result = LegacyMigrationResult()
    if git_service is None or not git_service.is_cloned:
        return result
    for file_model in FileModelRegistry.all().values():
        legacy = file_model.LEGACY_SHARED_FILENAME
        records = _RECORDS.get(file_model.ENTITY_TYPE)
        if not legacy or records is None:
            continue
        subdir = file_model.SUBDIRECTORY
        if not git_service.has_file(legacy, subdir=subdir):
            continue
        if not _is_legacy_file(git_service, legacy, subdir):
            logger.info("Leaving %s/%s alone: not a shared file the delivery wrote", subdir, legacy)
            continue
        written = _write_records(git_service, db, file_model, records, result)
        if written is None:
            continue
        path = f"{subdir}/{legacy}"
        # Gone already counts: another run (a second worker) may have removed it
        if git_service.delete_file(legacy, subdir=subdir) or not git_service.has_file(legacy, subdir=subdir):
            result.migrated.append(path)
            result.written.extend(written)
            logger.info("Migrated %s to %d per-record file(s)", path, len(written))
        else:
            result.errors.append(path)
    return result


def _is_legacy_file(git_service: Any, filename: str, subdir: str) -> bool:
    """Does ``filename`` look like a shared file the delivery wrote before #255?"""
    try:
        text = git_service.load_text(filename, subdir=subdir)
    except Exception:
        logger.warning("Could not read %s/%s", subdir, filename, exc_info=True)
        return False
    return bool(text and _LEGACY_SHAPE.search(text))


def _write_records(
    git_service: Any,
    db: Session,
    file_model: type[FileModel],
    records: Callable[[Session], List[Any]],
    result: LegacyMigrationResult,
) -> Optional[List[str]]:
    """Write a file for each record of ``file_model``'s type; None when one failed.

    Two records whose names make one file name (``HR`` and ``hr``) can't both be
    written: the second is an error, not written over the first.
    """
    subdir = file_model.SUBDIRECTORY
    written: List[str] = []
    taken: Dict[str, Any] = {}
    failed = False
    try:
        entities = records(db)
    except Exception:
        logger.error("Could not read the %s records to migrate", file_model.ENTITY_TYPE, exc_info=True)
        result.errors.append(f"{subdir}/{file_model.LEGACY_SHARED_FILENAME}")
        return None
    for entity in entities:
        filename = None
        try:
            filename = file_model.get_filename(entity)
            if filename in taken:
                logger.error("Not migrating %s %s: %s/%s is the file of %s already",
                             file_model.ENTITY_TYPE, getattr(entity, 'id', None), subdir,
                             filename, taken[filename])
                saved = False
            else:
                document = file_model.wrap_as_resource(entity, file_model.to_yaml_dict(entity))
                saved = git_service.save_yaml(filename, document, subdir=subdir)
                if saved:
                    taken[filename] = getattr(entity, 'id', None)
        except Exception:
            logger.error("Could not write the file of %s %s", file_model.ENTITY_TYPE,
                         getattr(entity, 'id', None), exc_info=True)
            saved = False
        if saved:
            written.append(f"{subdir}/{filename}")
        else:
            failed = True
            result.errors.append(f"{subdir}/{filename or getattr(entity, 'id', '?')}")
    return None if failed else written


def run_legacy_migration(git_service: Any, db: Optional[Session] = None) -> Optional[LegacyMigrationResult]:
    """``migrate_legacy_shared_files`` in ``db`` (else a session of its own), never
    raising: it runs at start-up and after a clone or pull, which it mustn't fail.
    None while the indirect delivery is off."""
    try:
        from src.common.config import get_settings
        if not getattr(get_settings(), 'DELIVERY_MODE_INDIRECT', False):
            return None
        if db is not None:
            return migrate_legacy_shared_files(git_service, db)
        from src.common.database import get_session_factory
        with get_session_factory()() as own:
            return migrate_legacy_shared_files(git_service, own)
    except Exception:
        logger.warning("Migrating the shared domain, role and tag files failed", exc_info=True)
        return None
