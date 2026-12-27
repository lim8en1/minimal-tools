"""Render the review: markdown for the user, JSON for scripts."""

from __future__ import annotations

import datetime as _dt
import re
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


FULL, PARTIAL, NOT_REVIEWED = "full", "partial", "not reviewed"
_RANK = {FULL: 0, PARTIAL: 1, NOT_REVIEWED: 2}


def _under(path: str, base: str) -> bool:
    base = base.rstrip("/")
    return path == base or path.startswith(base + "/")


def _unit_order(o: Outcome) -> tuple[int, str]:
    """u02 < u02.1 < u02+rest < u10: a unit before its halves and follow-up."""
    m = re.match(r"u(\d+)", o.unit.id)
    return (int(m.group(1)) if m else 0, o.unit.id)


def file_coverage(outcomes: list[Outcome]) -> dict[str, tuple[str, str]]:
    """Each path's best status across the units that had it, and why when not full.

    full: a unit reviewed it to the end. partial: its unit submitted on the
    last round, or (a directory) some files under it were not reached.
    not reviewed: its unit failed, or no unit -- follow-ups included -- got to it.
    Outcomes are taken in unit order, so the result does not depend on which
    unit finished first; on a tie the later unit (a half, a follow-up) wins.
    """
    best: dict[str, tuple[str, str]] = {}
    unreached: dict[str, list[str]] = {}  # directory -> files under it its unit did not reach

    def put(path: str, status: str, why: str) -> bool:
        if path not in best or _RANK[status] <= _RANK[best[path][0]]:
            best[path] = (status, why)
            unreached.pop(path, None)
            return True
        return False

    for o in sorted(outcomes, key=_unit_order):
        if not o.reviewed:
            for path in o.unit.paths:
                put(path, NOT_REVIEWED, f"{o.unit.id}: {o.reason}")
            continue
        r = o.result or {}
        missed = [x for x in r.get("not_covered") or [] if isinstance(x, str) and x.strip()]
        for x in missed:
            put(x, NOT_REVIEWED, f"not reached by {o.unit.id}")
        for path in o.unit.paths:
            if any(_under(path, x) for x in missed):
                continue
            inside = [x for x in missed if _under(x, path)]
            if inside:
                if put(path, PARTIAL, ""):
                    unreached[path] = inside
            elif o.exit_code == 2:
                checked = "; ".join(r.get("checked") or []) or "nothing listed"
                put(path, PARTIAL, f"{o.unit.id} stopped on its last round; checked: {checked}")
            else:
                put(path, FULL, "")

    # A directory is partial only for the files under it that nothing reached.
    for path, inside in unreached.items():
        still = [x for x in inside if best.get(x, (NOT_REVIEWED, ""))[0] != FULL]
        best[path] = (PARTIAL, "not reached: " + ", ".join(_code(x) for x in still)) if still else (FULL, "")
    return best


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
        w(f"\n> **Note:** {merged.note}")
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
        # A failed unit whose paths other units covered shows in no row above.
        shown = {why.split(":", 1)[0] for st, why in cov.values() if st == NOT_REVIEWED}
        hidden = [o for o in failed if o.unit.id not in shown]
        if hidden:
            w("**Units not reviewed** (their paths were covered by other units):\n")
            out.extend(f"- {o.unit.id} -- {o.reason}" for o in hidden)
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
        for o in reviewed:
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
    """`path`, or `path` with -2, -3, ... before the suffix if it exists."""
    if not path.exists():
        return path
    n = 2
    while True:
        candidate = path.with_name(f"{path.stem}-{n}{path.suffix}")
        if not candidate.exists():
            return candidate
        n += 1
