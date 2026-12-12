"""The description change type of the delivery service (#1702, slice 4).

Direct sets the Unity Catalog comment as the app's service principal, Indirect
writes the table's YAML file in the Git working copy, Manual returns the
``COMMENT ON`` statement to run.
"""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml

from src.common import uc_comments
from src.controller import delivery_service as ds
from src.controller.delivery_service import (
    DESCRIPTION_SUBDIR, DeliveryChangeType, DeliveryMode, DeliveryService,
    description_filename, description_payload,
)

FQN = "main.sales.orders"


class _Git:
    """A Git working copy in memory: ``{(subdir, filename): text}``."""

    def __init__(self, files=None, cloned=True, fail_write=False):
        self.files = dict(files or {})
        self.is_cloned = cloned
        self.fail_write = fail_write

    def load_text(self, filename, subdir=None):
        return self.files.get((subdir, filename))

    def save_text(self, filename, text, subdir=None):
        if self.fail_write:
            return False
        self.files[(subdir, filename)] = text
        return True

    def doc(self, fqn=FQN):
        return yaml.safe_load(self.files[(DESCRIPTION_SUBDIR, description_filename(fqn))])


@pytest.fixture
def settings(monkeypatch):
    """The settings given to the service; the global ones only pick the active modes."""
    values = SimpleNamespace(DELIVERY_DIRECT_DRY_RUN=False, DATABRICKS_WAREHOUSE_ID="wh-1")
    modes = SimpleNamespace(DELIVERY_MODE_DIRECT=True, DELIVERY_MODE_INDIRECT=True,
                            DELIVERY_MODE_MANUAL=True,
                            # Opposite of the service's: must not be read for delivery
                            DELIVERY_DIRECT_DRY_RUN=True, DATABRICKS_WAREHOUSE_ID="global-wh")
    monkeypatch.setattr(ds, "get_settings", lambda: modes)
    return values


def _payload(column=None, text="Orders placed online", previous=None):
    return description_payload(entity_id="asset-1", table_fqn=FQN, column_name=column,
                               description=text, previous=previous, user="steward@example.com")


def _service(settings, git=None, ws=None):
    return DeliveryService(settings=settings, git_service=git, workspace_client=ws,
                           notifications_manager=object())


# --- payload ---

def test_payload_carries_the_change():
    payload = _payload(column="amount", text="Net amount", previous="amount")
    assert payload.change_type is DeliveryChangeType.DESCRIPTION_UPDATE
    assert payload.entity_type == "Asset" and payload.entity_id == "asset-1"
    assert payload.data == {"table_fqn": FQN, "column_name": "amount",
                            "description": "Net amount", "previous": "amount"}
    assert payload.user == "steward@example.com"


@pytest.mark.parametrize("fqn", ["", "orders", "main.orders", "main..orders", "a.b.c.d"])
def test_payload_refuses_a_name_that_is_not_catalog_schema_table(fqn):
    with pytest.raises(ValueError):
        description_payload(entity_id="a", table_fqn=fqn, column_name=None, description="x")


def test_payload_refuses_an_empty_column_name():
    with pytest.raises(ValueError):
        description_payload(entity_id="a", table_fqn=FQN, column_name=" ", description="x")


@pytest.mark.parametrize("text", ["", "   ", " \n\t "])
def test_an_empty_or_blank_description_is_none(text):
    assert _payload(text=text).data["description"] is None


def test_the_description_is_normalised_as_unity_catalog_stores_it():
    assert _payload(text="  Net amount  \r\nin EUR \n").data["description"] == "Net amount\nin EUR"


def test_blanks_around_the_name_parts_are_dropped():
    payload = description_payload(entity_id="a", table_fqn=" main . sales .orders ",
                                  column_name=" amount ", description="x")
    assert payload.data["table_fqn"] == FQN and payload.data["column_name"] == "amount"


def test_payload_refuses_a_nul_character():
    with pytest.raises(ValueError):
        _payload(text="bad\x00text")


# --- direct ---

def test_direct_sets_the_comment_as_the_app(settings, monkeypatch):
    calls = []
    monkeypatch.setattr(uc_comments, "set_comment", lambda *a, **k: calls.append(a))
    ws = object()

    result = _service(settings, ws=ws).deliver(_payload(column="amount", text="Net"), modes=[DeliveryMode.DIRECT])

    (only,) = result.results
    assert only.success, only.error
    assert calls == [(ws, "wh-1", FQN, "amount", "Net")]
    assert only.details["statement"] == "COMMENT ON COLUMN `main`.`sales`.`orders`.`amount` IS 'Net'"
    assert only.details["target"] == f"{FQN}.amount"


def test_direct_removes_the_comment_for_an_empty_description(settings, monkeypatch):
    calls = []
    monkeypatch.setattr(uc_comments, "set_comment", lambda *a, **k: calls.append(a))

    result = _service(settings, ws=object()).deliver(_payload(text=""), modes=[DeliveryMode.DIRECT])

    assert result.all_success
    assert calls[0][2:] == (FQN, None, None)
    assert result.results[0].details["statement"] == "COMMENT ON TABLE `main`.`sales`.`orders` IS NULL"


def test_direct_reads_the_services_settings_not_the_global_ones(settings, monkeypatch):
    calls = []
    monkeypatch.setattr(uc_comments, "set_comment", lambda *a, **k: calls.append(a))
    # The global settings say dry-run on another warehouse; the service's don't
    result = _service(settings, ws=object()).deliver(_payload(), modes=[DeliveryMode.DIRECT])
    assert result.all_success and result.results[0].details["dry_run"] is False
    assert calls[0][1] == "wh-1"


def test_direct_dry_run_returns_the_statement_and_runs_nothing(settings, monkeypatch):
    settings.DELIVERY_DIRECT_DRY_RUN = True
    run = MagicMock()
    monkeypatch.setattr(uc_comments, "set_comment", run)

    result = _service(settings, ws=None).deliver(_payload(), modes=[DeliveryMode.DIRECT])

    assert result.all_success
    run.assert_not_called()
    assert result.results[0].details == {
        "dry_run": True, "target": FQN,
        "statement": "COMMENT ON TABLE `main`.`sales`.`orders` IS 'Orders placed online'",
    }


def test_direct_without_a_workspace_client_fails_coded(settings):
    (only,) = _service(settings, ws=None).deliver(_payload(), modes=[DeliveryMode.DIRECT]).results
    assert not only.success
    assert only.details["error_code"] == "description_delivery_direct_unavailable"


def test_direct_without_a_warehouse_fails_coded(settings):
    settings.DATABRICKS_WAREHOUSE_ID = ""
    (only,) = _service(settings, ws=object()).deliver(_payload(), modes=[DeliveryMode.DIRECT]).results
    assert not only.success
    assert only.details["error_code"] == "description_delivery_direct_no_warehouse"


def test_direct_reports_why_unity_catalog_refused(settings, monkeypatch):
    def refuse(*a, **k):
        raise uc_comments.CommentWriteError(uc_comments.PERMISSION_DENIED, "PERMISSION_DENIED: no MODIFY")

    monkeypatch.setattr(uc_comments, "set_comment", refuse)
    (only,) = _service(settings, ws=object()).deliver(_payload(), modes=[DeliveryMode.DIRECT]).results

    assert not only.success
    assert only.details == {"error_code": "description_delivery_direct_failed",
                            "error_params": {"target": FQN, "reason": "permission_denied"}}


def test_other_change_types_still_need_the_grant_manager(settings):
    from src.controller.delivery_service import DeliveryPayload

    payload = DeliveryPayload(change_type=DeliveryChangeType.GRANT, entity_type="Asset", entity_id="a")
    (only,) = _service(settings, ws=object()).deliver(payload, modes=[DeliveryMode.DIRECT]).results
    assert not only.success and only.error == "Grant manager not available"


# --- indirect ---

def test_indirect_writes_one_file_per_table(settings):
    git = _Git()
    service = _service(settings, git=git)

    first = service.deliver(_payload(text="Orders placed online"), modes=[DeliveryMode.INDIRECT])
    service.deliver(_payload(column="amount", text="Net amount"), modes=[DeliveryMode.INDIRECT])
    service.deliver(_payload(column="id", text="Order id"), modes=[DeliveryMode.INDIRECT])

    assert first.all_success
    assert first.results[0].details == {"files": ["main.sales.orders.yaml"],
                                        "subdir": DESCRIPTION_SUBDIR, "target": FQN}
    assert list(git.files) == [(DESCRIPTION_SUBDIR, "main.sales.orders.yaml")]
    assert git.doc() == {"table": FQN, "comment": "Orders placed online",
                         "columns": {"amount": "Net amount", "id": "Order id"}}
    # The table first, then its comment, then the columns
    text = git.files[(DESCRIPTION_SUBDIR, "main.sales.orders.yaml")]
    assert text.index("table:") < text.index("comment:") < text.index("columns:")


def test_indirect_replaces_and_removes_entries(settings):
    git = _Git()
    service = _service(settings, git=git)
    for payload in (_payload(text="Old"), _payload(column="amount", text="Net"),
                    _payload(text="New"), _payload(column="amount", text="")):
        assert service.deliver(payload, modes=[DeliveryMode.INDIRECT]).all_success

    assert git.doc() == {"table": FQN, "comment": "New"}

    service.deliver(_payload(text=None), modes=[DeliveryMode.INDIRECT])
    assert git.doc() == {"table": FQN}


def test_indirect_keeps_unicode_and_multiline_text(settings):
    git = _Git()
    text = "Commandes passées en ligne\nUne ligne par commande: « net »"
    _service(settings, git=git).deliver(_payload(text=text), modes=[DeliveryMode.INDIRECT])
    assert git.doc()["comment"] == text
    assert "passées" in git.files[(DESCRIPTION_SUBDIR, "main.sales.orders.yaml")]


def test_indirect_names_compare_case_insensitively(settings):
    """Unity Catalog names are case-insensitive: one file, one entry per column."""
    git = _Git()
    service = _service(settings, git=git)
    for fqn, column, text in [("Main.Sales.Orders", "Amount", "Net"),
                              (FQN, "amount", "Net amount"),
                              (FQN, "ID", "Order id"),
                              ("MAIN.sales.orders", "id", "")]:
        payload = description_payload(entity_id="a", table_fqn=fqn, column_name=column,
                                      description=text)
        assert service.deliver(payload, modes=[DeliveryMode.INDIRECT]).all_success, fqn

    assert list(git.files) == [(DESCRIPTION_SUBDIR, "main.sales.orders.yaml")]
    assert git.doc() == {"table": "MAIN.sales.orders", "columns": {"amount": "Net amount"}}


@pytest.mark.parametrize("existing", [
    {"table": "main.sales.other", "comment": "theirs"},       # another table
    {"table": FQN, "columns": ["amount", "id"]},              # columns isn't a mapping
    ["not", "a", "mapping"],
])
def test_indirect_leaves_a_file_that_is_not_this_tables_alone(settings, existing):
    name = description_filename(FQN)
    git = _Git({(DESCRIPTION_SUBDIR, name): yaml.safe_dump(existing)})

    (only,) = _service(settings, git=git).deliver(_payload(column="amount", text="Net"),
                                                  modes=[DeliveryMode.INDIRECT]).results

    assert not only.success
    assert only.details["error_code"] == "description_delivery_file_conflict"
    assert yaml.safe_load(git.files[(DESCRIPTION_SUBDIR, name)]) == existing


@pytest.mark.parametrize("git, code", [
    (None, "description_delivery_git_unavailable"),
    (_Git(cloned=False), "description_delivery_git_unavailable"),
    (_Git(fail_write=True), "description_delivery_write_failed"),
    (_Git({(DESCRIPTION_SUBDIR, "main.sales.orders.yaml"): "table: [unclosed"}),
     "description_delivery_write_failed"),
])
def test_indirect_failures_are_coded(settings, git, code):
    (only,) = _service(settings, git=git).deliver(_payload(), modes=[DeliveryMode.INDIRECT]).results
    assert not only.success
    assert only.details["error_code"] == code


def test_description_filename_is_safe_and_unique():
    assert description_filename("main.sales.orders") == "main.sales.orders.yaml"
    assert description_filename("Main.Sales.Orders") == "main.sales.orders.yaml"
    odd = description_filename("main.sales.ord ers/../x")
    assert odd.startswith("main.sales.ord_ers_.._x-") and odd.endswith(".yaml") and "/" not in odd
    # Names that clean up to the same text keep their own file
    assert description_filename("main.sales.a b") != description_filename("main.sales.a_b")
    assert description_filename("main.sales.a b") != description_filename("main.sales.a?b")


# --- manual ---

def test_manual_returns_the_statement_to_run(settings):
    service = _service(settings)

    (only,) = service.deliver(_payload(column="amount", text="It's net"),
                              modes=[DeliveryMode.MANUAL]).results

    assert only.success
    statement = "COMMENT ON COLUMN `main`.`sales`.`orders`.`amount` IS 'It\\'s net'"
    assert only.details["statement"] == statement
    assert only.details["target"] == f"{FQN}.amount"
    assert only.details["title"] == f"Update Description: {FQN}.amount"
    assert statement in only.details["message"]
    assert "Set the Unity Catalog comment" in only.details["message"]
    assert "Requested by: steward@example.com" in only.details["message"]
    assert "Previous description" not in only.details["message"]


def test_manual_shows_the_previous_description(settings):
    (only,) = _service(settings).deliver(_payload(text="New", previous="Old text"),
                                         modes=[DeliveryMode.MANUAL]).results
    assert "Previous description: Old text" in only.details["message"]


def test_manual_says_remove_for_an_empty_description(settings):
    service = _service(settings)
    (only,) = service.deliver(_payload(text=""), modes=[DeliveryMode.MANUAL]).results
    assert "Remove the Unity Catalog comment" in only.details["message"]
    assert only.details["statement"].endswith("IS NULL")


# --- all modes ---

def test_every_active_mode_delivers(settings, monkeypatch):
    monkeypatch.setattr(uc_comments, "set_comment", lambda *a, **k: None)
    service = _service(settings, git=_Git(), ws=object())

    results = service.deliver(_payload())

    assert [r.mode for r in results.results] == [DeliveryMode.DIRECT, DeliveryMode.INDIRECT,
                                                 DeliveryMode.MANUAL]
    assert results.all_success


def test_init_passes_the_workspace_client(monkeypatch):
    monkeypatch.setattr(ds, "_delivery_service", ds._delivery_service)  # put back afterwards
    ws = object()
    service = ds.init_delivery_service(settings=SimpleNamespace(), workspace_client=ws)
    assert service._workspace_client is ws
