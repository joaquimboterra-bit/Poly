from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest

from poly.cli import main
from poly.config import Settings
from poly.http import HttpClient, RateLimiter
from poly.sentiment.gdelt import GdeltProvider, _parse_gdelt_ts
from poly.sentiment.hackernews import HackerNewsProvider
from poly.sentiment.reddit import RedditProvider, _reddit_window
from poly.sentiment.xtwitter import XProvider

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
SINCE = NOW - timedelta(days=3)


class StubHttp:
    def __init__(self, payload=None, token_payload=None):
        self.payload = payload or {}
        self.token_payload = token_payload or {"access_token": "tok", "expires_in": 3600}
        self.get_calls = []
        self.post_calls = []

    def get_json(self, url, *, params=None, headers=None, use_cache=True):
        self.get_calls.append((url, dict(params or {}), dict(headers or {})))
        return self.payload

    def post_json(self, url, *, data=None, json_body=None, headers=None, auth=None):
        self.post_calls.append((url, data, auth))
        return self.token_payload


# -- reddit -----------------------------------------------------------------


def _reddit_payload(created: datetime):
    return {
        "data": {
            "children": [
                {
                    "data": {
                        "title": "Acme merger looks dead",
                        "selftext": "sources say it fell apart",
                        "created_utc": created.timestamp(),
                        "subreddit": "stocks",
                        "permalink": "/r/stocks/comments/abc/",
                        "score": 120,
                        "num_comments": 45,
                        "author": "someone",
                    }
                }
            ]
        }
    }


def test_reddit_uses_oauth_when_credentials_are_present():
    http = StubHttp(_reddit_payload(NOW - timedelta(hours=2)))
    provider = RedditProvider(http, "id", "secret")
    docs = provider.search("acme merger", since=SINCE, limit=10)

    assert http.post_calls and http.post_calls[0][2] == ("id", "secret")
    assert http.get_calls[0][0].startswith("https://oauth.reddit.com")
    assert http.get_calls[0][2]["Authorization"] == "Bearer tok"
    assert len(docs) == 1
    assert docs[0].engagement == 165.0
    assert docs[0].source == "reddit/r/stocks"


def test_reddit_falls_back_to_public_json_without_credentials():
    http = StubHttp(_reddit_payload(NOW - timedelta(hours=2)))
    RedditProvider(http, None, None).search("acme", since=SINCE, limit=10)
    assert not http.post_calls
    assert "www.reddit.com/search.json" in http.get_calls[0][0]


def test_reddit_drops_documents_older_than_the_cutoff():
    http = StubHttp(_reddit_payload(NOW - timedelta(days=30)))
    assert RedditProvider(http, "id", "s").search("acme", since=SINCE, limit=10) == []


@pytest.mark.parametrize(
    "days,expected", [(0.5, "day"), (3, "week"), (20, "month"), (200, "year"), (900, "all")]
)
def test_reddit_window_rounds_outward(days, expected):
    assert _reddit_window(datetime.now(timezone.utc) - timedelta(days=days)) == expected


# -- x ----------------------------------------------------------------------


def test_x_is_unavailable_without_a_token():
    usable, reason = XProvider(StubHttp(), None).available()
    assert not usable
    assert "X_BEARER_TOKEN" in reason
    assert XProvider(StubHttp(), None).search("q", since=SINCE, limit=10) == []


def test_x_excludes_retweets_and_clamps_the_lookback():
    http = StubHttp(
        {
            "data": [
                {
                    "id": "9",
                    "text": "acme merger is definitely happening",
                    "created_at": "2026-06-01T09:00:00Z",
                    "public_metrics": {"like_count": 10, "retweet_count": 5, "reply_count": 2, "quote_count": 1},
                }
            ]
        }
    )
    docs = XProvider(http, "bearer").search("acme", since=NOW - timedelta(days=60), limit=10)
    params = http.get_calls[0][1]

    assert "-is:retweet" in params["query"]
    # 60 days back is clamped to the API's 7-day recent-search window.
    start = datetime.strptime(params["start_time"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    assert (datetime.now(timezone.utc) - start) < timedelta(days=7)
    assert docs[0].engagement == 18.0


# -- gdelt / hn -------------------------------------------------------------


def test_gdelt_parses_articles():
    http = StubHttp(
        {
            "articles": [
                {
                    "title": "Acme merger talks collapse",
                    "url": "https://news.example/1",
                    "seendate": "20260601T090000Z",
                    "domain": "news.example",
                }
            ]
        }
    )
    docs = GdeltProvider(http).search("acme", since=SINCE, limit=5)
    assert len(docs) == 1
    assert docs[0].source == "news/news.example"
    assert docs[0].engagement == 0.0


def test_gdelt_timestamp_parsing_is_defensive():
    assert _parse_gdelt_ts("20260601T090000Z") is not None
    assert _parse_gdelt_ts("nonsense") is None
    assert _parse_gdelt_ts(None) is None


def test_hackernews_parses_stories_and_comments():
    http = StubHttp(
        {
            "hits": [
                {
                    "objectID": "42",
                    "title": "Acme merger analysis",
                    "created_at_i": int((NOW - timedelta(hours=1)).timestamp()),
                    "points": 30,
                    "num_comments": 12,
                    "author": "hn_user",
                }
            ]
        }
    )
    docs = HackerNewsProvider(http).search("acme", since=SINCE, limit=5)
    assert docs[0].url == "https://news.ycombinator.com/item?id=42"
    assert docs[0].engagement == 42.0


def test_safe_search_swallows_provider_failures():
    class Boom(GdeltProvider):
        def search(self, query, *, since, limit):
            raise RuntimeError("provider down")

    assert Boom(StubHttp()).safe_search("q", since=SINCE, limit=5) == []


# -- http client ------------------------------------------------------------


def test_rate_limiter_is_a_noop_for_unlisted_hosts():
    RateLimiter({"a.example": 5.0}).wait("b.example")  # returns immediately


def test_http_cache_round_trip(tmp_path):
    client = HttpClient(cache_dir=tmp_path, cache_ttl=60)
    client._cache_write("key", {"a": 1})
    assert client._cache_read("key") == {"a": 1}
    assert client._cache_read("other") is None


def test_http_cache_is_disabled_without_a_directory():
    client = HttpClient(cache_dir=None)
    client._cache_write("key", {"a": 1})
    assert client._cache_read("key") is None


# -- cli --------------------------------------------------------------------


def test_cli_config_command_redacts_secrets(monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret-value")
    assert main(["config"]) == 0
    output = capsys.readouterr().out
    assert "sk-ant-secret-value" not in output
    assert "anthropic_api_key" in output


def test_cli_rejects_an_unknown_config_key(tmp_path, capsys):
    path = tmp_path / "bad.yaml"
    path.write_text("signal:\n  nonsense: 1\n")
    assert main(["-c", str(path), "config"]) == 2
    assert "config error" in capsys.readouterr().out


def test_cli_grade_without_a_log(tmp_path, capsys):
    assert main(["grade", "--paper", str(tmp_path / "missing.jsonl")]) == 1
    assert "no paper log" in capsys.readouterr().out


def test_cli_flags_override_settings():
    from poly.cli import _settings_from_args, build_parser

    args = build_parser().parse_args(
        ["scan", "--offline", "--min-score", "0.9", "--providers", "gdelt,hackernews"]
    )
    settings = _settings_from_args(args)
    assert settings.scoring.offline is True
    assert settings.signal.min_score == 0.9
    assert settings.sentiment.providers == ["gdelt", "hackernews"]


def test_yaml_config_overlays_defaults(tmp_path):
    path = tmp_path / "conf.yaml"
    path.write_text("universe:\n  min_liquidity_usd: 999\nsignal:\n  kappa: 0.4\n")
    settings = Settings.load(path)
    assert settings.universe.min_liquidity_usd == 999
    assert settings.signal.kappa == 0.4
    assert settings.signal.min_divergence == 0.12  # untouched default


def test_yaml_config_cannot_inject_secrets(tmp_path):
    path = tmp_path / "conf.yaml"
    path.write_text("secrets:\n  anthropic_api_key: leaked\n")
    assert Settings.load(path).secrets.anthropic_api_key != "leaked"


def test_cli_reports_network_failures_cleanly(monkeypatch, capsys):
    from poly import cli
    from poly.http import HttpError

    def boom(args, settings):
        raise HttpError("GET https://gamma-api.polymarket.com/markets -> HTTP 403", status=403)

    monkeypatch.setitem(cli.COMMANDS, "config", boom)
    assert main(["config"]) == 3
    output = capsys.readouterr().out
    assert "network error" in output
    assert "egress proxy" in output


# -- .env loading -----------------------------------------------------------


def test_dotenv_populates_missing_variables(tmp_path, monkeypatch):
    from poly.config import load_dotenv

    env = tmp_path / ".env"
    env.write_text(
        "# a comment\n"
        "\n"
        'ANTHROPIC_API_KEY="sk-ant-from-file"\n'
        "export REDDIT_CLIENT_ID=abc123\n"
        "REDDIT_USER_AGENT=poly-fade by u/someone\n"
        "MALFORMED_LINE\n"
        "EMPTY_VALUE=\n"
    )
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("REDDIT_CLIENT_ID", raising=False)
    monkeypatch.delenv("REDDIT_USER_AGENT", raising=False)

    applied = load_dotenv(env)

    assert set(applied) == {"ANTHROPIC_API_KEY", "REDDIT_CLIENT_ID", "REDDIT_USER_AGENT"}
    assert os.environ["ANTHROPIC_API_KEY"] == "sk-ant-from-file"
    assert os.environ["REDDIT_USER_AGENT"] == "poly-fade by u/someone"
    assert "EMPTY_VALUE" not in os.environ


def test_dotenv_never_overrides_the_real_environment(tmp_path, monkeypatch):
    from poly.config import load_dotenv

    env = tmp_path / ".env"
    env.write_text("ANTHROPIC_API_KEY=from-file\n")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-shell")

    assert load_dotenv(env) == []
    assert os.environ["ANTHROPIC_API_KEY"] == "from-shell"


def test_dotenv_is_a_noop_when_absent(tmp_path):
    from poly.config import load_dotenv

    assert load_dotenv(tmp_path / "nothing-here") == []
