"""Metadata and cost routes authorize each entity kind with the feature that owns it.

Regression (review of #1092): every metadata and cost route checked ``data-domains``,
so write access to domains allowed notes, links, documents and cost items on data
products, contracts and policies. Assets have their own rules (#1342), covered by
``tests/integration/test_asset_metadata_access.py``.
"""
import uuid
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException as StarletteHTTPException

from src.common.api_errors import coded_http_exception_handler
from src.common.authorization import get_user_details_from_sdk
from src.common.config import get_settings
from src.common.dependencies import get_current_user_details_for_audit, get_db
from src.common.features import ACCESS_LEVEL_ORDER, FeatureAccessLevel
from src.common.manager_dependencies import (
    get_audit_manager,
    get_auth_manager,
    get_costs_manager,
    get_metadata_manager,
)
from src.common.workspace_client import get_workspace_client
from src.controller.costs_manager import CostsManager
from src.controller.metadata_manager import (
    SHARED_ENTITY_ID,
    MetadataManager,
    SharedScopeNotAllowedError,
)
from src.models.costs import CostItem, CostItemCreate
from src.models.metadata import (
    METADATA_ENTITY_FEATURES,
    Document,
    DocumentCreate,
    LinkCreate,
    MetadataAttachment,
    MetadataAttachmentCreate,
    RichText,
    RichTextCreate,
)
from src.models.users import UserInfo
from src.routes import costs_routes, metadata_routes
from src.routes.business_lineage_routes import contracts_feature_admin

RW = FeatureAccessLevel.READ_WRITE


class _FakeAuthManager:
    def __init__(self, permissions):
        self._permissions = permissions

    def get_user_effective_permissions(self, groups, team_role_override, user_email=None, user_username=None):
        return self._permissions

    def has_permission(self, permissions, feature, level):
        held = permissions.get(feature, FeatureAccessLevel.NONE)
        return ACCESS_LEVEL_ORDER[held] >= ACCESS_LEVEL_ORDER[level]


def _rich_text(entity_type="data_product"):
    now = datetime.utcnow()
    return RichText(
        id=uuid.uuid4(), entity_id="e1", entity_type=entity_type, title="t",
        content_markdown="c", created_at=now, updated_at=now,
    )


def _cost_item(entity_type="data_contract"):
    now = datetime.utcnow()
    return CostItem(
        id=uuid.uuid4(), entity_id="e1", entity_type=entity_type, cost_center="STORAGE",
        amount_cents=100, currency="USD", start_month="2026-10-01", created_at=now, updated_at=now,
    )


def _attachment():
    return MetadataAttachment(
        id=uuid.uuid4(), entity_id="e1", entity_type="data_product", asset_type="rich_text",
        asset_id=str(uuid.uuid4()), created_at=datetime.utcnow(),
    )


@pytest.fixture
def metadata_manager():
    return MagicMock()


@pytest.fixture
def costs_manager():
    return MagicMock()


@pytest.fixture
def make_client(metadata_manager, costs_manager):
    def _make(permissions):
        app = FastAPI()
        app.include_router(metadata_routes.router)
        app.include_router(costs_routes.router)
        app.state.teams_manager = None
        app.state.settings_manager = None
        # The access checks read these from app.state, not through dependencies.
        app.state.metadata_manager = metadata_manager
        app.state.authorization_manager = _FakeAuthManager(permissions)
        user = UserInfo(email="u@example.com", username="u", user="U", ip="127.0.0.1", groups=["g"])

        async def _user():
            return user

        def _db():
            yield MagicMock()

        app.dependency_overrides[get_user_details_from_sdk] = _user
        app.dependency_overrides[get_current_user_details_for_audit] = _user
        app.dependency_overrides[get_auth_manager] = lambda: _FakeAuthManager(permissions)
        app.dependency_overrides[get_db] = _db
        app.dependency_overrides[get_audit_manager] = lambda: MagicMock()
        app.dependency_overrides[get_metadata_manager] = lambda: metadata_manager
        app.dependency_overrides[get_costs_manager] = lambda: costs_manager
        app.dependency_overrides[contracts_feature_admin] = lambda: False
        app.dependency_overrides[get_settings] = lambda: MagicMock()
        app.dependency_overrides[get_workspace_client] = lambda: MagicMock()
        app.add_exception_handler(StarletteHTTPException, coded_http_exception_handler)
        return TestClient(app)
    return _make


def _note(entity_type="data_product"):
    return {"entity_id": "e1", "entity_type": entity_type, "title": "t", "content_markdown": "c"}


class TestEntityRoutes:
    def test_domain_write_access_does_not_allow_notes_on_products(self, make_client, metadata_manager):
        client = make_client({"data-domains": RW})

        resp = client.post("/api/entities/data_product/rich-texts?entity_id=e1", json=_note())

        assert resp.status_code == 403
        metadata_manager.create_rich_text.assert_not_called()

    def test_product_write_access_allows_notes_on_products(self, make_client, metadata_manager):
        metadata_manager.create_rich_text.return_value = _rich_text()
        client = make_client({"data-products": RW})

        resp = client.post("/api/entities/data_product/rich-texts?entity_id=e1", json=_note())

        assert resp.status_code == 201
        metadata_manager.create_rich_text.assert_called_once()

    # ``asset`` has the asset rules of #1342 (tests/integration/test_asset_metadata_access.py).
    @pytest.mark.parametrize("entity_type, feature", [
        ("data_product", "data-products"),
        ("data_contract", "data-contracts"),
        ("dataset", "assets"),
        ("concept", "semantic-models"),
        ("collection", "semantic-models"),
        ("compliance_policy", "compliance"),
        ("access_policy", "access-policies"),
        ("access_audience", "access-policies"),
        ("access_asset_collection", "access-policies"),
        ("access_target", "access-policies"),
        ("access_policy_release", "access-policies"),
    ])
    def test_reads_need_the_owning_feature(self, make_client, metadata_manager, entity_type, feature):
        metadata_manager.list_links.return_value = []

        denied = make_client({"data-domains": FeatureAccessLevel.ADMIN})
        assert denied.get(f"/api/entities/{entity_type}/links?entity_id=e1").status_code == 403

        allowed = make_client({feature: FeatureAccessLevel.READ_ONLY})
        assert allowed.get(f"/api/entities/{entity_type}/links?entity_id=e1").status_code == 200

    def test_domains_keep_the_domain_feature(self, make_client, metadata_manager):
        metadata_manager.list_links.return_value = []

        assert make_client({"data-domains": FeatureAccessLevel.READ_ONLY}).get(
            "/api/entities/data_domain/links?entity_id=e1").status_code == 200
        assert make_client({"data-products": FeatureAccessLevel.ADMIN}).get(
            "/api/entities/data_domain/links?entity_id=e1").status_code == 403

    def test_unknown_entity_type_is_rejected(self, make_client):
        client = make_client({"data-domains": FeatureAccessLevel.ADMIN})

        resp = client.get("/api/entities/bogus/rich-texts?entity_id=e1")

        assert resp.status_code == 422
        assert resp.json()["detail"]["code"] == "entity_type_not_supported"


class TestSharedScopeOnEntityRoutes:
    """Library records are served only by /metadata/shared; entity-scoped routes refuse the library's id."""

    def test_is_shared_in_a_note_body_is_left_to_the_manager(self, make_client, metadata_manager):
        # The manager drops the flag (TestRecordLookups): the row stays the entity's.
        metadata_manager.create_rich_text.return_value = _rich_text()
        client = make_client({"data-products": RW})

        resp = client.post("/api/entities/data_product/rich-texts?entity_id=e1", json={**_note(), "is_shared": True})

        assert resp.status_code == 201

    @pytest.mark.parametrize("method, path, kwargs", [
        ("post", "rich-texts", {"json": {**_note(), "entity_id": SHARED_ENTITY_ID}}),
        ("post", "links", {"json": {"entity_id": SHARED_ENTITY_ID, "entity_type": "data_product",
                                    "title": "t", "url": "https://example.com"}}),
        ("post", "documents", {"data": {"title": "t"}, "files": {"file": ("a.txt", b"x", "text/plain")}}),
        ("get", "rich-texts", {}),
        ("get", "links", {}),
        ("get", "documents", {}),
        ("get", "attachments", {}),
        ("get", "metadata/merged", {}),
        ("post", "attachments", {"json": {"asset_type": "rich_text", "asset_id": str(uuid.uuid4())}}),
    ])
    def test_the_shared_entity_id_is_refused(self, make_client, metadata_manager, method, path, kwargs):
        client = make_client({"data-products": RW})

        resp = getattr(client, method)(
            f"/api/entities/data_product/{path}?entity_id={SHARED_ENTITY_ID}", **kwargs,
        )

        assert resp.status_code == 400, resp.text
        assert resp.json()["detail"]["code"] == "shared_scope_not_allowed"
        metadata_manager.create_rich_text.assert_not_called()
        metadata_manager.create_link.assert_not_called()
        metadata_manager.create_document_record.assert_not_called()
        metadata_manager.list_rich_texts.assert_not_called()
        metadata_manager.get_merged_metadata.assert_not_called()
        metadata_manager.attach_shared_asset.assert_not_called()

    def test_merged_metadata_refuses_the_shared_id_as_a_contract(self, make_client, metadata_manager):
        client = make_client({"data-products": FeatureAccessLevel.READ_ONLY, "data-contracts": FeatureAccessLevel.READ_ONLY})

        resp = client.get(
            f"/api/entities/data_product/metadata/merged?entity_id=e1&contract_ids=c1,{SHARED_ENTITY_ID}",
        )

        assert resp.status_code == 400
        assert resp.json()["detail"]["code"] == "shared_scope_not_allowed"
        metadata_manager.get_merged_metadata.assert_not_called()


class TestRecordRoutes:
    def test_update_checks_the_records_entity_feature(self, make_client, metadata_manager):
        record_id = str(uuid.uuid4())
        metadata_manager.get_row_owner.return_value = ("data_contract", "c1")
        client = make_client({"data-domains": RW})

        resp = client.put(f"/api/rich-texts/{record_id}", json={"title": "x"})

        assert resp.status_code == 403
        assert metadata_manager.get_row_owner.call_args.kwargs == {"kind": "rich_text", "id": record_id}
        metadata_manager.update_rich_text.assert_not_called()

    def test_delete_with_the_owning_feature_goes_through(self, make_client, metadata_manager):
        metadata_manager.get_row_owner.return_value = ("compliance_policy", "p1")
        metadata_manager.delete_link.return_value = True
        client = make_client({"compliance": RW})

        assert client.delete(f"/api/links/{uuid.uuid4()}").status_code == 204
        metadata_manager.delete_link.assert_called_once()

    def test_missing_record_is_404(self, make_client, metadata_manager):
        metadata_manager.get_row_owner.return_value = None
        metadata_manager.get_document.return_value = None
        client = make_client({"data-domains": FeatureAccessLevel.ADMIN})

        resp = client.get(f"/api/documents/{uuid.uuid4()}")

        assert resp.status_code == 404
        assert resp.json()["detail"] == "Document not found"

    def test_shared_records_are_authorized_by_the_library_feature(self, make_client, metadata_manager):
        # A shared note created from a product page keeps entity_type data_product.
        metadata_manager.get_row_owner.return_value = ("data_product", SHARED_ENTITY_ID)
        metadata_manager.delete_rich_text.return_value = True

        assert make_client({"data-products": RW}).delete(f"/api/rich-texts/{uuid.uuid4()}").status_code == 403
        assert make_client({"data-domains": RW}).delete(f"/api/rich-texts/{uuid.uuid4()}").status_code == 204

    def test_attaching_another_kinds_row_needs_read_access_to_it(self, make_client, metadata_manager):
        # The attached row is returned in the target's merged metadata.
        metadata_manager.get_row_owner.return_value = ("data_contract", "c1")
        metadata_manager.attach_shared_asset.return_value = _attachment()
        url = "/api/entities/data_product/attachments?entity_id=e1"
        body = {"asset_type": "rich_text", "asset_id": str(uuid.uuid4())}

        assert make_client({"data-products": RW}).post(url, json=body).status_code == 403
        metadata_manager.attach_shared_asset.assert_not_called()

        resp = make_client({"data-products": RW, "data-contracts": FeatureAccessLevel.READ_ONLY}).post(url, json=body)
        assert resp.status_code == 201, resp.text
        metadata_manager.attach_shared_asset.assert_called_once()

    def test_attaching_a_library_note_needs_library_read_access(self, make_client, metadata_manager):
        metadata_manager.get_row_owner.return_value = ("data_product", SHARED_ENTITY_ID)
        metadata_manager.attach_shared_asset.return_value = _attachment()
        url = "/api/entities/compliance_policy/attachments?entity_id=e1"
        body = {"asset_type": "rich_text", "asset_id": str(uuid.uuid4())}

        assert make_client({"compliance": RW, "data-products": RW}).post(url, json=body).status_code == 403
        metadata_manager.attach_shared_asset.assert_not_called()

        resp = make_client({"compliance": RW, "data-domains": FeatureAccessLevel.READ_ONLY}).post(url, json=body)
        assert resp.status_code == 201, resp.text

    def test_attaching_an_unknown_row_is_404(self, make_client, metadata_manager):
        metadata_manager.get_row_owner.return_value = None

        resp = make_client({"data-products": RW}).post(
            "/api/entities/data_product/attachments?entity_id=e1",
            json={"asset_type": "rich_text", "asset_id": "not-a-uuid"},
        )

        assert resp.status_code == 404
        assert resp.json()["detail"]["code"] == "metadata_row_not_found"
        metadata_manager.attach_shared_asset.assert_not_called()

    def test_domain_writers_can_upload_library_documents(self, make_client, metadata_manager):
        metadata_manager.ensure_volume_path.return_value = "/Volumes/c/s/v"
        metadata_manager.store_document_file.return_value = "/Volumes/c/s/v/uploads/__shared__/a/f.txt"
        metadata_manager.create_shared_document_record.return_value = Document(
            id=uuid.uuid4(), entity_id=SHARED_ENTITY_ID, entity_type="data_domain", title="t",
            original_filename="f.txt", storage_path="/Volumes/c/s/v/uploads/__shared__/a/f.txt",
            is_shared=True, created_at=datetime(2026, 11, 1), updated_at=datetime(2026, 11, 1),
        )

        resp = make_client({"data-domains": RW}).post(
            "/api/metadata/shared/documents",
            data={"title": "t"}, files={"file": ("f.txt", b"x", "text/plain")},
        )

        assert resp.status_code == 201, resp.text
        metadata_manager.create_shared_document_record.assert_called_once()
        metadata_manager.create_document_record.assert_not_called()

    def test_concept_documents_are_stored_under_a_safe_segment(self, make_client, metadata_manager):
        iri = "http://ontos.app/concept/Customer"
        metadata_manager.ensure_volume_path.return_value = "/Volumes/c/s/v"
        metadata_manager.store_document_file.return_value = "/Volumes/c/s/v/x/f.txt"
        metadata_manager.create_document_record.return_value = Document(
            id=uuid.uuid4(), entity_id=iri, entity_type="concept", title="t",
            original_filename="f.txt", storage_path="/Volumes/c/s/v/x/f.txt",
            created_at=datetime(2026, 11, 1), updated_at=datetime(2026, 11, 1),
        )

        resp = make_client({"semantic-models": RW}).post(
            "/api/entities/concept/documents", params={"entity_id": iri},
            data={"title": "t"}, files={"file": ("f.txt", b"x", "text/plain")},
        )

        assert resp.status_code == 201, resp.text
        base_dir = metadata_manager.store_document_file.call_args.kwargs["base_dir"]
        assert base_dir == f"uploads/concept/{metadata_routes._storage_segment(iri)}"

    def test_shared_library_keeps_the_domain_feature(self, make_client, metadata_manager):
        metadata_manager.list_shared_assets.return_value = SimpleNamespace(
            rich_texts=[], links=[], documents=[], total_count=0,
        )
        assert make_client({"data-products": RW}).get("/api/metadata/shared").status_code == 403


class TestCostRoutes:
    def test_domain_write_access_does_not_allow_costs_on_products(self, make_client, costs_manager):
        client = make_client({"data-domains": RW})
        payload = {
            "entity_id": "e1", "entity_type": "data_product", "cost_center": "STORAGE",
            "amount_cents": 100, "currency": "USD", "start_month": "2026-10-01",
        }

        resp = client.post("/api/entities/data_product/e1/cost-items", json=payload)

        assert resp.status_code == 403
        costs_manager.create.assert_not_called()

    def test_a_kind_without_a_costs_panel_is_refused(self, make_client, costs_manager):
        resp = make_client({"semantic-models": RW}).get("/api/entities/concept/e1/cost-items")

        assert resp.status_code == 422
        assert resp.json()["detail"]["code"] == "entity_type_not_supported"

    def test_cost_item_update_checks_its_entity_feature(self, make_client, costs_manager):
        costs_manager.get_owner.return_value = ("data_contract", "c1")
        costs_manager.update.return_value = _cost_item("data_contract")

        assert make_client({"data-domains": RW}).put(
            f"/api/cost-items/{uuid.uuid4()}", json={"title": "x"},
        ).status_code == 403
        assert make_client({"data-contracts": RW}).put(
            f"/api/cost-items/{uuid.uuid4()}", json={"title": "x"},
        ).status_code == 200

    def test_missing_cost_item_is_404(self, make_client, costs_manager):
        costs_manager.get_owner.return_value = None
        costs_manager.delete.return_value = False

        assert make_client({"data-domains": RW}).delete(f"/api/cost-items/{uuid.uuid4()}").status_code == 404


def test_every_metadata_kind_maps_to_a_known_feature():
    from src.common.features import APP_FEATURES

    assert set(METADATA_ENTITY_FEATURES.values()) <= set(APP_FEATURES)


class TestRecordLookups:
    """The id-addressed routes authorize by these lookups, so check them on a real session."""

    def test_metadata_records_report_their_entity_kind(self, db_session):
        manager = MetadataManager()
        note = manager.create_rich_text(
            db_session, data=RichTextCreate(entity_id="p1", entity_type="data_product", title="t", content_markdown="c"),
            user_email="u@example.com",
        )
        link = manager.create_link(
            db_session, data=LinkCreate(entity_id="a1", entity_type="asset", title="t", url="https://example.com"),
            user_email="u@example.com",
        )
        doc = manager.create_document_record(
            db_session, data=DocumentCreate(entity_id="c1", entity_type="concept", title="t"),
            filename="f.txt", content_type="text/plain", size_bytes=1, storage_path="/x/f.txt",
            user_email="u@example.com",
        )

        assert manager.get_row_owner(db_session, kind="rich_text", id=note.id) == ("data_product", "p1")
        assert manager.get_row_owner(db_session, kind="link", id=link.id) == ("asset", "a1")
        assert manager.get_row_owner(db_session, kind="document", id=doc.id) == ("concept", "c1")
        # A record of another kind with the same id space is not found under the wrong kind.
        assert manager.get_row_owner(db_session, kind="link", id=note.id) is None
        assert manager.get_row_owner(db_session, kind="rich_text", id=uuid.uuid4()) is None

    def test_shared_records_are_owned_by_the_library(self, db_session):
        manager = MetadataManager()
        shared = manager.create_shared_rich_text(
            db_session, data=RichTextCreate(entity_id="p1", entity_type="data_product", title="t", content_markdown="c"),
            user_email="u@example.com",
        )

        # The access checks authorize a row by this owner: __shared__ means the library.
        assert manager.get_row_owner(db_session, kind="rich_text", id=shared.id) == ("data_product", SHARED_ENTITY_ID)
        attached = manager.attach_shared_asset(
            db_session, entity_type="data_product", entity_id="p2",
            data=MetadataAttachmentCreate(asset_type="rich_text", asset_id=str(shared.id)), user_email="u@example.com",
        )
        assert attached.asset_id == str(shared.id)

    def test_shared_document_records_are_library_records(self, db_session):
        manager = MetadataManager()
        doc = manager.create_shared_document_record(
            db_session, data=DocumentCreate(entity_id="p1", entity_type="data_domain", title="t"),
            filename="f.txt", content_type="text/plain", size_bytes=1, storage_path="/x/f.txt",
            user_email="u@example.com",
        )

        assert doc.entity_id == SHARED_ENTITY_ID
        assert doc.is_shared is True
        with pytest.raises(SharedScopeNotAllowedError):
            manager.create_document_record(
                db_session, data=DocumentCreate(entity_id=SHARED_ENTITY_ID, entity_type="data_domain", title="t", is_shared=True),
                filename="f.txt", content_type="text/plain", size_bytes=1, storage_path="/x/f.txt",
                user_email="u@example.com",
            )

    def test_manager_refuses_shared_scope_on_entity_creates(self, db_session):
        manager = MetadataManager()
        # The flag is dropped: the row stays the entity's (#1342).
        note = manager.create_rich_text(
            db_session,
            data=RichTextCreate(entity_id="p1", entity_type="data_product", title="t", content_markdown="c", is_shared=True),
            user_email="u@example.com",
        )
        assert note.is_shared is False
        with pytest.raises(SharedScopeNotAllowedError):
            manager.create_rich_text(
                db_session,
                data=RichTextCreate(entity_id=SHARED_ENTITY_ID, entity_type="data_product", title="t", content_markdown="c"),
                user_email="u@example.com",
            )
        with pytest.raises(SharedScopeNotAllowedError):
            manager.create_link(
                db_session,
                data=LinkCreate(entity_id=SHARED_ENTITY_ID, entity_type="data_product", title="t", url="https://example.com"),
                user_email="u@example.com",
            )

    def test_shared_records_are_not_listed_under_an_entity_kind(self, db_session):
        manager = MetadataManager()
        manager.create_shared_rich_text(
            db_session,
            data=RichTextCreate(entity_id="p1", entity_type="data_contract", title="t", content_markdown="c", inheritable=True),
            user_email="u@example.com",
        )

        assert manager.list_rich_texts(db_session, entity_type="data_contract", entity_id=SHARED_ENTITY_ID) == []
        merged = manager.get_merged_metadata(
            db_session, entity_type="data_product", entity_id=SHARED_ENTITY_ID, contract_ids=["c1", SHARED_ENTITY_ID],
        )
        assert merged.rich_texts == []
        merged_contract = manager.get_merged_metadata(
            db_session, entity_type="data_product", entity_id="p9", contract_ids=[SHARED_ENTITY_ID],
        )
        assert merged_contract.rich_texts == []

    def test_cost_items_report_their_entity_kind(self, db_session):
        manager = CostsManager()
        item = manager.create(
            db_session,
            data=CostItemCreate(entity_id="c1", entity_type="data_contract", cost_center="STORAGE",
                                amount_cents=100, currency="USD", start_month="2026-10-01"),
            user_email="u@example.com",
        )

        assert manager.get_owner(db_session, id=item.id) == ("data_contract", "c1")
        assert manager.get_owner(db_session, id=uuid.uuid4()) is None


@pytest.mark.parametrize("entity_id, expected_safe", [
    ("e1b2", True),
    ("http://ontos.app/concept/Customer", False),
    ("urn:glossary:child", True),
])
def test_document_storage_segment(entity_id, expected_safe):
    segment = metadata_routes._storage_segment(entity_id)

    assert "/" not in segment and ".." not in segment
    assert (segment == entity_id) is expected_safe
    assert metadata_routes._storage_segment(entity_id) == segment  # stable for later uploads


# #1887: the per-kind gate. The main symptom (compliance users refused on policy
# panels, data-domains writers adding notes to policies) was already fixed by #1092;
# these pin it, per kind and for the compliance personas.
PER_KIND_TYPES = sorted(t for t in METADATA_ENTITY_FEATURES if t != 'asset')


class TestPerKindGating:
    @pytest.mark.parametrize("entity_type", PER_KIND_TYPES)
    def test_writes_need_the_kinds_own_read_write_feature(self, make_client, metadata_manager, entity_type):
        feature = METADATA_ENTITY_FEATURES[entity_type]
        metadata_manager.create_rich_text.return_value = _rich_text(entity_type)
        url = f"/api/entities/{entity_type}/rich-texts?entity_id=e1"

        assert make_client({feature: RW}).post(url, json=_note(entity_type)).status_code == 201
        assert make_client({feature: FeatureAccessLevel.READ_ONLY}).post(
            url, json=_note(entity_type)).status_code == 403
        if feature != 'data-domains':
            # Data-domains write access alone never writes another kind's metadata
            assert make_client({"data-domains": RW}).post(url, json=_note(entity_type)).status_code == 403

    @pytest.mark.parametrize("entity_type", PER_KIND_TYPES)
    def test_reads_need_the_kinds_own_feature(self, make_client, metadata_manager, entity_type):
        feature = METADATA_ENTITY_FEATURES[entity_type]
        metadata_manager.list_rich_texts.return_value = []
        url = f"/api/entities/{entity_type}/rich-texts?entity_id=e1"

        assert make_client({feature: FeatureAccessLevel.READ_ONLY}).get(url).status_code == 200
        if feature != 'data-domains':
            assert make_client({"data-domains": FeatureAccessLevel.ADMIN}).get(url).status_code == 403

    def test_security_officer_with_compliance_only_reads_and_writes_policy_notes(
        self, make_client, metadata_manager,
    ):
        metadata_manager.list_rich_texts.return_value = []
        metadata_manager.create_rich_text.return_value = _rich_text('compliance_policy')
        client = make_client({"compliance": RW})
        url = "/api/entities/compliance_policy/rich-texts?entity_id=e1"

        assert client.get(url).status_code == 200
        assert client.post(url, json=_note('compliance_policy')).status_code == 201

    def test_steward_with_domains_write_and_compliance_read_cannot_write_policy_notes(
        self, make_client, metadata_manager,
    ):
        metadata_manager.list_rich_texts.return_value = []
        client = make_client({"data-domains": RW, "compliance": FeatureAccessLevel.READ_ONLY})
        url = "/api/entities/compliance_policy/rich-texts?entity_id=e1"

        assert client.get(url).status_code == 200
        assert client.post(url, json=_note('compliance_policy')).status_code == 403
        metadata_manager.create_rich_text.assert_not_called()

    def test_consumer_cannot_read_or_write_policy_notes(self, make_client, metadata_manager):
        client = make_client({"data-domains": FeatureAccessLevel.READ_ONLY})
        url = "/api/entities/compliance_policy/rich-texts?entity_id=e1"

        assert client.get(url).status_code == 403
        assert client.post(url, json=_note('compliance_policy')).status_code == 403
        metadata_manager.create_rich_text.assert_not_called()
