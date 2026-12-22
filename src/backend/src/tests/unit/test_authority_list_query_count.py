"""The Authority Relation and Authority Policy lists don't query per row (#1294).

A list loads what each row reads once (``prefetch_relations`` / ``prefetch_policies``), so
the query count stays the same for 3 rows and for 6. The list read equals the single-row
read, field for field.
"""
from datetime import datetime, timedelta, timezone

from sqlalchemy import event

from src.controller.authority_policy_manager import AuthorityPolicyManager
from src.controller.authority_resolution_manager import AuthorityResolutionManager
from src.models.authority_policy import AuthorityPolicyCreate, PolicyClause
from src.models.authority_resolution import AuthorityRelationCreate, CriterionInput

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


def _relation(mgr, db, slug, policy_id=None):
    kwargs = {}
    if policy_id:
        kwargs["authority_policy_id"] = policy_id
        kwargs["policy_clause_refs"] = ["§7.1"]
    return mgr.create_relation(db, AuthorityRelationCreate(
        name=f"AR {slug}", slug=slug,
        domain_context={"scope": [], "params": {}},
        rule={"permission": {"constraint": [{"leftOperand": "payAmount", "operator": "lteq", "rightOperand": 5}]}},
        criteria=[CriterionInput(name="Limit", rule="ASSERT obj.value <= 5")],
        **kwargs,
    ))


class _Counter:
    def __init__(self, db):
        self.connection = db.connection()
        self.count = 0

    def _before(self, conn, cursor, statement, *args):
        self.count += 1

    def __enter__(self):
        event.listen(self.connection, "before_cursor_execute", self._before)
        return self

    def __exit__(self, *exc):
        event.remove(self.connection, "before_cursor_execute", self._before)


def _relation_list_queries(mgr, db, rows):
    relations = mgr.list_relations(db)[:rows]
    with _Counter(db) as counter:
        prefetch = mgr.prefetch_relations(db, relations)
        for relation in relations:
            mgr.to_read_dict(db, relation, include_state=False, prefetch=prefetch)
    return counter.count


def test_the_relation_list_queries_do_not_grow_with_the_rows(db_session):
    mgr = AuthorityResolutionManager()
    for i in range(6):
        _relation(mgr, db_session, f"list-count-{i}")
    db_session.commit()
    three = _relation_list_queries(mgr, db_session, 3)
    six = _relation_list_queries(mgr, db_session, 6)
    assert six == three, f"per-row reads: 3 rows cost {three} queries, 6 rows cost {six}"


def test_the_prefetched_relation_read_equals_the_single_row_read(db_session):
    mgr = AuthorityResolutionManager()
    for i in range(3):
        _relation(mgr, db_session, f"list-parity-{i}")
    db_session.commit()
    relations = mgr.list_relations(db_session)
    prefetch = mgr.prefetch_relations(db_session, relations)
    for relation in relations:
        listed = mgr.to_read_dict(db_session, relation, include_state=False, prefetch=prefetch)
        single = mgr.to_read_dict(db_session, relation, include_state=False)
        # The list keeps ``editable`` (the edit dialog locks on it); the single read without
        # state leaves it out, so compare it to ``is_editable`` directly.
        assert listed.pop("editable") == mgr.is_editable(db_session, relation)
        single.pop("editable")
        assert listed == single


def test_the_prefetched_policy_read_equals_the_single_row_read_and_does_not_grow(db_session):
    pm = AuthorityPolicyManager()
    mgr = AuthorityResolutionManager()
    policies = []
    for i in range(6):
        policies.append(pm.create_policy(db_session, AuthorityPolicyCreate(
            policy_key=f"POL-{i}", title=f"Policy {i}", summary="Board-approved.",
            valid_from=NOW - timedelta(days=400),
            clauses=[PolicyClause(ref="§7.1", title="Award", text="The CPO may award.")],
        )))
    _relation(mgr, db_session, "policy-citer", policy_id=policies[0].id)
    db_session.commit()

    def count(rows):
        listed = pm.list_policies(db_session)[:rows]
        with _Counter(db_session) as counter:
            prefetch = pm.prefetch_policies(db_session, listed)
            reads = [pm.to_read_dict(db_session, p, prefetch=prefetch) for p in listed]
        return counter.count, reads

    three_count, _ = count(3)
    six_count, reads = count(6)
    assert six_count == three_count, f"3 policies cost {three_count} queries, 6 cost {six_count}"
    for read in reads:
        single = pm.to_read_dict(db_session, pm.get_policy(db_session, read["id"]))
        assert read == single
