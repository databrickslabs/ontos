"""Bundled ontologies (``data/taxonomies/*.ttl``) can be switched off (#882).

They are listed in the RDF Sources System section with an ``enabled`` flag; a
switched-off one is left out of the graph, so out of the concept list, the
concept search, the collections, the global search and term mapping. The Ontos
ontology is required (asset types come from it) and stays on.
"""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from src.app import app
from src.common.app_state import set_app_state_manager
from src.controller.semantic_models_manager import DISABLED_BUNDLED_TAXONOMIES_KEY, SemanticModelsManager
from src.repositories.app_settings_repository import app_settings_repo
from src.controller.term_mapping.concept_source import available_shipped_contexts

_ODCS_TTL = """@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix ex: <http://example.org/odcs#> .

ex: a owl:Ontology ; rdfs:label "Test Contract Ontology" .
ex:ContractThing a owl:Class ; rdfs:label "Contract Thing" ; rdfs:comment "from the shipped file" .
"""

_ONTOS_TTL = """@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix ex: <http://example.org/ontos#> .

ex:AppThing a owl:Class ; rdfs:label "App Thing" ; rdfs:comment "from the app ontology" .
"""


class _Noop:
    def sync_asset_types(self, *a, **k):
        return {"created": 0, "updated": 0}

    def log_action(self, *a, **k):
        return None

    def log_event(self, *a, **k):
        return None


class _RecordingSearch:
    def __init__(self):
        self.removed: list = []
        self.upserted: list = []

    def remove_item(self, item_id):
        self.removed.append(item_id)

    def upsert_items(self, items):
        self.upserted.extend(i.id for i in items)


def _make_manager(db_session: Session, data_dir: Path) -> SemanticModelsManager:
    m = SemanticModelsManager(db=db_session, data_dir=data_dir)
    app.state.semantic_models_manager = m
    set_app_state_manager("semantic_models_manager", m)
    return m


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    d = tmp_path / "sm_data"
    (d / "cache").mkdir(parents=True, exist_ok=True)
    (d / "taxonomies").mkdir(parents=True, exist_ok=True)
    (d / "taxonomies" / "odcs-ontology.ttl").write_text(_ODCS_TTL)
    (d / "taxonomies" / "ontos-ontology.ttl").write_text(_ONTOS_TTL)
    return d


@pytest.fixture
def smm(db_session: Session, data_dir: Path):
    m = _make_manager(db_session, data_dir)
    app.state.ontology_schema_manager = _Noop()
    app.state.audit_manager = _Noop()
    search = _RecordingSearch()
    previous_search = getattr(app.state, "search_manager", None)
    app.state.search_manager = search
    yield m, search
    # Don't leave a bundled ontology switched off for later tests.
    app_settings_repo.delete(db_session, DISABLED_BUNDLED_TAXONOMIES_KEY)
    for attr in ("semantic_models_manager", "ontology_schema_manager", "audit_manager"):
        if hasattr(app.state, attr):
            delattr(app.state, attr)
    if previous_search is None:
        if hasattr(app.state, "search_manager"):
            delattr(app.state, "search_manager")
    else:
        app.state.search_manager = previous_search


def _models(client: TestClient) -> dict:
    r = client.get("/api/semantic-models")
    assert r.status_code == 200, r.text
    return {m["id"]: m for m in r.json()["semantic_models"]}


def _patch(client: TestClient, model_id: str, body: dict):
    return client.patch(f"/api/semantic-models/{model_id}", json=body)


def _grouped(client: TestClient) -> dict:
    r = client.get("/api/semantic-models/concepts-grouped", params={"include_system": "true"})
    assert r.status_code == 200, r.text
    return r.json()["grouped_concepts"]


def test_bundled_ontologies_are_listed_as_system(client: TestClient, smm):
    models = _models(client)
    odcs, ontos = models["file-odcs-ontology"], models["file-ontos-ontology"]
    assert odcs["is_system"] is True and odcs["required"] is False and odcs["enabled"] is True
    assert ontos["is_system"] is True and ontos["required"] is True and ontos["enabled"] is True
    assert odcs["display_name"]


def test_switching_a_bundled_ontology_off_and_on(client: TestClient, smm, db_session):
    manager, search = smm
    assert "odcs-ontology" in _grouped(client)

    def odcs_hits():
        hits = client.get("/api/semantic-models/search", params={"q": "Contract Thing"}).json()["results"]
        return [h for h in hits if h["concept"]["source_context"] == "odcs-ontology"]

    assert odcs_hits(), "the concept search finds the shipped concept while it is on"
    assert "urn:taxonomy:odcs-ontology" in available_shipped_contexts(manager)

    r = _patch(client, "file-odcs-ontology", {"enabled": False})
    assert r.status_code == 200, r.text
    assert r.json()["model"]["enabled"] is False

    # Still listed (switched off, with its title), so it can be switched back on.
    odcs = _models(client)["file-odcs-ontology"]
    assert odcs["enabled"] is False
    assert odcs["display_name"]

    # Gone from the concept list, concept search, collections and term mapping.
    assert "odcs-ontology" not in _grouped(client)
    assert "ontos-ontology" in _grouped(client)
    assert not odcs_hits()
    colls = client.get("/api/knowledge/collections").json()
    colls = colls.get("collections", colls) if isinstance(colls, dict) else colls
    assert "urn:taxonomy:odcs-ontology" not in [c["iri"] for c in colls]
    # ... but a lookup by IRI still finds its record.
    assert manager.get_collection("urn:taxonomy:odcs-ontology") is not None
    assert "urn:taxonomy:odcs-ontology" not in available_shipped_contexts(manager)

    # Its concepts left the global search.
    assert "glossary-term::http://example.org/odcs#ContractThing" in search.removed

    # The choice is kept: a fresh manager on the same database leaves it out too.
    fresh = _make_manager(db_session, manager._data_dir)
    assert "odcs-ontology" not in fresh.get_grouped_concepts()

    r = _patch(client, "file-odcs-ontology", {"enabled": True})
    assert r.status_code == 200, r.text
    assert "odcs-ontology" in _grouped(client)
    assert "glossary-term::http://example.org/odcs#ContractThing" in search.upserted
    assert odcs_hits()
    assert _models(client)["file-odcs-ontology"]["enabled"] is True


def test_required_bundled_ontology_cannot_be_switched_off(client: TestClient, smm):
    r = _patch(client, "file-ontos-ontology", {"enabled": False})
    assert r.status_code == 400, r.text
    assert _models(client)["file-ontos-ontology"]["enabled"] is True
    assert "ontos-ontology" in _grouped(client)


def test_only_enabled_can_change_on_a_bundled_ontology(client: TestClient, smm):
    r = _patch(client, "file-odcs-ontology", {"display_name": "Mine"})
    assert r.status_code == 400, r.text


def test_unknown_file_model_is_404(client: TestClient, smm):
    r = _patch(client, "file-not-shipped", {"enabled": False})
    assert r.status_code == 404, r.text


def test_switched_off_shipped_taxonomy_is_rejected_for_a_run(smm, db_session):
    from src.controller.term_mapping_manager import TermMappingManager
    from src.models.term_mappings import RunCreate

    manager, _ = smm
    manager.set_bundled_taxonomy_enabled("odcs-ontology", False)
    try:
        manager.rebuild_graph_from_enabled()
        tm = TermMappingManager(manager)
        payload = RunCreate(ontology_contexts=[], include_shipped=["urn:taxonomy:odcs-ontology"])
        with pytest.raises(ValueError, match="switched off"):
            tm.create_run(db_session, payload=payload, created_by="tester")
    finally:
        manager.set_bundled_taxonomy_enabled("odcs-ontology", True)


def test_stale_switched_off_names_are_ignored(smm, db_session):
    manager, _ = smm
    app_settings_repo.set(
        db_session, DISABLED_BUNDLED_TAXONOMIES_KEY, '["no-longer-shipped", "ontos-ontology", "odcs-ontology"]'
    )
    assert manager.disabled_bundled_taxonomies() == {"odcs-ontology"}


def test_a_read_error_does_not_wipe_the_other_choices(smm, db_session, monkeypatch):
    manager, _ = smm
    manager.set_bundled_taxonomy_enabled("odcs-ontology", False)

    def boom(*a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(app_settings_repo, "get_by_key", boom)
    # A toggle refuses to save over the stored list ...
    with pytest.raises(RuntimeError):
        manager.set_bundled_taxonomy_enabled("odcs-ontology", True)
    monkeypatch.undo()
    assert manager.disabled_bundled_taxonomies() == {"odcs-ontology"}

    # ... while listing degrades to "nothing switched off" (and rolls back).
    monkeypatch.setattr(app_settings_repo, "get_by_key", boom)
    assert manager.disabled_bundled_taxonomies() == set()


def test_inline_suggest_rejects_a_switched_off_shipped_taxonomy(smm, db_session):
    from src.controller.term_mapping_manager import TermMappingManager
    from src.models.term_mappings import InlineSuggestRequest

    manager, _ = smm
    manager.set_bundled_taxonomy_enabled("odcs-ontology", False)
    tm = TermMappingManager(manager)
    payload = InlineSuggestRequest(
        source_entity_type="data_contract",
        source_entity_id="dc-1",
        include_shipped=["urn:taxonomy:odcs-ontology"],
    )
    with pytest.raises(ValueError, match="switched off"):
        tm.suggest_inline(db_session, payload=payload)
