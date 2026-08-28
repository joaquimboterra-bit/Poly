"""Command line interface.

    poly-fade scan                      full scan, ranked candidates
    poly-fade scan --offline --limit 5  no LLM, no spend, plumbing check
    poly-fade explain <market-slug>     one market, full detail
    poly-fade grade                     re-price the paper log
    poly-fade providers                 which sources are usable right now
    poly-fade config                    the effective configuration
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

from rich.console import Console
from rich.logging import RichHandler

from .config import Settings
from .http import HttpError, client_from_settings
from .paper import PaperLog
from .pipeline import Scanner
from .polymarket.gamma import GammaClient
from .report import render_detail, render_grade, render_scan, write_json, write_markdown
from .sentiment.registry import build_providers

console = Console()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="poly-fade",
        description="Find Polymarket markets where public sentiment and price disagree.",
    )
    parser.add_argument("-c", "--config", help="path to a YAML config file")
    parser.add_argument("-v", "--verbose", action="count", default=0, help="repeat for more logging")
    sub = parser.add_subparsers(dest="command", required=True)

    scan = sub.add_parser("scan", help="scan the market universe")
    scan.add_argument("--limit", type=int, help="analyze at most N markets")
    scan.add_argument("--top", type=int, default=20, help="how many candidates to show")
    scan.add_argument("--offline", action="store_true", help="skip the LLM; use the lexicon scorer")
    scan.add_argument("--min-score", type=float, help="override signal.min_score")
    scan.add_argument("--min-divergence", type=float, help="override signal.min_divergence")
    scan.add_argument("--min-liquidity", type=float, help="override universe.min_liquidity_usd")
    scan.add_argument("--max-days", type=float, help="override universe.max_days_to_resolution")
    scan.add_argument("--providers", help="comma-separated provider list (reddit,x,gdelt,hackernews)")
    scan.add_argument("--json", dest="json_out", help="write the full result to this JSON path")
    scan.add_argument("--markdown", dest="md_out", help="write a Markdown report to this path")
    scan.add_argument("--paper", nargs="?", const="runs/paper-log.jsonl",
                      help="append emitted candidates to a paper log (default runs/paper-log.jsonl)")
    scan.add_argument("--detail", action="store_true", help="print a full panel per candidate")
    scan.add_argument("--no-progress", action="store_true")

    explain = sub.add_parser("explain", help="analyze one market by slug")
    explain.add_argument("slug")
    explain.add_argument("--offline", action="store_true")

    grade = sub.add_parser("grade", help="re-price a paper log and report hit rates")
    grade.add_argument("--paper", default="runs/paper-log.jsonl")

    sub.add_parser("providers", help="show sentiment source availability")
    sub.add_parser("config", help="print the effective configuration")
    return parser


def _configure_logging(verbosity: int) -> None:
    level = logging.WARNING if verbosity == 0 else logging.INFO if verbosity == 1 else logging.DEBUG
    logging.basicConfig(
        level=level,
        format="%(message)s",
        datefmt="[%X]",
        handlers=[RichHandler(console=console, rich_tracebacks=True, show_path=False)],
    )


def _settings_from_args(args) -> Settings:
    overrides: dict[str, dict] = {}
    signal: dict = {}
    universe: dict = {}
    scoring: dict = {}
    sentiment: dict = {}

    if getattr(args, "min_score", None) is not None:
        signal["min_score"] = args.min_score
    if getattr(args, "min_divergence", None) is not None:
        signal["min_divergence"] = args.min_divergence
    if getattr(args, "min_liquidity", None) is not None:
        universe["min_liquidity_usd"] = args.min_liquidity
    if getattr(args, "max_days", None) is not None:
        universe["max_days_to_resolution"] = args.max_days
    if getattr(args, "offline", False):
        scoring["offline"] = True
    if getattr(args, "providers", None):
        sentiment["providers"] = [p.strip() for p in args.providers.split(",") if p.strip()]

    for key, value in (
        ("signal", signal),
        ("universe", universe),
        ("scoring", scoring),
        ("sentiment", sentiment),
    ):
        if value:
            overrides[key] = value

    return Settings.load(args.config, overrides=overrides)


def cmd_scan(args, settings: Settings) -> int:
    scanner = Scanner(settings)
    _warn_if_no_scorer(scanner, settings)

    def show_progress(question: str, done: int, total: int) -> None:
        console.print(f"[dim]({done}/{total}) {question[:80]}[/dim]", highlight=False)

    progress = None if args.no_progress else show_progress

    result = scanner.scan(limit=args.limit, progress=progress)
    render_scan(result, console, top=args.top, verbose=args.detail)

    if args.json_out:
        console.print(f"[dim]wrote {write_json(result, args.json_out)}[/dim]")
    if args.md_out:
        console.print(f"[dim]wrote {write_markdown(result, args.md_out, top=args.top)}[/dim]")
    if args.paper:
        count = PaperLog(args.paper).append(result.candidates)
        console.print(f"[dim]logged {count} signals to {args.paper}[/dim]")

    return 0


def cmd_explain(args, settings: Settings) -> int:
    scanner = Scanner(settings)
    _warn_if_no_scorer(scanner, settings)

    market = scanner.gamma.get_market_by_slug(args.slug)
    if market is None:
        console.print(f"[red]no market found for slug {args.slug!r}[/red]")
        return 1

    candidate, reason = scanner.analyze_market(market)
    if candidate is None:
        console.print(f"[yellow]no candidate: {reason}[/yellow]")
        console.print(f"[dim]{market.question} — price {market.price:.3f}, {market.url}[/dim]")
        return 0

    console.print(render_detail(candidate))
    if candidate.archetype in {"no_signal", "priced_in"}:
        console.print(f"[yellow]not tradeable: archetype is {candidate.archetype}[/yellow]")
    return 0


def cmd_grade(args, settings: Settings) -> int:
    log_path = Path(args.paper)
    if not log_path.exists():
        console.print(f"[yellow]no paper log at {log_path}[/yellow]")
        return 1
    http = client_from_settings(settings)
    grade = PaperLog(log_path).evaluate(GammaClient(http))
    render_grade(grade, console)
    return 0


def cmd_providers(args, settings: Settings) -> int:
    http = client_from_settings(settings)
    from .sentiment.gdelt import GdeltProvider
    from .sentiment.hackernews import HackerNewsProvider
    from .sentiment.reddit import RedditProvider
    from .sentiment.xtwitter import XProvider

    every = [
        RedditProvider(
            http,
            settings.secrets.reddit_client_id,
            settings.secrets.reddit_client_secret,
            settings.secrets.reddit_user_agent,
        ),
        XProvider(http, settings.secrets.x_bearer_token),
        GdeltProvider(http),
        HackerNewsProvider(http),
    ]
    enabled = {p.name for p in build_providers(settings, http)}
    for provider in every:
        usable, reason = provider.available()
        mark = "[green]✓[/green]" if usable else "[red]✗[/red]"
        state = "enabled" if provider.name in enabled else "not in config"
        console.print(f"{mark} {provider.name:<12} {state:<14} {reason}")

    key = settings.secrets.anthropic_api_key
    console.print(
        f"{'[green]✓[/green]' if key else '[yellow]?[/yellow]'} "
        f"{'anthropic':<12} {'scorer':<14} "
        + ("ANTHROPIC_API_KEY set" if key else "no ANTHROPIC_API_KEY; SDK will try an ant auth profile")
    )
    return 0


def cmd_config(args, settings: Settings) -> int:
    import json

    console.print_json(json.dumps(settings.redacted_dict(), default=str))
    return 0


def _warn_if_no_scorer(scanner: Scanner, settings: Settings) -> None:
    if settings.scoring.offline:
        console.print(
            "[yellow]offline mode: lexicon scorer only. Results are a plumbing check, "
            "not a trading signal.[/yellow]"
        )
    if not scanner.providers:
        console.print("[red]no sentiment providers available - every market will be skipped[/red]")


COMMANDS = {
    "scan": cmd_scan,
    "explain": cmd_explain,
    "grade": cmd_grade,
    "providers": cmd_providers,
    "config": cmd_config,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    _configure_logging(args.verbose)
    try:
        settings = _settings_from_args(args)
    except (FileNotFoundError, ValueError) as exc:
        console.print(f"[red]config error:[/red] {exc}")
        return 2

    started = datetime.now(timezone.utc)
    try:
        code = COMMANDS[args.command](args, settings)
    except KeyboardInterrupt:
        console.print("[yellow]interrupted[/yellow]")
        return 130
    except HttpError as exc:
        console.print(f"[red]network error:[/red] {exc}")
        if exc.status in {403, 407}:
            console.print(
                "[dim]403/407 usually means an egress proxy or a region block "
                "rather than a bad request - Polymarket's public APIs need no key.[/dim]"
            )
        return 3
    elapsed = (datetime.now(timezone.utc) - started).total_seconds()
    if args.verbose:
        console.print(f"[dim]done in {elapsed:.1f}s[/dim]")
    return code


if __name__ == "__main__":
    sys.exit(main())
