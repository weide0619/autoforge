"""Build an independent synthetic quote pair for AutoForge evaluation.

The pair does not reuse the bundled Atlas REV-B lines: different project, BOM
revision, part numbers, quantities, keys and supplier identities. Run from the
repository root:

    python eval/independent/build_fixture.py

Outputs eval/independent/quote-A.json and quote-B.json.
"""

import json
from pathlib import Path

OUT = Path(__file__).resolve().parent

MAKERS = {
    "021": ("Renesas", "R5F100LEA"),
    "022": ("Microchip", "PIC16F1938-I/SO"),
    "023": ("NXP", "LPC11U35FHI33"),
    "024": ("ON Semi", "NCV33272ADR2G"),
    "025": ("Vishay", "CRCW060310K0FKEA"),
    "026": ("Murata", "GRM31CR71H225KA88L"),
    "027": ("TDK", "C1608X7R1E104K080AA"),
    "028": ("Yageo", "RC0603FR-0710KL"),
    "029": ("Analog Devices", "ADXL345BCCZ"),
    "030": ("Bourns", "0042-SMD"),
    "031": ("Infineon", "IPD90N04S4-04"),
    "032": ("STMicro", "L7805CD2T"),
    "033": ("TE Connectivity", "1-2199298-2"),
    "034": ("TI", "LM358DR"),
    "035": ("Diodes Inc", "BAT54S-7-F"),
    "036": ("Wurth", "744043680"),
    "037": ("Amphenol", "10118193-0001LF"),
    "038": ("Kemet", "C0805C104K5RACTU"),
    "039": ("Littelfuse", "0466002.NR"),
    "040": ("Molex", "0532610474"),
    "041": ("Nexperia", "74LVC1G14GW"),
    "042": ("Abracon", "ABM8G-12.000MHZ-18-D2Y-T"),
    "043": ("Skyworks", "SKY13330-361LF"),
    "044": ("Maxim", "MAX3485ESA+"),
    "045": ("Panasonic", "ERJ-3EKF1002V"),
    "046": ("Omron", "G6K-2F-Y-DC5"),
    "047": ("Bourns", "CR0603-FX-1001ELF"),
    "048": ("Rohm", "BD33IA5WEFJ"),
}

# key -> (A spec, B spec); spec: (need, qty, ppp, codes, status, overrides)
# ppp = pieces per pack (None for split or unknown). qty None means unknown.
SPECS = {
    "021": ((300, 180, 10, ["BOM_QTY_SHORT"], "FLAG", {}), (300, 270, 10, ["BOM_QTY_SHORT"], "FLAG", {})),
    "022": (
        (250, 250, 10, ["BOM_EXACT_MATCH", "BOM_QTY_OK"], "PASS", {}),
        (250, 250, 10, ["BOM_EXACT_MATCH", "BOM_QTY_OK"], "PASS", {}),
    ),
    "023": (
        (90, 60, 10, ["BOM_QTY_SHORT"], "FLAG", {}),
        (90, 90, 10, ["BOM_EXACT_MATCH", "BOM_QTY_OK"], "PASS", {}),
    ),
    "024": ((160, 100, 10, ["BOM_QTY_SHORT"], "FLAG", {}), (160, 100, 10, ["BOM_QTY_SHORT"], "FLAG", {})),
    "025": (
        (240, 205, None, ["BOM_SPLIT_LINE_SUMMED", "BOM_QTY_SHORT"], "FLAG", {"rows": [(5, 25), (4, 20)]}),
        (
            240,
            240,
            None,
            ["BOM_SPLIT_LINE_SUMMED", "BOM_EXACT_MATCH", "BOM_QTY_OK"],
            "PASS",
            {"rows": [(3, 40), (6, 20)], "exact": True},
        ),
    ),
    "026": (
        (120, 90, 10, ["BOM_QTY_SHORT"], "FLAG", {}),
        (120, 150, 25, ["BOM_EXACT_MATCH", "BOM_QTY_OK"], "PASS", {}),
    ),
    "027": ((200, 200, 10, ["BOM_EXACT_MATCH", "BOM_QTY_OK"], "PASS", {}), None),
    "028": (None, (150, 120, 10, ["BOM_QTY_SHORT"], "FLAG", {})),
    "029": (
        (80, 50, 10, ["BOM_UNAPPROVED_SUFFIX", "BOM_QTY_SHORT"], "FLAG", {"quoted": "ADXL345BCCZ-RL"}),
        (
            80,
            80,
            10,
            ["BOM_APPROVED_ALT", "BOM_QTY_OK"],
            "PASS",
            {"quoted": "ADXL345BCCZ-RL", "approved": True, "approved_by": "ENG-2"},
        ),
    ),
    "030": (
        (60, 60, 10, ["BOM_LEADING_ZERO_LOST"], "FLAG", {"required": "0042", "quoted": "42"}),
        (60, 60, 10, ["BOM_LEADING_ZERO_LOST"], "FLAG", {"required": "0042", "quoted": "42"}),
    ),
    "031": (
        (110, None, None, ["BOM_INVALID_PACKING"], "FLAG", {}),
        (110, 110, 10, ["BOM_EXACT_MATCH", "BOM_QTY_OK"], "PASS", {}),
    ),
    "032": (
        (100, 100, 10, ["BOM_EXACT_MATCH", "BOM_QTY_OK"], "PASS", {}),
        (100, None, None, ["BOM_INVALID_PACKING"], "FLAG", {}),
    ),
    "033": ((500, 375, 25, ["BOM_QTY_SHORT"], "FLAG", {}), (500, 475, 25, ["BOM_QTY_SHORT"], "FLAG", {})),
    "034": (
        (70, 70, 10, ["BOM_EXACT_MATCH", "BOM_QTY_OK"], "PASS", {"quoted": "lm358dr", "exact": True}),
        (70, 50, 10, ["BOM_QTY_SHORT"], "FLAG", {}),
    ),
    "035": (
        (320, 300, 25, ["BOM_QTY_SHORT"], "FLAG", {}),
        (320, 320, 10, ["BOM_EXACT_MATCH", "BOM_QTY_OK"], "PASS", {}),
    ),
    "036": (
        (45, 30, 5, ["BOM_QTY_SHORT"], "FLAG", {}),
        (45, 45, 5, ["BOM_EXACT_MATCH", "BOM_QTY_OK"], "PASS", {}),
    ),
    "037": (
        (600, 600, 10, ["BOM_EXACT_MATCH", "BOM_QTY_OK"], "PASS", {}),
        (600, 600, 10, ["BOM_EXACT_MATCH", "BOM_QTY_OK"], "PASS", {}),
    ),
    "038": ((130, 120, 10, ["BOM_QTY_SHORT"], "FLAG", {}), (130, 120, 10, ["BOM_QTY_SHORT"], "FLAG", {})),
    "039": (
        (210, 150, 10, ["BOM_QTY_SHORT"], "FLAG", {}),
        (210, 210, 10, ["BOM_EXACT_MATCH", "BOM_QTY_OK"], "PASS", {}),
    ),
    "040": (
        (95, 75, 5, ["BOM_QTY_SHORT"], "FLAG", {}),
        (95, 95, 5, ["BOM_EXACT_MATCH", "BOM_QTY_OK"], "PASS", {}),
    ),
    "041": (
        (360, 300, 10, ["BOM_QTY_SHORT"], "FLAG", {}),
        (360, 360, 10, ["BOM_EXACT_MATCH", "BOM_QTY_OK"], "PASS", {}),
    ),
    "042": (
        (55, 55, 5, ["BOM_EXACT_MATCH", "BOM_QTY_OK"], "PASS", {}),
        (55, 40, 5, ["BOM_QTY_SHORT"], "FLAG", {}),
    ),
    "043": (
        (140, 140, 10, ["BOM_EXACT_MATCH", "BOM_QTY_OK"], "PASS", {}),
        (140, 110, 10, ["BOM_QTY_SHORT"], "FLAG", {}),
    ),
    "044": (
        (75, 60, 5, ["BOM_QTY_SHORT"], "FLAG", {}),
        (75, 75, 5, ["BOM_EXACT_MATCH", "BOM_QTY_OK"], "PASS", {}),
    ),
    "045": (
        (260, 200, 10, ["BOM_QTY_SHORT"], "FLAG", {}),
        (260, 260, 10, ["BOM_EXACT_MATCH", "BOM_QTY_OK"], "PASS", {}),
    ),
    "046": (
        (40, 40, 10, ["BOM_EXACT_MATCH", "BOM_QTY_OK"], "PASS", {}),
        (40, 40, 10, ["BOM_EXACT_MATCH", "BOM_QTY_OK"], "PASS", {}),
    ),
    "047": (
        (180, 135, 5, ["BOM_QTY_SHORT"], "FLAG", {}),
        (180, 180, 10, ["BOM_EXACT_MATCH", "BOM_QTY_OK"], "PASS", {}),
    ),
    "048": (
        (50, 30, 10, ["BOM_QTY_SHORT"], "FLAG", {}),
        (50, 50, 10, ["BOM_EXACT_MATCH", "BOM_QTY_OK"], "PASS", {}),
    ),
}


def finding(key, spec, alias, source_file, row_no):
    need, qty, ppp, codes, status, extra = spec
    maker, mpn = MAKERS[key]
    required = extra.get("required", mpn)
    quoted = extra.get("quoted", mpn)
    shortage = None if qty is None else max(0, need - qty)
    if extra.get("rows"):
        rows = []
        for index, (packs, per_pack) in enumerate(extra["rows"]):
            rows.append(
                {
                    "packs": str(packs),
                    "pcs_per_pack": str(per_pack),
                    "calculated": packs * per_pack,
                    "source_row": row_no + index,
                }
            )
        packs, per_pack = None, None
        quote_rows = [row_no + i for i in range(len(extra["rows"]))]
        split = True
    elif qty is None:
        rows = [{"packs": "n/a", "pcs_per_pack": "n/a", "calculated": None, "source_row": row_no}]
        packs, per_pack = None, None
        quote_rows = [row_no]
        split = False
    else:
        packs = qty // ppp
        per_pack = ppp
        rows = [{"packs": str(packs), "pcs_per_pack": str(per_pack), "calculated": qty, "source_row": row_no}]
        quote_rows = [row_no]
        split = False
    return {
        "key": key,
        "status": status,
        "reason": "synthetic scenario",
        "rule_codes": codes,
        "can_approve": status != "PASS",
        "explanation": {
            "line_id": key,
            "maker_required": maker,
            "mpn_required": required,
            "maker_quoted": maker,
            "mpn_quoted": quoted,
            "need_pcs": need,
            "packs": packs,
            "pcs_per_pack": per_pack,
            "calculated_qty": qty,
            "shortage": shortage,
            "quoted_rows": rows,
            "split_summed": split,
            "approved_alternative": extra.get("approved", False),
            "exact_match": extra.get("exact", quoted.lower() == required.lower()),
            "source_file": source_file,
            "approved_by": extra.get("approved_by"),
            "triggered_rules": [{"rule_code": code} for code in codes],
        },
        "source_ref": {"bom_row": row_no, "quote_rows": quote_rows},
    }


def report(alias):
    meta = {
        "A": {
            "run_id": 9001,
            "quote_id": 501,
            "source_filename": "Northwind_Quote.xlsx",
            "supplier_id": "Northwind Electronics",
            "quote_revision": "R2",
        },
        "B": {
            "run_id": 9002,
            "quote_id": 502,
            "source_filename": "Meridian_Quote.xlsx",
            "supplier_id": "Meridian Supply",
            "quote_revision": "R1",
        },
    }[alias]
    findings = []
    row = 2
    for key in sorted(SPECS):
        spec = SPECS[key][0 if alias == "A" else 1]
        if spec is None:
            continue
        item = finding(key, spec, alias, meta["source_filename"], row)
        row += len(item["source_ref"]["quote_rows"])
        findings.append(item)
    return {
        "project_code": "Kestrel",
        "bom_revision": "REV-D",
        "bom_revision_id": 7,
        **meta,
        "findings": findings,
    }


def main():
    for alias in "AB":
        data = report(alias)
        (OUT / f"quote-{alias}.json").write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf8"
        )
        print(alias, len(data["findings"]), "lines")


if __name__ == "__main__":
    main()
