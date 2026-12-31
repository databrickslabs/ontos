"""
Unit tests for DomainSyncManager (#761).

Exercises both directions against a fake UC domains client:
- Import (UC -> Ontos): places UC's tree (up to five levels) into Ontos, names a
  subdomain by the last segment of its tag key, is idempotent by uc_domain_id, can
  nest under a chosen target root, and reports what it skips (too deep, general
  domain, name clash, broken parent chain).
- Export (Ontos -> UC): maps anchor children -> UC roots and each level below to a
  subdomain with tag key ``{parent}/{name}``, creating the tag policy before every
  domain, and skips anything deeper than five levels.
- Coded errors for the account's tag policy limit, a missing policy and a rejected
  tag pattern; an Ontos rename is reported as not propagated.
- Previews write nothing.
"""
import uuid
from typing import List, Optional

import pytest
from sqlalchemy.orm import Session

from src.common.uc_domains_client import DomainPermissionError, UcDomain, UcDomainError
from src.controller.domain_sync_manager import DomainSyncError, DomainSyncManager
from src.db_models.data_domains import DataDomain
from src.models.domain_sync import SyncAction
from src.tests.helpers import start_from_empty_tables


@pytest.fixture(autouse=True)
def _no_other_domains(db_session):
    """Import matches by name and export walks the top-level domains, both over
    the whole table: start each test from an empty one."""
    start_from_empty_tables(db_session, DataDomain)


class FakeUcClient:
    """In-memory stand-in for UcDomainsClient, logging every write in order."""

    def __init__(self, domains: Optional[List[UcDomain]] = None):
        self._domains: List[UcDomain] = list(domains or [])
        self.created: List[UcDomain] = []
        self.calls: List[tuple] = []
        self.policies: set = set()
        self.policy_limit: Optional[int] = None
        self.fail_domain: dict = {}  # tag_key -> exception raised by create_domain
        self._seq = 0

    def list_domains(self) -> List[UcDomain]:
        return list(self._domains)

    def ensure_tag_policy(self, tag_key) -> bool:
        if tag_key in self.policies:
            return False
        if self.policy_limit is not None and len(self.policies) >= self.policy_limit:
            raise UcDomainError("tag_policy_limit_reached", tag_key=tag_key)
        self.policies.add(tag_key)
        self.calls.append(("policy", tag_key))
        return True

    def create_domain(self, name, *, parent_domain_id=None, description=None, tag_key=None) -> UcDomain:
        assert tag_key in self.policies, "a domain needs its tag policy first"
        if tag_key in self.fail_domain:
            raise self.fail_domain[tag_key]
        self._seq += 1
        d = UcDomain(
            domain_id=f"uc-{self._seq}",
            name=name,
            tag_key=tag_key,
            description=description,
            parent_domain_id=parent_domain_id,
        )
        self._domains.append(d)
        self.created.append(d)
        self.calls.append(("domain", tag_key))
        return d


def _mk(db: Session, name: str, parent: Optional[DataDomain] = None, uc_domain_id: Optional[str] = None) -> DataDomain:
    d = DataDomain(
        name=name,
        parent_id=parent.id if parent else None,
        uc_domain_id=uc_domain_id,
        created_by="test@example.com",
    )
    db.add(d)
    db.flush()
    db.refresh(d)
    return d


def _by_name(db: Session, name: str) -> Optional[DataDomain]:
    return db.query(DataDomain).filter(DataDomain.name == name).first()


# ======================================================================
# Import: UC -> Ontos
# ======================================================================

def _uc_two_level():
    return [
        UcDomain(domain_id="r1", name="Sales", tag_key="Sales"),
        UcDomain(domain_id="r2", name="Marketing", tag_key="Marketing"),
        UcDomain(domain_id="s1", name="EMEA", tag_key="Sales/EMEA", parent_domain_id="r1"),
        UcDomain(domain_id="s2", name="APAC", tag_key="Sales/APAC", parent_domain_id="r1"),
    ]


def test_import_creates_two_level_tree_at_top_level(db_session: Session):
    mgr = DomainSyncManager(FakeUcClient(_uc_two_level()))
    result = mgr.execute_import(db=db_session, target_root_id=None, user_id="tester")

    assert result.created == 4
    assert result.matched == 0
    assert result.errors == 0

    sales = _by_name(db_session, "Sales")
    emea = _by_name(db_session, "EMEA")
    assert sales is not None and sales.parent_id is None
    assert sales.uc_domain_id == "r1"
    # subdomain nested under its root
    assert emea is not None and emea.parent_id == sales.id
    assert emea.uc_domain_id == "s1"

    # levels reported correctly
    levels = {(n.name, n.level) for n in result.nodes}
    assert ("Sales", 1) in levels and ("EMEA", 2) in levels


def test_import_is_idempotent_by_uc_domain_id(db_session: Session):
    client = FakeUcClient(_uc_two_level())
    mgr = DomainSyncManager(client)
    mgr.execute_import(db=db_session, target_root_id=None, user_id="tester")
    db_session.commit()

    # Re-run: everything should MATCH, nothing created.
    result2 = mgr.execute_import(db=db_session, target_root_id=None, user_id="tester")
    assert result2.created == 0
    assert result2.matched == 4
    assert db_session.query(DataDomain).count() == 4


def test_import_matches_existing_by_name_and_backfills_uc_id(db_session: Session):
    # Pre-existing Ontos domain with the same name but no uc_domain_id.
    _mk(db_session, "Sales")
    db_session.commit()

    mgr = DomainSyncManager(FakeUcClient([UcDomain(domain_id="r1", name="Sales", tag_key="Sales")]))
    result = mgr.execute_import(db=db_session, target_root_id=None, user_id="tester")

    assert result.matched == 1 and result.created == 0
    sales = _by_name(db_session, "Sales")
    assert sales.uc_domain_id == "r1"  # backfilled
    assert db_session.query(DataDomain).count() == 1


def test_import_under_target_root(db_session: Session):
    root = _mk(db_session, "Organization")
    db_session.commit()

    mgr = DomainSyncManager(FakeUcClient(_uc_two_level()))
    mgr.execute_import(db=db_session, target_root_id=uuid.UUID(root.id), user_id="tester")

    sales = _by_name(db_session, "Sales")
    assert sales.parent_id == root.id  # UC roots placed under chosen root


def test_import_preview_writes_nothing(db_session: Session):
    mgr = DomainSyncManager(FakeUcClient(_uc_two_level()))
    preview = mgr.preview_import(db=db_session, target_root_id=None)

    assert preview.to_create == 4
    assert preview.to_match == 0
    assert db_session.query(DataDomain).count() == 0  # nothing persisted


# ======================================================================
# Export: Ontos -> UC
# ======================================================================

def test_export_maps_levels_and_skips_too_deep(db_session: Session):
    # Ontos tree: Org -> L1 -> L2 -> L3 -> L4 -> L5 -> L6 (below the anchor, 6 levels)
    parent = _mk(db_session, "Org")
    for n in range(1, 7):
        parent = _mk(db_session, f"L{n}", parent=parent)
    db_session.commit()
    org = _by_name(db_session, "Org")

    client = FakeUcClient([])
    mgr = DomainSyncManager(client)
    result = mgr.execute_export(db=db_session, anchor_domain_id=uuid.UUID(org.id), user_id="tester")

    assert (result.created, result.skipped, result.errors) == (5, 1, 0)
    assert [d.tag_key for d in client.created] == [
        "L1", "L1/L2", "L1/L2/L3", "L1/L2/L3/L4", "L1/L2/L3/L4/L5",
    ]
    skip_node = next(n for n in result.nodes if n.name == "L6")
    assert skip_node.action == SyncAction.SKIP and skip_node.level == 6
    assert skip_node.reason_code == "too_deep"
    assert skip_node.reason_params == {"level": 6, "max": 5}

    # uc_domain_id written back onto the exported Ontos domains
    l1 = _by_name(db_session, "L1")
    db_session.refresh(l1)
    assert l1.uc_domain_id == client.created[0].domain_id


def test_export_no_anchor_uses_top_level(db_session: Session):
    top = _mk(db_session, "Finance")           # top-level -> UC root
    _mk(db_session, "Payroll", parent=top)      # child -> UC subdomain
    db_session.commit()

    client = FakeUcClient([])
    mgr = DomainSyncManager(client)
    result = mgr.execute_export(db=db_session, anchor_domain_id=None, user_id="tester")

    assert result.created == 2
    names = {d.name: d for d in client.created}
    assert names["Finance"].parent_domain_id is None
    assert names["Payroll"].parent_domain_id == names["Finance"].domain_id
    assert names["Payroll"].tag_key == "Finance/Payroll"


def test_export_idempotent_by_uc_domain_id(db_session: Session):
    top = _mk(db_session, "Finance", uc_domain_id="uc-existing")
    db_session.commit()

    # UC already has that domain.
    client = FakeUcClient([UcDomain(domain_id="uc-existing", name="Finance", tag_key="Finance")])
    mgr = DomainSyncManager(client)
    result = mgr.execute_export(db=db_session, anchor_domain_id=None, user_id="tester")

    assert result.matched == 1 and result.created == 0
    assert client.created == []  # nothing created on UC


def test_export_preview_writes_nothing(db_session: Session):
    org = _mk(db_session, "Org")
    _mk(db_session, "Sales", parent=org)
    db_session.commit()

    client = FakeUcClient([])
    mgr = DomainSyncManager(client)
    preview = mgr.preview_export(db=db_session, anchor_domain_id=uuid.UUID(org.id))

    assert preview.to_create == 1
    assert client.created == []  # no UC writes during preview


def test_export_unknown_anchor_raises(db_session: Session):
    mgr = DomainSyncManager(FakeUcClient([]))
    with pytest.raises(DomainSyncError) as raised:
        mgr.preview_export(db=db_session, anchor_domain_id=uuid.uuid4())
    assert raised.value.code == "anchor_not_found"


def test_export_ends_on_a_stored_loop(db_session: Session):
    # X -> Y -> X, stored by an older version: each domain is exported once (#1667)
    x = _mk(db_session, "X")
    y = _mk(db_session, "Y", parent=x)
    x.parent_id = y.id
    db_session.commit()

    mgr = DomainSyncManager(FakeUcClient([]))
    preview = mgr.preview_export(db=db_session, anchor_domain_id=uuid.UUID(x.id))

    assert sorted((n.name, n.level) for n in preview.nodes) == [("X", 2), ("Y", 1)]


# ======================================================================
# #2180: depth, tag policies, tag keys, rename, general domain
# ======================================================================

def _ontos_chain(db: Session, depth: int) -> List[DataDomain]:
    """A top-level chain D1 -> D2 -> ... -> D<depth> (D1 is level 1 without anchor)."""
    chain: List[DataDomain] = []
    parent = None
    for n in range(1, depth + 1):
        parent = _mk(db, f"D{n}", parent=parent)
        chain.append(parent)
    db.commit()
    return chain


def _uc_chain(depth: int) -> List[UcDomain]:
    """A UC chain D1 -> D2 -> ... with ``{parent}/{name}`` tag keys, as UC stores them."""
    out: List[UcDomain] = []
    for n in range(1, depth + 1):
        out.append(UcDomain(
            domain_id=f"uc{n}",
            name=f"D{n}",
            tag_key="/".join(f"D{k}" for k in range(1, n + 1)),
            parent_domain_id=f"uc{n - 1}" if n > 1 else None,
        ))
    return out


@pytest.mark.parametrize("depth", [1, 2, 3, 4, 5, 6])
def test_export_walks_up_to_five_levels_and_reports_the_rest(db_session: Session, depth):
    _ontos_chain(db_session, depth)
    client = FakeUcClient([])

    result = DomainSyncManager(client).execute_export(
        db=db_session, anchor_domain_id=None, user_id="tester"
    )

    exported = min(depth, 5)
    assert result.created == exported
    assert result.skipped == depth - exported
    assert result.errors == 0
    assert [d.tag_key for d in client.created] == [
        "/".join(f"D{k}" for k in range(1, n + 1)) for n in range(1, exported + 1)
    ]
    # each subdomain hangs under the UC domain created just before it
    for prev, cur in zip(client.created, client.created[1:]):
        assert cur.parent_domain_id == prev.domain_id
    assert [n.level for n in result.nodes] == list(range(1, depth + 1))
    if depth > 5:
        (warning,) = result.nodes[5:]
        assert warning.reason_code == "too_deep"


@pytest.mark.parametrize("depth", [1, 2, 3, 4, 5, 6, 7])
def test_import_walks_up_to_five_levels_and_reports_the_rest(db_session: Session, depth):
    client = FakeUcClient(_uc_chain(depth))

    result = DomainSyncManager(client).execute_import(
        db=db_session, target_root_id=None, user_id="tester"
    )

    imported = min(depth, 5)
    assert result.created == imported
    assert result.skipped == depth - imported
    assert db_session.query(DataDomain).count() == imported
    for n in range(2, imported + 1):
        child, parent = _by_name(db_session, f"D{n}"), _by_name(db_session, f"D{n - 1}")
        assert child.parent_id == parent.id
    skipped = [x for x in result.nodes if x.action == SyncAction.SKIP]
    assert [x.level for x in skipped] == list(range(6, depth + 1))
    assert all(x.reason_code == "too_deep" for x in skipped)


def test_import_preview_reports_the_levels_it_would_skip(db_session: Session):
    preview = DomainSyncManager(FakeUcClient(_uc_chain(6))).preview_import(
        db=db_session, target_root_id=None
    )

    assert (preview.to_create, preview.to_skip) == (5, 1)
    assert [w.code for w in preview.warnings] == ["too_deep_summary"]
    assert preview.warnings[0].params == {"total": 1, "max": 5}
    assert db_session.query(DataDomain).count() == 0


def test_export_creates_the_tag_policy_before_each_domain(db_session: Session):
    _ontos_chain(db_session, 3)
    client = FakeUcClient([])

    DomainSyncManager(client).execute_export(db=db_session, anchor_domain_id=None, user_id="t")

    assert client.calls == [
        ("policy", "D1"), ("domain", "D1"),
        ("policy", "D1/D2"), ("domain", "D1/D2"),
        ("policy", "D1/D2/D3"), ("domain", "D1/D2/D3"),
    ]


def test_export_reuses_an_existing_tag_policy(db_session: Session):
    _ontos_chain(db_session, 1)
    client = FakeUcClient([])
    client.policies.add("D1")

    result = DomainSyncManager(client).execute_export(
        db=db_session, anchor_domain_id=None, user_id="t"
    )

    assert result.created == 1 and result.errors == 0
    assert client.calls == [("domain", "D1")]  # no policy created


def test_export_matches_an_existing_subdomain_by_its_tag_key(db_session: Session):
    _ontos_chain(db_session, 2)
    client = FakeUcClient(_uc_chain(2))

    result = DomainSyncManager(client).execute_export(
        db=db_session, anchor_domain_id=None, user_id="t"
    )

    assert (result.created, result.matched) == (0, 2)
    assert client.calls == []
    assert _by_name(db_session, "D2").uc_domain_id == "uc2"


def test_export_preview_shows_tag_keys_and_writes_nothing(db_session: Session):
    _ontos_chain(db_session, 2)
    client = FakeUcClient([])

    preview = DomainSyncManager(client).preview_export(db=db_session, anchor_domain_id=None)

    assert [n.tag_key for n in preview.nodes] == ["D1", "D1/D2"]
    assert client.calls == []


def test_export_reports_the_tag_policy_limit_with_a_code(db_session: Session):
    _ontos_chain(db_session, 3)
    client = FakeUcClient([])
    client.policy_limit = 1  # room for D1 only

    result = DomainSyncManager(client).execute_export(
        db=db_session, anchor_domain_id=None, user_id="t"
    )

    assert result.created == 1 and result.errors == 2
    d2, d3 = result.nodes[1:]
    assert d2.action == SyncAction.ERROR and d2.reason_code == "tag_policy_limit_reached"
    assert d2.reason_params == {"tag_key": "D1/D2"}
    # the child of a failed domain is not tried; the real UC error text is never shown
    assert d3.action == SyncAction.ERROR and d3.reason_code == "parent_unavailable"
    assert "maximum number" not in " ".join(result.error_messages)
    assert _by_name(db_session, "D2").uc_domain_id is None
    assert _by_name(db_session, "D1").uc_domain_id is not None  # the successful part is kept


def test_export_reports_a_missing_tag_policy_with_a_code(db_session: Session):
    _ontos_chain(db_session, 1)
    client = FakeUcClient([])
    client.fail_domain["D1"] = UcDomainError("tag_policy_missing", tag_key="D1")

    result = DomainSyncManager(client).execute_export(
        db=db_session, anchor_domain_id=None, user_id="t"
    )

    (node,) = result.nodes
    assert node.action == SyncAction.ERROR and node.reason_code == "tag_policy_missing"
    assert node.reason_params == {"tag_key": "D1"}


def test_export_reports_a_rejected_tag_pattern_with_a_code(db_session: Session):
    _ontos_chain(db_session, 2)
    client = FakeUcClient([])
    client.fail_domain["D1/D2"] = UcDomainError("tag_pattern_rejected", tag_key="D1/D2")

    result = DomainSyncManager(client).execute_export(
        db=db_session, anchor_domain_id=None, user_id="t"
    )

    assert (result.created, result.errors) == (1, 1)
    assert result.nodes[1].reason_code == "tag_pattern_rejected"


def test_export_never_puts_an_unknown_error_text_in_the_result(db_session: Session):
    _ontos_chain(db_session, 1)
    client = FakeUcClient([])
    client.fail_domain["D1"] = RuntimeError("secret internal detail https://host/x")

    result = DomainSyncManager(client).execute_export(
        db=db_session, anchor_domain_id=None, user_id="t"
    )

    (node,) = result.nodes
    assert node.reason_code == "uc_domain_failed"
    assert "secret" not in (node.reason or "") + " ".join(result.error_messages)


def test_export_reports_a_permission_refusal_with_a_code(db_session: Session):
    _ontos_chain(db_session, 1)
    client = FakeUcClient([])
    client.fail_domain["D1"] = DomainPermissionError("denied")

    result = DomainSyncManager(client).execute_export(
        db=db_session, anchor_domain_id=None, user_id="t"
    )

    assert result.nodes[0].reason_code == "domain_permission_denied"


def test_export_skips_a_name_with_a_slash_and_what_hangs_under_it(db_session: Session):
    top = _mk(db_session, "A/B")
    _mk(db_session, "Child", parent=top)
    db_session.commit()
    client = FakeUcClient([])

    result = DomainSyncManager(client).execute_export(
        db=db_session, anchor_domain_id=None, user_id="t"
    )

    assert client.calls == []
    assert [(n.name, n.reason_code) for n in result.nodes] == [
        ("A/B", "name_has_separator"), ("Child", "parent_skipped"),
    ]


def test_export_reports_a_rename_as_not_propagated_and_matches_by_uc_id(db_session: Session):
    # The Ontos domain was renamed after it was linked; UC keeps the tag key 'Sales'.
    _mk(db_session, "Revenue", uc_domain_id="r1")
    db_session.commit()
    client = FakeUcClient([UcDomain(domain_id="r1", name="Sales", tag_key="Sales")])

    result = DomainSyncManager(client).execute_export(
        db=db_session, anchor_domain_id=None, user_id="t"
    )

    (node,) = result.nodes
    assert node.action == SyncAction.MATCH and node.uc_domain_id == "r1"
    assert node.reason_code == "rename_not_propagated"
    assert node.reason_params["uc_name"] == "Sales"
    assert client.calls == []  # nothing is sent to UC
    assert (result.created, result.matched, result.errors) == (0, 1, 0)


def test_export_builds_the_child_key_from_the_uc_tag_of_a_renamed_parent(db_session: Session):
    top = _mk(db_session, "Revenue", uc_domain_id="r1")
    _mk(db_session, "Tax", parent=top)
    db_session.commit()
    client = FakeUcClient([UcDomain(domain_id="r1", name="Sales", tag_key="Sales")])

    DomainSyncManager(client).execute_export(db=db_session, anchor_domain_id=None, user_id="t")

    assert client.calls == [("policy", "Sales/Tax"), ("domain", "Sales/Tax")]
    assert client.created[0].parent_domain_id == "r1"


GENERAL = UcDomain(
    domain_id="general-id", name="system.general_domain", tag_key="system.general_domain"
)


def test_import_skips_the_general_domain(db_session: Session):
    client = FakeUcClient([GENERAL, UcDomain(domain_id="r1", name="Sales", tag_key="Sales")])

    result = DomainSyncManager(client).execute_import(
        db=db_session, target_root_id=None, user_id="t"
    )

    assert (result.created, result.skipped) == (1, 1)
    node = next(n for n in result.nodes if n.uc_domain_id == "general-id")
    assert node.action == SyncAction.SKIP and node.reason_code == "general_domain"
    assert _by_name(db_session, "system.general_domain") is None


def test_export_leaves_the_general_domain_alone(db_session: Session):
    top = _mk(db_session, "system.general_domain")
    _mk(db_session, "Sub", parent=top)
    db_session.commit()
    client = FakeUcClient([GENERAL])

    result = DomainSyncManager(client).execute_export(
        db=db_session, anchor_domain_id=None, user_id="t"
    )

    assert client.calls == []
    assert [(n.name, n.action, n.reason_code) for n in result.nodes] == [
        ("system.general_domain", SyncAction.SKIP, "general_domain"),
        ("Sub", SyncAction.SKIP, "general_domain_parent"),
    ]
    assert _by_name(db_session, "system.general_domain").uc_domain_id is None


def test_import_names_a_subdomain_by_the_last_tag_segment(db_session: Session):
    client = FakeUcClient([
        UcDomain(domain_id="r", name="Finance", tag_key="Finance"),
        UcDomain(domain_id="s", name="Tax", tag_key="Finance/Tax", parent_domain_id="r"),
    ])

    DomainSyncManager(client).execute_import(db=db_session, target_root_id=None, user_id="t")

    assert _by_name(db_session, "Finance/Tax") is None
    tax = _by_name(db_session, "Tax")
    assert tax.parent_id == _by_name(db_session, "Finance").id
    assert tax.uc_domain_id == "s"


def test_import_skips_a_subdomain_whose_name_belongs_to_another_uc_domain(db_session: Session):
    # Ontos names are unique: Finance/Tax takes 'Tax', so Legal/Tax cannot also be 'Tax'.
    client = FakeUcClient([
        UcDomain(domain_id="a", name="Finance", tag_key="Finance"),
        UcDomain(domain_id="b", name="Legal", tag_key="Legal"),
        UcDomain(domain_id="a1", name="Tax", tag_key="Finance/Tax", parent_domain_id="a"),
        UcDomain(domain_id="b1", name="Tax", tag_key="Legal/Tax", parent_domain_id="b"),
        UcDomain(domain_id="b2", name="Fees", tag_key="Legal/Tax/Fees", parent_domain_id="b1"),
    ])

    result = DomainSyncManager(client).execute_import(
        db=db_session, target_root_id=None, user_id="t"
    )

    assert db_session.query(DataDomain).filter(DataDomain.name == "Tax").count() == 1
    clash = next(n for n in result.nodes if n.uc_domain_id == "b1")
    assert clash.action == SyncAction.SKIP and clash.reason_code == "name_in_use"
    fees = next(n for n in result.nodes if n.uc_domain_id == "b2")
    assert fees.action == SyncAction.SKIP and fees.reason_code == "parent_skipped"


def test_import_reports_a_domain_whose_parent_is_not_in_the_list(db_session: Session):
    client = FakeUcClient([
        UcDomain(domain_id="o", name="Orphan", tag_key="Gone/Orphan", parent_domain_id="gone"),
    ])

    result = DomainSyncManager(client).execute_import(
        db=db_session, target_root_id=None, user_id="t"
    )

    (node,) = result.nodes
    assert node.action == SyncAction.SKIP and node.reason_code == "parent_unreachable"
    assert db_session.query(DataDomain).count() == 0


def test_a_round_trip_of_a_five_level_tree_is_stable(db_session: Session):
    _ontos_chain(db_session, 5)
    client = FakeUcClient([])
    mgr = DomainSyncManager(client)
    mgr.execute_export(db=db_session, anchor_domain_id=None, user_id="t")
    db_session.commit()

    again = mgr.execute_export(db=db_session, anchor_domain_id=None, user_id="t")
    imported = mgr.execute_import(db=db_session, target_root_id=None, user_id="t")

    assert (again.created, again.matched) == (0, 5)
    assert (imported.created, imported.matched, imported.skipped) == (0, 5, 0)


# ======================================================================
# Review of #2197: import claims, preview parents
# ======================================================================

def _uc_two_taxes():
    return [
        UcDomain(domain_id="f", name="Finance", tag_key="Finance"),
        UcDomain(domain_id="l", name="Legal", tag_key="Legal"),
        UcDomain(domain_id="f1", name="Tax", tag_key="Finance/Tax", parent_domain_id="f"),
        UcDomain(domain_id="l1", name="Tax", tag_key="Legal/Tax", parent_domain_id="l"),
    ]


def test_import_preview_and_apply_agree_on_a_duplicate_leaf_name(db_session: Session):
    # An unlinked Ontos 'Tax': only the first UC 'Tax' can take it, in the preview too
    _mk(db_session, "Tax")
    db_session.commit()
    mgr = DomainSyncManager(FakeUcClient(_uc_two_taxes()))

    preview = mgr.preview_import(db=db_session, target_root_id=None)
    result = mgr.execute_import(db=db_session, target_root_id=None, user_id="t")

    def plan(nodes):
        return [(n.uc_domain_id, n.action, n.reason_code) for n in nodes]

    assert plan(preview.nodes) == plan(result.nodes)
    clash = next(n for n in preview.nodes if n.uc_domain_id == "l1")
    assert clash.action == SyncAction.SKIP and clash.reason_code == "name_in_use"
    assert preview.to_match == 1


def test_import_gives_a_name_to_the_root_before_a_deeper_domain(db_session: Session):
    # Depth-first, Finance/Tax would take 'Tax' before the root Tax is reached
    client = FakeUcClient([
        UcDomain(domain_id="f", name="Finance", tag_key="Finance"),
        UcDomain(domain_id="f1", name="Tax", tag_key="Finance/Tax", parent_domain_id="f"),
        UcDomain(domain_id="t", name="Tax", tag_key="Tax"),
    ])

    result = DomainSyncManager(client).execute_import(
        db=db_session, target_root_id=None, user_id="t"
    )

    assert _by_name(db_session, "Tax").uc_domain_id == "t"
    sub = next(n for n in result.nodes if n.uc_domain_id == "f1")
    assert sub.action == SyncAction.SKIP and sub.reason_code == "name_in_use"
    # still listed in tree order: each domain right above its subdomains
    assert [n.uc_domain_id for n in result.nodes] == ["f", "f1", "t"]


def test_import_preview_names_the_parent_of_a_domain_under_a_planned_one(db_session: Session):
    preview = DomainSyncManager(FakeUcClient(_uc_chain(3))).preview_import(
        db=db_session, target_root_id=None
    )

    assert [(n.name, n.action, n.parent_name) for n in preview.nodes] == [
        ("D1", SyncAction.CREATE, None),
        ("D2", SyncAction.CREATE, "D1"),
        ("D3", SyncAction.CREATE, "D2"),
    ]


def test_import_reports_a_by_name_match_under_another_parent(db_session: Session):
    # Ontos names are unique, so an unlinked 'Tax' under Legal is the only candidate for
    # Finance/Tax: it is linked where it is, and the node says so.
    legal = _mk(db_session, "Legal")
    _mk(db_session, "Tax", parent=legal)
    _mk(db_session, "Finance")
    db_session.commit()
    client = FakeUcClient([
        UcDomain(domain_id="f", name="Finance", tag_key="Finance"),
        UcDomain(domain_id="f1", name="Tax", tag_key="Finance/Tax", parent_domain_id="f"),
    ])
    mgr = DomainSyncManager(client)

    preview = mgr.preview_import(db=db_session, target_root_id=None)
    result = mgr.execute_import(db=db_session, target_root_id=None, user_id="t")

    for nodes in (preview.nodes, result.nodes):
        finance, tax = nodes
        assert (finance.action, finance.reason_code) == (SyncAction.MATCH, None)
        assert (tax.action, tax.reason_code) == (SyncAction.MATCH, "name_matched_other_parent")
        assert tax.reason_params == {"name": "Tax"}
    tax = _by_name(db_session, "Tax")
    assert tax.uc_domain_id == "f1" and tax.parent_id == legal.id


def test_import_preview_reports_a_by_name_match_under_a_planned_parent(db_session: Session):
    _mk(db_session, "Tax")
    db_session.commit()
    client = FakeUcClient([
        UcDomain(domain_id="f", name="Finance", tag_key="Finance"),
        UcDomain(domain_id="f1", name="Tax", tag_key="Finance/Tax", parent_domain_id="f"),
    ])

    preview = DomainSyncManager(client).preview_import(db=db_session, target_root_id=None)

    assert [(n.action, n.reason_code) for n in preview.nodes] == [
        (SyncAction.CREATE, None), (SyncAction.MATCH, "name_matched_other_parent"),
    ]


def test_import_adds_no_note_to_a_domain_linked_by_id_under_another_parent(db_session: Session):
    # Linked earlier (by its UC id) and then moved in Ontos: a known link, not a guess
    org = _mk(db_session, "Org")
    _mk(db_session, "Sales", parent=org, uc_domain_id="r1")
    db_session.commit()
    client = FakeUcClient([UcDomain(domain_id="r1", name="Sales", tag_key="Sales")])

    result = DomainSyncManager(client).execute_import(
        db=db_session, target_root_id=None, user_id="t"
    )

    (node,) = result.nodes
    assert (node.action, node.reason_code) == (SyncAction.MATCH, None)


def test_import_reports_an_unreachable_domain_at_its_tag_key_level(db_session: Session):
    client = FakeUcClient([
        UcDomain(domain_id="o", name="Deep", tag_key="Gone/A/B/Deep", parent_domain_id="gone"),
    ])

    result = DomainSyncManager(client).execute_import(
        db=db_session, target_root_id=None, user_id="t"
    )

    (node,) = result.nodes
    assert (node.level, node.reason_code) == (4, "parent_unreachable")


def test_import_reports_a_parent_loop_as_a_loop(db_session: Session):
    client = FakeUcClient([
        UcDomain(domain_id="x", name="X", tag_key="Y/X", parent_domain_id="y"),
        UcDomain(domain_id="y", name="Y", tag_key="X/Y", parent_domain_id="x"),
        UcDomain(domain_id="z", name="Z", tag_key="Y/X/Z", parent_domain_id="x"),
    ])

    result = DomainSyncManager(client).execute_import(
        db=db_session, target_root_id=None, user_id="t"
    )

    assert sorted((n.name, n.level, n.reason_code) for n in result.nodes) == [
        ("X", 2, "parent_loop"), ("Y", 2, "parent_loop"), ("Z", 3, "parent_loop"),
    ]
    assert db_session.query(DataDomain).count() == 0


# ======================================================================
# Review of #2197: export matching
# ======================================================================

def test_export_replaces_a_stale_link_when_the_tag_key_matches(db_session: Session):
    # The stored UC id no longer exists (domain deleted and created again in UC)
    _mk(db_session, "Sales", uc_domain_id="gone")
    db_session.commit()
    client = FakeUcClient([UcDomain(domain_id="r2", name="Sales", tag_key="Sales")])

    result = DomainSyncManager(client).execute_export(
        db=db_session, anchor_domain_id=None, user_id="t"
    )

    assert (result.matched, result.created) == (1, 0)
    assert _by_name(db_session, "Sales").uc_domain_id == "r2"


def test_export_matches_a_name_that_differs_only_in_case_without_a_rename(db_session: Session):
    _mk(db_session, "sales")
    _mk(db_session, "finance", uc_domain_id="r2")
    db_session.commit()
    client = FakeUcClient([
        UcDomain(domain_id="r1", name="Sales", tag_key="Sales"),
        UcDomain(domain_id="r2", name="Finance", tag_key="Finance"),
    ])

    result = DomainSyncManager(client).execute_export(
        db=db_session, anchor_domain_id=None, user_id="t"
    )

    assert [(n.name, n.action, n.reason_code) for n in result.nodes] == [
        ("finance", SyncAction.MATCH, None), ("sales", SyncAction.MATCH, None),
    ]


def test_export_lets_only_one_ontos_domain_take_a_uc_domain(db_session: Session):
    # 'Turnover' holds r1 by its stored id; 'Sales' comes first and would match r1 again
    # by tag key. The stored link wins.
    _mk(db_session, "Turnover", uc_domain_id="r1")
    _mk(db_session, "Sales")
    db_session.commit()
    client = FakeUcClient([UcDomain(domain_id="r1", name="Sales", tag_key="Sales")])

    result = DomainSyncManager(client).execute_export(
        db=db_session, anchor_domain_id=None, user_id="t"
    )

    sales, turnover = result.nodes
    assert (sales.action, sales.reason_code) == (SyncAction.SKIP, "uc_domain_taken")
    assert sales.reason_params == {"tag_key": "Sales", "name": "Turnover"}
    assert (turnover.action, turnover.reason_code) == (
        SyncAction.MATCH, "rename_not_propagated")
    assert _by_name(db_session, "Sales").uc_domain_id is None
    assert client.calls == []


def test_export_lets_only_the_first_of_two_copies_of_a_link_take_it(db_session: Session):
    _mk(db_session, "Alpha", uc_domain_id="r1")
    _mk(db_session, "Beta", uc_domain_id="r1")
    db_session.commit()
    client = FakeUcClient([UcDomain(domain_id="r1", name="Alpha", tag_key="Alpha")])

    result = DomainSyncManager(client).execute_export(
        db=db_session, anchor_domain_id=None, user_id="t"
    )

    assert [(n.name, n.action, n.reason_code) for n in result.nodes] == [
        ("Alpha", SyncAction.MATCH, None), ("Beta", SyncAction.SKIP, "uc_domain_taken"),
    ]


def test_export_matches_a_linked_domain_renamed_with_a_slash_by_its_id(db_session: Session):
    top = _mk(db_session, "Sales/EMEA", uc_domain_id="r1")
    _mk(db_session, "Tax", parent=top)
    db_session.commit()
    client = FakeUcClient([UcDomain(domain_id="r1", name="Sales", tag_key="Sales")])

    result = DomainSyncManager(client).execute_export(
        db=db_session, anchor_domain_id=None, user_id="t"
    )

    assert [(n.name, n.action, n.reason_code) for n in result.nodes] == [
        ("Sales/EMEA", SyncAction.MATCH, "rename_not_propagated"),
        ("Tax", SyncAction.CREATE, None),
    ]
    assert client.calls == [("policy", "Sales/Tax"), ("domain", "Sales/Tax")]


def test_export_reports_a_domain_moved_in_ontos_as_not_propagated(db_session: Session):
    # Tax was linked under Finance, then moved under Legal in Ontos
    _mk(db_session, "Finance", uc_domain_id="f")
    legal = _mk(db_session, "Legal", uc_domain_id="l")
    _mk(db_session, "Tax", parent=legal, uc_domain_id="f1")
    db_session.commit()
    client = FakeUcClient([
        UcDomain(domain_id="f", name="Finance", tag_key="Finance"),
        UcDomain(domain_id="l", name="Legal", tag_key="Legal"),
        UcDomain(domain_id="f1", name="Tax", tag_key="Finance/Tax", parent_domain_id="f"),
    ])

    for run in ("preview_export", "execute_export"):
        kwargs = {"user_id": "t"} if run == "execute_export" else {}
        result = getattr(DomainSyncManager(client), run)(
            db=db_session, anchor_domain_id=None, **kwargs)
        tax = next(n for n in result.nodes if n.name == "Tax")
        assert (tax.action, tax.reason_code) == (SyncAction.MATCH, "move_not_propagated")
        assert tax.reason_params["tag_key"] == "Finance/Tax"
        assert [n.reason_code for n in result.nodes if n.name != "Tax"] == [None, None]
    assert client.calls == []


def test_export_reports_a_top_level_domain_linked_to_a_uc_subdomain_as_moved(db_session: Session):
    _mk(db_session, "Tax", uc_domain_id="f1")
    db_session.commit()
    client = FakeUcClient([
        UcDomain(domain_id="f", name="Finance", tag_key="Finance"),
        UcDomain(domain_id="f1", name="Tax", tag_key="Finance/Tax", parent_domain_id="f"),
    ])

    (node,) = DomainSyncManager(client).preview_export(db=db_session, anchor_domain_id=None).nodes

    assert (node.level, node.reason_code) == (2, "move_not_propagated")


def test_export_counts_levels_in_uc_below_a_parent_that_sits_deeper_there(db_session: Session):
    # Ontos A (level 1) is linked to a UC domain at level 4: B is UC level 5, C would be 6
    a = _mk(db_session, "A", uc_domain_id="w")
    b = _mk(db_session, "B", parent=a)
    _mk(db_session, "C", parent=b)
    db_session.commit()
    chain = _uc_chain(3) + [
        UcDomain(domain_id="w", name="A", tag_key="D1/D2/D3/A", parent_domain_id="uc3"),
    ]
    client = FakeUcClient(chain)

    result = DomainSyncManager(client).execute_export(
        db=db_session, anchor_domain_id=None, user_id="t"
    )

    assert [(n.name, n.level, n.action, n.reason_code) for n in result.nodes] == [
        ("A", 4, SyncAction.MATCH, "move_not_propagated"),
        ("B", 5, SyncAction.CREATE, None),
        ("C", 6, SyncAction.SKIP, "too_deep"),
    ]
    assert [d.tag_key for d in client.created] == ["D1/D2/D3/A/B"]


def test_export_matches_a_linked_domain_under_a_parent_that_sits_deeper_in_uc(db_session: Session):
    # A is linked at UC level 5; its Ontos child B is linked to a UC domain at level 2
    a = _mk(db_session, "A", uc_domain_id="w")
    b = _mk(db_session, "B", parent=a, uc_domain_id="b")
    _mk(db_session, "C", parent=b)
    db_session.commit()
    chain = _uc_chain(4) + [
        UcDomain(domain_id="w", name="A", tag_key="D1/D2/D3/D4/A", parent_domain_id="uc4"),
        UcDomain(domain_id="b", name="B", tag_key="D1/B", parent_domain_id="uc1"),
    ]

    for run in ("preview_export", "execute_export"):
        kwargs = {"user_id": "t"} if run == "execute_export" else {}
        client = FakeUcClient(list(chain))
        result = getattr(DomainSyncManager(client), run)(
            db=db_session, anchor_domain_id=None, **kwargs)

        assert [(n.name, n.level, n.action, n.reason_code) for n in result.nodes] == [
            ("A", 5, SyncAction.MATCH, "move_not_propagated"),
            ("B", 2, SyncAction.MATCH, "move_not_propagated"),
            ("C", 3, SyncAction.CREATE, None),
        ]


def test_export_stops_calling_uc_after_the_first_permission_refusal(db_session: Session):
    for name in ("A", "B", "C"):
        _mk(db_session, name)
    _mk(db_session, "Linked", uc_domain_id="r1")
    db_session.commit()
    client = FakeUcClient([UcDomain(domain_id="r1", name="Linked", tag_key="Linked")])
    client.fail_domain["A"] = DomainPermissionError("denied")

    result = DomainSyncManager(client).execute_export(
        db=db_session, anchor_domain_id=None, user_id="t"
    )

    assert client.calls == [("policy", "A")]  # B and C are not tried
    assert [(n.name, n.action, n.reason_code) for n in result.nodes] == [
        ("A", SyncAction.ERROR, "domain_permission_denied"),
        ("B", SyncAction.ERROR, "domain_permission_denied"),
        ("C", SyncAction.ERROR, "domain_permission_denied"),
        ("Linked", SyncAction.MATCH, None),
    ]


def test_a_rejected_tag_key_of_a_root_domain_is_not_described_as_a_subdomain(db_session: Session):
    # UC answers with the same pattern error for a root name with '-' or '.'
    _mk(db_session, "Sales-EU")
    db_session.commit()
    client = FakeUcClient([])
    client.fail_domain["Sales-EU"] = UcDomainError("tag_pattern_rejected", tag_key="Sales-EU")

    result = DomainSyncManager(client).execute_export(
        db=db_session, anchor_domain_id=None, user_id="t"
    )

    (node,) = result.nodes
    assert node.reason_code == "tag_pattern_rejected"
    assert "Sales-EU" in node.reason and "subdomain" not in node.reason


def test_import_relinks_a_same_name_domain_whose_link_is_stale(db_session: Session):
    # 'Sales' points to a UC domain that no longer exists (deleted and created again)
    _mk(db_session, "Sales", uc_domain_id="gone")
    db_session.commit()
    mgr = DomainSyncManager(FakeUcClient([UcDomain(domain_id="r2", name="Sales", tag_key="Sales")]))

    preview = mgr.preview_import(db=db_session, target_root_id=None)
    result = mgr.execute_import(db=db_session, target_root_id=None, user_id="t")

    for nodes in (preview.nodes, result.nodes):
        (node,) = nodes
        assert (node.action, node.reason_code) == (SyncAction.MATCH, None)
    assert _by_name(db_session, "Sales").uc_domain_id == "r2"
    assert db_session.query(DataDomain).count() == 1


def test_import_claims_the_name_a_renamed_linked_domain_keeps(db_session: Session):
    # Ontos 'Revenue' is linked to UC 'Sales'; the later UC Finance/Sales is a new domain
    _mk(db_session, "Revenue", uc_domain_id="r1")
    db_session.commit()
    client = FakeUcClient([
        UcDomain(domain_id="r1", name="Sales", tag_key="Sales"),
        UcDomain(domain_id="f", name="Finance", tag_key="Finance"),
        UcDomain(domain_id="f1", name="Sales", tag_key="Finance/Sales", parent_domain_id="f"),
        UcDomain(domain_id="f2", name="Revenue", tag_key="Finance/Revenue", parent_domain_id="f"),
    ])
    mgr = DomainSyncManager(client)

    preview = mgr.preview_import(db=db_session, target_root_id=None)
    result = mgr.execute_import(db=db_session, target_root_id=None, user_id="t")

    for nodes in (preview.nodes, result.nodes):
        plan = {n.uc_domain_id: (n.action, n.reason_code) for n in nodes}
        assert plan["f1"] == (SyncAction.CREATE, None)
        assert plan["f2"] == (SyncAction.SKIP, "name_in_use")
    assert _by_name(db_session, "Revenue").uc_domain_id == "r1"
    assert _by_name(db_session, "Sales").uc_domain_id == "f1"


def test_import_still_skips_a_name_held_through_a_live_link(db_session: Session):
    _mk(db_session, "Sales", uc_domain_id="r1")
    db_session.commit()
    client = FakeUcClient([
        UcDomain(domain_id="r1", name="Revenue", tag_key="Revenue"),
        UcDomain(domain_id="r2", name="Sales", tag_key="Sales"),
    ])
    mgr = DomainSyncManager(client)

    preview = mgr.preview_import(db=db_session, target_root_id=None)
    result = mgr.execute_import(db=db_session, target_root_id=None, user_id="t")

    for nodes in (preview.nodes, result.nodes):
        sales = next(n for n in nodes if n.uc_domain_id == "r2")
        assert (sales.action, sales.reason_code) == (SyncAction.SKIP, "name_in_use")
    assert _by_name(db_session, "Sales").uc_domain_id == "r1"
