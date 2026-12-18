"""Execute one durable publication ID; payload and authority stay in the database.

JobsManager deploys backend_src.zip via deploy_backend_source. This entrypoint
uses the existing workflow OAuth/DB helpers and never runs schema migrations.
"""

import argparse
import asyncio
import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any
from zipfile import ZipFile

MAX_BATCH_SIZE = 100
DELIVERY_COMPLETE = frozenset({"succeeded", "exported", "awaiting_ack", "acknowledged"})


def publication_ids(single: str = "", batch: str = "") -> list[str]:
    """Validate the entire explicit scope before any publication executes."""
    if single.strip() and batch.strip():
        raise ValueError("Supply publication_id or publication_ids, not both")
    try:
        values = json.loads(batch) if batch.strip() else [single]
    except (ValueError, TypeError) as exc:
        raise ValueError("publication_ids must be a JSON array of publication IDs") from exc
    if not isinstance(values, list) or not 1 <= len(values) <= MAX_BATCH_SIZE:
        raise ValueError("Select between 1 and 100 explicit publication IDs")
    if any(
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value) > 128
        or any(ord(c) < 32 for c in value)
        for value in values
    ):
        raise ValueError("Publication IDs must be nonempty strings without surrounding whitespace")
    if len(set(values)) != len(values):
        raise ValueError("Publication IDs must be distinct")
    return values


def _backend_path(source: str | None) -> str:
    if not source:
        entry_file = globals().get("__file__")
        if entry_file is None:
            raise RuntimeError("backend_source_path is required for serverless execution")
        source = str(Path(entry_file).resolve().parents[3])
    path = Path(source)
    if path.is_file() and path.suffix == ".zip":
        # Extract before importing application helpers: workflows uses namespace
        # packages which are not reliably importable from deployment zip files.
        root = Path(tempfile.mkdtemp(prefix="ontos-knowledge-backend-")).resolve()
        try:
            with ZipFile(path) as archive:
                if any(
                    not (root / item.filename).resolve().is_relative_to(root)
                    for item in archive.infolist()
                ):
                    raise RuntimeError("unsafe zip member escapes extraction root")
                archive.extractall(root)
            if not (root / "src" / "__init__.py").is_file():
                raise RuntimeError("Backend archive does not contain the src package")
        except Exception:
            shutil.rmtree(root, ignore_errors=True)
            raise
        path = root
    if not (path / "src" / "__init__.py").is_file():
        raise RuntimeError("backend_source_path must contain the application src package")
    sys.path.insert(0, str(path))
    return str(path)


def execute(db: Any, publication_id: str, client: Any) -> Any:
    """Manager checks durable confirmation, claim/lock, supersession and modes.

    Never retry the whole operation here: its persisted checkpoints decide which
    remote steps can be retried and which require human recovery.
    """
    if not publication_id or not publication_id.strip():
        raise ValueError("A durable publication_id is required")
    from src.controller.knowledge_publications_manager import execute_queued

    return execute_queued(db, publication_id, client)


def execute_batch(db: Any, selected_ids: list[str], client: Any) -> dict:
    """Keep item outcomes durable; continue independent items after a failure."""
    selected_ids = publication_ids(batch=json.dumps(selected_ids))
    from src.common.logging import get_logger

    logger = get_logger(__name__)
    results = []
    for selected_id in selected_ids:
        try:
            result = execute(db, selected_id, client)
            if not isinstance(result, dict):
                raise RuntimeError("Publication execution did not return a durable outcome")
        except Exception:
            # The manager commits checkpoints itself. Roll back only the failed
            # transaction before moving to the next separately authorized item.
            db.rollback()
            logger.exception("Knowledge publication execution failed for %s", selected_id)
            result = {"id": selected_id, "status": "failed", "error_code": "execution_error"}
        results.append(result)
    completed = sum(result.get("status") in DELIVERY_COMPLETE for result in results)
    return {
        "status": "completed"
        if completed == len(results)
        else "partial"
        if completed
        else "failed",
        "results": results,
        "completed": completed,
        "total": len(results),
    }


def _execute_job(args, selected_ids, import_path):
    """Own client, engine, connections and Session in one synchronous thread."""
    from databricks.sdk import WorkspaceClient
    from sqlalchemy.orm import sessionmaker

    from src.workflows.compliance_checks.compliance_checks import (
        _alembic_script_location,
        _initialize_application_config,
        check_schema_revision,
        create_engine_from_params,
    )

    client = WorkspaceClient(product=args.product_name, product_version=args.product_version)
    _initialize_application_config(client)
    engine = create_engine_from_params(
        ws_client=client,
        host=args.postgres_host,
        db=args.postgres_db,
        port=args.postgres_port,
        schema=args.postgres_schema,
        instance_name=args.lakebase_instance_name,
    )
    try:
        check_schema_revision(engine, _alembic_script_location(import_path))
        with sessionmaker(bind=engine, autocommit=False, autoflush=False)() as db:
            # The manager owns commits, including checkpoints and refusal state.
            result = execute_batch(db, selected_ids, client)
            if result["status"] != "completed":
                raise RuntimeError(
                    "Publication delivery did not complete; inspect durable per-item progress"
                )
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publication_id", default="")
    parser.add_argument("--publication_ids", default="")
    parser.add_argument("--backend_source_path", default="")
    for name in ("lakebase_instance_name", "postgres_host", "postgres_db"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--postgres_port", default="5432")
    parser.add_argument("--postgres_schema", default="public")
    parser.add_argument("--product_name", default="ontos")
    parser.add_argument("--product_version", default="0.0.0")
    # JobsManager exposes these administrative configuration fields in Settings.
    # Authority comes from workflow_configurations in Postgres, never an ad-hoc
    # job launch override. knowledge_settings.publication_settings reads it there.
    for name in (
        "knowledge_enabled",
        "knowledge_account_id",
        "knowledge_allowed_domains",
        "knowledge_allow_nonatomic_updates",
    ):
        parser.add_argument("--" + name, default="")
    args = parser.parse_args(argv)
    try:
        selected_ids = publication_ids(args.publication_id, args.publication_ids)
    except ValueError as exc:
        parser.error(str(exc))
    import_path = _backend_path(args.backend_source_path)

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        _execute_job(args, selected_ids, import_path)
        return

    # Serverless task hosts may own a running notebook event loop. Move the
    # entire synchronous lifecycle, not an existing thread-bound Session.
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context

    context = copy_context()
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="knowledge-publisher") as pool:
        pool.submit(context.run, _execute_job, args, selected_ids, import_path).result()


if __name__ == "__main__":
    main()
