"""Offline stance scorer - the fallback when no Anthropic key is configured.

This is deliberately crude and it knows it. Stance toward a *proposition* is not
polarity: "this is a disaster for Biden" is negative sentiment and a YES for
"Will Biden's approval fall?". A keyword scorer cannot tell those apart, so this
module reports low `conviction` and low `relevance`, which the signal layer
treats as weak evidence rather than as a read.

Use it to develop offline and to sanity-check plumbing. Do not trade on it.
"""

from __future__ import annotations

import math
import re

from ..models import CrowdRead, Doc

# Markers that the writer expects the proposition to happen.
_YES_MARKERS = {
    "definitely": 2.0, "certain": 2.0, "guaranteed": 2.0, "lock": 1.8,
    "obviously": 1.5, "clearly": 1.2, "confirmed": 2.0,
    "inevitable": 2.0, "no doubt": 2.0, "for sure": 1.8, "already happening": 2.0,
    "will happen": 1.8, "is happening": 1.8, "going to happen": 1.6,
    "easy money": 1.5, "free money": 1.5, "slam dunk": 1.8, "done deal": 2.0,
    "bullish": 1.2, "likely": 1.0, "expect": 0.8, "on track": 1.2,
}

# Markers that the writer expects it not to happen.
_NO_MARKERS = {
    "no chance": 2.0, "never": 1.5, "not going to happen": 2.0, "won't happen": 2.0,
    "wont happen": 2.0, "impossible": 2.0, "nonsense": 1.2, "cope": 1.2,
    "hopium": 1.5, "delusional": 1.5, "doubt": 1.0, "unlikely": 1.4,
    "not happening": 2.0, "fantasy": 1.3, "overhyped": 1.3, "bearish": 1.2,
    "fell through": 1.6, "denied": 1.4, "ruled out": 1.8, "called off": 1.8,
}

_NEGATORS = re.compile(r"\b(not|no|never|isn'?t|aren'?t|won'?t|doesn'?t|didn'?t|can'?t|hardly)\b")


def _score_doc(text: str) -> float:
    """Signed stance for one document; positive leans YES."""
    lowered = text.lower()
    score = 0.0
    for phrase, weight in _YES_MARKERS.items():
        if phrase not in lowered:
            continue
        score += -weight if _negated_near(lowered, phrase) else weight
    for phrase, weight in _NO_MARKERS.items():
        if phrase not in lowered:
            continue
        score -= -weight if _negated_near(lowered, phrase) else weight
    return score


def _negated_near(text: str, phrase: str, window: int = 30) -> bool:
    """Whether a negator sits just before the marker ("not a lock")."""
    idx = text.find(phrase)
    if idx < 0:
        return False
    return bool(_NEGATORS.search(text[max(0, idx - window) : idx]))


def lexicon_read(
    docs: list[Doc], *, engagement_exponent: float = 0.35, max_weight: float = 6.0
) -> CrowdRead:
    """Engagement-weighted stance across the corpus, shrunk hard toward 0.5."""
    if not docs:
        return CrowdRead(
            crowd_prob=0.5,
            conviction=0.0,
            relevance=0.0,
            has_public_catalyst=False,
            rationale="no documents",
            scorer="lexicon",
            doc_count=0,
        )

    total_weight = 0.0
    weighted_score = 0.0
    yes_docs = no_docs = unclear_docs = 0

    for doc in docs:
        raw = _score_doc(doc.text)
        weight = doc.weight(engagement_exponent, max_weight)
        total_weight += weight
        weighted_score += weight * raw
        if raw > 0.5:
            yes_docs += 1
        elif raw < -0.5:
            no_docs += 1
        else:
            unclear_docs += 1

    mean_score = weighted_score / total_weight if total_weight else 0.0
    # Squash to a probability, then shrink toward 0.5 by how much of the corpus
    # actually expressed a stance at all.
    raw_prob = 1.0 / (1.0 + math.exp(-mean_score / 1.5))
    opinionated = (yes_docs + no_docs) / len(docs)
    crowd_prob = 0.5 + (raw_prob - 0.5) * opinionated

    return CrowdRead(
        crowd_prob=round(crowd_prob, 4),
        # Capped low on purpose: this scorer should never drive a large position.
        conviction=round(min(0.4, opinionated), 3),
        relevance=round(min(0.5, 0.2 + 0.3 * opinionated), 3),
        has_public_catalyst=False,
        catalyst_summary="",
        stance_yes=yes_docs,
        stance_no=no_docs,
        stance_unclear=unclear_docs,
        rationale=(
            f"lexicon fallback over {len(docs)} docs; "
            f"{yes_docs} lean yes, {no_docs} lean no, {unclear_docs} unclear"
        ),
        scorer="lexicon",
        doc_count=len(docs),
    )
