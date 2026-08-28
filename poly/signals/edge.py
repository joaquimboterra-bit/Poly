"""Fair value, executable edge, and position sizing.

The fair value model is one line, and it is the whole thesis:

    fair = price + kappa * (price - crowd_prob) * informed_score

We do not move toward the crowd. We lean a little *past* the market, away from
the crowd, in proportion to how much the price looks like it is being set by
someone informed. `kappa` is small (0.25 by default) and the lean is clamped:
if the model ever wants to move fair value 30 points off the market, the model
is wrong, not the market.

Everything after that is arithmetic - but it is the arithmetic that kills most
apparent edges, because you pay the ask, not the mid.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from ..config import SignalConfig
from ..models import Market
from ..polymarket.clob import OrderBook

# Never claim fair value outside this band; tail probabilities are not knowable
# from a hundred Reddit posts.
FAIR_FLOOR = 0.02
FAIR_CEILING = 0.98


@dataclass
class EdgeResult:
    side: Literal["YES", "NO"]
    fair_value: float          # always the YES probability
    entry_price: float         # cost per share of `side`
    gross_edge: float
    net_edge: float
    kelly_fraction: float
    size_frac_of_bankroll: float
    depth_shares: float | None
    warnings: list[str]


def fair_value(price: float, crowd_prob: float, informed_score: float, config: SignalConfig) -> float:
    lean = config.kappa * (price - crowd_prob) * informed_score
    lean = max(-config.max_lean, min(config.max_lean, lean))
    return max(FAIR_FLOOR, min(FAIR_CEILING, price + lean))


def _yes_entry(market: Market) -> float:
    """What you actually pay for a YES share."""
    if market.best_ask is not None and 0 < market.best_ask <= 1:
        return market.best_ask
    return min(1.0, market.price + market.spread / 2.0)


def _no_entry(market: Market) -> float:
    """What you pay for a NO share: 1 - (the bid you would sell YES into)."""
    if market.best_bid is not None and 0 <= market.best_bid < 1:
        return 1.0 - market.best_bid
    return min(1.0, (1.0 - market.price) + market.spread / 2.0)


def compute_edge(
    market: Market,
    crowd_prob: float,
    informed_score: float,
    config: SignalConfig,
    *,
    book: OrderBook | None = None,
) -> EdgeResult:
    warnings: list[str] = []
    fair = fair_value(market.price, crowd_prob, informed_score, config)

    side: Literal["YES", "NO"] = "YES" if fair > market.price else "NO"
    if side == "YES":
        entry = _yes_entry(market)
        gross = fair - entry
    else:
        entry = _no_entry(market)
        gross = (1.0 - fair) - entry

    fee = config.fee_bps / 10_000.0
    net = gross - fee

    if market.best_bid is None or market.best_ask is None:
        warnings.append("no live quote; entry price estimated from mid and spread")

    # Kelly for a binary claim bought at `entry` paying 1: f* = (p - c) / (1 - c),
    # where p is our probability that this side wins.
    p_win = fair if side == "YES" else 1.0 - fair
    kelly = 0.0 if entry >= 1.0 else max(0.0, (p_win - entry) / (1.0 - entry))
    size = min(config.kelly_fraction * kelly, config.max_position_frac_of_bankroll)

    depth_shares = None
    if book is not None:
        # The NO leg trades on its own book; approximating it with the YES bid
        # side is right on price and only approximate on size.
        if side == "YES":
            depth_shares = book.depth_within(entry, "ask")
        else:
            depth_shares = book.depth_within(1.0 - entry, "bid")
        depth_shares *= config.max_frac_of_depth
        if depth_shares <= 0:
            warnings.append("no resting depth inside the entry price")

    if net < config.min_net_edge:
        warnings.append(f"net edge {net:+.3f} below minimum {config.min_net_edge:.3f}")

    return EdgeResult(
        side=side,
        fair_value=round(fair, 4),
        entry_price=round(entry, 4),
        gross_edge=round(gross, 4),
        net_edge=round(net, 4),
        kelly_fraction=round(kelly, 4),
        size_frac_of_bankroll=round(size, 4),
        depth_shares=round(depth_shares, 2) if depth_shares is not None else None,
        warnings=warnings,
    )
