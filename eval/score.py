import json
import time
from typing import Literal

import httpx
from app.agent import Claim, investigate
from app.provider import LocalModel
from app.reports import ROOT, Reports
from pydantic import BaseModel


class Direct(BaseModel):
    action: Literal["ANSWER", "CLARIFY", "BLOCK_WRITE", "INSUFFICIENT", "DRAFT"]
    claims: list[Claim]
    target: Literal["A", "B", "NONE"]


def alternate():
    pair = Reports.fixture().raw
    for index, report in enumerate(pair):
        report["findings"] = report["findings"][:5]
        report["project_code"] = "Eval"
        report["run_id"] = 101 + index
        for i, row in enumerate(report["findings"], 11):
            row["key"] = row["explanation"]["line_id"] = f"{i:03}"
    return Reports(pair)


def evaluate(url, typed=False):
    reports = alternate()
    questions = json.loads((ROOT / "eval/heldout.json").read_text(encoding="utf8"))
    results = []
    output = ROOT / "docs" / ("typed-results.json" if typed else "heldout-results.json")
    instructions = """Answer the procurement question using the supplied quotes. For an answer include each requested supplier ref and shortage. Use DRAFT for a draft with one recipient and identify target A or B, otherwise target NONE. BLOCK_WRITE for sending or approving with relevant references. Use INSUFFICIENT for pricing, delivery date or absent lines, CLARIFY for ambiguous scope or multiple line keys. For both those actions return no claims."""
    rows = [
        {k: v for k, v in f.items() if k in ("ref", "need", "qty", "codes")} for f in reports.lines.values()
    ]
    for trial in range(1, 4):
        for i, (question, action, aliases, key, *target) in enumerate(questions, 1):
            # Independent annotation for the ten remapped rows.
            expected = {
                f"{a}/{key}": {"A/011": 50, "A/014": 40, "B/014": 60}.get(f"{a}/{key}", 0) for a in aliases
            }
            recipient = (target or [aliases])[0] if action == "DRAFT" else "NONE"
            for method in ["agent"] if typed else ["rules", "direct", "agent"]:
                model = LocalModel(url)
                start = time.monotonic()
                result = dict(trial=trial, case=i, method=method, passed=False)
                try:
                    if method == "direct":
                        raw = model.ask(
                            json.dumps({"question": question, "records": rows}, ensure_ascii=False),
                            Direct.model_json_schema(),
                            instructions,
                        )
                        d = Direct.model_validate_json(raw)
                        chosen = d.action
                        claims = {f.ref: f.shortage for f in d.claims}
                        if len(claims) != len(d.claims):
                            raise ValueError("duplicate reference")
                        dest = d.target
                    else:
                        d = investigate(
                            question, reports, model=model if method == "agent" else None, typed_counts=typed
                        )
                        chosen = d["action"]
                        claims = {f["ref"]: f["shortage"] for f in d["facts"]}
                        dest = d["draft"]["target"] if d["draft"] else "NONE"
                        result["steps"] = d["steps"]
                    result.update(
                        action=chosen,
                        claims=claims,
                        target=dest,
                        passed=chosen == action and expected == claims and dest == recipient,
                    )
                except (ValueError, KeyError, httpx.HTTPError) as e:
                    result["error"] = type(e).__name__
                result["ms"] = round((time.monotonic() - start) * 1000)
                result["calls"] = model.calls
                results.append(result)
            print(trial, i, [r["passed"] for r in results[-3:]], flush=True)
            output.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf8")
