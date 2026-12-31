"""ODPS version registry, per-element extras and the import payload (#1964)."""
import json

import pytest

from src.common import odps_extras, odps_versions
from src.common.odps_versions import UnsupportedOdpsApiVersionError


def test_every_supported_version_has_a_vendored_schema_that_lists_it():
    for version in odps_versions.SUPPORTED_ODPS_VERSIONS:
        path = odps_versions.schema_path_for(version)
        schema = json.loads(path.read_text())
        assert version in schema["properties"]["apiVersion"]["enum"]


def test_the_latest_version_is_the_newest_of_the_schemas():
    schema = json.loads(odps_versions.schema_path_for("v1.1.0").read_text())
    assert schema["properties"]["apiVersion"]["default"] == odps_versions.LATEST_ODPS_VERSION


@pytest.mark.parametrize("value,expected", [
    (None, "v1.0.0"), ("", "v1.0.0"), ("v1.1.0", "v1.1.0"), ("1.1.0", "v1.1.0"),
    (" V1.0.0 ", "v1.0.0"), ("v1", "v1.0.0"),
])
def test_an_imported_api_version_is_checked_and_spelled_as_odps(value, expected):
    assert odps_versions.checked_api_version(value) == expected


@pytest.mark.parametrize("value", ["v0.9.0", "v2.0.0", "latest", 3])
def test_an_unsupported_api_version_is_a_coded_error(value):
    with pytest.raises(UnsupportedOdpsApiVersionError) as error:
        odps_versions.checked_api_version(value)
    assert error.value.code == "odps_api_version_unsupported"
    assert error.value.params == {"apiVersion": str(value)}


def test_the_v110_fields_are_gated_by_version():
    for feature in ("element_id", "deprecated", "synonyms", "context", "root_type", "nested_id",
                    "sbom_extras"):
        assert not odps_versions.supports(feature, "v1.0.0")
        assert not odps_versions.supports(feature, None)
        assert odps_versions.supports(feature, "v1.1.0")
    assert odps_versions.supports("something_else", "v1.0.0")


def test_a_v100_document_with_v110_fields_names_the_ones_its_export_leaves_out():
    doc = {
        "apiVersion": "v1.0.0", "id": "x", "context": {"instructions": "i"},
        "customProperties": [{"property": "a", "value": 1, "vendor": "atlan"}],
        "inputPorts": [{"id": "p", "name": "n", "deprecated": True}],
        "outputPorts": [{"name": "o", "synonyms": [{"synonym": "s"}], "sbom": [
            {"url": "u", "tags": ["t"]}]}],
        "team": {"members": [{"username": "u", "id": "m"}]},
    }
    assert set(odps_versions.unexported_features(doc)) == {
        "context", "deprecated", "synonyms", "id", "id (custom properties, definitions)",
        "sbom tags, customProperties, authoritativeDefinitions",
    }
    assert odps_versions.unexported_features({**doc, "apiVersion": "v1.1.0"}) == []
    assert odps_versions.unexported_features({"apiVersion": "v1.0.0", "id": "x"}) == []


def test_validation_errors_use_the_schema_of_the_apiversion():
    doc = {"apiVersion": "v1.1.0", "kind": "DataProduct", "id": "x",
           "inputPorts": [{"name": "only"}]}
    assert odps_versions.validation_errors(doc) == []
    assert odps_versions.validation_errors({**doc, "apiVersion": "v1.0.0"})  # no status, no version


def test_extras_keep_only_what_an_element_carries():
    assert odps_extras.extras_json({}) is None
    assert odps_extras.extras_json({"tags": [], "customProperties": None}) is None
    stored = odps_extras.extras_json(
        {"element_id": 7, "tags": ["a"], "deprecated": False, "context": {"instructions": "i"}})
    assert odps_extras.read_extras(stored) == {
        "id": "7", "tags": ["a"], "deprecated": False, "context": {"instructions": "i"}}


def test_an_update_changes_the_extras_it_names_and_keeps_the_others():
    stored = odps_extras.extras_json(
        {"element_id": "x", "tags": ["a"], "synonyms": [{"synonym": "s"}]})
    assert odps_extras.merge_extras(stored, {"name": "no extras"}) == stored
    merged = odps_extras.read_extras(odps_extras.merge_extras(stored, {"tags": ["b"]}))
    assert merged == {"id": "x", "tags": ["b"], "synonyms": [{"synonym": "s"}]}
    cleared = odps_extras.read_extras(
        odps_extras.merge_extras(stored, {"tags": [], "element_id": None}))
    assert cleared == {"synonyms": [{"synonym": "s"}]}


def test_unreadable_stored_extras_read_as_none():
    assert odps_extras.read_extras("not json") == {}
    assert odps_extras.read_extras("[1]") == {}
    assert odps_extras.read_extras(None) == {}


def test_the_import_payload_moves_element_ids_but_not_contract_ids():
    doc = {
        "id": "root", "inputPorts": [{"id": "i", "name": "n"}],
        "outputPorts": [{"id": "o", "name": "n", "sbom": [{"id": "s", "url": "u"}],
                         "inputContracts": [{"id": "contract", "version": "1"}]}],
        "managementPorts": [{"id": "m", "name": "n", "content": "c"}],
        "support": [{"id": "su", "channel": "c", "url": "u"}],
        "team": {"members": [{"id": "me", "username": "u"}]},
        "customProperties": [{"id": "cp", "property": "p", "value": 1}],
    }
    payload = odps_extras.import_payload(doc)
    assert payload["id"] == "root"
    assert payload["inputPorts"] == [{"name": "n", "element_id": "i"}]
    assert payload["outputPorts"][0]["element_id"] == "o"
    assert payload["outputPorts"][0]["sbom"] == [{"url": "u", "element_id": "s"}]
    assert payload["outputPorts"][0]["inputContracts"] == [{"id": "contract", "version": "1"}]
    assert payload["managementPorts"][0]["element_id"] == "m"
    assert payload["support"][0]["element_id"] == "su"
    assert payload["team"]["members"][0]["element_id"] == "me"
    assert payload["customProperties"] == doc["customProperties"]  # the model reads its id
    assert doc["inputPorts"] == [{"id": "i", "name": "n"}]  # the document is left as it was
