"""Informed-flow detection.

The premise of this tool is that when price and public opinion disagree, the
price is more likely to be right - because it is set by people with money at
risk, some of whom know more than the public does.

That premise is not free. A price can also disagree with the crowd because the
market is thin, because a whale is wrong, or because the crowd you sampled is
not the crowd that trades. So the divergence alone is not the signal. What this
module scores is the *footprint* informed money tends to leave:

  * the price moved, and moved in one or a few steps rather than drifting;
  * turnover picked up while it moved;
  * public chatter did **not** pick up, and there is no public catalyst;
  * the move went *against* what the public thinks;
  * resting depth leans the same way the price moved.

None of these is proof. Together they separate "someone repriced this quietly"
from "this market is just thin and noisy".
"""

from __future__ import annotations

from ..models import CrowdRead, InformedFlow, Market, SocialStats
from ..polymarket.clob import OrderBook, PricePoint, max_step, price_move

# Weights sum to 1.0. Tune these against the paper log, not against intuition.
WEIGHTS = {
    "move_magnitude": 0.22,
    "move_concentration": 0.16,
    "turnover": 0.16,
    "crowd_quiet": 0.20,
    "no_catalyst": 0.14,
    "book_alignment": 0.12,
}

# A 24h move of this size counts as a full-strength move.
FULL_MOVE = 0.08
# Chatter this many sigma above baseline counts as the crowd fully noticing.
LOUD_Z = 3.0
# 24h turnover of this fraction of resting liquidity counts as a full surge.
FULL_TURNOVER = 0.50


def _saturate(value: float, full: float) -> float:
    if full <= 0:
        return 0.0
    return max(0.0, min(1.0, abs(value) / full))


def informed_flow(
    market: Market,
    *,
    history: list[PricePoint],
    book: OrderBook | None,
    social: SocialStats,
    crowd: CrowdRead,
) -> InformedFlow:
    move_24h = price_move(history, 24.0)
    if move_24h is None:
        move_24h = market.price_change_24h or 0.0
    move_7d = price_move(history, 24.0 * 7)
    if move_7d is None:
        move_7d = market.price_change_7d or 0.0

    notes: list[str] = []

    # 1. Did the price move at all?
    move_magnitude = _saturate(move_24h, FULL_MOVE)

    # 2. Was it a step or a drift? A step is the shape size leaves behind.
    step = max_step(history, 24.0)
    if abs(move_24h) > 1e-6 and step > 0:
        move_concentration = max(0.0, min(1.0, step / abs(move_24h)))
    else:
        move_concentration = 0.0
    if move_concentration > 0.8 and move_magnitude > 0.3:
        notes.append(f"move was concentrated in one interval ({step:+.3f})")

    # 3. Turnover relative to resting liquidity.
    turnover = market.volume_24h_usd / max(market.liquidity_usd, 1.0)
    turnover_score = _saturate(turnover, FULL_TURNOVER)

    # 4. Is the crowd quiet? A quiet crowd next to a moving price is the point.
    crowd_quiet = max(0.0, min(1.0, 1.0 - (social.volume_z / LOUD_Z)))
    if social.volume_z > LOUD_Z:
        notes.append(f"chatter is elevated (z={social.volume_z:.1f})")

    # 5. Is there a public catalyst that explains the move? If so, it is news,
    #    not information - everyone has it and it is already in the price.
    no_catalyst = 0.0 if crowd.has_public_catalyst else 1.0
    if crowd.has_public_catalyst and crowd.catalyst_summary:
        notes.append(f"public catalyst: {crowd.catalyst_summary}")

    # 6. Does resting depth lean the same way the price moved?
    imbalance = book.imbalance() if book else 0.0
    if abs(move_24h) < 1e-6:
        book_alignment = 0.5 * (abs(imbalance))
    else:
        aligned = (imbalance > 0) == (move_24h > 0)
        book_alignment = abs(imbalance) if aligned else 0.0

    components = {
        "move_magnitude": move_magnitude,
        "move_concentration": move_concentration,
        "turnover": turnover_score,
        "crowd_quiet": crowd_quiet,
        "no_catalyst": no_catalyst,
        "book_alignment": book_alignment,
    }
    score = sum(WEIGHTS[name] * value for name, value in components.items())

    # The single most informative bit: the price walked away from the crowd.
    divergence = crowd.crowd_prob - market.price
    move_opposes_crowd = abs(move_24h) > 0.01 and (move_24h > 0) != (divergence > 0)
    # But only when nothing public explains the move. A price falling away from
    # a bullish crowd on a published story is the crowd being slow, not anyone
    # being informed, and it should not be rewarded twice.
    if move_opposes_crowd and not crowd.has_public_catalyst:
        # Multiplicative, not additive: it should amplify a real footprint, not
        # manufacture one out of a market with no other evidence behind it.
        score = min(1.0, score * 1.25)
        notes.append("price moved away from the crowd's view")

    return InformedFlow(
        score=round(score, 4),
        price_move_24h=round(move_24h, 4),
        price_move_7d=round(move_7d, 4),
        volume_surge=round(turnover, 4),
        social_volume_z=social.volume_z,
        book_imbalance=round(imbalance, 4),
        move_opposes_crowd=move_opposes_crowd,
        components={k: round(v, 4) for k, v in components.items()},
        notes=notes,
    )
