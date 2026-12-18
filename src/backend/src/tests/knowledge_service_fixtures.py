"""Service-mode acceptance fixtures: only external Databricks transports doubled.

Import service_context explicitly into integration tests to register the fixture.
The job's savepoint prevents a refused execution's rollback from ending the API
fixture's outer transaction and erasing its setup (SQLAlchemy join semantics).
"""

import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
import requests
from sqlalchemy.orm import Session

from src.app import app
from src.common import knowledge_execution, workspace_client
from src.common.features import FeatureAccessLevel
from src.db_models.assets import AssetDb, AssetTypeDb
from src.db_models.settings import AppRoleDb
from src.db_models.workflow_configurations import WorkflowConfigurationDb
from src.repositories.workflow_installations_repository import workflow_installation_repo

BASE = "/api/knowledge-publications"
ACCOUNT = "998020d2-ef6f-4f43-abd7-781f4c3da4cb"
DOMAIN = "domains/system-general-domain-" + ACCOUNT
CLIENT_ID = "8dc11588-175c-427d-b93f-f24f95a608ba"
HOST = "https://dbc-service-acceptance.cloud.databricks.com"
WORKSPACE_ID = "789"
SUBJECT_ID = "123"
WRITER_ID = "456"
ROLE = "Limited direct publication acceptance"


class ServiceTransport:
    def __init__(self, *, account=ACCOUNT):
        self.pages = {}
        self.extra_page_fields = {}
        self.request_ids = {}
        self.writes = []
        self.reads = []
        self.page_calls = []
        self.attestations = []
        self.public_requests = []
        self.metadata = {
            "account_id": account,
            "workspace_id": WORKSPACE_ID,
            "cloud_provider": "aws",
        }
        self.writer = {
            "id": WRITER_ID,
            "applicationId": CLIENT_ID,
            "active": True,
            "X-Databricks-Org-Id": WORKSPACE_ID,
        }

    def sdk_do(self, method, path, **kwargs):
        if (method, path) == ("GET", "/api/2.0/preview/scim/v2/Me"):
            assert kwargs["response_headers"] == ["X-Databricks-Org-Id"]
            self.attestations.append(deepcopy(self.writer))
            return deepcopy(self.writer)
        prefix = "/api/2.0/knowledge/"
        assert path.startswith(prefix), (method, path)
        resource = path[len(prefix) :]
        if (method, resource) == ("POST", "pages"):
            self.page_calls.append((method, resource))
            request_id = kwargs["query"]["request_id"]
            self.writes.append((method, resource, request_id))
            name = self.request_ids.setdefault(request_id, "pages/" + str(uuid4()))
            self.pages.setdefault(
                name, {**deepcopy(kwargs["body"]), **deepcopy(self.extra_page_fields), "name": name}
            )
            return deepcopy(self.pages[name])
        if method == "GET" and resource in self.pages:
            self.page_calls.append((method, resource))
            self.reads.append(resource)
            return deepcopy(self.pages[resource])
        raise AssertionError((method, path, kwargs))

    def send(self, session, prepared, **kwargs):
        assert kwargs["allow_redirects"] is False
        assert kwargs["verify"] is True
        response = requests.Response()
        response.status_code = 200
        response.url = prepared.url
        response.headers["Content-Type"] = "application/json"
        if prepared.method == "GET":
            assert prepared.url == HOST + "/.well-known/databricks-config"
            assert "Authorization" not in prepared.headers
            assert session.trust_env is False
            self.public_requests.append(prepared.url)
            payload = self.metadata
        else:
            assert prepared.method == "PATCH"
            assert prepared.headers["Authorization"] == "Bearer synthetic-service-transport"
            resource = urlsplit(prepared.url).path.removeprefix("/api/2.0/knowledge/")
            assert resource in self.pages
            patch = json.loads(prepared.body)
            self.writes.append(("PATCH", resource, deepcopy(patch)))
            self.page_calls.append(("PATCH", resource))
            self.pages[resource].update(patch)
            payload = self.pages[resource]
        response._content = json.dumps(payload).encode()
        response._content_consumed = True
        return response


def config_for(ctx):
    return {
        "destination": {"account_id": ACCOUNT, "domain": DOMAIN},
        "sources": [{"entity_type": "asset", "entity_id": ctx.asset_id}],
        "fields": {
            "display_name": {"value": "Reviewed service publication"},
            "description": {"source": f"asset:{ctx.asset_id}.description"},
        },
        "delivery_modes": ["direct"],
    }


def create_confirm(ctx, config=None, *, updating=False):
    created = ctx.client.post(BASE + "/publications", json=config or config_for(ctx))
    assert created.status_code == 201, created.text
    return confirm(ctx, created.json(), updating=updating)


def confirm(ctx, record, *, updating=False):
    response = ctx.client.post(
        f"{BASE}/publications/{record['id']}/confirm",
        json={
            "plan_hash": record["plan"]["plan_hash"],
            "acknowledge_audience": True,
            "reviewed_llm": True,
            "acknowledge_nonatomic_update": updating,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def queue(ctx, record):
    response = ctx.client.post(
        f"{BASE}/publications/{record['id']}/queue", json={"plan_hash": record["plan"]["plan_hash"]}
    )
    assert response.status_code == 200, response.text
    return response.json()


def execute(ctx, record):
    with Session(bind=ctx.db.get_bind(), join_transaction_mode="create_savepoint") as job_db:
        result = knowledge_execution.execute_queued(job_db, record["id"], ctx.sp)
    ctx.db.expire_all()
    return result


def change_policy(ctx, **updates):
    row = ctx.db.query(WorkflowConfigurationDb).filter_by(workflow_id="knowledge_page_sync").one()
    value = json.loads(row.configuration)
    value.update(updates)
    row.configuration = json.dumps(value)
    ctx.db.commit()


def install_service_support(db, client, sp, user, monkeypatch, account, domain):
    """Install explicit local DB authority and external transport doubles only.

    No source is created and no application policy/manager is replaced. Call
    inside monkeypatch.context() so transport patches end before app reset.
    Existing saved concurrency/read/adoption choices are retained.
    """
    user.username = user.username if user.username != "test_user" else user.email
    policy = {
        "knowledge_enabled": True,
        "knowledge_account_id": account,
        "knowledge_allowed_domains": [domain],
        "knowledge_allow_nonatomic_updates": False,
        "knowledge_authorization_mode": "publisher_service",
        "knowledge_publisher_principal_id": WRITER_ID,
        "knowledge_publisher_client_id": CLIENT_ID,
        "knowledge_workspace_id": WORKSPACE_ID,
        "knowledge_workspace_host": HOST,
        "knowledge_sync_managers": [
            {"subject_id": SUBJECT_ID, "user_name": user.username, "email": user.email}
        ],
        "knowledge_service_reads": True,
        "knowledge_service_adoption": False,
    }
    row = (
        db.query(WorkflowConfigurationDb).filter_by(workflow_id="knowledge_page_sync").one_or_none()
    )
    existing = json.loads(row.configuration) if row else {}
    policy = {
        **policy,
        **existing,
        "knowledge_account_id": account,
        "knowledge_allowed_domains": [domain],
    }
    if row is None:
        row = WorkflowConfigurationDb(workflow_id="knowledge_page_sync")
        db.add(row)
    row.configuration = json.dumps(policy)
    role = AppRoleDb(
        name=ROLE,
        assigned_groups="[]",
        assigned_users=json.dumps([user.username]),
        feature_permissions=json.dumps(
            {
                "knowledge-publisher": FeatureAccessLevel.READ_WRITE.value,
                "assets": FeatureAccessLevel.READ_WRITE.value,
                "data-domains": FeatureAccessLevel.READ_ONLY.value,
            }
        ),
        is_admin=False,
    )
    db.add(role)
    db.flush()
    transport = ServiceTransport(account=account)
    sp.config.host = HOST
    sp.config.http_timeout_seconds = 5
    sp.config.authenticate.return_value = {"Authorization": "Bearer synthetic-service-transport"}
    sp.api_client.do.side_effect = transport.sdk_do
    for method in (sp.users.list, sp.users.get, sp.current_user.me):
        method.reset_mock()
        method.side_effect = AssertionError("Service authority must not query the user directory")
    obo = SimpleNamespace(
        current_user=SimpleNamespace(
            me=Mock(
                return_value=SimpleNamespace(
                    id=SUBJECT_ID,
                    user_name=user.username,
                    active=True,
                    emails=[SimpleNamespace(value=user.email, primary=True)],
                )
            )
        )
    )
    monkeypatch.setattr(workspace_client, "get_obo_workspace_client", lambda request: obo)

    def send(session, prepared, **kwargs):
        return transport.send(session, prepared, **kwargs)

    monkeypatch.setattr(requests.Session, "send", send)
    jobs = Mock()
    jobs.run_job.return_value = 42
    monkeypatch.setattr(app.state, "jobs_manager", jobs)
    monkeypatch.setattr(
        workflow_installation_repo,
        "get_by_workflow_id",
        lambda **kwargs: SimpleNamespace(job_id="42"),
    )
    client.headers["x-forwarded-access-token"] = "synthetic-user-session"
    return SimpleNamespace(
        db=db,
        client=client,
        sp=sp,
        user=user,
        obo=obo,
        remote=transport,
        jobs=jobs,
        service_role=role,
    )


@pytest.fixture
def service_context(client, db_session, mock_workspace_client, mock_test_user, monkeypatch):
    user = mock_test_user
    user.username = "publication.upn@example.org"
    user.email = "publication.primary@example.org"
    assert user.groups == ["test_admins"]
    with monkeypatch.context() as scoped:
        support = install_service_support(
            db_session, client, mock_workspace_client, user, scoped, ACCOUNT, DOMAIN
        )
        change_policy(support, knowledge_allow_nonatomic_updates=True)
        kind = AssetTypeDb(name="Service publication source " + str(uuid4()), status="active")
        db_session.add(kind)
        db_session.flush()
        asset = AssetDb(
            name="Governed service source",
            description="Reviewed governed source text",
            asset_type_id=kind.id,
            status="active",
            created_by=user.email,
        )
        db_session.add(asset)
        db_session.commit()
        support.transport = support.remote
        support.asset_id = str(asset.id)
        yield support
