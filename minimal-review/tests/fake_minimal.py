"""A stand-in for `minimal --agent X -p - --output-format result`.

Behaviour is chosen by the unit's paths (review-node) so a test can script
every exit code the pipeline handles. Every call is logged to
$FAKE_DIR/calls.jsonl.
"""

import json
import os
import sys
import time
from pathlib import Path

argv = sys.argv[1:]
agent = argv[argv.index("--agent") + 1]
resume = argv[argv.index("--resume") + 1] if "--resume" in argv else None
model = argv[argv.index("--model") + 1] if "--model" in argv else None
payload = json.loads(sys.stdin.read())
state = Path(os.environ["FAKE_DIR"])
with (state / "calls.jsonl").open("a") as f:
    f.write(json.dumps({"agent": agent, "resume": resume, "model": model, "input": payload}) + "\n")


def out(result, session, code=0):
    print(f"[session {session}]", file=sys.stderr)
    if result is not None:
        print(json.dumps(result))
    sys.exit(code)


def fail(code, reason, session="S-x"):
    print(f"[session {session}]", file=sys.stderr)
    print(reason, file=sys.stderr)
    sys.exit(code)


if agent == "review-planner":
    plan_file = state / "plan.json"
    if os.environ.get("FAKE_PLAN_FAIL"):
        fail(7, "range does not resolve", "S-plan")
    out(json.loads(plan_file.read_text()), "S-plan")

if agent == "review-node":
    paths = payload["paths"]
    key = paths[0]
    sid = "S-" + "-".join(paths)
    if "slow" in key:
        time.sleep(30)
    if "fail" in key:
        fail(7, "paths missing", sid)
    if "reject" in key:
        fail(65, "input does not match input_schema", sid)
    if "big" in key and len(paths) > 1:
        fail(2, "", sid)
    if "flaky" in key:
        marker = state / f"flaky-{key}"
        if not marker.exists():
            marker.touch()
            fail(3, "error: provider returned 429", sid)
    if "broken" in key:
        fail(3, "error: provider returned 500", sid)
    not_covered = ["partial-rest"] if "partial" in key else []
    findings = [
        {"severity": "major", "file": "shared.c", "line": 1, "summary": "dup", "detail": "d", "verified": True},
        *({"severity": "minor", "file": p, "line": 2, "summary": f"own {p}", "detail": "d", "verified": False} for p in paths),
    ]
    if "clean" in key:
        findings = []
    out({"scope": " ".join(paths), "checked": [f"read {p}" for p in paths], "not_covered": not_covered, "findings": findings}, sid)

if agent == "review-merger":
    if os.environ.get("FAKE_MERGE_FAIL"):
        fail(3, "error: provider down", resume or "S-x")
    seen = {}
    for r in payload["results"]:
        for f in r["findings"]:
            k = (f["file"], f["line"], f["summary"])
            seen.setdefault(k, {**f, "units": []})["units"].append(r["unit"])
    out({"summary": "merged", "findings": list(seen.values()), "dropped": []}, resume or "S-x")

fail(64, f"unknown agent {agent}")
