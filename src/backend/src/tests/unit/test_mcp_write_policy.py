"""Preview-then-apply for agent writes over MCP (#2190, slice 1).

* every tool is read, write or destructive;
* ``MCP_ALLOWED_WRITE_TOOLS`` lists the write tools MCP offers (unset: as before);
* with ``MCP_CONFIRM_DESTRUCTIVE`` a destructive tool takes two calls: a preview and a
  token that is short lived, single use and bound to the caller, the tool and the
  exact arguments;
* both calls are audited, and the refusals are coded.
"""
import asyncio
import json
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import src.tools.caller as tool_caller
from src.common.config import Settings
from src.common.features import FeatureAccessLevel
from src.db_models.data_contracts import DataContractDb
from src.db_models.data_domains import DataDomain
from src.db_models.data_products import DataProductDb, DataProductSubscriptionDb
from src.db_models.domain_associations import EntityDomainAssociationDb
from src.db_models.projects import ProjectDb
from src.db_models.semantic_links import EntitySemanticLinkDb
from src.db_models.tags import EntityTagAssociationDb, TagDb, TagNamespaceDb
from src.db_models.teams import TeamDb
from src.models.users import UserInfo
from src.routes.mcp_routes import MCPHandler
from src.tools import classification as cls
from src.tools import confirmation as conf
from src.tools import write_gate
from src.tools.base import ToolCaller, ToolContext, ToolResult
from src.tools.registry import create_default_registry

ADMIN = FeatureAccessLevel.ADMIN
SUE = UserInfo(email="sue@example.com", username="sue", user="Sue", ip=None, groups=["g"])
BOB = UserInfo(email="bob@example.com", username="bob", user="Bob", ip=None, groups=["g"])
FORWARDED = {"x-forwarded-access-token": "user-token"}

DESTRUCTIVE = {
    "delete_data_product", "delete_data_contract", "delete_domain", "delete_team",
    "delete_project", "delete_tag", "remove_tag_from_entity", "remove_semantic_link",
}


def _run(coro):
    return asyncio.run(coro)


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    fake = FakeClock()
    monkeypatch.setattr(conf.confirmation_store, "_clock", fake)
    conf.confirmation_store.clear()
    yield fake
    conf.confirmation_store.clear()


def _settings(**kwargs):
    base = dict(MCP_ALLOWED_WRITE_TOOLS=None, MCP_CONFIRM_DESTRUCTIVE=False,
                MCP_CONFIRMATION_TTL_SECONDS=300)
    return SimpleNamespace(**{**base, **kwargs})


# --- Classification ---------------------------------------------------------

class TestClassification:
    def test_every_registered_tool_has_a_class(self):
        names = set(create_default_registry().list_tool_names())
        assert names - set(cls.TOOL_CLASSES) == set(), "classify the new tool"
        assert set(cls.TOOL_CLASSES) - names == set(), "a class for a tool that is gone"

    def test_the_destructive_tools_are_the_deletes_and_removals(self):
        got = {n for n, c in cls.TOOL_CLASSES.items() if c == cls.DESTRUCTIVE}
        assert got == DESTRUCTIVE

    def test_each_class_is_used(self):
        assert {cls.READ, cls.WRITE, cls.DESTRUCTIVE} == set(cls.TOOL_CLASSES.values())

    def test_a_tool_that_needs_a_write_scope_or_level_is_never_read(self):
        # execute_sparql_query is Admin-only but reads
        for tool in create_default_registry().list_tools():
            scope = tool.required_scope or ""
            writes = scope.endswith(":write") and tool.name != "execute_sparql_query"
            level = (tool.required_permission or ("", None))[1]
            writes = writes or (
                level in (FeatureAccessLevel.READ_WRITE, ADMIN)
                and tool.name not in ("execute_sparql_query",)
            )
            if writes:
                assert cls.tool_class(tool.name) != cls.READ, tool.name

    def test_the_read_tools_are_the_rest(self):
        reads = {n for n, c in cls.TOOL_CLASSES.items() if c == cls.READ}
        for name in ("search_data_products", "get_domain", "execute_sparql_query",
                     "execute_analytics_query", "find_authority_for_concept", "global_search"):
            assert name in reads
        assert cls.tool_class("resolve_authority") == cls.WRITE
        assert cls.tool_class("compute_dna_coefficient") == cls.WRITE

    def test_an_unknown_tool_is_gated_like_a_write_tool(self):
        assert cls.tool_class("brand_new_tool") == cls.WRITE
        only_x = _settings(MCP_ALLOWED_WRITE_TOOLS="x")
        assert cls.write_tool_enabled(only_x, "brand_new_tool") is False


class TestSettings:
    def test_both_settings_are_off_by_default(self):
        s = Settings(DATABRICKS_HOST="https://x", DATABRICKS_WAREHOUSE_ID="wh", ENV="TEST")
        assert s.MCP_ALLOWED_WRITE_TOOLS is None
        assert s.MCP_CONFIRM_DESTRUCTIVE is False
        assert cls.allowed_write_tools(s) is None
        assert cls.confirmation_enabled(s) is False
        assert all(cls.write_tool_enabled(s, n) for n in cls.TOOL_CLASSES)

    def test_the_allowlist_parses_a_comma_separated_list(self):
        s = _settings(MCP_ALLOWED_WRITE_TOOLS=" update_domain, create_tag ,,")
        assert cls.allowed_write_tools(s) == {"update_domain", "create_tag"}
        assert cls.allowed_write_tools(_settings(MCP_ALLOWED_WRITE_TOOLS="")) == frozenset()

    def test_a_mocked_setting_counts_as_unset(self):
        assert cls.allowed_write_tools(MagicMock()) is None
        assert cls.confirmation_enabled(MagicMock()) is False
        assert cls.confirmation_ttl_seconds(MagicMock()) == 300

    @pytest.mark.parametrize("raw,expected", [(5, 10), (99999, 3600), ("abc", 300), (120, 120)])
    def test_the_ttl_is_bounded(self, raw, expected):
        s = Settings(DATABRICKS_HOST="https://x", DATABRICKS_WAREHOUSE_ID="wh", ENV="TEST",
                     MCP_CONFIRMATION_TTL_SECONDS=raw)
        assert cls.confirmation_ttl_seconds(s) == expected


# --- The token store --------------------------------------------------------

ALICE, MALLORY = "mcp_forwarded_token|alice@x|t1", "mcp_forwarded_token|mallory@x|t1"
ARGS = {"team_id": "T1"}


class TestConfirmationStore:
    def test_a_token_applies_once_for_the_same_caller_tool_and_arguments(self):
        store = conf.confirmation_store
        issued = store.issue(ALICE, "delete_team", ARGS, 300)
        assert store.redeem(issued.token, ALICE, "delete_team", dict(ARGS)) == issued.fingerprint
        with pytest.raises(conf.ConfirmationError) as e:
            store.redeem(issued.token, ALICE, "delete_team", ARGS)
        assert e.value.code == conf.TOKEN_INVALID_CODE

    def test_the_token_expires(self, clock):
        store = conf.confirmation_store
        issued = store.issue(ALICE, "delete_team", ARGS, 60)
        clock.now += 60
        with pytest.raises(conf.ConfirmationError) as e:
            store.redeem(issued.token, ALICE, "delete_team", ARGS)
        assert e.value.code == conf.TOKEN_EXPIRED_CODE
        # And it is gone: a second try is just unknown
        with pytest.raises(conf.ConfirmationError) as e:
            store.redeem(issued.token, ALICE, "delete_team", ARGS)
        assert e.value.code == conf.TOKEN_INVALID_CODE

    def test_the_token_still_works_just_before_it_expires(self, clock):
        issued = conf.confirmation_store.issue(ALICE, "delete_team", ARGS, 60)
        clock.now += 59.9
        conf.confirmation_store.redeem(issued.token, ALICE, "delete_team", ARGS)

    def test_another_caller_is_refused_and_does_not_void_the_token(self):
        store = conf.confirmation_store
        issued = store.issue(ALICE, "delete_team", ARGS, 300)
        with pytest.raises(conf.ConfirmationError) as e:
            store.redeem(issued.token, MALLORY, "delete_team", ARGS)
        # Answered as unknown: nothing tells Mallory the token exists
        assert e.value.code == conf.TOKEN_INVALID_CODE
        store.redeem(issued.token, ALICE, "delete_team", ARGS)

    def test_changed_arguments_are_refused_and_void_the_token(self):
        store = conf.confirmation_store
        issued = store.issue(ALICE, "delete_team", ARGS, 300)
        with pytest.raises(conf.ConfirmationError) as e:
            store.redeem(issued.token, ALICE, "delete_team", {"team_id": "T2"})
        assert e.value.code == conf.TOKEN_MISMATCH_CODE
        with pytest.raises(conf.ConfirmationError):
            store.redeem(issued.token, ALICE, "delete_team", ARGS)

    def test_another_tool_is_refused(self):
        store = conf.confirmation_store
        issued = store.issue(ALICE, "delete_team", {"id": "1"}, 300)
        with pytest.raises(conf.ConfirmationError) as e:
            store.redeem(issued.token, ALICE, "delete_project", {"id": "1"})
        assert e.value.code == conf.TOKEN_MISMATCH_CODE

    def test_a_value_of_another_type_is_other_arguments(self):
        assert conf.arguments_digest({"a": 1}) != conf.arguments_digest({"a": "1"})
        assert conf.arguments_digest({"a": 1, "b": 2}) == conf.arguments_digest({"b": 2, "a": 1})

    @pytest.mark.parametrize("token", [None, "", "nope", 123, {"a": 1}])
    def test_a_token_that_was_never_issued_is_refused(self, token):
        with pytest.raises(conf.ConfirmationError) as e:
            conf.confirmation_store.redeem(token, ALICE, "delete_team", ARGS)
        assert e.value.code == conf.TOKEN_INVALID_CODE

    def test_tokens_are_random_and_the_store_keeps_only_hashes(self):
        store = conf.confirmation_store
        a, b = (store.issue(ALICE, "delete_team", ARGS, 300) for _ in range(2))
        assert a.token != b.token and len(a.token) >= 32
        assert a.token not in store._entries and b.token not in store._entries

    def test_a_caller_holds_a_bounded_number_of_tokens(self, clock):
        store = conf.confirmation_store
        first = store.issue(ALICE, "delete_team", ARGS, 300)
        for _ in range(conf.MAX_TOKENS_PER_CALLER):
            clock.now += 1
            store.issue(ALICE, "delete_team", ARGS, 300)
        assert len(store) == conf.MAX_TOKENS_PER_CALLER
        with pytest.raises(conf.ConfirmationError):
            store.redeem(first.token, ALICE, "delete_team", ARGS)

    def test_expired_tokens_are_dropped_when_another_is_issued(self, clock):
        store = conf.confirmation_store
        store.issue(ALICE, "delete_team", ARGS, 10)
        clock.now += 11
        store.issue(MALLORY, "delete_team", ARGS, 10)
        assert len(store) == 1

    def test_the_binding_names_the_verified_user_the_path_and_the_mcp_token(self):
        def bind(email, path="mcp_forwarded_token", token_id="t1"):
            return conf.caller_binding(ToolCaller(email=email, auth_path=path),
                                       SimpleNamespace(id=token_id))
        assert bind("Sue@Example.com") == bind("sue@example.com")
        assert bind("sue@example.com") != bind("bob@example.com")
        assert bind("sue@example.com") != bind("sue@example.com", token_id="t2")
        assert bind("sue@example.com") != bind(None, path="mcp_api_key")


# --- The previews -----------------------------------------------------------

def _caller():
    return ToolCaller(
        email="sue@example.com", auth_path="mcp_forwarded_token",
        permissions={f: ADMIN for f in (
            "data-products", "data-contracts", "data-domains", "teams", "projects", "tags",
            "semantic-models")},
        products_admin=True, contracts_admin=True, project_ids=None,
    )


def _ctx(db):
    return ToolContext(db=db, settings=MagicMock(), caller=_caller())


def _preview(db, name, **args):
    tool = create_default_registry().get(name)
    gate = write_gate.confirm(tool, _ctx(db), _settings(MCP_CONFIRM_DESTRUCTIVE=True),
                              SimpleNamespace(id="t1"), args)
    assert gate is not None and gate.result is not None
    return gate


def _rows(db):
    return {m: db.query(m).count() for m in (
        DataProductDb, DataContractDb, DataDomain, TeamDb, ProjectDb, TagDb,
        EntityTagAssociationDb, EntitySemanticLinkDb)}


class TestPreviews:
    def _preview_changes_nothing(self, db, name, **args):
        before = _rows(db)
        gate = _preview(db, name, **args)
        assert _rows(db) == before
        return gate

    def test_data_product(self, db_session):
        pid = str(uuid.uuid4())
        db_session.add(DataProductDb(id=pid, api_version="v1.0.0", kind="DataProduct",
                                     name="Sales", version="1.0.0", status="active"))
        db_session.add(DataProductSubscriptionDb(product_id=pid, subscriber_email="a@x"))
        db_session.add(EntitySemanticLinkDb(entity_id=pid, entity_type="data_product",
                                            iri="urn:c"))
        db_session.commit()
        gate = self._preview_changes_nothing(db_session, "delete_data_product", product_id=pid)
        data = gate.result.data
        assert data["status"] == "confirmation_required" and data["changed"] is False
        p = data["preview"]
        assert (p["entity_type"], p["id"], p["name"]) == ("data_product", pid, "Sales")
        assert p["dependents"]["subscribers"] == 1 and p["dependents"]["semantic_links"] == 1
        assert p["irreversible"] is True

    def test_data_contract(self, db_session):
        cid = str(uuid.uuid4())
        family = str(uuid.uuid4())
        for i, vid in enumerate((cid, str(uuid.uuid4()))):
            db_session.add(DataContractDb(id=vid, name="Orders", version=f"1.{i}.0",
                                          status="active", version_family_id=family))
        db_session.commit()
        gate = self._preview_changes_nothing(db_session, "delete_data_contract", contract_id=cid)
        p = gate.result.data["preview"]
        assert p["name"] == "Orders" and p["dependents"]["other_versions"] == 1

    def test_domain_counts_the_children_that_go_with_it(self, db_session):
        root = DataDomain(id=str(uuid.uuid4()), name="root-d", created_by="x")
        child = DataDomain(id=str(uuid.uuid4()), name="child-d", parent_id=root.id,
                           created_by="x")
        grand = DataDomain(id=str(uuid.uuid4()), name="grand-d", parent_id=child.id,
                           created_by="x")
        db_session.add_all([root, child, grand])
        db_session.add(EntityDomainAssociationDb(domain_id=root.id, entity_type="data_product",
                                                 entity_id="p1"))
        db_session.commit()
        gate = self._preview_changes_nothing(db_session, "delete_domain", domain_id=root.id)
        d = gate.result.data["preview"]["dependents"]
        assert d["child_domains_deleted_with_it"] == 2
        assert d["assigned_entities"] == {"data_product": 1}

    def test_team_and_project(self, db_session):
        team = TeamDb(id=str(uuid.uuid4()), name="t-prev", created_by="x", updated_by="x")
        project = ProjectDb(id=str(uuid.uuid4()), name="p-prev", created_by="x", updated_by="x")
        db_session.add_all([team, project])
        db_session.flush()
        db_session.add(DataProductDb(id=str(uuid.uuid4()), api_version="v1.0.0",
                                     kind="DataProduct", name="Owned", version="1",
                                     status="draft", owner_team_id=team.id,
                                     project_id=project.id))
        db_session.commit()
        t = self._preview_changes_nothing(db_session, "delete_team", team_id=team.id)
        assert t.result.data["preview"]["dependents"]["owned_data_products"] == 1
        p = self._preview_changes_nothing(db_session, "delete_project", project_id=project.id)
        assert p.result.data["preview"]["dependents"]["data_products"] == 1

    def _tag(self, db):
        ns = TagNamespaceDb(id=uuid.uuid4(), name=f"ns{uuid.uuid4().hex[:6]}", created_by="x")
        db.add(ns)
        db.flush()
        parent = TagDb(id=uuid.uuid4(), name="parent", namespace_id=ns.id, created_by="x")
        db.add(parent)
        db.flush()
        child = TagDb(id=uuid.uuid4(), name="child", namespace_id=ns.id, parent_id=parent.id,
                      created_by="x")
        db.add(child)
        db.add(EntityTagAssociationDb(tag_id=parent.id, entity_id="p1",
                                      entity_type="data_domain", assigned_value="v"))
        db.commit()
        return parent

    def test_tag_and_tag_assignment(self, db_session):
        parent = self._tag(db_session)
        gate = self._preview_changes_nothing(db_session, "delete_tag", tag_id=str(parent.id))
        d = gate.result.data["preview"]
        assert d["dependents"] == {"child_tags": 1, "assignments": 1}
        assert d["name"].endswith("/parent") and "note" in d
        gate = self._preview_changes_nothing(
            db_session, "remove_tag_from_entity",
            entity_type="data_domain", entity_id="p1", tag_id=str(parent.id))
        assert gate.result.data["preview"]["assigned_value"] == "v"

    def test_semantic_link(self, db_session):
        pid = str(uuid.uuid4())
        db_session.add(DataProductDb(id=pid, api_version="v1.0.0", kind="DataProduct",
                                     name="L", version="1", status="active"))
        link = EntitySemanticLinkDb(entity_id=pid, entity_type="data_product",
                                    iri="urn:customer", label="Customer")
        db_session.add(link)
        db_session.commit()
        gate = self._preview_changes_nothing(db_session, "remove_semantic_link",
                                             link_id=str(link.id))
        p = gate.result.data["preview"]
        assert p["name"] == "Customer" and p["iri"] == "urn:customer"
        assert p["target"] == {"entity_type": "data_product", "entity_id": pid}

    @pytest.mark.parametrize("name,args", [
        ("delete_data_product", {"product_id": "nope"}),
        ("delete_data_contract", {"contract_id": "nope"}),
        ("delete_domain", {"domain_id": "nope"}),
        ("delete_team", {"team_id": "nope"}),
        ("delete_project", {"project_id": "nope"}),
        ("delete_tag", {"tag_id": "not-a-uuid"}),
        ("remove_tag_from_entity",
         {"entity_type": "team", "entity_id": "nope", "tag_id": str(uuid.uuid4())}),
        ("remove_semantic_link", {"link_id": "not-a-uuid"}),
    ])
    def test_a_missing_target_gets_no_token(self, db_session, name, args):
        gate = _preview(db_session, name, **args)
        assert gate.result.success is False
        assert gate.result.error_code == "entity_not_found"
        assert "confirmation_token" not in gate.result.data
        assert len(conf.confirmation_store) == 0

    def test_every_destructive_tool_has_a_preview(self):
        from src.tools.previews import has_preview
        assert all(has_preview(n) for n in DESTRUCTIVE)

    def test_missing_and_unexpected_arguments_get_no_token(self, db_session):
        gate = _preview(db_session, "delete_team")
        assert gate.result.error_code == "invalid_arguments"
        assert gate.result.data["missing"] == ["team_id"]
        gate = _preview(db_session, "delete_team", team_id="x", extra=1)
        assert gate.result.data["unexpected"] == ["extra"]
        assert len(conf.confirmation_store) == 0


# --- The MCP handler --------------------------------------------------------

def _handler(settings, user=SUE, token_id="t1", headers=FORWARDED, db=None):
    users_manager = MagicMock()
    users_manager.get_current_user.return_value = user
    app = SimpleNamespace(state=SimpleNamespace(workspace_client=object(),
                                                users_manager=users_manager))
    request = SimpleNamespace(headers=headers, app=app, state=SimpleNamespace(),
                              client=SimpleNamespace(host="127.0.0.1"))
    handler = MCPHandler(
        db=db, settings=settings,
        token_info=SimpleNamespace(id=token_id, name="tok", created_by="admin@example.com",
                                   scopes=["*"]),
        request=request, audit_manager=MagicMock(), session_id="s1",
    )
    return handler


@pytest.fixture(autouse=True)
def levels(monkeypatch):
    import src.routes.mcp_routes as mcp_routes
    monkeypatch.setattr(mcp_routes, "get_obo_workspace_client", lambda *a, **k: object())

    async def _levels(email, groups, request, user_username=None):
        return {f: ADMIN for f in (
            "data-products", "data-contracts", "data-domains", "teams", "projects", "tags",
            "semantic-models", "authority-resolution")}

    monkeypatch.setattr(tool_caller, "resolve_effective_permissions", _levels)


def _stub_execute(handler):
    """Replace every tool's execute with a recorder; the preview doesn't use it."""
    calls = []
    for tool in handler._tool_registry.list_tools():
        def _fake(ctx, _name=tool.name, **kwargs):
            async def _run_it():
                calls.append((_name, kwargs))
                return ToolResult(success=True, data={"ran": _name})
            return _run_it()
        tool.execute = _fake
    return calls


def _stub_previews(monkeypatch):
    """The gate's preview of a target that doesn't exist: replaced by a fixed one."""
    import src.tools.write_gate as wg
    monkeypatch.setattr(wg, "build_preview", lambda ctx, name, args: ToolResult(
        success=True, data={"entity_type": "x", "id": "1", "name": "n", "dependents": {}}))


def _call(handler, tool, /, **args):
    return _run(handler._handle_tools_call({"name": tool, "arguments": args}))


def _payload(res):
    return json.loads(res["content"][0]["text"]) if not res["isError"] else res["structuredContent"]


def _audits(handler, action):
    return [c.kwargs for c in handler._audit_manager.log_action.call_args_list
            if c.kwargs["action"] == action]


def _names(handler):
    return {t["name"] for t in _run(handler._handle_tools_list({}))["tools"]}


class TestDefaultsKeepTodaysBehaviour:
    def test_every_tool_is_listed_and_no_schema_changes(self):
        handler = _handler(_settings())
        defs = {d["name"]: d for d in handler._tool_registry.get_mcp_definitions()}
        listed = {t["name"]: t for t in _run(handler._handle_tools_list({}))["tools"]}
        assert listed == defs
        assert "confirmation_token" not in json.dumps(listed["delete_team"])

    def test_a_destructive_tool_runs_on_the_first_call(self):
        handler = _handler(_settings())
        calls = _stub_execute(handler)
        res = _call(handler, "delete_team", team_id="T1")
        assert res["isError"] is False and calls == [("delete_team", {"team_id": "T1"})]
        assert _audits(handler, "TOOL_PREVIEW") == []
        assert len(_audits(handler, "TOOL_CALL")) == 1

    def test_read_tools_are_untouched_even_with_both_settings_on(self):
        handler = _handler(_settings(MCP_ALLOWED_WRITE_TOOLS="", MCP_CONFIRM_DESTRUCTIVE=True))
        calls = _stub_execute(handler)
        listed = {t["name"]: t for t in _run(handler._handle_tools_list({}))["tools"]}
        defs = {d["name"]: d for d in handler._tool_registry.get_mcp_definitions()}
        reads = {n for n, c in cls.TOOL_CLASSES.items() if c == cls.READ}
        assert reads <= set(listed)
        assert all(listed[n] == defs[n] for n in reads)
        res = _call(handler, "get_domain", domain_id="D1")
        assert res["isError"] is False and calls == [("get_domain", {"domain_id": "D1"})]
        assert _audits(handler, "TOOL_CALL")[0]["details"].get("confirmation") is None

    def test_a_token_argument_is_not_swallowed_when_confirmation_is_off(self):
        handler = _handler(_settings())
        calls = _stub_execute(handler)
        _call(handler, "delete_team", team_id="T1", confirmation_token="x")
        assert calls == [("delete_team", {"team_id": "T1", "confirmation_token": "x"})]


class TestOptInWriteTools:
    def test_only_the_named_write_tools_are_listed(self):
        handler = _handler(_settings(MCP_ALLOWED_WRITE_TOOLS="update_domain,delete_team"))
        names = _names(handler)
        mutating = {n for n in cls.TOOL_CLASSES if cls.is_mutating(n)}
        assert names & mutating == {"update_domain", "delete_team"}
        assert {n for n in cls.TOOL_CLASSES if not cls.is_mutating(n)} <= names

    def test_an_empty_list_hides_every_write_tool(self):
        names = _names(_handler(_settings(MCP_ALLOWED_WRITE_TOOLS="")))
        assert not {n for n in names if cls.is_mutating(n)}

    def test_an_unnamed_write_tool_is_refused_by_name_and_audited(self):
        handler = _handler(_settings(MCP_ALLOWED_WRITE_TOOLS="update_domain"))
        calls = _stub_execute(handler)
        res = _call(handler, "delete_domain", domain_id="D1")
        assert res["isError"] is True and calls == []
        assert res["structuredContent"]["error_code"] == "write_tool_not_enabled"
        entry = _audits(handler, "TOOL_NOT_ENABLED")[0]
        assert entry["success"] is False and entry["details"]["tool_name"] == "delete_domain"

    def test_a_named_write_tool_runs(self):
        handler = _handler(_settings(MCP_ALLOWED_WRITE_TOOLS="update_domain"))
        calls = _stub_execute(handler)
        assert _call(handler, "update_domain", domain_id="D1", name="n")["isError"] is False
        assert [c[0] for c in calls] == ["update_domain"]


class TestPreviewThenApply:
    @pytest.fixture
    def on(self, monkeypatch):
        _stub_previews(monkeypatch)
        return _settings(MCP_CONFIRM_DESTRUCTIVE=True)

    def _preview(self, handler, **args):
        res = _call(handler, "delete_team", **(args or {"team_id": "T1"}))
        assert res["isError"] is False, res
        return _payload(res)

    def test_the_first_call_returns_a_preview_and_a_token_and_runs_nothing(self, on):
        handler = _handler(on)
        calls = _stub_execute(handler)
        data = self._preview(handler)
        assert data["status"] == "confirmation_required" and data["changed"] is False
        assert data["confirmation_token"] and data["expires_in_seconds"] == 300
        assert data["preview"]["name"] == "n"
        assert calls == []

    def test_the_apply_call_with_the_token_runs_the_tool_without_the_token(self, on):
        handler = _handler(on)
        calls = _stub_execute(handler)
        token = self._preview(handler)["confirmation_token"]
        res = _call(handler, "delete_team", team_id="T1", confirmation_token=token)
        assert res["isError"] is False
        assert calls == [("delete_team", {"team_id": "T1"})]

    def test_the_token_is_single_use(self, on):
        handler = _handler(on)
        calls = _stub_execute(handler)
        token = self._preview(handler)["confirmation_token"]
        _call(handler, "delete_team", team_id="T1", confirmation_token=token)
        res = _call(handler, "delete_team", team_id="T1", confirmation_token=token)
        assert res["isError"] is True
        assert res["structuredContent"]["error_code"] == "confirmation_token_invalid"
        assert len(calls) == 1

    def test_the_token_expires(self, on, clock):
        handler = _handler(_settings(MCP_CONFIRM_DESTRUCTIVE=True,
                                     MCP_CONFIRMATION_TTL_SECONDS=30))
        calls = _stub_execute(handler)
        data = self._preview(handler)
        assert data["expires_in_seconds"] == 30
        clock.now += 31
        res = _call(handler, "delete_team", team_id="T1",
                    confirmation_token=data["confirmation_token"])
        assert res["structuredContent"]["error_code"] == "confirmation_token_expired"
        assert calls == []

    def test_another_caller_cannot_apply_the_token(self, on):
        sue, bob = _handler(on, user=SUE), _handler(on, user=BOB)
        calls = _stub_execute(bob)
        token = self._preview(sue)["confirmation_token"]
        res = _call(bob, "delete_team", team_id="T1", confirmation_token=token)
        assert res["structuredContent"]["error_code"] == "confirmation_token_invalid"
        assert calls == []
        # Sue's token is still hers
        sue_calls = _stub_execute(sue)
        assert _call(sue, "delete_team", team_id="T1", confirmation_token=token)["isError"] is False
        assert len(sue_calls) == 1

    def test_the_same_user_on_another_mcp_token_cannot_apply_it(self, on):
        first, second = _handler(on, token_id="t1"), _handler(on, token_id="t2")
        calls = _stub_execute(second)
        token = self._preview(first)["confirmation_token"]
        res = _call(second, "delete_team", team_id="T1", confirmation_token=token)
        assert res["structuredContent"]["error_code"] == "confirmation_token_invalid"
        assert calls == []

    def test_changed_arguments_are_refused(self, on):
        handler = _handler(on)
        calls = _stub_execute(handler)
        token = self._preview(handler, team_id="T1")["confirmation_token"]
        res = _call(handler, "delete_team", team_id="T2", confirmation_token=token)
        assert res["structuredContent"]["error_code"] == "confirmation_token_mismatch"
        assert calls == []
        # The token is void: the original arguments don't work any more either
        res = _call(handler, "delete_team", team_id="T1", confirmation_token=token)
        assert res["structuredContent"]["error_code"] == "confirmation_token_invalid"

    def test_a_token_of_another_tool_is_refused(self, on):
        handler = _handler(on)
        calls = _stub_execute(handler)
        token = self._preview(handler, team_id="T1")["confirmation_token"]
        res = _call(handler, "delete_project", project_id="T1", confirmation_token=token)
        assert res["structuredContent"]["error_code"] == "confirmation_token_mismatch"
        assert calls == []

    def test_an_api_key_caller_is_bound_to_its_mcp_token(self, on):
        key_only = _handler(on, headers={})
        # An API key has no user and no write level: refused before any preview
        res = _call(key_only, "delete_team", team_id="T1")
        assert res["isError"] is True
        assert res["structuredContent"]["error_code"] == "tool_not_permitted"
        assert len(conf.confirmation_store) == 0

    def test_a_caller_without_the_level_gets_no_preview(self, on, monkeypatch):
        async def _ro(email, groups, request, user_username=None):
            return {"teams": FeatureAccessLevel.READ_WRITE}

        monkeypatch.setattr(tool_caller, "resolve_effective_permissions", _ro)
        handler = _handler(on)
        res = _call(handler, "delete_team", team_id="T1")  # Admin needed
        assert res["structuredContent"]["error_code"] == "tool_not_permitted"
        assert len(conf.confirmation_store) == 0

    def test_a_scope_violation_gets_no_preview(self, on):
        handler = _handler(on)
        handler._token_info.scopes = ["teams:read"]
        with pytest.raises(Exception):
            _call(handler, "delete_team", team_id="T1")
        assert len(conf.confirmation_store) == 0

    def test_an_unnamed_tool_gets_no_preview_when_the_allowlist_is_set(self, on):
        handler = _handler(_settings(MCP_CONFIRM_DESTRUCTIVE=True,
                                     MCP_ALLOWED_WRITE_TOOLS="update_team"))
        res = _call(handler, "delete_team", team_id="T1")
        assert res["structuredContent"]["error_code"] == "write_tool_not_enabled"
        assert len(conf.confirmation_store) == 0

    def test_the_listing_documents_the_token_for_destructive_tools_only(self, on):
        listed = {t["name"]: t for t in _run(_handler(on)._handle_tools_list({}))["tools"]}
        for name in DESTRUCTIVE:
            assert "confirmation_token" in listed[name]["inputSchema"]["properties"]
            assert "confirmation_token" not in listed[name]["inputSchema"]["required"]
            assert "preview" in listed[name]["description"]
        assert "confirmation_token" not in json.dumps(listed["update_domain"])
        assert "confirmation_token" not in json.dumps(listed["get_domain"])
        # The registry's own definition is not changed
        tool = _handler(on)._tool_registry.get("delete_team")
        assert "confirmation_token" not in tool.to_mcp_format()["inputSchema"]["properties"]


class TestAudit:
    @pytest.fixture
    def on(self, monkeypatch):
        _stub_previews(monkeypatch)
        return _settings(MCP_CONFIRM_DESTRUCTIVE=True)

    def test_preview_and_apply_are_both_audited_and_linked(self, on):
        handler = _handler(on)
        _stub_execute(handler)
        data = _payload(_call(handler, "delete_team", team_id="T1"))
        token = data["confirmation_token"]
        _call(handler, "delete_team", team_id="T1", confirmation_token=token)

        (preview,) = _audits(handler, "TOOL_PREVIEW")
        (apply_,) = _audits(handler, "TOOL_CALL")
        assert preview["success"] is True and apply_["success"] is True
        assert preview["username"] == apply_["username"] == "sue@example.com"
        for entry, kind in ((preview, "preview"), (apply_, "applied")):
            d = entry["details"]
            assert d["tool_name"] == "delete_team" and d["confirmation"] == kind
            assert d["auth_path"] == "mcp_forwarded_token"
            assert d["token_name"] == "tok" and d["session_id"] == "s1"
        assert preview["details"]["arguments_sha256"] == apply_["details"]["arguments_sha256"]
        assert preview["details"]["confirmation_id"] == apply_["details"]["confirmation_id"]
        assert preview["details"]["target"]["id"] == "1"
        # The token itself is never written to the audit log
        assert token not in json.dumps([preview, apply_], default=str)

    def test_a_refused_apply_is_audited_with_its_code(self, on):
        handler = _handler(on)
        _stub_execute(handler)
        _call(handler, "delete_team", team_id="T1", confirmation_token="forged")
        (entry,) = _audits(handler, "TOOL_CALL")
        assert entry["success"] is False
        assert entry["details"]["error_code"] == "confirmation_token_invalid"
        assert entry["details"]["confirmation"] == "refused"

    def test_a_preview_of_a_missing_target_is_audited_as_failed(self, db_session):
        handler = _handler(_settings(MCP_CONFIRM_DESTRUCTIVE=True), db=db_session)
        res = _call(handler, "delete_team", team_id="nope")
        assert res["structuredContent"]["error_code"] == "entity_not_found"
        (entry,) = _audits(handler, "TOOL_PREVIEW")
        assert entry["success"] is False
        assert entry["details"]["error_code"] == "entity_not_found"

    def test_errors_never_carry_exception_text(self, on, monkeypatch):
        handler = _handler(on)
        _stub_execute(handler)

        def _boom(ctx, name, args):
            raise RuntimeError("secret-host.internal:5432 password=hunter2")

        monkeypatch.setattr(write_gate, "build_preview", _boom)
        res = _call(handler, "delete_team", team_id="T1")
        assert res["structuredContent"]["error_code"] == "tool_failed"
        assert "hunter2" not in json.dumps(res) and "secret-host" not in json.dumps(res)
        assert "hunter2" not in json.dumps(
            [c.kwargs for c in handler._audit_manager.log_action.call_args_list], default=str)


class TestRealToolsEndToEnd:
    """The preview with the real rows, then the apply with the real tool."""

    def test_delete_team_previews_then_deletes_after_the_token(self, db_session, monkeypatch):
        team = TeamDb(id=str(uuid.uuid4()), name="e2e-team", created_by="x", updated_by="x")
        db_session.add(team)
        db_session.commit()
        handler = _handler(_settings(MCP_CONFIRM_DESTRUCTIVE=True), db=db_session)

        first = _call(handler, "delete_team", team_id=team.id)
        assert first["isError"] is False
        data = _payload(first)
        assert data["preview"]["name"] == "e2e-team"
        assert db_session.get(TeamDb, team.id) is not None

        second = _call(handler, "delete_team", team_id=team.id,
                       confirmation_token=data["confirmation_token"])
        assert second["isError"] is False, second
        assert db_session.get(TeamDb, team.id) is None
        # The reuse of the token finds nothing to delete and nothing to confirm with
        again = _call(handler, "delete_team", team_id=team.id,
                      confirmation_token=data["confirmation_token"])
        assert again["structuredContent"]["error_code"] == "confirmation_token_invalid"
