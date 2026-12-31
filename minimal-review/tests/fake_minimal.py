"""A stand-in for `minimal run - --agent X --output-format result`.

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
state = Path(os.environ["FAKE_DIR"])


def log_call(entry):
    with (state / "calls.jsonl").open("a") as f:
        f.write(json.dumps(entry) + "\n")


def flag(name):
    return argv[argv.index(name) + 1] if name in argv else None


# `minimal group create|rename|finish`, as the session-groups design specifies.
# FAKE_NO_GROUPS: an old minimal, which rejects the subcommand and the flag.
if os.environ.get("FAKE_NO_GROUPS") and ("group" in argv[:1] or "--group" in argv):
    print("unexpected argument: " + ("group" if argv[0] == "group" else "--group"), file=sys.stderr)
    sys.exit(64)
if argv[:1] == ["group"]:
    log_call({"agent": "group", "args": argv[1:]})
    if os.environ.get("FAKE_GROUP_FAIL"):
        print("group store unavailable", file=sys.stderr)
        sys.exit(70)
    sub = argv[1]
    if sub == "create":
        print(json.dumps({"id": "01GROUPULID", "name": "minimal-review-2026-12-27",
                          "title": next((x.split("=", 1)[1] for x in argv if x.startswith("--title=")), flag("--title")), "project": os.getcwd()}))
    sys.exit(0)

# `minimal plugin call cost-tracker totals {"group": ID}`: the group's spend.
if argv[:3] == ["plugin", "call", "cost-tracker"]:
    log_call({"agent": "plugin", "args": argv[1:]})
    if os.environ.get("FAKE_COST_FAIL"):
        print("cost-tracker: unavailable", file=sys.stderr)
        sys.exit(70)
    gid = json.loads(argv[4])["group"]
    if os.environ.get("FAKE_COST_BAD"):  # a reply of the wrong shape
        print(json.dumps({"group_id": gid, "total_cost": None, "members": "x"}))
        sys.exit(0)
    print(json.dumps({"group_id": gid, "session_id": "", "total_cost": 0.4237, "total_cost_known": True, "currency": "USD",
                      "members": [{"session_id": "S-plan", "total_cost": 0.2, "total_cost_known": True}]}))
    sys.exit(0)

# Only `minimal run` runs a node now: `-p` is gone (exit 64, as minimal itself says).
if argv[:1] != ["run"]:
    print(f"unexpected argument: {argv[0] if argv else ''}", file=sys.stderr)
    sys.exit(64)

agent = flag("--agent")
resume = flag("--resume")
model = flag("--model")
payload = json.loads(sys.stdin.read())
log_call({"agent": agent, "resume": resume, "model": model, "group": flag("--group"), "retention": flag("--retention"), "input": payload})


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
    if os.environ.get("FAKE_PLAN_CEILING"):  # ran out of rounds without submitting
        fail(2, "", "S-plan")
    if os.environ.get("FAKE_PLAN_SLOW"):
        time.sleep(30)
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
    if "budget" in key:  # the group's budget is spent
        print(f"[session {sid}]", file=sys.stderr)
        print("[stopped cost-tracker.group_budget]", file=sys.stderr)
        print("group budget reached: $5.00 of $5.00 spent by group 'minimal-review-2026-12-28'", file=sys.stderr)
        sys.exit(8)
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
    limits = ["docs/spec.md is outside the repository: checked for internal consistency only"] if "limited" in key else []
    result = {"scope": " ".join(paths), "checked": [f"read {p}" for p in paths], "not_covered": not_covered,
              "limits": limits, "findings": findings}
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
