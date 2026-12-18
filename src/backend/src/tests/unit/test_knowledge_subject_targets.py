"""Immutable subject propagation to native target ACL verification."""

# ruff: noqa: F811 - imported pytest fixture registration
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from src.common.knowledge_subjects import capture_authenticated_subject
from src.common.knowledge_targets import TargetActorContext, validate_job_targets
from src.models.users import UserInfo
from src.tests.unit.test_knowledge_targets import ACCOUNT, link
from src.tests.unit.test_knowledge_targets import case as case


@pytest.mark.parametrize("mismatch", [False, True])
def test_native_target_uses_current_immutable_subject_and_no_alias_filters(case, mismatch):
    upn, email = "steward@directory.example", "steward@primary.example"
    principal = case.client.users.get.return_value
    principal.user_name = upn
    principal.emails = [SimpleNamespace(value=email, primary=True)]
    user = UserInfo(email=email, username=upn, user="Steward", groups=[], ip=None)
    marker = capture_authenticated_subject(
        case.client,
        user,
        "a" * 64,
        revision_id="revision-id",
        revision=1,
        policy_fingerprint="current-policy",
    )
    case.client.current_user.me.return_value = SimpleNamespace(
        id="sp-writer",
        user_name="job-principal",
        active=True,
        groups=[],
    )
    case.client.permissions.get.return_value.access_control_list[0].user_name = upn
    case.client.users.list.reset_mock()
    case.client.permissions.get.reset_mock()
    context = TargetActorContext(
        actor=email,
        subject_context={
            "trusted_subject": marker,
            "plan_hash": "a" * 64,
            "expected_revision_id": "revision-id",
            "expected_revision": 1,
            "expected_policy_fingerprint": "current-policy",
        },
    )
    if mismatch:
        principal.id = "recycled-subject"
        with pytest.raises(HTTPException):
            validate_job_targets(case.client, [link("notebook", "456", "123")], ACCOUNT, context)
        case.client.permissions.get.assert_not_called()
    else:
        assert (
            validate_job_targets(
                case.client,
                [link("notebook", "456", "123")],
                ACCOUNT,
                context,
            )[0]["asset_id"]
            == "456"
        )
        case.client.permissions.get.assert_called_once()
    case.client.users.list.assert_not_called()
