"""ARF 1.2.0 beta, author feedback A2: the DNA-Coefficient is labelled "(decision-log only)" (#1294).

The coefficient measures the decision log only. Every DNA run and the compute responses report
``instruments: ["decision_log"]``, and the user-visible text says so. The field names do not change.
"""
import asyncio
import json
import re
from pathlib import Path

from src.common import authority_resolution_dna as authority_dna
from src.controller.authority_resolution_manager import AuthorityResolutionManager
from src.models.authority_resolution import AuthorityRelationCreate, CriterionInput
from src.routes import authority_resolution_routes as routes

LABEL = "DNA-Coefficient (decision-log only)"
EN = Path(__file__).resolve().parents[4] / "frontend" / "src" / "i18n" / "locales" / "en" / "authority-resolution.json"


def _measured(db):
    mgr = AuthorityResolutionManager()
    rel = mgr.create_relation(db, AuthorityRelationCreate(
        name="Instruments AR", slug="instruments-ar", criteria=[CriterionInput(name="Ok", rule="ASSERT TRUE")],
    ), caller_is_admin=True)
    db.commit()
    mgr.compute_dnaco(db, rel.id, rows=[{"actor_identity": "a"}])
    db.commit()
    return mgr, rel


def test_the_decision_log_is_the_only_instrument():
    assert authority_dna.DNA_INSTRUMENTS == ("decision_log",)


def test_the_run_list_reports_its_instrument(db_session):
    _, rel = _measured(db_session)
    runs = asyncio.run(routes.list_dna_runs(rel.id, db_session, True))
    assert runs and all(r["instruments"] == ["decision_log"] for r in runs)


def test_no_user_visible_english_text_uses_the_bare_term():
    """Every English mention of the coefficient carries the label (the field names are not text)."""
    text = json.dumps(json.loads(EN.read_text(encoding="utf-8")), ensure_ascii=False)
    bare = [m.start() for m in re.finditer(r"DNA-Coefficient(?! \(decision-log only\))", text)]
    assert bare == []
    assert LABEL in text
