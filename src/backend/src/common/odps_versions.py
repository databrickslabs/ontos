"""
ODPS version registry and feature-capability gating.

The Open Data Product Standard counterpart of ``odcs_versions``: which apiVersions
the app supports, which vendored JSON schema validates each, and which fields a
version has. A product stored as v1.0.0 exports as v1.0.0 without the v1.1.0-only
fields, so the export validates against its own version's schema.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from jsonschema import Draft201909Validator

from src.common.api_errors import CodedValueError

# Ordered oldest -> newest.
SUPPORTED_ODPS_VERSIONS = ["v1.0.0", "v1.1.0"]
LATEST_ODPS_VERSION = "v1.1.0"
# What a new product gets and what a product stored without a version exports as. Kept at
# v1.0.0: a product created in the app has no v1.1.0 field to carry.
DEFAULT_ODPS_VERSION = "v1.0.0"

_SCHEMA_DIR = Path(__file__).parent.parent / "schemas"
SCHEMA_FILE_BY_VERSION: Dict[str, Path] = {
    "v1.0.0": _SCHEMA_DIR / "odps-json-schema-v1.0.0.json",
    "v1.1.0": _SCHEMA_DIR / "odps-json-schema-v1.1.0.json",
}

# Minimum apiVersion at which each field group is valid. Anything not listed is valid
# at every supported version.
_FEATURE_MIN_VERSION: Dict[str, str] = {
    "element_id": "v1.1.0",   # `id` on ports, support channels, team members, SBOMs
    "deprecated": "v1.1.0",   # `deprecated` on the product and on ports
    "synonyms": "v1.1.0",     # `synonyms` on the product and output ports
    "context": "v1.1.0",      # `context` on the product and output ports
    "root_type": "v1.1.0",    # the product `type`
    "nested_id": "v1.1.0",    # `id`/`vendor` on custom properties, `id` on definitions
    "sbom_extras": "v1.1.0",  # `tags`, `customProperties`, `authoritativeDefinitions` on an SBOM
}

# Document names of the gated features, as a note names them
_FEATURE_NAMES: Dict[str, str] = {
    "element_id": "id", "deprecated": "deprecated", "synonyms": "synonyms",
    "context": "context", "nested_id": "id (custom properties, definitions)",
    "sbom_extras": "sbom tags, customProperties, authoritativeDefinitions",
}


class UnsupportedOdpsApiVersionError(CodedValueError):
    """An apiVersion outside the ODPS versions the app supports."""

    code = "odps_api_version_unsupported"

    def __init__(self, api_version: Any):
        super().__init__(
            f"apiVersion {api_version} is not a supported ODPS version",
            apiVersion=str(api_version),
        )


def _parse(version: Optional[str]) -> Tuple[int, ...]:
    parts = str(version or "").lstrip("vV").strip().split(".")
    nums = []
    for part in parts:
        if not part.isdigit():
            break
        nums.append(int(part))
    return tuple(nums) if nums else (0,)


def normalize(version: Optional[str]) -> str:
    """The supported apiVersion a stored value stands for (empty or unknown: the default)."""
    spelled = str(version).strip().lower() if version is not None else ""
    if spelled[:1].isdigit():
        spelled = f"v{spelled}"
    if spelled in ("v1", "v1.0"):
        spelled = "v1.0.0"
    return spelled if spelled in SUPPORTED_ODPS_VERSIONS else DEFAULT_ODPS_VERSION


def checked_api_version(value: Any) -> str:
    """The apiVersion of an imported document; a missing one is the default.

    Raises:
        UnsupportedOdpsApiVersionError: for a value outside the supported versions.
    """
    if value is None or str(value).strip() == "":
        return DEFAULT_ODPS_VERSION
    spelled = str(value).strip().lower()
    if spelled[:1].isdigit():
        spelled = f"v{spelled}"
    if spelled in ("v1", "v1.0"):  # short spellings of the first release, as files use them
        spelled = "v1.0.0"
    if spelled not in SUPPORTED_ODPS_VERSIONS:
        raise UnsupportedOdpsApiVersionError(value)
    return spelled


def supports(feature: str, version: Optional[str]) -> bool:
    """Whether ``feature`` is valid at ``version`` (unknown features always are)."""
    minimum = _FEATURE_MIN_VERSION.get(feature)
    return minimum is None or _parse(normalize(version)) >= _parse(minimum)


def schema_path_for(version: Optional[str]) -> Path:
    return SCHEMA_FILE_BY_VERSION[normalize(version)]


@lru_cache(maxsize=None)
def _validator(version: str) -> Draft201909Validator:
    schema = json.loads(schema_path_for(version).read_text(encoding="utf-8"))
    return Draft201909Validator(schema)


def validation_errors(document: Dict[str, Any], version: Optional[str] = None) -> List[str]:
    """The schema errors of ``document`` against its own apiVersion's schema, as
    ``At '<path>': <message>`` lines (empty when valid)."""
    target = normalize(version or document.get("apiVersion"))
    lines = []
    found = _validator(target).iter_errors(document)
    for error in sorted(found, key=lambda e: list(map(str, e.path))):
        where = " -> ".join(str(p) for p in error.absolute_path) or "root"
        lines.append(f"At '{where}': {error.message}")
    return lines


def _walk(node: Any, found: set) -> None:
    """Collect the gated features a document node (a port, a list of them) uses."""
    if isinstance(node, list):
        for item in node:
            _walk(item, found)
        return
    if not isinstance(node, dict):
        return
    for key in ("id", "deprecated", "synonyms", "context"):
        feature = "element_id" if key == "id" else key
        if node.get(key) not in (None, [], {}):
            found.add(feature)
    for key in ("customProperties", "authoritativeDefinitions"):
        for item in node.get(key) or []:
            if isinstance(item, dict) and (item.get("id") or item.get("vendor")):
                found.add("nested_id")


def unexported_features(document: Dict[str, Any]) -> List[str]:
    """The v1.1.0 fields a document of an older apiVersion holds, in ODPS spelling: Ontos
    keeps them, but the export of that apiVersion leaves them out."""
    version = normalize(document.get("apiVersion"))
    found: set = set()
    for key in ("deprecated", "synonyms", "context"):
        if document.get(key) not in (None, [], {}):
            found.add(key)
    for section in ("inputPorts", "outputPorts", "managementPorts", "support"):
        for item in document.get(section) or []:
            _walk(item, found)
    for member in (document.get("team") or {}).get("members") or []:
        _walk(member, found)
    for port in document.get("outputPorts") or []:
        for sbom in port.get("sbom") or []:
            if isinstance(sbom, dict) and any(
                    sbom.get(k) for k in ("tags", "customProperties", "authoritativeDefinitions")):
                found.add("sbom_extras")
            _walk({k: sbom.get(k) for k in ("id",)} if isinstance(sbom, dict) else None, found)
    _walk({k: document.get(k) for k in ("customProperties", "authoritativeDefinitions")}, found)
    return [
        _FEATURE_NAMES[f] for f in _FEATURE_NAMES if f in found and not supports(f, version)
    ]
