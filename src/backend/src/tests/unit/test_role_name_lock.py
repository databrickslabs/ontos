"""A role's name is locked after creation (#1872): only an Ontos admin renames, with allow_rename.

Business roles and app roles, through the update route functions: a non-admin, or an
admin without the flag, is refused with 403 ``role_name_locked``; an admin with the flag
renames and the audit log records the old and new name. A same-name update is not a rename.
"""
import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from src.common.role_name_lock import RoleNameLockedError, RoleNameReservedError, check_role_rename
from src.db_models.settings import AppRoleDb
from src.db_models.teams import TeamDb, TeamMemberDb
from src.controller.settings_manager import SettingsManager
from src.controller.business_roles_manager import BusinessRolesManager
from src.db_models.business_owners import BusinessOwnerDb
from src.db_models.business_roles import BusinessRoleDb
from src.models.business_roles import BusinessRoleUpdate
from src.models.settings import AppRole
from src.routes import business_roles_routes, settings_routes

def make_settings(tmp_path):
    from src.common.config import Settings

    return Settings(
        _env_file=None,
        DATABRICKS_HOST="https://test.example.com",
        DATABRICKS_WAREHOUSE_ID="wh",
        APP_AUDIT_LOG_DIR=str(tmp_path),
        ENV="TEST",
    )


ADMIN = SimpleNamespace(email="admin@example.com", username="admin", groups=["admins"])
USER = SimpleNamespace(email="steward@example.com", username="steward", groups=["data-stewards"])


@pytest.fixture
def ontos_admin_check():
    """Stand-in for is_ontos_admin: only the admin persona is an Ontos admin."""
    with patch("src.common.role_name_lock.is_ontos_admin", side_effect=lambda request, u: u is ADMIN) as check:
        yield check


def _role(db, *, name="Data Steward"):
    role = BusinessRoleDb(id=uuid.uuid4(), name=f"{name} {uuid.uuid4().hex[:6]}", status="active", is_system=False)
    db.add(role)
    db.flush()
    return role


def _call_business_update(db, role_id, body: BusinessRoleUpdate, user, audit):
    return business_roles_routes.update_role(
        role_id=role_id, request=MagicMock(), role_in=body, db=db, audit_manager=audit,
        current_user=user, manager=BusinessRolesManager(),
    )


def _audit_details(audit) -> dict:
    return audit.log_action.call_args.kwargs["details"]


class TestCheckRoleRename:

    def test_same_name_is_not_a_rename(self, ontos_admin_check):
        assert check_role_rename(MagicMock(), USER, current_name="A", new_name="A", allow_rename=False) is False
        assert check_role_rename(MagicMock(), USER, current_name="A", new_name=None, allow_rename=False) is False
        ontos_admin_check.assert_not_called()

    def test_non_admin_is_refused_even_with_the_flag(self, ontos_admin_check):
        with pytest.raises(RoleNameLockedError) as exc_info:
            check_role_rename(MagicMock(), USER, current_name="A", new_name="B", allow_rename=True)

        assert exc_info.value.code == "role_name_locked"
        assert exc_info.value.params == {"role_name": "A"}

    def test_admin_without_the_flag_is_refused(self, ontos_admin_check):
        with pytest.raises(RoleNameLockedError):
            check_role_rename(MagicMock(), ADMIN, current_name="A", new_name="B", allow_rename=False)

    def test_admin_with_the_flag_renames(self, ontos_admin_check):
        assert check_role_rename(MagicMock(), ADMIN, current_name="A", new_name="B", allow_rename=True) is True

    def test_fixed_role_cannot_be_renamed_even_by_an_admin_with_the_flag(self, ontos_admin_check):
        with pytest.raises(RoleNameLockedError) as exc_info:
            check_role_rename(MagicMock(), ADMIN, current_name="Admin", new_name="Root", allow_rename=True, fixed=True)

        assert "fixed" in str(exc_info.value)

    @pytest.mark.parametrize("new_name", ["admin", "ADMIN", " Admin "])
    def test_a_rename_to_a_reserved_name_is_refused_in_any_case(self, ontos_admin_check, new_name):
        with pytest.raises(RoleNameReservedError) as exc_info:
            check_role_rename(MagicMock(), ADMIN, current_name="Ops", new_name=new_name,
                              allow_rename=True, reserved=("admin",))

        assert exc_info.value.code == "role_name_reserved"

    def test_other_names_are_not_reserved(self, ontos_admin_check):
        assert check_role_rename(MagicMock(), ADMIN, current_name="Ops", new_name="Admins",
                                 allow_rename=True, reserved=("admin",)) is True


class TestBusinessRoleNameLock:

    def test_non_admin_rename_is_refused_and_name_kept(self, db_session, ontos_admin_check):
        role = _role(db_session)
        original = role.name
        audit = MagicMock()

        with pytest.raises(HTTPException) as exc_info:
            _call_business_update(db_session, role.id, BusinessRoleUpdate(name="Renamed"), USER, audit)

        assert exc_info.value.status_code == 403
        assert isinstance(exc_info.value.__cause__, RoleNameLockedError)
        db_session.refresh(role)
        assert role.name == original

    def test_non_admin_can_still_change_other_fields(self, db_session, ontos_admin_check):
        role = _role(db_session)
        audit = MagicMock()

        result = _call_business_update(
            db_session, role.id, BusinessRoleUpdate(name=role.name, description="New words"), USER, audit,
        )

        assert result.description == "New words"
        assert "rename" not in _audit_details(audit)

    def test_admin_without_flag_is_refused(self, db_session, ontos_admin_check):
        role = _role(db_session)

        with pytest.raises(HTTPException) as exc_info:
            _call_business_update(db_session, role.id, BusinessRoleUpdate(name="Renamed"), ADMIN, MagicMock())

        assert exc_info.value.status_code == 403

    def test_admin_with_flag_renames_and_audits_old_and_new_name(self, db_session, ontos_admin_check):
        role = _role(db_session, name="Steward")
        old_name = role.name
        audit = MagicMock()

        result = _call_business_update(
            db_session, role.id, BusinessRoleUpdate(name="Curator", allow_rename=True), ADMIN, audit,
        )

        assert result.name == "Curator"
        assert _audit_details(audit)["rename"] == {"from": old_name, "to": "Curator"}

    def test_allow_rename_is_not_stored(self):
        dumped = BusinessRoleUpdate(name="X", allow_rename=True).model_dump(exclude_unset=True)

        assert "allow_rename" not in dumped


class TestBusinessRoleUsage:

    def test_counts_current_and_past_owner_assignments(self, db_session):
        role = _role(db_session)
        for active in (True, True, False):
            db_session.add(BusinessOwnerDb(
                object_type="data_product", object_id=str(uuid.uuid4()), user_email="o@example.com",
                role_id=role.id, is_active=active,
            ))
        db_session.flush()

        counts = BusinessRolesManager().count_owner_assignments(db_session, role_id=role.id)

        assert counts == {"current": 2, "past": 1}

    def test_usage_route_counts_the_role(self, db_session):
        role = _role(db_session)
        db_session.add(BusinessOwnerDb(
            object_type="data_product", object_id=str(uuid.uuid4()), user_email="o@example.com",
            role_id=role.id, is_active=True,
        ))
        db_session.flush()

        usage = business_roles_routes.get_role_usage(role_id=role.id, db=db_session, manager=BusinessRolesManager())

        assert usage["owner_assignments"] == 1
        assert usage["past_owner_assignments"] == 0

    def test_usage_of_an_unknown_role_is_404(self, db_session):
        with pytest.raises(HTTPException) as exc_info:
            business_roles_routes.get_role_usage(role_id=uuid.uuid4(), db=db_session, manager=BusinessRolesManager())

        assert exc_info.value.status_code == 404

    def test_usage_over_http_lists_owners_and_workflows(self, db_session):
        """Through the real router, so FastAPI resolves the dependencies as the app does. The
        route used to call the workflow-usage route function directly and got its unresolved
        ``Depends`` default for the manager: 500."""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from src.common.authorization import PermissionChecker
        from src.common.dependencies import get_db
        from src.db_models.process_workflows import ProcessWorkflowDb, WorkflowStepDb

        role = _role(db_session)
        db_session.add(BusinessOwnerDb(
            object_type="data_product", object_id=str(uuid.uuid4()), user_email="o@example.com",
            role_id=role.id, is_active=False,
        ))
        wf = ProcessWorkflowDb(id=str(uuid.uuid4()), name="Approve products", trigger_config="{}")
        db_session.add(wf)
        db_session.flush()
        db_session.add(WorkflowStepDb(
            id=str(uuid.uuid4()), workflow_id=wf.id, step_id="approve", step_type="approval",
            config=f'{{"approvers": ["business:{role.id}"]}}', order=0,
        ))
        db_session.flush()

        app = FastAPI()
        app.include_router(business_roles_routes.router)
        app.dependency_overrides[get_db] = lambda: db_session

        async def _allow(self):
            return None

        with patch.object(PermissionChecker, "__call__", _allow):
            response = TestClient(app).get(f"/api/business-roles/{role.id}/usage")

        assert response.status_code == 200, response.text
        assert response.json() == {
            "owner_assignments": 0,
            "past_owner_assignments": 1,
            "workflows": [{"id": wf.id, "name": "Approve products"}],
        }


class TestRenameCheckReadsTheLockedRow:
    """The rename check compares against the row the update replaces, locked in its
    transaction: read unlocked, a rename committed meanwhile would be written back."""

    @staticmethod
    def _locks(db_session, call):
        from sqlalchemy import event

        locks = []

        def capture(state):
            for_update = getattr(state.statement, "_for_update_arg", None)
            if for_update is not None:
                locks.append(for_update)

        event.listen(db_session, "do_orm_execute", capture)
        try:
            call()
        finally:
            event.remove(db_session, "do_orm_execute", capture)
        return locks

    def test_business_role_update_reads_the_role_for_update(self, db_session, ontos_admin_check):
        role = _role(db_session)
        locks = self._locks(db_session, lambda: _call_business_update(
            db_session, role.id, BusinessRoleUpdate(description="new"), USER, MagicMock(),
        ))
        # FOR NO KEY UPDATE: serializes against renames and the delete (FOR UPDATE), but
        # not against owner assignments, whose foreign key check takes FOR KEY SHARE
        assert locks and locks[0].read is False and locks[0].key_share is True

    def test_app_role_update_reads_the_role_for_update(self, db_session, tmp_path):
        from src.db_models.settings import AppRoleDb as _AppRoleDb

        manager = SettingsManager(db=db_session, settings=make_settings(tmp_path), workspace_client=None)
        role = _AppRoleDb(id=str(uuid.uuid4()), name="Locked Read", assigned_groups="[]", feature_permissions="{}")
        db_session.add(role)
        db_session.flush()

        locks = self._locks(db_session, lambda: manager.get_app_role_for_update(role.id))

        # FOR NO KEY UPDATE: team member writes (FK check, FOR KEY SHARE) don't wait on it
        assert locks and locks[0].read is False and locks[0].key_share is True
        assert manager.get_app_role_for_update(str(uuid.uuid4())) is None

    def test_the_route_checks_the_name_read_for_update(self, ontos_admin_check):
        current = AppRole(id=uuid.uuid4(), name="Renamed meanwhile", assigned_groups=["g"])
        manager = MagicMock()
        manager.get_app_role_for_update.return_value = current
        manager.get_app_role.return_value = AppRole(id=current.id, name="Stale", assigned_groups=["g"])
        body = AppRole(id=current.id, name="Stale", assigned_groups=["g"])
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(settings_routes.update_role(
                role_id=str(body.id), request=MagicMock(), background_tasks=MagicMock(), db=MagicMock(),
                audit_manager=MagicMock(), current_user=USER, role_data=body, manager=manager,
            ))
        # "Stale" is a rename of the locked row's name, refused for a non-admin
        assert exc_info.value.status_code == 403
        manager.update_app_role.assert_not_called()

    @staticmethod
    def _update(manager, body, user=USER):
        return asyncio.run(settings_routes.update_role(
            role_id=str(body.id), request=MagicMock(), background_tasks=MagicMock(), db=MagicMock(),
            audit_manager=MagicMock(), current_user=user, role_data=body, manager=manager,
        ))

    def test_a_refused_update_releases_the_row_lock(self, ontos_admin_check):
        """The lock is taken on the manager's long-lived session: nothing commits a refusal."""
        current = AppRole(id=uuid.uuid4(), name="Locked", assigned_groups=["g"])
        manager = MagicMock()
        manager.get_app_role_for_update.return_value = current
        with pytest.raises(HTTPException) as exc_info:
            self._update(manager, AppRole(id=current.id, name="Other", assigned_groups=["g"]))
        assert exc_info.value.status_code == 403
        manager.release_app_role_lock.assert_called_once_with()

    def test_a_failing_update_releases_the_row_lock(self, ontos_admin_check):
        current = AppRole(id=uuid.uuid4(), name="Locked", assigned_groups=["g"])
        manager = MagicMock()
        manager.get_app_role_for_update.return_value = current
        manager.update_app_role.side_effect = ValueError("bad hidden menu")
        with pytest.raises(HTTPException) as exc_info:
            self._update(manager, AppRole(id=current.id, name="Locked", assigned_groups=["g"]))
        assert exc_info.value.status_code == 400
        manager.release_app_role_lock.assert_called_once_with()

    def test_a_saved_update_keeps_the_session_alone(self, ontos_admin_check):
        current = AppRole(id=uuid.uuid4(), name="Locked", assigned_groups=["g"])
        manager = MagicMock()
        manager.get_app_role_for_update.return_value = current
        manager.update_app_role.return_value = current
        self._update(manager, AppRole(id=current.id, name="Locked", assigned_groups=["g"]))
        manager.release_app_role_lock.assert_not_called()

    def test_release_rolls_the_managers_session_back(self, tmp_path):
        db = MagicMock()
        manager = SettingsManager(db=db, settings=make_settings(tmp_path), workspace_client=None)
        db.reset_mock()
        manager.release_app_role_lock()
        db.rollback.assert_called_once_with()

    def test_a_failed_locked_read_rolls_back(self, tmp_path):
        from sqlalchemy.exc import OperationalError

        db = MagicMock()
        manager = SettingsManager(db=db, settings=make_settings(tmp_path), workspace_client=None)
        db.reset_mock()
        db.query.side_effect = OperationalError("SELECT", {}, Exception("lock timeout"))
        with pytest.raises(OperationalError):
            manager.get_app_role_for_update(str(uuid.uuid4()))
        db.rollback.assert_called_once_with()


class TestAppRoleNameLock:

    def _role(self, name="Steward"):
        return AppRole(id=uuid.uuid4(), name=name, assigned_groups=["g"])

    def _update(self, body: AppRole, user, manager):
        """Runs the route; returns the background tasks, which carry the audit entry."""
        background = MagicMock()
        asyncio.run(settings_routes.update_role(
            role_id=str(body.id), request=MagicMock(), background_tasks=background, db=MagicMock(),
            audit_manager=MagicMock(), current_user=user, role_data=body, manager=manager,
        ))
        return background

    def _manager(self, current: AppRole):
        manager = MagicMock()
        manager.get_app_role_for_update.return_value = current
        manager.update_app_role.side_effect = lambda role_id, data, **_: data
        return manager

    def test_non_admin_rename_is_refused(self, ontos_admin_check):
        current = self._role()
        manager = self._manager(current)
        body = current.model_copy(update={"name": "Renamed"})

        with pytest.raises(HTTPException) as exc_info:
            self._update(body, USER, manager)

        assert exc_info.value.status_code == 403
        assert isinstance(exc_info.value.__cause__, RoleNameLockedError)
        manager.update_app_role.assert_not_called()

    def test_admin_with_flag_renames_and_audits(self, ontos_admin_check):
        current = self._role(name="Steward")
        manager = self._manager(current)
        body = current.model_copy(update={"name": "Curator", "allow_rename": True})

        background = self._update(body, ADMIN, manager)

        manager.update_app_role.assert_called_once()
        assert background.add_task.call_args.kwargs["details"]["rename"] == {"from": "Steward", "to": "Curator"}

    def test_same_name_update_by_non_admin_is_allowed(self, ontos_admin_check):
        current = self._role()
        manager = self._manager(current)

        background = self._update(current.model_copy(update={"description": "more"}), USER, manager)

        assert "rename" not in background.add_task.call_args.kwargs["details"]

        manager.update_app_role.assert_called_once()

    def test_built_in_admin_role_cannot_be_renamed_even_by_an_ontos_admin(self, ontos_admin_check):
        current = self._role(name="Admin")
        manager = self._manager(current)
        body = current.model_copy(update={"name": "Root", "allow_rename": True})

        with pytest.raises(HTTPException) as exc_info:
            self._update(body, ADMIN, manager)

        assert exc_info.value.status_code == 403
        manager.update_app_role.assert_not_called()

    def test_a_rename_to_a_case_variant_of_admin_is_refused(self, ontos_admin_check):
        current = self._role(name="Ops")
        manager = self._manager(current)
        body = current.model_copy(update={"name": "ADMIN", "allow_rename": True})

        with pytest.raises(HTTPException) as exc_info:
            self._update(body, ADMIN, manager)

        assert exc_info.value.status_code == 400
        assert isinstance(exc_info.value.__cause__, RoleNameReservedError)
        manager.update_app_role.assert_not_called()
        manager.release_app_role_lock.assert_called_once_with()

    def test_the_rename_uniqueness_check_raises_database_errors(self, db_session, tmp_path):
        # get_app_role_by_name would swallow the error with a rollback, ending the
        # transaction that holds the route's row lock; the update must fail instead
        from sqlalchemy.exc import OperationalError

        manager = SettingsManager(db=db_session, settings=make_settings(tmp_path), workspace_client=None)
        role = AppRoleDb(id=str(uuid.uuid4()), name="Unique Check", assigned_groups="[]", feature_permissions="{}")
        db_session.add(role)
        db_session.flush()
        body = AppRole(id=role.id, name="Unique Check B", assigned_groups=[])
        with patch.object(manager.app_role_repo, "get_by_name",
                          side_effect=OperationalError("SELECT", {}, Exception("down"))), \
                patch.object(manager, "get_app_role_by_name") as swallowing:
            with pytest.raises(RuntimeError):
                manager.update_app_role(role.id, body)
        swallowing.assert_not_called()

    def test_allow_rename_is_not_returned(self):
        role = AppRole(id=uuid.uuid4(), name="A", allow_rename=True)

        assert "allow_rename" not in role.model_dump()

    # Team overrides store the role's id (#1453): a rename moves nothing, and the override
    # reads the new name through the role.

    def _app_role_db(self, db_session, name):
        role = AppRoleDb(id=str(uuid.uuid4()), name=name, assigned_groups="[]", feature_permissions="{}")
        db_session.add(role)
        db_session.flush()
        return role

    def _team_with_overrides(self, db_session, roles):
        team = TeamDb(id=str(uuid.uuid4()), name=f"team-{uuid.uuid4().hex[:6]}", created_by="x", updated_by="x")
        db_session.add(team)
        db_session.flush()
        for role in roles:
            db_session.add(TeamMemberDb(
                id=str(uuid.uuid4()), team_id=team.id, member_type="user",
                member_identifier=f"{uuid.uuid4().hex[:6]}@example.com",
                app_role_override_id=role.id if role is not None else None, added_by="x",
            ))
        db_session.flush()
        return team

    def _members(self, db_session, team):
        db_session.expire_all()
        return db_session.query(TeamMemberDb).filter(TeamMemberDb.team_id == team.id).all()

    def test_app_role_rename_keeps_the_team_overrides_on_the_role(self, db_session, tmp_path):
        from src.models.settings import AppRoleUpdate

        manager = SettingsManager(db=db_session, settings=make_settings(tmp_path), workspace_client=None)
        role = self._app_role_db(db_session, "Steward Cascade")
        other = self._app_role_db(db_session, "Other Cascade")
        team = self._team_with_overrides(db_session, [role, other])

        manager.update_app_role(str(role.id), AppRoleUpdate(name="Curator Cascade"))

        members = self._members(db_session, team)
        assert sorted(m.app_role_override_id for m in members) == sorted([role.id, other.id])
        assert sorted(m.app_role_override for m in members) == ["Curator Cascade", "Other Cascade"]

    def test_usage_counts_team_overrides_of_the_role_by_id(self, db_session, tmp_path):
        steward = self._app_role_db(db_session, "Steward Usage")
        other = self._app_role_db(db_session, "Other Usage")
        self._team_with_overrides(db_session, [steward, steward, other, None])
        manager = SettingsManager(db=db_session, settings=make_settings(tmp_path), workspace_client=None)

        usage = asyncio.run(settings_routes.get_role_usage(role_id=str(steward.id), manager=manager, _=True))
        unused = asyncio.run(settings_routes.get_role_usage(
            role_id=str(self._app_role_db(db_session, "Unused Usage").id), manager=manager, _=True,
        ))

        assert usage == {"team_overrides": 2}
        assert unused == {"team_overrides": 0}

    def test_usage_of_an_unknown_role_is_404(self, db_session, tmp_path):
        manager = SettingsManager(db=db_session, settings=make_settings(tmp_path), workspace_client=None)

        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(settings_routes.get_role_usage(role_id=str(uuid.uuid4()), manager=manager, _=True))

        assert exc_info.value.status_code == 404
