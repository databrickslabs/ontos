"""search_glossary_terms: synonyms, domain, limit and fields (#2108)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

from src.common.features import FeatureAccessLevel
from src.controller.semantic_models_manager import SemanticModelsManager
from src.models.ontology import OntologyConcept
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
