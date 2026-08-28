from __future__ import annotations

from poly.config import SignalConfig
from poly.models import SocialStats
from poly.signals.classify import classify_archetype
from poly.signals.edge import compute_edge, fair_value
from poly.signals.informed import informed_flow
from poly.signals.score import composite_score, timing_factor

from .conftest import make_crowd, make_history, make_market

QUIET = SocialStats(docs_recent=3, docs_baseline_per_day=2.0, volume_z=0.2)
LOUD = SocialStats(docs_recent=40, docs_baseline_per_day=2.0, volume_z=6.0)


# -- informed flow ----------------------------------------------------------


def test_quiet_step_move_against_the_crowd_scores_high(book):
    # Crowd is bullish (0.65); the price stepped down to 0.30 with no chatter.
    market = make_market(price=0.30, volume_24h_usd=30_000.0, liquidity_usd=40_000.0)
    history = make_history([0.42] * 20 + [0.30] * 5, step_hours=1.0)
    flow = informed_flow(
        market, history=history, book=book, social=QUIET, crowd=make_crowd(crowd_prob=0.65)
    )
    assert flow.move_opposes_crowd
    assert flow.score > 0.6
    assert flow.price_move_24h < 0


def test_loud_crowd_with_a_public_catalyst_scores_low(book):
    market = make_market(price=0.30, volume_24h_usd=30_000.0)
    history = make_history([0.42] * 20 + [0.30] * 5, step_hours=1.0)
    flow = informed_flow(
        market,
        history=history,
        book=book,
        social=LOUD,
        crowd=make_crowd(crowd_prob=0.65, has_public_catalyst=True, catalyst_summary="deal reported dead"),
    )
    assert flow.score < 0.6
    assert any("catalyst" in note for note in flow.notes)


def test_flat_price_with_no_history_falls_back_to_gamma_deltas(book):
    market = make_market(price=0.30, price_change_24h=-0.09)
    flow = informed_flow(market, history=[], book=book, social=QUIET, crowd=make_crowd())
    assert flow.price_move_24h == -0.09


def test_informed_score_is_bounded(book):
    market = make_market(price=0.30, volume_24h_usd=10_000_000.0, liquidity_usd=1.0)
    history = make_history([0.9] * 20 + [0.1] * 5, step_hours=1.0)
    flow = informed_flow(market, history=history, book=book, social=QUIET, crowd=make_crowd())
    assert 0.0 <= flow.score <= 1.0


# -- classification ---------------------------------------------------------


def test_silent_repricing_when_price_walks_away_quietly(book):
    market = make_market(price=0.30)
    crowd = make_crowd(crowd_prob=0.65)
    history = make_history([0.42] * 20 + [0.30] * 5, step_hours=1.0)
    flow = informed_flow(market, history=history, book=book, social=QUIET, crowd=crowd)
    archetype, reasons = classify_archetype(market, crowd, QUIET, flow, min_divergence=0.12)
    assert archetype == "silent_repricing"
    assert reasons


def test_crowd_noise_when_the_crowd_is_loud_and_price_is_flat(book):
    market = make_market(price=0.30)
    crowd = make_crowd(crowd_prob=0.70)
    history = make_history([0.30] * 25, step_hours=1.0)
    flow = informed_flow(market, history=history, book=book, social=LOUD, crowd=crowd)
    archetype, _ = classify_archetype(market, crowd, LOUD, flow, min_divergence=0.12)
    assert archetype == "crowd_noise"


def test_priced_in_when_price_and_chatter_move_together(book):
    market = make_market(price=0.30)
    crowd = make_crowd(crowd_prob=0.15)  # crowd bearish, price fell too
    history = make_history([0.42] * 20 + [0.30] * 5, step_hours=1.0)
    flow = informed_flow(market, history=history, book=book, social=LOUD, crowd=crowd)
    archetype, _ = classify_archetype(market, crowd, LOUD, flow, min_divergence=0.12)
    assert archetype == "priced_in"


def test_small_divergence_is_no_signal(book):
    market = make_market(price=0.30)
    crowd = make_crowd(crowd_prob=0.33)
    flow = informed_flow(market, history=[], book=book, social=QUIET, crowd=crowd)
    archetype, _ = classify_archetype(market, crowd, QUIET, flow, min_divergence=0.12)
    assert archetype == "no_signal"


# -- edge -------------------------------------------------------------------


def test_fair_value_leans_away_from_the_crowd():
    config = SignalConfig()
    # Crowd more bullish than price -> fair value should sit *below* the price.
    assert fair_value(0.30, 0.65, 1.0, config) < 0.30
    # Crowd more bearish than price -> fair value above the price.
    assert fair_value(0.30, 0.05, 1.0, config) > 0.30


def test_fair_value_lean_is_clamped():
    config = SignalConfig(kappa=5.0, max_lean=0.10)
    assert abs(fair_value(0.50, 0.99, 1.0, config) - 0.50) <= 0.10 + 1e-9


def test_no_informed_evidence_means_no_lean():
    config = SignalConfig()
    assert fair_value(0.30, 0.90, 0.0, config) == 0.30


def test_edge_takes_the_no_side_against_a_bullish_crowd(book):
    market = make_market(price=0.30, best_bid=0.29, best_ask=0.31)
    edge = compute_edge(market, crowd_prob=0.70, informed_score=1.0, config=SignalConfig(), book=book)
    assert edge.side == "NO"
    assert edge.entry_price == 1 - 0.29
    assert edge.depth_shares is not None and edge.depth_shares > 0


def test_edge_pays_the_ask_on_the_yes_side(book):
    market = make_market(price=0.30, best_bid=0.29, best_ask=0.31)
    edge = compute_edge(market, crowd_prob=0.05, informed_score=1.0, config=SignalConfig(), book=book)
    assert edge.side == "YES"
    assert edge.entry_price == 0.31


def test_missing_quotes_are_flagged_and_estimated():
    market = make_market(best_bid=None, best_ask=None)
    edge = compute_edge(market, crowd_prob=0.70, informed_score=1.0, config=SignalConfig())
    assert any("no live quote" in w for w in edge.warnings)
    assert edge.entry_price > 0


def test_sizing_is_capped_by_bankroll_limit(book):
    config = SignalConfig(kelly_fraction=1.0, max_position_frac_of_bankroll=0.05)
    market = make_market(price=0.30, best_bid=0.29, best_ask=0.31)
    edge = compute_edge(market, crowd_prob=0.99, informed_score=1.0, config=config, book=book)
    assert edge.size_frac_of_bankroll <= 0.05


def test_fees_reduce_net_edge(book):
    market = make_market(price=0.30, best_bid=0.29, best_ask=0.31)
    free = compute_edge(market, 0.70, 1.0, SignalConfig(fee_bps=0.0), book=book)
    charged = compute_edge(market, 0.70, 1.0, SignalConfig(fee_bps=200.0), book=book)
    assert charged.net_edge < free.net_edge


# -- scoring ----------------------------------------------------------------


def test_timing_factor_peaks_in_the_middle_and_decays():
    assert timing_factor(21) > timing_factor(3)
    assert timing_factor(21) > timing_factor(200)
    assert timing_factor(0) == 0.0
    assert timing_factor(float("inf")) == 0.0


def test_composite_score_is_zero_for_a_dead_archetype():
    assert composite_score(
        net_edge=0.10,
        divergence=0.4,
        informed_score=1.0,
        confidence=1.0,
        liquidity_usd=100_000,
        days_to_resolution=21,
        archetype_multiplier=0.0,
    ) == 0.0


def test_composite_score_rises_with_edge_and_confidence():
    kwargs = dict(
        divergence=0.3,
        informed_score=0.8,
        liquidity_usd=100_000,
        days_to_resolution=21,
        archetype_multiplier=1.0,
    )
    weak = composite_score(net_edge=0.01, confidence=0.2, **kwargs)
    strong = composite_score(net_edge=0.09, confidence=0.9, **kwargs)
    assert 0.0 <= weak < strong <= 1.0
