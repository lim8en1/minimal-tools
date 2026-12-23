"""Render the review: markdown for the user, JSON for scripts."""

from __future__ import annotations

import datetime as _dt
from pathlib import Path
from typing import Any

from .pipeline import SEVERITIES, Merged, Outcome, Plan


def _code(s: str) -> str:
    return f"`{s}`" if s else "`(none)`"


def _loc(f: dict[str, Any]) -> str:
    line = f.get("line") or 0
    return f"{f.get('file', '?')}:{line}" if line else f.get("file", "?")


def _indent(text: str, prefix: str = "   ") -> str:
    return "\n".join(prefix + ln if ln.strip() else "" for ln in text.strip().splitlines())


def render_markdown(request: str, the_plan: Plan, outcomes: list[Outcome], merged: Merged, date: str) -> str:
    reviewed = [o for o in outcomes if o.reviewed]
    failed = [o for o in outcomes if not o.reviewed]
    out: list[str] = []
    w = out.append

    w(f"# Code review: {the_plan.topic}\n")
    w(f"- **Date:** {date}")
    w(f"- **Request:** {request}")
    w(f"- **Range:** {_code(the_plan.range) if the_plan.range else 'the files as they are (no range)'}")
    w(f"- **Units:** {len(reviewed)} reviewed, {len(failed)} not reviewed")
    if the_plan.session_id:
        w(f"- **Planner session:** `{the_plan.session_id}`")
    w("")
    if the_plan.intent:
        w(f"{the_plan.intent}\n")

    w("## Summary\n")
    w(merged.summary or "(no summary)")
    if merged.note:
        w(f"\n> **Note:** {merged.note}")
    w("")

    w("## Findings\n")
    if not merged.findings:
        w("No findings.\n")
    for sev in SEVERITIES:
        group = [f for f in merged.findings if f.get("severity") == sev]
        if not group:
            continue
        w(f"### {sev.capitalize()} ({len(group)})\n")
        for i, f in enumerate(group, 1):
            tags = [", ".join(f.get("units", []))] if f.get("units") else []
            tags.append("verified" if f.get("verified") else "inferred")
            w(f"{i}. **{f.get('summary', '').strip()}** -- `{_loc(f)}` ({'; '.join(tags)})")
            if f.get("detail"):
                w("")
                w(_indent(f["detail"]))
            w("")

    if merged.dropped:
        w("## Dropped at merge\n")
        for d in merged.dropped:
            w(f"- {d.get('summary', '')} ({d.get('unit', '?')}): {d.get('reason', '')}")
        w("")

    w("## Coverage\n")
    for o in reviewed:
        r = o.result or {}
        last = " -- submitted on its last round, may be partial" if o.exit_code == 2 else ""
        w(f"### {o.unit.id}{last}\n")
        w(f"- **Paths:** {', '.join(_code(p) for p in o.unit.paths)}")
        w(f"- **Topics:** {', '.join(o.unit.topics)}")
        if r.get("checked"):
            w("- **Checked:**")
            for c in r["checked"]:
                w(f"  - {c}")
        if r.get("not_covered"):
            w(f"- **Not covered:** {', '.join(_code(p) for p in r['not_covered'])}")
        w("")
    if the_plan.left_out:
        w("### Left out by the plan\n")
        for item in the_plan.left_out:
            w(f"- {item}")
        w("")

    if failed:
        w("## Not reviewed\n")
        for o in failed:
            w(f"- **{o.unit.id}** ({', '.join(_code(p) for p in o.unit.paths)}): {o.reason}")
        w("")

    return "\n".join(out).rstrip() + "\n"


def to_json(request: str, the_plan: Plan, outcomes: list[Outcome], merged: Merged, date: str) -> dict[str, Any]:
    return {
        "date": date,
        "request": request,
        "plan": {
            "topic": the_plan.topic,
            "range": the_plan.range,
            "intent": the_plan.intent,
            "units": the_plan.units,
            "left_out": the_plan.left_out,
            "session_id": the_plan.session_id,
        },
        "units": [
            {
                "id": o.unit.id,
                "brief": o.unit.brief(the_plan.range),
                "reviewed": o.reviewed,
                "exit_code": o.exit_code,
                "reason": o.reason,
                "session_id": o.session_id,
                "attempts": o.attempts,
                "result": o.result,
            }
            for o in outcomes
        ],
        "summary": merged.summary,
        "findings": merged.findings,
        "dropped": merged.dropped,
        "merged_by_model": merged.by_model,
        "note": merged.note,
    }


def today() -> str:
    return _dt.date.today().isoformat()


def unique_path(path: Path) -> Path:
    """`path`, or `path` with -2, -3, ... before the suffix if it exists."""
    if not path.exists():
        return path
    n = 2
    while True:
        candidate = path.with_name(f"{path.stem}-{n}{path.suffix}")
        if not candidate.exists():
            return candidate
        n += 1
