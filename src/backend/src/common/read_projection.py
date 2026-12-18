"""Read-only row values with the originating session for lifecycle resolution."""
from types import SimpleNamespace
from typing import Any


class ReadProjection(SimpleNamespace):
    __slots__ = ("_read_session", "__table__")

    def __init__(self, values: dict[str, Any], *, session: Any, table: Any):
        super().__init__(**values)
        self._read_session = session
        self.__table__ = table

    def __repr__(self):
        return f"<ReadProjection(table={self.__table__.name!r}, id={getattr(self, 'id', None)!r})>"
