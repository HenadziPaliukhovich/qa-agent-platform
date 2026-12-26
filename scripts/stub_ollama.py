#!/usr/bin/env python3
"""Minimal stand-in for the Ollama endpoints that the gateway uses, with a deterministic answer."""
import json
import os
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.getenv("STUB_OLLAMA_PORT", "11434"))
MODEL = "stub"
DELAY = float(os.getenv("STUB_DELAY", "0"))


def build_answer(prompt: str) -> dict:
    """Return one object with the fields of every task type; the gateway keeps what it knows."""
    # Echo the task input, so checks can tell that it reached the model.
    match = re.search(r"\nTITLE:\n(.*?)\n\nADDITIONAL DOMAIN CONTEXT:", prompt, re.DOTALL)
    subject = match.group(1) if match else prompt.split("Input: ", 1)[-1]
    subject = " ".join(subject.split())[:1500]

    return {
        "summary": f"Stub analysis of: {subject}",
        "clarity_findings": ["Stub finding: the expected error message is not specified."],
        "coverage_gaps": ["Stub gap: interrupted network is not covered."],
        "assumptions": ["Stub assumption: the test environment is available."],
        "risks": [{"title": "Stub risk", "severity": "medium", "description": "Behaviour may differ per platform."}],
        "questions_for_refinement": ["Stub question: who owns the retry logic?"],
        "suggested_test_areas": ["Stub area: retry after failure"],
        "structure_issues": ["Stub issue: one step combines two actions."],
        "clarity_issues": ["Stub issue: the expected result is generic."],
        "improvement_actions": ["Stub action: split combined steps."],
        "review_score": "needs_improvement",
        "scope_in": ["Stub scope: main flow"],
        "test_levels": ["smoke", "acceptance"],
        "priority_matrix": [{"area": "main flow", "priority": "high"}],
        "tested_scope": ["Stub scope: main flow"],
        "pass_fail_blocked": {"passed": 1, "failed": 2, "blocked": 3},
        "key_defects": [{"id": "STUB-1", "severity": "high", "summary": "Stub defect"}],
        "quality_assessment": "Stub assessment",
        "recommendation": "Stub recommendation",
        "signoff_status": "not_ready",
        "release_decision": "not_ready",
        "decision_reasoning": ["Stub reasoning: open defects."],
        "test_cases": [
            {
                "title": "Stub case: main flow",
                "steps": ["Open the feature", "Submit valid data"],
                "expected_result": "Data is saved",
            },
            {
                "title": "Stub case: invalid input",
                "steps": ["Open the feature", "Submit invalid data"],
                "expected_result": "A validation message is shown",
                "preconditions": ["User is signed in"],
                "priority": "high",
                "type": "negative",
            },
        ],
    }


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path != "/api/tags":
            self.send_error(404)
            return
        self.send_json({"models": [{"name": f"{MODEL}:latest"}]})

    def do_POST(self) -> None:
        if self.path != "/api/generate":
            self.send_error(404)
            return
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        answer = json.dumps(build_answer(body.get("prompt", "")))
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        part = max(1, len(answer) // 20)
        try:
            for start in range(0, len(answer), part):
                self.send_line({"response": answer[start:start + part], "done": False})
                time.sleep(DELAY / 20)
            self.send_line({"response": "", "done": True, "done_reason": "stop"})
        except (BrokenPipeError, ConnectionResetError):
            print("The client stopped the answer", flush=True)

    def send_line(self, payload: dict) -> None:
        self.wfile.write(json.dumps(payload).encode("utf-8") + b"\n")
        self.wfile.flush()

    def send_json(self, payload: dict) -> None:
        answer = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
