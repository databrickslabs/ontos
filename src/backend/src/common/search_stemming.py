"""Conservative English stemming for search terms (#1851).

Stemming is query-side only: a query term also matches through its stem, with
the field's own match type (prefix, substring, exact or fuzzy). The stem is a
prefix of the word's singular and plural, so a prefix or substring field finds
both: ``customers`` -> ``customer`` finds "Customer" and "Customers"; ``policy``
and ``policies`` -> ``polic`` find "Policy" and "Policies". Nothing is stemmed
at index time, so neither backend needs a reindex, and the Postgres backend
scores the stem with the same SQL as the term itself.

Only regular plurals are handled (``-s``, ``-es`` after a sibilant, ``-ies``)
plus a final consonant + ``-y``, and only for ASCII words whose stem keeps at
least four letters, so short words and codes ("data", "v3", "pos") are left
alone. ``-ing`` / ``-ed`` are not stemmed: on the labeled evaluation they move
no query into the top 5 and cost hybrid MRR (see the #1851 PR). The price of
what is stemmed is some over-matching: ``polic`` also finds "police".
"""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Optional

_MIN_STEM = 4
_WORD = re.compile(r"[a-z]+")
_VOWELS = frozenset("aeiou")
# Endings that look like a plural -s but aren't one (class, status, analysis, news).
_NOT_PLURAL = ("ss", "us", "is", "ews")
# "-es" after a sibilant: dropping "es" leaves a prefix of the singular whether
# that ends in the sibilant (batch, status) or in "-se"/"-ze" (database, size).
_SIBILANT_ES = ("ses", "shes", "ches", "xes", "zes")


@lru_cache(maxsize=4096)
def stem(token: str) -> str:
    """The stem of a lower-cased query term, or the term itself when no rule applies."""
    if not _WORD.fullmatch(token or ""):
        return token
    for cand in _candidates(token):       # longest strip first; the first long enough wins
        if len(cand) >= _MIN_STEM:
            return cand
    return token


def _candidates(token: str) -> list:
    if token.endswith("ies"):
        return [token[:-3]]               # policies -> polic
    if token.endswith("zzes"):
        return [token[:-3]]               # quizzes -> quiz
    if token.endswith(("ses", "zes")):
        return [token[:-2], token[:-1]]   # statuses -> status; too short: sizes -> size, cases -> case
    if token.endswith(_SIBILANT_ES):
        return [token[:-2]]               # batches -> batch (boxes: "box" too short, unstemmed)
    if token.endswith("s") and not token.endswith(_NOT_PLURAL):
        return [token[:-1]]               # customers -> customer
    if token.endswith("y") and token[-2:-1] not in _VOWELS:
        return [token[:-1]]               # policy -> polic (a prefix of "policies")
    return []


def stem_variant(token: str) -> Optional[str]:
    """The stem when it differs from ``token``, else None (nothing extra to match)."""
    s = stem(token)
    return s if s != token else None
