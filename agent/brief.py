"""Assemble the DealChain Agent executive brief from computed prototype metrics.

The narrative is produced by ``agent.llm.generate``, but the computed numbers are
always rendered in Markdown tables so an unconfigured or failing LLM cannot omit
them. All underlying data is synthetic.
"""

from __future__ import annotations

from pathlib import Path

from agent.forecast import weighted_forecast
from agent.llm import generate
from agent.models import ForecastRow, PartnerScore
from agent.scoring import score_all_partners
from agent.territory import RegionSummary, region_summary


def _partner_table(partners: list[PartnerScore]) -> str:
    lines = [
        "### Top 5 partners by score",
        "",
        "| Partner | Score | Win rate contribution | Cycle speed | Closed-won revenue | Tier | KYC | Blocked |",
        "| --- | ---: | ---: | ---: | ---: | --- | --- | --- |",
    ]
    for p in partners:
        c = p.components
        lines.append(
            f"| {p.partner_id} | {p.score:.2f} | {c.get('win_rate', 0):.2f} | "
            f"{c.get('cycle_speed', 0):.2f} | {c.get('closed_won_revenue', 0):.2f} | "
            f"{c.get('tier', 0):.2f} | {c.get('kyc', 0):.2f} | {'yes' if p.blocked else 'no'} |"
        )
    return "\n".join(lines)


def _forecast_table(rows: list[ForecastRow]) -> str:
    lines = [
        "### Regional weighted forecast",
        "",
        "| Region | Open value (USD) | Weighted value (USD) | Coverage ratio | Flag |",
        "| --- | ---: | ---: | ---: | --- |",
    ]
    for r in rows:
        lines.append(
            f"| {r.region} | {r.open_value:,.2f} | {r.weighted_value:,.2f} | "
            f"{r.coverage_ratio:.3f} | {r.flag} |"
        )
    return "\n".join(lines)


def _territory_table(rows: list[RegionSummary]) -> str:
    lines = [
        "### Territory health and recommendations",
        "",
        "| Region | Win rate | Avg cycle days | Partner count | Coverage | Recommendation |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for r in rows:
        lines.append(
            f"| {r.region} | {r.win_rate:.3f} | {r.avg_cycle_days:.1f} | "
            f"{r.partner_count} | {r.coverage:.3f} | {r.recommendation} |"
        )
    return "\n".join(lines)


def build_executive_brief(data_dir: str | Path | None = None) -> str:
    """Build the executive brief; always includes computed numbers in Markdown tables."""
    partners = score_all_partners(data_dir)
    top5 = sorted(partners, key=lambda p: (-p.score, p.partner_id))[:5]
    forecast = weighted_forecast(data_dir=data_dir)
    territories = region_summary(data_dir)

    prompt_lines = [
        "Write a concise executive narrative for the DealChain Agent testnet prototype "
        "using ONLY the following computed synthetic figures; do not invent numbers.",
        "Top 5 partners (id: score, blocked): "
        + ", ".join(f"{p.partner_id}: {p.score:.2f} ({'blocked' if p.blocked else 'active'})" for p in top5),
        "Regional forecast (region: weighted USD / coverage ratio / flag): "
        + ", ".join(
            f"{r.region}: {r.weighted_value:,.0f} / {r.coverage_ratio:.3f} / {r.flag}"
            for r in forecast
        ),
        "Territory recommendations (region: win rate / cycle days / coverage / recommendation): "
        + ", ".join(
            f"{r.region}: {r.win_rate:.3f} / {r.avg_cycle_days:.1f} / "
            f"{r.coverage:.3f} / {r.recommendation}"
            for r in territories
        ),
        "Mention coverage gaps, partner risk, and where to invest, maintain or fix.",
    ]
    narrative = generate("\n".join(prompt_lines))

    return "\n".join(
        [
            "# DealChain Agent — Sample Executive Brief",
            "",
            "*Testnet prototype · synthetic data only · not production ready.*",
            "",
            "## Narrative",
            "",
            narrative,
            "",
            "## Computed Metrics",
            "",
            _partner_table(top5),
            "",
            _forecast_table(forecast),
            "",
            _territory_table(territories),
            "",
        ]
    )
