from __future__ import annotations

from datetime import timedelta

from poly.models import SocialStats
from poly.pipeline import Scanner
from poly.polymarket.universe import build_universe, reject_reason
from poly.sentiment.base import dedupe_docs
from poly.sentiment.registry import compute_social_stats

from .conftest import (
    NOW,
    FakeClob,
    FakeGamma,
    FakeProvider,
    FakeScorer,
    make_crowd,
    make_docs,
    make_history,
    make_market,
)


# -- universe ---------------------------------------------------------------


def test_reject_reasons_cover_each_filter(settings):
    f = settings.universe
    assert reject_reason(make_market(), f, NOW) is None
    assert reject_reason(make_market(liquidity_usd=10.0), f, NOW) == "illiquid"
    assert reject_reason(make_market(price=0.995), f, NOW) == "price_out_of_range"
    assert reject_reason(make_market(best_bid=0.1, best_ask=0.9), f, NOW) == "spread_too_wide"
    assert reject_reason(make_market(tags=["nba"]), f, NOW) == "excluded_tag"
    assert (
        reject_reason(make_market(question="What price will ETH be on Friday?"), f, NOW)
        == "excluded_pattern"
    )
    assert reject_reason(make_market(end_date=NOW + timedelta(hours=6)), f, NOW) == "resolves_too_soon"
    assert reject_reason(make_market(end_date=NOW + timedelta(days=900)), f, NOW) == "resolves_too_late"
    assert reject_reason(make_market(yes_token_id=None), f, NOW) == "no_token_id"


def test_build_universe_deduplicates_and_records_reasons(settings):
    good = make_market(slug="good", condition_id="a")
    dupe = make_market(slug="good-again", condition_id="a")
    bad = make_market(slug="thin", condition_id="b", liquidity_usd=1.0)
    result = build_universe(FakeGamma([good, dupe, bad]), settings.universe, now=NOW)

    assert [m.slug for m in result.markets] == ["good"]
    assert result.rejected["duplicate"] == 1
    assert result.rejected["illiquid"] == 1
    assert result.considered == 3


# -- corpus assembly --------------------------------------------------------


def test_dedupe_keeps_the_highest_engagement_copy():
    docs = make_docs(2)
    docs[0].url = docs[1].url = "https://example.com/same"
    docs[0].engagement, docs[1].engagement = 5.0, 50.0
    deduped = dedupe_docs(docs)
    assert len(deduped) == 1
    assert deduped[0].engagement == 50.0


def test_social_stats_flag_a_chatter_spike():
    quiet = make_docs(20, spread_hours=24.0)  # ~1/day over 20 days
    burst = make_docs(30, spread_hours=0.5)   # 30 posts inside the last 15h
    assert compute_social_stats(quiet, now=NOW, baseline_days=21).volume_z < 1.0
    assert compute_social_stats(quiet + burst, now=NOW, baseline_days=21).volume_z > 3.0


def test_social_stats_on_an_empty_corpus():
    assert compute_social_stats([], now=NOW, baseline_days=21) == SocialStats()


# -- scanner ----------------------------------------------------------------


def _scanner(settings, *, market=None, crowd=None, docs=None, history=None, book=None):
    market = market or make_market()
    return Scanner(
        settings,
        http=object(),
        gamma=FakeGamma([market]),
        clob=FakeClob(history=history if history is not None else make_history([0.42] * 20 + [0.30] * 5), book=book),
        providers=[FakeProvider(docs if docs is not None else make_docs(14))],
        scorer=FakeScorer(crowd or make_crowd(crowd_prob=0.70)),
    )


def test_scan_emits_a_candidate_for_a_clean_divergence(settings, book):
    settings.signal.min_score = 0.0
    settings.signal.min_net_edge = -1.0
    result = _scanner(settings, book=book).scan()

    assert result.markets_analyzed == 1
    assert len(result.candidates) == 1
    candidate = result.candidates[0]
    assert candidate.side == "NO"          # crowd is bullish, we fade it
    assert candidate.divergence > 0
    assert candidate.fair_value < candidate.market.price


def test_scan_skips_markets_with_too_little_commentary(settings):
    settings.sentiment.min_docs_required = 20
    result = _scanner(settings, docs=make_docs(3)).scan()
    assert result.candidates == []
    assert result.analysis_rejected["insufficient_corpus"] == 1


def test_scan_skips_an_off_topic_corpus(settings):
    result = _scanner(settings, crowd=make_crowd(relevance=0.05)).scan()
    assert result.analysis_rejected["corpus_off_topic"] == 1


def test_scan_drops_priced_in_markets(settings):
    settings.signal.min_score = 0.0
    settings.signal.min_net_edge = -1.0
    # Crowd bearish and price already fell: the news is public.
    result = _scanner(settings, crowd=make_crowd(crowd_prob=0.10, has_public_catalyst=True)).scan()
    assert result.candidates == []
    assert result.analysis_rejected


def test_scan_enforces_the_score_threshold(settings):
    settings.signal.min_score = 0.99
    settings.signal.min_net_edge = -1.0
    result = _scanner(settings).scan()
    assert result.candidates == []
    assert result.analysis_rejected["score_too_low"] == 1


def test_scanner_falls_back_to_the_lexicon_when_the_llm_fails(settings):
    class Boom:
        def read_crowd(self, **kwargs):
            raise RuntimeError("api down")

    settings.scoring.min_relevance = 0.0
    scanner = _scanner(settings)
    scanner.scorer = Boom()
    candidate, reason = scanner.analyze_market(make_market())

    assert reason is None
    assert candidate is not None
    assert candidate.crowd.scorer == "lexicon"
    assert "llm unavailable" in candidate.crowd.rationale


def test_offline_mode_uses_the_lexicon_and_warns(settings):
    settings.scoring.offline = True
    settings.scoring.min_relevance = 0.0
    scanner = Scanner(
        settings,
        http=object(),
        gamma=FakeGamma([make_market()]),
        clob=FakeClob(history=make_history([0.30] * 25)),
        providers=[FakeProvider(make_docs(14))],
    )
    candidate, _ = scanner.analyze_market(make_market())
    assert scanner.scorer is None
    assert candidate is not None
    assert any("lexicon" in w for w in candidate.warnings)


def test_scan_result_serializes(settings, book):
    settings.signal.min_score = 0.0
    settings.signal.min_net_edge = -1.0
    payload = _scanner(settings, book=book).scan().to_dict()
    assert payload["candidates"][0]["market"]["url"].startswith("https://polymarket.com/")
    assert "secrets" in payload["settings"]
    assert all(isinstance(v, bool) for v in payload["settings"]["secrets"].values())


def test_analysis_errors_are_recorded_not_raised(settings):
    class BadClob:
        def get_price_history(self, *a, **k):
            raise RuntimeError("clob exploded")

        def get_book(self, *a, **k):
            return None

    scanner = _scanner(settings)
    scanner.clob = BadClob()
    result = scanner.scan()
    assert result.analysis_rejected["error"] == 1
    assert result.errors
