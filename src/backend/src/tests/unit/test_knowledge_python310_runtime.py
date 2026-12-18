"""Actual Python 3.10 packaged-runtime regression, executable without pytest.

Prepare a clean venv with ONLY knowledge_page_sync.yaml dependencies, then run:
  <venv>/bin/python -I <this file> --source-root <checkout>

Pytest uses ONTOS_PY310_PYTHON when set, otherwise the explicit local acceptance
venv path. Missing prerequisites skip; a present incompatible runtime fails.
No simulated interpreter version, replaced modules, mocks, credentials or API
calls. Local SQLite/helper acceptance does not establish FEVM/SP execution.
"""

import argparse
import asyncio
import importlib
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace


def _probe(archive, entry):
    assert sys.version_info[:2] == (3, 10), sys.version
    namespace = runpy.run_path(entry, run_name="knowledge_packaged_runtime")
    root = Path(namespace["_backend_path"](archive)).resolve()
    try:
        names = [
            "src.controller.knowledge_publications_manager",
            "src.common.knowledge_execution",
            "src.common.knowledge_policy",
            "src.common.knowledge_sources",
            "src.common.knowledge_targets",
            "src.common.knowledge_adoption",
            "src.common.knowledge_templates",
            "src.common.knowledge_actor",
            "src.common.knowledge_settings",
            "src.controller.authorization_manager",
            "src.controller.settings_manager",
            "src.controller.users_manager",
            "src.controller.assets_manager",
            "src.controller.data_products_manager",
            "src.controller.data_contracts_manager",
            "src.controller.semantic_models_manager",
        ]
        modules = [importlib.import_module(name) for name in names]
        assert all(Path(module.__file__).resolve().is_relative_to(root) for module in modules)
        assert (root / "alembic" / "versions").is_dir()
        # Real application initialization and ORM/service constructors, not just
        # import-time checks. SQLite is local acceptance, never a PostgreSQL claim.
        from databricks.sdk.service.iam import User
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from starlette.requests import Request

        from src.common.config import Settings
        from src.common.database import Base
        from src.common.knowledge_actor import primary_email
        from src.common.knowledge_adoption import AdoptionTarget
        from src.common.knowledge_policy import PublicationPolicy
        from src.common.knowledge_sources import compose_authorized_sources, load_source
        from src.common.knowledge_targets import TargetActorContext
        from src.controller.assets_manager import AssetsManager
        from src.controller.authorization_manager import AuthorizationManager
        from src.controller.data_contracts_manager import DataContractsManager
        from src.controller.data_products_manager import DataProductsManager
        from src.controller.knowledge_publications_manager import KnowledgePublicationsManager
        from src.controller.semantic_models_manager import SemanticModelsManager
        from src.controller.settings_manager import SettingsManager
        from src.controller.users_manager import UsersManager
        from src.db_models.data_domains import DataDomain
        from src.db_models.settings import AppRoleDb
        from src.models.knowledge_publications import PublicationConfig, SourceRef
        from src.models.users import UserInfo

        settings = Settings(
            DATABRICKS_HOST="https://runtime.invalid",
            DATABRICKS_WAREHOUSE_ID="",
            APP_AUDIT_LOG_DIR=tempfile.gettempdir(),
            ENV="TEST",
        )
        engine = create_engine("sqlite://")
        Base.metadata.create_all(engine)
        actor = "runtime-verification@example.invalid"
        with Session(engine) as db:
            managers = {}
            managers["settings_manager"] = SettingsManager(db, settings)
            managers["authorization_manager"] = AuthorizationManager(managers["settings_manager"])
            managers["users_manager"] = UsersManager()
            managers["assets_manager"] = AssetsManager()
            managers["data_products_manager"] = DataProductsManager(db)
            managers["data_contracts_manager"] = DataContractsManager(root / "src" / "data")
            managers["semantic_models_manager"] = SemanticModelsManager(db)
            managers["publication_manager"] = KnowledgePublicationsManager(db, actor)
            managers["publication_policy"] = PublicationPolicy(db)
            TargetActorContext(actor=actor)
            AdoptionTarget(
                source={"entity_type": "asset", "entity_id": "runtime-id"}, field="description"
            )
            assert primary_email(User(user_name=actor)) == actor
            db.add(
                AppRoleDb(
                    name="Runtime verification role",
                    assigned_users=json.dumps([actor]),
                    feature_permissions=json.dumps({"data-domains": "Read-only"}),
                    home_sections='["DISCOVERY"]',
                )
            )
            domain = DataDomain(name="Runtime verification", created_by=actor)
            db.add(domain)
            db.flush()
            request = Request(
                {
                    "type": "http",
                    "headers": [],
                    "app": SimpleNamespace(state=SimpleNamespace(**managers)),
                }
            )
            user = UserInfo(
                email=actor, username=actor, user="Runtime verification", ip=None, groups=[]
            )
            snapshot = asyncio.run(
                load_source(
                    request, db, user, SourceRef(entity_type="data_domain", entity_id=domain.id)
                )
            )
            assert snapshot.name == "Runtime verification" and snapshot.version
            config = PublicationConfig.model_validate(
                {
                    "destination": {
                        "account_id": "00000000-0000-4000-8000-000000000001",
                        "domain": "domains/00000000-0000-4000-8000-000000000002",
                    },
                    "sources": [{"entity_type": "data_domain", "entity_id": domain.id}],
                    "fields": {"display_name": {"value": "Runtime verification"}},
                }
            )
            plan = asyncio.run(compose_authorized_sources(request, db, user, config))
            assert plan["source_versions"][config.sources[0].key] == snapshot.version
            assert plan["page"]["display_name"] == "Runtime verification" and plan["plan_hash"]
            # Policy's actual empty-policy query and the runner's real batch parser.
            managers["publication_policy"].fingerprint("create", "domains/runtime-local")
            assert namespace["publication_ids"](batch='["durable-id"]') == ["durable-id"]
        engine.dispose()
        print(
            json.dumps(
                {
                    "python": sys.version.split()[0],
                    "packaged_imports": len(names),
                    "instantiated_helpers": len(managers),
                    "authorized_source_loaded": True,
                    "authorized_plan_composed": True,
                    "scope": "local-only; FEVM/SP execution unverified",
                },
                sort_keys=True,
            )
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)


def verify(source_root):
    assert sys.version_info[:2] == (3, 10), sys.version
    source_root = Path(source_root).resolve()
    sys.path.insert(0, str(source_root / "src" / "backend"))
    from src.utils.workspace_deployer import WorkspaceDeployer

    with tempfile.TemporaryDirectory(prefix="ontos-py310-package-") as directory:
        folder = Path(directory)
        archive = folder / "backend_src.zip"
        archive.write_bytes(
            WorkspaceDeployer._build_python_package_archive(source_root / "src/backend/src")
        )
        entry = folder / "knowledge_page_sync.py"
        shutil.copyfile(
            source_root / "src/backend/src/workflows/knowledge_page_sync/knowledge_page_sync.py",
            entry,
        )
        env = {
            key: value
            for key, value in os.environ.items()
            if key
            not in {
                "PYTHONPATH",
                "DATABRICKS_TOKEN",
                "DATABRICKS_CLIENT_SECRET",
                "DATABRICKS_CONFIG_PROFILE",
            }
        }
        env.update(
            DATABRICKS_HOST="https://runtime.invalid",
            DATABRICKS_WAREHOUSE_ID="",
            APP_AUDIT_LOG_DIR=tempfile.gettempdir(),
            TESTING="true",
            SKIP_STARTUP_TASKS="true",
        )
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                str(Path(__file__).resolve()),
                "--probe",
                str(archive),
                str(entry),
            ],
            cwd=folder,
            env=env,
            text=True,
            capture_output=True,
            timeout=90,
        )
        print(result.stdout, end="")
        print(result.stderr, end="", file=sys.stderr)
        return result.returncode


def test_real_python310_declared_runtime():
    import pytest

    runtime = Path(os.environ.get("ONTOS_PY310_PYTHON", "/tmp/ontos-913-runtime-py310/bin/python"))
    if not runtime.is_file():
        pytest.skip("Prepare a real Python 3.10 venv containing only the job YAML dependencies")
    root = Path(os.environ.get("ONTOS_PY310_SOURCE_ROOT", Path(__file__).resolve().parents[5]))
    result = subprocess.run(
        [str(runtime), "-I", str(Path(__file__).resolve()), "--source-root", str(root)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout[-5000:] + result.stderr[-5000:]
    assert '"authorized_source_loaded": true' in result.stdout


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root")
    parser.add_argument("--probe", nargs=2, metavar=("ARCHIVE", "ENTRY"))
    args = parser.parse_args()
    if args.probe:
        _probe(*args.probe)
    elif args.source_root:
        raise SystemExit(verify(args.source_root))
    else:
        parser.error("Provide --source-root or --probe")
