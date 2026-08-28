"""Polymarket CLOB API: order books and price history.

Read-only endpoints need no credentials. Two things the Gamma snapshot cannot
tell you live here:

  * **depth** - how many shares you can actually buy inside your price limit,
    which decides whether an "edge" survives contact with the book;
  * **price history** - the shape of the move, which is what separates a slow
    drift from a step change that somebody put on in one go.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

log = logging.getLogger(__name__)

CLOB_BASE = "https://clob.polymarket.com"


@dataclass
class PricePoint:
    ts: datetime
    price: float


@dataclass
class OrderBook:
    token_id: str
    bids: list[tuple[float, float]]  # (price, size), best (highest) first
    asks: list[tuple[float, float]]  # (price, size), best (lowest) first

    @property
    def best_bid(self) -> float | None:
        return self.bids[0][0] if self.bids else None

    @property
    def best_ask(self) -> float | None:
        return self.asks[0][0] if self.asks else None

    @property
    def mid(self) -> float | None:
        if self.best_bid is None or self.best_ask is None:
            return None
        return (self.best_bid + self.best_ask) / 2.0

    def depth_within(self, limit_price: float, side: str = "ask", *, tolerance: float = 1e-9) -> float:
        """Shares available at or better than `limit_price`.

        The tolerance is not cosmetic: limit prices are routinely derived as
        `1 - (1 - bid)`, which lands a few ULPs above the bid and would
        otherwise exclude the very level the price came from.
        """
        levels = self.asks if side == "ask" else self.bids
        total = 0.0
        for price, size in levels:
            if side == "ask" and price > limit_price + tolerance:
                break
            if side == "bid" and price < limit_price - tolerance:
                break
            total += size
        return total

    def notional(self, side: str = "ask", levels: int = 5) -> float:
        rows = (self.asks if side == "ask" else self.bids)[:levels]
        return sum(price * size for price, size in rows)

    def imbalance(self, levels: int = 5) -> float:
        """(bid notional - ask notional) / total, in [-1, 1].

        Persistently positive means resting buyers outweigh sellers near the
        touch - one of several weak hints that someone is accumulating.
        """
        bid = self.notional("bid", levels)
        ask = self.notional("ask", levels)
        total = bid + ask
        return 0.0 if total <= 0 else (bid - ask) / total


class ClobClient:
    def __init__(self, http, base_url: str = CLOB_BASE):
        self.http = http
        self.base_url = base_url.rstrip("/")

    def get_book(self, token_id: str) -> OrderBook | None:
        try:
            payload = self.http.get_json(
                f"{self.base_url}/book", params={"token_id": token_id}, use_cache=False
            )
        except Exception as exc:  # a missing book must not kill the scan
            log.debug("book fetch failed for %s: %s", token_id, exc)
            return None

        def levels(key: str, reverse: bool) -> list[tuple[float, float]]:
            rows = []
            for entry in payload.get(key) or []:
                try:
                    rows.append((float(entry["price"]), float(entry["size"])))
                except (KeyError, TypeError, ValueError):
                    continue
            return sorted(rows, key=lambda r: r[0], reverse=reverse)

        # The API does not guarantee ordering; sort so index 0 is always best.
        return OrderBook(token_id=token_id, bids=levels("bids", True), asks=levels("asks", False))

    def get_price_history(
        self,
        token_id: str,
        *,
        days: int = 14,
        fidelity_minutes: int = 60,
        now: datetime | None = None,
    ) -> list[PricePoint]:
        """Hourly price history for a token.

        Explicit `startTs`/`endTs` are used rather than the `interval` shorthand
        because the shorthand's units ("1m" is one month, not one minute) are an
        easy source of silent, wrong windows.
        """
        end = now or datetime.now(timezone.utc)
        start = end - timedelta(days=days)
        try:
            payload = self.http.get_json(
                f"{self.base_url}/prices-history",
                params={
                    "market": token_id,
                    "startTs": int(start.timestamp()),
                    "endTs": int(end.timestamp()),
                    "fidelity": fidelity_minutes,
                },
            )
        except Exception as exc:
            log.debug("price history failed for %s: %s", token_id, exc)
            return []

        points: list[PricePoint] = []
        for entry in (payload or {}).get("history") or []:
            try:
                points.append(
                    PricePoint(
                        ts=datetime.fromtimestamp(int(entry["t"]), tz=timezone.utc),
                        price=float(entry["p"]),
                    )
                )
            except (KeyError, TypeError, ValueError, OSError, OverflowError):
                continue
        points.sort(key=lambda p: p.ts)
        return points


def price_move(points: list[PricePoint], hours: float, now: datetime | None = None) -> float | None:
    """Signed price change over the trailing `hours`, or None if unknown."""
    if len(points) < 2:
        return None
    end = now or points[-1].ts
    cutoff = end - timedelta(hours=hours)
    prior = [p for p in points if p.ts <= cutoff]
    if not prior:
        # Window predates our history; the oldest point is the best anchor we
        # have, but only if it is meaningfully old.
        if (end - points[0].ts) < timedelta(hours=hours * 0.5):
            return None
        anchor = points[0]
    else:
        anchor = prior[-1]
    return points[-1].price - anchor.price


def max_step(points: list[PricePoint], window_hours: float = 24.0) -> float:
    """Largest single-interval jump in the trailing window.

    A gradual drift and a single 12-point step have the same 24h delta but very
    different stories; a step is the shape informed size tends to leave.
    """
    if len(points) < 2:
        return 0.0
    cutoff = points[-1].ts - timedelta(hours=window_hours)
    recent = [p for p in points if p.ts >= cutoff]
    if len(recent) < 2:
        return 0.0
    return max(abs(b.price - a.price) for a, b in zip(recent, recent[1:]))
