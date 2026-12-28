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
text = sys.stdin.read()
try:
    payload = json.loads(text)
except json.JSONDecodeError:
    payload = text  # a follow-up turn's text, e.g. the plan repair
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
    if resume and (state / "plan2.json").exists():  # the repair round
        plan_file = state / "plan2.json"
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
    # "big": too big unless it is a single file (a dot in the name)
    if "big" in key and (len(paths) > 1 or "." not in key):
        fail(2, "", sid)
    if "nores" in key and len(paths) > 1:
        fail(6, "", sid)
    # fail once with the given exit code, then succeed
    for word, code, reason in (("flaky", 3, "error: provider returned 429"),
                               ("noserver", 69, "no server"),
                               ("stop8", 8, "spend limit")):
        if word in key:
            marker = state / f"{word}-{key}"
            if not marker.exists():
                marker.touch()
                fail(code, reason, sid)
    if "broken" in key:
        fail(3, "error: provider returned 500", sid)
    not_covered = ["partial-rest"] if "partial" in key else []
    if "prosey" in key:  # a reviewer writing a sentence where a path belongs
        not_covered = ["foo.c (path does not exist in working tree; likely refers to bar.c)"]
    findings = [
        {"severity": "major", "file": "shared.c", "line": 1, "summary": "dup", "detail": "d", "verified": True},
        *({"severity": "minor", "file": p, "line": 2, "summary": f"own {p}", "detail": "d", "verified": False} for p in paths),
    ]
    if "clean" in key:
        findings = []
    result = {"scope": " ".join(paths), "checked": [f"read {p}" for p in paths], "not_covered": not_covered, "findings": findings}
    out(result, sid, 2 if "ceiling" in key else 0)

if agent == "review-merger":
    if os.environ.get("FAKE_MERGE_FAIL"):
        fail(3, "error: provider down", resume or "S-x")
    seen = {}
    for r in payload["results"]:
        for f in r["findings"]:
            k = (f["file"], f["line"], f["summary"])
            seen.setdefault(k, {**f, "units": []})["units"].append(r["unit"])
    out({"verdict": "merged", "findings": list(seen.values()), "dropped": []}, resume or "S-x")

fail(64, f"unknown agent {agent}")
