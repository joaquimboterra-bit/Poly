"""Configuration: defaults, YAML overlay, environment secrets.

Every tunable in the pipeline lives here so a strategy change is a config edit
rather than a code edit. `Settings.load()` merges, in increasing precedence:

    dataclass defaults  <  YAML file  <  environment variables  <  CLI flags
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any

import yaml

DEFAULT_CONFIG_PATHS = (Path("poly-fade.yaml"), Path("config/poly-fade.yaml"))


@dataclass
class UniverseFilters:
    """Which markets are even worth looking at."""

    min_liquidity_usd: float = 5_000.0
    min_volume_usd: float = 25_000.0
    min_volume_24h_usd: float = 0.0
    # A market at 0.99 has no room to move and terrible risk/reward on the cheap
    # side; one at 0.5 with no news is usually genuinely uncertain.
    min_price: float = 0.03
    max_price: float = 0.97
    min_days_to_resolution: float = 2.0
    max_days_to_resolution: float = 120.0
    # Wider than this and execution eats the whole edge.
    max_spread: float = 0.06
    max_markets: int = 400
    # Gamma tag ids to exclude (sports/crypto price ladders are dominated by
    # mechanical flow, not opinion, so sentiment reads are meaningless there).
    exclude_tag_slugs: list[str] = field(
        default_factory=lambda: ["sports", "epl", "nba", "nfl", "mlb", "nhl"]
    )
    exclude_question_patterns: list[str] = field(
        default_factory=lambda: [
            r"\bwhat price will\b",
            r"\bbetween \$[\d,.]+ and \$[\d,.]+\b",
            r"\bup or down\b",
        ]
    )


@dataclass
class SentimentConfig:
    """How much public commentary to gather, and from where."""

    providers: list[str] = field(
        default_factory=lambda: ["reddit", "x", "gdelt", "hackernews"]
    )
    lookback_days: int = 7
    # Baseline window used to decide whether current chatter is unusually loud.
    baseline_days: int = 21
    max_docs_per_provider: int = 60
    max_docs_scored: int = 120
    min_docs_required: int = 8
    queries_per_market: int = 3
    # Engagement weighting: weight = (1 + engagement) ** exponent, capped.
    engagement_exponent: float = 0.35
    max_engagement_weight: float = 6.0


@dataclass
class ScoringConfig:
    """LLM + fallback scoring."""

    model: str = "claude-opus-5"
    effort: str = "medium"
    max_tokens: int = 8_000
    # Skip the LLM entirely and use the lexicon scorer (free, much worse).
    offline: bool = False
    # Reads below this relevance are discarded: the corpus was not about this
    # market, so its "sentiment" is noise.
    min_relevance: float = 0.45


@dataclass
class SignalConfig:
    """Turning a divergence into a tradeable view."""

    # Minimum |crowd_prob - market_prob| worth looking at at all.
    min_divergence: float = 0.12
    # How far past the market price we lean, per unit of divergence, at full
    # informed-flow confidence. 0.25 means: a 20pt gap with a perfectly clean
    # informed-flow footprint moves our fair value 5pts past the market.
    kappa: float = 0.25
    # Hard clamp on how far our fair value may sit from the market.
    max_lean: float = 0.10
    # Fraction of full Kelly to actually size at.
    kelly_fraction: float = 0.25
    max_position_frac_of_bankroll: float = 0.05
    # Never take more than this share of resting depth inside our price limit.
    max_frac_of_depth: float = 0.25
    # Round-trip cost assumption on top of the half-spread, in probability pts.
    fee_bps: float = 0.0
    # Minimum net edge (after half-spread and fees) to emit a candidate.
    min_net_edge: float = 0.02
    # Candidate must clear this composite score to be reported.
    min_score: float = 0.35


@dataclass
class RuntimeConfig:
    http_timeout: float = 20.0
    http_retries: int = 3
    cache_dir: Path = Path(".cache/poly-fade")
    cache_ttl_seconds: int = 900
    max_workers: int = 6
    # Per-host minimum seconds between requests.
    rate_limit: dict[str, float] = field(
        default_factory=lambda: {
            "gamma-api.polymarket.com": 0.15,
            "clob.polymarket.com": 0.15,
            "oauth.reddit.com": 1.1,
            "www.reddit.com": 2.0,
            "api.x.com": 1.0,
            "api.gdeltproject.org": 1.0,
            "hn.algolia.com": 0.3,
        }
    )
    out_dir: Path = Path("runs")
    user_agent: str = "poly-fade/0.1 (research scanner)"


def load_dotenv(path: str | Path = ".env") -> list[str]:
    """Copy `KEY=value` lines from a .env file into the environment.

    Setting environment variables by hand is the step people most often get
    wrong, so a plain file next to the config is supported instead. A variable
    already set in the real environment always wins - the file is a fallback,
    never an override.

    Returns the names it set, for the CLI to report.
    """
    env_path = Path(path)
    if not env_path.exists():
        return []

    applied: list[str] = []
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        key, sep, value = line.partition("=")
        if not sep:
            continue
        key = key.strip()
        value = value.strip().strip("'\"")
        if not key or not value or os.getenv(key):
            continue
        os.environ[key] = value
        applied.append(key)
    return applied


@dataclass
class Secrets:
    """Read from the environment (or a .env file) - never from the YAML file."""

    anthropic_api_key: str | None = None
    reddit_client_id: str | None = None
    reddit_client_secret: str | None = None
    reddit_user_agent: str | None = None
    x_bearer_token: str | None = None

    @classmethod
    def from_env(cls) -> "Secrets":
        load_dotenv()
        return cls(
            anthropic_api_key=os.getenv("ANTHROPIC_API_KEY"),
            reddit_client_id=os.getenv("REDDIT_CLIENT_ID"),
            reddit_client_secret=os.getenv("REDDIT_CLIENT_SECRET"),
            reddit_user_agent=os.getenv("REDDIT_USER_AGENT"),
            x_bearer_token=os.getenv("X_BEARER_TOKEN") or os.getenv("TWITTER_BEARER_TOKEN"),
        )


@dataclass
class Settings:
    universe: UniverseFilters = field(default_factory=UniverseFilters)
    sentiment: SentimentConfig = field(default_factory=SentimentConfig)
    scoring: ScoringConfig = field(default_factory=ScoringConfig)
    signal: SignalConfig = field(default_factory=SignalConfig)
    runtime: RuntimeConfig = field(default_factory=RuntimeConfig)
    secrets: Secrets = field(default_factory=Secrets.from_env)

    @classmethod
    def load(cls, path: str | Path | None = None, overrides: dict[str, Any] | None = None) -> "Settings":
        settings = cls()
        config_path = _resolve_config_path(path)
        if config_path is not None:
            raw = yaml.safe_load(config_path.read_text()) or {}
            raw.pop("secrets", None)  # secrets never come from disk
            _apply_nested(settings, raw)
        if overrides:
            _apply_nested(settings, overrides)
        settings.runtime.cache_dir = Path(settings.runtime.cache_dir)
        settings.runtime.out_dir = Path(settings.runtime.out_dir)
        return settings

    def redacted_dict(self) -> dict[str, Any]:
        """Serializable copy with secrets replaced by presence booleans."""
        data = asdict(self)
        data["secrets"] = {k: bool(v) for k, v in data.get("secrets", {}).items()}
        data["runtime"]["cache_dir"] = str(self.runtime.cache_dir)
        data["runtime"]["out_dir"] = str(self.runtime.out_dir)
        return data


def _resolve_config_path(path: str | Path | None) -> Path | None:
    if path is not None:
        resolved = Path(path)
        if not resolved.exists():
            raise FileNotFoundError(f"config file not found: {resolved}")
        return resolved
    for candidate in DEFAULT_CONFIG_PATHS:
        if candidate.exists():
            return candidate
    return None


def _apply_nested(target: Any, values: dict[str, Any]) -> None:
    """Recursively apply a dict onto a dataclass, rejecting unknown keys."""
    known = {f.name: f for f in fields(target)}
    for key, value in values.items():
        if key not in known:
            raise ValueError(f"unknown config key: {type(target).__name__}.{key}")
        current = getattr(target, key)
        if is_dataclass(current) and isinstance(value, dict):
            _apply_nested(current, value)
        else:
            setattr(target, key, value)
