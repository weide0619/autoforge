import hashlib
import json
import re

import httpx

from .agent import followup
from .planner import baseline

SCHEMA_VERSION = "flowengine.receipt/v1"
RUN_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
LINE_KEY = re.compile(r"^[0-9]{3}$")


def canonical(value):
    """Compact UTF-8 JSON with sorted keys; FlowEngine's receipt.Canonical matches these bytes."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def report_digest(report):
    return "sha256:" + hashlib.sha256(canonical(report).encode("utf-8")).hexdigest()


def input_digest(reports):
    return "sha256:" + hashlib.sha256(canonical({"reports": reports}).encode("utf-8")).hexdigest()


class ReceiptError(ValueError):
    """The FlowEngine receipt is missing, stale or inconsistent with the source snapshot."""


def fetch(client, run_id):
    if not isinstance(run_id, str) or not RUN_ID.match(run_id):
        raise ReceiptError("Invalid FlowEngine run id")
    response = client.get(f"/v1/runs/{run_id}/receipt")
    if response.status_code == 409:
        raise ReceiptError("FlowEngine run has not succeeded")
    if response.status_code == 404:
        raise ReceiptError("Unknown FlowEngine run")
    response.raise_for_status()
    return response.json()


def verify(envelope, reports):
    """Check a receipt envelope against the snapshot reports. Returns the verified summary."""
    if not isinstance(envelope, dict) or envelope.get("schema_version") != SCHEMA_VERSION:
        raise ReceiptError("Unsupported receipt schema")
    if envelope.get("state") != "SUCCEEDED":
        raise ReceiptError("FlowEngine run has not succeeded")
    raw = reports.raw
    expected = input_digest(raw)
    if envelope.get("input_digest") != expected:
        raise ReceiptError("Receipt input digest does not match the source snapshot")
    metas = envelope.get("reports")
    if not isinstance(metas, list) or len(metas) != 2:
        raise ReceiptError("Receipt must reference two reports")
    by_supplier = {}
    for meta in metas:
        supplier = meta.get("supplier") if isinstance(meta, dict) else None
        if not isinstance(supplier, str) or supplier in by_supplier:
            raise ReceiptError("Receipt reports are malformed or duplicated")
        by_supplier[supplier] = meta
    if set(by_supplier) != {report["supplier_id"] for report in raw}:
        raise ReceiptError("Receipt suppliers do not match the source reports")
    fields = ("project_code", "bom_revision", "bom_revision_id", "quote_id", "quote_revision")
    for report in raw:
        meta = by_supplier[report["supplier_id"]]
        if (
            any(meta.get(field) != report[field] for field in fields)
            or meta.get("audit_run_id") != report["run_id"]
        ):
            raise ReceiptError("Receipt report metadata does not match the source report")
        if meta.get("digest") != report_digest(report):
            raise ReceiptError("Receipt report digest does not match the source report")
    summary = verify_summary(envelope, reports, expected)
    sufficient = [q["supplier"] for q in summary["quotes"] if not q["shortage"]]
    if envelope.get("individually_sufficient") != sufficient:
        raise ReceiptError("Receipt sufficiency does not match the shortages")
    return summary


def verify_summary(envelope, reports, expected):
    line_key = envelope.get("line_key")
    if not isinstance(line_key, str) or not LINE_KEY.match(line_key):
        raise ReceiptError("Receipt line key is invalid")
    quotes = envelope.get("quotes")
    if not isinstance(quotes, list) or len(quotes) != 2:
        raise ReceiptError("Receipt must list one quote per supplier")
    suppliers = {r["supplier_id"] for r in reports.raw}
    seen = {}
    for quote in quotes:
        supplier = quote.get("supplier") if isinstance(quote, dict) else None
        shortage = quote.get("shortage") if isinstance(quote, dict) else None
        if not isinstance(supplier, str) or supplier not in suppliers or supplier in seen:
            raise ReceiptError("Receipt quotes mix or duplicate suppliers")
        if type(shortage) is not int or shortage < 0:
            raise ReceiptError("Receipt shortage is invalid")
        seen[supplier] = shortage
    for report in reports.raw:
        finding = next((f for f in report["findings"] if f["key"] == line_key), None)
        if finding is None:
            raise ReceiptError("Receipt line is missing from a source report")
        need, qty = finding["explanation"]["need_pcs"], finding["explanation"]["calculated_qty"]
        if qty is None:
            raise ReceiptError("Receipt line quantity cannot be verified")
        if seen[report["supplier_id"]] != max(0, need - qty):
            raise ReceiptError("Receipt shortage does not match the source rows")
    return {
        "run_id": envelope.get("run_id"),
        "schema_version": SCHEMA_VERSION,
        "input_digest": expected,
        "line_key": line_key,
        "quotes": [{"supplier": supplier, "shortage": seen[supplier]} for supplier in sorted(seen)],
    }


def check_scope(flow, reports, question, draft=None):
    plan = baseline(question)
    key = flow["line_key"]
    names = re.findall(r"(?:supplier|供应商|pembekal)\s*([a-z]+)", question, re.I)
    if (
        plan.action != "DRAFT"
        or plan.scope != plan.target
        or plan.key != key
        or re.findall(r"\d+", question) != [key]
        or any(name.upper() != plan.target for name in names)
    ):
        raise ReceiptError("Specify one supplier and the exact receipt line")
    line = reports.lines[f"{plan.target}/{key}"]
    if (
        names
        and line["supplier"] in ("Supplier A", "Supplier B")
        and line["supplier"] != f"Supplier {plan.target}"
    ):
        raise ReceiptError("Use the quote alias for the selected recipient")
    if not line["shortage"]:
        raise ReceiptError("No shortage for this supplier")
    if draft is not None and draft not in (followup(line), followup(line, "delivery")):
        raise ReceiptError("Draft does not match the verified receipt")


def build_envelope(reports, run_id, line_key="004"):
    """Build the envelope FlowEngine returns. Used by tests and local fixtures, not by the API."""
    quotes = []
    for report in reports.raw:
        finding = next((f for f in report["findings"] if f["key"] == line_key), None)
        if finding is None:
            raise ReceiptError("Receipt line is missing from a source report")
        need, qty = finding["explanation"]["need_pcs"], finding["explanation"]["calculated_qty"]
        quotes.append({"supplier": report["supplier_id"], "shortage": max(0, need - qty)})
    quotes.sort(key=lambda q: q["supplier"])
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "state": "SUCCEEDED",
        "input_digest": input_digest(reports.raw),
        "reports": [
            {
                "supplier": r["supplier_id"],
                "project_code": r["project_code"],
                "bom_revision": r["bom_revision"],
                "bom_revision_id": r["bom_revision_id"],
                "quote_id": r["quote_id"],
                "audit_run_id": r["run_id"],
                "quote_revision": r["quote_revision"],
                "digest": report_digest(r),
            }
            for r in reports.raw
        ],
        "line_key": line_key,
        "quotes": quotes,
        "individually_sufficient": [q["supplier"] for q in quotes if q["shortage"] == 0],
    }


__all__ = [
    "SCHEMA_VERSION",
    "ReceiptError",
    "build_envelope",
    "canonical",
    "fetch",
    "httpx",
    "input_digest",
    "report_digest",
    "verify",
]
