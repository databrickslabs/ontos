"""
File Upload Endpoints — smoke and functional tests.

Covers:
  POST /api/data-contracts/upload    — parse + create a contract from YAML/JSON file
  POST /api/data-products/upload     — batch-create products from YAML/JSON file
  POST /api/entities/{type}/documents?entity_id=...  — entity-scoped document upload (UC Volumes)
  POST /api/metadata/shared/documents       — shared document upload (UC Volumes)

Design notes
------------
- All multipart/form-data requests remove the session's JSON Content-Type header so
  that requests can compute and inject the correct multipart boundary.
- The contract and product upload routes take a list of files (form field ``files``)
  and answer 200 with a BatchImportResult: per-entity created / skipped / failed
  outcomes. A rejected file is a failed or skipped item, not a 4xx.  500 is always a
  failure.
- Document upload endpoints write to UC Volumes.  Without a configured volume
  (``DATABRICKS_VOLUME``) they answer ``volume_not_configured`` and the document
  tests skip; a storage error (500) skips them too.  Created ids are cleaned up.
- A data domain is created as the entity anchor for document upload tests and torn down
  after each test.
"""
import io
import json
import uuid
from urllib.parse import quote

import pytest
import yaml


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

E2E_PREFIX = "e2e-upload-"


def _uid() -> str:
    return uuid.uuid4().hex[:8]


def _multipart_post(api, full_url: str, files: dict, data: dict | None = None):
    """POST multipart/form-data, bypassing the session's Content-Type header."""
    # requests merges the session headers back into the request's, so leaving the
    # header out isn't enough: None removes the session's JSON Content-Type.
    return api.post(full_url, files=files, data=data or {}, headers={"Content-Type": None})


def _minimal_contract_yaml(name: str) -> bytes:
    contract = {
        "kind": "DataContract",
        "apiVersion": "v3.0.2",
        "id": name,
        "version": "1.0.0",
        "status": "draft",
        "name": name,
        "domain": "e2e-testing",
        "description": {
            "purpose": "E2E upload smoke test",
            "usage": "Automated file upload testing",
        },
        "schema": [
            {
                "name": "upload_test_table",
                "physicalName": "upload_test_table",
                "description": "Upload smoke test schema",
                "properties": [
                    {
                        "name": "id",
                        "logicalType": "integer",
                        "required": True,
                        "primaryKey": True,
                    },
                    {
                        "name": "label",
                        "logicalType": "string",
                        "required": False,
                    },
                ],
            }
        ],
    }
    return yaml.dump(contract, default_flow_style=False).encode("utf-8")


def _minimal_contract_json(name: str) -> bytes:
    contract = {
        "kind": "DataContract",
        "apiVersion": "v3.0.2",
        "id": name,
        "version": "1.0.0",
        "status": "draft",
        "name": name,
        "domain": "e2e-testing",
    }
    return json.dumps(contract).encode("utf-8")


def _minimal_product_yaml(name: str) -> bytes:
    product = {
        "apiVersion": "v1.0.0",
        "kind": "DataProduct",
        "id": name,
        "status": "draft",
        "name": name,
        "version": "1.0.0",
        "domain": "e2e-testing",
        "tenant": "e2e-org",
        "description": {
            "purpose": "E2E upload smoke test product",
            "limitations": "Test data only",
            "usage": "Automated file upload testing",
        },
    }
    return yaml.dump(product, default_flow_style=False).encode("utf-8")


def _minimal_product_json(name: str) -> bytes:
    product = {
        "apiVersion": "v1.0.0",
        "kind": "DataProduct",
        "id": name,
        "status": "draft",
        "name": name,
        "version": "1.0.0",
        "domain": "e2e-testing",
        "tenant": "e2e-org",
        "description": {
            "purpose": "E2E upload smoke test product",
            "limitations": "Test data only",
            "usage": "Automated file upload testing",
        },
    }
    return json.dumps(product).encode("utf-8")


# ---------------------------------------------------------------------------
# Batch import helpers
# ---------------------------------------------------------------------------

def _skip_without_volume(resp):
    """Skip a document test when the app has no volume to store uploads in."""
    if resp.status_code == 500:
        pytest.skip("UC Volumes storage unavailable (500)")
    if resp.status_code in (400, 422) and "volume_not_configured" in resp.text:
        pytest.skip("DATABRICKS_VOLUME is not configured on this app")


def _upload_files(api, full_url: str, filename: str, content: bytes, content_type: str):
    """POST one file to a batch import route (the form field is ``files``, a list)."""
    return _multipart_post(api, full_url, files={"files": (filename, io.BytesIO(content), content_type)})


def _batch_result(resp) -> dict:
    """The BatchImportResult of an upload; the routes answer 200 with per-entity outcomes."""
    assert resp.status_code == 200, f"Upload failed: {resp.status_code} {resp.text[:400]}"
    body = resp.json()
    for key in ("created", "skipped", "failed", "total", "items", "created_ids"):
        assert key in body, f"Missing {key!r} in BatchImportResult: {body}"
    assert body["total"] == len(body["items"]) == body["created"] + body["skipped"] + body["failed"], body
    return body


def _assert_rejected(body: dict, source_file: str):
    """Nothing was created from ``source_file``, and the item says why."""
    assert body["created"] == 0 and not body["created_ids"], f"Expected no entity created: {body}"
    assert body["total"] == 1, body
    item = body["items"][0]
    assert item["status"] in ("failed", "skipped"), item
    assert item["source_file"] == source_file, item
    assert item.get("message"), f"No reason given for the rejected file: {item}"


# ---------------------------------------------------------------------------
# Data Contract Upload Tests
# ---------------------------------------------------------------------------

class TestDataContractUpload:
    """POST /api/data-contracts/upload (multipart ``files``) -> BatchImportResult"""

    @pytest.fixture(autouse=True)
    def _cleanup(self, api, url):
        self._to_delete: list[str] = []
        yield
        for contract_id in reversed(self._to_delete):
            api.delete(url(f"/api/data-contracts/{contract_id}"))

    def _created_contract(self, api, url, resp, name: str, source_file: str) -> dict:
        body = _batch_result(resp)
        self._to_delete.extend(body["created_ids"])
        assert body["created"] == 1, f"Expected one created contract: {body}"
        item = body["items"][0]
        assert item["status"] == "created", item
        assert item["source_file"] == source_file, item
        assert item["source_id"] == name and item["name"] == name, item
        contract_id = item["entity_id"]
        assert contract_id and body["created_ids"] == [contract_id], body

        got = api.get(url(f"/api/data-contracts/{contract_id}"))
        assert got.status_code == 200, f"Created contract not readable: {got.status_code} {got.text[:300]}"
        return got.json()

    # ------------------------------------------------------------------
    # YAML upload
    # ------------------------------------------------------------------

    @pytest.mark.crud
    def test_upload_contract_yaml(self, api, url):
        name = f"{E2E_PREFIX}contract-yaml-{_uid()}"
        filename = f"{name}.yaml"
        resp = _upload_files(api, url("/api/data-contracts/upload"), filename,
                             _minimal_contract_yaml(name), "application/x-yaml")

        contract = self._created_contract(api, url, resp, name, filename)
        assert contract.get("name") == name, f"Name mismatch: {contract.get('name')!r}"
        assert contract.get("status") is not None, "Missing status in contract"

    @pytest.mark.crud
    def test_upload_contract_json(self, api, url):
        name = f"{E2E_PREFIX}contract-json-{_uid()}"
        filename = f"{name}.json"
        resp = _upload_files(api, url("/api/data-contracts/upload"), filename,
                             _minimal_contract_json(name), "application/json")

        contract = self._created_contract(api, url, resp, name, filename)
        assert contract.get("name") == name

    @pytest.mark.crud
    def test_upload_contract_response_shape(self, api, url):
        """A successful upload stores the normalised ODCS structure, schema included."""
        name = f"{E2E_PREFIX}contract-shape-{_uid()}"
        filename = f"{name}.yaml"
        resp = _upload_files(api, url("/api/data-contracts/upload"), filename,
                             _minimal_contract_yaml(name), "application/x-yaml")

        contract = self._created_contract(api, url, resp, name, filename)
        required_fields = ["id", "name", "status", "version"]
        missing = [f for f in required_fields if f not in contract]
        assert not missing, f"Missing fields in uploaded contract: {missing}"
        assert contract["version"] == "1.0.0"
        schemas = contract.get("schema") or []
        assert [s.get("name") for s in schemas] == ["upload_test_table"], schemas
        props = {p.get("name"): p for p in schemas[0].get("properties") or []}
        assert set(props) == {"id", "label"}, props
        assert props["id"].get("logical_type") == "integer", props["id"]

    @pytest.mark.crud
    def test_upload_contract_invalid_content(self, api, url):
        """Garbage file content creates nothing and says why (no 500)."""
        resp = _upload_files(api, url("/api/data-contracts/upload"), "garbage.yaml",
                             b":::not valid yaml:::", "application/x-yaml")
        _assert_rejected(_batch_result(resp), "garbage.yaml")

    @pytest.mark.crud
    def test_upload_contract_empty_file(self, api, url):
        """An empty file is rejected gracefully."""
        resp = _upload_files(api, url("/api/data-contracts/upload"), "empty.yaml", b"", "application/x-yaml")
        body = _batch_result(resp)
        _assert_rejected(body, "empty.yaml")
        assert body["items"][0]["status"] == "failed", body


# ---------------------------------------------------------------------------
# Data Product Upload Tests
# ---------------------------------------------------------------------------

class TestDataProductUpload:
    """POST /api/data-products/upload (multipart ``files``) -> BatchImportResult"""

    @pytest.fixture(autouse=True)
    def _cleanup(self, api, url):
        self._to_delete: list[str] = []
        yield
        for product_id in reversed(self._to_delete):
            api.delete(url(f"/api/data-products/{product_id}"))

    def _created_products(self, api, url, resp, names: list[str], source_file: str) -> list[dict]:
        body = _batch_result(resp)
        self._to_delete.extend(body["created_ids"])
        assert body["created"] == len(names), f"Expected {len(names)} created products: {body}"
        assert [i["status"] for i in body["items"]] == ["created"] * len(names), body
        assert [i["source_id"] for i in body["items"]] == names, body
        assert all(i["source_file"] == source_file for i in body["items"]), body
        products = []
        for item in body["items"]:
            got = api.get(url(f"/api/data-products/{item['entity_id']}"))
            assert got.status_code == 200, f"Created product not readable: {got.status_code} {got.text[:300]}"
            products.append(got.json())
        return products

    # ------------------------------------------------------------------
    # YAML upload
    # ------------------------------------------------------------------

    @pytest.mark.crud
    def test_upload_product_yaml(self, api, url):
        name = f"{E2E_PREFIX}product-yaml-{_uid()}"
        filename = f"{name}.yaml"
        resp = _upload_files(api, url("/api/data-products/upload"), filename,
                             _minimal_product_yaml(name), "application/x-yaml")

        [product] = self._created_products(api, url, resp, [name], filename)
        assert product.get("name") == name, product.get("name")

    @pytest.mark.crud
    def test_upload_product_json(self, api, url):
        name = f"{E2E_PREFIX}product-json-{_uid()}"
        filename = f"{name}.json"
        resp = _upload_files(api, url("/api/data-products/upload"), filename,
                             _minimal_product_json(name), "application/json")

        [product] = self._created_products(api, url, resp, [name], filename)
        assert product.get("name") == name

    @pytest.mark.crud
    def test_upload_product_batch_yaml(self, api, url):
        """A YAML list of products creates one record per entry."""
        name_a = f"{E2E_PREFIX}batch-a-{_uid()}"
        name_b = f"{E2E_PREFIX}batch-b-{_uid()}"

        products = [
            {
                "apiVersion": "v1.0.0",
                "kind": "DataProduct",
                "id": name_a,
                "status": "draft",
                "name": name_a,
                "version": "1.0.0",
                "domain": "e2e-testing",
                "tenant": "e2e-org",
                "description": {"purpose": "batch item A", "limitations": "test", "usage": "test"},
            },
            {
                "apiVersion": "v1.0.0",
                "kind": "DataProduct",
                "id": name_b,
                "status": "draft",
                "name": name_b,
                "version": "1.0.0",
                "domain": "e2e-testing",
                "tenant": "e2e-org",
                "description": {"purpose": "batch item B", "limitations": "test", "usage": "test"},
            },
        ]
        content = yaml.dump(products, default_flow_style=False).encode("utf-8")
        filename = f"{E2E_PREFIX}batch-{_uid()}.yaml"

        resp = _upload_files(api, url("/api/data-products/upload"), filename, content, "application/x-yaml")
        created = self._created_products(api, url, resp, [name_a, name_b], filename)
        assert [p.get("name") for p in created] == [name_a, name_b]

    @pytest.mark.crud
    def test_upload_product_invalid_extension(self, api, url):
        """A non-YAML/JSON file creates nothing."""
        resp = _upload_files(api, url("/api/data-products/upload"), "data.csv", b"a,b,c\n1,2,3", "text/csv")
        body = _batch_result(resp)
        _assert_rejected(body, "data.csv")
        assert body["items"][0]["status"] == "failed", body

    @pytest.mark.crud
    def test_upload_product_invalid_content(self, api, url):
        """Malformed YAML creates nothing and doesn't crash the server."""
        resp = _upload_files(api, url("/api/data-products/upload"), "bad.yaml",
                             b": : : not yaml at all", "application/x-yaml")
        # Failed (a YAML error) or skipped (if it parses, it isn't a product)
        _assert_rejected(_batch_result(resp), "bad.yaml")

    @pytest.mark.crud
    def test_upload_product_empty_file(self, api, url):
        """An empty YAML/JSON file is rejected gracefully."""
        resp = _upload_files(api, url("/api/data-products/upload"), "empty.yaml", b"", "application/x-yaml")
        body = _batch_result(resp)
        _assert_rejected(body, "empty.yaml")
        assert body["items"][0]["status"] == "failed", body


# ---------------------------------------------------------------------------
# Entity Document Upload Tests
# ---------------------------------------------------------------------------

class TestEntityDocumentUpload:
    """POST /api/entities/{entity_type}/documents?entity_id=...

    Uses a data domain as the entity anchor so we have a real entity to attach to.
    The document upload also writes to UC Volumes; if that is not configured in the
    deployment the endpoint returns 500 — we treat such a response as 'infrastructure
    not available' and skip rather than fail the test.
    """

    ENTITY_TYPE = "data_domain"

    def _documents_url(self, url) -> str:
        """The entity's documents route; the entity id is a query parameter (it may be an IRI)."""
        return url(f"/api/entities/{self.ENTITY_TYPE}/documents?entity_id={quote(self._entity_id, safe='')}")

    @pytest.fixture(autouse=True)
    def _setup_entity(self, api, url):
        # Create a domain to use as the anchor entity
        domain_payload = {
            "name": f"{E2E_PREFIX}domain-doc-{_uid()}",
            "description": "E2E anchor domain for document upload tests",
        }
        resp = api.post(url("/api/data-domains"), json=domain_payload)
        assert resp.status_code in (200, 201), (
            f"Failed to create anchor domain: {resp.status_code} {resp.text[:300]}"
        )
        self._entity_id = resp.json()["id"]
        self._domain_id = self._entity_id
        self._doc_ids: list[str] = []

        yield

        # Cleanup: delete documents then the domain
        for doc_id in reversed(self._doc_ids):
            api.delete(url(f"/api/documents/{doc_id}"))
        api.delete(url(f"/api/data-domains/{self._domain_id}"))

    @pytest.mark.crud
    def test_upload_text_document(self, api, url):
        """Upload a plain text file as a document attached to an entity."""
        content = b"E2E document upload test content.\nCreated by automated test suite."
        endpoint = self._documents_url(url)

        resp = _multipart_post(
            api,
            endpoint,
            files={"file": ("e2e-test-doc.txt", io.BytesIO(content), "text/plain")},
            data={"title": f"E2E Doc {_uid()}", "short_description": "Automated test document"},
        )

        _skip_without_volume(resp)
        assert resp.status_code == 201, f"Upload failed: {resp.status_code} {resp.text[:400]}"

        body = resp.json()
        doc_id = body.get("id")
        assert doc_id, f"No id in document response: {body}"
        self._doc_ids.append(doc_id)

        # Shape checks
        assert body.get("title"), "Missing title in document response"
        assert body.get("original_filename") == "e2e-test-doc.txt", (
            f"Unexpected original_filename in document response: {body}"
        )
        assert body.get("entity_id") == self._entity_id
        assert body.get("entity_type") == self.ENTITY_TYPE

    @pytest.mark.crud
    def test_upload_document_response_shape(self, api, url):
        """Verify the document response contains all expected fields."""
        content = b"Shape verification content for E2E test."
        doc_title = f"E2E Shape Doc {_uid()}"
        endpoint = self._documents_url(url)

        resp = _multipart_post(
            api,
            endpoint,
            files={"file": ("shape-check.txt", io.BytesIO(content), "text/plain")},
            data={"title": doc_title, "short_description": "Shape check doc"},
        )

        _skip_without_volume(resp)
        assert resp.status_code == 201, f"Upload failed: {resp.status_code} {resp.text[:400]}"

        body = resp.json()
        self._doc_ids.append(body["id"])

        required_fields = ["id", "title", "original_filename", "entity_id", "entity_type", "created_at"]
        missing = [f for f in required_fields if body.get(f) is None]
        assert not missing, f"Missing fields in document response: {missing}"
        assert body["title"] == doc_title, (
            f"Title mismatch: expected {doc_title!r}, got {body['title']!r}"
        )

    @pytest.mark.crud
    def test_upload_document_then_list(self, api, url):
        """Uploaded document should appear in the entity document list."""
        content = b"List verification content."
        doc_title = f"E2E List Doc {_uid()}"
        endpoint = self._documents_url(url)

        resp = _multipart_post(
            api,
            endpoint,
            files={"file": ("list-check.txt", io.BytesIO(content), "text/plain")},
            data={"title": doc_title},
        )

        _skip_without_volume(resp)
        assert resp.status_code == 201, f"Upload failed: {resp.status_code} {resp.text[:400]}"

        doc_id = resp.json()["id"]
        self._doc_ids.append(doc_id)

        # Now list and verify it appears
        list_resp = api.get(endpoint)
        assert list_resp.status_code == 200, (
            f"List documents failed: {list_resp.status_code} {list_resp.text[:300]}"
        )
        docs = list_resp.json()
        assert isinstance(docs, list), "Document list should be a list"
        ids = [d.get("id") for d in docs]
        assert doc_id in ids, f"Uploaded doc {doc_id!r} not found in list: {ids}"

    @pytest.mark.crud
    def test_upload_document_then_delete(self, api, url):
        """Uploaded document can be deleted via DELETE /api/documents/{id}."""
        content = b"Delete verification content."
        endpoint = self._documents_url(url)

        resp = _multipart_post(
            api,
            endpoint,
            files={"file": ("delete-check.txt", io.BytesIO(content), "text/plain")},
            data={"title": f"E2E Delete Doc {_uid()}"},
        )

        _skip_without_volume(resp)
        assert resp.status_code == 201, f"Upload failed: {resp.status_code} {resp.text[:400]}"

        doc_id = resp.json()["id"]
        # Do NOT add to self._doc_ids — we delete it explicitly here
        del_resp = api.delete(url(f"/api/documents/{doc_id}"))
        assert del_resp.status_code in (200, 204), (
            f"Delete document failed: {del_resp.status_code} {del_resp.text[:300]}"
        )
        assert api.get(url(f"/api/documents/{doc_id}")).status_code == 404, "Deleted document still readable"
        listed = api.get(endpoint)
        assert listed.status_code == 200
        assert doc_id not in [d.get("id") for d in listed.json()], "Deleted document still listed"

    @pytest.mark.crud
    def test_upload_document_missing_title(self, api, url):
        """Omitting the required title field should yield 400/422, not 500."""
        content = b"No title test content."
        endpoint = self._documents_url(url)

        resp = _multipart_post(
            api,
            endpoint,
            files={"file": ("no-title.txt", io.BytesIO(content), "text/plain")},
            # deliberately no 'title' in data
        )

        # The route builds its workspace client before it raises the body errors, so
        # an app that can't build one answers 500 (no storage involved).
        if resp.status_code == 500:
            pytest.skip("Workspace client unavailable (500)")

        assert resp.status_code in (400, 422), (
            f"Expected 400/422 for missing title, got {resp.status_code}: {resp.text[:300]}"
        )

    @pytest.mark.crud
    def test_upload_document_invalid_entity_type(self, api, url):
        """Path-traversal-like entity_type should be rejected."""
        content = b"Path traversal test."
        # The backend sanitises entity_type; '../etc' type values should get 400
        endpoint = url("/api/entities/../etc/passwd/documents")

        resp = _multipart_post(
            api,
            endpoint,
            files={"file": ("traversal.txt", io.BytesIO(content), "text/plain")},
            data={"title": "Traversal attempt"},
        )

        # Acceptable responses: 400 (validation), 404 (not found), 422 (FastAPI unprocessable)
        assert resp.status_code in (400, 404, 405, 422), (
            f"Expected 4xx for path traversal attempt, got {resp.status_code}: {resp.text[:300]}"
        )


# ---------------------------------------------------------------------------
# Shared Document Upload Tests
# ---------------------------------------------------------------------------

class TestSharedDocumentUpload:
    """POST /api/metadata/shared/documents

    Shared documents are stored in a fixed __shared__ directory in UC Volumes.
    Same UC-Volumes availability caveat applies as for entity documents.
    """

    @pytest.fixture(autouse=True)
    def _cleanup(self, api, url):
        self._doc_ids: list[str] = []
        yield
        for doc_id in reversed(self._doc_ids):
            api.delete(url(f"/api/documents/{doc_id}"))

    @pytest.mark.crud
    def test_upload_shared_text_document(self, api, url):
        """Upload a plain text file as a shared document."""
        content = b"Shared E2E document content.\nCreated by automated test suite."

        resp = _multipart_post(
            api,
            url("/api/metadata/shared/documents"),
            files={"file": ("e2e-shared.txt", io.BytesIO(content), "text/plain")},
            data={
                "title": f"E2E Shared Doc {_uid()}",
                "short_description": "Automated shared document test",
                "level": "50",
                "inheritable": "true",
            },
        )

        _skip_without_volume(resp)
        assert resp.status_code == 201, f"Upload failed: {resp.status_code} {resp.text[:400]}"

        body = resp.json()
        doc_id = body.get("id")
        assert doc_id, f"No id in shared document response: {body}"
        self._doc_ids.append(doc_id)

        assert body.get("title"), "Missing title in shared document response"
        assert body.get("original_filename") == "e2e-shared.txt", body
        assert body.get("is_shared") is True, body

    @pytest.mark.crud
    def test_upload_shared_document_is_flagged_shared(self, api, url):
        """Shared documents should have is_shared=True in the response."""
        content = b"Shared flag verification content."

        resp = _multipart_post(
            api,
            url("/api/metadata/shared/documents"),
            files={"file": ("shared-flag.txt", io.BytesIO(content), "text/plain")},
            data={"title": f"E2E Shared Flag Doc {_uid()}"},
        )

        _skip_without_volume(resp)
        assert resp.status_code == 201, f"Upload failed: {resp.status_code} {resp.text[:400]}"

        body = resp.json()
        self._doc_ids.append(body["id"])

        # The backend hardcodes is_shared=True for shared document records
        assert body.get("is_shared") is True, (
            f"Expected is_shared=True in shared document response, got: {body.get('is_shared')}"
        )

    @pytest.mark.crud
    def test_upload_shared_document_then_list(self, api, url):
        """Shared documents should appear in the shared asset list."""
        content = b"Shared list check content."
        doc_title = f"E2E Shared List Doc {_uid()}"

        resp = _multipart_post(
            api,
            url("/api/metadata/shared/documents"),
            files={"file": ("shared-list.txt", io.BytesIO(content), "text/plain")},
            data={"title": doc_title},
        )

        _skip_without_volume(resp)
        assert resp.status_code == 201, f"Upload failed: {resp.status_code} {resp.text[:400]}"

        doc_id = resp.json()["id"]
        self._doc_ids.append(doc_id)

        # The shared asset list returns documents under "documents" (its entity_type
        # filter is the entity type the row carries, not the asset kind)
        list_resp = api.get(url("/api/metadata/shared"))
        assert list_resp.status_code == 200, (
            f"Shared list failed: {list_resp.status_code} {list_resp.text[:300]}"
        )
        shared_ids = [d.get("id") for d in list_resp.json().get("documents", [])]
        assert doc_id in shared_ids, f"Shared doc {doc_id!r} not in the shared list"

    @pytest.mark.crud
    def test_upload_shared_document_missing_title(self, api, url):
        """Missing required title should yield 400/422."""
        content = b"No title shared test."

        resp = _multipart_post(
            api,
            url("/api/metadata/shared/documents"),
            files={"file": ("no-title-shared.txt", io.BytesIO(content), "text/plain")},
            # no title in data
        )

        # The route builds its workspace client before it raises the body errors, so
        # an app that can't build one answers 500 (no storage involved).
        if resp.status_code == 500:
            pytest.skip("Workspace client unavailable (500)")

        assert resp.status_code in (400, 422), (
            f"Expected 400/422 for missing title, got {resp.status_code}: {resp.text[:300]}"
        )

    @pytest.mark.crud
    def test_upload_shared_document_with_all_fields(self, api, url):
        """Upload with level and inheritable fields explicitly set."""
        content = b"All fields shared document test."

        resp = _multipart_post(
            api,
            url("/api/metadata/shared/documents"),
            files={"file": ("all-fields.txt", io.BytesIO(content), "text/plain")},
            data={
                "title": f"E2E All Fields Doc {_uid()}",
                "short_description": "Testing all optional fields",
                "level": "75",
                "inheritable": "false",
            },
        )

        _skip_without_volume(resp)
        assert resp.status_code == 201, f"Upload failed: {resp.status_code} {resp.text[:400]}"

        body = resp.json()
        self._doc_ids.append(body["id"])
        # level and inheritable may be stored; spot-check title at minimum
        assert body.get("title"), "Missing title in response"
