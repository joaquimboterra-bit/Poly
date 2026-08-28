from __future__ import annotations

from datetime import datetime, timezone

from poly.polymarket.gamma import GammaClient, parse_market

RAW_STRING_FIELDS = {
    "id": "512",
    "question": "Will Acme announce a merger?",
    "slug": "acme-merger",
    "conditionId": "0xabc",
    "outcomes": '["Yes", "No"]',
    "outcomePrices": '["0.42", "0.58"]',
    "clobTokenIds": '["111", "222"]',
    "liquidityNum": 12345.6,
    "volumeNum": 98765.4,
    "volume24hr": 4321.0,
    "bestBid": 0.41,
    "bestAsk": 0.43,
    "endDate": "2026-09-30T12:00:00Z",
    "oneDayPriceChange": 0.05,
    "events": [{"title": "Acme M&A", "tags": [{"slug": "business"}]}],
}


def test_parses_json_encoded_string_fields():
    market = parse_market(RAW_STRING_FIELDS)
    assert market is not None
    assert market.price == 0.42
    assert market.yes_token_id == "111"
    assert market.no_token_id == "222"
    assert market.liquidity_usd == 12345.6
    assert market.tags == ["business"]
    assert market.event_title == "Acme M&A"
    assert market.end_date == datetime(2026, 9, 30, 12, 0, tzinfo=timezone.utc)


def test_parses_already_decoded_list_fields():
    raw = dict(RAW_STRING_FIELDS)
    raw["outcomes"] = ["Yes", "No"]
    raw["outcomePrices"] = [0.42, 0.58]
    raw["clobTokenIds"] = ["111", "222"]
    market = parse_market(raw)
    assert market is not None
    assert market.price == 0.42
    assert market.yes_token_id == "111"


def test_mirrors_quotes_when_yes_is_the_second_outcome():
    raw = dict(RAW_STRING_FIELDS)
    raw["outcomes"] = '["No", "Yes"]'
    raw["outcomePrices"] = '["0.58", "0.42"]'
    market = parse_market(raw)
    assert market is not None
    assert market.price == 0.42
    assert market.yes_token_id == "222"
    # bestBid/bestAsk were quoted on the NO leg and must be flipped.
    assert market.best_bid == 1 - 0.43
    assert market.best_ask == 1 - 0.41


def test_rejects_non_binary_markets():
    raw = dict(RAW_STRING_FIELDS)
    raw["outcomes"] = '["Alice", "Bob", "Carol"]'
    assert parse_market(raw) is None


def test_rejects_market_without_a_price():
    raw = dict(RAW_STRING_FIELDS)
    raw["outcomePrices"] = "[]"
    raw.pop("lastTradePrice", None)
    assert parse_market(raw) is None


def test_appends_group_item_title_to_the_question():
    raw = dict(RAW_STRING_FIELDS)
    raw["question"] = "Who will win?"
    raw["groupItemTitle"] = "Acme"
    market = parse_market(raw)
    assert market is not None
    assert market.question == "Who will win? (Acme)"


def test_spread_and_days_to_resolution():
    market = parse_market(RAW_STRING_FIELDS)
    assert market is not None
    assert abs(market.spread - 0.02) < 1e-9
    now = datetime(2026, 9, 20, 12, 0, tzinfo=timezone.utc)
    assert abs(market.days_to_resolution(now) - 10.0) < 1e-6


class _RecordingHttp:
    def __init__(self, pages):
        self.pages = pages
        self.requests = []

    def get_json(self, url, *, params=None, headers=None, use_cache=True):
        self.requests.append((url, dict(params or {})))
        return self.pages.pop(0) if self.pages else []


def test_iter_markets_paginates_and_stops_at_limit():
    page = [dict(RAW_STRING_FIELDS, id=str(i), slug=f"m{i}") for i in range(5)]
    http = _RecordingHttp([page, page])
    client = GammaClient(http)

    markets = list(client.iter_markets(limit=7, page_size=5))

    assert len(markets) == 7
    assert len(http.requests) == 2
    assert http.requests[1][1]["offset"] == 5


def test_iter_markets_stops_on_a_short_page():
    http = _RecordingHttp([[dict(RAW_STRING_FIELDS)]])
    markets = list(GammaClient(http).iter_markets(limit=50, page_size=10))
    assert len(markets) == 1
    assert len(http.requests) == 1


def test_iter_markets_unwraps_a_data_envelope():
    http = _RecordingHttp([{"data": [dict(RAW_STRING_FIELDS)]}])
    assert len(list(GammaClient(http).iter_markets(limit=5, page_size=5))) == 1
