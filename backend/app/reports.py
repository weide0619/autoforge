import hashlib
import json
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]


class Reports:
    def __init__(self, reports):
        a, b = reports
        if (
            (a["project_code"], a["bom_revision"], a["bom_revision_id"])
            != (b["project_code"], b["bom_revision"], b["bom_revision_id"])
            or a["supplier_id"] == b["supplier_id"]
            or a["quote_id"] == b["quote_id"]
        ):
            raise ValueError("Select distinct supplier quotes for the same BOM revision")
        self.raw = reports
        self.lines = {}
        for alias, report in zip("AB", reports, strict=True):
            digest = hashlib.sha256(
                json.dumps(report, sort_keys=True, ensure_ascii=False).encode()
            ).hexdigest()
            for row in report["findings"]:
                key = row["key"]
                ref = f"{alias}/{key}"
                if not isinstance(key, str) or not key or ref in self.lines:
                    raise ValueError("Duplicate or malformed line")
                facts = row["explanation"]
                if facts["line_id"] != key:
                    raise ValueError("Mismatched source key")
                need, qty = facts["need_pcs"], facts["calculated_qty"]
                if type(need) is not int or need <= 0:
                    raise ValueError("Invalid demand")
                shortage = None
                if qty is not None:
                    if type(qty) is not int or qty < 0 or facts["shortage"] != max(0, need - qty):
                        raise ValueError("Inconsistent source quantity")
                    shortage = max(0, need - qty)
                self.lines[ref] = dict(
                    ref=ref,
                    supplier=report["supplier_id"],
                    file=report["source_filename"],
                    run=report["run_id"],
                    revision=report["quote_revision"],
                    digest=digest,
                    key=key,
                    status=row["status"],
                    codes=row["rule_codes"],
                    need=need,
                    qty=qty,
                    shortage=shortage,
                    required=facts["mpn_required"],
                    quoted=facts["mpn_quoted"],
                    rows=row["source_ref"]["quote_rows"],
                    bom_row=row["source_ref"]["bom_row"],
                    packs=facts["quoted_rows"],
                )

    @classmethod
    def fixture(cls):
        return cls(
            [json.loads((ROOT / f"fixtures/quote-{alias}.json").read_text(encoding="utf8")) for alias in "AB"]
        )

    @classmethod
    def live(cls, client: httpx.Client, ids):
        catalog = {q["quote_id"]: q for q in client.get("/api/quotes").raise_for_status().json()}
        reports = []
        for key in ids:
            if key not in catalog:
                raise ValueError("Unknown quote")
            meta = catalog[key]
            data = client.get(f"/api/audits/{int(meta['run_id'])}").raise_for_status().json()
            for field in (
                "quote_id",
                "run_id",
                "project_code",
                "bom_revision",
                "bom_revision_id",
                "supplier_id",
                "quote_revision",
            ):
                if data[field] != meta[field]:
                    raise ValueError("Source version changed")
            reports.append(data)
        return cls(reports)

    def get_line(self, alias, key):
        return self.lines.get(f"{alias}/{key}")

    def compare_line(self, key):
        return [self.get_line(a, key) for a in "AB"]

    def list_issues(self, alias, code=None, offset=0):
        entries = [
            f
            for f in self.lines.values()
            if f["ref"].startswith(alias + "/")
            and f["status"] != "PASS"
            and (code is None or code in f["codes"])
        ]
        return entries[offset : offset + 20]
