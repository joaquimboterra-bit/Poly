"""Core data types shared across the pipeline."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class Market:
    """A single binary Polymarket market, normalized from the Gamma API.

    Prices are YES probabilities in [0, 1]. `no_token_id` is kept because the
    NO leg is a separate CLOB book with its own depth.
    """

    id: str
    question: str
    slug: str
    condition_id: str
    yes_token_id: str | None
    no_token_id: str | None
    price: float
    best_bid: float | None
    best_ask: float | None
    liquidity_usd: float
    volume_usd: float
    volume_24h_usd: float
    end_date: datetime | None
    description: str = ""
    event_title: str = ""
    tags: list[str] = field(default_factory=list)
    price_change_1h: float | None = None
    price_change_24h: float | None = None
    price_change_7d: float | None = None
    closed: bool = False

    @property
    def url(self) -> str:
        return f"https://polymarket.com/market/{self.slug}"

    @property
    def spread(self) -> float:
        if self.best_bid is None or self.best_ask is None:
            return 0.0
        return max(0.0, self.best_ask - self.best_bid)

    def days_to_resolution(self, now: datetime | None = None) -> float:
        if self.end_date is None:
            return math.inf
        delta = self.end_date - (now or utcnow())
        return delta.total_seconds() / 86_400.0

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["end_date"] = self.end_date.isoformat() if self.end_date else None
        data["url"] = self.url
        return data


@dataclass
class Doc:
    """One piece of public commentary."""

    source: str
    text: str
    url: str
    created_at: datetime
    engagement: float = 0.0
    author: str | None = None
    query: str | None = None

    def weight(self, exponent: float, cap: float) -> float:
        """Engagement weight, sublinear so one viral post cannot own the read."""
        return min(cap, (1.0 + max(0.0, self.engagement)) ** exponent)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["created_at"] = self.created_at.isoformat()
        return data


@dataclass
class SocialStats:
    """Volume-of-chatter statistics, used to detect whether the crowd noticed."""

    docs_recent: int = 0
    docs_baseline_per_day: float = 0.0
    engagement_recent: float = 0.0
    # z-like ratio of last-24h chatter against the baseline daily rate.
    volume_z: float = 0.0
    sources: dict[str, int] = field(default_factory=dict)


@dataclass
class CrowdRead:
    """What the public appears to believe, as read off the corpus."""

    crowd_prob: float
    conviction: float
    relevance: float
    has_public_catalyst: bool
    catalyst_summary: str = ""
    stance_yes: int = 0
    stance_no: int = 0
    stance_unclear: int = 0
    notable_claims: list[str] = field(default_factory=list)
    rationale: str = ""
    scorer: str = "llm"
    doc_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


Archetype = Literal[
    "crowd_noise",       # crowd is loud, price hasn't moved -> fade the crowd
    "silent_repricing",  # price moved away from the crowd with no public catalyst
    "priced_in",         # crowd and price moved together -> no edge
    "no_signal",
]


@dataclass
class InformedFlow:
    """Evidence that the price is being set by someone who knows more."""

    score: float
    price_move_24h: float
    price_move_7d: float
    volume_surge: float
    social_volume_z: float
    book_imbalance: float
    move_opposes_crowd: bool
    components: dict[str, float] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Candidate:
    """A ranked trade idea."""

    market: Market
    crowd: CrowdRead
    social: SocialStats
    informed: InformedFlow
    archetype: Archetype
    side: Literal["YES", "NO"]
    divergence: float          # crowd_prob - market_prob
    fair_value: float          # our YES probability estimate
    entry_price: float         # cost per share of `side`
    gross_edge: float          # fair value advantage on `side`, in probability
    net_edge: float            # after half-spread and fees
    kelly_fraction: float
    size_frac_of_bankroll: float
    depth_limited_shares: float | None
    score: float
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    scanned_at: datetime = field(default_factory=utcnow)

    def to_dict(self) -> dict[str, Any]:
        return {
            "scanned_at": self.scanned_at.isoformat(),
            "market": self.market.to_dict(),
            "crowd": self.crowd.to_dict(),
            "social": asdict(self.social),
            "informed": self.informed.to_dict(),
            "archetype": self.archetype,
            "side": self.side,
            "divergence": self.divergence,
            "fair_value": self.fair_value,
            "entry_price": self.entry_price,
            "gross_edge": self.gross_edge,
            "net_edge": self.net_edge,
            "kelly_fraction": self.kelly_fraction,
            "size_frac_of_bankroll": self.size_frac_of_bankroll,
            "depth_limited_shares": self.depth_limited_shares,
            "score": self.score,
            "reasons": self.reasons,
            "warnings": self.warnings,
        }
