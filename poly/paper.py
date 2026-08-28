"""Paper log: record signals, then grade them.

This is the part that decides whether the premise is true. "The price is right
because insiders trade it" is a hypothesis, and a scanner that only ever emits
ideas cannot tell you whether it holds. Every emitted candidate is written here
with the price it was seen at; `evaluate` later re-prices it and reports the
hit rate and mean move per archetype.

Read the archetype breakdown before you size anything up. If `crowd_noise`
grades out at a coin flip and `silent_repricing` does not, that is the tool
telling you which half of the thesis survives contact with data.
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from .models import Candidate, utcnow

log = logging.getLogger(__name__)


@dataclass
class PaperEntry:
    logged_at: datetime
    slug: str
    question: str
    side: str
    archetype: str
    entry_price: float
    market_price: float
    crowd_prob: float
    fair_value: float
    divergence: float
    net_edge: float
    score: float
    size_frac: float

    @classmethod
    def from_candidate(cls, candidate: Candidate) -> "PaperEntry":
        return cls(
            logged_at=candidate.scanned_at,
            slug=candidate.market.slug,
            question=candidate.market.question,
            side=candidate.side,
            archetype=candidate.archetype,
            entry_price=candidate.entry_price,
            market_price=candidate.market.price,
            crowd_prob=candidate.crowd.crowd_prob,
            fair_value=candidate.fair_value,
            divergence=candidate.divergence,
            net_edge=candidate.net_edge,
            score=candidate.score,
            size_frac=candidate.size_frac_of_bankroll,
        )

    def to_dict(self) -> dict[str, Any]:
        data = self.__dict__.copy()
        data["logged_at"] = self.logged_at.isoformat()
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PaperEntry":
        data = dict(data)
        data["logged_at"] = datetime.fromisoformat(data["logged_at"])
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


@dataclass
class GradedEntry:
    entry: PaperEntry
    current_price: float | None      # current YES price
    current_side_price: float | None  # current price of the side we took
    pnl_per_share: float | None
    resolved: bool
    note: str = ""


@dataclass
class Grade:
    graded: list[GradedEntry] = field(default_factory=list)
    by_archetype: dict[str, dict[str, float]] = field(default_factory=dict)
    n_priced: int = 0
    n_winners: int = 0
    mean_pnl: float = 0.0

    @property
    def hit_rate(self) -> float | None:
        return self.n_winners / self.n_priced if self.n_priced else None


class PaperLog:
    """Append-only JSONL of emitted signals."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def append(self, candidates: Iterable[Candidate]) -> int:
        rows = [PaperEntry.from_candidate(c).to_dict() for c in candidates]
        if not rows:
            return 0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(row) + "\n")
        return len(rows)

    def entries(self) -> list[PaperEntry]:
        if not self.path.exists():
            return []
        out: list[PaperEntry] = []
        for line_no, line in enumerate(self.path.read_text(encoding="utf-8").splitlines(), 1):
            line = line.strip()
            if not line:
                continue
            try:
                out.append(PaperEntry.from_dict(json.loads(line)))
            except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
                log.warning("skipping malformed paper log line %d: %s", line_no, exc)
        return out

    def evaluate(self, gamma, *, now: datetime | None = None) -> Grade:
        """Re-price every logged signal and grade it.

        PnL is measured per share against the price we recorded paying. For an
        open market that is a mark, not a realization; for a closed one the
        price has collapsed to 0 or 1 and it is the final answer.
        """
        now = now or utcnow()
        grade = Grade()
        buckets: dict[str, list[float]] = defaultdict(list)

        for entry in self.entries():
            market = None
            try:
                market = gamma.get_market_by_slug(entry.slug)
            except Exception as exc:
                log.debug("could not re-price %s: %s", entry.slug, exc)

            if market is None:
                grade.graded.append(
                    GradedEntry(entry, None, None, None, False, note="market not found")
                )
                continue

            side_price = market.price if entry.side == "YES" else 1.0 - market.price
            pnl = side_price - entry.entry_price
            grade.graded.append(
                GradedEntry(
                    entry=entry,
                    current_price=round(market.price, 4),
                    current_side_price=round(side_price, 4),
                    pnl_per_share=round(pnl, 4),
                    resolved=market.closed,
                )
            )
            grade.n_priced += 1
            if pnl > 0:
                grade.n_winners += 1
            buckets[entry.archetype].append(pnl)

        all_pnl = [g.pnl_per_share for g in grade.graded if g.pnl_per_share is not None]
        grade.mean_pnl = round(sum(all_pnl) / len(all_pnl), 4) if all_pnl else 0.0
        grade.by_archetype = {
            archetype: {
                "n": len(values),
                "mean_pnl": round(sum(values) / len(values), 4),
                "hit_rate": round(sum(1 for v in values if v > 0) / len(values), 4),
            }
            for archetype, values in sorted(buckets.items())
        }
        return grade
