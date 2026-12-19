"""Unit tests for the pure ODRL core (src.common.odrl).

Policies mirror examples from the ODRL Information Model 2.2 (W3C Rec), adapted
to the Ontos profile vocabulary.
"""
from datetime import datetime, timezone

import pytest

from src.common import odrl
from src.common.odrl import AccessRequest, CollectionDef, Resolver


def _with_fulfilments(pol, parties=(), policy=()):
    """A policy doc as the manager hands it to the evaluator: fulfilment keys ride along, unnormalised."""
    return {**pol, "fulfilledDuties": list(policy), "fulfilledParties": list(parties)}


def _req(**kw):
    base = dict(principal="ana@example.com", action="read", asset="uc:main.sales.orders")
    base.update(kw)
    return AccessRequest(**base)


def _pol(doc):
    return odrl.normalize_policy(doc)


# ------------------------------------------------------------- normalization

def test_compact_policy_expands_to_atomic_rules():
    # §2.7.1 Example 28/29: policy-level shared properties are copied into every rule.
    doc = {
        "@type": "Policy", "uid": "p:8888",
        "target": "uc:main.music", "assigner": "org:sony", "action": "read",
        "permission": [{"assignee": "billie@example.com"}, {"assignee": "murphy@example.com"}],
    }
    norm = _pol(doc)
    assert norm["type"] == "Set"
    assert len(norm["permission"]) == 2
    assert all(r["target"] == "uc:main.music" and r["action"] == "read" for r in norm["permission"])


def test_multi_valued_rule_is_atomized():
    # §2.7 Example 26/27: 2 targets x 2 actions -> 4 atomic permissions.
    norm = _pol({"uid": "p", "permission": [{"target": ["uc:a.b", "uc:c.d"], "action": ["read", "modify"]}]})
    assert len(norm["permission"]) == 4


def test_action_refinement_and_typed_literals():
    norm = _pol({"uid": "p", "permission": [{
        "target": "uc:a", "action": [{"rdf:value": {"@id": "odrl:read"}, "refinement": [
            {"leftOperand": "purpose", "operator": "eq", "rightOperand": {"@value": "analytics", "@type": "xsd:string"}}]}],
        "constraint": [{"leftOperand": "dateTime", "operator": "lt",
                        "rightOperand": {"@value": "2030-01-01", "@type": "xsd:date"}}],
    }]})
    r = norm["permission"][0]
    assert r["action"] == "read"
    assert r["action_refinement"][0]["rightOperand"] == "analytics"


def test_term_keys():
    assert odrl.term_key("http://www.w3.org/ns/odrl/2/read") == "read"
    assert odrl.term_key("odrl:read") == "read"
    assert odrl.term_key({"@id": "http://ontos.app/ontology#manage"}) == "ontos:manage"


# --------------------------------------------------------------- validation

def test_validation_rejects_unknown_profile():
    issues = odrl.validate_policy({"uid": "p", "profile": "http://example.com/other",
                                   "permission": [{"target": "uc:a", "action": "read"}]})
    assert any("Unrecognised ODRL profile" in i.message for i in issues)


def test_validation_offer_requires_assigner_and_agreement_requires_assignee():
    offer = odrl.validate_policy({"@type": "Offer", "uid": "p", "permission": [{"target": "uc:a", "action": "read"}]})
    assert any(i.path.endswith("assigner") for i in offer)
    agr = odrl.validate_policy({"@type": "Agreement", "uid": "p",
                                "permission": [{"target": "uc:a", "action": "read", "assigner": "o"}]})
    assert any(i.path.endswith("assignee") for i in agr)


def test_validation_refined_collection_must_use_source():
    issues = odrl.validate_policy({"uid": "p", "permission": [{
        "action": "read",
        "target": {"@type": "AssetCollection", "uid": "c:1",
                   "refinement": [{"leftOperand": "ontos:domain", "operator": "eq", "rightOperand": "Sales"}]},
    }]})
    assert any("must use 'source'" in i.message for i in issues)


def test_validation_unknown_action_and_operand():
    issues = odrl.validate_policy({"uid": "p", "permission": [{
        "target": "uc:a", "action": "teleport",
        "constraint": [{"leftOperand": "moonPhase", "operator": "eq", "rightOperand": "full"}]}]})
    msgs = " ".join(i.message for i in issues)
    assert "Unknown action 'teleport'" in msgs and "Unknown leftOperand 'moonPhase'" in msgs


def test_valid_policy_has_no_errors():
    issues = odrl.validate_policy({"uid": "p", "profile": odrl.ONTOS_PROFILE, "conflict": "prohibit",
                                   "permission": [{"assignee": "everyone", "target": "uc:a", "action": "read"}]})
    assert [i for i in issues if i.severity == "error"] == []


# --------------------------------------------------------------- evaluation

def test_included_action_inherits_permission_and_uc_hierarchy():
    # Permission on `use` of a schema covers `read` of a table below it (§2.4 + UC inheritance).
    pol = _pol({"uid": "p", "conflict": "prohibit", "permission": [{"assignee": "everyone", "target": "uc:main.sales", "action": "use"}]})
    d = odrl.evaluate([pol], _req())
    assert d.verdict == "allow"
    assert odrl.evaluate([pol], _req(asset="uc:main.hr.people")).verdict == "not_applicable"


def test_conflict_strategies():
    # §2.10: perm / prohibit / invalid on a permission vs prohibition clash.
    base = {"uid": "p", "permission": [{"assignee": "everyone", "target": "uc:main.sales", "action": "use"}],
            "prohibition": [{"target": "uc:main.sales.orders", "action": "read"}]}
    assert odrl.evaluate([_pol({**base, "conflict": "perm"})], _req()).verdict == "allow"
    assert odrl.evaluate([_pol({**base, "conflict": "prohibit"})], _req()).verdict == "deny"
    d = odrl.evaluate([_pol(base)], _req())  # spec default: invalid -> void, its prohibition still denies
    assert d.void_policies == ["p"] and d.verdict == "deny"


def test_any_deny_wins_across_policies():
    allow = _pol({"uid": "a", "conflict": "prohibit", "permission": [{"assignee": "everyone", "target": "uc:main", "action": "read"}]})
    deny = _pol({"uid": "b", "conflict": "prohibit", "prohibition": [{"target": "uc:main.sales", "action": "read"}]})
    assert odrl.evaluate([allow, deny], _req()).verdict == "deny"


def test_audience_static_and_dynamic_membership():
    analysts = CollectionDef(uid="urn:ontos:audience:analysts", name="Analysts",
                             members=["group:sales-analysts"],
                             refinement=[{"leftOperand": "ontos:businessRole", "operator": "eq", "rightOperand": "Analyst"}])
    resolver = Resolver(audiences={analysts.uid: analysts})
    pol = _pol({"uid": "p", "conflict": "prohibit",
                "permission": [{"target": "uc:main.sales", "action": "read", "assignee": analysts.uid}]})
    ok = _req(principal_groups=["sales-analysts"], principal_attributes={"ontos:businessRole": ["Analyst"]})
    assert odrl.evaluate([pol], ok, resolver).verdict == "allow"
    wrong_role = _req(principal_groups=["sales-analysts"], principal_attributes={"ontos:businessRole": ["Engineer"]})
    assert odrl.evaluate([pol], wrong_role, resolver).verdict == "not_applicable"
    not_member = _req(principal_groups=["finance"], principal_attributes={"ontos:businessRole": ["Analyst"]})
    assert odrl.evaluate([pol], not_member, resolver).verdict == "not_applicable"


def test_asset_collection_refinement_by_domain_and_tag():
    pii = CollectionDef(uid="urn:ontos:asset-collection:pii", name="PII in Sales",
                        members=["uc:main"],
                        refinement=[{"and": None, "logical": "and", "constraints": [
                            {"leftOperand": "ontos:domain", "operator": "eq", "rightOperand": "Sales"},
                            {"leftOperand": "ontos:classification", "operator": "isAnyOf", "rightOperand": ["pii", "confidential"]},
                        ]}])
    resolver = Resolver(asset_collections={pii.uid: pii})
    pol = _pol({"uid": "p", "conflict": "prohibit", "prohibition": [{"target": pii.uid, "action": "use"}],
                "permission": [{"assignee": "everyone", "target": "uc:main", "action": "read"}]})
    sensitive = _req(asset_attributes={"ontos:domain": ["Sales"], "ontos:classification": "PII"})
    assert odrl.evaluate([pol], sensitive, resolver).verdict == "deny"
    public = _req(asset_attributes={"ontos:domain": ["Sales"], "ontos:classification": "public"})
    assert odrl.evaluate([pol], public, resolver).verdict == "allow"


def test_datetime_constraint_and_missing_context():
    pol = _pol({"uid": "p", "conflict": "prohibit", "permission": [{"assignee": "everyone",
        "target": "uc:main", "action": "read",
        "constraint": [{"leftOperand": "dateTime", "operator": "lteq", "rightOperand": {"@value": "2030-12-31", "@type": "xsd:date"}}]}]})
    early = datetime(2029, 1, 1, tzinfo=timezone.utc)
    late = datetime(2031, 1, 1, tzinfo=timezone.utc)
    assert odrl.evaluate([pol], _req(), now=early).verdict == "allow"
    assert odrl.evaluate([pol], _req(), now=late).verdict == "not_applicable"
    purpose = _pol({"uid": "q", "conflict": "prohibit", "permission": [{"assignee": "everyone",
        "target": "uc:main", "action": "read",
        "constraint": [{"leftOperand": "purpose", "operator": "eq", "rightOperand": "analytics"}]}]})
    d = odrl.evaluate([purpose], _req())
    assert d.verdict == "not_applicable"
    assert d.matches[0].effect == "constraint_unmet"
    assert d.matches[0].unenforceable == ["purpose (workflow)"]
    assert odrl.evaluate([purpose], _req(context={"purpose": "analytics"})).verdict == "allow"


def test_duties_make_permission_conditional():
    pol = _pol({"uid": "p", "conflict": "prohibit", "permission": [{
        "target": "uc:main", "action": "read", "assignee": "user:ana@example.com",
        "duty": [{"action": "ontos:acknowledgeTerms"}]}]})
    d = odrl.evaluate([pol], _req())
    assert d.verdict == "conditional" and d.pending_duties == ["ontos:acknowledgeTerms"]
    # A caller's assertion never fulfils a duty (#1195): only a recorded fulfilment does.
    assert odrl.evaluate([pol], _req(fulfilled_duties=["ontos:acknowledgeTerms"])).verdict == "conditional"
    recorded = _with_fulfilments(pol, parties=[{"action": "ontos:acknowledgeTerms", "party": "user:ana@example.com"}])
    assert odrl.evaluate([recorded], _req()).verdict == "allow"


def test_a_fulfilment_by_one_party_does_not_unlock_another_party():
    """#1195: Ana accepting the terms unlocks Ana's permission, not Bob's with the same duty."""
    pol = _with_fulfilments(_pol({"uid": "p", "conflict": "prohibit", "permission": [
        {"target": "uc:main", "action": "read", "assignee": "user:bob@example.com",
         "duty": [{"action": "ontos:acknowledgeTerms"}]}]}), parties=[
        {"action": "ontos:acknowledgeTerms", "party": "user:ana@example.com"}])
    assert odrl.evaluate([pol], _req(principal="bob@example.com")).verdict == "conditional"
    assert odrl.evaluate([pol], _req(principal="ana@example.com")).verdict != "allow"


def test_a_group_assignee_cannot_be_fulfilled_by_a_party_record():
    pol = _with_fulfilments(_pol({"uid": "p", "conflict": "prohibit", "permission": [
        {"target": "uc:main", "action": "read", "assignee": "group:contractors",
         "duty": [{"action": "ontos:acknowledgeTerms"}]}]}), parties=[
        {"action": "ontos:acknowledgeTerms", "party": "user:ana@example.com"}])
    assert odrl.evaluate([pol], _req()).verdict != "allow"


def test_logical_xone():
    pol = _pol({"uid": "p", "conflict": "prohibit", "permission": [{"assignee": "everyone",
        "target": "uc:main", "action": "read",
        "constraint": [{"xone": {"@list": [
            {"leftOperand": "spatial", "operator": "eq", "rightOperand": "EU"},
            {"leftOperand": "purpose", "operator": "eq", "rightOperand": "research"}]}}]}]})
    assert odrl.evaluate([pol], _req(context={"spatial": "EU", "purpose": "sales"})).verdict == "allow"
    assert odrl.evaluate([pol], _req(context={"spatial": "EU", "purpose": "research"})).verdict == "not_applicable"


def test_inheritance_merges_rules_and_detects_cycles():
    parent = {"uid": "parent", "conflict": "prohibit",
              "prohibition": [{"target": "uc:main.sales.orders", "action": "read"}]}
    child = _pol({"uid": "child", "inheritFrom": "parent", "conflict": "prohibit",
                  "permission": [{"target": "uc:main", "action": "read"}]})
    merged, errors = odrl.resolve_inheritance(child, {"parent": parent}.get)
    assert errors == [] and len(merged["prohibition"]) == 1
    assert odrl.evaluate([merged], _req()).verdict == "deny"
    loop = _pol({"uid": "a", "inheritFrom": "a", "permission": [{"target": "uc:x", "action": "read"}]})
    _, errs = odrl.resolve_inheritance(loop, {"a": loop}.get)
    assert any("Circular" in e for e in errs)


def test_jsonld_round_trip():
    doc = {"@type": "Set", "uid": "urn:ontos:policy:1", "conflict": "prohibit", "permission": [{
        "target": "uc:main.sales", "action": "read", "assignee": "urn:ontos:audience:analysts",
        "constraint": [{"leftOperand": "purpose", "operator": "eq", "rightOperand": "analytics"}],
        "duty": [{"action": "ontos:acknowledgeTerms"}]}]}
    norm = _pol(doc)
    out = odrl.to_jsonld(uid=norm["uid"], policy_type=norm["type"], conflict=norm["conflict"], rules=norm)
    assert out["profile"] == odrl.ONTOS_PROFILE
    again = _pol(out)
    for k in odrl.RULE_KINDS:
        assert again[k] == norm[k]


def test_index_terms():
    norm = _pol({"uid": "p", "permission": [{"target": "uc:a", "action": "read", "assignee": "group:x"}]})
    assert ("permission", "assignee", "group:x") in odrl.index_terms(norm)


def test_odrl_profile_ttl_in_sync():
    """data/taxonomies/ontos-odrl-profile.ttl must declare every ontos: action/operand of the Python profile."""
    from pathlib import Path

    import rdflib
    from rdflib.namespace import RDF

    ttl = Path(__file__).resolve().parents[2] / "data" / "taxonomies" / "ontos-odrl-profile.ttl"
    g = rdflib.Graph()
    g.parse(ttl.as_posix(), format="turtle")
    ODRL = rdflib.Namespace(odrl.ODRL_NS)
    ONTOS = rdflib.Namespace(odrl.ONTOS_NS)
    actions = {"ontos:" + str(s)[len(odrl.ONTOS_NS):] for s in g.subjects(RDF.type, ODRL.Action)}
    operands = {"ontos:" + str(s)[len(odrl.ONTOS_NS):] for s in g.subjects(RDF.type, ODRL.LeftOperand)}
    assert actions == {k for k in odrl.ACTIONS if k.startswith("ontos:")}
    assert operands == {k for k in odrl.LEFT_OPERANDS if k.startswith("ontos:")}
    for k in actions:
        assert (ONTOS[k.split(":", 1)[1]], ODRL.includedIn, ODRL.use) in g


def test_is_all_of_an_empty_set_fails_closed():
    from src.common import odrl
    assert odrl.compare(["analysts"], "isAllOf", []) is False
    assert odrl.compare(["analysts", "eu"], "isAllOf", ["analysts"]) is True


def test_typed_principal_matches_typed_members():
    aud = CollectionDef(uid="urn:ontos:audience:a", name="A", members=["user:alice@x.com", "group:Eng"])
    r = Resolver(audiences={aud.uid: aud})
    pol = _pol({"uid": "p", "conflict": "prohibit", "permission": [{"target": "uc:main", "action": "read", "assignee": aud.uid}]})
    assert odrl.evaluate([pol], _req(principal="user:Alice@x.com"), r).verdict == "allow"
    assert odrl.evaluate([pol], _req(principal="bob@x.com", principal_groups=["group:eng"]), r).verdict == "allow"


def test_empty_collections_match_nothing():
    empty = CollectionDef(uid="urn:ontos:audience:e", name="Empty")
    r = Resolver(audiences={empty.uid: empty})
    pol = _pol({"uid": "p", "conflict": "prohibit", "permission": [{"target": "uc:main", "action": "read", "assignee": empty.uid}]})
    assert odrl.evaluate([pol], _req(), r).verdict == "not_applicable"
    inline = _pol({"uid": "q", "conflict": "prohibit", "permission": [{
        "target": "uc:main", "action": "read", "assignee": {"@type": "PartyCollection", "members": []}}]})
    assert odrl.evaluate([inline], _req()).verdict == "not_applicable"


def test_unresolved_named_refs_fail_closed_for_prohibitions():
    # Audience without an active version: permissions don't match, prohibitions still apply.
    pol = _pol({"uid": "p", "conflict": "prohibit",
                "permission": [{"target": "uc:main", "action": "read"}],
                "prohibition": [{"target": "uc:main.hr", "action": "read", "assignee": "urn:ontos:audience:gone"}]})
    d = odrl.evaluate([pol], _req(asset="uc:main.hr.salaries"))
    assert d.verdict == "deny" and d.unresolved_refs == ["urn:ontos:audience:gone"]
    grant = _pol({"uid": "g", "conflict": "prohibit", "permission": [
        {"target": "uc:main", "action": "read", "assignee": "urn:ontos:audience:gone"}]})
    assert odrl.evaluate([grant], _req()).verdict == "not_applicable"


def test_normalize_is_idempotent():
    doc = {"uid": "p", "permission": [{
        "target": "uc:a", "action": [{"rdf:value": {"@id": "odrl:read"}, "refinement": [
            {"leftOperand": "purpose", "operator": "eq", "rightOperand": "x"}]}],
        "constraint": [{"xone": {"@list": [
            {"leftOperand": "spatial", "operator": "eq", "rightOperand": "EU"},
            {"leftOperand": "purpose", "operator": "eq", "rightOperand": "y"}]}}]}]}
    once = _pol(doc)
    twice = _pol({"uid": "p", **{k: once[k] for k in odrl.RULE_KINDS}})
    assert twice["permission"] == once["permission"]



def test_offer_permission_is_conditional_not_allow():
    offer = odrl.normalize_policy({"@type": "Offer", "uid": "urn:ontos:policy:o", "conflict": "prohibit",
                                   "permission": [{"target": "uc:main.sales", "action": "read",
                                                   "assigner": "user:owner@x.com"}]})
    d = odrl.evaluate([offer], odrl.AccessRequest(principal="ana@x.com", action="read", asset="uc:main.sales.t"))
    assert d.verdict == odrl.VERDICT_CONDITIONAL and d.pending_duties == [odrl.OFFER_DUTY]



def test_inheriting_from_an_offer_takes_terms_not_entitlements():
    offer = {"@type": "Offer", "uid": "urn:ontos:policy:offer", "conflict": "prohibit",
             "permission": [{"target": "uc:main.sales", "action": "read", "assigner": "user:o@x.com"}],
             "prohibition": [{"target": "uc:main.sales", "action": "distribute", "assigner": "user:o@x.com"}]}
    child = odrl.normalize_policy({"@type": "Agreement", "uid": "urn:ontos:policy:a", "conflict": "prohibit",
                                   "inheritFrom": ["urn:ontos:policy:offer"],
                                   "permission": [{"target": "uc:main.sales.orders", "action": "read",
                                                   "assignee": "user:ana@x.com", "assigner": "user:o@x.com"}]})
    merged, errors = odrl.resolve_inheritance(child, lambda uid: offer if uid == offer["uid"] else None)
    assert not errors
    assert [r["target"] for r in merged["permission"]] == ["uc:main.sales.orders"]  # the Offer's read isn't inherited
    assert [(r["action"], r["assignee"]) for r in merged["prohibition"]] == [("distribute", "user:ana@x.com")]


def test_odrl_shapes_ttl_in_sync():
    """data/shapes/ontos-odrl-shapes.ttl is the generated SHACL and lists every profile term."""
    from pathlib import Path

    import rdflib
    from rdflib.collection import Collection

    from src.common.odrl_shacl import shapes_turtle

    path = Path(__file__).resolve().parents[2] / "data" / "shapes" / "ontos-odrl-shapes.ttl"
    assert path.read_text() == shapes_turtle(), "regenerate with src.common.odrl_shacl.shapes_turtle()"
    g = rdflib.Graph()
    g.parse(data=shapes_turtle(), format="turtle")
    SH = rdflib.Namespace("http://www.w3.org/ns/shacl#")
    ODRL = rdflib.Namespace(odrl.ODRL_NS)

    def listed(path_term):
        for prop in g.subjects(SH.path, path_term):
            for lst in g.objects(prop, SH["in"]):
                return {str(x) for x in Collection(g, lst)}
        return set()

    def iri(key):
        return odrl.ONTOS_NS + key.split(":", 1)[1] if key.startswith("ontos:") else odrl.ODRL_NS + key

    assert listed(ODRL.leftOperand) == {iri(k) for k in odrl.LEFT_OPERANDS}
    assert listed(ODRL.operator) == {odrl.ODRL_NS + k for k in odrl.OPERATORS}
    assert listed(rdflib.RDF.value) == {iri(k) for k in odrl.ACTIONS}


# The parts of the W3C ODRL JSON-LD context the export uses (offline: no fetch in tests).
_ODRL_CONTEXT = {
    "odrl": odrl.ODRL_NS, "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "uid": "@id", "type": "@type", "Set": "odrl:Set", "Offer": "odrl:Offer", "Agreement": "odrl:Agreement",
    "profile": {"@type": "@id", "@id": "odrl:profile"}, "conflict": {"@type": "@vocab", "@id": "odrl:conflict"},
    "perm": "odrl:perm", "prohibit": "odrl:prohibit", "invalid": "odrl:invalid",
    "permission": {"@type": "@id", "@id": "odrl:permission"}, "prohibition": {"@type": "@id", "@id": "odrl:prohibition"},
    "obligation": {"@type": "@id", "@id": "odrl:obligation"}, "duty": {"@type": "@id", "@id": "odrl:duty"},
    "action": {"@type": "@vocab", "@id": "odrl:action"}, "read": "odrl:read", "modify": "odrl:modify",
    "target": {"@type": "@id", "@id": "odrl:target"}, "assignee": {"@type": "@id", "@id": "odrl:assignee"},
    "assigner": {"@type": "@id", "@id": "odrl:assigner"}, "constraint": {"@type": "@id", "@id": "odrl:constraint"},
    "refinement": {"@type": "@id", "@id": "odrl:refinement"},
    "leftOperand": {"@type": "@vocab", "@id": "odrl:leftOperand"}, "operator": {"@type": "@vocab", "@id": "odrl:operator"},
    "rightOperand": "odrl:rightOperand", "dateTime": "odrl:dateTime", "eq": "odrl:eq", "lteq": "odrl:lteq",
    "or": {"@type": "@id", "@id": "odrl:or"},
}


def test_jsonld_export_expands_as_the_shapes_assume():
    """uid → node IRI, one action per (atomized) rule, rdf:value refined actions, rdf:List logical members."""
    import json

    import rdflib

    rules = odrl.normalize_policy({"uid": "urn:p", "@type": "Set", "conflict": "prohibit", "permission": [
        {"uid": "urn:r1", "action": ["read", "modify"], "target": "uc:main.s", "assignee": "group:g",
         "constraint": [{"or": [{"leftOperand": "dateTime", "operator": "lteq", "rightOperand": "2099-01-01"},
                                {"leftOperand": "ontos:tag", "operator": "eq", "rightOperand": "pii"}]}]},
    ]})
    doc = odrl.to_jsonld(uid="urn:p", policy_type="Set", conflict="prohibit",
                         rules={k: rules.get(k) or [] for k in odrl.RULE_KINDS})
    doc["@context"] = [_ODRL_CONTEXT, doc["@context"][1]]
    g = rdflib.Graph()
    g.parse(data=json.dumps(doc), format="json-ld")
    O = rdflib.Namespace(odrl.ODRL_NS)
    perms = list(g.objects(rdflib.URIRef("urn:p"), O.permission))
    assert sorted(str(p) for p in perms) == ["urn:r1#1", "urn:r1#2"]
    assert all(len(list(g.objects(p, O.action))) == 1 for p in perms)  # sh:maxCount 1 holds
    assert (rdflib.URIRef("urn:p"), O.profile, rdflib.URIRef(odrl.ONTOS_PROFILE)) in g
    heads = list(g.objects(None, O["or"]))
    assert heads and all(len(list(rdflib.collection.Collection(g, h))) == 2 for h in heads)


def test_shacl_validation_in_app_is_offline_and_reports_violations():
    import pytest

    from src.common import odrl_shacl

    rules = odrl.normalize_rules("Set", "prohibit", [], {"permission": [
        {"action": "read", "target": "uc:main.s", "assignee": "group:g",
         "constraint": [{"or": [{"leftOperand": "dateTime", "operator": "lteq", "rightOperand": "2099-01-01"},
                                {"leftOperand": "ontos:tag", "operator": "eq", "rightOperand": "pii"}]}]}]})
    doc = odrl.to_jsonld(uid="urn:p", policy_type="Set", conflict="prohibit", rules=rules)
    assert odrl_shacl.validate_jsonld(doc) == {"conforms": True, "results": []}

    bad = {**doc, "permission": [{**doc["permission"][0], "action": "fly"}]}
    bad.pop("profile")
    report = odrl_shacl.validate_jsonld(bad)
    assert report["conforms"] is False
    messages = [r["message"] for r in report["results"]]
    assert messages.count("An Ontos access policy declares the Ontos ODRL profile") == 1  # de-duplicated
    assert any(r["path"] == f"{odrl.ODRL_NS}action" for r in report["results"])
    assert not any("file:" in (r["message"] or "") + (r["focus"] or "") for r in report["results"])
    with pytest.raises(ValueError):  # never fetches a remote context
        odrl_shacl.validate_jsonld({**doc, "@context": ["https://example.com/ctx.jsonld"]})
    # The https / trailing-slash spellings of the ODRL context are the same (vendored) context ...
    assert odrl_shacl.validate_jsonld({**doc, "@context": ["https://www.w3.org/ns/odrl.jsonld/",
                                                           doc["@context"][1]]})["conforms"]
    # ... and remote contexts anywhere in the document (embedded, scoped, @import) are refused.
    for bad_doc in ({**doc, "dc:x": {"@context": "http://attacker.example/ctx", "@value": "v"}},
                    {**doc, "@context": [odrl.ODRL_CONTEXT_URL, {"t": {"@id": "ontos:t", "@context": "http://a.example/c"}}]},
                    {**doc, "@context": [odrl.ODRL_CONTEXT_URL, {"@import": "http://a.example/c"}]}):
        with pytest.raises(ValueError):
            odrl_shacl.validate_jsonld(bad_doc)


def test_grant_manager_passes_string_securable_types():
    """SDK 0.148 grants.get/update take the type as a string (REST path); the enum was rejected."""
    from types import SimpleNamespace

    from src.controller.grant_manager import GrantManager, permissions_securable_type

    calls = []
    grants_api = SimpleNamespace(
        update=lambda securable_type, full_name, changes=None: calls.append(("update", securable_type, full_name)),
        get=lambda securable_type, full_name: calls.append(("get", securable_type, full_name))
        or SimpleNamespace(privilege_assignments=[]))
    gm = GrantManager(ws_client=SimpleNamespace(grants=grants_api), settings=SimpleNamespace())
    assert gm.apply_grant({"principal": "g", "privileges": ["SELECT"], "securable_type": "view",
                           "securable_name": "c.s.v"})["success"]
    assert gm.get_grants("catalog", "c")["success"]
    assert calls == [("update", "table", "c.s.v"), ("get", "catalog", "c")]
    assert permissions_securable_type("model") == "function" and permissions_securable_type("SCHEMA") == "schema"


def test_issues_and_problems_carry_codes_for_translation():
    issues = odrl.validate_policy({"uid": "x", "@type": "Set", "profile": [odrl.ONTOS_PROFILE], "conflict": "prohibit",
                                   "permission": [{"action": "fly", "target": "uc:a.b"}]})
    unknown = [i.to_dict() for i in issues if i.code == "unknown_action"]
    assert unknown and unknown[0]["params"] == {"action": "fly"} and "fly" in unknown[0]["message"]
    assert all(i.code for i in issues)
    p = odrl.Problem("An audience needs members", "audience_empty")
    assert p == "An audience needs members" and "; ".join([p, p]).startswith("An audience")
    assert odrl.problem_dicts([p, "plain"]) == [
        {"code": "audience_empty", "params": {}, "message": "An audience needs members"},
        {"code": "message", "params": {}, "message": "plain"}]


def test_fulfilments_are_attributed_to_their_fulfiller_and_admin_duties_stay_policy_wide():
    from src.common import odrl
    h = "terms-1"
    policy, parties = odrl.fulfilment_split([
        {"action": "ontos:acknowledgeTerms", "fulfilled_by": "Ana@Example.com", "terms_hash": h},  # no party: the fulfiller
        {"action": "ontos:recertify", "fulfilled_by": "approver@example.com", "party": "", "terms_hash": h},
        {"action": "ontos:acknowledgeTerms", "fulfilled_by": "", "party": "", "terms_hash": h},  # unclear: stays open
        "ontos:acknowledgeTerms",                                                              # bare name: unclear
    ], h)
    assert parties == {("ontos:acknowledgeTerms", "user:ana@example.com")}
    assert policy == {"ontos:recertify"}


def test_fulfilments_count_only_against_the_terms_they_were_made_for():
    """#1195: an acceptance is keyed to the terms; edited terms or duties void it (fail closed)."""
    from src.common import odrl
    v1 = {"conflict": "prohibit", "permission": [{"target": "uc:a.b.c", "action": "read", "assignee": "user:ana@x.com",
                                                  "duty": [{"action": "ontos:acknowledgeTerms"}]}]}
    v2 = {**v1, "permission": v1["permission"] + [{"target": "uc:a.b.d", "action": "read", "assignee": "user:ana@x.com",
                                                   "duty": [{"action": "ontos:acknowledgeTerms"}]}]}
    # Identity fields don't count: a new version with the same terms keeps its fulfilments.
    assert odrl.terms_hash({**v1, "uid": "u", "name": "A v1", "version": "1"}) == odrl.terms_hash({**v1, "uid": "w"})
    assert odrl.terms_hash(v1) != odrl.terms_hash(v2)
    assert odrl.terms_hash(v1) != odrl.terms_hash({**v1, "permission": [{**v1["permission"][0], "duty": []}]})
    rec = [{"action": "ontos:acknowledgeTerms", "fulfilled_by": "ana@x.com", "party": "user:ana@x.com",
            "terms_hash": odrl.terms_hash(v1)}]
    assert odrl.fulfilment_split(rec, odrl.terms_hash(v1))[1] == {("ontos:acknowledgeTerms", "user:ana@x.com")}
    assert odrl.fulfilment_split(rec, odrl.terms_hash(v2)) == (set(), set())
    # Records without a terms digest, or no current terms, never count.
    assert odrl.fulfilment_split([{k: v for k, v in rec[0].items() if k != "terms_hash"}], odrl.terms_hash(v1)) == (set(), set())
    assert odrl.fulfilment_split(rec, None) == (set(), set())


def test_a_legacy_inform_or_attribute_is_unattributed_and_only_grandfathered_for_non_user_permissions():
    """#1777 made inform / attribute grantee duties. A party-less record from before was an admin's fulfilment:
    the migration stamps it with the one user assignee (v11); an ambiguous one stays unattributed (fail closed),
    and it counts at policy level only, which user permissions ignore (see _duties_done_for)."""
    from src.common import odrl
    h = "terms-1"
    legacy = {"action": "inform", "fulfilled_by": "admin@example.com", "party": "", "terms_hash": h}
    assert odrl.fulfilment_split([legacy], h) == ({"inform"}, set())
    assert odrl._duties_done_for({"assignee": "user:ana@example.com"}, {"fulfilledDuties": ["inform"]}) == set()
    assert odrl._duties_done_for({"assignee": "group:finance"}, {"fulfilledDuties": ["inform"]}) == {"inform"}
    stamped = {**legacy, "party": "  User:Ana@Example.com "}
    assert odrl.fulfilment_split([stamped], h) == (set(), {("inform", "user:ana@example.com")})
    assert odrl.fulfilment_split([legacy], None) == (set(), set())


def test_an_acknowledgement_is_its_fulfillers_only():
    """acknowledgeTerms keeps fulfiller == party for a party-less (pre-#1195) record; it never falls back to the
    grant's assignee, so one made by someone else unlocks nobody's permission."""
    from src.common import odrl
    h = "terms-1"
    ack = {"action": "ontos:acknowledgeTerms", "fulfilled_by": "Bob@Example.com", "party": "", "terms_hash": h}
    assert odrl.fulfilment_split([ack], h) == (set(), {("ontos:acknowledgeTerms", "user:bob@example.com")})
    assert odrl._duties_done_for({"assignee": "user:ana@example.com"},
                                 {"fulfilledParties": [{"action": "ontos:acknowledgeTerms",
                                                        "party": "user:bob@example.com"}]}) == set()
    assert odrl.fulfilment_split([{**ack, "fulfilled_by": ""}], h) == (set(), set())


def test_a_record_without_the_party_key_is_read_the_same_way():
    """Records from before #1195 have no ``party`` key at all."""
    from src.common import odrl
    h = "terms-1"
    no_key = {"action": "ontos:acknowledgeTerms", "fulfilled_by": "ana@example.com", "terms_hash": h}
    assert odrl.fulfilment_split([no_key], h) == (set(), {("ontos:acknowledgeTerms", "user:ana@example.com")})
    assert odrl.fulfilment_split([{**no_key, "action": "inform"}], h) == ({"inform"}, set())


def test_a_multi_permission_agreement_with_one_inform_keeps_the_other_users_permissions_closed():
    """Only one permission carries inform: a stamped record unlocks that user's permission alone."""
    from src.common import odrl
    h = "terms-1"
    stamped = {"action": "inform", "fulfilled_by": "admin@example.com", "party": "user:ana@example.com", "terms_hash": h}
    policy, parties = odrl.fulfilment_split([stamped], h)
    assert odrl._duties_done_for({"assignee": "user:ana@example.com"}, {"fulfilledParties": [
        {"action": a, "party": p} for a, p in parties]}) == {"inform"}
    assert odrl._duties_done_for({"assignee": "user:bob@example.com"}, {"fulfilledParties": [
        {"action": a, "party": p} for a, p in parties]}) == set()
    assert policy == set()



def test_check_access_a_products_unbound_offer_terms_bind_agreements_not_set_grants():
    """#1194 review: Check Access matches the compiler — a subject's Offer binds every Agreement, an Offer
    without a subject binds everyone."""
    def offer(subject):
        o = odrl.normalize_policy({"@type": "Offer", "uid": "urn:ontos:policy:o", "conflict": "prohibit",
                                   "permission": [{"target": "uc:main.sales", "action": "read", "assigner": "user:o@x.com"}],
                                   "prohibition": [{"target": "uc:main.sales.orders", "action": "read",
                                                    "assigner": "user:o@x.com"}]})
        return {**o, odrl.SUBJECT_KEY: "data_product:p"} if subject else o

    def grant(kind):
        return odrl.normalize_policy({"@type": kind, "uid": f"urn:ontos:policy:{kind}", "conflict": "prohibit",
                                      "permission": [{"target": "uc:main.sales.orders", "action": "read",
                                                      "assignee": "user:ana@x.com", "assigner": "user:o@x.com"}]})
    req = odrl.AccessRequest(principal="ana@x.com", action="read", asset="uc:main.sales.orders")
    assert odrl.evaluate([offer(True), grant("Set")], req).verdict == odrl.VERDICT_ALLOW
    assert odrl.evaluate([offer(True), grant("Agreement")], req).verdict == odrl.VERDICT_DENY
    assert odrl.evaluate([offer(False), grant("Set")], req).verdict == odrl.VERDICT_DENY

# ------------------------------------------- fail-closed rules (the #1084 review)

@pytest.mark.parametrize("target", ["uc:main.*", "uc:*", ["uc:main.sales", "uc:main.*"]])
def test_wildcard_prohibition_target_is_a_validation_error(target):
    issues = odrl.validate_policy({"uid": "p", "type": "Set", "permission": [], "prohibition": [
        {"assignee": "everyone", "target": target, "action": "read"}]})
    assert any(i.severity == "error" and i.path.endswith("target") for i in issues)


def test_wildcard_permission_target_stays_valid():
    issues = odrl.validate_policy({"uid": "p", "type": "Set", "permission": [
        {"assignee": "everyone", "target": "uc:main.*", "action": "read"}]})
    assert not [i for i in issues if i.severity == "error"]


@pytest.mark.parametrize("op", ["isAllOf", "isAnyOf", "isNoneOf", "hasPart", "isPartOf"])
@pytest.mark.parametrize("right", [[], {"@list": []}])
def test_set_operator_without_values_is_a_validation_error(op, right):
    issues = odrl.validate_policy({"uid": "p", "type": "Set", "permission": [{
        "assignee": "everyone", "target": "uc:main.s.t", "action": "read",
        "constraint": [{"leftOperand": "ontos:domain", "operator": op, "rightOperand": right}]}]})
    assert any(i.severity == "error" and "needs at least one value" in i.message for i in issues)


@pytest.mark.parametrize("op", ["hasPart", "isAllOf"])
def test_hasPart_and_isAllOf_with_no_values_never_match(op):
    assert odrl.compare(["a", "b"], op, []) is False
    assert odrl.compare([], op, []) is False


def test_hasPart_still_matches_a_superset_and_not_a_subset():
    assert odrl.compare(["a", "b"], "hasPart", ["a"]) is True
    assert odrl.compare(["a"], "hasPart", ["a", "b"]) is False


def test_hasPart_with_no_values_never_grants_in_evaluation():
    def pol(op, right):
        return _pol({"uid": "p", "conflict": "prohibit", "permission": [{
            "assignee": "everyone", "target": "uc:main", "action": "read",
            "constraint": [{"leftOperand": "ontos:domain", "operator": op, "rightOperand": right}]}]})
    attrs = {"ontos:domain": ["Sales"]}
    assert odrl.evaluate([pol("hasPart", [])], _req(asset_attributes=attrs)).verdict == "not_applicable"
    assert odrl.evaluate([pol("hasPart", ["Sales"])], _req(asset_attributes=attrs)).verdict == "allow"


def test_a_permission_without_assignee_grants_nobody():
    pol = _pol({"uid": "p", "conflict": "prohibit", "permission": [{"target": "uc:main.sales", "action": "read"}]})
    assert odrl.evaluate([pol], _req()).verdict == "not_applicable"


def test_explicit_everyone_permission_grants_every_party():
    pol = _pol({"uid": "p", "conflict": "prohibit", "permission": [{
        "assignee": "everyone", "target": "uc:main.sales", "action": "read"}]})
    assert odrl.evaluate([pol], _req(principal="anyone@example.com")).verdict == "allow"


def test_a_prohibition_without_assignee_denies_everyone():
    pol = _pol({"uid": "p", "conflict": "prohibit",
                "permission": [{"assignee": "everyone", "target": "uc:main", "action": "read"}],
                "prohibition": [{"target": "uc:main.sales", "action": "read"}]})
    assert odrl.evaluate([pol], _req(principal="ana@example.com")).verdict == "deny"


def test_an_offer_without_assignee_still_applies_as_an_offer():
    offer = _pol({"@type": "Offer", "uid": "o", "conflict": "prohibit", "permission": [{
        "target": "uc:main.sales", "action": "read", "assigner": "org:sales"}]})
    d = odrl.evaluate([offer], _req())
    assert d.verdict == "conditional" and odrl.OFFER_DUTY in d.pending_duties


def test_a_permission_without_assignee_is_a_validation_error_except_on_an_offer():
    set_issues = odrl.validate_policy({"uid": "p", "type": "Set", "permission": [{"target": "uc:a", "action": "read"}]})
    assert any(i.severity == "error" and i.path.endswith("assignee") for i in set_issues)
    offer_issues = odrl.validate_policy({"@type": "Offer", "uid": "p", "permission": [{
        "target": "uc:a", "action": "read", "assigner": "org:sales"}]})
    assert not any(i.path.endswith("assignee") for i in offer_issues)


@pytest.mark.parametrize("right", ["", ["  "], [""]])
def test_set_operator_with_only_blank_values_is_a_validation_error(right):
    issues = odrl.validate_policy({"uid": "p", "type": "Set", "permission": [{
        "assignee": "everyone", "target": "uc:main.s.t", "action": "read",
        "constraint": [{"leftOperand": "ontos:domain", "operator": "isAnyOf", "rightOperand": right}]}]})
    assert any(i.severity == "error" and "needs at least one value" in i.message for i in issues)


def test_a_blank_assignee_on_a_permission_is_a_validation_error():
    issues = odrl.validate_policy({"uid": "p", "type": "Set", "permission": [
        {"assignee": "", "target": "uc:a", "action": "read"}]})
    assert any(i.severity == "error" and i.path.endswith("assignee") for i in issues)


def test_a_blank_assignee_on_a_prohibition_denies_everyone():
    pol = _pol({"uid": "p", "conflict": "prohibit",
                "permission": [{"assignee": "everyone", "target": "uc:main", "action": "read"}],
                "prohibition": [{"assignee": "", "target": "uc:main.sales", "action": "read"}]})
    assert odrl.evaluate([pol], _req(principal="ana@example.com")).verdict == "deny"


def test_wildcard_inside_an_inline_prohibition_collection_is_a_validation_error():
    issues = odrl.validate_policy({"uid": "p", "type": "Set", "permission": [], "prohibition": [
        {"assignee": "everyone", "target": {"members": ["uc:main.*"]}, "action": "read"}]})
    assert any(i.severity == "error" and i.path.endswith("target") for i in issues)


# ---------------------------------------------- missing operands (rule 2)

PURPOSE = {"leftOperand": "purpose", "operator": "eq", "rightOperand": "analytics"}
SPATIAL_EU = {"leftOperand": "spatial", "operator": "eq", "rightOperand": "EU"}
PLAIN_PERMIT = {"uid": "q", "conflict": "prohibit", "permission": [
    {"assignee": "everyone", "target": "uc:main", "action": "read"}]}


def _with_constraint(kind, constraint):
    return _pol({"uid": "p", "conflict": "prohibit", kind: [{"assignee": "everyone",
        "target": "uc:main", "action": "read", "constraint": [constraint]}]})


def test_prohibition_with_missing_operand_denies_and_names_it():
    d = odrl.evaluate([_with_constraint("prohibition", PURPOSE)], _req())
    assert d.verdict == "deny" and d.allowed is False
    assert d.missing_operands == ["purpose"]
    assert d.matches[0].missing_operands == ["purpose"]
    assert any("treated as matching" in line for line in d.explanation)


def test_permission_with_missing_operand_does_not_grant():
    d = odrl.evaluate([_with_constraint("permission", PURPOSE)], _req())
    assert d.verdict == "not_applicable" and d.allowed is False
    assert d.missing_operands == ["purpose"]


def test_present_operand_behaves_as_before():
    deny = odrl.evaluate([_with_constraint("prohibition", PURPOSE)], _req(context={"purpose": "analytics"}))
    assert deny.verdict == "deny" and deny.missing_operands == []
    not_matched = odrl.evaluate([_pol(PLAIN_PERMIT), _with_constraint("prohibition", PURPOSE)],
                                _req(context={"purpose": "marketing"}))
    assert not_matched.verdict == "allow" and not_matched.missing_operands == []


def test_prohibition_or_with_missing_operand_denies():
    either = {"or": {"@list": [PURPOSE, SPATIAL_EU]}}
    d = odrl.evaluate([_pol(PLAIN_PERMIT), _with_constraint("prohibition", either)], _req(context={"spatial": "US"}))
    assert d.verdict == "deny" and d.missing_operands == ["purpose"]


def test_prohibition_and_with_a_false_operand_does_not_match_despite_missing_one():
    both = {"and": {"@list": [PURPOSE, SPATIAL_EU]}}
    d = odrl.evaluate([_pol(PLAIN_PERMIT), _with_constraint("prohibition", both)], _req(context={"spatial": "US"}))
    assert d.verdict == "allow"


def test_prohibition_xone_with_missing_operand_denies():
    # xone can't be decided while one operand is unknown: a prohibition matches, a permission doesn't.
    xone = {"xone": {"@list": [PURPOSE, SPATIAL_EU]}}
    d = odrl.evaluate([_pol(PLAIN_PERMIT), _with_constraint("prohibition", xone)], _req(context={"spatial": "EU"}))
    assert d.verdict == "deny" and d.missing_operands == ["purpose"]


def test_permission_or_is_granted_by_its_present_branch():
    either = {"or": {"@list": [PURPOSE, SPATIAL_EU]}}
    d = odrl.evaluate([_with_constraint("permission", either)], _req(context={"spatial": "EU"}))
    assert d.verdict == "allow"


def test_permission_and_with_missing_operand_is_not_granted():
    both = {"and": {"@list": [PURPOSE, SPATIAL_EU]}}
    d = odrl.evaluate([_with_constraint("permission", both)], _req(context={"spatial": "EU"}))
    assert d.verdict == "not_applicable"


# ------------------------------------------------ a void policy keeps denying (rule 5)

def test_void_policy_keeps_its_prohibitions_and_drops_its_permissions():
    void = _pol({"uid": "a", "conflict": "invalid",
                 "permission": [{"assignee": "everyone", "target": "uc:fin", "action": "read"}],
                 "prohibition": [{"assignee": "ana@example.com", "target": "uc:fin", "action": "read"}]})
    other = _pol({"uid": "b", "conflict": "prohibit",
                  "permission": [{"assignee": "everyone", "target": "uc:fin", "action": "read"}]})
    req = _req(asset="uc:fin.ledger")
    d = odrl.evaluate([void, other], req)
    assert d.verdict == "deny" and d.void_policies == ["a"]
    assert any("Policy 'a' prohibits" in line for line in d.explanation)
    assert odrl.evaluate([void], req).verdict == "deny"
    # A party the void policy doesn't prohibit: its permission is dropped, the other policy still grants.
    assert odrl.evaluate([void, other], _req(principal="ben@example.com", asset="uc:fin.ledger")).verdict == "allow"


# ------------------------------------------- unusable operand values (rule 4)

ELAPSED_GTEQ_5 = {"leftOperand": "elapsedTime", "operator": "gteq", "rightOperand": 5}


@pytest.mark.parametrize("value", ["", "   ", [""], [" ", ""], []])
def test_prohibition_with_blank_value_denies(value):
    d = odrl.evaluate([_with_constraint("prohibition", PURPOSE)], _req(context={"purpose": value}))
    assert d.verdict == "deny" and d.missing_operands == ["purpose"]


@pytest.mark.parametrize("value", ["5 years", ["5 years"]])
def test_prohibition_with_incomparable_value_denies(value):
    d = odrl.evaluate([_with_constraint("prohibition", ELAPSED_GTEQ_5)], _req(context={"elapsedTime": value}))
    assert d.verdict == "deny" and d.missing_operands == ["elapsedTime"]


def test_prohibition_with_operand_arity_mismatch_denies():
    arity = {"leftOperand": "elapsedTime", "operator": "gteq", "rightOperand": [3, 5]}
    d = odrl.evaluate([_with_constraint("prohibition", arity)], _req(context={"elapsedTime": 7}))
    assert d.verdict == "deny" and d.missing_operands == ["elapsedTime"]


@pytest.mark.parametrize("constraint, value", [
    (PURPOSE, ""), (PURPOSE, [""]), (ELAPSED_GTEQ_5, "5 years"), (ELAPSED_GTEQ_5, ["5 years"]),
])
def test_permission_with_unusable_value_does_not_grant(constraint, value):
    ctx = {constraint["leftOperand"]: value}
    d = odrl.evaluate([_with_constraint("permission", constraint)], _req(context=ctx))
    assert d.verdict == "not_applicable" and d.allowed is False
    assert d.missing_operands == [constraint["leftOperand"]]


@pytest.mark.parametrize("op, right", [("isNoneOf", ["marketing"]), ("neq", "marketing")])
@pytest.mark.parametrize("value", [[""], " "])
def test_negated_operator_with_blank_value_does_not_flip(op, right, value):
    c = {"leftOperand": "purpose", "operator": op, "rightOperand": right}
    permit = odrl.evaluate([_with_constraint("permission", c)], _req(context={"purpose": value}))
    assert permit.verdict == "not_applicable"
    deny = odrl.evaluate([_with_constraint("prohibition", c)], _req(context={"purpose": value}))
    assert deny.verdict == "deny"


# ------------------------------------- refinements fail closed for prohibitions (rule 7)

CONTRACTOR = {"leftOperand": "ontos:employment_type", "operator": "eq", "rightOperand": "contractor"}


def _refined_audience_policy(kind):
    contractors = CollectionDef(uid="urn:ontos:audience:contractors", name="Contractors", refinement=[CONTRACTOR])
    resolver = Resolver(audiences={contractors.uid: contractors})
    if kind == "prohibition":
        rules = {"permission": [{"assignee": "everyone", "target": "uc:main", "action": "read"}],
                 "prohibition": [{"assignee": contractors.uid, "target": "uc:main", "action": "read"}]}
    else:
        rules = {"permission": [{"assignee": contractors.uid, "target": "uc:main", "action": "read"}]}
    return _pol({"uid": "p", "conflict": "prohibit", **rules}), resolver


def test_prohibition_on_refined_audience_with_missing_attribute_denies_and_names_it():
    pol, resolver = _refined_audience_policy("prohibition")
    d = odrl.evaluate([pol], _req(), resolver)
    assert d.verdict == "deny"
    assert d.missing_operands == ["ontos:employment_type"]
    assert any("ontos:employment_type" in line for line in d.explanation)


def test_permission_on_refined_audience_with_missing_attribute_does_not_grant():
    pol, resolver = _refined_audience_policy("permission")
    d = odrl.evaluate([pol], _req(), resolver)
    assert d.verdict == "not_applicable" and d.allowed is False
    assert d.missing_operands == ["ontos:employment_type"]


def test_prohibition_on_refined_audience_with_present_non_matching_attribute_is_not_denied():
    pol, resolver = _refined_audience_policy("prohibition")
    d = odrl.evaluate([pol], _req(principal_attributes={"ontos:employment_type": ["employee"]}), resolver)
    assert d.verdict == "allow"
    assert d.missing_operands == []


def test_prohibition_on_asset_collection_with_missing_classification_denies():
    pii = CollectionDef(uid="urn:ontos:asset-collection:pii", name="PII",
                        members=["uc:main"],
                        refinement=[{"leftOperand": "ontos:classification", "operator": "isAnyOf", "rightOperand": ["pii"]}])
    resolver = Resolver(asset_collections={pii.uid: pii})
    pol = _pol({"uid": "p", "conflict": "prohibit", "prohibition": [{"target": pii.uid, "action": "use"}],
                "permission": [{"assignee": "everyone", "target": "uc:main", "action": "read"}]})
    d = odrl.evaluate([pol], _req(asset_attributes={"ontos:domain": ["Sales"]}), resolver)
    assert d.verdict == "deny"
    assert d.missing_operands == ["ontos:classification"]
    assert any("ontos:classification" in line for line in d.explanation)


def test_asset_collection_refinement_with_present_non_matching_classification_is_not_denied():
    pii = CollectionDef(uid="urn:ontos:asset-collection:pii", name="PII",
                        members=["uc:main"],
                        refinement=[{"leftOperand": "ontos:classification", "operator": "isAnyOf", "rightOperand": ["pii"]}])
    resolver = Resolver(asset_collections={pii.uid: pii})
    pol = _pol({"uid": "p", "conflict": "prohibit", "prohibition": [{"target": pii.uid, "action": "use"}],
                "permission": [{"assignee": "everyone", "target": "uc:main", "action": "read"}]})
    d = odrl.evaluate([pol], _req(asset_attributes={"ontos:classification": ["public"]}), resolver)
    assert d.verdict == "allow"
    assert d.missing_operands == []


# ------------------------------------- a missing-operand deny names the operand (rule 9)

def test_missing_operand_deny_says_what_is_required():
    d = odrl.evaluate([_with_constraint("prohibition", PURPOSE)], _req())
    assert d.verdict == "deny"
    assert any("purpose required" in line for line in d.explanation)


def test_refinement_missing_operand_deny_says_what_is_required():
    pol, resolver = _refined_audience_policy("prohibition")
    d = odrl.evaluate([pol], _req(), resolver)
    assert d.verdict == "deny"
    assert any("ontos:employment_type required" in line for line in d.explanation)


def test_group_refinement_matches_group_sent_with_or_without_prefix():
    # ontos:group is compared as a bare name; a caller's "group:eng" must match "eng" like "eng" does.
    eng = CollectionDef(uid="urn:ontos:audience:eng", name="Eng",
                        refinement=[{"leftOperand": "ontos:group", "operator": "eq", "rightOperand": "eng"}])
    resolver = Resolver(audiences={eng.uid: eng})
    pol = _pol({"uid": "p", "conflict": "prohibit",
                "permission": [{"target": "uc:main.sales", "action": "read", "assignee": eng.uid}]})
    for groups in (["eng"], ["group:eng"], ["group:Eng"]):
        assert odrl.evaluate([pol], _req(principal_groups=groups), resolver).verdict == "allow", groups
