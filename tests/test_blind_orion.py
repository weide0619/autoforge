"""Regression gate over the locked P8 Orion REV-C third-party-style buyer blind set."""

import json

from app.agent import investigate
from app.reports import ROOT, Reports


def test_locked_blind_orion_rules_100_percent_zero_false_accepts():
    folder = ROOT / "eval" / "blind_orion"
    reports = Reports(
        [json.loads((folder / f"quote-{alias}.json").read_text(encoding="utf-8")) for alias in "AB"]
    )
    cases = json.loads((folder / "labels.json").read_text(encoding="utf-8"))["cases"]
    assert len(cases) == 30
    for case in cases:
        res = investigate(case["question"], reports)
        assert res["action"] == case["action"], (case["id"], res["action"], case["action"])
        if case["action"] in ("ANSWER", "DRAFT"):
            claims = {fact["ref"]: fact["shortage"] for fact in res["facts"]}
            assert claims == case["claims"], (case["id"], claims, case["claims"])
        if case["action"] == "DRAFT":
            assert res["draft"] is not None
            assert res["draft"]["target"] == case["target"], case["id"]
