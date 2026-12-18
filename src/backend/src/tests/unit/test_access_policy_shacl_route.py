"""A SHACL validation failure is a coded AccessPolicyError (422), not an English-only HTTPException."""
import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from src.routes import access_policies_routes as routes


def _run(monkeypatch, validator):
    monkeypatch.setattr(routes.manager, "require_visible", lambda *a, **k: SimpleNamespace(id="p1", name="P"))
    monkeypatch.setattr(routes.manager, "to_jsonld", lambda db, row: {})
    monkeypatch.setattr(routes, "validate_jsonld", validator)

    async def _admin(request, user):
        return False
    monkeypatch.setattr(routes, "_is_admin", _admin)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    return asyncio.run(routes.validate_policy_shacl("p1", request, None, SimpleNamespace(email="a@x.com", username=None), True))


def test_shacl_failure_is_a_coded_422(monkeypatch):
    def boom(doc):
        raise ValueError("bad graph")
    with pytest.raises(HTTPException) as e:
        _run(monkeypatch, boom)
    assert e.value.status_code == 422
    assert e.value.detail["code"] == "shacl_validation_failed"
    assert isinstance(e.value.detail["message"], str) and e.value.detail["params"] == {}


def test_valid_policy_returns_the_report(monkeypatch):
    assert _run(monkeypatch, lambda doc: {"conforms": True}) == {"conforms": True}
