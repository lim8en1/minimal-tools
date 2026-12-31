"""Render the review: markdown for the user, JSON for scripts."""

from __future__ import annotations

import datetime as _dt
import subprocess
from pathlib import Path
from typing import Any

from . import pipeline
from .pipeline import SEVERITIES, Merged, Outcome, Plan


def money(cost: dict[str, Any]) -> str:
    """`$1.23`, or `>= $1.23` when some turn could not be priced (the total is a floor)."""
    amount = f"${cost.get('total_usd', 0):.2f}" if cost.get("currency", "USD") == "USD" else f"{cost.get('total_usd', 0):.2f} {cost['currency']}"
    return amount if cost.get("known", True) else f">= {amount}"


def _code(s: str) -> str:
    """A path or name as inline code that cannot break the line it is on."""
    s = " ".join(s.split())
    if not s:
        return "`(none)`"
    return f"`` {s} ``" if "`" in s else f"`{s}`"


def _loc(f: dict[str, Any]) -> str:
    line = f.get("line") or 0
    return f"{f.get('file', '?')}:{line}" if line else f.get("file", "?")


FULL, PARTIAL, NOT_REVIEWED = "full", "partial", "not reviewed"


def _under(path: str, base: str) -> bool:
    base = base.rstrip("/")
    if base in ("", "."):  # the reviewed directory itself
        return True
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


def _git(workdir: str, *args: str) -> str | None:
    try:
        proc = subprocess.run(["git", *args], cwd=workdir, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired, ValueError):  # ValueError: undecodable output, a NUL in an argument
        return None
    return proc.stdout if proc.returncode == 0 else None


def git_snapshot(workdir: str, rng: str) -> dict[str, Any]:
    """The code state a review ran against, from git plumbing only.

    `head`: the commit checked out. `dirty`: whether the working tree had
    uncommitted changes. `range_resolved`: `git rev-parse <range>` as it
    prints it -- one commit per line, `^` marking an excluded one (for
    `a...b` the merge base). Whatever git cannot answer is left out.
    """
    snap: dict[str, Any] = {}
    if (head := _git(workdir, "rev-parse", "--verify", "-q", "HEAD")) is not None and head.strip():
        snap["head"] = head.strip()
    if (status := _git(workdir, "status", "--porcelain")) is not None:
        snap["dirty"] = bool(status.strip())
    # A range is never an option: one starting with "-" is not handed to git.
    if rng and not rng.startswith("-") and (resolved := _git(workdir, "rev-parse", rng, "--")) is not None:
        lines = [ln for ln in resolved.split() if ln != "--"]
        if lines:
            snap["range_resolved"] = lines
    return snap


def _short(rev: str) -> str:
    return ("^" if rev.startswith("^") else "") + rev.lstrip("^")[:7]


def _state(the_plan: Plan, snap: dict[str, Any]) -> str:
    """The header's 'what was reviewed': the range, resolved when git could."""
    dirty = " (with uncommitted changes)" if snap.get("dirty") else ""
    if not the_plan.range:
        at = f" at {_code(_short(snap['head']))}" if snap.get("head") else ""
        return f"files as they are{at}{dirty}"
    resolved = snap.get("range_resolved")
    text = _code(the_plan.range) + (f" = {_code(' '.join(_short(r) for r in resolved))}" if resolved else "")
    return text + (dirty if the_plan.range == "HEAD" else "")  # only HEAD compares against the working tree


def render_markdown(
    request: str, the_plan: Plan, outcomes: list[Outcome], merged: Merged, date: str, full: bool = False,
    snapshot: dict[str, Any] | None = None,
    cost: dict[str, Any] | None = None,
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

    rng = _state(the_plan, snapshot or {})
    w(f"# Review: {the_plan.report_name}\n")
    w(f"{date} · {rng} · {_one_line(request)}  ")  # one line: a request cannot add sections
    w(f"{len(reviewed)} units reviewed" + (f", **{len(failed)} not reviewed**" if failed else "")
      + " · " + ", ".join(f"{n} {sev}" for sev, n in counts.items())
      + (f" · {money(cost)}" if cost else ""))
    w("")
    if merged.verdict:
        w(_one_line(merged.verdict))  # model text: one line, so it cannot open a section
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
            w(f"{i}. **{_one_line(f.get('summary', ''))}** {_code(_loc(f))}{tag}")
            if f.get("detail") and not brief:
                w("   " + _one_line(f["detail"]))  # one line: detail is one or two sentences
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
            for e in the_plan.left_out:
                paths = ", ".join(_code(p) for p in e.get("paths") or [])
                w(f"- {paths} -- {_one_line(e.get('why', ''))}" if paths else f"- {_one_line(e.get('why', ''))}")
            w("")
        # What reviewers could not check: review-node's `limits`, plus prose a
        # reviewer wrote where a path belongs (`not_covered`), which says the same.
        notes = [(o.unit.id, n) for o in sorted(reviewed, key=pipeline.unit_order)
                 for n in [*((o.result or {}).get("limits") or []), *((o.result or {}).get("not_covered_invalid") or [])]
                 if isinstance(n, str) and n.strip()]
        if notes:
            w("**Limits** (what the reviewers could not check):\n")
            out.extend(f"- {uid} -- {_one_line(n)}" for uid, n in notes)
            w("")

    if merged.dropped:
        w("## Dropped at merge\n")
        for d in merged.dropped:
            units = f" ({', '.join(sorted(d.get('units') or []))})" if full and d.get("units") else ""
            w(f"- {_one_line(d.get('summary', ''))} -- {_one_line(d.get('reason', ''))}{units}")
        w("")

    if full:
        w("## Units\n")
        for o in sorted(reviewed, key=pipeline.unit_order):
            r = o.result or {}
            w(f"### {o.unit.id}\n")
            w(f"{', '.join(_code(p) for p in o.unit.paths)} · {_one_line(', '.join(o.unit.topics))}\n")
            for c in r.get("checked") or []:
                w(f"- {_one_line(c)}")
            w("")

    return "\n".join(out).rstrip() + "\n"


def to_json(
    request: str, the_plan: Plan, outcomes: list[Outcome], merged: Merged, date: str,
    snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "date": date,
        "snapshot": snapshot or {},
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
            for o in sorted(outcomes, key=pipeline.unit_order)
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
