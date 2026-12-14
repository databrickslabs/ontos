"""The upload routes delete an uploaded file after a failed create only when no stored
document row points to it (#1801 review).

The document row commits before its change-log entry, so a failure in the change log
leaves a committed row that needs the file. The test harness's session doesn't really
commit, so these use a file-backed SQLite database and read it from a second session,
as a separate request would.
"""
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import src.db_models  # noqa: F401  (registers every table on Base.metadata)
from src.common.database import Base
from src.controller.metadata_manager import MetadataManager
from src.db_models.metadata import DocumentMetadataDb
from src.models.metadata import DocumentCreate

PATH = "/Volumes/c/s/v/uploads/asset/a-1/" + "b" * 32 + "/snapshot.png"


@pytest.fixture
def sessions(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'uploads.db'}")
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    writer, reader = factory(), factory()
    yield writer, reader
    writer.close()
    reader.close()
    engine.dispose()


def _create(manager, db, *, shared=False):
    data = DocumentCreate(entity_id="a-1", entity_type="asset", title="Snapshot", is_shared=shared)
    create = manager.create_shared_document_record if shared else manager.create_document_record
    return create(db, data=data, filename="snapshot.png", content_type="image/png",
                  size_bytes=4, storage_path=PATH, user_email="ana@example.com")


def _rows(reader):
    reader.expire_all()
    return reader.query(DocumentMetadataDb).filter(DocumentMetadataDb.storage_path == PATH).count()


@pytest.mark.parametrize("shared", [False, True])
def test_a_failing_change_log_keeps_the_file_of_the_stored_row(sessions, monkeypatch, shared):
    writer, reader = sessions
    manager = MetadataManager()
    ws = MagicMock()

    def _fail(*_args, **_kwargs):
        raise RuntimeError("change log down")

    monkeypatch.setattr(manager, "_log_change", _fail)
    with pytest.raises(RuntimeError):
        _create(manager, writer, shared=shared)

    assert manager.delete_unreferenced_upload(writer, ws, PATH) is False
    ws.files.delete.assert_not_called()
    assert _rows(reader) == 1  # the committed row still points to the file


def test_a_failure_before_the_row_deletes_the_file(sessions, monkeypatch):
    writer, reader = sessions
    manager = MetadataManager()
    ws = MagicMock()

    def _fail(*_args, **_kwargs):
        raise RuntimeError("database down")

    monkeypatch.setattr(manager, "_add_document_row", _fail)
    with pytest.raises(RuntimeError):
        _create(manager, writer)

    assert manager.delete_unreferenced_upload(writer, ws, PATH) is True
    ws.files.delete.assert_called_once_with(PATH)
    assert _rows(reader) == 0


def test_the_file_is_kept_when_the_row_cant_be_checked(sessions, monkeypatch):
    writer, _ = sessions
    manager = MetadataManager()
    ws = MagicMock()

    def _fail(*_args, **_kwargs):
        raise RuntimeError("database down")

    monkeypatch.setattr(MetadataManager, "_storage_path_in_use", staticmethod(_fail))
    assert manager.delete_unreferenced_upload(writer, ws, PATH) is False
    ws.files.delete.assert_not_called()
