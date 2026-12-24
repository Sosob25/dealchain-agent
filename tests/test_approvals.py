import json

import pytest

from agent.approvals import (
    APPROVED,
    DEFAULT_DB_PATH,
    PENDING,
    REJECTED,
    ROLE_RANK,
    AlreadyDecidedError,
    ApprovalError,
    ApprovalNotFoundError,
    InsufficientRoleError,
    InvalidRoleError,
    SelfApprovalError,
    approve,
    list_pending,
    reject,
    submit,
)
from agent.models import DealIntent, MilestoneIntent
from agent.policy import CheckResult, PolicyDecision


def _intent(value_usd: float = 20_000.0, discount_pct: float = 5.0) -> DealIntent:
    return DealIntent(
        account_id="A0001",
        partner_id="P001",
        value_usd=value_usd,
        discount_pct=discount_pct,
        partner_share_pct=10.0,
        milestones=[
            MilestoneIntent(no=1, description="Onboarding", percent=40),
            MilestoneIntent(no=2, description="Acceptance", percent=60),
        ],
        rationale=[],
        score_snapshot={},
    )


def _decision(
    required_approver: str = "regional_head", status: str = "needs_approval"
) -> PolicyDecision:
    return PolicyDecision(
        status=status,
        required_approver=required_approver,
        checks=[CheckResult(rule="deal_value_tier", passed=False, severity="review", detail="review")],
        violations=["deal_value_tier: review"],
        policy_version="abc123",
    )


@pytest.fixture
def db(tmp_path):
    return tmp_path / "approvals.sqlite"


def test_default_db_path_and_submit_schema(db):
    assert DEFAULT_DB_PATH.name == "approvals.sqlite"
    assert DEFAULT_DB_PATH.parent.name == "data"

    intent, decision = _intent(), _decision()
    row = submit(intent, decision, "alice", db)

    assert row["id"] == 1
    assert row["status"] == PENDING
    assert row["proposed_by"] == "alice"
    assert row["required_approver"] == "regional_head"
    assert row["approver"] is None
    assert row["approver_role"] is None
    assert row["comment"] is None
    assert row["created_at"]
    assert row["decided_at"] is None
    assert DealIntent.model_validate_json(row["deal_json"]) == intent
    assert PolicyDecision.model_validate_json(row["decision_json"]) == decision


def test_role_hierarchy_rule(db):
    assert ROLE_RANK == {"none": 0, "compliance": 1, "regional_head": 2, "vp": 3}

    submit(_intent(), _decision("compliance"), "alice", db)
    submit(_intent(), _decision("regional_head"), "alice", db)
    submit(_intent(), _decision("vp"), "alice", db)

    assert [r["required_approver"] for r in list_pending("none", db)] == []
    assert [r["required_approver"] for r in list_pending("compliance", db)] == ["compliance"]
    assert [r["required_approver"] for r in list_pending("regional_head", db)] == [
        "compliance",
        "regional_head",
    ]
    assert [r["required_approver"] for r in list_pending("vp", db)] == [
        "compliance",
        "regional_head",
        "vp",
    ]

    # Below the required level is refused; meeting or exceeding it succeeds.
    with pytest.raises(InsufficientRoleError, match="below required approver"):
        approve(2, "bob", "compliance", "not senior enough", db)
    with pytest.raises(InsufficientRoleError):
        reject(3, "bob", "regional_head", "still too junior", db)

    approved = approve(2, "carol", "vp", "senior role accepted", db)
    assert approved["status"] == APPROVED
    assert approved["approver"] == "carol"
    assert approved["approver_role"] == "vp"
    assert approved["comment"] == "senior role accepted"
    assert approved["decided_at"]

    rejected = reject(3, "dave", "vp", "risk too high", db)
    assert rejected["status"] == REJECTED
    assert rejected["comment"] == "risk too high"


def test_self_approval_rule(db):
    row = submit(_intent(), _decision("none"), "alice", db)
    with pytest.raises(SelfApprovalError, match="proposed item"):
        approve(row["id"], "alice", "vp", "self approval", db)
    with pytest.raises(SelfApprovalError):
        reject(row["id"], "alice", "vp", "self rejection", db)
    assert list_pending("vp", db)[0]["status"] == PENDING

    # A different approver is allowed, and comparison is exact after trimming.
    assert approve(row["id"], "  bob  ", "compliance", "ok", db)["status"] == APPROVED


def test_decided_item_cannot_be_decided_again(db):
    item = submit(_intent(), _decision("none"), "alice", db)
    approve(item["id"], "bob", "compliance", "first decision", db)
    with pytest.raises(AlreadyDecidedError, match="already approved"):
        reject(item["id"], "carol", "vp", "second decision", db)
    with pytest.raises(AlreadyDecidedError):
        approve(item["id"], "carol", "vp", "second approval", db)

    item2 = submit(_intent(), _decision("none"), "alice", db)
    reject(item2["id"], "bob", "compliance", "first decision", db)
    with pytest.raises(AlreadyDecidedError, match="already rejected"):
        approve(item2["id"], "carol", "vp", "override", db)


def test_invalid_inputs_and_missing_item(db):
    with pytest.raises(ApprovalError, match="proposed_by"):
        submit(_intent(), _decision(), "  ", db)
    with pytest.raises(InvalidRoleError, match="Unknown role"):
        submit(_intent(), {"required_approver": "superuser"}, "alice", db)
    with pytest.raises(InvalidRoleError):
        list_pending("director", db)
    with pytest.raises(InvalidRoleError):
        approve(1, "bob", "director", "", db)
    with pytest.raises(ApprovalError, match="approver must"):
        approve(1, " ", "vp", "", db)
    with pytest.raises(ApprovalNotFoundError, match="No approval item"):
        approve(999, "bob", "vp", "", db)
    with pytest.raises(ApprovalNotFoundError):
        reject(999, "bob", "vp", "", db)


def test_json_is_valid_and_persisted(db):
    row = submit(_intent(), _decision("none"), "alice", db)
    assert json.loads(row["deal_json"])["account_id"] == "A0001"
    assert json.loads(row["decision_json"])["policy_version"] == "abc123"
    assert len(list_pending("vp", db)) == 1
