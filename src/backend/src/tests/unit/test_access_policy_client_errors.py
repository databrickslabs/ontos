"""#1247 review: no raw exception text reaches a client. The client gets a fixed message; the detail stays in the log."""
import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import src.routes.access_policies_routes as routes
from src.controller.access_policy_releases_manager import PolicyReleaseManager
from src.controller.delivery_service import DeliveryMode


def test_deliver_never_returns_a_raw_value_error_to_the_client(monkeypatch):
    def boom(*a, **k):
        raise ValueError("SENSITIVE-MARKER internal detail")

    async def no_waiver(request, user):
        return False
    monkeypatch.setattr(routes.releases, "require", lambda db, release_id: SimpleNamespace(status="approved"))
    monkeypatch.setattr(routes.releases, "release_authors", lambda db, row: set())
    monkeypatch.setattr(routes, "_revocation_sod_exempt", lambda *a, **k: True)
    monkeypatch.setattr(routes, "_is_sod_waiver", no_waiver)
    monkeypatch.setattr(routes.releases, "deliver", boom)
    monkeypatch.setattr(routes, "_kind_resolver", lambda *a, **k: None)
    with pytest.raises(HTTPException) as e:
        asyncio.run(routes.deliver_release("rel-1", request=SimpleNamespace(), db=None,
                                           current_user=SimpleNamespace(email="a@x.com", username=None),
                                           payload=routes.ReleaseDeliverRequest(), delivery_service=None))
    assert e.value.status_code == 400
    assert "SENSITIVE-MARKER" not in str(e.value.detail)


def test_an_unknown_delivery_mode_is_refused_without_the_enum_error_text():
    from src.controller.access_policies_manager import AccessPolicyError
    service = SimpleNamespace(get_active_modes=lambda: [DeliveryMode.DIRECT])
    with pytest.raises(AccessPolicyError) as e:
        PolicyReleaseManager._delivery_modes(service, ["SENSITIVE-MARKER"])
    assert e.value.status_code == 400
    assert "SENSITIVE-MARKER" not in str(e.value) and "valid" not in str(e.value)
