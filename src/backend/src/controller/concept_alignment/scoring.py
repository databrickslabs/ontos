"""Informative score, evidence coverage and the link-type bands."""

from __future__ import annotations

from typing import List, Optional, Tuple

from .signals import WEIGHTS, label_key, label_tokens
from .types import (
    BROAD_MATCH,
    CLOSE_MATCH,
    EXACT_MATCH,
    ConceptProfile,
    Demotion,
    SignalResult,
)

EXACT_MIN = 0.90
CLOSE_MIN = 0.70
BROAD_MIN = 0.45  # only with a direction hint (see ``broader_hint``)
MIN_COVERAGE_FOR_EXACT = 0.50
NAMES_AGREE_AT_LEAST = 0.60  # an exactMatch needs a label (or synonym) that agrees
# Same name but unrelated meaning: the definitions or the parents disagree this much.
DIFFERENT_MEANING_BELOW = 0.20
SAME_NAME_AT_LEAST = 0.95
DEMOTION_FACTOR = 0.5
TOTAL_WEIGHT = sum(WEIGHTS.values())

DEMOTE_DEFINITIONS = "same_name_different_definition"
DEMOTE_PARENTS = "same_name_different_parents"
LOW_COVERAGE = "low_evidence_coverage"


def informative_score(signals: List[SignalResult]) -> Tuple[float, float]:
    """(score, evidence_coverage). The score is the weighted mean of the signals that
    apply; coverage is the share of the total signal weight that applied. A pair where
    nothing applies scores 0 with coverage 0."""
    used = [s for s in signals if s.informative]
    weight = sum(s.weight for s in used)
    if weight <= 0:
        return 0.0, 0.0
    score = sum(s.weight * (s.score or 0.0) for s in used) / weight
    return round(score, 4), round(weight / TOTAL_WEIGHT, 4)


def shown_score(signals: List[SignalResult]) -> Tuple[float, float]:
    """(score, evidence_coverage) as the steward sees them in a suggestion: ``informative_score``,
    with a different name not counted against a pair that two or more other signals support
    ("Vendor" / "Supplier"): the label then counts as neutral, not as a veto. What a decision
    stores, so the audit trail matches what was shown."""
    score, coverage = informative_score(signals)
    others = [s for s in signals if s.informative and s.name != "label"]
    if len(others) >= 2:
        others_score, _ = informative_score(others)
        if others_score > score:
            score = others_score
    return score, coverage


def broader_hint(src: ConceptProfile, tgt: ConceptProfile) -> Optional[str]:
    """Why the target may be a broader concept of the source, else None: its label is a
    strict part of the source label ("Savings Account" -> "Account"), or it is named like
    one of the source's parents."""
    st, tt = set(label_tokens(src.label)), set(label_tokens(tgt.label))
    if tt and tt < st:
        return f"'{tgt.label}' is part of '{src.label}'"
    tk = label_key(tgt.label)
    if tk and any(label_key(p) == tk for p in src.parent_labels):
        return f"'{tgt.label}' is a parent of '{src.label}'"
    return None


def same_name_checks(signals: List[SignalResult]) -> List[Demotion]:
    """Deterministic same-name-different-meaning check: the names match but the
    definitions, or the parents, are unrelated."""
    by_name = {s.name: s for s in signals}
    label = by_name["label"]
    if (label.score or 0.0) < SAME_NAME_AT_LEAST:
        return []
    out: List[Demotion] = []
    definition = by_name["definition"]
    if definition.informative and (definition.score or 0.0) < DIFFERENT_MEANING_BELOW:
        out.append(Demotion(DEMOTE_DEFINITIONS, definition.detail))
    parent = by_name["parent"]
    if parent.informative and (parent.score or 0.0) < DIFFERENT_MEANING_BELOW:
        out.append(Demotion(DEMOTE_PARENTS, parent.detail))
    return out


def classify(
    src: ConceptProfile,
    tgt: ConceptProfile,
    signals: List[SignalResult],
    min_score: float = BROAD_MIN,
) -> Optional[dict]:
    """Score one pair and pick its link type; None when it is below every band.

    - exactMatch: score >= 0.90 with coverage >= 0.5 (a name-only match is not shown as
      strong evidence: it drops to closeMatch).
    - closeMatch: score >= 0.70 (and exact-band pairs whose names differ).
    - broadMatch: score >= 0.45 and the target reads as broader (``broader_hint``).
    A pair that fails the same-name check keeps its type at most closeMatch and is
    ranked lower, with the reason, instead of being hidden.
    """
    score, coverage = shown_score(signals)
    if score < max(min_score, BROAD_MIN):
        return None
    demotions = same_name_checks(signals)
    hint = broader_hint(src, tgt)
    same_name = label_key(src.label) == label_key(tgt.label)

    if hint and not same_name and score < EXACT_MIN:
        link_type = BROAD_MATCH
    elif score >= EXACT_MIN:
        link_type = EXACT_MATCH
    elif score >= CLOSE_MIN:
        link_type = CLOSE_MATCH
    elif hint:
        link_type = BROAD_MATCH
    else:
        return None

    names_agree = (
        max((s.score or 0.0) for s in signals if s.informative and s.name in ("label", "synonym"))
        >= NAMES_AGREE_AT_LEAST
    )
    if link_type == EXACT_MATCH and not names_agree:
        link_type = CLOSE_MATCH  # different names: at most a close match
    if link_type == EXACT_MATCH and coverage < MIN_COVERAGE_FOR_EXACT:
        link_type = CLOSE_MATCH
        demotions.append(
            Demotion(LOW_COVERAGE, f"only {coverage:.0%} of the evidence applies to this pair")
        )
    if demotions and link_type == EXACT_MATCH:
        link_type = CLOSE_MATCH

    rank = score * (0.5 + 0.5 * coverage)
    if any(d.code in (DEMOTE_DEFINITIONS, DEMOTE_PARENTS) for d in demotions):
        rank *= DEMOTION_FACTOR
    return {
        "link_type": link_type,
        "score": score,
        "evidence_coverage": coverage,
        "rank_score": round(rank, 4),
        "low_evidence": coverage < MIN_COVERAGE_FOR_EXACT,
        "demotions": demotions,
        "broader_hint": hint if link_type == BROAD_MATCH else None,
    }
