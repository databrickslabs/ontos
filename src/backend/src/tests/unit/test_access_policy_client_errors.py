"""#1247 review: no raw exception text reaches a client. The client gets a fixed message; the detail stays in the log."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import src.routes.access_policies_routes as routes
from src.controller.access_policy_releases_manager import PolicyReleaseManager
from src.controller.delivery_service import DeliveryMode


def test_deliver_never_returns_a_raw_value_error_to_the_client(monkeypatch):
    def boom(*a, **k):
        raise ValueError("SENSITIVE-MARKER internal detail")
    monkeypatch.setattr(routes.releases, "deliver", boom)
    monkeypatch.setattr(routes, "_kind_resolver", lambda *a, **k: None)
    with pytest.raises(HTTPException) as e:
        routes.deliver_release("rel-1", db=None, current_user=SimpleNamespace(email="a@x.com"),
                               payload=routes.ReleaseDeliverRequest(), delivery_service=None)
    assert e.value.status_code == 400
    assert "SENSITIVE-MARKER" not in str(e.value.detail)


def test_an_unknown_delivery_mode_is_refused_without_the_enum_error_text():
    from src.controller.access_policies_manager import AccessPolicyError
    service = SimpleNamespace(get_active_modes=lambda: [DeliveryMode.DIRECT])
    with pytest.raises(AccessPolicyError) as e:
        PolicyReleaseManager._delivery_modes(service, ["SENSITIVE-MARKER"])
    assert e.value.status_code == 400
    assert "SENSITIVE-MARKER" not in str(e.value) and "valid" not in str(e.value)
