"""GET /api/data-contracts/my-drafts answers the caller's personal drafts (#2065).

It was registered after ``GET /data-contracts/{contract_id}``, which took
``my-drafts`` as a contract id and answered 404 "Contract not found".
"""
import re
import uuid

import pytest

from src.app import app
from src.common.authorization import get_user_details_from_sdk
from src.db_models.data_contracts import DataContractDb
from src.models.users import UserInfo

ME = "me@example.com"
OTHER = "someone-else@example.com"


@pytest.fixture
def as_producer(client):
    def _switch(email):
        async def _override():
            return UserInfo(username=email, email=email, user=email, ip="127.0.0.1",
                            groups=["data-producers"])

        app.dependency_overrides[get_user_details_from_sdk] = _override
        return client

    return _switch


def _draft(db_session, owner):
    row = DataContractDb(id=str(uuid.uuid4()), name="orders", version="1.0.0",
                         status="draft", draft_owner_id=owner, created_by=owner)
    row.version_family_id = row.id
    db_session.add(row)
    db_session.commit()
    return row.id


def test_my_drafts_lists_only_the_callers_personal_drafts(as_producer, db_session):
    mine = _draft(db_session, ME)
    theirs = _draft(db_session, OTHER)

    response = as_producer(ME).get("/api/data-contracts/my-drafts")

    assert response.status_code == 200, response.text
    ids = {d["id"] for d in response.json()}
    assert mine in ids
    assert theirs not in ids


def test_my_drafts_is_an_empty_list_without_drafts(as_producer):
    response = as_producer("nobody@example.com").get("/api/data-contracts/my-drafts")
    assert response.status_code == 200, response.text
    assert response.json() == []


def _routes(router):
    return [r for r in router.routes if getattr(r, "methods", None)]


@pytest.mark.parametrize("module", ["data_contracts_routes", "data_product_routes"])
def test_no_route_is_shadowed_by_an_earlier_one(module):
    """A route whose path an earlier route of the same method matches never runs.

    That includes a second registration of the same method and path. Only the
    module's own router is checked: shadowing across routers depends on the
    include order in ``app.py``.
    """
    import importlib

    routes = _routes(importlib.import_module(f"src.routes.{module}").router)
    shadowed = []
    for i, route in enumerate(routes):
        sample = re.sub(r"\{[^}]+\}", "x1", route.path)
        for method in route.methods:
            # An identical path matches too: a second registration never runs
            earlier = next((e for e in routes[:i]
                            if method in e.methods and e.path_regex.match(sample)), None)
            if earlier is not None:
                shadowed.append(f"{method} {route.path} (by {earlier.path})")
    assert shadowed == []
