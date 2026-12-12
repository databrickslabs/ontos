"""ODCS column type options round-trip through import and export (#1635, #1806).

A contract imported with flat type options on its columns (``maxLength``,
``format``, ``minimum`` ...) is exported with them under ``logicalTypeOptions``,
whatever the ``apiVersion`` spelling it came with (``3.0.2`` without the leading
``v``, ``v3.0.2`` or ``v3.1.0``), and the export writes the ``v``-prefixed
``apiVersion``.

The unit test ``test_odcs_logical_type_options.py`` checks the manager; this
checks the routes of a running app (and, run after an upgrade, its database).
Both import paths are covered: the file upload and the pasted-JSON import.
"""
import io
import json
import uuid

import pytest
import yaml

E2E_PREFIX = "e2e-odcs-opts-"

# column -> (logicalType, flat type options). No timestamp column: ODCS v3.0.2
# has no `timestamp` logicalType.
COLUMNS = {
    "code": ("string", {"minLength": 2, "maxLength": 8, "pattern": "^[A-Z]+$"}),
    "day": ("date", {"format": "yyyy-MM-dd"}),
    "amount": ("number", {"minimum": 0, "maximum": 100}),
    "tags": ("array", {"minItems": 1, "maxItems": 3}),
}

# imported apiVersion -> exported apiVersion
API_VERSIONS = {"3.0.2": "v3.0.2", "v3.0.2": "v3.0.2", "v3.1.0": "v3.1.0"}


def _uid() -> str:
    return uuid.uuid4().hex[:8]


def _contract(api_version: str) -> dict:
    name = f"{E2E_PREFIX}{api_version.replace('.', '-')}-{_uid()}"
    properties = []
    for column, (logical_type, options) in COLUMNS.items():
        prop = {"name": column, "logicalType": logical_type, **options}
        if logical_type == "array":
            prop["items"] = {"logicalType": "string"}
        properties.append(prop)
    return {
        "kind": "DataContract",
        "apiVersion": api_version,
        "id": name,
        "name": name,
        "version": "1.0.0",
        "status": "draft",
        "description": {"purpose": "E2E type-options round trip"},
        "schema": [{"name": "orders", "physicalName": "orders", "properties": properties}],
    }


def _created_id(resp, name: str) -> str:
    assert resp.status_code == 200, f"Import failed: {resp.status_code} {resp.text[:400]}"
    body = resp.json()
    assert body.get("created") == 1, f"Expected one created contract: {body}"
    item = body["items"][0]
    assert item["status"] == "created" and item["source_id"] == name, item
    return item["entity_id"]


def _upload(api, url, contract: dict) -> str:
    content = yaml.safe_dump(contract, sort_keys=False).encode("utf-8")
    resp = api.post(
        url("/api/data-contracts/upload"),
        files={"files": (f"{contract['name']}.yaml", io.BytesIO(content), "application/x-yaml")},
        # None drops the session's JSON Content-Type so requests sets the multipart one
        headers={"Content-Type": None},
    )
    return _created_id(resp, contract["name"])


def _paste(api, url, contract: dict) -> str:
    resp = api.post(url("/api/data-contracts/odcs/import"), data=json.dumps(contract))
    return _created_id(resp, contract["name"])


IMPORTS = {"upload": _upload, "paste": _paste}


class TestOdcsTypeOptionsRoundTrip:

    @pytest.fixture(autouse=True)
    def _cleanup(self, api, url):
        self._to_delete: list[str] = []
        yield
        for contract_id in reversed(self._to_delete):
            api.delete(url(f"/api/data-contracts/{contract_id}"))

    @pytest.mark.crud
    @pytest.mark.parametrize("route", sorted(IMPORTS))
    @pytest.mark.parametrize("api_version", sorted(API_VERSIONS))
    def test_flat_options_export_under_logical_type_options(self, api, url, api_version, route):
        contract = _contract(api_version)
        contract_id = IMPORTS[route](api, url, contract)
        self._to_delete.append(contract_id)

        resp = api.get(url(f"/api/data-contracts/{contract_id}/odcs/export"))
        assert resp.status_code == 200, f"Export failed: {resp.status_code} {resp.text[:400]}"
        exported = yaml.safe_load(resp.text)

        assert exported.get("apiVersion") == API_VERSIONS[api_version], (
            f"apiVersion {api_version!r} exported as {exported.get('apiVersion')!r}"
        )
        schemas = exported.get("schema") or []
        assert [s.get("name") for s in schemas] == ["orders"], schemas
        columns = {p["name"]: p for p in schemas[0].get("properties") or []}
        assert set(columns) == set(COLUMNS), columns

        for column, (logical_type, options) in COLUMNS.items():
            prop = columns[column]
            assert prop.get("logicalType") == logical_type, prop
            assert prop.get("logicalTypeOptions") == options, (
                f"{api_version} via {route}: {column} options {prop.get('logicalTypeOptions')!r}, "
                f"expected {options!r}"
            )
            flat = set(options) & set(prop)
            assert not flat, f"{api_version} via {route}: {column} still has flat options {flat}"
