import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import httpx
from app.agent import investigate
from app.provider import LocalModel
from app.reports import ROOT, Reports


def main():
    url = "http://127.0.0.1:11485"
    with open("ollama.log", "w") as log:
        proc = subprocess.Popen(
            [shutil.which("ollama"), "serve"],
            env={**os.environ, "OLLAMA_HOST": url, "OLLAMA_NO_CLOUD": "1"},
            stdout=log,
            stderr=log,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            for _ in range(60):
                if proc.poll() is not None:
                    raise RuntimeError("Ollama process exited")
                try:
                    httpx.get(url + "/api/tags", timeout=60, trust_env=False).raise_for_status()
                    break
                except (httpx.ConnectError, httpx.ReadTimeout):
                    time.sleep(0.25)
            if "--heldout" in sys.argv:
                from score import evaluate

                evaluate(url, typed="--typed" in sys.argv)
                return
            if "--independent" in sys.argv:
                from score import evaluate

                out = ROOT / "docs/independent-results.json"
                for i, arg in enumerate(sys.argv):
                    if arg == "--out" and i + 1 < len(sys.argv):
                        out = Path(sys.argv[i + 1])
                evaluate(
                    url,
                    fixture=ROOT / "eval/independent",
                    labels_path=ROOT / "eval/independent/labels.json",
                    output_path=out,
                    methods=["rules", "direct", "agent"],
                    rounds=3,
                )
                return
            results = []
            reports = Reports.fixture()
            for q in json.loads((ROOT / "fixtures/questions.json").read_text(encoding="utf8")):
                model = LocalModel(url)
                result = investigate(q["question"], reports, model=model)
                plan = result["steps"][0]["args"]
                results.append(
                    dict(
                        id=q["id"],
                        plan=plan,
                        action=result["action"],
                        refs=[f["ref"] for f in result["facts"]],
                        steps=result["steps"],
                        calls=model.calls,
                    )
                )
                Path("docs/current-run.json").write_text(
                    json.dumps(results, ensure_ascii=False, indent=2), encoding="utf8"
                )
                print(q["id"], plan["action"], result["action"], flush=True)
        finally:
            proc.terminate()
            proc.wait(timeout=10)


if __name__ == "__main__":
    main()
