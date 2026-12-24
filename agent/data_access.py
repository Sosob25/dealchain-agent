"""Loaders for the synthetic DealChain datasets in the data/ folder."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def _resolve(data_dir: str | Path | None) -> Path:
    return Path(data_dir) if data_dir is not None else DATA_DIR


def load_partners(data_dir: str | Path | None = None) -> pd.DataFrame:
    """Return partners.csv as a DataFrame."""
    return pd.read_csv(_resolve(data_dir) / "partners.csv")


def load_accounts(data_dir: str | Path | None = None) -> pd.DataFrame:
    """Return accounts.csv as a DataFrame."""
    return pd.read_csv(_resolve(data_dir) / "accounts.csv")


def load_deals(data_dir: str | Path | None = None) -> pd.DataFrame:
    """Return deals.csv as a DataFrame."""
    return pd.read_csv(_resolve(data_dir) / "deals.csv")


def load_milestones(data_dir: str | Path | None = None) -> pd.DataFrame:
    """Return milestones.csv as a DataFrame."""
    return pd.read_csv(_resolve(data_dir) / "milestones.csv")


def load_policy(data_dir: str | Path | None = None) -> dict:
    """Return policy.json as a dictionary."""
    return json.loads((_resolve(data_dir) / "policy.json").read_text(encoding="utf-8"))
