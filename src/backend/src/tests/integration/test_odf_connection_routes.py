"""ODF connection config is validated when saved (#1269)."""
import os

os.environ['TESTING'] = 'true'

import pytest

URL = "https://odf.example.org/ds"


@pytest.mark.parametrize("bad", ["ftp://x", "https://u:p@host/repo"])
def test_create_refuses_an_invalid_repository_url_with_a_code(client, bad):
    resp = client.post("/api/connections", json={
        "name": "odf-bad", "connector_type": "odf", "config": {"repository_url": bad}})
    assert resp.status_code == 400
    assert resp.json()["detail"]["code"] == "odf_repository_url_invalid"
    assert client.get("/api/connections?connector_type=odf").json() == []


def test_update_refuses_an_invalid_repository_url_with_a_code(client):
    created = client.post("/api/connections", json={
        "name": "odf-ok", "connector_type": "odf", "config": {"repository_url": URL}})
    assert created.status_code == 201
    resp = client.put(f"/api/connections/{created.json()['id']}",
                      json={"config": {"repository_url": "file:///etc/passwd"}})
    assert resp.status_code == 400
    assert resp.json()["detail"]["code"] == "odf_repository_url_invalid"
    ok = client.put(f"/api/connections/{created.json()['id']}", json={"description": "d"})
    assert ok.status_code == 200 and ok.json()["config"]["repository_url"] == URL
