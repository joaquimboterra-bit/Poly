"""Rendering: terminal tables, JSON, and Markdown."""

from __future__ import annotations

import json
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from .models import Candidate
from .paper import Grade
from .pipeline import ScanResult

ARCHETYPE_STYLE = {
    "silent_repricing": "bold green",
    "crowd_noise": "yellow",
    "priced_in": "dim",
    "no_signal": "dim",
}


def render_scan(result: ScanResult, console: Console, *, top: int = 20, verbose: bool = False) -> None:
    console.print(
        f"[dim]{result.markets_considered} markets seen · "
        f"{result.markets_analyzed} fully analyzed · "
        f"{len(result.candidates)} candidates[/dim]"
    )

    if result.universe_rejected:
        console.print(f"[dim]universe filter: {_fmt_counter(result.universe_rejected)}[/dim]")
    if result.analysis_rejected:
        console.print(f"[dim]analysis filter: {_fmt_counter(result.analysis_rejected)}[/dim]")

    if not result.candidates:
        console.print(
            Panel(
                "No candidates cleared the thresholds.\n"
                "This is the normal outcome most of the time. Loosen "
                "signal.min_score / signal.min_divergence to see near-misses, "
                "or run `explain` on a specific market.",
                title="nothing to trade",
                border_style="dim",
            )
        )
        return

    table = Table(title=f"Top {min(top, len(result.candidates))} fade candidates", expand=True)
    table.add_column("#", width=3)
    table.add_column("Market", ratio=3, overflow="fold")
    table.add_column("Type", width=17)
    table.add_column("Side", width=5)
    table.add_column("Px", justify="right", width=6)
    table.add_column("Crowd", justify="right", width=6)
    table.add_column("Div", justify="right", width=7)
    table.add_column("Fair", justify="right", width=6)
    table.add_column("Edge", justify="right", width=7)
    table.add_column("Inf", justify="right", width=5)
    table.add_column("Size", justify="right", width=6)
    table.add_column("Score", justify="right", width=6)

    for i, c in enumerate(result.candidates[:top], start=1):
        table.add_row(
            str(i),
            c.market.question,
            f"[{ARCHETYPE_STYLE.get(c.archetype, '')}]{c.archetype}[/]",
            c.side,
            f"{c.market.price:.2f}",
            f"{c.crowd.crowd_prob:.2f}",
            f"{c.divergence:+.2f}",
            f"{c.fair_value:.2f}",
            f"{c.net_edge:+.3f}",
            f"{c.informed.score:.2f}",
            f"{c.size_frac_of_bankroll * 100:.1f}%",
            f"{c.score:.2f}",
        )
    console.print(table)

    if verbose:
        for i, c in enumerate(result.candidates[:top], start=1):
            console.print(render_detail(c, index=i))

    console.print(
        "[dim]Div = crowd probability minus market price. A negative Div with a NO side "
        "means the crowd is more bullish than the price and you are fading them.[/dim]"
    )


def render_detail(candidate: Candidate, index: int | None = None) -> Panel:
    c = candidate
    lines = [
        f"[bold]{c.market.question}[/bold]",
        f"[dim]{c.market.url}[/dim]",
        "",
        f"price {c.market.price:.3f}  ·  crowd {c.crowd.crowd_prob:.3f}  ·  "
        f"divergence {c.divergence:+.3f}  ·  fair {c.fair_value:.3f}",
        f"trade [bold]{c.side}[/bold] at {c.entry_price:.3f}  ·  net edge {c.net_edge:+.3f}  ·  "
        f"Kelly {c.kelly_fraction:.2f} → size {c.size_frac_of_bankroll * 100:.1f}% of bankroll",
    ]
    if c.depth_limited_shares is not None:
        lines.append(f"executable inside your price: ~{c.depth_limited_shares:,.0f} shares")
    lines += [
        "",
        f"[bold]archetype[/bold]: {c.archetype}  ·  informed-flow {c.informed.score:.2f}",
        f"  24h move {c.informed.price_move_24h:+.3f} · 7d {c.informed.price_move_7d:+.3f} · "
        f"turnover {c.informed.volume_surge:.2f} · chatter z {c.informed.social_volume_z:+.1f} · "
        f"book imbalance {c.informed.book_imbalance:+.2f}",
        "",
        f"[bold]crowd read[/bold] ({c.crowd.scorer}, {c.crowd.doc_count} docs, "
        f"relevance {c.crowd.relevance:.2f}, conviction {c.crowd.conviction:.2f})",
        f"  {c.crowd.rationale}",
    ]
    if c.crowd.notable_claims:
        lines.append("  claims: " + "; ".join(c.crowd.notable_claims[:3]))
    if c.crowd.has_public_catalyst:
        lines.append(f"  [yellow]public catalyst:[/yellow] {c.crowd.catalyst_summary}")
    if c.reasons:
        lines.append("")
        lines.extend(f"  · {r}" for r in c.reasons)
    if c.warnings:
        lines.append("")
        lines.extend(f"  [yellow]! {w}[/yellow]" for w in c.warnings)

    title = f"#{index}" if index else c.market.slug
    return Panel("\n".join(lines), title=title, border_style=ARCHETYPE_STYLE.get(c.archetype, "white"))


def render_grade(grade: Grade, console: Console) -> None:
    if not grade.graded:
        console.print("[dim]paper log is empty[/dim]")
        return

    table = Table(title="Paper log by archetype")
    table.add_column("Archetype")
    table.add_column("N", justify="right")
    table.add_column("Hit rate", justify="right")
    table.add_column("Mean PnL/share", justify="right")
    for archetype, stats in grade.by_archetype.items():
        table.add_row(
            archetype,
            f"{int(stats['n'])}",
            f"{stats['hit_rate'] * 100:.0f}%",
            f"{stats['mean_pnl']:+.3f}",
        )
    console.print(table)

    hit = grade.hit_rate
    hit_text = f"{hit * 100:.0f}%" if hit is not None else "n/a"
    console.print(
        f"[bold]overall[/bold]: {grade.n_priced} priced · "
        f"hit rate {hit_text} · mean PnL/share {grade.mean_pnl:+.3f}"
    )
    console.print(
        "[dim]Marks on open markets are not realized PnL, and a hit rate over a "
        "handful of signals is noise. Judge the thesis on tens of entries, "
        "per archetype.[/dim]"
    )


def write_json(result: ScanResult, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result.to_dict(), indent=2), encoding="utf-8")
    return path


def write_markdown(result: ScanResult, path: str | Path, *, top: int = 20) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    lines = [
        "# Polymarket sentiment-divergence scan",
        "",
        f"- Scanned: {result.started_at.isoformat()}",
        f"- Markets considered: {result.markets_considered}",
        f"- Fully analyzed: {result.markets_analyzed}",
        f"- Candidates: {len(result.candidates)}",
        "",
        "| # | Market | Archetype | Side | Price | Crowd | Div | Fair | Net edge | Informed | Size | Score |",
        "|---|--------|-----------|------|-------|-------|-----|------|----------|----------|------|-------|",
    ]
    for i, c in enumerate(result.candidates[:top], start=1):
        lines.append(
            f"| {i} | [{_md_escape(c.market.question)}]({c.market.url}) | {c.archetype} | {c.side} | "
            f"{c.market.price:.2f} | {c.crowd.crowd_prob:.2f} | {c.divergence:+.2f} | "
            f"{c.fair_value:.2f} | {c.net_edge:+.3f} | {c.informed.score:.2f} | "
            f"{c.size_frac_of_bankroll * 100:.1f}% | {c.score:.2f} |"
        )

    lines.append("")
    for i, c in enumerate(result.candidates[:top], start=1):
        lines += [
            f"## {i}. {_md_escape(c.market.question)}",
            "",
            f"- **Trade**: {c.side} at {c.entry_price:.3f} (net edge {c.net_edge:+.3f})",
            f"- **Archetype**: {c.archetype} (informed-flow {c.informed.score:.2f})",
            f"- **Crowd read** ({c.crowd.scorer}, {c.crowd.doc_count} docs): {c.crowd.rationale}",
        ]
        if c.reasons:
            lines.append("- **Why**: " + "; ".join(c.reasons))
        if c.warnings:
            lines.append("- **Caveats**: " + "; ".join(c.warnings))
        lines.append("")

    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def _fmt_counter(counter) -> str:
    return ", ".join(f"{k}={v}" for k, v in sorted(counter.items(), key=lambda kv: -kv[1]))


def _md_escape(text: str) -> str:
    return text.replace("|", "\\|").replace("[", "(").replace("]", ")")
