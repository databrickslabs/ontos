"""The v1.1.x release line's twin migrations.

v1.1.1 backports eight migrations that development already has. The release line
can't take them as they are: their ``down_revision``s point at 1.2.0 migrations.
It carries each one as a ``v111_*`` copy instead, in a chain off ``c5_merge_cv2_b8``
(the v1.1.0 head). Development carries both twins, joined by a merge revision, and
each twin skips its change when the other one is applied (``_twin_applied``). These
tests guard that layout: the chain, the pairing, that a copy runs the same change
as its original, and the skip.
"""

import ast
import importlib.util
import io
from pathlib import Path

import pytest
from alembic import context
from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.environment import EnvironmentContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text

BACKEND_ROOT = Path(__file__).resolve().parents[3]
VERSIONS = BACKEND_ROOT / "alembic" / "versions"
RELEASE_BASE = "c5_merge_cv2_b8"
MERGE = "v111_merge_t2_outbox"
PAIRS = [  # (original, copy), in release-line order
    ("s1_workflow_is_customized", "v111_s1_workflow_customized"),
    ("r2_canonical_relationship_types", "v111_r2_relationship_types"),
    ("o2_step_execution_message", "v111_o2_step_exec_message"),
    ("s3_notif_read_requests_handled", "v111_s3_notif_requests_handled"),
    ("o3_unshare_entity_metadata_rows", "v111_o3_unshare_metadata_rows"),
    ("o3_canonical_cost_centers", "v111_o3_cost_centers"),
    ("o4_shared_library_documents", "v111_o4_shared_library_docs"),
    ("t1_contract_tag_backfill", "v111_t1_contract_tag_backfill"),
]


def _config() -> Config:
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    return config


def _script_directory() -> ScriptDirectory:
    return ScriptDirectory.from_config(_config())


def _module(revision: str):
    spec = importlib.util.spec_from_file_location(revision, VERSIONS / f"{revision}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_OWN = {"revision", "down_revision", "_TWIN", "_IS_COPY"}


def _change(revision: str) -> str:
    """The module without its docstring, own ids and twin guards: the change it makes."""
    tree = ast.parse((VERSIONS / f"{revision}.py").read_text())
    parts = []
    for node in tree.body[1:]:  # the docstring differs (ids, the copy note)
        target = node.targets[0] if isinstance(node, ast.Assign) else getattr(node, "target", None)
        if getattr(target, "id", None) in _OWN:
            continue
        if isinstance(node, ast.FunctionDef):
            node.body = [
                s for s in node.body
                if not (isinstance(s, ast.If) and "_twin_applied" in ast.dump(s.test))
            ]
        parts.append(ast.dump(node))
    return "\n".join(parts)


def _helper_source(revision: str) -> str:
    text = (VERSIONS / f"{revision}.py").read_text()
    tree = ast.parse(text)
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_twin_applied")
    return ast.get_source_segment(text, node)


def test_the_copies_form_one_chain_off_the_v110_head():
    script = _script_directory()
    parent = RELEASE_BASE
    for _original, copy in PAIRS:
        assert script.get_revision(copy).down_revision == parent, copy
        parent = copy


def test_the_merge_revision_joins_the_chain_into_development():
    assert PAIRS[-1][1] in script_down(MERGE)


def script_down(revision: str) -> tuple:
    down = _script_directory().get_revision(revision).down_revision
    return (down,) if isinstance(down, str) else tuple(down)


@pytest.mark.parametrize("original, copy", PAIRS)
def test_each_twin_names_the_other(original, copy):
    assert (_module(original)._TWIN, _module(original)._IS_COPY) == (copy, False)
    assert (_module(copy)._TWIN, _module(copy)._IS_COPY) == (original, True)


@pytest.mark.parametrize("original, copy", PAIRS)
def test_a_copy_makes_the_same_change_as_its_original(original, copy):
    """Helpers and constants included, not only ``upgrade`` and ``downgrade``."""
    assert _change(copy) == _change(original)


def test_every_twin_has_the_same_helper():
    sources = {_helper_source(revision) for pair in PAIRS for revision in pair}
    assert len(sources) == 1


def _twin_applied(revision: str, versions: list) -> bool:
    """``_twin_applied`` of ``revision`` inside an Alembic run on a database at ``versions``."""
    module = _module(revision)
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
        for version in versions:
            conn.execute(text("INSERT INTO alembic_version VALUES (:v)"), {"v": version})
        config = _config()
        with EnvironmentContext(config, ScriptDirectory.from_config(config)):
            context.configure(connection=conn)
            with Operations.context(context.get_context()):
                return module._twin_applied()


@pytest.mark.parametrize("original, copy", [PAIRS[0], PAIRS[3], PAIRS[-1]])
def test_an_original_is_skipped_on_a_database_that_ran_the_release_line(original, copy):
    # A v1.1.1 database upgrading to a later release: the copies already ran
    assert _twin_applied(original, [PAIRS[-1][1]]) is True
    # A development database in the middle of an upgrade: both branches have a version row
    assert _twin_applied(original, [PAIRS[-1][1], "c6_metric_view_baselines"]) is True


@pytest.mark.parametrize("original, copy", [PAIRS[0], PAIRS[3], PAIRS[-1]])
def test_a_copy_is_skipped_on_a_database_that_ran_the_original(original, copy):
    # A development database at its head (or at any revision after the original)
    assert _twin_applied(copy, [MERGE]) is True
    assert _twin_applied(copy, [original]) is True


@pytest.mark.parametrize("original, copy", [PAIRS[0], PAIRS[3], PAIRS[-1]])
def test_neither_twin_is_skipped_on_a_v110_database(original, copy):
    assert _twin_applied(original, [RELEASE_BASE]) is False
    assert _twin_applied(copy, [RELEASE_BASE]) is False


def _twin_applied_offline(revision: str) -> bool:
    module = _module(revision)
    config = _config()
    with EnvironmentContext(config, ScriptDirectory.from_config(config)):
        context.configure(url="sqlite://", as_sql=True, output_buffer=io.StringIO())
        with Operations.context(context.get_context()):
            return module._twin_applied()


@pytest.mark.parametrize("original, copy", PAIRS)
def test_offline_the_original_runs_and_the_copy_is_skipped_where_both_exist(original, copy):
    """``--sql`` can't ask the database: on development the originals make the change."""
    assert _twin_applied_offline(original) is False
    assert _twin_applied_offline(copy) is True


def test_offline_a_copy_runs_where_its_twin_doesnt_exist(monkeypatch):
    """The release line has only the copies."""
    copy = _module(PAIRS[0][1])
    config = _config()
    script = ScriptDirectory.from_config(config)
    release_line = [rev for rev in script.walk_revisions() if rev.revision != PAIRS[0][0]]
    monkeypatch.setattr(script, "walk_revisions", lambda *args, **kwargs: iter(release_line))
    with EnvironmentContext(config, script):
        context.configure(url="sqlite://", as_sql=True, output_buffer=io.StringIO())
        with Operations.context(context.get_context()):
            assert copy._twin_applied() is False


@pytest.mark.parametrize("versions, expected", [
    ([], None),
    ([MERGE], MERGE),
    # Part way through an upgrade across the merge: one row per branch
    (["v111_o2_step_exec_message", "c8_workflow_scheduler_claims"],
     "c8_workflow_scheduler_claims,v111_o2_step_exec_message"),
])
def test_startup_reads_a_database_on_two_branches_as_not_at_head(versions, expected):
    from src.common.database import get_current_db_revision

    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
        for version in versions:
            conn.execute(text("INSERT INTO alembic_version VALUES (:v)"), {"v": version})
        assert get_current_db_revision(conn, _config()) == expected


def test_outside_an_alembic_run_nothing_is_skipped():
    """Tests that call ``upgrade()`` directly, without an Alembic environment, run the change."""
    assert _module(PAIRS[0][0])._twin_applied() is False
