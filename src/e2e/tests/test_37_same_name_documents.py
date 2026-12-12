"""Two documents with the same file name on one entity stay apart (#1822).

Each upload is stored in a directory of its own, so two different
``evidence.txt`` files on the same entity each download their own content, and
deleting one leaves the other listed and downloadable.

The downloads read the files back from the Unity Catalog volume, so they need
an app with a configured volume (``DATABRICKS_VOLUME``) and real storage: the
test skips without a volume. Against a local backend with
``MOCK_WORKSPACE_CLIENT=true`` the volume is a mock that stores nothing; set
``E2E_SKIP_VOLUME_DOWNLOADS=1`` there to check everything but the bytes read back.
"""
import io
import os
import uuid
from urllib.parse import quote

import pytest

E2E_PREFIX = "e2e-same-name-"
FILENAME = "evidence.txt"
ENTITY_TYPE = "data_domain"

SKIP_DOWNLOADS = os.environ.get("E2E_SKIP_VOLUME_DOWNLOADS", "").lower() in ("1", "true", "yes")


def _uid() -> str:
    return uuid.uuid4().hex[:8]


class TestSameNameDocuments:

    @pytest.fixture(autouse=True)
    def _anchor(self, api, url):
        resp = api.post(url("/api/data-domains"), json={
            "name": f"{E2E_PREFIX}domain-{_uid()}",
            "description": "E2E anchor domain for same-name document uploads",
        })
        assert resp.status_code in (200, 201), f"Anchor domain: {resp.status_code} {resp.text[:300]}"
        self._entity_id = resp.json()["id"]
        self._doc_ids: list[str] = []
        yield
        for doc_id in reversed(self._doc_ids):
            api.delete(url(f"/api/documents/{doc_id}"))
        api.delete(url(f"/api/data-domains/{self._entity_id}"))

    def _documents_url(self, url) -> str:
        return url(f"/api/entities/{ENTITY_TYPE}/documents?entity_id={quote(self._entity_id, safe='')}")

    def _upload(self, api, url, title: str, content: bytes) -> dict:
        resp = api.post(
            self._documents_url(url),
            files={"file": (FILENAME, io.BytesIO(content), "text/plain")},
            data={"title": title},
            # None drops the session's JSON Content-Type so requests sets the multipart one
            headers={"Content-Type": None},
        )
        if resp.status_code in (400, 422) and "volume_not_configured" in resp.text:
            pytest.skip("DATABRICKS_VOLUME is not configured on this app")
        assert resp.status_code == 201, f"Upload failed: {resp.status_code} {resp.text[:400]}"
        doc = resp.json()
        self._doc_ids.append(doc["id"])
        return doc

    def _listed_ids(self, api, url) -> list[str]:
        resp = api.get(self._documents_url(url))
        assert resp.status_code == 200, f"List failed: {resp.status_code} {resp.text[:300]}"
        return [d["id"] for d in resp.json()]

    def _assert_content(self, api, url, doc_id: str, expected: bytes):
        if SKIP_DOWNLOADS:
            return
        resp = api.get(url(f"/api/documents/{doc_id}/content"), headers={"Accept": "*/*"})
        assert resp.status_code == 200, f"Download {doc_id}: {resp.status_code} {resp.text[:300]}"
        assert resp.content == expected, (
            f"Document {doc_id} downloaded {resp.content[:80]!r}, expected {expected[:80]!r}"
        )

    @pytest.mark.crud
    def test_same_name_uploads_keep_their_own_content(self, api, url):
        first_content = f"first evidence {_uid()}\n".encode()
        second_content = f"second evidence {_uid()} - a different file\n".encode()

        first = self._upload(api, url, "Evidence (first)", first_content)
        second = self._upload(api, url, "Evidence (second)", second_content)

        assert first["id"] != second["id"]
        assert first["original_filename"] == second["original_filename"] == FILENAME
        assert first["size_bytes"] == len(first_content), first
        assert second["size_bytes"] == len(second_content), second
        assert first["storage_path"] != second["storage_path"], (
            f"Both uploads stored at {first['storage_path']!r}: the second overwrote the first"
        )
        assert {first["id"], second["id"]} <= set(self._listed_ids(api, url))

        self._assert_content(api, url, first["id"], first_content)
        self._assert_content(api, url, second["id"], second_content)

        # Deleting one leaves the other listed and downloadable
        resp = api.delete(url(f"/api/documents/{first['id']}"))
        assert resp.status_code in (200, 204), f"Delete failed: {resp.status_code} {resp.text[:300]}"
        self._doc_ids.remove(first["id"])

        listed = self._listed_ids(api, url)
        assert first["id"] not in listed, "Deleted document still listed"
        assert second["id"] in listed, "The other same-name document disappeared with the deleted one"
        assert api.get(url(f"/api/documents/{first['id']}")).status_code == 404
        got = api.get(url(f"/api/documents/{second['id']}"))
        assert got.status_code == 200 and got.json()["storage_path"] == second["storage_path"], got.text[:300]
        self._assert_content(api, url, second["id"], second_content)
