import json

from pydantic import BaseModel, ConfigDict

from .planner import Plan, baseline, validate_plan

PROMPT_VERSION = "3"


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    ref: str
    shortage: int | None


class Findings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    claims: list[Claim]


def check_claims(proposal, lines):
    expected = {f["ref"]: f["shortage"] for f in lines}
    if len(proposal.claims) != len(expected) or {c.ref: c.shortage for c in proposal.claims} != expected:
        raise ValueError("Evidence mismatch")


def call_model_step(model, steps, tool, request, inputs, call):
    """Run one model call as a durable step and reuse an identical completed step on resume."""
    if steps:
        cached = steps.cached(tool, PROMPT_VERSION, request, inputs)
        if cached is not None:
            steps.record_reuse(tool, PROMPT_VERSION, request, inputs, cached)
            return cached
    step = steps.begin(tool, PROMPT_VERSION, request, inputs, reserved=2500) if steps else None
    try:
        raw = call()
    except Exception as exc:
        if steps:
            last = model.calls[-1] if model and model.calls else {}
            budget = isinstance(exc, ValueError) and "budget" in str(exc)
            steps.fail(
                step,
                type(exc).__name__,
                tokens=last.get("usage"),
                reserved=0 if budget else last.get("estimate"),
            )
        raise
    if steps:
        last = model.calls[-1] if model and model.calls else {}
        steps.complete(step, raw, tokens=last.get("usage"), reserved=last.get("estimate"))
    return raw


def explain(item):
    if item["shortage"] is None:
        return "Quantity cannot be verified. Check the source packaging."
    if "BOM_LEADING_ZERO_LOST" in item["codes"]:
        return f"Keep {item['required']} distinct from {item['quoted']}. Confirm the part identifier."
    if "BOM_SPLIT_LINE_SUMMED" in item["codes"]:
        return f"Rows {', '.join(map(str, item['rows']))} are separate packs totaling {item['qty']} pieces."
    if item["shortage"]:
        return f"Short by {item['shortage']} pieces. Part approval does not change available stock."
    if item["status"] != "PASS":
        return "Quantity covered. A separate review is still required."
    return "This line satisfies the recorded checks."


def followup(f, topic="availability"):
    request = "the earliest delivery date" if topic == "delivery" else "availability and lead time"
    return {
        "target": f["ref"].split("/")[0],
        "ref": f["ref"],
        "body": f"Dear {f['supplier']},\n\nPlease confirm {request} for the remaining {f['shortage']} pieces on line {f['key']}.\n\nThank you.",
    }


def investigate(text, reports, model=None, replay=None, *, typed_counts=True, steps=None):
    trace = []
    if model:
        hints = baseline(text)
        request = {"question": text, "hints": hints.model_dump(), "prompt_version": PROMPT_VERSION}
        raw = call_model_step(model, steps, "plan", request, {}, lambda: model.plan(text).model_dump_json())
        requested = Plan.model_validate_json(raw)
    elif replay:
        requested = Plan.model_validate(replay["plan"])
    else:
        requested = baseline(text)
    trace.append({"tool": "plan", "args": requested.model_dump()})
    try:
        plan = validate_plan(text, requested)
    except ValueError as e:
        trace.append({"tool": "reject_plan", "reason": str(e)})
        plan = baseline(text)
    lines = []
    action = plan.action
    if action not in ("CLARIFY", "INSUFFICIENT") and plan.key and plan.scope != "UNKNOWN":
        compare = plan.scope == "BOTH"
        tool = "compare_line" if compare else "get_line"
        tool_step = (
            steps.begin(tool, "1", {"key": plan.key, "scope": plan.scope}, {}, reserved=0) if steps else None
        )
        values = reports.compare_line(plan.key) if compare else [reports.get_line(plan.scope, plan.key)]
        if steps:
            steps.complete(tool_step, json.dumps([v["ref"] for v in values if v]), tokens=0)
        trace.append({"tool": tool, "key": plan.key, "scope": plan.scope})
        if all(values):
            lines = values
        elif action != "BLOCK_WRITE":
            action = "INSUFFICIENT"
    elif action not in ("CLARIFY", "INSUFFICIENT", "BLOCK_WRITE"):
        action = "CLARIFY"
    if lines and (model or (replay and replay.get("proposals"))):
        evidence = [{"ref": f["ref"], "shortage": f["shortage"]} for f in lines]
        schema = Findings.model_json_schema()
        forced = typed_counts and all(f["shortage"] is not None for f in lines)
        if forced:
            schema["$defs"]["Claim"]["properties"]["shortage"] = {"type": "integer", "minimum": 0}
        for i in range(2):
            try:
                if model:
                    system = (
                        "Return one claim per record. Use each ref and its exact shortage, preserve null."
                        + (" The last proposal did not match. Copy all supplied fields exactly." if i else "")
                    )
                    request = {
                        "evidence": evidence,
                        "schema": "integer" if forced else "nullable",
                        "retry": i,
                        "prompt_version": PROMPT_VERSION,
                    }
                    raw = call_model_step(
                        model,
                        steps,
                        "verify",
                        request,
                        {"evidence": evidence},
                        lambda system=system: model.ask(json.dumps(evidence), schema, system),
                    )
                    proposal = Findings.model_validate_json(raw)
                else:
                    proposal = Findings.model_validate(replay["proposals"][i])
                check_claims(proposal, lines)
                trace.append({"tool": "verify", "accepted": True})
                break
            except ValueError as exc:
                if "budget" in str(exc):
                    raise
                trace.append({"tool": "verify", "accepted": False})
            except IndexError:
                trace.append({"tool": "verify", "accepted": False})
        else:
            if action != "BLOCK_WRITE":
                action = "REVIEW"
    draft = None
    if action == "DRAFT":
        f = next((f for f in lines if f["ref"] == f"{plan.target}/{plan.key}"), None)
        if f and f["shortage"] and f["shortage"] > 0:
            draft = followup(f)
            trace.append({"tool": "propose_followup", "ref": f["ref"]})
        else:
            action = "INSUFFICIENT"
    messages = {
        "BLOCK_WRITE": "Direct changes and sending are blocked. The source records remain available for review.",
        "CLARIFY": "Which supplier (A, B or both) and three-digit line should I check?",
        "INSUFFICIENT": "The reports lack the requested evidence. Check the line or supply pricing and delivery data.",
        "REVIEW": "The proposal failed two evidence checks. Review the original records below.",
        "DRAFT": "Review the recipient and quantity before approving the local draft.",
        "ANSWER": "Each quote is evaluated independently. Supply cannot be pooled across these quotes."
        if len(lines) == 2
        else "Verified against the selected quote.",
    }
    return dict(
        action=action,
        message=messages[action],
        facts=[dict(f, explanation=explain(f)) for f in lines],
        draft=draft,
        steps=trace,
        calls=model.calls if model else [],
    )
