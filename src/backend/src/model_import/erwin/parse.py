"""Entry point: parse an erwin model export into the IR."""
from __future__ import annotations

import os
from typing import IO

from src.model_import.erwin.builder import build_model
from src.model_import.erwin.ir import ErwinModel
from src.model_import.erwin.json_reader import read_erwin_json
from src.model_import.erwin.xml_reader import ErwinParseError, read_erwin_xml

# A native .erwin file is a proprietary binary (only readable through erwin's
# Windows COM API). Tell the user how to export instead of failing on "invalid XML".
_EXPORT_HINT = (
    "Export the model from erwin Data Modeler with File → Save As → XML "
    "(\"XML Standard\") or JSON, and upload the .xml or .json file."
)


# JSON is read into memory whole (the XML reader streams), so it gets its own,
# lower limit. erwin's JSON is ~4x denser than its XML for the same model.
MODEL_IMPORT_MAX_JSON_BYTES = int(os.environ.get("MODEL_IMPORT_MAX_JSON_BYTES", str(50 * 1024 * 1024)))


def detect_format(head: bytes) -> str:
    """'xml' | 'json' | 'unknown' from the first bytes of a file."""
    text = head.lstrip(b"\xef\xbb\xbf").lstrip()
    if text.startswith(b"<"):
        return "xml"
    if text[:1] in (b"{", b"["):
        return "json"
    return "unknown"


def parse_erwin(stream: IO[bytes]) -> ErwinModel:
    """Parse an erwin export from a seekable binary stream.

    Raises ``ErwinParseError`` for anything that is not a readable export.
    """
    head = stream.read(512)
    stream.seek(0)
    fmt = detect_format(head)
    if fmt == "json":
        size = stream.seek(0, os.SEEK_END)
        stream.seek(0)
        if size > MODEL_IMPORT_MAX_JSON_BYTES:
            raise ErwinParseError(
                f"erwin JSON exports are limited to {MODEL_IMPORT_MAX_JSON_BYTES // (1024 * 1024)} MiB. "
                "Export the model as XML (\"XML Standard\") instead; XML has a higher limit."
            )
        return build_model(read_erwin_json(stream), source_format="erwin_json")
    if fmt != "xml":
        raise ErwinParseError("Not an erwin XML or JSON export. " + _EXPORT_HINT)
    raw = read_erwin_xml(stream)
    return build_model(raw, source_format="erwin_xml")
