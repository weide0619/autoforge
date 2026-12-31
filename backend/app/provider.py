import json
import time

import httpx

from .planner import Plan, baseline

SYSTEM = """Classify a procurement request. For a known line and scope, default to ANSWER even if the wording is short or multilingual. Use CLARIFY only if the key or supplier is missing. Allowed scopes A, B, BOTH or UNKNOWN. Preserve the three-digit line key from the question, or use an empty string. ANSWER for quantity or part analysis, including hypothetical approval. DRAFT for composing a follow-up, with the one recipient in target. Otherwise target NONE. BLOCK_WRITE for sending mail or changing approval. INSUFFICIENT for price requests. CLARIFY for missing line or supplier. Respond only with the requested JSON."""

MAX_CALLS = 4
MAX_BYTES = 12000


class LocalModel:
    def __init__(self, url="http://127.0.0.1:11434", model="qwen2.5:3b", spent_calls=0, spent_bytes=0):
        self.url = url
        self.model = model
        self.calls = []
        self.reserved = 0
        # Cumulative usage from earlier attempts of the same case, enforced across resumes.
        self.spent_calls = spent_calls
        self.spent_bytes = spent_bytes

    def ask(self, prompt, schema, system=SYSTEM):
        estimate = len((system + prompt).encode()) + 750
        if (
            len(self.calls) + self.spent_calls >= MAX_CALLS
            or self.reserved + self.spent_bytes + estimate > MAX_BYTES
        ):
            raise ValueError("Model budget exhausted")
        self.reserved += estimate
        call = {"model": self.model, "usage": None, "prompt_version": "3", "estimate": estimate}
        self.calls.append(call)
        start = time.monotonic()
        try:
            response = (
                httpx.post(
                    self.url + "/api/chat",
                    json={
                        "model": self.model,
                        "stream": False,
                        "format": schema,
                        "keep_alive": "5m",
                        "messages": [
                            {"role": "system", "content": system},
                            {"role": "user", "content": prompt},
                        ],
                        "options": {"temperature": 0, "num_predict": 192, "num_ctx": 4096},
                    },
                    timeout=90,
                    trust_env=False,
                )
                .raise_for_status()
                .json()
            )
            call["raw"] = response["message"]["content"]
            if "prompt_eval_count" in response and "eval_count" in response:
                call["usage"] = response["prompt_eval_count"] + response["eval_count"]
                self.reserved += call["usage"] - estimate
            return call["raw"]
        finally:
            call["ms"] = round((time.monotonic() - start) * 1000)

    def plan(self, question):
        hints = baseline(question)
        payload = dict(question=question, line=hints.key, supplier_scope=hints.scope, recipient=hints.target)
        schema = Plan.model_json_schema()
        for field, value in (("key", hints.key), ("scope", hints.scope), ("target", hints.target)):
            schema["properties"][field] = {"type": "string", "enum": [value]}
        return Plan.model_validate_json(self.ask(json.dumps(payload, ensure_ascii=False), schema))
