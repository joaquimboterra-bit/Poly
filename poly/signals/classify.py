"""Archetype classification.

A price/sentiment gap can arise four ways, and only two of them are tradeable:

  crowd_noise      The crowd is loud, the price has not moved. Opinion without
                   money behind it. Fade it.
  silent_repricing The price moved away from the crowd, quietly, with no public
                   catalyst. Someone repriced this. Follow the price, which
                   means fading the crowd - the same trade, better evidence.
  priced_in        Crowd and price moved together on public news. The gap you
                   measured is a lag in your corpus, not an edge. Skip.
  no_signal        Gap too small, or nothing to distinguish it. Skip.
"""

from __future__ import annotations

from ..models import Archetype, CrowdRead, InformedFlow, Market, SocialStats

# A 24h move above this is "the price moved".
MOVE_THRESHOLD = 0.04
# Chatter above this z is "the crowd noticed".
LOUD_Z = 1.5


def classify_archetype(
    market: Market,
    crowd: CrowdRead,
    social: SocialStats,
    informed: InformedFlow,
    *,
    min_divergence: float,
) -> tuple[Archetype, list[str]]:
    divergence = crowd.crowd_prob - market.price
    reasons: list[str] = []

    if abs(divergence) < min_divergence:
        return "no_signal", [f"divergence {divergence:+.2f} below threshold {min_divergence:.2f}"]

    price_moved = abs(informed.price_move_24h) >= MOVE_THRESHOLD
    crowd_loud = social.volume_z >= LOUD_Z

    if price_moved and informed.move_opposes_crowd and not crowd.has_public_catalyst:
        reasons.append(
            f"price moved {informed.price_move_24h:+.3f} in 24h against a crowd read of "
            f"{crowd.crowd_prob:.2f}, with no public catalyst"
        )
        if not crowd_loud:
            reasons.append(f"chatter stayed flat through the move (z={social.volume_z:.1f})")
        return "silent_repricing", reasons

    if price_moved and crowd_loud and not informed.move_opposes_crowd:
        reasons.append(
            f"price and chatter moved together (move {informed.price_move_24h:+.3f}, "
            f"z={social.volume_z:.1f}) - the news is already in the price"
        )
        return "priced_in", reasons

    if not price_moved and abs(divergence) >= min_divergence:
        reasons.append(
            f"crowd sits at {crowd.crowd_prob:.2f} against a price of {market.price:.2f} "
            f"while the price has barely moved ({informed.price_move_24h:+.3f} in 24h)"
        )
        if crowd_loud:
            reasons.append(f"chatter is elevated (z={social.volume_z:.1f}) but money has not followed")
        return "crowd_noise", reasons

    return "no_signal", ["gap present but no distinguishing price or chatter pattern"]


# How much each archetype is trusted, applied as a multiplier on the score.
ARCHETYPE_MULTIPLIER: dict[Archetype, float] = {
    "silent_repricing": 1.0,
    "crowd_noise": 0.8,
    "priced_in": 0.2,
    "no_signal": 0.0,
}
