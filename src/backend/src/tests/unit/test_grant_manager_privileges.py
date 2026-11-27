"""GrantManager must never report success for privileges the SDK enum can't express."""
from unittest.mock import MagicMock

from src.controller.grant_manager import GrantManager


def _manager(monkeypatch):
    ws = MagicMock()
    mgr = GrantManager(ws_client=ws, settings=MagicMock())
    # The securable-type mapping is not under test here (the SDK enum in some envs lacks REGISTERED_MODEL).
    monkeypatch.setattr(mgr, "_get_securable_type", lambda type_str: "TABLE")
    return mgr, ws


def test_apply_grant_refuses_unmapped_privileges_without_a_partial_apply(monkeypatch):
    mgr, ws = _manager(monkeypatch)
    result = mgr.apply_grant({"principal": "analysts", "privileges": ["SELECT", "NOT_A_PRIVILEGE"],
                              "securable_type": "table", "securable_name": "main.sales.orders"})
    assert result["success"] is False
    assert "NOT_A_PRIVILEGE" in result["error"]
    ws.grants.update.assert_not_called()


def test_apply_revoke_refuses_unmapped_privileges(monkeypatch):
    mgr, ws = _manager(monkeypatch)
    result = mgr.apply_revoke({"principal": "analysts", "privileges": ["BOGUS"],
                               "securable_type": "table", "securable_name": "main.sales.orders"})
    assert result["success"] is False
    assert "BOGUS" in result["error"]
    ws.grants.update.assert_not_called()


def test_apply_grant_with_known_privileges_still_applies(monkeypatch):
    mgr, ws = _manager(monkeypatch)
    result = mgr.apply_grant({"principal": "analysts", "privileges": ["select"],
                              "securable_type": "table", "securable_name": "main.sales.orders"})
    assert result["success"] is True
    ws.grants.update.assert_called_once()
