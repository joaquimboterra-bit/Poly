from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from poly.config import Settings
from poly.models import CrowdRead, Doc, Market
from poly.polymarket.clob import OrderBook, PricePoint

# Fixtures are built relative to the real clock so that code paths which call
# utcnow() internally (the universe filter, corpus windows) see consistent data.
NOW = datetime.now(timezone.utc).replace(microsecond=0)


def make_market(**overrides) -> Market:
    defaults = dict(
        id="1",
        question="Will Acme Corp announce a merger with Zenith Labs?",
        slug="acme-zenith-merger",
        condition_id="0xcond",
        yes_token_id="tok-yes",
        no_token_id="tok-no",
        price=0.30,
        best_bid=0.29,
        best_ask=0.31,
        liquidity_usd=40_000.0,
        volume_usd=250_000.0,
        volume_24h_usd=20_000.0,
        end_date=NOW + timedelta(days=21),
        description="Resolves YES if a merger is publicly announced.",
        event_title="Acme M&A",
        tags=["business"],
    )
    defaults.update(overrides)
    return Market(**defaults)


def make_docs(n: int = 12, *, base: datetime = NOW, spread_hours: float = 6.0) -> list[Doc]:
    return [
        Doc(
            source="reddit/r/stocks",
            text=f"post {i} about the acme merger",
            url=f"https://example.com/{i}",
            created_at=base - timedelta(hours=i * spread_hours),
            engagement=float(10 + i),
        )
        for i in range(n)
    ]


def make_crowd(**overrides) -> CrowdRead:
    defaults = dict(
        crowd_prob=0.65,
        conviction=0.7,
        relevance=0.8,
        has_public_catalyst=False,
        stance_yes=8,
        stance_no=2,
        stance_unclear=2,
        rationale="the corpus mostly expects the merger",
        scorer="llm",
        doc_count=12,
    )
    defaults.update(overrides)
    return CrowdRead(**defaults)


def make_history(prices: list[float], *, end: datetime = NOW, step_hours: float = 1.0) -> list[PricePoint]:
    n = len(prices)
    return [
        PricePoint(ts=end - timedelta(hours=step_hours * (n - 1 - i)), price=p)
        for i, p in enumerate(prices)
    ]


class FakeGamma:
    def __init__(self, markets: list[Market]):
        self.markets = markets

    def iter_markets(self, **kwargs):
        limit = kwargs.get("limit", len(self.markets))
        yield from self.markets[:limit]

    def get_market_by_slug(self, slug: str):
        return next((m for m in self.markets if m.slug == slug), None)


class FakeClob:
    def __init__(self, history=None, book=None):
        self._history = history or []
        self._book = book

    def get_price_history(self, token_id, **kwargs):
        return self._history

    def get_book(self, token_id):
        return self._book


class FakeProvider:
    name = "fake"

    def __init__(self, docs: list[Doc]):
        self.docs = docs
        self.calls: list[str] = []

    def available(self):
        return True, "fake"

    def search(self, query, *, since, limit):
        self.calls.append(query)
        return [d for d in self.docs if d.created_at >= since][:limit]

    safe_search = search


class FakeScorer:
    def __init__(self, read: CrowdRead):
        self.read = read
        self.calls = 0

    def read_crowd(self, *, question, resolution_text, docs):
        self.calls += 1
        return self.read


@pytest.fixture
def settings() -> Settings:
    s = Settings.load()
    s.runtime.cache_dir = None  # type: ignore[assignment]
    s.runtime.max_workers = 1
    s.sentiment.min_docs_required = 4
    return s


@pytest.fixture
def book() -> OrderBook:
    return OrderBook(
        token_id="tok-yes",
        bids=[(0.29, 500.0), (0.28, 800.0), (0.27, 1200.0)],
        asks=[(0.31, 400.0), (0.32, 900.0), (0.33, 1500.0)],
    )
