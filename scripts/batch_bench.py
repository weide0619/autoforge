"""P6 bottleneck measurement: concurrent batch drafting on one SQLite workspace.

Runs entirely in-process against a temporary SQLite file using the Atlas fixture
(17 shortage lines, 2 suppliers). Each batch is a verified v2 snapshot; concurrency is
provided by threads calling batch.execute_batch, which contend on the SQLite write lock.
This measures local batch drafting/commit cost, not multi-machine throughput.

Run from the autoforge repository:
    .venv/Scripts/python.exe scripts/batch_bench.py --out docs/batch-benchmark.json
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import platform
import sqlite3
import statistics
import sys
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(fraction * (len(ordered) - 1)))))
    return round(ordered[index], 2)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(ROOT / "docs" / "batch-benchmark.json"))
    parser.add_argument("--batches", type=int, default=12)
    parser.add_argument("--levels", default="1,2,4")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory() as tmp:
        os.environ["AUTOFORGE_DB"] = str(Path(tmp) / "bench.db")
        from app import batch, flowlink
        from app.db import initialize
        from app.reports import Reports

        initialize()
        reports = Reports.fixture()
        shortage = set()
        for report in reports.raw:
            for row in report["findings"]:
                shortage_value = row["explanation"].get("shortage")
                if shortage_value and shortage_value > 0:
                    shortage.add(row["key"])
        keys = sorted(shortage)

        def make_pending(index: int) -> str:
            run_id = str(uuid.uuid4())
            envelope = flowlink.build_batch_envelope(reports, run_id, keys)
            summary = flowlink.verify_batch(envelope, reports)
            batch_id, _ = batch.create_batch(
                key=f"bench-{index}-{uuid.uuid4().hex[:8]}",
                fingerprint=f"fp-{index}-{uuid.uuid4().hex[:8]}",
                run_id=run_id,
                snapshot=reports.raw,
                envelope=envelope,
                summary=summary,
                source="snapshot",
            )
            return batch_id

        warmup = make_pending(0)
        batch.execute_batch(warmup)
        levels = [int(item) for item in args.levels.split(",")]
        results = []
        counter = 1
        for level in levels:
            batch_ids = [make_pending(counter + offset) for offset in range(args.batches)]
            counter += args.batches
            latencies: list[float] = []

            def run_one(batch_id: str, sink: list[float] = latencies) -> None:
                started = time.perf_counter()
                batch.execute_batch(batch_id)
                sink.append((time.perf_counter() - started) * 1000)

            started_wall = time.perf_counter()
            with ThreadPoolExecutor(max_workers=level) as pool:
                list(pool.map(run_one, batch_ids))
            wall = time.perf_counter() - started_wall
            results.append(
                {
                    "concurrency": level,
                    "batches": len(batch_ids),
                    "wall_ms": round(wall * 1000, 1),
                    "throughput_batches_per_s": round(len(batch_ids) / wall, 2),
                    "latency_ms": {
                        "median": round(statistics.median(latencies), 2),
                        "p95": percentile(latencies, 0.95),
                        "min": round(min(latencies), 2),
                        "max": round(max(latencies), 2),
                    },
                }
            )
            print(
                f"level {level}: {len(batch_ids)} batches, {results[-1]['throughput_batches_per_s']}/s, "
                f"median {results[-1]['latency_ms']['median']} ms, p95 {results[-1]['latency_ms']['p95']} ms"
            )

        with contextlib.closing(sqlite3.connect(os.environ["AUTOFORGE_DB"])) as db:
            journal = db.execute("PRAGMA journal_mode").fetchone()[0]
            integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
            batches = db.execute("SELECT count(*) FROM batches").fetchone()[0]
            cases = db.execute("SELECT count(*) FROM batch_cases").fetchone()[0]
            drafts = db.execute("SELECT count(*) FROM batch_cases WHERE draft_json IS NOT NULL").fetchone()[0]

        payload = {
            "environment": {
                "python": platform.python_version(),
                "platform": platform.platform(),
                "sqlite": sqlite3.sqlite_version,
                "cpu_count": os.cpu_count(),
                "journal_mode": journal,
            },
            "workload": {
                "lines_per_batch": len(keys),
                "suppliers": 2,
                "drafts_per_batch": 2,
                "batches_per_level": args.batches,
                "levels": levels,
                "warmup_batches": 1,
            },
            "results": results,
            "state_check": {
                "integrity": integrity,
                "batches": batches,
                "cases": cases,
                "drafts": drafts,
                "expected_drafts": (1 + len(levels) * args.batches) * 2,
            },
            "notes": [
                "In-process threads share one SQLite file and serialize on BEGIN IMMEDIATE; "
                "throughput is expected to stay near one writer.",
                "Latency includes waiting for the write lock, so higher concurrency raises latency "
                "without raising throughput.",
                "This measures batch drafting and commit cost only; HTTP, BOMGuard and FlowEngine "
                "latency are not included.",
                "Local Windows machine with a temporary database; not a production capacity claim.",
            ],
        }
        Path(args.out).write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(
            f"written {args.out} (integrity={integrity}, batches={batches}, cases={cases}, drafts={drafts})"
        )
        assert integrity == "ok" and drafts == payload["state_check"]["expected_drafts"]
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
