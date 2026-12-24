import pytest

from agent.data_access import load_partners
from agent.scoring import score_account, score_all_partners, score_partner
from data.generate_data import main as generate_data


@pytest.fixture
def data_dir(tmp_path):
    return generate_data(tmp_path)


def test_partner_scores_bounds_blocking_and_breakdown(data_dir):
    partners = score_all_partners(data_dir)
    raw_partners = load_partners(data_dir)

    assert len(partners) == len(raw_partners) == 40
    for item in partners:
        assert 0 <= item.score <= 100
        assert set(item.components) == {
            "win_rate",
            "cycle_speed",
            "closed_won_revenue",
            "tier",
            "kyc",
        }
        assert item.score == pytest.approx(sum(item.components.values()), abs=0.02)
        assert item.reasons

    failed_ids = set(
        raw_partners.loc[raw_partners["kyc_status"] == "failed", "partner_id"]
    )
    assert failed_ids
    assert all(item.blocked for item in partners if item.partner_id in failed_ids)
    assert not any(
        item.blocked
        for item in partners
        if raw_partners.set_index("partner_id").loc[item.partner_id, "kyc_status"]
        != "failed"
    )


def test_single_partner_matches_score_all_and_rejects_unknown(data_dir):
    all_scores = {p.partner_id: p for p in score_all_partners(data_dir)}
    first_id = next(iter(all_scores))
    assert score_partner(first_id, data_dir).model_dump() == all_scores[first_id].model_dump()

    with pytest.raises(ValueError, match="Unknown partner_id"):
        score_partner("P9999", data_dir)


def test_account_score_bounds_and_breakdown(data_dir):
    result = score_account("A0001", data_dir)
    assert 0 <= result.score <= 100
    assert set(result.components) == {
        "strategic_fit",
        "intent",
        "partner_coverage",
        "deal_size_potential",
    }
    assert result.score == pytest.approx(sum(result.components.values()), abs=0.02)
    assert result.components["strategic_fit"] <= 40
    assert result.components["intent"] <= 30
    assert result.components["partner_coverage"] <= 15
    assert result.components["deal_size_potential"] <= 15
    assert result.reasons

    with pytest.raises(ValueError, match="Unknown account_id"):
        score_account("A9999", data_dir)
