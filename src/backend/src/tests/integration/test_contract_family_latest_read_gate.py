"""``GET /api/data-contracts/families/{family_id}/latest`` uses the contract read rule (#1372).

The route resolves a family reference to one version. It returns the version a
direct ``GET /api/data-contracts/{id}`` would let the caller open, with the
same admin rule (data-contracts ``ADMIN``, role overrides included) and the
same elevation (draft owner or owning-team member of any version).
"""
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src.app import app
from src.common.authorization import get_user_details_from_sdk
from src.db_models.data_contracts import DataContractDb
from src.models.users import UserInfo

OWNER = "owner@example.com"
CONSUMER = "consumer@example.com"
TEAM = "team-orders"
BASE = datetime(2026, 1, 1, tzinfo=timezone.utc)


@pytest.fixture
def as_consumer(client):
    """``client`` called by a Data Consumer (read-only, not a configured admin)."""
    async def _override():
        return UserInfo(username=CONSUMER, email=CONSUMER, user=CONSUMER, ip="127.0.0.1",
                        groups=["data-consumers"])

    app.dependency_overrides[get_user_details_from_sdk] = _override
    return client


@pytest.fixture
def teams(monkeypatch):
    """The consumer's teams (none unless a test adds one)."""
    from src.controller import teams_manager as tm

    mine: list = []
    monkeypatch.setattr(tm.teams_manager, "get_teams_for_user",
                        lambda db, email, groups: [SimpleNamespace(id=t) for t in mine])
    return mine


def _family(db_session, statuses, team=None):
    """One family with a version per ``(status, draft_owner_id)``, oldest first."""
    family_id = str(uuid.uuid4())
    ids = []
    for day, (status, owner) in enumerate(statuses):
        row_id = str(uuid.uuid4())
        db_session.add(DataContractDb(
            id=row_id, name=f"orders-{family_id[:8]}", version=f"{day + 1}.0.0",
            status=status, version_family_id=family_id, draft_owner_id=owner,
            owner_team_id=team,
            created_at=BASE + timedelta(days=day), updated_at=BASE + timedelta(days=day),
        ))
        ids.append(row_id)
    db_session.commit()
    return family_id, ids


def test_team_member_resolves_an_unpublished_family_they_can_read(db_session, as_consumer, teams):
    teams.append(TEAM)
    family_id, (proposed,) = _family(db_session, [("proposed", OWNER)], team=TEAM)
    assert as_consumer.get(f"/api/data-contracts/{proposed}").status_code == 200

    response = as_consumer.get(f"/api/data-contracts/families/{family_id}/latest")

    assert response.status_code == 200, response.text
    assert response.json()["id"] == proposed


def test_team_member_gets_the_in_flight_version_first(db_session, as_consumer, teams):
    teams.append(TEAM)
    family_id, (_active, proposed) = _family(
        db_session, [("active", None), ("proposed", OWNER)], team=TEAM
    )

    response = as_consumer.get(f"/api/data-contracts/families/{family_id}/latest")

    assert response.status_code == 200, response.text
    assert response.json()["id"] == proposed


def test_consumer_without_elevation_gets_the_published_version(db_session, as_consumer, teams):
    family_id, (active, _proposed) = _family(
        db_session, [("active", None), ("proposed", OWNER)], team=TEAM
    )

    response = as_consumer.get(f"/api/data-contracts/families/{family_id}/latest")

    assert response.status_code == 200, response.text
    assert response.json()["id"] == active


def test_consumer_gets_404_for_a_family_they_cannot_read(db_session, as_consumer, teams):
    # (One request only: an error response rolls back the test transaction.)
    family_id, _ids = _family(db_session, [("proposed", OWNER)], team=TEAM)

    response = as_consumer.get(f"/api/data-contracts/families/{family_id}/latest")

    assert response.status_code == 404, response.text


def test_role_override_admin_resolves_an_unpublished_family(
    db_session, as_consumer, teams, monkeypatch
):
    """Admin is the data-contracts ``ADMIN`` feature check, not the configured admin groups."""
    import src.common.authorization as authz

    async def feature_admin(**kwargs):
        return kwargs.get("feature_id") == "data-contracts"

    monkeypatch.setattr(authz, "is_user_feature_admin", feature_admin)
    family_id, (proposed,) = _family(db_session, [("proposed", OWNER)])
    assert as_consumer.get(f"/api/data-contracts/{proposed}").status_code == 200

    response = as_consumer.get(f"/api/data-contracts/families/{family_id}/latest")

    assert response.status_code == 200, response.text
    assert response.json()["id"] == proposed


def test_latest_never_returns_another_users_personal_draft(db_session, as_consumer, teams):
    teams.append(TEAM)
    family_id, (_draft,) = _family(db_session, [("draft", OWNER)], team=TEAM)

    response = as_consumer.get(f"/api/data-contracts/families/{family_id}/latest")

    assert response.status_code == 404, response.text
