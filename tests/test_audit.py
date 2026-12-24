import copy
import hashlib
import re
from datetime import datetime, timezone

import pytest

from agent.audit import build_decision_record, canonical_json, record_hash
from agent.models import DealIntent, MilestoneIntent
from agent.policy import CheckResult, PolicyDecision


@pytest.fixture
def sample():
    intent = DealIntent(
        account_id="A0001",
        partner_id="P001",
        value_usd=45_000.0,
        discount_pct=7.5,
        partner_share_pct=15.0,
        milestones=[
            MilestoneIntent(no=1, description="Onboarding", percent=30),
            MilestoneIntent(no=2, description="Acceptance", percent=70),
        ],
        rationale=["Band value", "Milestone split"],
        score_snapshot={"account": {"score": 52.0}, "partner": {"score": 61.0}},
    )
    decision = PolicyDecision(
        status="needs_approval",
        required_approver="regional_head",
        checks=[
            CheckResult(
                rule="deal_value_tier",
                passed=False,
                severity="review",
                detail="requires regional_head approval",
            )
        ],
        violations=["deal_value_tier: requires regional_head approval"],
        policy_version="a" * 64,
    )
    approval = {
        "id": 3,
        "status": "approved",
        "approver": "carol",
        "approver_role": "vp",
        "comment": "looks good",
        "created_at": "2026-01-01T00:00:00+00:00",
        "decided_at": "2026-01-02T00:00:00+00:00",
    }
    return intent, decision, approval


def test_build_decision_record_fields(sample):
    intent, decision, approval = sample
    record = build_decision_record(intent, decision)
    assert set(record) == {
        "deal_intent",
        "score_snapshot",
        "policy_decision",
        "policy_version",
        "approver",
        "timestamp",
    }
    assert record["deal_intent"] == intent.model_dump(mode="json")
    assert record["score_snapshot"] == intent.score_snapshot
    assert record["policy_decision"] == decision.model_dump(mode="json")
    assert record["policy_version"] == decision.policy_version
    assert record["approver"] is None
    parsed_ts = datetime.fromisoformat(record["timestamp"])
    assert parsed_ts.tzinfo == timezone.utc

    approved_record = build_decision_record(intent, decision, approval)
    assert approved_record["approver"] == {
        "id": 3,
        "status": "approved",
        "approver": "carol",
        "approver_role": "vp",
        "comment": "looks good",
    }


def test_canonical_json_sorted_keys_and_compact_separators():
    first = {"b": 1, "a": {"d": 4, "c": 3}}
    second = {"a": {"c": 3, "d": 4}, "b": 1}
    assert canonical_json(first) == '{"a":{"c":3,"d":4},"b":1}'
    assert canonical_json(first) == canonical_json(second)


def test_record_hash_format_and_stability(sample):
    intent, decision, approval = sample
    first = build_decision_record(intent, decision, approval)
    second = build_decision_record(intent, decision, approval)

    digest = record_hash(first)
    assert re.fullmatch(r"0x[0-9a-f]{64}", digest)
    assert len(bytes.fromhex(digest[2:])) == 32
    assert digest == record_hash(second)
    assert digest == record_hash(dict(reversed(list(first.items()))))
    assert digest != hashlib.sha256(canonical_json(first).encode("utf-8")).hexdigest()

    # Timestamp is excluded from the hash input but present alongside it.
    changed_ts = copy.deepcopy(first)
    changed_ts["timestamp"] = "2000-01-01T00:00:00+00:00"
    assert canonical_json(changed_ts) != canonical_json(first)
    assert record_hash(changed_ts) == digest


@pytest.mark.parametrize(
    "path,new_value",
    [
        (("deal_intent", "account_id"), "A0002"),
        (("deal_intent", "value_usd"), 45_001.0),
        (("deal_intent", "discount_pct"), 7.6),
        (("deal_intent", "milestones", 0, "percent"), 31),
        (("deal_intent", "rationale"), ["different rationale"]),
        (("score_snapshot", "partner", "score"), 62.0),
        (("policy_decision", "status"), "rejected"),
        (("policy_decision", "checks", 0, "detail"), "other detail"),
        (("policy_version",), "b" * 64),
        (("approver", "comment"), "different comment"),
        (("approver", "approver_role"), "regional_head"),
    ],
)
def test_any_single_field_change_changes_hash(sample, path, new_value):
    intent, decision, approval = sample
    baseline = build_decision_record(intent, decision, approval)
    baseline_hash = record_hash(baseline)

    mutated = copy.deepcopy(baseline)
    target = mutated
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = new_value

    assert record_hash(mutated) != baseline_hash


def test_approval_presence_changes_hash(sample):
    intent, decision, approval = sample
    assert record_hash(build_decision_record(intent, decision)) != record_hash(
        build_decision_record(intent, decision, approval)
    )
