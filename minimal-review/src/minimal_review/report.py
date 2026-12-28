"""Render the review: markdown for the user, JSON for scripts."""

from __future__ import annotations

import datetime as _dt
from pathlib import Path
from typing import Any

from . import pipeline
from .pipeline import SEVERITIES, Merged, Outcome, Plan


def _code(s: str) -> str:
    return f"`{s}`" if s else "`(none)`"


def _loc(f: dict[str, Any]) -> str:
    line = f.get("line") or 0
    return f"{f.get('file', '?')}:{line}" if line else f.get("file", "?")


def _indent(text: str, prefix: str = "   ") -> str:
    return "\n".join(prefix + ln if ln.strip() else "" for ln in text.strip().splitlines())


FULL, PARTIAL, NOT_REVIEWED = "full", "partial", "not reviewed"


def _under(path: str, base: str) -> bool:
    base = base.rstrip("/")
    return path == base or path.startswith(base + "/")


def _one_line(text: str) -> str:
    """A reason or note as one line, so it cannot break a list item or quote."""
    return " ".join(text.split())


def _missed(o: Outcome) -> list[str]:
    return [x for x in (o.result or {}).get("not_covered") or [] if isinstance(x, str) and x.strip()]


def file_coverage(outcomes: list[Outcome]) -> dict[str, tuple[str, str]]:
    """Each path a unit had or missed: its status, and why when not full.

    full: some reviewed unit had the path (or a directory holding it) and did
    not list it in `not_covered`. partial: a directory reached that way, with
    files under it that no unit reached. not reviewed: no unit reached it;
    the reason comes from the last unit, in unit order, that failed on it or
    missed it. Only `not_covered` says what a unit did not reach -- a unit
    that submits on its last round lists there what it did not get to -- and
    nothing depends on which unit finished first.
    """
    ordered = sorted(outcomes, key=pipeline.unit_order)
    done = [(o, _missed(o)) for o in ordered if o.reviewed]
    failed = [o for o in ordered if not o.reviewed]

    def reached(path: str) -> bool:
        return any(
            any(_under(path, q) for q in o.unit.paths) and not any(_under(path, m) for m in missed)
            for o, missed in done
        )

    keys = list(dict.fromkeys([p for o in ordered for p in o.unit.paths] + [m for _, ms in done for m in ms]))
    cov: dict[str, tuple[str, str]] = {}
    for path in keys:
        if reached(path):
            gaps = sorted({m for _, ms in done for m in ms if m != path and _under(m, path) and not reached(m)})
            cov[path] = (PARTIAL, "not reached: " + ", ".join(_code(m) for m in gaps)) if gaps else (FULL, "")
            continue
        fails = [o for o in failed if any(_under(path, q) for q in o.unit.paths)]
        if fails:
            cov[path] = (NOT_REVIEWED, f"{fails[-1].unit.id}: {_one_line(fails[-1].reason)}")
        else:
            missers = [o for o, ms in done if any(_under(path, m) for m in ms)]
            cov[path] = (NOT_REVIEWED, f"not reached by {missers[-1].unit.id}" if missers else "not reached")
    return cov


def render_markdown(
    request: str, the_plan: Plan, outcomes: list[Outcome], merged: Merged, date: str, full: bool = False
) -> str:
    """The review for a reader: findings first, gaps after, nothing else.

    `full` adds what the JSON always has: each minor finding's detail, the
    units that reported each finding, and what every unit checked.
    """
    reviewed = [o for o in outcomes if o.reviewed]
    failed = [o for o in outcomes if not o.reviewed]
    counts = {sev: sum(f.get("severity") == sev for f in merged.findings) for sev in SEVERITIES}
    out: list[str] = []
    w = out.append

    rng = _code(the_plan.range) if the_plan.range else "files as they are"
    w(f"# Review: {the_plan.report_name}\n")
    w(f"{date} · {rng} · {request}  ")
    w(f"{len(reviewed)} units reviewed" + (f", **{len(failed)} not reviewed**" if failed else "")
      + " · " + ", ".join(f"{n} {sev}" for sev, n in counts.items()))
    w("")
    if merged.verdict:
        w(merged.verdict)
    if merged.note:
        w(f"\n> **Note:** {_one_line(merged.note)}")
    w("")

    for sev in SEVERITIES:
        group = [f for f in merged.findings if f.get("severity") == sev]
        if not group:
            continue
        w(f"## {sev.capitalize()}\n")
        brief = sev == "minor" and not full
        for i, f in enumerate(group, 1):
            tags = []
            if full and f.get("units"):
                tags.append(", ".join(sorted(f["units"])))
            if not f.get("verified"):
                tags.append("inferred")
            tag = f" ({'; '.join(tags)})" if tags else ""
            w(f"{i}. **{f.get('summary', '').strip()}** `{_loc(f)}`{tag}")
            if f.get("detail") and not brief:
                w(_indent(f["detail"]))
        w("")

    cov = file_coverage(outcomes)
    if cov or the_plan.left_out:
        w("## Coverage\n")
        full_files = sorted(path for path, (st, _) in cov.items() if st == FULL)
        if full_files:
            w(f"**Full:** {', '.join(_code(p) for p in full_files)}\n")
        for status in (PARTIAL, NOT_REVIEWED):
            rows = sorted((path, why) for path, (st, why) in cov.items() if st == status)
            if rows:
                w(f"**{status.capitalize()}:**\n")
                out.extend(f"- {_code(path)} -- {why}" for path, why in rows)
                w("")
        # A failed unit no row above names: its paths were reached by other
        # units, or another failed unit's reason is the one shown for them.
        shown = {why.split(":", 1)[0] for st, why in cov.values() if st == NOT_REVIEWED}
        hidden = [o for o in sorted(failed, key=pipeline.unit_order) if o.unit.id not in shown]
        if hidden:
            w("**Other units not reviewed:**\n")
            out.extend(f"- {o.unit.id} -- {_one_line(o.reason)}" for o in hidden)
            w("")
        if the_plan.left_out:
            w("**Left out by the plan:**\n")
            out.extend(f"- {item}" for item in the_plan.left_out)
            w("")

    if merged.dropped:
        w("## Dropped at merge\n")
        for d in merged.dropped:
            units = f" ({', '.join(sorted(d.get('units') or []))})" if full and d.get("units") else ""
            w(f"- {d.get('summary', '')} -- {d.get('reason', '')}{units}")
        w("")

    if full:
        w("## Units\n")
        for o in sorted(reviewed, key=pipeline.unit_order):
            r = o.result or {}
            w(f"### {o.unit.id}\n")
            w(f"{', '.join(_code(p) for p in o.unit.paths)} · {', '.join(o.unit.topics)}\n")
            for c in r.get("checked") or []:
                w(f"- {c}")
            w("")

    return "\n".join(out).rstrip() + "\n"


def to_json(request: str, the_plan: Plan, outcomes: list[Outcome], merged: Merged, date: str) -> dict[str, Any]:
    return {
        "date": date,
        "request": request,
        "plan": {
            "report_name": the_plan.report_name,
            "range": the_plan.range,
            "purpose": the_plan.purpose,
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
        "verdict": merged.verdict,
        "findings": merged.findings,
        "dropped": merged.dropped,
        "merged_by_model": merged.by_model,
        "note": merged.note,
    }


def today() -> str:
    return _dt.date.today().isoformat()


def unique_path(path: Path) -> Path:
    """`path`, or `path` with -2, -3, ... before the suffix, so that neither it
    nor the `.json` written beside it exists yet."""
    def free(p: Path) -> bool:
        return not p.exists() and not p.with_suffix(".json").exists()

    if free(path):
        return path
    n = 2
    while True:
        candidate = path.with_name(f"{path.stem}-{n}{path.suffix}")
        if free(candidate):
            return candidate
        n += 1
