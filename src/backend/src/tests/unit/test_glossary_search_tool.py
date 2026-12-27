"""search_glossary_terms: synonyms, domain, limit and fields (#2108)."""

import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

from src.common.features import FeatureAccessLevel
from src.controller.semantic_models_manager import SemanticModelsManager
from src.models.ontology import OntologyConcept
from src.tools import read_access
from src.tools.base import ToolCaller, ToolContext
from src.tools.registry import create_default_registry

CALLER = ToolCaller(
    email='a@example.com', auth_path='test', groups=['users'],
    permissions={'semantic-models': FeatureAccessLevel.READ_ONLY},
)


def _concept(iri, label, synonyms=(), comment=None, source='Finance'):
    return OntologyConcept(iri=iri, label=label, comment=comment, concept_type='term',
                           source_context=source, synonyms=list(synonyms), status='approved')


CONCEPTS = [
    _concept('http://x/NRR', 'Net revenue retention', ['NRR'], 'Retained revenue'),
    _concept('http://x/Nrr2', 'NRR', [], None),
    _concept('http://x/Churn', 'Churn', ['Attrition'], 'Lost customers', source='Sales'),
]


class _Manager:
    """The real search over a fixed concept list; taxonomy filter as the real one."""

    def __init__(self):
        self.calls = []

    def get_concepts_by_taxonomy(self, name=None):
        self.calls.append(name)
        return [c for c in CONCEPTS if name is None or c.source_context == name]

    def search_ontology_concepts(self, *a, **kw):
        return SemanticModelsManager.search_ontology_concepts(self, *a, **kw)


def _search(**args):
    ctx = ToolContext(db=MagicMock(), settings=MagicMock(), caller=CALLER,
                      semantic_models_manager=_Manager())
    return asyncio.run(create_default_registry().execute('search_glossary_terms', ctx, args))


def test_acronym_stored_as_synonym_is_found_and_returned():
    res = _search(term='NRR')
    hits = {t['iri']: t for t in res.data['terms']}
    syn = hits['http://x/NRR']
    assert syn['synonyms'] == ['NRR'] and syn['match_type'] == 'synonym'
    assert syn['matched_on'] == ['synonym', 'iri']
    assert syn['status'] == 'approved' and syn['collection'] == 'Finance'
    # A label match still ranks above a synonym match; old keys remain.
    assert res.data['terms'][0]['iri'] == 'http://x/Nrr2'
    assert {'iri', 'name', 'definition', 'taxonomy', 'relevance_score'} <= set(syn)


def test_domain_narrows_to_the_collection():
    res = _search(term='attrition', domain='Sales')
    assert [t['iri'] for t in res.data['terms']] == ['http://x/Churn']
    assert _search(term='attrition', domain='Finance').data['terms'] == []


def test_limit_is_bounded():
    assert _search(term='nrr', limit=1).data['returned'] == 1
    assert _search(term='nrr', limit=0).data['limit'] == 1
    assert _search(term='nrr', limit=10_000).data['limit'] == 50


def test_fields_projection_and_unknown_fields():
    res = _search(term='nrr', fields=['synonyms'])
    assert all(set(t) == {'iri', 'synonyms'} for t in res.data['terms'])
    res = _search(term='nrr', fields=['bogus'])
    assert res.success is False and res.error_code == 'unknown_fields'


def test_exact_synonym_outranks_a_partial_label_and_does_not_stack_the_comment(monkeypatch):
    concepts = [
        _concept('http://x/dash', 'NRR Dashboard', [], None),
        _concept('http://x/nrr', 'Net Revenue Retention', ['NRR'], 'Tracks NRR monthly'),
        _concept('http://x/cmt', 'Other', ['NRRX'], 'About NRR'),
    ]
    monkeypatch.setattr(sys.modules[__name__], 'CONCEPTS', concepts)
    res = _search(term='NRR')
    assert [t['iri'] for t in res.data['terms']][:2] == ['http://x/nrr', 'http://x/dash']
    scores = {t['iri']: t['relevance_score'] for t in res.data['terms']}
    # exact synonym 8 + 15 (+ iri 3); a partial synonym is 8 (+ iri 0), without the comment's 5
    assert scores['http://x/nrr'] == 26.0 and scores['http://x/cmt'] == 8.0


def test_fields_as_a_string_is_one_field():
    res = _search(term='nrr', fields='synonyms')
    assert res.success is True
    assert all(set(t) == {'iri', 'synonyms'} for t in res.data['terms'])


def test_page_is_filled_past_unreadable_nodes(monkeypatch):
    node = 'urn:ontos:data_product:{}'
    concepts = [_concept(node.format(i), f'Item {i}') for i in range(6)]
    concepts += [_concept(f'http://x/ok{i}', f'Item ok{i}') for i in range(3)]
    monkeypatch.setattr(sys.modules[__name__], 'CONCEPTS', concepts)
    monkeypatch.setattr(read_access, 'iri_is_unreadable',
                        lambda ctx, iri: str(iri).startswith('urn:ontos:'))
    res = _search(term='item', limit=2)
    assert [t['iri'] for t in res.data['terms']] == ['http://x/ok0', 'http://x/ok1']
    assert res.data['returned'] == 2


def test_domain_accepts_the_demo_and_app_entity_collections(tmp_path):
    """A hit's `collection` round-trips as `domain`, also for the two graphs whose label
    is not the graph-name suffix (`Demo Data`, `Application Entities`)."""
    from rdflib import Literal, URIRef
    from rdflib.namespace import RDF, SKOS

    manager = SemanticModelsManager(db=MagicMock(), data_dir=tmp_path)
    for graph, name in (('urn:demo', 'Demo term'), ('urn:app-entities', 'App term'),
                        ('urn:glossary:plain', 'Plain term')):
        ctx = manager._graph.get_context(URIRef(graph))
        concept = URIRef(f'http://example.org/{name.replace(" ", "_")}')
        ctx.add((concept, RDF.type, SKOS.Concept))
        ctx.add((concept, SKOS.prefLabel, Literal(name)))
    labels = {c.label: c.source_context for c in manager._compute_all_concepts()}
    assert labels == {'Demo term': 'Demo Data', 'App term': 'Application Entities',
                      'Plain term': 'plain'}
    for collection, label in (('Demo Data', 'Demo term'),
                              ('Application Entities', 'App term'), ('plain', 'Plain term')):
        assert [c.label for c in manager._compute_all_concepts(collection)] == [label]
