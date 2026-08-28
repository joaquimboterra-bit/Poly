from __future__ import annotations

import pytest

from poly.nlp.queries import build_queries, core_claim, extract_entities


@pytest.mark.parametrize(
    "question,expected_absent",
    [
        ("Will the Fed cut rates before September 2026?", ["before september"]),
        ("Will Acme merge with Zenith by the end of Q3?", ["by the end"]),
        ("Does Alice resign in 2026?", ["in 2026"]),
    ],
)
def test_core_claim_strips_scaffolding_and_deadlines(question, expected_absent):
    claim = core_claim(question).lower()
    assert not claim.startswith(("will", "does", "is"))
    for fragment in expected_absent:
        assert fragment not in claim


def test_extract_entities_drops_the_leading_question_word():
    entities = extract_entities("Will Donald Trump pardon Sam Bankman-Fried?")
    assert "Donald Trump" in entities
    assert not any(e.lower().startswith("will") for e in entities)


def test_extract_entities_deduplicates_contained_spans():
    entities = extract_entities("Acme Corp and Acme Corp again, plus Zenith Labs")
    assert entities.count("Acme Corp") == 1
    assert "Zenith Labs" in entities


def test_build_queries_prefers_quoted_phrases():
    queries = build_queries('Will the bill named "Clean Skies Act" pass the Senate?')
    assert queries[0] == "Clean Skies Act"


def test_build_queries_returns_distinct_non_empty_queries():
    queries = build_queries(
        "Will Acme Corp announce a merger with Zenith Labs before September 2026?",
        event_title="Acme M&A",
        limit=3,
    )
    assert 1 <= len(queries) <= 3
    assert all(q.strip() for q in queries)
    assert len(set(q.lower() for q in queries)) == len(queries)
    assert not any("?" in q for q in queries)
    assert any("Acme" in q for q in queries)


def test_build_queries_caps_query_length():
    long_question = "Will " + " ".join(f"Word{i}" for i in range(40)) + "?"
    for query in build_queries(long_question, max_words=12):
        assert len(query.split()) <= 12


def test_build_queries_handles_a_degenerate_question():
    assert build_queries("?") == []
