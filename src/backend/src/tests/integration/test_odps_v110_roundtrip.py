"""ODPS v1.1.0 upload -> export fidelity (#1964).

Uploads the maximal ODPS v1.1.0 document (every field of the standard that Ontos stores),
exports it and compares both by field path: nothing is lost, the export validates against
the vendored v1.1.0 schema, a v1.0.0 product still exports as v1.0.0, and what an element
carries (id, tags, custom properties, definitions) survives an edit that doesn't name it.
"""
import json
from pathlib import Path

import jsonschema
import pytest
import yaml
from fastapi.testclient import TestClient

from src.tests.integration.test_odps_roundtrip_fidelity import _lost_paths

_DATA = Path(__file__).parent.parent / "data" / "odps"
_V110 = _DATA / "maximal.odps_v1_1_0.yaml"
_V100 = _DATA / "maximal.odps_v1_0_0.yaml"
_SCHEMAS = Path(__file__).parent.parent.parent / "schemas"


def _validate(document, version):
    schema = json.loads((_SCHEMAS / f"odps-json-schema-v{version}.json").read_text())
    errors = jsonschema.Draft201909Validator(schema).iter_errors(document)
    return [f"{list(e.absolute_path)}: {e.message}" for e in errors]


def _upload(client: TestClient, path: Path, **form):
    raw = path.read_bytes()
    resp = client.post(
        "/api/data-products/upload",
        files={"files": (path.name, raw, "application/x-yaml")},
        data={"create_missing_domains": "true", "adopt_ids": "true", **form},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["created"] == 1, resp.text
    return yaml.safe_load(raw), body["created_ids"][0], body


def _export(client, product_id):
    resp = client.get(f"/api/data-products/{product_id}/odps/export")
    assert resp.status_code == 200, resp.text
    return yaml.safe_load(resp.content)


@pytest.fixture
def uploaded(client: TestClient):
    return _upload(client, _V110)


def test_the_maximal_v110_document_exports_without_loss(client, uploaded):
    sent, product_id, _ = uploaded
    exported = _export(client, product_id)
    assert _lost_paths(sent, exported) == set()


def test_the_v110_export_validates_against_the_v110_schema(client, uploaded):
    _, product_id, _ = uploaded
    exported = _export(client, product_id)
    assert exported["apiVersion"] == "v1.1.0"
    assert _validate(exported, "1.1.0") == []


def test_an_upload_of_a_complete_v110_document_has_nothing_to_note(client, uploaded):
    _, _, body = uploaded
    assert body["items"][0].get("code") is None


def test_the_port_ids_and_metadata_are_on_the_api_model(client, uploaded):
    _, product_id, _ = uploaded
    product = client.get(f"/api/data-products/{product_id}").json()
    out = product["outputPorts"][0]
    assert out["elementId"] == "out-1"
    assert out["id"] != "out-1"  # the stored row's id, which relationships point at
    assert out["deprecated"] is True
    assert out["tags"] == ["out-tag"]
    assert out["synonyms"][0]["synonym"] == "Order Facts"
    assert out["customProperties"][0]["elementId"] == "cp-out-1"
    assert out["sbom"][0]["elementId"] == "sbom-1"
    assert product["inputPorts"][1].get("version") is None
    assert product["inputPorts"][1].get("contractId") is None


def test_a_port_with_only_a_name_and_an_sbom_without_url_survive(client, uploaded):
    _, product_id, _ = uploaded
    exported = _export(client, product_id)
    assert exported["inputPorts"][1] == {"id": "in-2", "name": "in-name-only"}
    assert {"id": "sbom-2", "type": "internal"} in exported["outputPorts"][0]["sbom"]


def test_the_root_type_is_the_product_type_in_the_configurable_types(client, uploaded):
    _, product_id, _ = uploaded
    product = client.get(f"/api/data-products/{product_id}").json()
    props = {c["property"]: c["value"] for c in product["customProperties"]}
    assert props["productType"] == "source-aligned"
    exported = _export(client, product_id)
    assert exported["type"] == "sourceAligned"
    assert "productType" not in {c["property"] for c in exported["customProperties"]}


def test_an_edit_that_does_not_name_the_metadata_keeps_it(client, uploaded):
    sent, product_id, _ = uploaded
    product = client.get(f"/api/data-products/{product_id}").json()
    # What the UI sends back for a port it edits: the fields of its form
    product["outputPorts"] = [
        {"id": p["id"], "name": p["name"], "version": p["version"],
         "contractId": p["contractId"], "description": "edited"}
        for p in product["outputPorts"]
    ]
    resp = client.put(f"/api/data-products/{product_id}", json=product)
    assert resp.status_code == 200, resp.text
    exported = _export(client, product_id)
    out = exported["outputPorts"][0]
    assert out["description"] == "edited"
    assert out["id"] == "out-1"
    assert out["tags"] == ["out-tag"]
    assert out["synonyms"] == sent["outputPorts"][0]["synonyms"]
    assert out["context"] == sent["outputPorts"][0]["context"]


def test_a_new_version_keeps_the_metadata(client, uploaded):
    sent, product_id, _ = uploaded
    resp = client.post(f"/api/data-products/{product_id}/versions", json={"new_version": "4.0.0"})
    assert resp.status_code == 201, resp.text
    exported = _export(client, resp.json()["id"])
    assert exported["synonyms"] == sent["synonyms"]
    assert exported["context"] == sent["context"]
    assert exported["support"][0]["id"] == "sup-1"
    assert exported["team"]["members"][0]["id"] == "member-1"
    assert exported["team"]["tags"] == ["team-tag"]


def test_re_importing_a_v110_export_keeps_the_metadata(client, uploaded):
    sent, product_id, _ = uploaded
    exported = _export(client, product_id)
    resp = client.post(
        "/api/data-products/upload",
        files={"files": ("re.yaml", yaml.safe_dump(exported).encode(), "application/x-yaml")},
        data={"on_duplicate": "new"},
    )
    assert resp.status_code == 200, resp.text
    again = _export(client, resp.json()["created_ids"][0])
    assert _lost_paths(sent, again) == {"id"}  # the copy has an id of its own


def test_a_v100_document_still_exports_as_v100(client):
    _, product_id, _ = _upload(client, _V100)
    exported = _export(client, product_id)
    assert exported["apiVersion"] == "v1.0.0"
    assert _validate(exported, "1.0.0") == []


def test_a_v100_document_with_v110_fields_is_kept_but_exported_without_them(client, tmp_path):
    doc = yaml.safe_load(_V110.read_text())
    doc["apiVersion"] = "v1.0.0"
    doc["id"] = "d0d0d0d0-0000-4000-8000-000000000004"
    # A port with only a name and an SBOM without url are not valid in v1.0.0
    del doc["inputPorts"][1]
    del doc["outputPorts"][0]["sbom"][1]
    path = tmp_path / "old.yaml"
    path.write_text(yaml.safe_dump(doc))
    _, product_id, body = _upload(client, path)
    note = body["items"][0]
    assert note["code"] == "odps_fields_not_exported"
    assert note["params"]["apiVersion"] == "v1.0.0"
    assert note["params"]["latestVersion"] == "v1.1.0"
    exported = _export(client, product_id)
    assert exported["apiVersion"] == "v1.0.0"
    assert _validate(exported, "1.0.0") == []
    assert "context" not in exported and "synonyms" not in exported
    assert exported["customProperties"][0].get("id") is None
    # the tags and custom properties a v1.0.0 port may carry stay
    assert exported["inputPorts"][0]["tags"] == ["in-tag"]


def test_an_unsupported_api_version_is_refused_with_a_code(client, tmp_path):
    doc = yaml.safe_load(_V110.read_text())
    doc["apiVersion"] = "v9.9.9"
    path = tmp_path / "future.yaml"
    path.write_text(yaml.safe_dump(doc))
    resp = client.post(
        "/api/data-products/upload",
        files={"files": (path.name, path.read_bytes(), "application/x-yaml")},
    )
    item = resp.json()["items"][0]
    assert item["status"] == "failed"
    assert item["code"] == "odps_api_version_unsupported"
    assert item["params"] == {"apiVersion": "v9.9.9"}
