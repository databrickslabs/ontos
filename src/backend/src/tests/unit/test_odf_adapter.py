"""Experimental read-only Open Data Fabric adapter (#1269, first slice).

Fixtures are small synthetic chains written here: each block is a JSON object
whose stored bytes are hashed with SHA3-256 into a ``f1620...`` multihash, the way
ODF names block objects. No Kamu node or binary is involved.
"""
import json
import os

os.environ['TESTING'] = 'true'
os.environ['SKIP_STARTUP_TASKS'] = 'true'

from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from rdflib import ConjunctiveGraph, URIRef

from src.common.config import Settings
from src.common.manifest_hashing import encode_multihash
from src.connectors.base import ConnectorError
from src.connectors.odf import (
    OdfConnector,
    OdfConnectorConfig,
    OdfRepositoryReader,
    validate_repository_url,
)
from src.connectors.odf_chain import OdfChainError, summarize, validate_chain
from src.controller.ontology_schema_manager import OntologySchemaManager
from src.db_models.assets import AssetTypeDb
from src.models.assets import (
    UnifiedAssetType,
    get_asset_category,
    get_connector_type_for_asset,
)

ONTOS = "http://ontos.app/ontology#"
TTL = Path(__file__).resolve().parents[2] / "data" / "taxonomies" / "ontos-ontology.ttl"
DID = "did:odf:fed0100000000000000000000000000000000000000000000000000000000000000"
UP1 = "did:odf:fed01aaaa"
UP2 = "did:odf:fed01bbbb"


class Chain:
    """Builds a chain of raw block objects keyed by their SHA3-256 multihash."""

    def __init__(self):
        self.objects = {}
        self.head = None
        self._seq = 0

    def add(self, event, time=None, raw_override=None):
        block = {
            "systemTime": time or f"2026-12-0{self._seq + 1}T10:00:00Z",
            "sequenceNumber": self._seq,
            "event": event,
        }
        if self.head:
            block["prevBlockHash"] = self.head
        raw = raw_override or json.dumps(block, sort_keys=True).encode()
        self.head = encode_multihash(raw, "sha3-256")
        self.objects[self.head] = raw
        self._seq += 1
        return self.head

    def fetch(self, block_hash):
        return self.objects[block_hash]


def root_chain():
    c = Chain()
    c.add({"kind": "Seed", "datasetId": DID, "datasetKind": "Root"})
    c.add({"kind": "SetInfo", "description": "old", "keywords": ["a"]})
    c.add({"kind": "SetInfo", "description": "Daily orders", "keywords": ["orders", "daily"]})
    c.add({
        "kind": "SetLicense", "shortName": "CC-BY-4.0", "name": "Creative Commons BY 4.0",
        "spdxId": "CC-BY-4.0", "websiteUrl": "https://creativecommons.org/licenses/by/4.0/",
    })
    c.add({"kind": "AddData", "newWatermark": "2026-12-01T00:00:00Z"})
    return c


def derivative_chain():
    c = Chain()
    c.add({"kind": "Seed", "datasetId": DID, "datasetKind": "Derivative"})
    c.add({"kind": "SetTransform"})
    c.add({"kind": "ExecuteTransform", "queryInputs": [
        {"datasetDid": UP1, "newOffset": 3}, {"datasetId": UP2, "newOffset": 1}]})
    c.add({"kind": "ExecuteTransform", "queryInputs": [{"datasetId": UP1, "newOffset": 9}]})
    return c


# ---------------------------------------------------------------- chain parsing

def test_root_chain_maps_seed_info_license_and_head():
    c = root_chain()
    s = summarize(validate_chain(c.head, c.fetch))
    assert s.dataset_id == DID and s.kind == "Root"
    assert s.description == "Daily orders"          # latest SetInfo wins
    assert s.keywords == ("orders", "daily")
    assert s.license["spdxId"] == "CC-BY-4.0" and s.license["shortName"] == "CC-BY-4.0"
    assert s.head == c.head and s.head_sequence_number == 4 and s.block_count == 5
    assert s.created_at == "2026-12-01T10:00:00Z" and s.last_updated_at == "2026-12-05T10:00:00Z"
    assert s.watermark == "2026-12-01T00:00:00Z"
    assert s.upstream_dataset_ids == ()


def test_derivative_inputs_are_parsed_for_the_lineage_slice():
    c = derivative_chain()
    s = summarize(validate_chain(c.head, c.fetch))
    assert s.kind == "Derivative"
    # datasetDid (Kamu 0.274) and datasetId both read; deduplicated, first-seen order
    assert s.upstream_dataset_ids == (UP1, UP2)


def test_single_seed_chain():
    c = Chain()
    c.add({"kind": "Seed", "datasetId": DID, "datasetKind": "Root"})
    s = summarize(validate_chain(c.head, c.fetch))
    assert s.block_count == 1 and s.description is None and s.license is None


# ------------------------------------------------------------- hash validation

def test_tampered_block_is_rejected():
    c = root_chain()
    victim = list(c.objects)[1]
    c.objects[victim] = c.objects[victim].replace(b"old", b"new")
    with pytest.raises(OdfChainError) as e:
        validate_chain(c.head, c.fetch)
    assert e.value.code == "odf_block_hash_mismatch"


def test_swapped_block_content_is_rejected():
    c = root_chain()
    h = list(c.objects)
    c.objects[h[1]], c.objects[h[2]] = c.objects[h[2]], c.objects[h[1]]
    with pytest.raises(OdfChainError) as e:
        validate_chain(c.head, c.fetch)
    assert e.value.code == "odf_block_hash_mismatch"


def test_sha2_multihash_is_not_an_odf_block_hash():
    raw = json.dumps({"x": 1}).encode()
    sha2 = encode_multihash(raw, "sha2-256")
    with pytest.raises(OdfChainError) as e:
        validate_chain(sha2, lambda _h: raw)
    assert e.value.code == "odf_hash_algorithm_unsupported"


@pytest.mark.parametrize("bad", ["", "zQm123", "f16", "F1620" + "0" * 64, "f1620" + "zz" * 32])
def test_invalid_head_hash_is_rejected(bad):
    with pytest.raises(OdfChainError) as e:
        validate_chain(bad, lambda _h: b"")
    assert e.value.code == "odf_block_hash_invalid"


def test_known_sha3_256_vector():
    # SHA3-256("") is a published test vector; the multihash prefix is 0x16 0x20
    assert encode_multihash(b"", "sha3-256") == (
        "f1620a7ffc6f8bf1ed76651c14756a061d662f580ff4de43b49fa82d80a4b80f8434a")


# -------------------------------------------------------- structural validation

def test_missing_seed_first():
    c = Chain()
    c.add({"kind": "SetInfo", "description": "x"})
    with pytest.raises(OdfChainError) as e:
        validate_chain(c.head, c.fetch)
    assert e.value.code == "odf_seed_missing"


def test_second_seed_is_rejected():
    c = Chain()
    c.add({"kind": "Seed", "datasetId": DID, "datasetKind": "Root"})
    c.add({"kind": "Seed", "datasetId": DID, "datasetKind": "Root"})
    with pytest.raises(OdfChainError) as e:
        validate_chain(c.head, c.fetch)
    assert e.value.code == "odf_seed_repeated"


def test_sequence_gap_is_rejected():
    c = Chain()
    c.add({"kind": "Seed", "datasetId": DID, "datasetKind": "Root"})
    c._seq = 2
    c.add({"kind": "SetInfo", "description": "x"})
    with pytest.raises(OdfChainError) as e:
        validate_chain(c.head, c.fetch)
    assert e.value.code == "odf_sequence_mismatch"


@pytest.mark.parametrize("kind,event", [
    ("Root", {"kind": "ExecuteTransform", "queryInputs": []}),
    ("Derivative", {"kind": "AddData"}),
])
def test_event_not_allowed_for_dataset_kind(kind, event):
    c = Chain()
    c.add({"kind": "Seed", "datasetId": DID, "datasetKind": kind})
    c.add(event)
    with pytest.raises(OdfChainError) as e:
        validate_chain(c.head, c.fetch)
    assert e.value.code == "odf_event_kind_mismatch"


def test_invalid_dataset_kind_and_missing_id():
    c = Chain()
    c.add({"kind": "Seed", "datasetId": DID, "datasetKind": "Other"})
    with pytest.raises(OdfChainError) as e:
        validate_chain(c.head, c.fetch)
    assert e.value.code == "odf_dataset_kind_invalid"
    c = Chain()
    c.add({"kind": "Seed", "datasetId": "not-a-did", "datasetKind": "Root"})
    with pytest.raises(OdfChainError) as e:
        validate_chain(c.head, c.fetch)
    assert e.value.code == "odf_seed_missing_id"


def test_chain_longer_than_limit_is_rejected():
    c = root_chain()
    with pytest.raises(OdfChainError) as e:
        validate_chain(c.head, c.fetch, max_blocks=3)
    assert e.value.code == "odf_chain_too_long"


@pytest.mark.parametrize("raw", [b"\xff\xfe", b"[1, 2]", b'{"event": {"kind": "Seed"}}',
                                 b'{"event": 1, "sequenceNumber": 0, "systemTime": "t"}'])
def test_undecodable_or_malformed_block(raw):
    h = encode_multihash(raw, "sha3-256")
    with pytest.raises(OdfChainError) as e:
        validate_chain(h, lambda _h: raw)
    assert e.value.code in {"odf_block_undecodable", "odf_block_malformed"}


# ------------------------------------------------------------------- connector

REPO = "https://odf.example.org/datasets/orders"


def _resolve_to(monkeypatch, *addresses):
    def fake(host, port, *a, **k):
        return [(2, 1, 6, "", (addr, port)) for addr in addresses]
    monkeypatch.setattr("src.connectors.odf.socket.getaddrinfo", fake)


@pytest.fixture(autouse=True)
def _public_dns(monkeypatch):
    """Host names in these tests resolve to a public address, never to real DNS."""
    _resolve_to(monkeypatch, "93.184.216.34")


def make_connector(chain, status=200, extra=None, max_blocks=5000):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        path = request.url.path.removeprefix("/datasets/orders/")
        if extra:
            return extra(path)
        if status != 200:
            return httpx.Response(status)
        if path == "refs/head":
            return httpx.Response(200, text=chain.head + "\n")
        if path.startswith("blocks/") and path[7:] in chain.objects:
            return httpx.Response(200, content=chain.objects[path[7:]])
        return httpx.Response(404)

    def factory(url):
        return OdfRepositoryReader(
            url, client=httpx.Client(transport=httpx.MockTransport(handler)))

    cfg = OdfConnectorConfig(repository_url=REPO, max_blocks=max_blocks)
    return OdfConnector(cfg, reader_factory=factory)


def test_connector_registers_dataset_as_odf_dataset_asset():
    conn = make_connector(root_chain())
    [info] = conn.list_assets()
    assert info.asset_type == UnifiedAssetType.ODF_DATASET
    assert info.identifier == DID and info.description == "Daily orders"
    meta = conn.get_asset_metadata(DID)
    odf = meta.properties["odf"]
    assert meta.properties["platform"] == "Open Data Fabric"
    assert odf["dataset_id"] == DID and odf["kind"] == "Root"
    assert odf["head"].startswith("f1620") and odf["chain_validated"] is True
    assert odf["license"]["spdxId"] == "CC-BY-4.0"
    assert set(meta.tags) == {"orders", "daily"}
    assert meta.location == REPO and meta.created_at.year == 2026
    assert conn.get_asset_metadata("did:odf:other") is None
    assert conn.capabilities.can_get_sample_data is False
    assert conn.capabilities.can_create_assets is False


def test_connector_filters_list_options():
    from src.connectors.base import ListAssetsOptions
    conn = make_connector(root_chain())
    assert conn.list_assets(ListAssetsOptions(search_term="orders"))
    assert not conn.list_assets(ListAssetsOptions(search_term="nothing-here"))
    assert not conn.list_assets(ListAssetsOptions(asset_types=[UnifiedAssetType.UC_TABLE]))


def test_validate_and_health_report_codes_not_exceptions():
    conn = make_connector(root_chain())
    assert conn.validate_asset_exists(DID).exists is True
    assert conn.validate_asset_exists("did:odf:other").message == "odf_dataset_id_mismatch"
    assert conn.health_check()["healthy"] is True

    tampered = root_chain()
    victim = list(tampered.objects)[0]
    tampered.objects[victim] += b" "
    bad = make_connector(tampered)
    res = bad.validate_asset_exists(DID)
    assert res.exists is False and res.message == "odf_block_hash_mismatch"
    health = bad.health_check()
    assert health["healthy"] is False and health["error"] == "odf_block_hash_mismatch"


def test_repository_errors_are_coded():
    down = make_connector(root_chain(), status=503)
    assert down.health_check()["error"] == "odf_repository_unreachable"
    missing = make_connector(root_chain(), status=404)
    assert missing.health_check()["error"] == "odf_object_not_found"
    redirect = make_connector(
        root_chain(), extra=lambda p: httpx.Response(302, headers={"location": "http://x/"}))
    assert redirect.health_check()["error"] == "odf_repository_unreachable"
    huge = make_connector(
        root_chain(), extra=lambda p: httpx.Response(200, content=b"x" * (1024 * 1024 + 1)))
    assert huge.health_check()["error"] == "odf_object_too_large"


def test_network_failure_is_coded_without_detail():
    def boom(_p):
        raise httpx.ConnectError("secret-host:1234 refused")
    conn = make_connector(root_chain(), extra=boom)
    res = conn.health_check()
    assert res["error"] == "odf_repository_unreachable"
    assert "secret-host" not in json.dumps(res)


def test_connector_enforces_max_blocks():
    health = make_connector(root_chain(), max_blocks=2).health_check()
    assert health["error"] == "odf_chain_too_long"


@pytest.mark.parametrize("url", [
    None, "", "ftp://x/y", "file:///etc/passwd", "https://user:pw@host/x", "https://host/x?a=1",
    "https://host/x#f", "http://169.254.169.254/latest", "http://0.0.0.0/x", "https:///x",
])
def test_repository_url_is_validated(url):
    with pytest.raises(ConnectorError):
        validate_repository_url(url)


def test_repository_url_accepts_http_and_https():
    ok = validate_repository_url("https://odf.example.org/a/b/")
    assert ok == "https://odf.example.org/a/b"
    assert validate_repository_url("http://localhost:8080/ds") == "http://localhost:8080/ds"


def test_reader_never_sends_non_get_or_follows_unsafe_hash():
    reader = OdfRepositoryReader(REPO, client=httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"x"))))
    with pytest.raises(OdfChainError):
        reader.read_block("../../etc/passwd")


# ----------------------------------------------------------- gating and typing

def test_adapter_is_off_by_default():
    assert Settings.model_fields["ODF_ADAPTER_ENABLED"].default is False


def test_asset_type_enum_category_and_connector_mapping():
    assert UnifiedAssetType.ODF_DATASET.value == "odf_dataset"
    assert get_asset_category(UnifiedAssetType.ODF_DATASET).value == "data"
    assert get_connector_type_for_asset(UnifiedAssetType.ODF_DATASET) == "odf"


def test_ontology_seeds_the_odf_dataset_asset_type(db_session):
    graph = ConjunctiveGraph()
    graph.get_context(URIRef(OntologySchemaManager.BASE_ONTOLOGY_CONTEXT)).parse(
        str(TTL), format="turtle")
    OntologySchemaManager(SimpleNamespace(_graph=graph)).sync_asset_types(db_session)
    row = db_session.query(AssetTypeDb).filter_by(name="ODF Dataset").one()
    assert row.category == "data" and "Experimental" in row.description


# ------------------------------------------------------- config validation on save

from src.controller.connections_manager import ConnectionConfigError, ConnectionsManager
from src.models.connections import ConnectionCreate, ConnectionUpdate


def _create(manager, url, name="odf-1"):
    return manager.create_connection(ConnectionCreate(
        name=name, connector_type="odf", config={"repository_url": url} if url else {}))


@pytest.mark.parametrize("url,code", [
    ("ftp://x", "odf_repository_url_invalid"),
    ("https://u:p@host/repo", "odf_repository_url_invalid"),
    (None, "odf_repository_url_missing"),
])
def test_invalid_odf_config_is_refused_on_create(db_session, url, code):
    with pytest.raises(ConnectionConfigError) as e:
        _create(ConnectionsManager(db_session), url)
    assert e.value.code == code
    assert ConnectionsManager(db_session).list_connections(connector_type="odf") == []


def test_odf_config_is_validated_on_update_too(db_session):
    manager = ConnectionsManager(db_session)
    created = _create(manager, "https://odf.example.org/ds")
    with pytest.raises(ConnectionConfigError):
        manager.update_connection(
            created.id, ConnectionUpdate(config={"repository_url": "file:///etc"}))
    ok = manager.update_connection(created.id, ConnectionUpdate(description="x"))
    assert ok.config["repository_url"] == "https://odf.example.org/ds"


# ------------------------------------------------------------ address blocking

@pytest.mark.parametrize("url", [
    "http://[::ffff:169.254.169.254]/x", "http://[::ffff:a9fe:a9fe]/x", "http://[fe80::1]/x",
    "http://[::]/x", "http://224.0.0.1/x",
    "http://[::169.254.169.254]/x",          # IPv4-compatible
    "http://[64:ff9b::a9fe:a9fe]/x",         # NAT64
    "http://[2002:a9fe:a9fe::]/x",           # 6to4
    "http://[2001:0:a9fe:a9fe:0:0:a247:27dd]/x",  # Teredo server 169.254.169.254
    "http://[2001:0:4136:e378:8000:63bf:5601:5601]/x",  # Teredo client 169.254.169.254
])
def test_blocked_literals_incl_ipv4_mapped_are_refused_on_save(url):
    with pytest.raises(ConnectorError):
        validate_repository_url(url)


@pytest.mark.parametrize("addrs", [
    ["169.254.169.254"], ["93.184.216.34", "169.254.169.254"], ["::ffff:169.254.169.254"],
    ["fe80::1"], ["0.0.0.0"], ["64:ff9b::a9fe:a9fe"], ["2002:a9fe:a9fe::"],
    ["::169.254.169.254"],
])
def test_host_resolving_to_a_blocked_address_is_refused(monkeypatch, addrs):
    _resolve_to(monkeypatch, *addrs)
    requests = []
    reader = OdfRepositoryReader(REPO, client=httpx.Client(transport=httpx.MockTransport(
        lambda r: requests.append(r) or httpx.Response(200, text="x"))))
    with pytest.raises(ConnectorError) as e:
        reader.read_head()
    assert "odf_repository_url_invalid" in str(e.value)
    assert requests == []


@pytest.mark.parametrize("failure", ["raises", "empty"])
def test_unresolvable_host_is_unreachable_not_an_invalid_url(monkeypatch, failure):
    def fail(*a, **k):
        if failure == "raises":
            raise OSError("no such host")
        return []
    monkeypatch.setattr("src.connectors.odf.socket.getaddrinfo", fail)
    requests = []
    reader = OdfRepositoryReader(REPO, client=httpx.Client(transport=httpx.MockTransport(
        lambda r: requests.append(r) or httpx.Response(200, text="x"))))
    with pytest.raises(ConnectorError) as e:
        reader.read_head()
    assert "odf_repository_unreachable" in str(e.value) and requests == []
    assert make_connector(root_chain()).health_check()["error"] == "odf_repository_unreachable"


def test_public_and_private_resolutions_still_pass(monkeypatch):
    assert make_connector(root_chain()).health_check()["healthy"] is True
    _resolve_to(monkeypatch, "10.1.2.3")  # internal node: allowed on purpose
    assert make_connector(root_chain()).health_check()["healthy"] is True


@pytest.mark.parametrize("ok", [
    "http://[::1]/x", "http://[64:ff9b::5db8:d822]/x", "http://[2002:5db8:d822::]/x",
    "http://[::ffff:93.184.216.34]/x", "http://10.0.0.5/x", "http://255.255.255.255/x",
])
def test_loopback_public_embedded_and_broadcast_literals_pass(ok):
    assert validate_repository_url(ok) == ok
