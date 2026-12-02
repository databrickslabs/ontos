"""Route-level permission matrix for Authority Resolution (#1294 beta).

Every ``/api/authority/...`` route declares its minimum level on the feature
``authority-resolution`` through ``PermissionChecker``. This file pins that table, so a new
route or a changed level is a deliberate test edit, and checks the refusal behaviour of
each level (Read-only, Read-write, Admin) without starting the HTTP stack.
"""
import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from fastapi.routing import APIRoute

from src.common.authorization import PermissionChecker
from src.common.features import FeatureAccessLevel
from src.controller.authorization_manager import AuthorizationManager
from src.models.users import UserInfo
from src.routes import authority_policy_routes, authority_resolution_routes

FEATURE = "authority-resolution"
RO = FeatureAccessLevel.READ_ONLY
RW = FeatureAccessLevel.READ_WRITE
AD = FeatureAccessLevel.ADMIN

# (method, path) -> minimum level. Conditional rules inside a handler (resolve with
# record=true, the dry-run test route, app_sp references) are covered by their own tests.
MATRIX = {
    ("GET", "/api/authority/relations"): RO,
    ("POST", "/api/authority/relations"): RW,
    ("GET", "/api/authority/relations/{relation_id}"): RO,
    ("PUT", "/api/authority/relations/{relation_id}"): RW,
    ("DELETE", "/api/authority/relations/{relation_id}"): AD,
    ("GET", "/api/authority/relations/{relation_id}/versions"): RO,
    ("POST", "/api/authority/relations/{relation_id}/versions"): RW,
    ("POST", "/api/authority/relations/{relation_id}/compute-dnaco"): RW,
    ("POST", "/api/authority/relations/{relation_id}/status"): RW,
    ("POST", "/api/authority/affirmations/{affirmation_id}/affirm"): RW,
    ("POST", "/api/authority/relations/resolve-by-concept"): RO,
    ("POST", "/api/authority/relations/{relation_id}/resolve"): RO,
    ("POST", "/api/authority/relations/{relation_id}/test"): RO,
    ("GET", "/api/authority/relations/{relation_id}/decisions"): RO,
    ("GET", "/api/authority/relations/{relation_id}/dna-runs"): RO,
    ("POST", "/api/authority/relations/{relation_id}/start-review"): RW,
    ("GET", "/api/authority/relation-slugs"): RO,
    ("GET", "/api/authority/relations/{relation_id}/prerequisites"): RO,
    ("GET", "/api/authority/relations/{relation_id}/resource-refs"): RO,
    ("GET", "/api/authority/mcp-services"): RW,
    ("GET", "/api/authority/mcp-services/tools"): RW,
    ("GET", "/api/authority/entity-ref-candidates"): RO,
    ("GET", "/api/authority/relations/{relation_id}/criteria"): RO,
    ("GET", "/api/authority/criteria/policies"): RO,
    ("GET", "/api/authority/criteria/templates"): RO,
    ("POST", "/api/authority/criteria/validate"): RO,
    ("POST", "/api/authority/rule/validate"): RO,
    ("GET", "/api/authority/adm-schema"): RO,
    ("POST", "/api/authority/adm-schema/check"): AD,
    ("PUT", "/api/authority/adm-schema"): AD,
    ("GET", "/api/authority/adm-schema/ddl"): RO,
    ("POST", "/api/authority/recompute-scheduled"): AD,
    ("GET", "/api/authority/relations/{relation_id}/review-tracking"): RO,
    ("GET", "/api/authority/relations/{relation_id}/review-context"): RO,
    ("POST", "/api/authority/participants/{participant_id}/submit-review"): RW,
    ("GET", "/api/authority/policies"): RO,
    ("POST", "/api/authority/policies"): RW,
    ("GET", "/api/authority/policies/{policy_id}"): RO,
    ("PUT", "/api/authority/policies/{policy_id}"): RW,
    ("DELETE", "/api/authority/policies/{policy_id}"): RW,
    ("GET", "/api/authority/policies/{policy_id}/versions"): RO,
    ("POST", "/api/authority/policies/{policy_id}/versions"): RW,
    ("GET", "/api/authority/policies/{policy_id}/dependents"): RO,
}


def _protected_routes():
    out = {}
    for module in (authority_resolution_routes, authority_policy_routes):
        for route in module.router.routes:
            if not isinstance(route, APIRoute):
                continue
            for dep in route.dependant.dependencies:
                if isinstance(dep.call, PermissionChecker):
                    for method in route.methods:
                        out[(method, route.path)] = dep.call
    return out


PROTECTED = _protected_routes()


def test_every_authority_route_has_its_pinned_level():
    assert set(PROTECTED) == set(MATRIX), (
        "route inventory changed: missing=%s extra=%s"
        % (sorted(set(MATRIX) - set(PROTECTED)), sorted(set(PROTECTED) - set(MATRIX)))
    )
    for key, level in MATRIX.items():
        assert PROTECTED[key].feature_id == FEATURE, key
        assert PROTECTED[key].required_level == level, key


def _run_checker(checker: PermissionChecker, level: FeatureAccessLevel):
    auth = AuthorizationManager.__new__(AuthorizationManager)  # has_permission uses no instance state
    user = UserInfo(email="steward@example.com", username="steward", user="steward", ip=None, groups=["x"])
    perms = {FEATURE: level}
    with patch("src.common.authorization.resolve_effective_permissions", AsyncMock(return_value=perms)):
        return asyncio.run(checker(request=None, user_details=user, auth_manager=auth))


@pytest.mark.parametrize("key", sorted(MATRIX))
@pytest.mark.parametrize("held", [RO, RW, AD], ids=["read-only", "read-write", "admin"])
def test_a_level_is_refused_only_below_the_route_requirement(key, held):
    required = MATRIX[key]
    rank = {RO: 1, RW: 2, AD: 3}
    if rank[held] >= rank[required]:
        assert _run_checker(PROTECTED[key], held) is None
    else:
        with pytest.raises(HTTPException) as exc:
            _run_checker(PROTECTED[key], held)
        assert exc.value.status_code == 403
        assert FEATURE in exc.value.detail


def test_no_access_is_refused_on_every_route():
    for key in MATRIX:
        with pytest.raises(HTTPException) as exc:
            _run_checker(PROTECTED[key], FeatureAccessLevel.NONE)
        assert exc.value.status_code == 403, key
