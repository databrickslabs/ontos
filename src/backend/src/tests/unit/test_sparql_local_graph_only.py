"""SPARQL queries read only the loaded graph.

``SemanticModelsManager.query`` is the single entry point for the REST route
(POST /api/semantic-models/query) and the ``execute_sparql_query`` MCP tool.
SERVICE clauses and dataset clauses (FROM / FROM NAMED) are refused after
parsing, and rdflib is set never to load remote graphs. None of the refused
queries may open a connection or read a file.
"""
import asyncio
import socket
import urllib.request
from unittest.mock import MagicMock

import pytest
import rdflib
import rdflib.plugins.sparql as rdflib_sparql
import rdflib.plugins.sparql.evaluate as sparql_evaluate
from fastapi import HTTPException
from rdflib import ConjunctiveGraph, Literal, URIRef
from rdflib.namespace import RDF, RDFS, SKOS

from src.common.sparql_validator import SPARQLQueryValidator
from src.controller.semantic_models_manager import SemanticModelsManager
from src.routes.semantic_models_routes import sparql_query
from src.tools.base import ToolContext
from src.tools.semantic_models import ExecuteSparqlQueryTool

EX = 'http://example.org/onto#'
REMOTE = 'http://remote.invalid/sparql'
SERVICE_CODE = 'sparql_service_not_allowed'
DATASET_CODE = 'sparql_dataset_not_allowed'

SERVICE_QUERIES = {
    'plain': f'SELECT * WHERE {{ SERVICE <{REMOTE}> {{ ?s ?p ?o }} }}',
    'silent': f'SELECT * WHERE {{ SERVICE SILENT <{REMOTE}> {{ ?s ?p ?o }} }}',
    'lowercase': f'select * where {{ service <{REMOTE}> {{ ?s ?p ?o }} }}',
    'after_triples': f'SELECT * WHERE {{ ?a ?b ?c . SERVICE <{REMOTE}> {{ ?s ?p ?o }} }}',
    'optional': f'SELECT * WHERE {{ ?a ?b ?c OPTIONAL {{ SERVICE <{REMOTE}> {{ ?s ?p ?o }} }} }}',
    'union': (
        f'SELECT * WHERE {{ {{ ?a ?b ?c }} UNION {{ SERVICE <{REMOTE}> {{ ?s ?p ?o }} }} }}'
    ),
    'minus': f'SELECT * WHERE {{ ?a ?b ?c MINUS {{ SERVICE <{REMOTE}> {{ ?s ?p ?o }} }} }}',
    'subquery': (
        f'SELECT * WHERE {{ {{ SELECT ?s WHERE {{ SERVICE <{REMOTE}> {{ ?s ?p ?o }} }} }} }}'
    ),
    'exists': (
        f'SELECT * WHERE {{ ?a ?b ?c FILTER EXISTS {{ SERVICE <{REMOTE}> {{ ?s ?p ?o }} }} }}'
    ),
    'not_exists': (
        f'SELECT * WHERE {{ ?a ?b ?c FILTER NOT EXISTS {{ SERVICE <{REMOTE}> {{ ?s ?p ?o }} }} }}'
    ),
    'ask': f'ASK {{ SERVICE <{REMOTE}> {{ ?s ?p ?o }} }}',
    'construct': (
        f'CONSTRUCT {{ ?s ?p ?o }} WHERE {{ SERVICE <{REMOTE}> {{ ?s ?p ?o }} }}'
    ),
    'inside_graph': (
        f'SELECT * WHERE {{ GRAPH ?g {{ SERVICE <{REMOTE}> {{ ?s ?p ?o }} }} }}'
    ),
}

DATASET_QUERIES = {
    'from': f'SELECT * FROM <{REMOTE}> WHERE {{ ?s ?p ?o }}',
    'from_named': f'SELECT * FROM NAMED <{REMOTE}> WHERE {{ GRAPH ?g {{ ?s ?p ?o }} }}',
    'from_file': 'SELECT * FROM <file:///etc/hosts> WHERE { ?s ?p ?o }',
    'from_local_iri': f'SELECT * FROM <{EX}graph> WHERE {{ ?s ?p ?o }}',
    'from_lowercase': f'select * from <{REMOTE}> where {{ ?s ?p ?o }}',
    'ask': f'ASK FROM <{REMOTE}> {{ ?s ?p ?o }}',
    'describe': f'DESCRIBE <{EX}Order> FROM <{REMOTE}>',
}


@pytest.fixture
def no_outbound(monkeypatch):
    """Record every attempt to reach the network or to load a graph."""
    attempts = []

    def _record(name):
        def _fail(*args, **kwargs):
            attempts.append(name)
            raise AssertionError(f'unexpected outbound access: {name}')
        return _fail

    monkeypatch.setattr(socket.socket, 'connect', _record('socket.connect'))
    monkeypatch.setattr(socket, 'create_connection', _record('socket.create_connection'))
    monkeypatch.setattr(socket, 'getaddrinfo', _record('socket.getaddrinfo'))
    monkeypatch.setattr(urllib.request, 'urlopen', _record('urllib.urlopen'))
    monkeypatch.setattr(sparql_evaluate, 'urlopen', _record('rdflib.service.urlopen'))
    monkeypatch.setattr(rdflib.Graph, 'parse', _record('rdflib.Graph.parse'))
    monkeypatch.setattr(ConjunctiveGraph, 'parse', _record('rdflib.ConjunctiveGraph.parse'))
    return attempts


@pytest.fixture
def manager():
    graph = ConjunctiveGraph()
    graph.bind('skos', SKOS)
    graph.add((URIRef(EX + 'Order'), RDF.type, rdflib.OWL.Class))
    graph.add((URIRef(EX + 'Order'), RDFS.label, Literal('Order')))
    graph.add((URIRef(EX + 'Customer'), RDF.type, SKOS.Concept))
    graph.add((URIRef(EX + 'Customer'), SKOS.prefLabel, Literal('Customer')))
    instance = SemanticModelsManager.__new__(SemanticModelsManager)
    instance._graph = graph
    return instance


def _refusal_code(manager, sparql):
    with pytest.raises(ValueError) as caught:
        manager.query(sparql)
    return getattr(caught.value, 'code', None), str(caught.value)


@pytest.mark.parametrize('name', sorted(SERVICE_QUERIES))
def test_service_is_refused_without_a_connection(manager, no_outbound, name):
    code, message = _refusal_code(manager, SERVICE_QUERIES[name])
    assert code == SERVICE_CODE
    assert REMOTE not in message
    assert no_outbound == []


@pytest.mark.parametrize('name', sorted(DATASET_QUERIES))
def test_dataset_clauses_are_refused_without_loading(manager, no_outbound, name):
    code, message = _refusal_code(manager, DATASET_QUERIES[name])
    assert code == DATASET_CODE
    assert REMOTE not in message
    assert 'etc/hosts' not in message
    assert no_outbound == []


def test_the_refusal_is_a_fixed_message_not_the_exception_text(manager):
    _, service_message = _refusal_code(manager, SERVICE_QUERIES['plain'])
    _, dataset_message = _refusal_code(manager, DATASET_QUERIES['from'])
    assert 'SERVICE' in service_message
    assert 'FROM' in dataset_message


def test_a_query_that_does_not_parse_is_refused_with_a_code(manager, no_outbound):
    code, message = _refusal_code(manager, 'SELECT * WHERE { ?s ?p ')
    assert code == 'sparql_query_not_parsable'
    assert 'Expected' not in message
    assert no_outbound == []


def test_the_word_service_in_a_literal_or_comment_is_not_a_service_clause(manager):
    rows = manager.query(
        'SELECT ?s WHERE { ?s a <http://www.w3.org/2002/07/owl#Class> '
        'FILTER(STR(?s) != "SERVICE <http://x.invalid/> { ?a ?b ?c }") } # SERVICE <x> {}'
    )
    assert rows == [{'s': EX + 'Order'}]


def test_a_normal_select_still_works(manager, no_outbound):
    rows = manager.query(
        f'SELECT ?label WHERE {{ <{EX}Order> <http://www.w3.org/2000/01/rdf-schema#label> ?label }}'
    )
    assert rows == [{'label': 'Order'}]
    assert no_outbound == []


def test_prefixes_bound_on_the_graph_still_resolve(manager):
    rows = manager.query('SELECT ?s WHERE { ?s a skos:Concept }')
    assert rows == [{'s': EX + 'Customer'}]


def test_init_bindings_still_apply(manager):
    rows = manager.query(
        'SELECT ?label WHERE { ?s <http://www.w3.org/2000/01/rdf-schema#label> ?label }',
        bindings={'s': URIRef(EX + 'Order')},
    )
    assert rows == [{'label': 'Order'}]


def test_rdflib_is_set_never_to_load_remote_graphs():
    assert rdflib_sparql.SPARQL_LOAD_GRAPHS is False


def test_the_validator_alone_reports_the_refusal_code():
    with pytest.raises(ValueError) as caught:
        SPARQLQueryValidator.prepare(SERVICE_QUERIES['plain'])
    assert caught.value.code == SERVICE_CODE


# REST path -----------------------------------------------------------------

def _post(manager, sparql):
    audit = MagicMock()
    user = MagicMock(email='someone@example.org')
    coroutine = sparql_query(
        http_request=MagicMock(), request={'sparql': sparql}, db=MagicMock(),
        current_user=user, audit_manager=audit, _=True, manager=manager,
    )
    return asyncio.run(coroutine), audit


@pytest.mark.parametrize('sparql, code', [
    (SERVICE_QUERIES['plain'], SERVICE_CODE),
    (SERVICE_QUERIES['exists'], SERVICE_CODE),
    (DATASET_QUERIES['from'], DATASET_CODE),
    (DATASET_QUERIES['from_named'], DATASET_CODE),
])
def test_rest_route_answers_400_with_the_code(manager, no_outbound, sparql, code):
    with pytest.raises(HTTPException) as caught:
        _post(manager, sparql)
    assert caught.value.status_code == 400
    assert caught.value.__cause__.code == code
    assert REMOTE not in str(caught.value.detail)
    assert no_outbound == []


def test_rest_route_refusal_is_audited_without_the_query_text(manager):
    audit = MagicMock()
    with pytest.raises(HTTPException):
        asyncio.run(sparql_query(
            http_request=MagicMock(), request={'sparql': SERVICE_QUERIES['plain']},
            db=MagicMock(), current_user=MagicMock(email='someone@example.org'),
            audit_manager=audit, _=True, manager=manager,
        ))
    details = audit.log_action.call_args.kwargs['details']
    assert details['code'] == SERVICE_CODE
    assert REMOTE not in str(details)


def test_rest_route_runs_a_normal_select(manager):
    rows, audit = _post(manager, 'SELECT ?s WHERE { ?s a <http://www.w3.org/2002/07/owl#Class> }')
    assert rows == [{'s': EX + 'Order'}]
    assert audit.log_action.call_args.kwargs['success'] is True


# MCP tool path -------------------------------------------------------------

def _run_tool(manager, sparql):
    ctx = ToolContext(db=MagicMock(), settings=MagicMock(), semantic_models_manager=manager)
    return asyncio.run(ExecuteSparqlQueryTool().execute(ctx, sparql=sparql))


@pytest.mark.parametrize('sparql, code', [
    (SERVICE_QUERIES['plain'], SERVICE_CODE),
    (SERVICE_QUERIES['subquery'], SERVICE_CODE),
    (DATASET_QUERIES['from'], DATASET_CODE),
    (DATASET_QUERIES['from_named'], DATASET_CODE),
])
def test_mcp_tool_refuses_with_the_code(manager, no_outbound, sparql, code):
    result = _run_tool(manager, sparql)
    assert result.success is False
    assert result.error_code == code
    assert REMOTE not in str(result.error)
    assert no_outbound == []


def test_mcp_tool_runs_a_normal_select(manager):
    result = _run_tool(manager, 'SELECT ?s WHERE { ?s a <http://www.w3.org/2002/07/owl#Class> }')
    assert result.success is True
    assert result.data['results'] == [{'s': EX + 'Order'}]
