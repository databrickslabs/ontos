"""Route-level permission matrix for Authority Resolution (#1294 beta).

Every ``/api/authority/...`` route on the real app declares its minimum level on the feature
``authority-resolution`` through ``PermissionChecker``. This file pins that table and fails on
any new route under the prefix that has no checker (an explicit allowlist is the only way to
leave one open). It then checks the refusal behaviour of each level (None, Read-only,
Read-write, Admin) without starting the HTTP stack.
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

FEATURE = "authority-resolution"
PREFIX = "/api/authority"
RO = FeatureAccessLevel.READ_ONLY
USE = FeatureAccessLevel.USE
RW = FeatureAccessLevel.READ_WRITE
AD = FeatureAccessLevel.ADMIN

# Routes under the prefix that are intentionally open (no PermissionChecker). Empty: none exist.
OPEN_ALLOWLIST: set = set()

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
    # Resolve and test floor at Read-only: a Read-only caller resolves or tests only as itself, and
    # recording needs Use (both checked in the handler, see test_authority_permission_levels).
    ("POST", "/api/authority/relations/{relation_id}/resolve"): RO,
    ("POST", "/api/authority/relations/{relation_id}/test"): RO,
    ("GET", "/api/authority/relations/{relation_id}/decisions"): RO,
    # The decision chain of one case (decision correlation): read-only, as the per-relation list is.
    ("GET", "/api/authority/decisions"): RO,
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
    ("GET", "/api/authority/adm-schema/demo-seed"): RO,
    # ARF 1.2.0 beta (#1294 author feedback A1): the policy-basis gate and the app settings.
    ("GET", "/api/authority/settings"): RO,
    ("PUT", "/api/authority/settings"): AD,
    ("POST", "/api/authority/relations/{relation_id}/basis-exception"): AD,
    ("DELETE", "/api/authority/relations/{relation_id}/basis-exception"): AD,
    ("POST", "/api/authority/recompute-scheduled"): AD,
    ("GET", "/api/authority/relations/{relation_id}/review-tracking"): RO,
    ("GET", "/api/authority/relations/{relation_id}/review-context"): RO,
    ("POST", "/api/authority/participants/{participant_id}/submit-review"): RW,
    # Maturity (routes/maturity_routes.py). Evaluate persists a snapshot, so it needs Read-write.
    ("GET", "/api/authority/relations/{relation_id}/maturity"): RO,
    ("POST", "/api/authority/relations/{relation_id}/maturity/evaluate"): RW,
    ("GET", "/api/authority/relations/{relation_id}/maturity/history"): RO,
    ("GET", "/api/authority/policies"): RO,
    ("POST", "/api/authority/policies"): RW,
    ("GET", "/api/authority/policies/{policy_id}"): RO,
    ("PUT", "/api/authority/policies/{policy_id}"): RW,
    ("DELETE", "/api/authority/policies/{policy_id}"): RW,
    ("GET", "/api/authority/policies/{policy_id}/versions"): RO,
    ("POST", "/api/authority/policies/{policy_id}/versions"): RW,
    ("GET", "/api/authority/policies/{policy_id}/dependents"): RO,
}


def _app_routes():
    """Every APIRoute under the prefix, from every APIRouter defined in src/routes."""
    import importlib
    import pkgutil

    from fastapi import APIRouter

    import src.routes as routes_pkg

    for info in pkgutil.iter_modules(routes_pkg.__path__):
        importlib.import_module(f"src.routes.{info.name}")
    routers = {id(v): v for mod in list(__import__("sys").modules.values())
               if getattr(mod, "__name__", "").startswith("src.routes.")
               for v in vars(mod).values() if isinstance(v, APIRouter)}
    seen, out = set(), []
    for router in routers.values():
        for r in router.routes:
            if isinstance(r, APIRoute) and r.path.startswith(PREFIX):
                key = (tuple(sorted(r.methods)), r.path)
                if key not in seen:
                    seen.add(key)
                    out.append(r)
    return out


def _protected_and_open():
    protected, open_routes = {}, set()
    for route in _app_routes():
        checkers = [d.call for d in route.dependant.dependencies if isinstance(d.call, PermissionChecker)]
        for method in route.methods:
            if checkers:
                protected[(method, route.path)] = checkers[0]
            else:
                open_routes.add((method, route.path))
    return protected, open_routes


PROTECTED, OPEN = _protected_and_open()


def test_every_authority_route_on_the_app_is_pinned_or_allowlisted():
    assert OPEN - OPEN_ALLOWLIST == set(), "unprotected /api/authority routes: %s" % sorted(OPEN - OPEN_ALLOWLIST)
    assert set(PROTECTED) == set(MATRIX), (
        "route inventory changed: missing=%s extra=%s"
        % (sorted(set(MATRIX) - set(PROTECTED)), sorted(set(PROTECTED) - set(MATRIX)))
    )


def test_each_route_checks_the_feature_at_its_pinned_level():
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
@pytest.mark.parametrize("held", [RO, USE, RW, AD], ids=["read-only", "use", "read-write", "admin"])
def test_a_level_is_refused_only_below_the_route_requirement(key, held):
    required = MATRIX[key]
    rank = {RO: 1, USE: 2, RW: 3, AD: 4}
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
