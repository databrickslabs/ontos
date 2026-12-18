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
    client.users.list.return_value = [NS(id="user-1")]
    client.users.get.return_value = NS(id="user-1",user_name=ACTOR,active=True,groups=[])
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


def use_sp(case, allowed=True):
    case.client.current_user.me.return_value = NS(
        id="sp-1", user_name="app-sp", active=True, groups=[]
    )
    case.client.users.list.return_value = iter([NS(id="actor-1")])
    case.client.users.get.return_value = NS(
        id="actor-1", user_name=ACTOR, active=True, groups=[NS(display="stewards")]
    )
    name = ACTOR if allowed else "app-sp"
    case.client.permissions.get.return_value = NS(
        access_control_list=[
            NS(user_name=name, group_name=None, all_permissions=[NS(permission_level="CAN_MANAGE")])
        ]
    )
    case.client.apps.get_permissions.return_value = case.client.permissions.get.return_value
    case.client.catalogs.get.return_value = NS(owner="other")
    case.client.schemas.get.return_value = NS(owner="other")
    case.client.tables.get.return_value.owner = "other"
    case.client.grants.get_effective.side_effect = lambda kind, name_, **kw: NS(
        next_page_token=None,
        privilege_assignments=[
            NS(
                principal=name,
                privileges=[
                    NS(
                        privilege={
                            "catalog": "USE_CATALOG",
                            "schema": "USE_SCHEMA",
                            "table": "SELECT",
                        }[kind]
                    )
                ],
            )
        ],
    )


@pytest.mark.parametrize(
    "kind,target,scope",
    [
        ("table", "catalog.schema.inventory", META),
        ("dashboard", ID, "123"),
        ("notebook", "456", "123"),
        ("app", "inventory-app", "123"),
        ("query", ID, "123"),
        ("genie_space", "a" * 32, "123"),
    ],
)
@pytest.mark.parametrize("allowed", [False, True])
def test_sp_read_is_not_actor_permission(case, kind, target, scope, allowed):
    use_sp(case, allowed)
    context = TargetActorContext(ACTOR, delegated_principal_id="sp-1", actor_groups=("admins",))
    if allowed:
        assert validate_job_targets(case.client, [link(kind, target, scope)], ACCOUNT, context)
    else:
        with pytest.raises(HTTPException):
            validate_job_targets(case.client, [link(kind, target, scope)], ACCOUNT, context)
    case.client.users.get.assert_called_once_with("actor-1")


def test_sp_page_requires_explicit_product_gate(case):
    use_sp(case)
    with pytest.raises(HTTPException) as exc:
        validate_job_targets(
            case.client, [link("page", ID, ACCOUNT)], ACCOUNT, TargetActorContext(ACTOR)
        )
    assert exc.value.detail["code"] == "target_page_actor_authorization_unavailable"
    case.client.api_client.do.assert_not_called()


def test_actual_group_membership_required(case):
    use_sp(case)
    acl = case.client.permissions.get.return_value.access_control_list[0]
    acl.user_name = None
    acl.group_name = "stewards"
    assert validate_job_targets(
        case.client, [link("dashboard", ID, "123")], ACCOUNT, TargetActorContext(ACTOR)
    )
    use_sp(case)
    acl = case.client.permissions.get.return_value.access_control_list[0]
    acl.user_name = None
    acl.group_name = "admins"
    with pytest.raises(HTTPException):
        validate_job_targets(
            case.client,
            [link("dashboard", ID, "123")],
            ACCOUNT,
            TargetActorContext(ACTOR, actor_groups=("admins",)),
        )


def test_table_select_does_not_imply_use_catalog_or_schema(case):
    use_sp(case)
    case.client.grants.get_effective.side_effect = lambda *a, **kw: NS(
        next_page_token=None,
        privilege_assignments=[NS(principal=ACTOR, privileges=[NS(privilege="SELECT")])],
    )
    with pytest.raises(HTTPException):
        validate_job_targets(case.client, [link()], ACCOUNT, TargetActorContext(ACTOR))


def test_incomplete_grants_fail_closed(case):
    use_sp(case)
    case.client.grants.get_effective.side_effect = None
    case.client.grants.get_effective.return_value = NS(
        next_page_token="repeat", privilege_assignments=[]
    )
    with pytest.raises(HTTPException) as exc:
        validate_job_targets(case.client, [link()], ACCOUNT, TargetActorContext(ACTOR))
    assert exc.value.detail["code"] == "target_grants_incomplete"


def test_inactive_actor_is_denied_before_target_reads(case):
    use_sp(case)
    case.client.users.get.return_value.active = False
    with pytest.raises(HTTPException):
        validate_job_targets(case.client, [link()], ACCOUNT, TargetActorContext(ACTOR))
    case.client.tables.get.assert_not_called()


def test_effective_inherited_group_grants_and_empty_pages(case):
    use_sp(case)

    def grants(kind, name, **kwargs):
        if kwargs["page_token"] is None:
            return NS(next_page_token="next", privilege_assignments=[])
        required = {"catalog": "USE_CATALOG", "schema": "USE_SCHEMA", "table": "SELECT"}[kind]
        return NS(
            next_page_token=None,
            privilege_assignments=[NS(principal="stewards", privileges=[NS(privilege=required)])],
        )

    case.client.grants.get_effective.side_effect = grants
    assert validate_job_targets(case.client, [link()], ACCOUNT, TargetActorContext(ACTOR))
    assert case.client.grants.get_effective.call_count == 6


def test_native_acl_lookup_error_never_dispatches(case):
    use_sp(case)
    case.client.permissions.get.side_effect = RuntimeError("SECRET")
    dispatch = MagicMock()
    with pytest.raises(HTTPException) as exc:
        descriptors = validate_job_targets(
            case.client, [link("dashboard", ID, "123")], ACCOUNT, TargetActorContext(ACTOR)
        )
        dispatch(descriptors)
    assert "SECRET" not in str(exc.value.detail)
    dispatch.assert_not_called()


def asset_snapshot(kind="Table", location="catalog.schema.inventory", scope=META, **overrides):
    from src.models.knowledge_publications import SourceRef, SourceSnapshot

    attributes = {
        "platform": "databricks",
        "asset_type": kind,
        "location": location,
        "asset_scope_id": scope,
    }
    attributes.update(overrides)
    return SourceSnapshot(
        ref=SourceRef(entity_type="asset", entity_id=ID),
        name="Unrelated display title",
        version="v2",
        attributes=attributes,
    )


def derived(case, links, sources):
    from src.common.knowledge_targets import validate_source_linked_job_targets

    return validate_source_linked_job_targets(case.client, links, ACCOUNT, sources)


@pytest.mark.parametrize(
    "catalog_type,kind,target,scope",
    [
        ("Table", "table", "catalog.schema.inventory", META),
        ("Dashboard", "dashboard", ID, "123"),
        ("Notebook", "notebook", "456", "123"),
        ("App", "app", "inventory-app", "123"),
        ("Query", "query", ID, "123"),
        ("GenieSpace", "genie_space", "a" * 32, "123"),
        ("Page", "page", ID, ACCOUNT),
    ],
)
def test_exact_source_link_metadata_needs_no_sp_native_read(
    case, catalog_type, kind, target, scope
):
    case.client.tables.get.side_effect = RuntimeError("UC data access unavailable")
    result = derived(
        case, [link(kind, target, scope)], [asset_snapshot(catalog_type, target, scope)]
    )
    assert result[0]["asset_id"] == (ID if kind == "app" else target)
    for service in [
        "tables",
        "lakeview",
        "queries",
        "apps",
        "genie",
        "permissions",
        "current_user",
        "users",
        "api_client",
    ]:
        if kind == "app" and service == "apps":
            case.client.apps.get.assert_called_once_with(name=target)
        else:
            assert not getattr(case.client, service).mock_calls
    case.client.statement_execution.execute_statement.assert_not_called()


@pytest.mark.parametrize(
    "overrides",
    [
        {"location": "catalog.schema.other"},
        {"platform": "snowflake"},
        {"asset_type": "Dashboard"},
        {"location": None},
        {"asset_scope_id": None},
        {"asset_scope_id": ACCOUNT},
        {"asset_type": "Table inventory"},
    ],
)
def test_unmatched_or_incomplete_source_cannot_authorize_link(case, overrides):
    source = asset_snapshot(**overrides)
    source.name = "catalog.schema.inventory"
    with pytest.raises(HTTPException):
        derived(case, [link()], [source])


def test_product_summary_does_not_authorize_related_asset(case):
    from src.models.knowledge_publications import SourceRef, SourceSnapshot

    product = SourceSnapshot(
        ref=SourceRef(entity_type="data_product", entity_id="product"),
        name="Inventory",
        version="1",
        attributes={
            "assets": [asset_snapshot().model_dump()],
            "location": "catalog.schema.inventory",
            "platform": "databricks",
            "asset_type": "Table",
            "asset_scope_id": META,
        },
    )
    with pytest.raises(HTTPException):
        derived(case, [link()], [product])
    assert derived(case, [link()], [product, asset_snapshot()])


def test_uuid_normalization_only_never_title_matching(case):
    source = asset_snapshot("Dashboard", ID, "123")
    compact = ID.replace("-", "")
    assert derived(case, [link("dashboard", compact, "123")], [source])
    source.attributes["location"] = "Inventory dashboard"
    with pytest.raises(HTTPException):
        derived(case, [link("dashboard", compact, "123")], [source])


def test_duplicate_source_identity_and_browser_snapshot_are_refused(case):
    source = asset_snapshot()
    with pytest.raises(HTTPException):
        derived(case, [link()], [source, source])
    with pytest.raises(HTTPException):
        derived(case, [link()], [source.model_dump()])


def test_changed_source_binding_and_scope_never_dispatch_partial_batch(case):
    source = asset_snapshot()
    source.attributes["location"] = "catalog.schema.changed"
    dispatch = MagicMock()
    with pytest.raises(HTTPException):
        descriptors = derived(
            case, [link("external_url", "https://docs.example.invalid", ACCOUNT), link()], [source]
        )
        dispatch(descriptors)
    dispatch.assert_not_called()
    source = asset_snapshot()
    case.client.metastores.current.return_value.metastore_id = ACCOUNT
    with pytest.raises(HTTPException):
        derived(case, [link()], [source])


def test_preview_and_source_linked_job_resolve_same_canonical_app(case):
    links = [link("app", "inventory-app", "123")]
    preview = request_check(case, links)
    job = derived(case, links, [asset_snapshot("App", "inventory-app", "123")])
    assert preview == job
    assert job[0]["asset_id"] == ID
    assert "inventory-app" not in str(job)


def test_replaced_same_name_app_changes_descriptor_and_refuses_expected_identity(case):
    from src.common.knowledge_targets import validate_source_linked_job_targets

    links = [link("app", "inventory-app", "123")]
    sources = [asset_snapshot("App", "inventory-app", "123")]
    confirmed = request_check(case, links)
    assert (
        validate_source_linked_job_targets(
            case.client, links, ACCOUNT, sources, expected_target_identities=confirmed
        )
        == confirmed
    )
    case.client.apps.get.return_value.id = META
    fresh = derived(case, links, sources)
    assert fresh != confirmed
    assert fresh[0]["asset_id"] == META
    import hashlib
    import json

    assert (
        hashlib.sha256(json.dumps(fresh, sort_keys=True).encode()).digest()
        != hashlib.sha256(json.dumps(confirmed, sort_keys=True).encode()).digest()
    )
    dispatch = MagicMock()
    with pytest.raises(HTTPException) as exc:
        descriptors = validate_source_linked_job_targets(
            case.client, links, ACCOUNT, sources, expected_target_identities=confirmed
        )
        dispatch(descriptors)
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "target_identity_changed"
    dispatch.assert_not_called()


def test_app_identity_read_requires_exact_source_and_scope_first(case):
    with pytest.raises(HTTPException):
        derived(
            case,
            [link("app", "unrelated-app", "123")],
            [asset_snapshot("App", "inventory-app", "123")],
        )
    case.client.apps.get.assert_not_called()
    with pytest.raises(HTTPException):
        derived(
            case,
            [link("app", "inventory-app", "999")],
            [asset_snapshot("App", "inventory-app", "999")],
        )
    case.client.apps.get.assert_not_called()


@pytest.mark.parametrize(
    "name,app_id", [("different-app", ID), ("inventory-app", None), ("inventory-app", "not-a-uuid")]
)
def test_app_resolution_never_returns_mutable_name_or_wrong_identity(case, name, app_id):
    case.client.apps.get.return_value = NS(name=name, id=app_id)
    with pytest.raises(HTTPException):
        derived(
            case,
            [link("app", "inventory-app", "123")],
            [asset_snapshot("App", "inventory-app", "123")],
        )



def test_obo_target_matches_actual_upn_and_primary_not_secondary(case):
    primary='steward@primary.example'; upn='steward@directory.example'; secondary='shared@example.invalid'
    case.user=NS(email=primary,username=upn)
    case.client.current_user.me.return_value=NS(id='user-1',user_name=upn,active=True,groups=[],
        emails=[NS(value=primary),NS(value=secondary)])
    assert request_check(case,[link('app','inventory-app','123')])[0]['asset_id'] == ID
    case.user.email=secondary
    with pytest.raises(HTTPException):
        request_check(case,[link('app','inventory-app','123')])
    case.user.email=primary
    case.user.username='other@directory.example'
    with pytest.raises(HTTPException):
        request_check(case,[link('app','inventory-app','123')])


@pytest.mark.parametrize('acl_identifier', ['steward@primary.example','steward@directory.example','shared@example.invalid'])
def test_sp_actor_acl_uses_live_upn_primary_only(case,acl_identifier):
    from src.tests.unit.test_knowledge_execution import actor_directory,actor_scim
    scim=actor_scim()
    directory=actor_directory([scim])
    case.client.users=directory.users
    case.client.current_user.me.return_value=NS(id='sp-1',user_name='job-sp',active=True,groups=[])
    acl=case.client.permissions.get.return_value.access_control_list[0]
    acl.user_name=acl_identifier
    context=TargetActorContext(scim.emails[0].value)
    if acl_identifier == 'shared@example.invalid':
        with pytest.raises(HTTPException):
            validate_job_targets(case.client,[link('notebook','456','123')],ACCOUNT,context)
    else:
        assert validate_job_targets(case.client,[link('notebook','456','123')],ACCOUNT,context)


def test_matching_sp_username_is_not_a_matching_user_id(case):
    # A mutable username/email collision must not take the actor-token fast path.
    case.client.current_user.me.return_value.id = 'different-sp-id'
    case.client.permissions.get.return_value.access_control_list[0].user_name = 'job-sp'
    with pytest.raises(HTTPException):
        validate_job_targets(case.client,[link('notebook','456','123')],ACCOUNT,TargetActorContext(ACTOR))
    case.client.permissions.get.assert_called_once_with('notebooks','456')



@pytest.mark.parametrize('flags', [[False], [False,None]])
def test_obo_explicit_secondary_email_never_becomes_primary(case,flags):
    case.user=NS(email='shared@example.invalid',username='steward@directory.example')
    case.client.current_user.me.return_value=NS(id='user-1',user_name='steward@directory.example',active=True,groups=[],
        emails=[NS(value='shared@example.invalid',primary=flag) for flag in flags])
    with pytest.raises(HTTPException):
        request_check(case,[link('app','inventory-app','123')])
    case.client.apps.get.assert_not_called()
