"""Composite scoring: turn the pieces into one ranked number."""

from __future__ import annotations

import math

from ..config import ScoringConfig, SignalConfig
from ..models import Candidate, CrowdRead, InformedFlow, Market, SocialStats
from ..polymarket.clob import OrderBook
from .classify import ARCHETYPE_MULTIPLIER, classify_archetype
from .edge import compute_edge

SCORE_WEIGHTS = {
    "edge": 0.30,
    "divergence": 0.20,
    "informed": 0.25,
    "corpus_confidence": 0.15,
    "liquidity": 0.10,
}

FULL_EDGE = 0.10          # net edge that scores 1.0
FULL_DIVERGENCE = 0.35    # |crowd - price| that scores 1.0
FULL_LIQUIDITY = 50_000.0
IDEAL_DAYS = 21.0         # convergence needs time; capital lockup costs time


def timing_factor(days: float) -> float:
    """Bell over days-to-resolution, peaked around three weeks.

    Too soon and the crowd never gets the chance to be proven wrong; too far
    out and the position is dead money while being marked against you.
    """
    if not math.isfinite(days) or days <= 0:
        return 0.0
    return math.exp(-((math.log(days / IDEAL_DAYS)) ** 2) / 1.6)


def corpus_confidence(crowd: CrowdRead, social: SocialStats, min_docs: int) -> float:
    """How much the sentiment read deserves to be believed."""
    if crowd.doc_count <= 0:
        return 0.0
    sufficiency = min(1.0, crowd.doc_count / max(1, min_docs * 2))
    return crowd.relevance * crowd.conviction * sufficiency


def composite_score(
    *,
    net_edge: float,
    divergence: float,
    informed_score: float,
    confidence: float,
    liquidity_usd: float,
    days_to_resolution: float,
    archetype_multiplier: float,
) -> float:
    components = {
        "edge": max(0.0, min(1.0, net_edge / FULL_EDGE)),
        "divergence": min(1.0, abs(divergence) / FULL_DIVERGENCE),
        "informed": max(0.0, min(1.0, informed_score)),
        "corpus_confidence": max(0.0, min(1.0, confidence)),
        "liquidity": min(1.0, liquidity_usd / FULL_LIQUIDITY),
    }
    base = sum(SCORE_WEIGHTS[name] * value for name, value in components.items())
    return round(base * timing_factor(days_to_resolution) * archetype_multiplier, 4)


def build_candidate(
    market: Market,
    crowd: CrowdRead,
    social: SocialStats,
    informed: InformedFlow,
    *,
    signal_config: SignalConfig,
    scoring_config: ScoringConfig,
    min_docs: int,
    book: OrderBook | None = None,
) -> Candidate:
    """Assemble a scored candidate. Filtering happens in the pipeline."""
    divergence = crowd.crowd_prob - market.price
    archetype, reasons = classify_archetype(
        market, crowd, social, informed, min_divergence=signal_config.min_divergence
    )

    edge = compute_edge(market, crowd.crowd_prob, informed.score, signal_config, book=book)
    confidence = corpus_confidence(crowd, social, min_docs)

    warnings = list(edge.warnings)
    if crowd.scorer == "lexicon":
        warnings.append("lexicon fallback scorer - not tradeable, plumbing check only")
    if crowd.relevance < scoring_config.min_relevance:
        warnings.append(f"corpus relevance {crowd.relevance:.2f} is low; the read may be off-topic")
    if crowd.doc_count < min_docs:
        warnings.append(f"only {crowd.doc_count} documents scored (want >= {min_docs})")
    if informed.notes:
        reasons.extend(informed.notes)

    score = composite_score(
        net_edge=edge.net_edge,
        divergence=divergence,
        informed_score=informed.score,
        confidence=confidence,
        liquidity_usd=market.liquidity_usd,
        days_to_resolution=market.days_to_resolution(),
        archetype_multiplier=ARCHETYPE_MULTIPLIER.get(archetype, 0.0),
    )

    return Candidate(
        market=market,
        crowd=crowd,
        social=social,
        informed=informed,
        archetype=archetype,
        side=edge.side,
        divergence=round(divergence, 4),
        fair_value=edge.fair_value,
        entry_price=edge.entry_price,
        gross_edge=edge.gross_edge,
        net_edge=edge.net_edge,
        kelly_fraction=edge.kelly_fraction,
        size_frac_of_bankroll=edge.size_frac_of_bankroll,
        depth_limited_shares=edge.depth_shares,
        score=score,
        reasons=reasons,
        warnings=warnings,
    )
