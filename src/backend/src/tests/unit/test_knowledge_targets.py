"""Target authorization outcomes and absence of unauthorized dispatch/writes."""

from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from src.common.knowledge_targets import TargetActorContext, validate_job_targets, validate_targets

ACCOUNT = "11111111-1111-4111-8111-111111111111"
ID = "22222222-2222-4222-8222-222222222222"
META = "33333333-3333-4333-8333-333333333333"
ACTOR = "steward@example.invalid"


def link(kind="table", target="catalog.schema.inventory", scope=META):
    return {"category": "SOURCE", "target_type": kind, "target": target, "asset_scope_id": scope}


@pytest.fixture
def case():
    client = MagicMock()
    client.current_user.me.return_value = NS(id="user-1", user_name=ACTOR, active=True, groups=[])
    client.get_workspace_id.return_value = 123
    client.metastores.current.return_value = NS(metastore_id=META)
    client.tables.get.return_value = NS(full_name="catalog.schema.inventory")
    client.lakeview.get.return_value = NS(dashboard_id=ID)
    client.apps.get.return_value = NS(name="inventory-app", id=ID)
    client.queries.get.return_value = NS(id=ID)
    client.genie.get_space.return_value = NS(space_id="a" * 32)
    client.api_client.do.return_value = {"name": "pages/" + ID}
    client.config.account_id = ACCOUNT
    client.permissions.get.return_value = NS(
        access_control_list=[
            NS(
                user_name=ACTOR,
                group_name=None,
                all_permissions=[NS(permission_level="CAN_READ")],
            )
        ]
    )
    request = NS(headers={"x-forwarded-access-token": "user-token"})
    return NS(client=client, request=request, user=NS(email=ACTOR))


def request_check(case, links):
    with patch("src.common.knowledge_targets.get_obo_workspace_client", return_value=case.client):
        return validate_targets(case.request, case.user, links, ACCOUNT)


@pytest.mark.parametrize(
    "kind,target,scope,expected",
    [
        ("table", "catalog.schema.inventory", META, "catalog.schema.inventory"),
        ("dashboard", ID, "123", ID),
        ("notebook", "456", "123", "456"),
        ("app", "inventory-app", "123", ID),
        ("query", ID, "123", ID),
        ("genie_space", "a" * 32, "123", "a" * 32),
        ("page", ID, ACCOUNT, ID),
        (
            "external_url",
            "https://docs.example.invalid/inventory",
            ACCOUNT,
            "https://docs.example.invalid/inventory",
        ),
    ],
)
def test_each_supported_target_returns_only_authorized_descriptor(
    case, kind, target, scope, expected
):
    result = request_check(case, [link(kind, target, scope)])
    assert len(result) == 1
    assert result[0]["asset_id"] == expected
    assert result[0]["asset_scope_id"] == scope
    assert set(result[0]) == {"category", "asset_type", "asset_scope_id", "asset_id"}
    case.client.tables.list.assert_not_called()
    case.client.statement_execution.execute_statement.assert_not_called()
    case.client.api_client.do.assert_not_called() if kind != "page" else None


@pytest.mark.parametrize(
    "kind,target,scope,service",
    [
        ("table", "catalog.schema.inventory", META, "tables"),
        ("dashboard", ID, "123", "lakeview"),
        ("notebook", "456", "123", "permissions"),
        ("app", "inventory-app", "123", "apps"),
        ("query", ID, "123", "queries"),
        ("genie_space", "a" * 32, "123", "genie"),
        ("page", ID, ACCOUNT, "api_client"),
    ],
)
def test_denied_native_target_never_dispatches_job(case, kind, target, scope, service):
    member = {"genie": "get_space", "api_client": "do"}.get(service, "get")
    getattr(getattr(case.client, service), member).side_effect = RuntimeError("SECRET metadata")
    enqueue = MagicMock()
    with pytest.raises(HTTPException) as exc:
        descriptors = request_check(case, [link(kind, target, scope)])
        enqueue(descriptors)
    assert exc.value.status_code == 403
    assert "SECRET" not in str(exc.value.detail)
    enqueue.assert_not_called()


def test_positive_dispatch_control(case):
    enqueue = MagicMock()
    enqueue(request_check(case, [link()]))
    enqueue.assert_called_once()


@pytest.mark.parametrize(
    "bad",
    [
        link(scope=None),
        link("page", ID, META),
        link("query", ID, "999"),
        link(scope=ACCOUNT),
        link("user", "123", ACCOUNT),
        link("external_url", "http://example.invalid", ACCOUNT),
        link("external_url", "https://user:password@example.invalid", ACCOUNT),
        link("table", "catalog.schema.table;DROP", META),
        link("notebook", "/Workspace/secret", "123"),
    ],
)
def test_invalid_scope_and_input_fail_closed(case, bad):
    with pytest.raises(HTTPException):
        request_check(case, [bad])


def test_no_user_token_never_uses_sp_even_if_fallback_configured(case):
    case.request.headers = {}
    with (
        patch("src.common.knowledge_targets.get_obo_workspace_client") as factory,
        pytest.raises(HTTPException),
    ):
        validate_targets(case.request, case.user, [link()], ACCOUNT)
    factory.assert_not_called()


def test_obo_identity_must_match_authenticated_actor(case):
    case.client.current_user.me.return_value.user_name = "other@example.invalid"
    with pytest.raises(HTTPException):
        request_check(case, [link()])
    case.client.tables.get.assert_not_called()


def test_notebook_acl_must_grant_actor_or_group_read(case):
    case.client.permissions.get.return_value.access_control_list[
        0
    ].user_name = "other@example.invalid"
    with pytest.raises(HTTPException):
        request_check(case, [link("notebook", "456", "123")])
    case.client.current_user.me.return_value.groups = [NS(display="stewards")]
    case.client.permissions.get.return_value.access_control_list[0].group_name = "stewards"
    assert request_check(case, [link("notebook", "456", "123")])


def test_job_rechecks_current_user_target_access(case):
    context = TargetActorContext(ACTOR)
    assert validate_job_targets(case.client, [link()], ACCOUNT, context)
    case.client.tables.get.side_effect = RuntimeError("permission revoked")
    with pytest.raises(HTTPException):
        validate_job_targets(case.client, [link()], ACCOUNT, context)


@pytest.mark.parametrize(
    "enabled,delegate,passes",
    [
        (False, "sp-1", False),
        (True, None, False),
        (True, "wrong", False),
        (True, "sp-1", True),
    ],
)
def test_job_sp_requires_explicit_config_and_exact_delegated_principal(
    case, enabled, delegate, passes
):
    case.client.current_user.me.return_value = NS(
        id="sp-1", user_name="app-sp", active=True, groups=[]
    )
    context = TargetActorContext(ACTOR, delegated_principal_id=delegate)
    with patch(
        "src.common.knowledge_targets.get_settings", return_value=NS(OBO_ALLOW_SP_FALLBACK=enabled)
    ):
        if passes:
            assert validate_job_targets(case.client, [link()], ACCOUNT, context)
        else:
            with pytest.raises(HTTPException):
                validate_job_targets(case.client, [link()], ACCOUNT, context)
            case.client.tables.get.assert_not_called()


def test_external_url_is_not_fetched(case):
    case.request.headers = {}
    result = request_check(case, [link("external_url", "https://docs.example.invalid", ACCOUNT)])
    assert result
    case.client.current_user.me.assert_not_called()
    case.client.api_client.do.assert_not_called()


def test_page_requires_verified_account_binding(case):
    case.client.config.account_id = None
    with pytest.raises(HTTPException):
        request_check(case, [link("page", ID, ACCOUNT)])
    case.client.api_client.do.assert_not_called()


def test_delegated_notebook_uses_actor_acl_not_sp_acl(case):
    case.client.current_user.me.return_value = NS(
        id="sp-1", user_name="app-sp", active=True, groups=[]
    )
    context = TargetActorContext(ACTOR, delegated_principal_id="sp-1")
    with patch(
        "src.common.knowledge_targets.get_settings", return_value=NS(OBO_ALLOW_SP_FALLBACK=True)
    ):
        assert validate_job_targets(case.client, [link("notebook", "456", "123")], ACCOUNT, context)
        case.client.permissions.get.return_value.access_control_list[0].user_name = "app-sp"
        with pytest.raises(HTTPException):
            validate_job_targets(case.client, [link("notebook", "456", "123")], ACCOUNT, context)


def test_denied_job_batch_never_returns_partial_descriptors(case):
    context = TargetActorContext(ACTOR)
    case.client.queries.get.side_effect = RuntimeError("permission revoked")
    write_links = MagicMock()
    with pytest.raises(HTTPException):
        result = validate_job_targets(
            case.client, [link(), link("query", ID, "123")], ACCOUNT, context
        )
        write_links(result)
    write_links.assert_not_called()


def test_table_metadata_lookup_excludes_browse_only_access(case):
    request_check(case, [link()])
    case.client.tables.get.assert_called_once_with(
        full_name="catalog.schema.inventory", include_browse=False
    )


def test_dashboard_accepts_native_compact_identifier(case):
    case.client.lakeview.get.return_value.dashboard_id = "a" * 32
    assert request_check(case, [link("dashboard", "a" * 32, "123")])[0]["asset_id"] == "a" * 32


def test_bounded_batch_and_no_trusted_actor_fail_before_native_calls(case):
    with pytest.raises(HTTPException):
        request_check(case, [link()] * 101)
    with pytest.raises(HTTPException):
        validate_job_targets(case.client, [link()], ACCOUNT, {"actor": ACTOR})
    case.client.tables.get.assert_not_called()
