"""Execute one durable publication ID; payload and authority stay in the database.

JobsManager deploys backend_src.zip via deploy_backend_source. This entrypoint
uses the existing workflow OAuth/DB helpers and never runs schema migrations.
"""
import argparse
from pathlib import Path
import sys
import shutil
import tempfile
from zipfile import ZipFile
from typing import Any, Optional


def _backend_path(source: Optional[str]) -> str:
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
                if any(not (root / item.filename).resolve().is_relative_to(root) for item in archive.infolist()):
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


def main(argv: Optional[list[str]] = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publication_id", required=True)
    parser.add_argument("--backend_source_path", default="")
    for name in ("lakebase_instance_name", "postgres_host", "postgres_db"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--postgres_port", default="5432")
    parser.add_argument("--postgres_schema", default="public")
    parser.add_argument("--product_name", default="ontos")
    parser.add_argument("--product_version", default="0.0.0")
    args = parser.parse_args(argv)
    if not args.publication_id.strip():
        parser.error("publication_id must be nonempty")
    import_path = _backend_path(args.backend_source_path)

    from databricks.sdk import WorkspaceClient
    from sqlalchemy.orm import sessionmaker
    from src.workflows.compliance_checks.compliance_checks import (
        _initialize_application_config, create_engine_from_params,
        check_schema_revision, _alembic_script_location,
    )

    client = WorkspaceClient(product=args.product_name, product_version=args.product_version)
    _initialize_application_config(client)
    engine = create_engine_from_params(
        ws_client=client, host=args.postgres_host, db=args.postgres_db,
        port=args.postgres_port, schema=args.postgres_schema,
        instance_name=args.lakebase_instance_name,
    )
    try:
        check_schema_revision(engine, _alembic_script_location(import_path))
        with sessionmaker(bind=engine, autocommit=False, autoflush=False)() as db:
            # execute_queued owns transaction/checkpoint commits. An outer commit
            # here could hide a manager persistence failure after a remote write.
            result = execute(db, args.publication_id, client)
            status = result.get("status") if isinstance(result, dict) else getattr(result, "status", None)
            if status != "succeeded":
                raise RuntimeError("Publication did not complete; inspect durable publication progress")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
