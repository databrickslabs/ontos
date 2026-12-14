"""The v1.1.x release line's twin migrations, as the tests see them.

One list for ``unit/test_alembic_v111_twins.py`` (layout and skip, on SQLite) and
``integration/test_alembic_v111_twins_pg.py`` (upgrades and downgrades across the
merge, on Postgres). A backport adds its pair to ``PAIRS`` and moves ``MERGE`` to
its new merge revision; the rest follows.
"""
from functools import lru_cache
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

BACKEND_ROOT = Path(__file__).resolve().parents[2]
VERSIONS = BACKEND_ROOT / "alembic" / "versions"
RELEASE_BASE = "c5_merge_cv2_b8"  # the v1.1.0 head
MERGE = "v111_merge_t2_outbox"    # joins the copies into development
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
COPIES_HEAD = PAIRS[-1][1]


def alembic_config() -> Config:
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    return config


@lru_cache(maxsize=1)
def script_directory() -> ScriptDirectory:
    """Loaded once: it imports every revision file."""
    return ScriptDirectory.from_config(alembic_config())


def dev_head() -> str:
    """Development's side of the merge (the merge's other parent)."""
    (head,) = set(script_directory().get_revision(MERGE).down_revision) - {COPIES_HEAD}
    return head
