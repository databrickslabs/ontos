"""Compute the deck's data with Ontos itself and embed it in deck.html (VIZ-DATA block).

The Access Policies demo example (src/backend/src/data/demo_access_policies.yaml) is loaded into an
in-memory database through the same rows the demo pack inserts. Then the real code runs on it:
check-access per persona (odrl.evaluate), compile for the UC target (odrl_compiler + UC adapter),
release review, Manual delivery, confirm-applied (Grant Ledger), and one reconcile against an
illustrative live state with one revoked and one out-of-band grant. Nothing on the slides is typed by
hand: the deck quotes this JSON.

Deterministic: sorted keys, no timestamps or generated ids in the output.

Usage (from the worktree's src/, so the hatch env and the backend package resolve):
  PYTHONPATH=backend hatch -e dev run python <deck>/build_data.py --write <deck>/deck.html
  PYTHONPATH=backend hatch -e dev run python <deck>/build_data.py --check <deck>/deck.html
"""
import argparse
import importlib
import json
import os
import pkgutil
import re
import sys
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("TESTING", "true")
os.environ.setdefault("SKIP_STARTUP_TASKS", "true")
os.environ.setdefault("DATABRICKS_HOST", "https://example.invalid")
os.environ.setdefault("DATABRICKS_WAREHOUSE_ID", "none")

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

import src.db_models as _models  # noqa: E402
from src.common.database import Base  # noqa: E402

for _m in pkgutil.iter_modules(_models.__path__):
    importlib.import_module(f"src.db_models.{_m.name}")

from src.common import config as _config  # noqa: E402
from src.common import odrl  # noqa: E402

# The compile reads only the ABAC settings: pinned off, so the output doesn't depend on a local .env.
_config._settings = SimpleNamespace(ACCESS_POLICIES_ABAC_ROW_FILTER_FUNCTION=None,
                                    ACCESS_POLICIES_ABAC_MASK_FUNCTION=None,
                                    ACCESS_POLICIES_SPATIAL_COLUMN_TAG=None)
from src.controller.access_policies_manager import AccessPoliciesManager  # noqa: E402
from src.controller.access_policy_releases_manager import PolicyReleaseManager  # noqa: E402
from src.controller.delivery_service import DeliveryMode, DeliveryService  # noqa: E402
from src.db_models.access_policies import (  # noqa: E402
    AccessAssetCollectionDb, AccessAudienceDb, AccessPolicyDb, AccessPolicyIndexDb, AccessTargetDb)
from src.models.access_policies import CheckAccessRequest  # noqa: E402
from src.utils import demo_access_policies as demo  # noqa: E402

MODELS = {"access_audiences": AccessAudienceDb, "access_asset_collections": AccessAssetCollectionDb,
          "access_policies": AccessPolicyDb, "access_policy_index": AccessPolicyIndexDb,
          "access_targets": AccessTargetDb}

# Personas: who asks (principal, groups, attributes). Iris holds the Data Steward business role.
PERSONAS = [
    {"id": "alice", "label": "Alice", "role": "Sales analyst (named user)", "principal": "alice.chen@example.com", "groups": []},
    {"id": "bob", "label": "Bob", "role": "member of sales-analysts", "principal": "bob@example.com", "groups": ["group:sales-analysts"]},
    {"id": "fin", "label": "Farah", "role": "member of finance", "principal": "farah@example.com", "groups": ["group:finance"]},
    {"id": "hr", "label": "Hugo", "role": "member of hr-partners", "principal": "hugo@example.com", "groups": ["group:hr-partners"]},
    {"id": "iris", "label": "Iris", "role": "holds Data Steward role", "principal": "iris.steward@example.com", "groups": [],
     "attributes": {"ontos:businessRole": ["Data Steward"]}},
    {"id": "dan", "label": "Dan", "role": "member of data-science", "principal": "dan@example.com", "groups": ["group:data-science"]},
]
# Requests: (action, asset) columns of the matrix.
REQUESTS = [
    {"id": "orders", "action": "read", "asset": "uc:demo_enterprise.sales.orders", "label": "read sales.orders"},
    {"id": "summary", "action": "read", "asset": "uc:demo_analytics.reporting.v_sales_summary", "label": "read v_sales_summary"},
    {"id": "inv-read", "action": "read", "asset": "uc:demo_enterprise.finance.invoices", "label": "read finance.invoices"},
    {"id": "inv-mod", "action": "modify", "asset": "uc:demo_enterprise.finance.invoices", "label": "modify finance.invoices"},
    {"id": "hr", "action": "read", "asset": "uc:demo_enterprise.hr.employees", "label": "read hr.employees"},
    {"id": "browse", "action": "ontos:browse", "asset": "uc:demo_enterprise.finance", "label": "browse finance"},
    {"id": "features", "action": "read", "asset": "uc:demo_analytics.data_science.v_customer_features", "label": "read v_customer_features"},
]


class _Notifications:
    """Manual delivery notifies the admins; here the notification is only counted."""
    sent = 0

    def create_delivery_notification(self, db, **kw):
        _Notifications.sent += 1
        return SimpleNamespace(id=f"notification-{_Notifications.sent}")


class _Delivery(DeliveryService):
    def __init__(self, modes):
        super().__init__(settings=SimpleNamespace(DELIVERY_DIRECT_DRY_RUN=True), grant_manager=None,
                         notifications_manager=_Notifications())
        self.modes = modes

    def get_active_modes(self):
        return list(self.modes)


def _short(ref):
    """A policy-body reference as the slides show it."""
    if isinstance(ref, dict):
        return _short(ref.get("source") or ref.get("uid") or ref.get("@id") or "")
    return str(ref or "")


def build():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    db = sessionmaker(autocommit=False, autoflush=False, bind=engine)()
    for table, row in demo.rows():
        db.add(MODELS[table](**row))
    db.flush()
    pm = AccessPoliciesManager(attribute_sources=[])
    rm = PolicyReleaseManager(pm)

    uid_key = {}
    audiences = []
    for a in db.query(AccessAudienceDb).order_by(AccessAudienceDb.id):
        key = f"aud:{a.id[5:8]}"
        uid_key[a.uid] = a.id
        audiences.append({"id": a.id, "uid": a.uid, "name": a.name, "members": list(a.members or []),
                          "refinement": list(a.refinement or [])})
    collections = []
    for c in db.query(AccessAssetCollectionDb).order_by(AccessAssetCollectionDb.id):
        uid_key[c.uid] = c.id
        collections.append({"id": c.id, "uid": c.uid, "name": c.name, "members": list(c.members or [])})
    policies = []
    for p in db.query(AccessPolicyDb).order_by(AccessPolicyDb.id):
        rules = []
        for kind in odrl.RULE_KINDS:
            for r in (p.body or {}).get(kind) or []:
                rules.append({
                    "kind": kind, "action": r.get("action"), "target": _short(r.get("target")),
                    "assignee": _short(r.get("assignee")), "assigner": _short(r.get("assigner")),
                    "constraint": [f"{c.get('leftOperand')} {c.get('operator')} {c.get('rightOperand')}"
                                   for c in r.get("constraint") or [] if c.get("leftOperand")],
                    "duty": [d.get("action") for d in r.get("duty") or []],
                })
        policies.append({"id": p.id, "uid": p.uid, "name": p.name, "type": p.policy_type, "status": p.status,
                         "conflict": p.conflict, "rules": rules})
    jsonld = pm.to_jsonld(db, db.query(AccessPolicyDb).filter_by(name="Sales analytics read").one())
    target = db.query(AccessTargetDb).one()

    matrix = []
    for persona in PERSONAS:
        for req in REQUESTS:
            out = pm.check_access(db, CheckAccessRequest(
                principal=persona["principal"], action=req["action"], asset=req["asset"],
                principal_groups=persona["groups"], principal_attributes=persona.get("attributes") or {},
                resolve_business_roles=False))
            matrix.append({
                "persona": persona["id"], "request": req["id"], "verdict": out["verdict"],
                "explanation": out["explanation"], "pending_duties": out["pending_duties"],
                "matches": [{"policy": m["policy_name"], "kind": m["kind"], "effect": m["effect"],
                             # the evaluation time in dateTime reasons would make every run differ
                             "reasons": [re.sub(r"\(value '[^']*'\)", "(value: now)", x) for x in m["reasons"]]}
                            for m in out["matches"]],
            })

    compiled = rm.compile(db, "uc")
    grants = sorted(({"principal": g["principal"], "type": g["securable_type"], "name": g["securable_name"],
                      "privilege": g["privilege"], "expires": (g.get("expires_at") or "")[:10],
                      "implied": bool(g.get("implied")),
                      "policies": sorted({s.get("policy_name") or "" for s in g.get("sources") or []} - {""})}
                     for g in compiled["plan"]["grants"]),
                    key=lambda g: (g["principal"], g["name"], g["privilege"]))
    gated = sorted({(g.get("source") or {}).get("policy_name") or "" for g in compiled["plan"]["gated"]} - {""})
    release = rm.create_release(db, "uc", "author@demo")
    rm.change_status(db, release.id, "under_review", "author@demo")
    rm.change_status(db, release.id, "approved", "approver@demo")
    refused = None
    try:
        rm.deliver(db, release.id, "admin@demo", _Delivery([DeliveryMode.DIRECT]), modes=["direct"])
    except Exception as e:  # the demo target allows Manual / Indirect only
        refused = type(e).__name__
    delivered = rm.deliver(db, release.id, "admin@demo", _Delivery([DeliveryMode.DIRECT, DeliveryMode.MANUAL]))
    sql = list(delivered.changes.get("sql") or [])
    rm.confirm_applied(db, release.id, "admin@demo")
    ledger = rm.active_ledger(db, "uc")

    # Illustrative live state: everything tracked is there, except one revoked SELECT, plus an
    # out-of-band MODIFY for the same group (what an admin might do in the UC UI).
    live = {}
    for row in ledger:
        live.setdefault((row.securable_type, row.securable_name), {}).setdefault(row.principal, set()).add(row.privilege)
    drop = ("schema", "demo_enterprise.sales", "sales-analysts", "SELECT")
    add = ("schema", "demo_enterprise.sales", "sales-analysts", "MODIFY")
    live[(drop[0], drop[1])][drop[2]].discard(drop[3])
    live[(add[0], add[1])][add[2]].add(add[3])

    class _Live:
        def get_grants(self, securable_type, securable_name):
            got = live.get((securable_type, securable_name), {})
            return {"success": True, "grants": [{"principal": p, "privileges": sorted(v)} for p, v in sorted(got.items()) if v]}

    report = rm.reconcile(db, "uc", _Live(), "system:reconcile")
    drift = PolicyReleaseManager.drift_to_dict(report, full=True)

    return {
        "source": "src/backend/src/data/demo_access_policies.yaml (Ontos retail demo)",
        "personas": PERSONAS, "requests": REQUESTS,
        "audiences": audiences, "collections": collections, "policies": policies,
        "target": {"name": target.name, "key": target.key, "system": target.system, "scope": list(target.scope),
                   "modes": list(target.delivery_modes), "schedule": target.reconcile_schedule},
        "jsonld": {k: jsonld[k] for k in ("uid", "@type", "profile", "conflict", "permission", "prohibition") if k in jsonld},
        "matrix": matrix,
        "compile": {"grants": grants, "gated": gated, "errors": int(bool(compiled["has_errors"])),
                    "issues": sorted({i["code"] for i in compiled["issues"]})},
        "release": {"modes": list(delivered.delivery_modes or []), "status": delivered.status, "direct_refused": refused,
                    "sql": sql, "ledger": len(ledger)},
        "drift": {"status": drift["status"], "counts": drift["counts"],
                  "missing": (drift.get("report") or {}).get("missing") or [],
                  "unmanaged": (drift.get("report") or {}).get("unmanaged") or [],
                  "dropped": list(drop), "added": list(add)},
    }


BEGIN, END = "/* VIZ-DATA:BEGIN */", "/* VIZ-DATA:END */"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--write")
    ap.add_argument("--check")
    a = ap.parse_args()
    data = json.dumps(build(), sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    path = a.write or a.check
    if not path:
        print(data)
        return
    html = Path(path).read_text(encoding="utf-8")
    pat = re.compile(re.escape(BEGIN) + r".*?" + re.escape(END), re.S)
    if not pat.search(html):
        sys.exit(f"{path}: no VIZ-DATA block")
    new = pat.sub(lambda _: BEGIN + data + END, html, count=1)
    if a.check:
        sys.exit(0 if new == html else f"{path}: VIZ-DATA is stale — run --write")
    Path(path).write_text(new, encoding="utf-8")
    print(f"wrote {len(data)} bytes into {path}")


if __name__ == "__main__":
    main()
