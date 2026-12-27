"""ps1_odps_v110_fields adds the per-element JSON column, relaxes the ODPS v1.1.0 optional
columns, and gives the old NOT NULL back on the way down."""
import importlib.util
import io
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text

_PATH = Path(__file__).resolve().parents[3] / "alembic" / "versions" / "ps1_odps_v110_fields.py"


def _migration():
    spec = importlib.util.spec_from_file_location(_PATH.stem, _PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(conn, fn="upgrade"):
    with Operations.context(MigrationContext.configure(conn)):
        getattr(_migration(), fn)()


def _old_schema(conn):
    for table in _migration()._TABLES:
        conn.execute(text(f"CREATE TABLE {table} (id TEXT PRIMARY KEY)"))
    conn.execute(text("DROP TABLE data_product_input_ports"))
    conn.execute(text(
        "CREATE TABLE data_product_input_ports (id TEXT PRIMARY KEY, name TEXT NOT NULL, "
        "version TEXT NOT NULL, contract_id TEXT NOT NULL)"))
    conn.execute(text("DROP TABLE data_product_output_port_sbom"))
    conn.execute(text(
        "CREATE TABLE data_product_output_port_sbom (id TEXT PRIMARY KEY, url TEXT NOT NULL)"))


def _columns(conn, table):
    return {c["name"]: c for c in inspect(conn).get_columns(table)}


def test_it_revises_the_compliance_default_migration():
    assert _migration().down_revision == "o6_compliance_value_is_default"


def test_upgrade_adds_the_column_everywhere_and_relaxes_the_optional_ones():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        _old_schema(conn)
        conn.execute(text("INSERT INTO data_product_input_ports VALUES ('p', 'in', '1.0.0', 'c')"))
        _run(conn)
        _run(conn)  # a rerun changes nothing
        for table in _migration()._TABLES:
            assert "extra_json" in _columns(conn, table), table
        ports = _columns(conn, "data_product_input_ports")
        assert ports["version"]["nullable"] and ports["contract_id"]["nullable"]
        assert _columns(conn, "data_product_output_port_sbom")["url"]["nullable"]
        conn.execute(text("INSERT INTO data_product_input_ports (id, name) VALUES ('q', 'only')"))
        row = conn.execute(text("SELECT version, contract_id FROM data_product_input_ports "
                                "WHERE id = 'p'")).one()
        assert tuple(row) == ("1.0.0", "c")  # stored values stay


def test_downgrade_fills_the_nulls_restores_not_null_and_drops_the_column():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        _old_schema(conn)
        _run(conn)
        conn.execute(text("INSERT INTO data_product_input_ports (id, name) VALUES ('q', 'only')"))
        conn.execute(text("INSERT INTO data_product_output_port_sbom (id) VALUES ('s')"))
        _run(conn, "downgrade")
        for table in _migration()._TABLES:
            assert "extra_json" not in _columns(conn, table), table
        ports = _columns(conn, "data_product_input_ports")
        assert not ports["version"]["nullable"] and not ports["contract_id"]["nullable"]
        assert not _columns(conn, "data_product_output_port_sbom")["url"]["nullable"]
        row = conn.execute(text("SELECT version, contract_id FROM data_product_input_ports")).one()
        assert tuple(row) == ("", "")
        _run(conn, "downgrade")  # a rerun changes nothing


def test_tables_that_do_not_exist_are_skipped():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        _run(conn)
        _run(conn, "downgrade")
        assert inspect(conn).get_table_names() == []


def test_offline_sql_emits_the_changes():
    buf = io.StringIO()
    ctx = MigrationContext.configure(
        dialect_name="postgresql", opts={"as_sql": True, "output_buffer": buf})
    with Operations.context(ctx):
        _migration().upgrade()
        _migration().downgrade()
    sql = buf.getvalue()
    assert "ALTER TABLE data_products ADD COLUMN extra_json TEXT" in sql
    assert "ALTER TABLE data_product_input_ports ALTER COLUMN version DROP NOT NULL" in sql
    assert "ALTER TABLE data_product_output_port_sbom ALTER COLUMN url SET NOT NULL" in sql
    assert "ALTER TABLE data_product_teams DROP COLUMN extra_json" in sql
