"""Generate third-party-style Orion REV-C quote fixtures for AutoForge P8 blind evaluation.

Run:
    uv run python eval/blind_orion/build_fixture.py
"""

from __future__ import annotations

import json
from pathlib import Path

OUT = Path(__file__).resolve().parent


def make_finding(
    key: str,
    maker: str,
    mpn: str,
    need: int,
    qty: int | None,
    *,
    quoted_mpn: str | None = None,
    packs: int | None = None,
    pcs_per_pack: int | None = None,
    rows: list[int] | None = None,
    status: str | None = None,
    codes: list[str] | None = None,
    source_file: str,
    bom_row: int,
) -> dict:
    shortage = None if qty is None else max(0, need - qty)
    if codes is None:
        if qty is None:
            codes = ["BOM_INVALID_PACKING"]
        elif shortage and shortage > 0:
            codes = ["BOM_QTY_SHORT"]
        else:
            codes = ["BOM_EXACT_MATCH", "BOM_QTY_OK"]
    if status is None:
        status = "PASS" if shortage == 0 and "BOM_QTY_OK" in codes else "FLAG"
    quote_rows = rows or [bom_row]
    quoted_rows = (
        [
            {"packs": str(packs), "pcs_per_pack": str(pcs_per_pack), "calculated": qty, "source_row": r}
            for r in quote_rows
        ]
        if packs is not None and pcs_per_pack is not None
        else [{"packs": "?", "pcs_per_pack": "?", "calculated": None, "source_row": r} for r in quote_rows]
    )
    return {
        "key": key,
        "status": status,
        "reason": "third-party-style Orion REV-C scenario",
        "rule_codes": codes,
        "can_approve": status != "PASS",
        "explanation": {
            "line_id": key,
            "maker_required": maker,
            "mpn_required": mpn,
            "maker_quoted": maker,
            "mpn_quoted": quoted_mpn or mpn,
            "need_pcs": need,
            "packs": packs,
            "pcs_per_pack": pcs_per_pack,
            "calculated_qty": qty,
            "shortage": shortage,
            "quoted_rows": quoted_rows,
            "split_summed": len(quote_rows) > 1,
            "approved_alternative": False,
            "exact_match": (quoted_mpn or mpn) == mpn,
            "source_file": source_file,
            "approved_by": None,
            "triggered_rules": [{"rule_code": c} for c in codes],
        },
        "source_ref": {"bom_row": bom_row, "quote_rows": quote_rows},
    }


def main() -> None:
    a_file = "PacificSemi_Orion_Q1.xlsx"
    b_file = "ShenzhenMicroTech_Orion_Q1.xlsx"

    findings_a = [
        make_finding(
            "101",
            "Yageo",
            "RC0603FR-0710KL",
            1000,
            700,
            packs=7,
            pcs_per_pack=100,
            source_file=a_file,
            bom_row=2,
        ),
        make_finding(
            "102",
            "Vishay",
            "0047-RES",
            500,
            500,
            quoted_mpn="47-RES",
            packs=5,
            pcs_per_pack=100,
            codes=["BOM_LEADING_ZERO_LOST", "BOM_QTY_OK"],
            status="CHECK",
            source_file=a_file,
            bom_row=3,
        ),
        make_finding(
            "103", "TDK", "C1608X7R1H104K", 400, 400, packs=4, pcs_per_pack=100, source_file=a_file, bom_row=4
        ),
        make_finding(
            "104",
            "Murata",
            "GRM188R71H104KA93D",
            1200,
            800,
            packs=8,
            pcs_per_pack=100,
            source_file=a_file,
            bom_row=5,
        ),
        make_finding(
            "105",
            "TI",
            "LM1117IMPX-3.3",
            300,
            210,
            packs=3,
            pcs_per_pack=70,
            rows=[6, 7],
            codes=["BOM_SPLIT_LINE_SUMMED", "BOM_QTY_SHORT"],
            source_file=a_file,
            bom_row=6,
        ),
        make_finding("106", "STMicro", "STM32G030K6T6", 200, None, source_file=a_file, bom_row=7),
        make_finding(
            "107",
            "Nexperia",
            "BAT54C",
            600,
            450,
            quoted_mpn="BAT54C-TR",
            packs=9,
            pcs_per_pack=50,
            codes=["BOM_UNAPPROVED_SUFFIX", "BOM_QTY_SHORT"],
            source_file=a_file,
            bom_row=8,
        ),
        make_finding(
            "108", "Onsemi", "2N7002LT1G", 500, 500, packs=10, pcs_per_pack=50, source_file=a_file, bom_row=9
        ),
        # Line 109 present in A, absent in B
        make_finding(
            "109", "Wurth", "74477110", 150, 100, packs=2, pcs_per_pack=50, source_file=a_file, bom_row=10
        ),
        make_finding(
            "110", "Molex", "53047-0410", 250, 200, packs=4, pcs_per_pack=50, source_file=a_file, bom_row=11
        ),
    ]

    findings_b = [
        make_finding(
            "101",
            "Yageo",
            "RC0603FR-0710KL",
            1000,
            1000,
            packs=2,
            pcs_per_pack=500,
            source_file=b_file,
            bom_row=2,
        ),
        make_finding(
            "102", "Vishay", "0047-RES", 500, 500, packs=5, pcs_per_pack=100, source_file=b_file, bom_row=3
        ),
        make_finding(
            "103", "TDK", "C1608X7R1H104K", 400, 280, packs=7, pcs_per_pack=40, source_file=b_file, bom_row=4
        ),
        make_finding(
            "104",
            "Murata",
            "GRM188R71H104KA93D",
            1200,
            950,
            packs=19,
            pcs_per_pack=50,
            source_file=b_file,
            bom_row=5,
        ),
        make_finding(
            "105", "TI", "LM1117IMPX-3.3", 300, 300, packs=6, pcs_per_pack=50, source_file=b_file, bom_row=6
        ),
        make_finding(
            "106",
            "STMicro",
            "STM32G030K6T6",
            200,
            160,
            packs=4,
            pcs_per_pack=40,
            source_file=b_file,
            bom_row=7,
        ),
        make_finding(
            "107", "Nexperia", "BAT54C", 600, 600, packs=6, pcs_per_pack=100, source_file=b_file, bom_row=8
        ),
        make_finding(
            "108", "Onsemi", "2N7002LT1G", 500, 420, packs=14, pcs_per_pack=30, source_file=b_file, bom_row=9
        ),
        # Line 109 omitted from B; line 110 present
        make_finding(
            "110", "Molex", "53047-0410", 250, 180, packs=9, pcs_per_pack=20, source_file=b_file, bom_row=11
        ),
    ]

    quote_a = {
        "project_code": "Orion",
        "bom_revision": "REV-C",
        "bom_revision_id": 12,
        "run_id": 9101,
        "quote_id": 601,
        "source_filename": a_file,
        "supplier_id": "PacificSemi Pte Ltd",
        "quote_revision": "PS-Q1",
        "findings": findings_a,
    }
    quote_b = {
        "project_code": "Orion",
        "bom_revision": "REV-C",
        "bom_revision_id": 12,
        "run_id": 9102,
        "quote_id": 602,
        "source_filename": b_file,
        "supplier_id": "Shenzhen MicroTech",
        "quote_revision": "SZ-Q1",
        "findings": findings_b,
    }

    (OUT / "quote-A.json").write_text(json.dumps(quote_a, indent=2) + "\n", encoding="utf-8")
    (OUT / "quote-B.json").write_text(json.dumps(quote_b, indent=2) + "\n", encoding="utf-8")
    print(f"Generated Orion REV-C fixtures in {OUT}")


if __name__ == "__main__":
    main()
