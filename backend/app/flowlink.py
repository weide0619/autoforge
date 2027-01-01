import hashlib
import json
import re

import httpx

from .agent import followup
from .planner import baseline

SCHEMA_VERSION = "flowengine.receipt/v1"
BATCH_SCHEMA_VERSION = "flowengine.receipt/v2"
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
    "BATCH_SCHEMA_VERSION",
    "SCHEMA_VERSION",
    "ReceiptError",
    "batch_followup",
    "build_batch_envelope",
    "build_envelope",
    "canonical",
    "check_batch_draft",
    "fetch",
    "httpx",
    "input_digest",
    "report_digest",
    "verify",
    "verify_batch",
]


def _check_report_meta(envelope, reports, expected):
    metas = envelope.get("reports")
    if not isinstance(metas, list) or len(metas) != 2:
        raise ReceiptError("Receipt must reference two reports")
    by_supplier = {}
    for meta in metas:
        supplier = meta.get("supplier") if isinstance(meta, dict) else None
        if not isinstance(supplier, str) or supplier in by_supplier:
            raise ReceiptError("Receipt reports are malformed or duplicated")
        by_supplier[supplier] = meta
    if set(by_supplier) != {report["supplier_id"] for report in reports.raw}:
        raise ReceiptError("Receipt suppliers do not match the source reports")
    fields = ("project_code", "bom_revision", "bom_revision_id", "quote_id", "quote_revision")
    for report in reports.raw:
        meta = by_supplier[report["supplier_id"]]
        if (
            any(meta.get(field) != report[field] for field in fields)
            or meta.get("audit_run_id") != report["run_id"]
        ):
            raise ReceiptError("Receipt report metadata does not match the source report")
        if meta.get("digest") != report_digest(report):
            raise ReceiptError("Receipt report digest does not match the source report")
    return by_supplier


def _source_lines(reports, line_keys):
    """Map supplier -> key -> (need, shortage) from verified source reports."""
    out = {}
    for report in reports.raw:
        supplier = report["supplier_id"]
        findings = {}
        for finding in report["findings"]:
            key = finding.get("key")
            facts = finding.get("explanation", {})
            need, qty, shortage = facts.get("need_pcs"), facts.get("calculated_qty"), facts.get("shortage")
            if type(need) is not int or need <= 0:
                raise ReceiptError("Source demand is invalid")
            if qty is None:
                findings[key] = None
                continue
            if type(qty) is not int or qty < 0 or type(shortage) is not int or shortage != max(0, need - qty):
                raise ReceiptError("Source quantity is inconsistent")
            findings[key] = (need, shortage)
        out[supplier] = findings
    for supplier, findings in out.items():
        for key in line_keys:
            value = findings.get(key)
            if value is None:
                raise ReceiptError(f"Line {key} has no measurable quantity for {supplier}")
    return out


def verify_batch(envelope, reports):
    """Verify a flowengine.receipt/v2 multi-line, two-supplier envelope."""
    if not isinstance(envelope, dict) or envelope.get("schema_version") != BATCH_SCHEMA_VERSION:
        raise ReceiptError("Unsupported batch receipt schema")
    if envelope.get("state") != "SUCCEEDED" or envelope.get("source") != "bomguard-batch":
        raise ReceiptError("FlowEngine batch run has not succeeded")
    expected = input_digest(reports.raw)
    if envelope.get("input_digest") != expected:
        raise ReceiptError("Receipt input digest does not match the source snapshot")
    _check_report_meta(envelope, reports, expected)
    line_keys = envelope.get("line_keys")
    if (
        not isinstance(line_keys, list)
        or not 1 <= len(line_keys) <= 50
        or any(not isinstance(key, str) or not LINE_KEY.match(key) for key in line_keys)
        or line_keys != sorted(set(line_keys))
    ):
        raise ReceiptError("Receipt line keys are invalid")
    source = _source_lines(reports, line_keys)
    suppliers = sorted(source)
    lines = envelope.get("lines")
    if not isinstance(lines, list) or len(lines) != len(line_keys):
        raise ReceiptError("Receipt lines do not match line keys")
    normalized_lines = []
    line_by_key = {}
    for index, line in enumerate(lines):
        if not isinstance(line, dict) or line.get("key") != line_keys[index]:
            raise ReceiptError("Receipt lines are out of order or malformed")
        key, need, quotes = line.get("key"), line.get("need"), line.get("quotes")
        if type(need) is not int or need <= 0:
            raise ReceiptError("Receipt line demand is invalid")
        if not isinstance(quotes, list) or len(quotes) != 2:
            raise ReceiptError("Receipt line must list one quote per supplier")
        seen = {}
        for quote in quotes:
            supplier = quote.get("supplier") if isinstance(quote, dict) else None
            shortage = quote.get("shortage") if isinstance(quote, dict) else None
            if supplier not in suppliers or supplier in seen or type(shortage) is not int or shortage < 0:
                raise ReceiptError("Receipt line quotes mix or duplicate suppliers")
            seen[supplier] = shortage
        for supplier in suppliers:
            expected_line = source[supplier].get(key)
            if expected_line is None or expected_line != (need, seen[supplier]):
                raise ReceiptError("Receipt line does not match the source rows")
        sufficient = sorted(supplier for supplier in suppliers if seen[supplier] == 0)
        if line.get("individually_sufficient") != sufficient:
            raise ReceiptError("Receipt sufficiency does not match the shortages")
        normalized_quotes = [{"supplier": supplier, "shortage": seen[supplier]} for supplier in suppliers]
        item = {"key": key, "need": need, "quotes": normalized_quotes, "individually_sufficient": sufficient}
        normalized_lines.append(item)
        line_by_key[key] = item
    raw_suppliers = envelope.get("suppliers")
    if (
        not isinstance(raw_suppliers, list)
        or len(raw_suppliers) != 2
        or [item.get("supplier") if isinstance(item, dict) else None for item in raw_suppliers] != suppliers
    ):
        raise ReceiptError("Receipt supplier summaries do not match the source reports")
    normalized_suppliers = []
    for summary in raw_suppliers:
        supplier = summary["supplier"]
        summary_lines = summary.get("lines")
        if not isinstance(summary_lines, list) or len(summary_lines) != len(line_keys):
            raise ReceiptError("Receipt supplier lines do not match line keys")
        normalized = []
        for index, item in enumerate(summary_lines):
            key = line_keys[index]
            if not isinstance(item, dict) or item.get("key") != key:
                raise ReceiptError("Receipt supplier lines are out of order or malformed")
            need, shortage = item.get("need"), item.get("shortage")
            if type(need) is not int or type(shortage) is not int or shortage < 0:
                raise ReceiptError("Receipt supplier line is invalid")
            expected_quote = next(q for q in line_by_key[key]["quotes"] if q["supplier"] == supplier)
            if expected_quote["shortage"] != shortage or line_by_key[key]["need"] != need:
                raise ReceiptError("Receipt supplier line does not match the comparison")
            normalized.append({"key": key, "need": need, "shortage": shortage})
        total = summary.get("total_shortage")
        if type(total) is not int or total != sum(item["shortage"] for item in normalized):
            raise ReceiptError("Receipt supplier total does not match its lines")
        normalized_suppliers.append({"supplier": supplier, "lines": normalized, "total_shortage": total})
    return {
        "run_id": envelope.get("run_id"),
        "schema_version": BATCH_SCHEMA_VERSION,
        "source": "bomguard-batch",
        "input_digest": expected,
        "line_keys": list(line_keys),
        "lines": normalized_lines,
        "suppliers": normalized_suppliers,
    }


def build_batch_envelope(reports, run_id, line_keys=None):
    """Build a v2 envelope for tests and local fixtures, not for production calls."""
    raw = reports.raw
    if line_keys is None:
        candidates = set()
        for report in raw:
            for finding in report["findings"]:
                facts = finding.get("explanation", {})
                if facts.get("shortage") is not None and facts.get("shortage") > 0:
                    candidates.add(finding["key"])
        line_keys = sorted(candidates)
    line_keys = sorted(line_keys)
    source = _source_lines(reports, line_keys)
    suppliers = sorted(source)
    lines = []
    for key in line_keys:
        need = source[suppliers[0]][key][0]
        quotes = [{"supplier": supplier, "shortage": source[supplier][key][1]} for supplier in suppliers]
        lines.append(
            {
                "key": key,
                "need": need,
                "quotes": quotes,
                "individually_sufficient": [q["supplier"] for q in quotes if q["shortage"] == 0],
            }
        )
    summaries = []
    for supplier in suppliers:
        items = [
            {"key": key, "need": source[supplier][key][0], "shortage": source[supplier][key][1]}
            for key in line_keys
        ]
        summaries.append(
            {"supplier": supplier, "lines": items, "total_shortage": sum(i["shortage"] for i in items)}
        )
    return {
        "source": "bomguard-batch",
        "schema_version": BATCH_SCHEMA_VERSION,
        "run_id": run_id,
        "state": "SUCCEEDED",
        "input_digest": input_digest(raw),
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
            for r in raw
        ],
        "line_keys": line_keys,
        "lines": lines,
        "suppliers": summaries,
    }


def batch_followup(supplier_summary, topic="availability"):
    """Build one supplier's isolated multi-line draft; never include another supplier."""
    shortage_lines = [line for line in supplier_summary["lines"] if line["shortage"] > 0]
    if not shortage_lines:
        raise ReceiptError("No shortage for this supplier")
    request = "the earliest delivery date" if topic == "delivery" else "availability and lead time"
    rows = "\n".join(
        f"- Line {line['key']}: {line['shortage']} pieces (need {line['need']}, quoted {line['need'] - line['shortage']})"
        for line in shortage_lines
    )
    body = (
        f"Dear {supplier_summary['supplier']},\n\n"
        f"Please confirm {request} for the following remaining quantities:\n\n{rows}\n\nThank you."
    )
    return {
        "supplier": supplier_summary["supplier"],
        "lines": [dict(line) for line in shortage_lines],
        "total_shortage": sum(line["shortage"] for line in shortage_lines),
        "body": body,
    }


def check_batch_draft(content, supplier_summary):
    """A stored draft must equal one of the two deterministic variants for this supplier."""
    if content not in (batch_followup(supplier_summary), batch_followup(supplier_summary, "delivery")):
        raise ReceiptError("Draft does not match this supplier's verified lines")
