"""ODCS value exchange of contract compliance templates: the pure helpers (#2157)."""
import json

import pytest

from src.common.compliance_completeness import CompletenessResult
from src.controller import contract_compliance_exchange as exchange
from src.controller.compliance_templates_manager import (
    ComplianceIncompleteError,
    raise_if_incomplete,
)

VALUES = exchange.COMPLIANCE_VALUES_PROPERTY
UNMATCHED = exchange.UNMATCHED_VALUES_PROPERTY


def _failed():
    return CompletenessResult(passed=False, missing=["Usage"], messages=["'Usage' is required."])


@pytest.mark.parametrize("entity_type, action, lead", [
    ("data_contract", "publish", "Cannot publish:"),
    ("data_contract", "reactivate", "Cannot reactivate the contract:"),
    ("data_product", "reactivate", "Cannot reactivate the product:"),
    ("data_product", "publish", "Cannot publish:"),
])
def test_the_gate_names_the_entity_and_keeps_the_same_coded_params(entity_type, action, lead):
    with pytest.raises(ComplianceIncompleteError) as raised:
        raise_if_incomplete(_failed(), action=action, entity_type=entity_type)

    assert str(raised.value).startswith(lead)
    assert raised.value.code == "compliance_incomplete"
    assert raised.value.params == {"missing": "Usage", "action": action}


def test_a_passing_result_raises_nothing():
    raise_if_incomplete(CompletenessResult(passed=True), entity_type="data_contract")


def test_the_entry_is_read_from_the_list_dict_and_text_forms():
    expected = {"usage": "reporting"}
    assert exchange.read_entry([{"property": VALUES, "value": expected}]) == expected
    assert exchange.read_entry({VALUES: expected}) == expected
    assert exchange.read_entry([{"property": VALUES, "value": json.dumps(expected)}]) == expected
    assert exchange.read_entry([{"property": UNMATCHED, "value": expected}], UNMATCHED) == expected


@pytest.mark.parametrize("props", [
    None, [], [{"property": VALUES, "value": "not json"}], [{"property": VALUES, "value": [1]}],
    [{"property": "other", "value": {"a": 1}}],
])
def test_a_missing_or_malformed_entry_reads_as_none(props):
    assert exchange.read_entry(props) is None


def test_an_entry_over_the_caps_is_ignored():
    too_many = {f"k{i}": 1 for i in range(exchange.MAX_ENTRY_KEYS + 1)}
    too_big = {"k": "x" * (exchange.MAX_ENTRY_BYTES + 1)}
    assert exchange.read_entry([{"property": VALUES, "value": too_many}]) is None
    assert exchange.read_entry([{"property": VALUES, "value": too_big}]) is None
    assert exchange.read_entry([{"property": VALUES, "value": json.dumps(too_big)}]) is None


def test_take_entries_detaches_both_entries_and_keeps_the_other_properties():
    odcs = {"customProperties": [
        {"property": "owner", "value": "x"},
        {"property": VALUES, "value": {"usage": "a"}},
        {"property": UNMATCHED, "value": {"old": 1}},
    ]}

    values, carried = exchange.take_entries(odcs)

    assert (values, carried) == ({"usage": "a"}, {"old": 1})
    assert odcs["customProperties"] == [{"property": "owner", "value": "x"}]


def test_take_entries_handles_the_legacy_dict_form_and_no_properties():
    odcs = {"custom_properties": {"owner": "x", VALUES: {"usage": "a"}}}
    assert exchange.take_entries(odcs) == ({"usage": "a"}, None)
    assert odcs["custom_properties"] == {"owner": "x"}
    assert exchange.take_entries({}) == (None, None)


def test_export_replaces_the_stored_entry_with_the_live_values_and_keeps_the_unmatched():
    doc = {"customProperties": [
        {"property": "owner", "value": "x"},
        {"property": VALUES, "value": {"stale": 1}},
        {"property": UNMATCHED, "value": {"old": 1}},
    ]}

    exchange.apply_to_document(doc, {"usage": "a"}, readable=True)

    assert doc["customProperties"] == [
        {"property": "owner", "value": "x"},
        {"property": UNMATCHED, "value": {"old": 1}},
        {"property": VALUES, "value": {"usage": "a"}},
    ]


def test_export_without_read_rights_leaves_both_entries_out_and_drops_an_empty_list():
    doc = {"customProperties": [
        {"property": VALUES, "value": {"stale": 1}},
        {"property": UNMATCHED, "value": {"old": 1}},
    ]}

    exchange.apply_to_document(doc, {"usage": "a"}, readable=False)

    assert "customProperties" not in doc


def test_export_without_live_values_removes_a_stale_entry():
    doc = {"customProperties": [{"property": VALUES, "value": {"stale": 1}}]}
    exchange.apply_to_document(doc, None, readable=True)
    assert "customProperties" not in doc


def test_a_non_mapping_upload_is_rolled_back():
    """Detaching the entries runs inside the upload's try: a bad input gets its rollback."""
    from pathlib import Path
    from unittest.mock import MagicMock

    from src.controller.data_contracts_manager import DataContractsManager

    db = MagicMock()
    with pytest.raises(AttributeError):
        DataContractsManager(data_dir=Path("/tmp")).create_from_upload(db, ["not", "a mapping"])
    db.rollback.assert_called_once()


@pytest.mark.parametrize("props, found, left", [
    ([{"property": "tier", "value": "gold"}, {"property": VALUES, "value": {"a": 1}},
      {"property": UNMATCHED, "value": {"b": 2}}], [VALUES, UNMATCHED],
     [{"property": "tier", "value": "gold"}]),
    ({"tier": "gold", UNMATCHED: "{}"}, [UNMATCHED], {"tier": "gold"}),
    (None, [], None),
])
def test_pop_entries_removes_both_entries_in_place(props, found, left):
    assert sorted(exchange.pop_entries(props)) == sorted(found)
    assert props == left
