"""A workflow's scope is applied when its trigger fires (#1118).

A workflow scoped to a domain, project or catalog runs only for entities inside it; an entity in no
such scope (e.g. a product without a domain) gets only the unscoped workflows. The registry resolves
the entity's scopes and passes them to ``get_for_trigger``.
"""
import json
import uuid
from datetime import datetime

import pytest

from src.common.workflow_scope import resolve_entity_scopes, workflow_in_scope
from src.common.workflow_triggers import TriggerEvent, TriggerRegistry
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.data_contracts import DataContractDb
from src.db_models.data_products import DataProductDb
from src.db_models.domain_associations import EntityDomainAssociationDb
from src.db_models.process_workflows import ProcessWorkflowDb, WorkflowStepDb
from src.db_models.projects import ProjectDb
from src.models.process_workflows import EntityType, TriggerType
from src.repositories.process_workflows_repository import process_workflow_repo


def _workflow(db, name, scope, trigger_type="on_create", entity_types=("data_product",)):
    now = datetime.utcnow()
    wf_id = str(uuid.uuid4())
    db.add(ProcessWorkflowDb(
        id=wf_id, name=name, description="", is_active=True, is_default=False, workflow_type="process",
        trigger_config=json.dumps({"type": trigger_type, "entity_types": list(entity_types)}),
        scope_config=json.dumps(scope) if scope is not None else None, created_at=now, updated_at=now,
    ))
    db.flush()
    db.add(WorkflowStepDb(id=str(uuid.uuid4()), workflow_id=wf_id, step_id="ok", name="Pass", step_type="pass",
                          config="{}", order=0, created_at=now, updated_at=now))
    db.commit()
    return name


def _product(db, *, domains=(), project_id=None):
    pid = str(uuid.uuid4())
    db.add(DataProductDb(id=pid, name="P", status="draft", project_id=project_id))
    for i, did in enumerate(domains):
        db.add(EntityDomainAssociationDb(domain_id=did, entity_type="data_product", entity_id=pid,
                                         is_primary=i == 0))
    db.commit()
    return pid


def _names(db, entity_type=EntityType.DATA_PRODUCT, **kw):
    return sorted(wf.name for wf in process_workflow_repo.get_for_trigger(
        db, trigger_type=TriggerType.ON_CREATE, entity_type=entity_type, **kw))


@pytest.fixture
def project(db_session):
    row = ProjectDb(id=str(uuid.uuid4()), name=f"proj-{uuid.uuid4().hex[:6]}", created_by="u", updated_by="u")
    db_session.add(row)
    db_session.commit()
    return row.id


class TestResolve:
    def test_a_product_is_in_all_its_domains_and_its_project(self, db_session, project):
        pid = _product(db_session, domains=("d1", "d2"), project_id=project)
        assert resolve_entity_scopes(db_session, EntityType.DATA_PRODUCT, pid) == {
            "domain": {"d1", "d2"}, "project": {project}}

    def test_a_contract_and_the_scope_entities_themselves(self, db_session):
        cid = str(uuid.uuid4())
        db_session.add(DataContractDb(id=cid, name="C", version="1", status="draft", created_by="u"))
        db_session.add(EntityDomainAssociationDb(domain_id="d9", entity_type="data_contract", entity_id=cid,
                                                 is_primary=True))
        db_session.commit()
        assert resolve_entity_scopes(db_session, EntityType.DATA_CONTRACT, cid) == {"domain": {"d9"}}
        assert resolve_entity_scopes(db_session, EntityType.DOMAIN, "d9") == {"domain": {"d9"}}
        assert resolve_entity_scopes(db_session, EntityType.PROJECT, "p1") == {"project": {"p1"}}

    def test_uc_objects_are_in_their_catalog(self, db_session):
        assert resolve_entity_scopes(db_session, EntityType.CATALOG, "sales") == {"catalog": {"sales"}}
        assert resolve_entity_scopes(db_session, EntityType.SCHEMA, "sales.raw") == {"catalog": {"sales"}}
        assert resolve_entity_scopes(db_session, EntityType.TABLE, "sales.raw.orders") == {"catalog": {"sales"}}

    def test_a_metric_view_fired_by_asset_id_is_in_its_assets_catalog_and_domains(self, db_session):
        at = AssetTypeDb(name=f"MV {uuid.uuid4().hex[:6]}", category="data")
        db_session.add(at)
        db_session.flush()
        asset = AssetDb(name="mv", asset_type_id=at.id, platform="databricks", location="fin.gold.kpis")
        db_session.add(asset)
        db_session.flush()
        db_session.add(EntityDomainAssociationDb(domain_id="dfin", entity_type="asset", entity_id=str(asset.id),
                                                 is_primary=True))
        db_session.commit()
        assert resolve_entity_scopes(db_session, EntityType.METRIC_VIEW, str(asset.id)) == {
            "catalog": {"fin"}, "domain": {"dfin"}}

    def test_a_create_payload_counts_before_the_entity_is_stored(self, db_session):
        data = {"domain_ids": ["d1"], "primary_domain_id": "d2", "project_id": "p", "catalog_name": "c"}
        assert resolve_entity_scopes(db_session, EntityType.DATA_PRODUCT, "not-stored", data) == {
            "domain": {"d1", "d2"}, "project": {"p"}, "catalog": {"c"}}

    def test_unknown_scopes_are_none(self, db_session):
        """Kinds without a scope, and an entity that isn't stored with no payload hint: unknown, not 'none'."""
        assert resolve_entity_scopes(db_session, EntityType.ACCESS_GRANT, "x", {"domain_id": "d1"}) is None
        assert resolve_entity_scopes(db_session, EntityType.ONTOLOGY_CONCEPT, "urn:c") is None
        assert resolve_entity_scopes(db_session, EntityType.DATA_PRODUCT, "") is None
        assert resolve_entity_scopes(db_session, EntityType.DATA_PRODUCT, "deleted-product") is None
        assert resolve_entity_scopes(db_session, EntityType.DATA_PRODUCT, _product(db_session)) == {}

    def test_payload_ids_as_a_string_or_objects(self, db_session):
        assert resolve_entity_scopes(db_session, EntityType.DATA_PRODUCT, "new", {"domain_ids": "d1"}) == {"domain": {"d1"}}
        assert resolve_entity_scopes(db_session, EntityType.DATA_PRODUCT, "new",
                                     {"domain_ids": [{"id": "d2", "name": "Sales"}]}) == {"domain": {"d2"}}

    def test_a_table_by_uc_name_finds_its_asset_whatever_the_case(self, db_session):
        at = AssetTypeDb(name=f"T {uuid.uuid4().hex[:6]}", category="data")
        db_session.add(at)
        db_session.flush()
        asset = AssetDb(name="t", asset_type_id=at.id, platform="databricks", location="Fin.Gold.Orders")
        db_session.add(asset)
        db_session.flush()
        db_session.add(EntityDomainAssociationDb(domain_id="dfin", entity_type="asset", entity_id=str(asset.id),
                                                 is_primary=True))
        db_session.commit()
        assert resolve_entity_scopes(db_session, EntityType.TABLE, "`fin`.`gold`.`orders`")["domain"] == {"dfin"}


def test_workflow_in_scope():
    assert workflow_in_scope(None, {}) and workflow_in_scope({"type": "all"}, {})
    assert workflow_in_scope({"type": "domain", "ids": ["d1"]}, {"domain": {"d1", "d2"}})
    assert not workflow_in_scope({"type": "domain", "ids": ["d1"]}, {"domain": {"d3"}, "project": {"d1"}})
    assert not workflow_in_scope({"type": "domain", "ids": ["d1"]}, {})
    assert not workflow_in_scope({"type": "domain", "ids": []}, {"domain": {"d1"}})
    assert workflow_in_scope({"type": "catalog", "ids": ["Sales"]}, {"catalog": {"sales"}})
    assert workflow_in_scope(["not", "a", "dict"], {})  # unreadable: not restricted


class TestGetForTrigger:
    def test_scoped_workflows_match_only_entities_in_scope(self, db_session, project):
        _workflow(db_session, "everywhere", {"type": "all"})
        _workflow(db_session, "no scope stored", None)
        _workflow(db_session, "domain d1", {"type": "domain", "ids": ["d1"]})
        _workflow(db_session, "project", {"type": "project", "ids": [project]})
        in_d1 = _product(db_session, domains=("d1",))
        in_d2_and_project = _product(db_session, domains=("d2",), project_id=project)
        nowhere = _product(db_session)

        def fired(pid):
            return _names(db_session, scopes=resolve_entity_scopes(db_session, EntityType.DATA_PRODUCT, pid))
        assert fired(in_d1) == ["domain d1", "everywhere", "no scope stored"]
        assert fired(in_d2_and_project) == ["everywhere", "no scope stored", "project"]
        assert fired(nowhere) == ["everywhere", "no scope stored"]

    def test_an_explicit_scope_still_works_and_no_scope_is_not_filtered(self, db_session):
        _workflow(db_session, "domain d1", {"type": "domain", "ids": ["d1"]})
        _workflow(db_session, "everywhere", {"type": "all"})
        assert _names(db_session, scope_type="domain", scope_id="d1") == ["domain d1", "everywhere"]
        assert _names(db_session, scope_type="domain", scope_id="d2") == ["everywhere"]
        # A "is there such a workflow" check with no entity: the scope isn't checked (as before).
        assert _names(db_session) == ["domain d1", "everywhere"]


class TestFire:
    def test_the_issue_repro_a_domain_scoped_workflow_skips_a_product_without_that_domain(self, db_session):
        """#1118 repro: on_create scoped to a domain the product isn't in ran (and succeeded) anyway."""
        _workflow(db_session, "only d-x", {"type": "domain", "ids": ["d-x"]})
        outside, inside = _product(db_session), _product(db_session, domains=("d-x",))
        registry = TriggerRegistry(db_session)

        assert registry.on_create(entity_type=EntityType.DATA_PRODUCT, entity_id=outside, entity_name="P") == []
        [execution] = registry.on_create(entity_type=EntityType.DATA_PRODUCT, entity_id=inside, entity_name="P")
        wf = db_session.query(ProcessWorkflowDb).filter(ProcessWorkflowDb.name == "only d-x").one()
        assert execution.workflow_id == wf.id

    def test_kinds_without_a_scope_and_deletes_after_the_fact_still_run_scoped_workflows(self, db_session):
        """Isaac review: an unknown scope isn't 'no scope' — a concept workflow or an on_delete fired after the
        row is gone keeps running its scoped workflows, as before, and agrees with the existence checks."""
        _workflow(db_session, "concept d1", {"type": "domain", "ids": ["d1"]}, trigger_type="on_create",
                  entity_types=("ontology_concept",))
        _workflow(db_session, "delete d1", {"type": "domain", "ids": ["d1"]}, trigger_type="on_delete")
        registry = TriggerRegistry(db_session)
        assert len(registry.on_create(entity_type=EntityType.ONTOLOGY_CONCEPT, entity_id="urn:c", entity_name="C")) == 1
        assert len(registry.on_delete(entity_type=EntityType.DATA_PRODUCT, entity_id="gone", entity_name="P")) == 1

    def test_no_scope_lookup_when_no_candidate_is_scoped(self, db_session, monkeypatch):
        from src.common import workflow_scope
        _workflow(db_session, "everywhere", {"type": "all"})
        calls = []
        monkeypatch.setattr(workflow_scope, "resolve_entity_scopes", lambda *a, **k: calls.append(a) or {})
        assert len(TriggerRegistry(db_session).on_create(entity_type=EntityType.DATA_PRODUCT, entity_id="p",
                                                          entity_name="P")) == 1
        assert calls == []

    def test_the_fail_closed_fallback_leaves_out_gates_the_entity_is_outside(self, db_session):
        from src.common.workflow_triggers import _fail_closed_gate_names

        def gate(name, scope):
            now = datetime.utcnow()
            db_session.add(ProcessWorkflowDb(
                id=str(uuid.uuid4()), name=name, description="", is_active=True, is_default=False,
                workflow_type="process", scope_config=json.dumps(scope), created_at=now, updated_at=now,
                trigger_config=json.dumps({"type": "before_update", "entity_types": ["data_product"],
                                           "on_error": "fail_closed"})))
        gate("in d1", {"type": "domain", "ids": ["d1"]})
        gate("in d2", {"type": "domain", "ids": ["d2"]})
        gate("all", {"type": "all"})
        db_session.commit()
        pid = _product(db_session, domains=("d1",))
        event = TriggerEvent(trigger_type=TriggerType.BEFORE_UPDATE, entity_type=EntityType.DATA_PRODUCT,
                             entity_id=pid)
        assert sorted(_fail_closed_gate_names(db_session, event)) == ["all", "in d1"]

    def test_a_before_create_gate_sees_the_scope_of_the_payload(self, db_session):
        _workflow(db_session, "gate d-y", {"type": "domain", "ids": ["d-y"]}, trigger_type="before_create")
        registry = TriggerRegistry(db_session)
        _, outside = registry.before_create(entity_type=EntityType.DATA_PRODUCT, entity_id="new-1",
                                            entity_data={"domain_ids": ["d-z"]})
        _, inside = registry.before_create(entity_type=EntityType.DATA_PRODUCT, entity_id="new-2",
                                           entity_data={"domain_ids": ["d-y"]})
        assert outside == [] and len(inside) == 1

    def test_scopes_that_cant_be_resolved_leave_the_workflows_unfiltered(self, db_session, monkeypatch):
        """Fail closed for gates: a scoped gate still runs when the entity's scope can't be told."""
        from src.common import workflow_scope

        _workflow(db_session, "domain d1", {"type": "domain", "ids": ["d1"]})
        monkeypatch.setattr(workflow_scope, "resolve_entity_scopes",
                            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db down")))
        registry = TriggerRegistry(db_session)
        assert registry._event_scopes(TriggerEvent(trigger_type=TriggerType.ON_CREATE,
                                                   entity_type=EntityType.DATA_PRODUCT, entity_id="p")) is None
        assert len(registry.on_create(entity_type=EntityType.DATA_PRODUCT, entity_id="p", entity_name="P")) == 1


# ------------------------------------------------------------ a domain scope covers its whole subtree (#1118 decision)

def _domain(db, name, parent=None):
    from src.db_models.data_domains import DataDomain
    row = DataDomain(id=str(uuid.uuid4()), name=f"{name}-{uuid.uuid4().hex[:6]}", parent_id=parent, created_by="u")
    db.add(row)
    db.commit()
    return row.id


class TestDomainSubtree:
    """Lars's decision on #1118: a workflow scoped to a domain also applies to the entities of its child
    domains, at any depth; not the other way round, and not to a sibling's."""

    def test_a_parent_domain_scope_covers_products_in_its_descendants(self, db_session):
        root = _domain(db_session, "root")
        mid = _domain(db_session, "mid", root)
        leaf = _domain(db_session, "leaf", mid)
        other = _domain(db_session, "other")
        _workflow(db_session, "root scoped", {"type": "domain", "ids": [root]})
        _workflow(db_session, "mid scoped", {"type": "domain", "ids": [mid]})

        def fired(pid):
            return _names(db_session, scopes=resolve_entity_scopes(db_session, EntityType.DATA_PRODUCT, pid))
        assert fired(_product(db_session, domains=(leaf,))) == ["mid scoped", "root scoped"]
        assert fired(_product(db_session, domains=(mid,))) == ["mid scoped", "root scoped"]
        assert fired(_product(db_session, domains=(root,))) == ["root scoped"], "a parent isn't in its child's scope"
        assert fired(_product(db_session, domains=(other,))) == []

    def test_a_child_domain_itself_and_an_explicit_child_scope_are_in_the_parents(self, db_session):
        root = _domain(db_session, "root")
        child = _domain(db_session, "child", root)
        _workflow(db_session, "root scoped", {"type": "domain", "ids": [root]}, entity_types=("domain",))
        assert _names(db_session, entity_type=EntityType.DOMAIN,
                      scopes=resolve_entity_scopes(db_session, EntityType.DOMAIN, child)) == ["root scoped"]
        _workflow(db_session, "root for products", {"type": "domain", "ids": [root]})
        assert _names(db_session, scope_type="domain", scope_id=child) == ["root for products"]

    def test_the_fired_trigger_runs_the_parent_scoped_workflow(self, db_session):
        root = _domain(db_session, "root")
        leaf = _domain(db_session, "leaf", _domain(db_session, "mid", root))
        _workflow(db_session, "root scoped", {"type": "domain", "ids": [root]})
        [execution] = TriggerRegistry(db_session).on_create(
            entity_type=EntityType.DATA_PRODUCT, entity_id=_product(db_session, domains=(leaf,)), entity_name="P")
        wf = db_session.query(ProcessWorkflowDb).filter(ProcessWorkflowDb.name == "root scoped").one()
        assert execution.workflow_id == wf.id

    def test_a_parent_cycle_ends(self, db_session):
        from src.common.workflow_scope import with_ancestor_domains
        from src.db_models.data_domains import DataDomain
        a = _domain(db_session, "a")
        b = _domain(db_session, "b", a)
        db_session.get(DataDomain, a).parent_id = b  # bad data: a <-> b
        db_session.commit()
        assert with_ancestor_domains(db_session, {"domain": {b}})["domain"] == {a, b}

    def test_given_scopes_and_a_new_child_domains_payload_count_with_their_ancestors(self, db_session):
        """Isaac review: scopes passed in on the event are expanded too; a domain that isn't stored yet
        (before_create) is in its payload parent's subtree."""
        root = _domain(db_session, "root")
        child = _domain(db_session, "child", root)
        _workflow(db_session, "root scoped", {"type": "domain", "ids": [root]})
        assert _names(db_session, scopes={"domain": {child}}) == ["root scoped"]
        _workflow(db_session, "root domains", {"type": "domain", "ids": [root]}, entity_types=("domain",))
        new = resolve_entity_scopes(db_session, EntityType.DOMAIN, str(uuid.uuid4()), {"parent_id": child})
        assert _names(db_session, entity_type=EntityType.DOMAIN, scopes=new) == ["root domains"]

    def test_a_failed_parent_lookup_keeps_the_direct_domains_and_the_transaction(self, db_session, monkeypatch):
        from src.common import workflow_scope
        from src.db_models.data_domains import DataDomain
        root = _domain(db_session, "root")
        real = db_session.query

        def query(*args, **kw):
            if args and getattr(args[0], "class_", None) is DataDomain:
                raise RuntimeError("lookup failed")
            return real(*args, **kw)
        monkeypatch.setattr(db_session, "query", query)
        assert workflow_scope.with_ancestor_domains(db_session, {"domain": {"x"}}) == {"domain": {"x"}}
        monkeypatch.setattr(db_session, "query", real)
        assert db_session.get(DataDomain, root) is not None  # the session still works
