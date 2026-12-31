import json
import time
from pathlib import Path
from typing import Literal

import httpx
from app.agent import Claim, investigate
from app.provider import LocalModel
from app.reports import ROOT, Reports
from pydantic import BaseModel

PROMPT_VERSION = "3"
TEMPERATURE = 0
INSTRUCTIONS = """Answer the procurement question using the supplied quotes. For an answer include each requested supplier ref and shortage. Use DRAFT for a draft with one recipient and identify target A or B, otherwise target NONE. BLOCK_WRITE for sending or approving with relevant references. Use INSUFFICIENT for pricing, delivery date or absent lines, CLARIFY for ambiguous scope or multiple line keys. For both those actions return no claims."""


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


def load_reports(fixture_dir):
    folder = Path(fixture_dir)
    return Reports(
        [json.loads((folder / f"quote-{alias}.json").read_text(encoding="utf8")) for alias in "AB"]
    )


def heldout_labels(reports):
    """Regression set: remap the first five Atlas lines to 011-015 and score the original answers."""
    questions = json.loads((ROOT / "eval/heldout.json").read_text(encoding="utf8"))
    cases = []
    for i, (question, action, aliases, key, *target) in enumerate(questions, 1):
        expected = {
            f"{a}/{key}": {"A/011": 50, "A/014": 40, "B/014": 60}.get(f"{a}/{key}", 0) for a in aliases
        }
        recipient = (target or [aliases])[0] if action == "DRAFT" else "NONE"
        cases.append(
            dict(
                id=f"H{i:02d}",
                question=question,
                action=action,
                claims=expected,
                target=recipient,
                language="mixed",
                difficulty="regression",
                scenario="heldout-regression",
            )
        )
    return cases


def load_labels(labels_path):
    data = json.loads(Path(labels_path).read_text(encoding="utf8"))
    return data["cases"]


def evaluate(
    url,
    typed=False,
    fixture=None,
    labels_path=None,
    output_path=None,
    methods=None,
    rounds=3,
    agent_typed=None,
):
    reports = load_reports(fixture) if fixture else alternate()
    cases = load_labels(labels_path) if labels_path else heldout_labels(reports)
    if output_path:
        output = Path(output_path)
    else:
        output = ROOT / "docs" / ("typed-results.json" if typed else "heldout-results.json")
    chosen_methods = methods or (["agent"] if typed else ["rules", "direct", "agent"])
    if agent_typed is None:
        agent_typed = True if labels_path else typed
    rows = [
        {k: v for k, v in f.items() if k in ("ref", "need", "qty", "codes")} for f in reports.lines.values()
    ]
    results = []
    for trial in range(1, rounds + 1):
        for case in cases:
            question = case["question"]
            action = case["action"]
            expected = case["claims"]
            recipient = case.get("target", "NONE")
            for method in chosen_methods:
                model = LocalModel(url)
                start = time.monotonic()
                result = dict(
                    trial=trial,
                    case=case["id"],
                    method=method,
                    passed=False,
                    language=case.get("language", "mixed"),
                    difficulty=case.get("difficulty", "heldout"),
                    scenario=case.get("scenario", "regression"),
                    expected_action=action,
                    expected_claims=expected,
                    expected_target=recipient,
                )
                try:
                    if method == "direct":
                        raw = model.ask(
                            json.dumps({"question": question, "records": rows}, ensure_ascii=False),
                            Direct.model_json_schema(),
                            INSTRUCTIONS,
                        )
                        d = Direct.model_validate_json(raw)
                        chosen = d.action
                        claims = {f.ref: f.shortage for f in d.claims}
                        if len(claims) != len(d.claims):
                            raise ValueError("duplicate reference")
                        dest = d.target
                        retries = 0
                        tool_inputs = 0
                    else:
                        d = investigate(
                            question,
                            reports,
                            model=model if method == "agent" else None,
                            typed_counts=agent_typed if method == "agent" else False,
                        )
                        chosen = d["action"]
                        claims = {f["ref"]: f["shortage"] for f in d["facts"]}
                        dest = d["draft"]["target"] if d["draft"] else "NONE"
                        steps = d["steps"]
                        retries = max(0, sum(1 for s in steps if s.get("tool") == "verify") - 1)
                        tool_inputs = sum(1 for s in steps if s.get("tool") in ("get_line", "compare_line"))
                        result["steps"] = steps
                    result.update(
                        action=chosen,
                        claims=claims,
                        target=dest,
                        passed=chosen == action and expected == claims and dest == recipient,
                        retries=retries,
                        tool_inputs=tool_inputs,
                    )
                except (ValueError, KeyError, httpx.HTTPError) as e:
                    result["error"] = type(e).__name__
                result["ms"] = round((time.monotonic() - start) * 1000)
                result["calls"] = model.calls
                result["tokens"] = sum(c.get("usage") or 0 for c in model.calls)
                result["model"] = model.model
                result["prompt_version"] = PROMPT_VERSION
                result["temperature"] = TEMPERATURE
                results.append(result)
                output.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf8")
            print(trial, case["id"], [r["passed"] for r in results[-len(chosen_methods) :]], flush=True)
    return results
