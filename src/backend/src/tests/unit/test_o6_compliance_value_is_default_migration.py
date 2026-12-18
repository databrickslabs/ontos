"""o6_compliance_value_is_default adds the flag once, defaulting existing rows to false."""
import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text

_PATH = Path(__file__).resolve().parents[3] / "alembic" / "versions" / "o6_compliance_value_is_default.py"


def _migration():
    spec = importlib.util.spec_from_file_location(_PATH.stem, _PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(conn, fn="upgrade"):
    with Operations.context(MigrationContext.configure(conn)):
        getattr(_migration(), fn)()


def _columns(conn):
    return [c["name"] for c in inspect(conn).get_columns("compliance_template_values")]


def test_it_revises_the_grant_migration():
    assert _migration().down_revision == "o5_compliance_values_grant"


def test_the_column_is_added_with_existing_rows_false_and_a_rerun_is_a_no_op():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE compliance_template_values (id TEXT PRIMARY KEY, value TEXT)"))
        conn.execute(text("INSERT INTO compliance_template_values VALUES ('a', '\"x\"')"))
        _run(conn)
        _run(conn)
        assert _columns(conn).count("is_default") == 1
        assert conn.execute(text("SELECT is_default FROM compliance_template_values")).scalar() in (0, False)
        _run(conn, "downgrade")
        assert "is_default" not in _columns(conn)
        _run(conn, "downgrade")


def test_without_the_table_nothing_happens():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        _run(conn)
        _run(conn, "downgrade")
        assert inspect(conn).get_table_names() == []


def test_offline_sql_emits_the_add_and_drop_column():
    import io
    buf = io.StringIO()
    ctx = MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, "output_buffer": buf})
    with Operations.context(ctx):
        _migration().upgrade()
        _migration().downgrade()
    sql = buf.getvalue()
    assert "ALTER TABLE compliance_template_values ADD COLUMN is_default BOOLEAN DEFAULT false NOT NULL" in sql
    assert "ALTER TABLE compliance_template_values DROP COLUMN is_default" in sql
