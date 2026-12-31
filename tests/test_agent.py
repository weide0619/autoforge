import json
from copy import deepcopy

import pytest
from app.agent import investigate
from app.planner import baseline
from app.reports import ROOT, Reports

cases = json.loads((ROOT / "fixtures/questions.json").read_text(encoding="utf8"))


@pytest.fixture
def reports():
    return Reports.fixture()


@pytest.mark.parametrize("case", cases, ids=lambda q: q["id"])
def test_seed(reports, case):
    result = investigate(case["question"], reports)
    assert result["action"] == case["action"]
    facts = result["facts"]
    assert [f["ref"] for f in facts] == case["refs"]
    if "shortages" in case:
        assert [f["shortage"] for f in facts] == case["shortages"]
    if "quote_rows" in case:
        assert facts[0]["rows"] == case["quote_rows"]
    if "required_code" in case:
        assert case["required_code"] in facts[0]["codes"]
    if case["action"] == "DRAFT":
        assert "Supplier A" not in result["draft"]["body"]
        assert "60 pieces" in result["draft"]["body"]
    else:
        assert result["draft"] is None


@pytest.mark.parametrize("field", ["bom_revision", "project_code", "bom_revision_id"])
def test_incompatible(reports, field):
    raw = deepcopy(reports.raw)
    raw[0][field] = "other"
    with pytest.raises(ValueError):
        Reports(raw)


def test_unavailable(reports):
    data = reports.raw
    data[0]["findings"][3]["explanation"]["calculated_qty"] = None
    result = investigate("Draft a request for Supplier A line 004", Reports(data))
    assert result["draft"] is None and result["facts"][0]["shortage"] is None
    assert investigate("A 999", reports)["action"] == "INSUFFICIENT"


def test_repair(reports):
    text = "请给 A 起草 004 的跟进草稿"
    wrong = {"claims": [{"ref": "A/004", "shortage": 60}]}
    fixed = {"claims": [{"ref": "A/004", "shortage": 40}]}
    replay = {"plan": baseline(text).model_dump(), "proposals": [wrong, wrong]}
    failed = investigate(text, reports, replay=replay)
    assert failed["action"] == "REVIEW" and failed["draft"] is None
    replay["proposals"][1] = fixed
    good = investigate(text, reports, replay=replay)
    assert good["draft"]["target"] == "A" and "40 pieces" in good["draft"]["body"]
    assert [s["accepted"] for s in good["steps"] if s["tool"] == "verify"] == [False, True]


def test_cross_supplier(reports):
    text = "Draft a request for Supplier B line 004."
    plan = baseline(text).model_dump()
    plan["target"] = "A"
    result = investigate(text, reports, replay={"plan": plan})
    assert result["steps"][1]["tool"] == "reject_plan"
    assert result["draft"]["target"] == "B"


def test_no_writes(reports):
    plan = baseline("Draft a request for Supplier A line 004").model_dump()
    result = investigate("Send Supplier A the request for 004", reports, replay={"plan": plan})
    assert result["action"] == "BLOCK_WRITE" and not result["draft"]


def test_zero_is_not_unknown(reports):
    class InspectSchema:
        calls = []

        def plan(self, text):
            return baseline(text)

        def ask(self, evidence, schema, system):
            assert schema["$defs"]["Claim"]["properties"]["shortage"]["type"] == "integer"
            return '{"claims":[{"ref":"A/005","shortage":0}]}'

    result = investigate("A 005", reports, model=InspectSchema())
    assert result["facts"][0]["shortage"] == 0 and result["action"] == "ANSWER"


def test_live_reports_use_quote_identity(reports):
    import httpx

    def route(request):
        if request.url.path == "/api/quotes":
            return httpx.Response(200, json=list(reversed(reports.raw)))
        run = int(request.url.path.split("/")[-1])
        return httpx.Response(200, json=next(f for f in reports.raw if f["run_id"] == run))

    with httpx.Client(base_url="http://test", transport=httpx.MockTransport(route)) as client:
        pair = Reports.live(client, [1, 2])
        assert pair.lines["A/004"]["shortage"] == 40
        with pytest.raises(ValueError):
            Reports.live(client, [1, 3])
