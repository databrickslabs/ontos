"""Per-signal similarity between two concepts.

Each function returns a ``SignalResult``. A signal that cannot apply to the pair
(no synonyms, no parents, no definition on either side, no embedding) gets
``score=None``: the scorer leaves it out and reports it as not informative.
"""

from __future__ import annotations

import math
import re
from typing import Iterable, List, Optional, Sequence, Tuple

from ..term_mapping.naming import depluralize, similarity
from .types import ConceptProfile, SignalResult

# Weights of the signals. The score is renormalised over the ones that apply;
# ``evidence_coverage`` is the share of this total that applied.
WEIGHTS = {"label": 0.35, "synonym": 0.20, "parent": 0.15, "definition": 0.15, "embedding": 0.15}

_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_SPLIT = re.compile(r"[^A-Za-z0-9]+")
_STOP = frozenset(
    "a an and are as at be by for from has have in is it its of on or that the this to was "
    "were which with into than then also any all each other such used use uses".split()
)
MIN_DEFINITION_TOKENS = 3


def label_tokens(text: str) -> List[str]:
    """Lower-case, singular word tokens of a label (camelCase, snake_case and spaces split)."""
    spaced = _CAMEL.sub(" ", text or "")
    return [depluralize(t.lower()) for t in _SPLIT.split(spaced) if t]


def label_key(text: str) -> str:
    return "".join(label_tokens(text))


def label_similarity(a: str, b: str) -> float:
    """1.0 for the same words (case, plural and separators aside), else the better of
    character similarity and word overlap."""
    ta, tb = label_tokens(a), label_tokens(b)
    if not ta or not tb:
        return 0.0
    ka, kb = "".join(ta), "".join(tb)
    if ka == kb:
        return 1.0
    sa, sb = set(ta), set(tb)
    jaccard = len(sa & sb) / len(sa | sb)
    return round(max(similarity(ka, kb), jaccard), 4)


def definition_tokens(text: str) -> set:
    return {
        depluralize(t.lower())
        for t in _SPLIT.split(text or "")
        if len(t) > 2 and t.lower() not in _STOP and not t.isdigit()
    }


def label_signal(src: ConceptProfile, tgt: ConceptProfile) -> SignalResult:
    score = label_similarity(src.label, tgt.label)
    return SignalResult("label", score, WEIGHTS["label"], f"'{src.label}' ~ '{tgt.label}'")


def _all_labels(p: ConceptProfile) -> List[Tuple[str, bool]]:
    return [(p.label, True)] + [(a, False) for a in p.alt_labels if a and a.strip()]


def synonym_signal(src: ConceptProfile, tgt: ConceptProfile) -> SignalResult:
    """Best match over the label pairs that involve at least one synonym (altLabel)."""
    w = WEIGHTS["synonym"]
    src_labels, tgt_labels = _all_labels(src), _all_labels(tgt)
    if len(src_labels) == 1 and len(tgt_labels) == 1:
        return SignalResult("synonym", None, w, reason="no_synonyms")
    best, pair = -1.0, ("", "")
    for sl, s_pref in src_labels:
        for tl, t_pref in tgt_labels:
            if s_pref and t_pref:
                continue
            s = label_similarity(sl, tl)
            if s > best:
                best, pair = s, (sl, tl)
    return SignalResult("synonym", max(best, 0.0), w, f"'{pair[0]}' ~ '{pair[1]}'")


def parent_signal(src: ConceptProfile, tgt: ConceptProfile) -> SignalResult:
    """How well the broader concepts agree: mean best match, both directions."""
    w = WEIGHTS["parent"]
    sp = [p for p in src.parent_labels if p]
    tp = [p for p in tgt.parent_labels if p]
    if not sp or not tp:
        return SignalResult("parent", None, w, reason="no_parents")

    def mean_best(a: Sequence[str], b: Sequence[str]) -> float:
        return sum(max(label_similarity(x, y) for y in b) for x in a) / len(a)

    score = round((mean_best(sp, tp) + mean_best(tp, sp)) / 2, 4)
    return SignalResult("parent", score, w, f"[{', '.join(sp[:3])}] ~ [{', '.join(tp[:3])}]")


def definition_signal(src: ConceptProfile, tgt: ConceptProfile) -> SignalResult:
    """Cosine of the content-word sets of the two definitions."""
    w = WEIGHTS["definition"]
    a, b = definition_tokens(src.definition), definition_tokens(tgt.definition)
    if len(a) < MIN_DEFINITION_TOKENS or len(b) < MIN_DEFINITION_TOKENS:
        return SignalResult("definition", None, w, reason="no_definition")
    shared = a & b
    score = round(len(shared) / math.sqrt(len(a) * len(b)), 4)
    detail = "shared words: " + ", ".join(sorted(shared)[:6]) if shared else "no shared words"
    return SignalResult("definition", score, w, detail)


def embedding_signal(similarity_value: Optional[float]) -> SignalResult:
    """Cosine similarity from the search embeddings (#1096), when both sides have one."""
    w = WEIGHTS["embedding"]
    if similarity_value is None:
        return SignalResult("embedding", None, w, reason="no_embedding")
    score = round(max(0.0, min(1.0, float(similarity_value))), 4)
    return SignalResult("embedding", score, w, f"cosine {score:.2f}")


def all_signals(
    src: ConceptProfile, tgt: ConceptProfile, embedding_similarity: Optional[float] = None
) -> List[SignalResult]:
    return [
        label_signal(src, tgt),
        synonym_signal(src, tgt),
        parent_signal(src, tgt),
        definition_signal(src, tgt),
        embedding_signal(embedding_similarity),
    ]


def lexical_prefilter_score(src: ConceptProfile, tgt: ConceptProfile) -> float:
    """Cheap recall score: best label or synonym similarity."""
    best = 0.0
    for sl, _ in _all_labels(src):
        for tl, _ in _all_labels(tgt):
            best = max(best, label_similarity(sl, tl))
    return best


# Words of one letter carry no meaning on their own; two-letter ones do ("ID", "PO", "KG").
MIN_TOKEN_LENGTH = 2


def tokens_of(profile: ConceptProfile) -> Iterable[str]:
    for text, _ in _all_labels(profile):
        for t in label_tokens(text):
            if len(t) >= MIN_TOKEN_LENGTH and t not in _STOP:
                yield t


def name_keys_of(profile: ConceptProfile) -> Iterable[str]:
    """The whole label and each synonym as one key (words joined, as ``label_key``)."""
    for text, _ in _all_labels(profile):
        key = label_key(text)
        if key:
            yield key
