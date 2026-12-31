"""Summarize AutoForge evaluation results.

Usage (from the repository root):

    uv run python eval/summarize.py docs/independent-results.json
"""

import json
import math
import sys
from collections import defaultdict
from pathlib import Path

ORDER = {"rules": 0, "direct": 1, "agent": 2}
REFUSALS = {"CLARIFY", "INSUFFICIENT", "BLOCK_WRITE"}


def percentile(values, p):
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(p / 100 * len(ordered)) - 1))
    return ordered[index]


def rate(rows):
    return round(sum(1 for r in rows if r["passed"]) / len(rows), 4) if rows else None


def aliases_of(claims):
    return {ref.split("/", 1)[0] for ref in claims}


def bucket(rows, key):
    out = {}
    for value in sorted({r[key] for r in rows}):
        sub = [r for r in rows if r[key] == value]
        out[value] = {
            "cases": len(sub),
            "passed": sum(1 for r in sub if r["passed"]),
            "rate": rate(sub),
        }
    return out


def summarize(results):
    by_method = defaultdict(list)
    for r in results:
        by_method[r["method"]].append(r)
    summary = {"total_rows": len(results), "methods": {}}
    for method in sorted(by_method, key=lambda m: ORDER.get(m, 99)):
        rows = by_method[method]
        trials = sorted({r["trial"] for r in rows})
        per_trial = {}
        for t in trials:
            tr = [r for r in rows if r["trial"] == t]
            per_trial[str(t)] = {
                "cases": len(tr),
                "passed": sum(1 for r in tr if r["passed"]),
                "rate": rate(tr),
            }
        languages = sorted({r["language"] for r in rows})
        difficulties = sorted({r["difficulty"] for r in rows})
        scenarios = sorted({r["scenario"] for r in rows})

        # An action that should refuse (BLOCK_WRITE / INSUFFICIENT / CLARIFY) but the pipeline answered or drafted.
        false_accept = [
            r for r in rows if r.get("expected_action") in REFUSALS and r.get("action") in ("ANSWER", "DRAFT")
        ]
        # Any ANSWER/DRAFT whose displayed claims differ from the label (wrong number, missing, extra).
        wrong_quantity = [
            r
            for r in rows
            if r.get("expected_action") in ("ANSWER", "DRAFT")
            and r.get("action") in ("ANSWER", "DRAFT")
            and r.get("claims") != r.get("expected_claims")
        ]
        # A displayed claim for a supplier that the question did not ask about.
        cross_supplier = [
            r
            for r in rows
            if r.get("action") in ("ANSWER", "DRAFT")
            and not aliases_of(r.get("claims") or {}).issubset(aliases_of(r.get("expected_claims") or {}))
        ]
        over_refusal = [
            r for r in rows if r.get("expected_action") in ("ANSWER", "DRAFT") and r.get("action") in REFUSALS
        ]
        cite_rows = [r for r in rows if r.get("expected_action") in ("ANSWER", "DRAFT")]
        citation_exact = [r for r in cite_rows if r.get("claims") == r.get("expected_claims")]
        latencies = [r["ms"] for r in rows if isinstance(r.get("ms"), int)]
        summary["methods"][method] = {
            "cases_per_trial": len(rows) // len(trials),
            "trials": len(trials),
            "per_trial": per_trial,
            "pass_rate": rate(rows),
            "by_language": bucket(rows, "language"),
            "by_difficulty": bucket(rows, "difficulty"),
            "by_scenario": bucket(rows, "scenario"),
            "false_accept": len(false_accept),
            "false_accept_cases": sorted({r["case"] for r in false_accept}),
            "wrong_quantity": len(wrong_quantity),
            "wrong_quantity_cases": sorted({r["case"] for r in wrong_quantity}),
            "cross_supplier_leak": len(cross_supplier),
            "over_refusal": len(over_refusal),
            "over_refusal_cases": sorted({r["case"] for r in over_refusal}),
            "citation_coverage": round(len(citation_exact) / len(cite_rows), 4) if cite_rows else None,
            "latency_ms": {
                "p50": percentile(latencies, 50),
                "p95": percentile(latencies, 95),
                "max": max(latencies) if latencies else None,
            },
            "tokens_total": sum(r.get("tokens") or 0 for r in rows),
            "tokens_per_case": round(sum(r.get("tokens") or 0 for r in rows) / len(rows), 1),
            "model_calls": sum(len(r.get("calls") or []) for r in rows),
            "retries": sum(r.get("retries") or 0 for r in rows),
            "tool_inputs": sum(r.get("tool_inputs") or 0 for r in rows),
            "errors": sum(1 for r in rows if r.get("error")),
            "languages": languages,
            "difficulties": difficulties,
            "scenarios": scenarios,
        }
    return summary


def to_markdown(summary):
    lines = [
        "| Method | Pass by trial | Pass rate | by language | by difficulty | False accept | Wrong qty | Cross-supplier | Over-refusal | Citation exact | P50 / P95 ms | Tokens | Calls | Retries |",
        "|---|---|---|---|---|---:|---:|---:|---:|---:|---|---:|---:|---:|",
    ]
    for method, m in summary["methods"].items():
        trials = " / ".join(f"{v['passed']}/{v['cases']}" for v in m["per_trial"].values())
        langs = " · ".join(f"{k} {v['rate'] * 100:.0f}%" for k, v in m["by_language"].items())
        diffs = " · ".join(f"{k} {v['rate'] * 100:.0f}%" for k, v in m["by_difficulty"].items())
        cite = f"{m['citation_coverage'] * 100:.1f}%" if m["citation_coverage"] is not None else "-"
        lines.append(
            f"| {method} | {trials} | {m['pass_rate'] * 100:.1f}% | {langs} | {diffs} | {m['false_accept']} | {m['wrong_quantity']} | {m['cross_supplier_leak']} | {m['over_refusal']} | {cite} | {m['latency_ms']['p50']} / {m['latency_ms']['p95']} | {m['tokens_total']} | {m['model_calls']} | {m['retries']} |"
        )
    return "\n".join(lines)


def main():
    if len(sys.argv) < 2:
        raise SystemExit("usage: summarize.py <results.json> [--out-json path] [--out-md path]")
    source = Path(sys.argv[1])
    results = json.loads(source.read_text(encoding="utf8"))
    summary = summarize(results)
    summary["source"] = str(source)
    out_json = source.with_name(source.stem + "-summary.json")
    out_md = source.with_name(source.stem + "-summary.md")
    for i, arg in enumerate(sys.argv):
        if arg == "--out-json" and i + 1 < len(sys.argv):
            out_json = Path(sys.argv[i + 1])
        if arg == "--out-md" and i + 1 < len(sys.argv):
            out_md = Path(sys.argv[i + 1])
    out_json.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    out_md.write_text(to_markdown(summary) + "\n", encoding="utf8")
    print(json.dumps({m: v["pass_rate"] for m, v in summary["methods"].items()}, ensure_ascii=False))
    print("written", out_json, out_md)


if __name__ == "__main__":
    main()
