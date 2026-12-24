"""Pydantic v2 models for DealChain Agent scoring and deal-intent outputs."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class PartnerScore(BaseModel):
    """Risk and performance score for a channel partner."""

    partner_id: str
    score: float = Field(description="Overall partner score")
    components: dict[str, float] = Field(
        default_factory=dict, description="Named score components"
    )
    blocked: bool = Field(
        default=False, description="True if policy blocks this partner"
    )
    reasons: list[str] = Field(
        default_factory=list, description="Human-readable reasons for the score"
    )


class AccountScore(BaseModel):
    """Fit and intent score for a target account."""

    account_id: str
    score: float = Field(description="Overall account score")
    components: dict[str, float] = Field(
        default_factory=dict, description="Named score components"
    )
    reasons: list[str] = Field(
        default_factory=list, description="Human-readable reasons for the score"
    )


class ForecastRow(BaseModel):
    """Regional pipeline forecast summary."""

    region: str
    open_value: float
    weighted_value: float
    coverage_ratio: float
    flag: str = Field(default="ok", description="Forecast status flag")


class MilestoneIntent(BaseModel):
    """A proposed milestone in a deal package."""

    no: int
    description: str
    percent: float


class DealIntent(BaseModel):
    """Structured, explainable deal proposal produced by the agent."""

    account_id: str
    partner_id: str
    value_usd: float
    discount_pct: float
    partner_share_pct: float
    milestones: list[MilestoneIntent] = Field(default_factory=list)
    rationale: list[str] = Field(default_factory=list)
    score_snapshot: dict[str, Any] = Field(
        default_factory=dict, description="Partner and account scores at decision time"
    )
