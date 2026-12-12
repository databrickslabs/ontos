"""Search endpoint tests."""
import io
import time
import uuid

import pytest
import yaml


class TestSearch:

    @pytest.mark.readonly
    def test_search_returns_200(self, api, url):
        resp = api.get(url("/api/search"), params={"search_term": "test"})
        assert resp.status_code == 200, f"Search failed: {resp.status_code} {resp.text[:200]}"

    @pytest.mark.readonly
    def test_search_empty_query(self, api, url):
        resp = api.get(url("/api/search"), params={"search_term": ""})
        assert resp.status_code in (200, 400, 422)


# ---------------------------------------------------------------------------
# Search with domain filters (the Marketplace search)
# ---------------------------------------------------------------------------
#
# The Marketplace searches /api/search?types=data-product (the server ranks and
# applies the caller's permissions), keeps the hits that are in
# /api/data-products/published, and filters those by the selected domains in the
# browser: a product matches when any of its domain_ids is a selected domain or,
# by default, a descendant of one. The filtering itself runs in the frontend and
# is covered by the CUJ cuj-marketplace-domain-filter.spec.ts. These tests check
# what it relies on, on products and domains they create: the search hits, the
# published products' domain_ids, the domains' parent links, and each hit's link.

E2E_PREFIX = "e2e-search-dom-"
INDEX_WAIT_S = 20


def _uid() -> str:
    return uuid.uuid4().hex[:8]


def _product_hits(hits: list) -> list:
    """(product id, hit) of the data-product hits, in rank order (as the Marketplace reads them)."""
    return [(h["id"][len("product::"):], h) for h in hits
            if h.get("type") == "data-product" and h.get("id", "").startswith("product::")]


def _product_ids(hits: list) -> list:
    return [pid for pid, _ in _product_hits(hits)]


def _domain_match_ids(domains: dict, selected: list, include_children: bool = True) -> set:
    """The domain ids a selection matches: each selected domain, plus its descendants by default."""
    children = {}
    for d in domains.values():
        if d.get("parent_id"):
            children.setdefault(d["parent_id"], []).append(d["id"])
    matched, queue = set(), list(selected)
    while queue:
        current = queue.pop()
        if current in matched:
            continue
        matched.add(current)
        if include_children:
            queue.extend(children.get(current, []))
    return matched


class TestSearchDomainFilter:

    @pytest.fixture(autouse=True)
    def _setup(self, api, url):
        self.token = f"zq{_uid()}"
        self._products: list[str] = []
        self._domains: list[str] = []

        def domain(label, parent_id=None):
            body = {"name": f"{E2E_PREFIX}{label}-{self.token}", "description": "E2E search domain filter"}
            if parent_id:
                body["parent_id"] = parent_id
            resp = api.post(url("/api/data-domains"), json=body)
            assert resp.status_code in (200, 201), f"Create domain: {resp.status_code} {resp.text[:300]}"
            self._domains.append(resp.json()["id"])
            return resp.json()

        self.d_retail = domain("retail")
        self.d_stores = domain("stores", parent_id=self.d_retail["id"])
        self.d_finance = domain("finance")

        def product(label, domain_row):
            name = f"{E2E_PREFIX}{label}-{self.token}"
            doc = {
                "apiVersion": "v1.0.0", "kind": "DataProduct", "id": name, "name": name,
                "version": "1.0.0", "status": "active", "domain": domain_row["name"],
                "description": {"purpose": f"E2E search domain filter {self.token}"},
            }
            resp = api.post(
                url("/api/data-products/upload"),
                files={"files": (f"{name}.yaml", io.BytesIO(yaml.safe_dump(doc).encode()), "application/x-yaml")},
                headers={"Content-Type": None},
            )
            assert resp.status_code == 200 and resp.json().get("created") == 1, (
                f"Create product: {resp.status_code} {resp.text[:400]}"
            )
            pid = resp.json()["created_ids"][0]
            self._products.append(pid)
            resp = api.post(url(f"/api/data-products/{pid}/set-publication-scope"), json={"scope": "organization"})
            assert resp.status_code == 200, f"Publish {name}: {resp.status_code} {resp.text[:300]}"
            return pid

        self.p_retail = product("retail-orders", self.d_retail)
        self.p_stores = product("store-sales", self.d_stores)
        self.p_finance = product("ledger", self.d_finance)
        yield
        for pid in reversed(self._products):
            api.delete(url(f"/api/data-products/{pid}"))
        for did in reversed(self._domains):
            api.delete(url(f"/api/data-domains/{did}"))

    def _search(self, api, url, term: str, expected: set) -> list:
        """Product hits for ``term``, waiting (briefly) for the index to hold ``expected``."""
        deadline = time.monotonic() + INDEX_WAIT_S
        while True:
            resp = api.get(url("/api/search"), params={"search_term": term, "types": "data-product"})
            assert resp.status_code == 200, f"Search failed: {resp.status_code} {resp.text[:300]}"
            hits = resp.json()
            missing = expected - set(_product_ids(hits))
            if not missing:
                return hits
            assert time.monotonic() < deadline, (
                f"{term!r}: products {sorted(missing)} not in the search results after {INDEX_WAIT_S}s"
            )
            time.sleep(1)

    def _marketplace(self, api, url, term: str, selected: list, include_children: bool = True) -> set:
        """What the Marketplace would show for ``term`` with ``selected`` domains (empty = no filter).

        Applies the Marketplace's matching (any-of, with descendants by default) to the
        app's data: the search hits, the published products and the domains.
        """
        hits = self._search(api, url, term, {self.p_retail, self.p_stores, self.p_finance})
        published = api.get(url("/api/data-products/published"))
        assert published.status_code == 200, published.text[:300]
        by_id = {p["id"]: p for p in published.json()}
        shown = [pid for pid in _product_ids(hits) if pid in by_id]
        if not selected:
            return set(shown)
        resp = api.get(url("/api/data-domains"))
        assert resp.status_code == 200, f"List domains: {resp.status_code} {resp.text[:300]}"
        domains = {d["id"]: d for d in resp.json()}
        assert domains[self.d_stores["id"]].get("parent_id") == self.d_retail["id"], domains[self.d_stores["id"]]
        matched = _domain_match_ids(domains, selected, include_children)
        return {pid for pid in shown if set(by_id[pid].get("domain_ids") or []) & matched}

    @pytest.mark.crud
    def test_products_carry_their_domains(self, api, url):
        published = {p["id"]: p for p in api.get(url("/api/data-products/published")).json()}
        for pid, domain_row in ((self.p_retail, self.d_retail), (self.p_stores, self.d_stores),
                                (self.p_finance, self.d_finance)):
            assert pid in published, f"Product {pid} not published"
            assert published[pid].get("domain_ids") == [domain_row["id"]], published[pid]

    @pytest.mark.crud
    def test_set_change_and_clear_domain_filter(self, api, url):
        everything = {self.p_retail, self.p_stores, self.p_finance}

        # No filter: the search finds all three
        assert self._marketplace(api, url, self.token, []) == everything

        # Set: Retail, with its child domain Stores
        assert self._marketplace(api, url, self.token, [self.d_retail["id"]]) == {self.p_retail, self.p_stores}
        # ... exact matches only
        assert self._marketplace(api, url, self.token, [self.d_retail["id"]], include_children=False) == {
            self.p_retail}

        # Change: Finance instead
        assert self._marketplace(api, url, self.token, [self.d_finance["id"]]) == {self.p_finance}
        # ... and both (any-of)
        assert self._marketplace(api, url, self.token, [self.d_stores["id"], self.d_finance["id"]]) == {
            self.p_stores, self.p_finance}

        # Clear: all three again
        assert self._marketplace(api, url, self.token, []) == everything

    @pytest.mark.crud
    def test_search_hits_link_to_their_products(self, api, url):
        hits = self._search(api, url, self.token, {self.p_retail, self.p_stores, self.p_finance})
        ours = {pid: h for pid, h in _product_hits(hits)
                if pid in (self.p_retail, self.p_stores, self.p_finance)}
        assert set(ours) == {self.p_retail, self.p_stores, self.p_finance}, hits
        for pid, hit in ours.items():
            assert hit.get("link", "").rstrip("/").endswith(f"/data-products/{pid}"), hit
            got = api.get(url(f"/api/data-products/{pid}"))
            assert got.status_code == 200, f"Hit {pid} doesn't open: {got.status_code}"

    @pytest.mark.crud
    def test_search_by_domain_name_finds_its_products(self, api, url):
        # The index matches a product's domain names too
        term = self.d_finance["name"]
        hits = self._search(api, url, term, {self.p_finance})
        assert self.p_finance in _product_ids(hits), f"{term!r} didn't find the Finance product: {hits}"
