"""Deleting a business role is refused with a coded error while it is in use, and saves
of workflows that reference a role lock it (see the PG race test in integration/)."""
import json
import uuid
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException as StarletteHTTPException

from src.common.api_errors import coded_http_exception_handler
from src.controller.business_roles_manager import (
    BusinessRoleInUseError,
    BusinessRolesManager,
)
from src.db_models.business_owners import BusinessOwnerDb
from src.db_models.business_roles import BusinessRoleDb
from src.db_models.process_workflows import ProcessWorkflowDb, WorkflowStepDb
from src.models.process_workflows import ProcessWorkflowUpdate, StepType, WorkflowStepCreate
from src.repositories.process_workflows_repository import (
    WorkflowBusinessRoleMissingError,
    _business_role_refs,
    process_workflow_repo,
)
from src.routes import business_roles_routes


def _role(db, *, name=None, is_system=False) -> BusinessRoleDb:
    role = BusinessRoleDb(
        id=uuid.uuid4(), name=name or f"Role {uuid.uuid4().hex[:8]}", is_system=is_system, status="active",
    )
    db.add(role)
    db.flush()
    return role


def _owner(db, role: BusinessRoleDb, *, is_active: bool = True) -> None:
    db.add(BusinessOwnerDb(
        object_type="data_product", object_id=str(uuid.uuid4()), user_email="owner@example.com",
        role_id=role.id, is_active=is_active,
    ))
    db.flush()


def _workflow_referencing(db, role: BusinessRoleDb, *, name: str) -> ProcessWorkflowDb:
    wf = ProcessWorkflowDb(id=str(uuid.uuid4()), name=name, trigger_config="{}")
    db.add(wf)
    db.flush()
    db.add(WorkflowStepDb(
        id=str(uuid.uuid4()), workflow_id=wf.id, step_id="approve", step_type="approval",
        config=json.dumps({"approvers": [f"business:{role.id}"]}), order=0,
    ))
    db.flush()
    return wf


@pytest.fixture
def manager() -> BusinessRolesManager:
    return BusinessRolesManager()


def _call_delete_route(db, role_id: uuid.UUID):
    """Call the DELETE route function directly (no HTTP stack, no audit service)."""
    audit = MagicMock()
    user = MagicMock(email="admin@example.com", username="admin")
    request = MagicMock()
    return business_roles_routes.delete_role(
        role_id=role_id, request=request, db=db, audit_manager=audit,
        current_user=user, manager=business_roles_routes.get_business_roles_manager(),
    )


class TestDeleteBusinessRoleManager:

    def test_role_with_inactive_owner_assignment_is_refused(self, db_session, manager):
        role = _role(db_session)
        _owner(db_session, role, is_active=False)

        with pytest.raises(BusinessRoleInUseError) as exc_info:
            manager.delete_role(db_session, role_id=role.id)

        assert exc_info.value.code == "business_role_in_use"
        assert exc_info.value.params == {"owner_assignments": 1, "workflows": []}
        assert "Set it to Deprecated instead" in str(exc_info.value)
        assert db_session.get(BusinessRoleDb, role.id) is not None

    def test_role_used_by_workflow_step_is_refused_and_lists_workflow(self, db_session, manager):
        role = _role(db_session)
        wf = _workflow_referencing(db_session, role, name="Access approval")

        with pytest.raises(BusinessRoleInUseError) as exc_info:
            manager.delete_role(db_session, role_id=role.id)

        assert exc_info.value.params["owner_assignments"] == 0
        assert exc_info.value.params["workflows"] == [{"id": str(wf.id), "name": "Access approval"}]
        assert db_session.get(BusinessRoleDb, role.id) is not None

    def test_role_with_owners_and_workflows_reports_both(self, db_session, manager):
        role = _role(db_session)
        _owner(db_session, role)
        _owner(db_session, role, is_active=False)
        _workflow_referencing(db_session, role, name="Review")

        with pytest.raises(BusinessRoleInUseError) as exc_info:
            manager.delete_role(db_session, role_id=role.id)

        assert exc_info.value.params["owner_assignments"] == 2
        assert len(exc_info.value.params["workflows"]) == 1
        assert "2 owner assignment(s)" in str(exc_info.value)
        assert "1 workflow(s)" in str(exc_info.value)

    def test_built_in_role_without_references_is_deleted(self, db_session, manager):
        role = _role(db_session, is_system=True)

        manager.delete_role(db_session, role_id=role.id)

        assert db_session.get(BusinessRoleDb, role.id) is None

    def test_unreferenced_custom_role_is_deleted(self, db_session, manager):
        role = _role(db_session)

        result = manager.delete_role(db_session, role_id=role.id)

        assert result.id == role.id
        assert db_session.get(BusinessRoleDb, role.id) is None

    def test_workflow_usage_lists_workflows_once(self, db_session, manager):
        role = _role(db_session)
        wf = _workflow_referencing(db_session, role, name="Once")
        db_session.add(WorkflowStepDb(
            id=str(uuid.uuid4()), workflow_id=wf.id, step_id="notify", step_type="notification",
            config=json.dumps({"recipients": [f"business:{role.id}"]}), order=1,
        ))
        db_session.flush()

        usage = manager.get_workflow_usage(db_session, role_id=role.id)

        assert usage == [{"id": str(wf.id), "name": "Once"}]

    def test_delete_locks_the_role_row_before_counting_references(self, manager):
        role_id = uuid.uuid4()
        db = MagicMock()
        role = MagicMock(id=role_id, name="Locked")
        db.query.return_value.filter.return_value.with_for_update.return_value.populate_existing \
            .return_value.first.return_value = role
        calls = []

        def in_use(*_args, **_kwargs):
            calls.append("count")
            return None

        with patch.object(manager, "_in_use_error", side_effect=in_use), \
                patch.object(manager, "_to_read", return_value=MagicMock()), \
                patch.object(manager._repo, "remove", side_effect=lambda **_kw: calls.append("delete")):
            manager.delete_role(db, role_id=role_id)

        db.query.return_value.filter.return_value.with_for_update.assert_called_once_with()
        assert calls == ["count", "delete"]

    def test_delete_of_missing_role_is_not_found(self, db_session, manager):
        from src.common.errors import NotFoundError

        with pytest.raises(NotFoundError):
            manager.delete_role(db_session, role_id=uuid.uuid4())


class TestWorkflowSaveLocksBusinessRoles:

    def test_references_are_read_from_dicts_and_stored_json(self):
        role_id = uuid.uuid4()
        as_dict = {"recipients": [f"business:{role_id}"]}

        assert _business_role_refs([as_dict]) == {role_id}
        assert _business_role_refs([json.dumps(as_dict), None, {}]) == {role_id}
        assert _business_role_refs([{"recipients": ["business:not-a-uuid"]}]) == set()

    def test_existing_role_passes_and_is_locked_key_share(self, db_session):
        from sqlalchemy import event

        role = _role(db_session)
        locks = []

        def _capture(state):
            for_update = getattr(state.statement, "_for_update_arg", None)
            if for_update is not None:
                locks.append(for_update)

        event.listen(db_session, "do_orm_execute", _capture)
        try:
            # No error: the referenced role exists
            assert process_workflow_repo._lock_business_roles(db_session, {role.id}) is None
        finally:
            event.remove(db_session, "do_orm_execute", _capture)

        assert len(locks) == 1
        assert locks[0].key_share is True
        assert locks[0].read is False

    def test_new_reference_to_a_deleted_role_is_refused(self, db_session):
        missing = uuid.uuid4()

        with pytest.raises(WorkflowBusinessRoleMissingError) as exc_info:
            process_workflow_repo._lock_business_roles(db_session, {missing})

        assert exc_info.value.code == "business_role_not_found"
        assert exc_info.value.params == {"role_ids": [str(missing)]}

    def test_dangling_reference_the_workflow_already_has_is_kept(self, db_session):
        missing = uuid.uuid4()

        process_workflow_repo._lock_business_roles(db_session, {missing}, already={missing})

    def test_refused_update_changes_nothing_of_the_workflow(self, db_session):
        role = _role(db_session)
        wf = _workflow_referencing(db_session, role, name="Before")
        version_before = wf.version
        missing = uuid.uuid4()

        with pytest.raises(WorkflowBusinessRoleMissingError):
            process_workflow_repo.update(
                db_session, str(wf.id),
                ProcessWorkflowUpdate(name="After", steps=[WorkflowStepCreate(
                    step_id="notify", name="Notify", step_type=StepType.NOTIFICATION,
                    config={"recipients": [f"business:{missing}"]}, order=0,
                )]),
            )

        db_session.refresh(wf)
        assert wf.name == "Before"
        assert wf.version == version_before

    def test_lock_query_asks_for_key_share_in_id_order(self):
        db = MagicMock()
        db.query.return_value.filter.return_value.order_by.return_value.with_for_update.return_value.all \
            .return_value = []
        role_id = uuid.uuid4()

        with pytest.raises(WorkflowBusinessRoleMissingError):
            process_workflow_repo._lock_business_roles(db, {role_id})

        db.query.return_value.filter.return_value.order_by.return_value.with_for_update \
            .assert_called_once_with(key_share=True)


class TestDeleteBusinessRoleRoute:

    def test_referenced_role_answers_409_with_references(self, db_session):
        role = _role(db_session)
        _owner(db_session, role, is_active=False)

        app = FastAPI()
        app.add_exception_handler(StarletteHTTPException, coded_http_exception_handler)

        @app.delete("/roles/{role_id}")
        def _delete(role_id: uuid.UUID):
            return _call_delete_route(db_session, role_id)

        response = TestClient(app).delete(f"/roles/{role.id}")

        assert response.status_code == 409
        detail = response.json()["detail"]
        assert detail["code"] == "business_role_in_use"
        assert detail["params"] == {"owner_assignments": 1, "workflows": []}
        assert "still used by 1 owner assignment(s)" in detail["message"]
        assert "Set it to Deprecated instead" in detail["message"]

    def test_route_raises_http_409_chained_to_coded_error(self, db_session):
        role = _role(db_session)
        _owner(db_session, role)

        with pytest.raises(HTTPException) as exc_info:
            _call_delete_route(db_session, role.id)

        assert exc_info.value.status_code == 409
        assert isinstance(exc_info.value.__cause__, BusinessRoleInUseError)
        assert exc_info.value.detail == str(exc_info.value.__cause__)
