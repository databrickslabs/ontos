"""The manual delivery routes check the notification, not only the permission.

``POST /api/settings/delivery/complete/{id}`` was guarded by ``settings-delivery:
Read/Write`` alone: any holder of the permission completed any notification by id,
even someone else's delivery task or a workflow approval, marking it read and
``completed`` (which the bell and the request deduplication read as decided). Now
the caller must be the task's recipient (the user, a member of its group or role;
strict, no Admin-role fallback) or an Ontos admin, and only a ``delivery_manual``
notification can be completed. ``GET /api/settings/delivery/pending`` lists only
the caller's own tasks; an Ontos admin sees all.
"""
import json
import uuid

import pytest

from src.app import app
from src.common.authorization import get_user_details_from_sdk
from src.db_models.notifications import NotificationDb
from src.db_models.settings import AppRoleDb
from src.models.users import UserInfo

OPS_GROUP = "delivery-ops"
OPS_EMAIL = "ops@example.com"
OTHER_EMAIL = "someone.else@example.com"


@pytest.fixture(autouse=True)
def _savepoint(db_session):
    """A refused request rolls its session back, which must not undo the test's data."""
    db_session.connection().begin_nested()


@pytest.fixture
def ops_role(db_session):
    """A role whose only permission is ``settings-delivery: Read/Write`` (not an admin role)."""
    role = AppRoleDb(
        id=str(uuid.uuid4()), name=f"Delivery Ops {uuid.uuid4().hex[:8]}",
        description="settings-delivery: Read/Write only",
        feature_permissions=json.dumps({"settings-delivery": "Read/Write"}),
        # A group of its own: the permissions are cached by group across requests
        assigned_groups=json.dumps([f"{OPS_GROUP}-{uuid.uuid4().hex[:8]}"]), home_sections="[]",
        approval_privileges="{}", is_admin=False,
    )
    db_session.add(role)
    db_session.flush()
    return role


@pytest.fixture
def as_user(client):
    def _switch(email, groups):
        async def _override():
            return UserInfo(username=email, email=email, user=email, ip="127.0.0.1", groups=groups)

        app.dependency_overrides[get_user_details_from_sdk] = _override
        return client

    return _switch


def _notification(db, *, recipient=None, recipient_role_id=None, action_type="delivery_manual"):
    notification_id = str(uuid.uuid4())
    db.add(NotificationDb(
        id=notification_id, type="action_required", title="Grant Access: data_product",
        recipient=recipient, recipient_role_id=recipient_role_id, read=False, can_delete=True,
        action_type=action_type,
        action_payload=json.dumps({"change_type": "grant", "entity_id": "p-1"}),
    ))
    db.flush()
    return notification_id


def _payload(db, notification_id):
    db.expire_all()
    row = db.query(NotificationDb).filter_by(id=notification_id).one()
    return row.read, json.loads(row.action_payload or "{}")


def _complete(client, notification_id):
    return client.post(f"/api/settings/delivery/complete/{notification_id}", json={"notes": "done"})


def test_a_non_recipient_cannot_complete_someone_elses_delivery_task(as_user, ops_role, db_session):
    notification_id = _notification(db_session, recipient=OTHER_EMAIL)

    response = _complete(as_user(OPS_EMAIL, json.loads(ops_role.assigned_groups)), notification_id)

    assert response.status_code == 403, response.text
    assert response.json()["detail"]["code"] == "notification_access_denied"
    assert _payload(db_session, notification_id) == (False, {"change_type": "grant", "entity_id": "p-1"})


def test_a_non_recipient_cannot_complete_the_admins_delivery_task(as_user, ops_role, db_session):
    """Delivery tasks go to the Admin role by default (create_delivery_notification)."""
    admin = db_session.query(AppRoleDb).filter_by(name="Admin").first()
    notification_id = _notification(db_session, recipient="Admin", recipient_role_id=str(admin.id))

    response = _complete(as_user(OPS_EMAIL, json.loads(ops_role.assigned_groups)), notification_id)

    assert response.status_code == 403, response.text
    assert _payload(db_session, notification_id)[1].get("completed") is None


def test_only_a_delivery_task_can_be_completed(as_user, ops_role, db_session):
    """Not someone's approval request, even one addressed to the caller."""
    notification_id = _notification(db_session, recipient=OPS_EMAIL, action_type="workflow_approval")

    response = _complete(as_user(OPS_EMAIL, json.loads(ops_role.assigned_groups)), notification_id)

    assert response.status_code == 404, response.text
    assert _payload(db_session, notification_id)[1].get("completed") is None


def test_the_recipient_completes_their_delivery_task(as_user, ops_role, db_session):
    notification_id = _notification(db_session, recipient_role_id=str(ops_role.id), recipient=ops_role.name)

    response = _complete(as_user(OPS_EMAIL, json.loads(ops_role.assigned_groups)), notification_id)

    assert response.status_code == 200, response.text
    read, payload = _payload(db_session, notification_id)
    assert read is True
    assert payload["completed"] is True
    assert payload["completed_by"] == OPS_EMAIL


def test_an_admin_completes_any_delivery_task(as_user, db_session):
    notification_id = _notification(db_session, recipient=OTHER_EMAIL)

    response = _complete(as_user("admin@example.com", ["test_admins"]), notification_id)

    assert response.status_code == 200, response.text
    assert _payload(db_session, notification_id)[1]["completed"] is True


def test_a_missing_notification_answers_404(as_user, ops_role):
    response = _complete(as_user(OPS_EMAIL, json.loads(ops_role.assigned_groups)), str(uuid.uuid4()))

    assert response.status_code == 404, response.text


def test_the_manager_completes_only_a_delivery_task(db_session):
    """Defence in depth: the manager itself refuses another kind of notification."""
    from src.controller.notifications_manager import NotificationNotFoundError, NotificationsManager

    notification_id = _notification(db_session, recipient=OPS_EMAIL, action_type="workflow_approval")

    with pytest.raises(NotificationNotFoundError):
        NotificationsManager(settings_manager=None).complete_delivery_notification(
            db=db_session, notification_id=notification_id, completed_by=OPS_EMAIL,
        )
    assert _payload(db_session, notification_id)[1].get("completed") is None


def _pending_ids(client):
    response = client.get("/api/settings/delivery/pending")
    assert response.status_code == 200, response.text
    return {task["id"] for task in response.json()["tasks"]}


def test_pending_lists_only_the_callers_own_tasks(as_user, ops_role, db_session):
    mine = _notification(db_session, recipient_role_id=str(ops_role.id), recipient=ops_role.name)
    addressed_to_me = _notification(db_session, recipient=OPS_EMAIL)
    someone_elses = _notification(db_session, recipient=OTHER_EMAIL)
    not_a_task = _notification(db_session, recipient=OPS_EMAIL, action_type="workflow_approval")

    ids = _pending_ids(as_user(OPS_EMAIL, json.loads(ops_role.assigned_groups)))

    assert {mine, addressed_to_me} <= ids
    assert someone_elses not in ids
    assert not_a_task not in ids


def test_pending_lists_every_task_for_an_admin(as_user, ops_role, db_session):
    mine = _notification(db_session, recipient_role_id=str(ops_role.id), recipient=ops_role.name)
    someone_elses = _notification(db_session, recipient=OTHER_EMAIL)

    ids = _pending_ids(as_user("admin@example.com", ["test_admins"]))

    assert {mine, someone_elses} <= ids


def test_pending_loads_the_callers_roles_once(as_user, ops_role, db_session, monkeypatch):
    """The filter checks every pending task with one load of the roles: the number of
    loads doesn't grow with the number of tasks."""
    from src.controller.settings_manager import SettingsManager

    calls = []
    original = SettingsManager.list_app_roles

    def counting(self, *args, **kwargs):
        calls.append(1)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(SettingsManager, "list_app_roles", counting)
    client = as_user(OPS_EMAIL, json.loads(ops_role.assigned_groups))
    loads = []
    for _ in range(2):
        for _ in range(4):
            _notification(db_session, recipient_role_id=str(ops_role.id), recipient=ops_role.name)
        calls.clear()
        _pending_ids(client)
        loads.append(len(calls))

    assert loads[0] == loads[1], loads  # 4 then 8 tasks: the same loads


def test_a_failed_read_of_the_notification_is_not_a_404(as_user, ops_role, db_session, monkeypatch):
    from src.repositories.notification_repository import notification_repo

    notification_id = _notification(db_session, recipient=OPS_EMAIL)

    def broken(*args, **kwargs):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(notification_repo, "get", broken)
    response = _complete(as_user(OPS_EMAIL, json.loads(ops_role.assigned_groups)), notification_id)

    assert response.status_code == 500, response.text
