from __future__ import annotations

from datetime import timedelta

from poly.polymarket.clob import ClobClient, OrderBook, max_step, price_move

from .conftest import NOW, make_history


class _Http:
    def __init__(self, payload):
        self.payload = payload
        self.params = None

    def get_json(self, url, *, params=None, headers=None, use_cache=True):
        self.params = params
        return self.payload


def test_book_levels_are_sorted_best_first_regardless_of_api_order():
    http = _Http(
        {
            "bids": [{"price": "0.27", "size": "100"}, {"price": "0.29", "size": "50"}],
            "asks": [{"price": "0.33", "size": "70"}, {"price": "0.31", "size": "40"}],
        }
    )
    book = ClobClient(http).get_book("tok")
    assert book is not None
    assert book.best_bid == 0.29
    assert book.best_ask == 0.31
    assert book.mid == 0.30


def test_book_skips_malformed_levels():
    http = _Http({"bids": [{"price": "oops", "size": "1"}, {"price": "0.2", "size": "5"}], "asks": []})
    book = ClobClient(http).get_book("tok")
    assert book is not None
    assert book.bids == [(0.2, 5.0)]


def test_get_book_returns_none_on_failure():
    class Boom:
        def get_json(self, *a, **k):
            raise RuntimeError("down")

    assert ClobClient(Boom()).get_book("tok") is None


def test_depth_within_stops_at_the_limit_price(book: OrderBook):
    assert book.depth_within(0.31, "ask") == 400.0
    assert book.depth_within(0.32, "ask") == 1300.0
    assert book.depth_within(0.28, "bid") == 1300.0


def test_imbalance_is_signed_and_bounded(book: OrderBook):
    assert -1.0 <= book.imbalance() <= 1.0
    heavy_bid = OrderBook("t", bids=[(0.5, 1000.0)], asks=[(0.6, 1.0)])
    assert heavy_bid.imbalance() > 0.9
    empty = OrderBook("t", bids=[], asks=[])
    assert empty.imbalance() == 0.0


def test_price_history_uses_explicit_timestamps():
    http = _Http({"history": [{"t": 1_780_000_000, "p": "0.31"}, {"t": 1_780_003_600, "p": 0.35}]})
    points = ClobClient(http).get_price_history("tok", days=3, now=NOW)
    assert [p.price for p in points] == [0.31, 0.35]
    assert http.params["startTs"] == int((NOW - timedelta(days=3)).timestamp())
    assert http.params["endTs"] == int(NOW.timestamp())


def test_price_move_measures_against_the_window_anchor():
    history = make_history([0.20] * 24 + [0.32], step_hours=1.0)
    assert abs(price_move(history, 24.0) - 0.12) < 1e-9


def test_price_move_returns_none_when_history_is_too_short():
    assert price_move([], 24.0) is None
    assert price_move(make_history([0.2, 0.3], step_hours=1.0), 24.0) is None


def test_max_step_finds_a_single_jump():
    drift = make_history([0.20 + 0.005 * i for i in range(25)], step_hours=1.0)
    step = make_history([0.20] * 20 + [0.32] * 5, step_hours=1.0)
    assert max_step(drift, 24.0) < 0.01
    assert abs(max_step(step, 24.0) - 0.12) < 1e-9
