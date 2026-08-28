"""Turn a market question into search queries.

A Polymarket question ("Will the Fed cut rates by more than 25bps before the
September meeting?") is a bad search query: the interrogative framing and the
deadline clause both hurt recall. What retrieves the relevant conversation is
the *entities plus the claim*, so that is what gets extracted here.

The heuristic path is deterministic, free and covers most markets. `LlmScorer`
can generate better queries for the awkward ones; see `llm.suggest_queries`.
"""

from __future__ import annotations

import re

# Leading interrogative scaffolding that carries no retrieval signal.
_LEADING = re.compile(
    r"^\s*(will|would|does|do|did|is|are|was|were|can|could|shall|should|has|have"
    r"|who|whom|what|which|when|where|how many|how much|how)\s+",
    re.IGNORECASE,
)

# Deadline clauses: "before September 30", "by Q3 2026", "on or before ...".
_DATE_TAIL = re.compile(
    r"\s*\b(before|by|on or before|prior to|no later than|after|during|in)\s+"
    r"((jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s*\d{0,4}"
    r"|q[1-4]\s*\d{0,4}"
    r"|\d{4}"
    r"|the\s+(end|close|start)\s+of[^?]*"
    r"|(next|this)\s+(week|month|year|quarter))\b[^?]*",
    re.IGNORECASE,
)

_TRAILING_JUNK = re.compile(r"[\s?.!,;:]+$")
_PUNCT = re.compile(r"[\"“”'’()\[\]]")

_ENTITY = re.compile(
    r"\b(?:[A-Z][\w&.'’-]*(?:\s+(?:of|the|for|and|de|van|von)\s+)?)"
    r"(?:\s+[A-Z][\w&.'’-]*)*\b"
)

# Words that are capitalized because they start a sentence, not because they
# name anything.
_ENTITY_STOPWORDS = {
    "will", "would", "does", "do", "did", "is", "are", "was", "were", "can",
    "could", "shall", "should", "has", "have", "who", "what", "which", "when",
    "where", "how", "the", "a", "an", "and", "or", "but", "if", "before",
    "after", "by", "in", "on", "at", "to", "for", "of", "yes", "no", "any",
    "more", "less", "than", "least", "most", "there", "this", "that", "it",
}

_QUOTED = re.compile(r"[\"“](.+?)[\"”]")


def _normalize(text: str) -> str:
    return _TRAILING_JUNK.sub("", _PUNCT.sub(" ", text)).strip()


def core_claim(question: str) -> str:
    """Strip interrogative framing and deadline clauses down to the claim."""
    text = question.strip()
    text = _DATE_TAIL.sub("", text)
    text = _LEADING.sub("", text)
    text = _normalize(text)
    return re.sub(r"\s{2,}", " ", text)


def extract_entities(text: str, *, limit: int = 6) -> list[str]:
    """Proper-noun-ish spans, longest first, deduped case-insensitively."""
    found: list[str] = []
    for raw in _ENTITY.findall(text):
        candidate = _normalize(raw)
        if not candidate:
            continue
        words = candidate.split()
        # Drop a leading sentence-start capital ("Will Trump" -> "Trump").
        while words and words[0].lower() in _ENTITY_STOPWORDS:
            words.pop(0)
        while words and words[-1].lower() in _ENTITY_STOPWORDS:
            words.pop()
        if not words:
            continue
        candidate = " ".join(words)
        if len(candidate) < 3 or candidate.lower() in _ENTITY_STOPWORDS:
            continue
        found.append(candidate)

    ranked = sorted(found, key=lambda e: (-len(e.split()), -len(e)))
    seen: set[str] = set()
    out: list[str] = []
    for entity in ranked:
        key = entity.lower()
        # Skip entities wholly contained in one already kept.
        if key in seen or any(key in kept.lower() for kept in out):
            continue
        seen.add(key)
        out.append(entity)
        if len(out) >= limit:
            break
    return out


def build_queries(
    question: str,
    *,
    event_title: str = "",
    limit: int = 3,
    max_words: int = 12,
) -> list[str]:
    """Build up to `limit` search queries, most specific first."""
    claim = core_claim(question)
    entities = extract_entities(f"{question} {event_title}")

    queries: list[str] = []

    def push(value: str) -> None:
        cleaned = re.sub(r"\s{2,}", " ", value).strip()
        if not cleaned or len(cleaned) < 3:
            return
        words = cleaned.split()
        if len(words) > max_words:
            cleaned = " ".join(words[:max_words])
        if cleaned.lower() not in {q.lower() for q in queries}:
            queries.append(cleaned)

    # 1. Any explicitly quoted phrase is the author's own keyword.
    for quoted in _QUOTED.findall(question):
        push(quoted)

    # 2. The claim itself, minus question scaffolding.
    push(claim)

    # 3. The two leading entities together - high precision, good recall.
    if len(entities) >= 2:
        push(f"{entities[0]} {entities[1]}")

    # 4. The leading entity plus the claim's distinguishing verb phrase.
    if entities:
        remainder = claim
        for entity in entities:
            remainder = re.sub(re.escape(entity), " ", remainder, flags=re.IGNORECASE)
        remainder_words = [w for w in remainder.split() if len(w) > 3][:4]
        if remainder_words:
            push(f"{entities[0]} {' '.join(remainder_words)}")
        else:
            push(entities[0])

    return queries[:limit]
