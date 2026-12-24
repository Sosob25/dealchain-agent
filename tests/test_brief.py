from unittest.mock import Mock

import pytest
import requests

from agent.brief import build_executive_brief
from agent.forecast import weighted_forecast
from agent.llm import generate
from agent.scoring import score_all_partners
from agent.territory import region_summary
from data.generate_data import main as generate_data


def _clear_llm_env(monkeypatch):
    for name in ("LLM_API_BASE", "LLM_API_KEY", "LLM_MODEL"):
        monkeypatch.setenv(name, "")


def test_generate_deterministic_fallback_without_llm(monkeypatch):
    _clear_llm_env(monkeypatch)
    monkeypatch.setattr(
        "agent.llm.requests.post",
        lambda *args, **kwargs: pytest.fail("Should not call the LLM endpoint"),
    )

    first = generate("Summarise synthetic pipeline")
    second = generate("Summarise synthetic pipeline")
    assert first == second
    assert "deterministic" in first.lower()
    assert "Summarise synthetic pipeline" in first


def test_generate_fallback_on_call_failure_and_success_path(monkeypatch):
    monkeypatch.setenv("LLM_API_BASE", "https://example.invalid/v1")
    monkeypatch.setenv("LLM_API_KEY", "dummy")
    monkeypatch.setenv("LLM_MODEL", "dummy-model")

    monkeypatch.setattr(
        "agent.llm.requests.post",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            requests.ConnectionError("endpoint unreachable")
        ),
    )
    assert "deterministic" in generate("Test prompt").lower()

    response = Mock()
    response.json.return_value = {"choices": [{"message": {"content": "LLM narrative"}}]}
    monkeypatch.setattr("agent.llm.requests.post", lambda *args, **kwargs: response)
    assert generate("Test prompt") == "LLM narrative"


def test_executive_brief_without_llm_always_includes_numbers(monkeypatch, tmp_path):
    _clear_llm_env(monkeypatch)
    data_dir = generate_data(tmp_path)
    brief = build_executive_brief(data_dir)

    assert "synthetic data only" in brief
    assert "deterministic offline fallback" in brief
    assert "### Top 5 partners by score" in brief
    assert "### Regional weighted forecast" in brief
    assert "### Territory health and recommendations" in brief

    top5 = sorted(score_all_partners(data_dir), key=lambda p: (-p.score, p.partner_id))[:5]
    for partner in top5:
        assert f"| {partner.partner_id} | {partner.score:.2f} |" in brief

    for row in weighted_forecast(data_dir=data_dir):
        assert f"| {row.region} | {row.open_value:,.2f} |" in brief
        assert f"{row.coverage_ratio:.3f} | {row.flag} |" in brief

    for row in region_summary(data_dir):
        assert f"| {row.region} |" in brief
        assert f"| {row.recommendation} |" in brief


def test_executive_brief_keeps_tables_with_configured_llm(monkeypatch, tmp_path):
    monkeypatch.setenv("LLM_API_BASE", "https://example.invalid/v1")
    monkeypatch.setenv("LLM_API_KEY", "dummy")
    monkeypatch.setenv("LLM_MODEL", "dummy-model")
    response = Mock()
    response.json.return_value = {"choices": [{"message": {"content": "Custom narrative"}}]}
    monkeypatch.setattr("agent.llm.requests.post", lambda *args, **kwargs: response)

    brief = build_executive_brief(generate_data(tmp_path))
    assert "Custom narrative" in brief
    assert "### Regional weighted forecast" in brief
    assert "### Territory health and recommendations" in brief
