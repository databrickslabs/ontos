"""The Postgres delete clean-up test finds its database from the same variables as
the other Postgres tests, so a local run that sets only one of them does not skip it."""

import pytest

from src.tests.integration import test_ontology_lint_delete_cleanup_pg as pg_test


@pytest.mark.parametrize("name", pg_test.PG_URL_VARS)
def test_each_postgres_url_variable_is_read(monkeypatch, name):
    for other in pg_test.PG_URL_VARS:
        monkeypatch.delenv(other, raising=False)
    monkeypatch.setenv(name, "postgresql://example/db")
    assert pg_test.pg_url() == "postgresql://example/db"


def test_the_search_variable_is_one_of_them():
    assert "SEARCH_TEST_PG_URL" in pg_test.PG_URL_VARS


def test_no_variable_means_no_url(monkeypatch):
    for name in pg_test.PG_URL_VARS:
        monkeypatch.delenv(name, raising=False)
    assert pg_test.pg_url() is None
