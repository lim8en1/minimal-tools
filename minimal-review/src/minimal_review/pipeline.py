"""Plan -> review units in parallel -> merge on the planner's session."""

from __future__ import annotations

import asyncio
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from . import node
from .node import NodeRun
from .scope import Scope, group_paths, scope_for

PLANNER = "review-planner"
REVIEWER = "review-node"
MERGER = "review-merger"

SEVERITIES = ("blocking", "major", "minor")


@dataclass
class Config:
    minimal_cmd: list[str]
    workdir: str
    concurrency: int = 4
    max_units: int = 12
    planner_model: str | None = None
    merger_model: str | None = None  # resumes the planner's session on this model
    worker_model: str | None = None  # the review-node units
    group_id: str | None = None  # every run joins this session group
    budget_reached: bool = False  # a run met the group's budget: start nothing more
    unit_timeout: float | None = None
    retry_delay: float = 60.0
    log: Callable[[str], None] = lambda msg: print(msg, file=sys.stderr, flush=True)
    # Not silenced by -q: what the user must see even in a quiet run.
    warn: Callable[[str], None] = lambda msg: print(f"minimal-review: warning: {msg}", file=sys.stderr, flush=True)


class PipelineError(Exception):
    """A stage the review cannot go on without failed."""


# --------------------------------------------------------------------- plan


@dataclass
class Plan:
    report_name: str
    range: str
    purpose: str
    units: list[dict[str, Any]]
    left_out: list[dict[str, Any]]  # {"paths": [...], "why": "..."}
    session_id: str | None
    unaccounted: list[str] = field(default_factory=list)  # in scope, in no unit and no left_out entry
    repaired: bool = False  # the planner was asked once to account for them
    scope: Scope | None = field(default=None, repr=False, compare=False)


def unit_order(o: "Outcome") -> tuple[int, str]:
    """Plan order: u02 < u02+rest < u02.1 < u02.2 < u10."""
    m = re.match(r"u(\d+)", o.unit.id)
    return (int(m.group(1)) if m else 0, o.unit.id)


def slug(text: str, fallback: str = "review") -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:60].strip("-") or fallback


async def _run_with_retry(cfg: Config, label: str, preset: str, payload: dict[str, Any] | str, **kw: Any) -> NodeRun:
    """One run, plus one relaunch on a provider or server error (or an unknown exit code).

    Not on exit 8: a plugin stopped the run -- a spend limit, a looping
    response -- and a relaunch would meet the same stop after spending again.
    """
    kw.setdefault("group", cfg.group_id)
    run = await node.run_node(cfg.minimal_cmd, preset, payload, cwd=cfg.workdir, **kw)
    if run.result is not None or run.exit_code in (node.OK, node.FAILED, node.REJECTED, node.CANCELLED, node.CANNOT_RUN, node.STOPPED):
        return run
    if run.exit_code in (node.MODEL_ERROR, node.NO_SERVER):
        cfg.log(f"{label}: {node.describe_exit(run.exit_code)} ({run.reason}); retrying in {cfg.retry_delay:.0f}s")
        await asyncio.sleep(cfg.retry_delay)
    else:
        cfg.log(f"{label}: {node.describe_exit(run.exit_code)} ({run.reason}); retrying")
    return await node.run_node(cfg.minimal_cmd, preset, payload, cwd=cfg.workdir, **kw)


def _left_out_entry(item: Any) -> dict[str, Any]:
    if isinstance(item, dict):
        return {"paths": [p for p in item.get("paths") or [] if isinstance(p, str)], "why": str(item.get("why", ""))}
    return {"paths": [], "why": str(item)}


def _units_and_left_out(cfg: Config, r: dict[str, Any], scope: Scope) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The planner's units, each path checked, and its left_out, completed with what we drop."""
    units, left_out = [], [_left_out_entry(x) for x in r.get("left_out") or []]
    for u in r.get("units") or []:
        name = u.get("name", "")
        paths = [p for p in u.get("paths") or [] if isinstance(p, str)]
        good = [p for p in paths if scope.valid(p)]
        bad = [p for p in paths if p not in good]
        if bad:
            cfg.warn(f"plan: unit {name!r}: dropping paths that do not exist: {', '.join(bad)}")
        if good:
            units.append({**u, "paths": good})
        else:
            why = f"unit {name!r} planned with paths that do not exist: {', '.join(bad)}" if bad else f"unit {name!r} planned without paths"
            left_out.append({"paths": [], "why": why})
    if len(units) > cfg.max_units:
        for u in units[cfg.max_units :]:
            left_out.append({"paths": u["paths"], "why": f"unit {u.get('name', '')!r} over --max-units {cfg.max_units}"})
        units = units[: cfg.max_units]
    return units, left_out


def _unaccounted(scope: Scope, units: list[dict[str, Any]], left_out: list[dict[str, Any]]) -> list[str]:
    return scope.unaccounted([p for u in units for p in u["paths"]] + [p for e in left_out for p in e["paths"]])


def _repair_prompt(missing: list[str], max_units: int) -> str:
    if len(missing) <= 60:
        listing = "\n".join(f"- {p}" for p in missing)
    else:
        listing = "\n".join(f"- {p} ({n} files)" if p.endswith("/") else f"- {p}" for p, n in group_paths(missing, 40))
    return (
        f"Your plan leaves {len(missing)} files in scope in no unit and no `left_out` entry:\n{listing}\n\n"
        f"Submit the whole plan again with `submit_result`: keep the units that are right, and put each of "
        f"these in a unit (at most {max_units} units in all) or in a `left_out` entry, with its paths and why."
    )


async def plan(cfg: Config, request: str) -> Plan:
    cfg.log(f"plan: {request!r}")
    run = await _run_with_retry(
        cfg, "plan", PLANNER, {"request": request, "max_units": cfg.max_units}, model=cfg.planner_model
    )
    if run.result is None:
        raise PipelineError(f"planning failed ({node.describe_exit(run.exit_code)}): {run.reason}")
    r = run.result
    rng = r.get("range", "")
    scope = scope_for(cfg.workdir, rng)
    units, left_out = _units_and_left_out(cfg, r, scope)
    missing = _unaccounted(scope, units, left_out)
    repaired = False

    # One repair round: the same session, so the planner keeps what it mapped.
    if missing and run.session_id:
        repaired = True
        cfg.log(f"plan: {len(missing)} files in scope are in no unit and no left_out entry; asking the planner to account for them")
        again = await _run_with_retry(
            cfg, "plan repair", PLANNER, _repair_prompt(missing, cfg.max_units),
            model=cfg.planner_model, resume=run.session_id,
        )
        if again.result is not None and again.result.get("range", rng) == rng:
            r = again.result
            units, left_out = _units_and_left_out(cfg, r, scope)
            missing = _unaccounted(scope, units, left_out)
        else:
            cfg.warn(f"plan repair: no usable plan ({node.describe_exit(again.exit_code)}: {again.reason}); keeping the first")

    p = Plan(
        report_name=slug(r.get("report_name", "")),
        range=rng,
        purpose=r.get("purpose", ""),
        units=units,
        left_out=left_out,
        session_id=run.session_id,
        unaccounted=missing,
        repaired=repaired,
        scope=scope,
    )
    cfg.log(f"plan: {len(p.units)} units, range {p.range or '(files as they are)'!s}, session {p.session_id}")
    if missing:
        shown = ", ".join(f"{d} ({n})" if d.endswith("/") else d for d, n in group_paths(missing, 8))
        cfg.warn(f"plan: {len(missing)} files in scope are in no unit and will not be reviewed: {shown}")
    if len(units) == cfg.max_units and (missing or any("over --max-units" in e["why"] for e in left_out)):
        cfg.warn(f"plan: all {cfg.max_units} units (-n) are used and scope is left out: "
                 "rerun with a larger -n, or a narrower request")
    return p


# ------------------------------------------------------------------- review


@dataclass
class Unit:
    id: str
    paths: list[str]
    topics: list[str]
    intent: str
    can_split: bool = True  # a unit too big to finish is split in two, once
    followup: bool = False  # created from `not_covered`: its own is not requeued
    retries: int = 1  # relaunches left after a transient error

    def brief(self, rng: str) -> dict[str, Any]:
        return {"paths": self.paths, "range": rng, "topics": self.topics, "intent": self.intent}


@dataclass
class Outcome:
    unit: Unit
    result: dict[str, Any] | None = None
    exit_code: int | None = None
    reason: str = ""
    session_id: str | None = None
    attempts: list[dict[str, Any]] = field(default_factory=list)

    @property
    def reviewed(self) -> bool:
        return self.result is not None


def _git_files(workdir: str, rng: str, path: str) -> list[str]:
    """The files under a directory path: the ones the range changes, or all tracked."""
    cmd = ["git", "diff", "--name-only", "--diff-filter=d", rng, "--", path] if rng else ["git", "ls-files", "--", path]
    try:
        out = subprocess.run(cmd, cwd=workdir, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return []
    return [ln for ln in out.splitlines() if ln]


def split_unit(unit: Unit, workdir: str, rng: str) -> list[Unit] | None:
    paths = unit.paths
    if len(paths) == 1:
        paths = _git_files(workdir, rng, paths[0])
    if len(paths) < 2:
        return None
    mid = len(paths) // 2
    return [
        Unit(f"{unit.id}.{i}", half, unit.topics, unit.intent, can_split=False, followup=unit.followup)
        for i, half in enumerate((paths[:mid], paths[mid:]), 1)
    ]


async def review(cfg: Config, the_plan: Plan) -> list[Outcome]:
    rng = the_plan.range
    sem = asyncio.Semaphore(cfg.concurrency)
    outcomes: list[Outcome] = []
    tasks: set[asyncio.Task[None]] = set()
    finished = 0

    def submit(unit: Unit, delay: float = 0.0, attempts: list[dict[str, Any]] | None = None) -> None:
        tasks.add(asyncio.create_task(run_one(unit, delay, attempts or [])))

    def give_up(unit: Unit, run: NodeRun | None, attempts: list[dict[str, Any]], reason: str) -> None:
        outcomes.append(Outcome(unit, None, run.exit_code if run else None, reason, run.session_id if run else None, attempts))
        cfg.log(f"{unit.id}: NOT REVIEWED -- {reason}")

    async def run_one(unit: Unit, delay: float, attempts: list[dict[str, Any]]) -> None:
        nonlocal finished
        if delay:
            await asyncio.sleep(delay)
        async with sem:
            if cfg.budget_reached:  # every later run would only be stopped too
                give_up(unit, None, attempts, f"not started: the review's budget was reached ({node.GROUP_BUDGET})")
                return
            cfg.log(f"{unit.id}: start ({len(unit.paths)} paths)")
            unit_started = time.monotonic()
            run = await node.run_node(
                cfg.minimal_cmd,
                REVIEWER,
                unit.brief(rng),
                cwd=cfg.workdir,
                model=cfg.worker_model,
                timeout=cfg.unit_timeout,
                group=cfg.group_id,
            )
        attempts.append({"exit_code": run.exit_code, "session_id": run.session_id, "reason": run.reason if run.result is None else ""})
        finished += 1
        elapsed = time.monotonic() - unit_started

        # JSON on stdout is the unit's result whatever the exit code.
        if run.result is not None:
            res = run.result
            outcomes.append(Outcome(unit, res, run.exit_code, "", run.session_id, attempts))
            n = len(res.get("findings") or [])
            listed = [p for p in res.get("not_covered") or [] if isinstance(p, str) and p.strip()]
            # A reviewer may write prose there; only real paths get a follow-up, or count as unreached.
            rest = [p for p in listed if the_plan.scope is None or the_plan.scope.valid(p)]
            if len(rest) < len(listed):
                res["not_covered"] = rest
                res["not_covered_invalid"] = [p for p in listed if p not in rest]
                cfg.warn(f"{unit.id}: not_covered entries that are not paths, ignored: {res['not_covered_invalid']}")
            partial = " (last round)" if run.exit_code == node.TURN_CEILING else ""
            cfg.log(f"{unit.id}: done{partial}, {n} findings, {len(rest)} not covered [{elapsed:.0f}s]")
            if rest and not unit.followup:
                submit(Unit(f"{unit.id}+rest", rest, unit.topics, unit.intent, followup=True))
            return

        code = run.exit_code
        if code == node.FAILED:
            give_up(unit, run, attempts, f"reviewer reported failure: {run.reason}")
        elif code == node.REJECTED:
            give_up(unit, run, attempts, f"brief rejected: {run.reason}")
        elif code == node.CANNOT_RUN:
            give_up(unit, run, attempts, run.reason)
        elif code == node.STOPPED:
            # A spend limit or a looping response: a relaunch meets it again.
            if run.stop_code == node.GROUP_BUDGET and not cfg.budget_reached:
                cfg.budget_reached = True
                cfg.warn("the review's budget (--max-usd) was reached: the remaining units will not start")
            give_up(unit, run, attempts, f"stopped by a plugin: {run.reason}")
        elif code in (node.TURN_CEILING, node.NO_RESULT, None):
            # Too big for one reviewer: split in two, launch each half once.
            # split_unit may run git: off the event loop, so other reviewers' timers keep running.
            halves = await asyncio.to_thread(split_unit, unit, cfg.workdir, rng) if unit.can_split else None
            what = "timed out" if run.timed_out else node.describe_exit(code)
            if halves:
                cfg.log(f"{unit.id}: {what} without a result; splitting into {', '.join(h.id for h in halves)}")
                for h in halves:
                    submit(h)
            else:
                give_up(unit, run, attempts, f"{what} without a result, and the unit cannot be split further: {run.reason}")
        elif unit.retries > 0:
            unit.retries -= 1
            # A provider outage or rate limit meets an immediate retry again.
            delay = cfg.retry_delay if code in (node.MODEL_ERROR, node.NO_SERVER) else 0.0
            cfg.log(f"{unit.id}: {node.describe_exit(code)} ({run.reason}); relaunching" + (f" in {delay:.0f}s" if delay else ""))
            submit(unit, delay, attempts)
        else:
            give_up(unit, run, attempts, f"failed twice, last {node.describe_exit(code)}: {run.reason}")

    for i, u in enumerate(the_plan.units, 1):
        submit(Unit(f"u{i:02d}-{slug(u.get('name', ''), 'unit')}", list(u["paths"]), list(u.get("topics") or ["bugs"]), u.get("intent", "")))

    try:
        while tasks:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            tasks.difference_update(done)
            for t in done:
                t.result()
    except BaseException:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    return outcomes


# -------------------------------------------------------------------- merge


@dataclass
class Merged:
    verdict: str
    findings: list[dict[str, Any]]
    dropped: list[dict[str, Any]]
    by_model: bool  # False: the mechanical fallback
    note: str = ""


def merge_input(outcomes: list[Outcome]) -> dict[str, Any]:
    return {
        "results": [
            {"unit": o.unit.id, "scope": o.result.get("scope", ""), "findings": o.result.get("findings", [])}
            for o in sorted(outcomes, key=unit_order)
            if o.result is not None
        ],
        "not_reviewed": [
            {"unit": o.unit.id, "paths": o.unit.paths, "reason": o.reason}
            for o in sorted(outcomes, key=unit_order)
            if o.result is None
        ],
    }


def _sort_findings(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rank = {s: i for i, s in enumerate(SEVERITIES)}
    return sorted(findings, key=lambda f: (rank.get(f.get("severity"), 9), f.get("file", ""), f.get("line", 0)))


def mechanical_merge(outcomes: list[Outcome], note: str) -> Merged:
    """Exact-duplicate removal only: what the report falls back to."""
    seen: dict[tuple[str, int, str], dict[str, Any]] = {}
    for o in sorted(outcomes, key=unit_order):  # the first copy in plan order, not finish order
        for f in (o.result or {}).get("findings") or []:
            key = (f.get("file", ""), int(f.get("line", 0) or 0), f.get("summary", "").strip().lower())
            if key in seen:
                seen[key]["units"].append(o.unit.id)
            else:
                seen[key] = {**f, "units": [o.unit.id]}
    findings = _sort_findings(list(seen.values()))
    counts = {s: sum(f.get("severity") == s for f in findings) for s in SEVERITIES}
    reviewed = sum(o.reviewed for o in outcomes)
    failed = len(outcomes) - reviewed
    if findings:
        verdict = f"{len(findings)} findings ({', '.join(f'{v} {k}' for k, v in counts.items())}), not merged or re-checked."
    elif not reviewed:
        verdict = "Nothing was reviewed: " + ("every unit failed." if failed else "the plan had no units.")
    else:
        verdict = f"The {reviewed} reviewed units found no defects."
    if findings or reviewed:
        if failed:
            verdict += f" {failed} units were not reviewed; see below."
    return Merged(verdict, findings, [], by_model=False, note=note)


async def merge(cfg: Config, the_plan: Plan, outcomes: list[Outcome]) -> Merged:
    if cfg.budget_reached:  # the merger is a group member too: it would be stopped at once
        return mechanical_merge(
            outcomes, "The review's budget was reached, so the findings were not merged: they are listed as the units reported them."
        )
    if not any((o.result or {}).get("findings") for o in outcomes):
        return mechanical_merge(outcomes, "")
    if not the_plan.session_id:
        return mechanical_merge(outcomes, "The planner's session id was not reported, so the findings were not merged.")
    cfg.log(f"merge: resuming planner session {the_plan.session_id}")
    run = await _run_with_retry(
        cfg, "merge", MERGER, merge_input(outcomes), model=cfg.merger_model, resume=the_plan.session_id
    )
    if run.result is None:
        cfg.log(f"merge: failed ({node.describe_exit(run.exit_code)}): {run.reason}; listing findings unmerged")
        return mechanical_merge(outcomes, f"The merge step failed ({node.describe_exit(run.exit_code)}: {run.reason}); findings are listed as the units reported them.")
    r = run.result
    cfg.log(f"merge: {len(r.get('findings', []))} findings, {len(r.get('dropped', []))} dropped")
    return Merged(
        r.get("verdict", ""),
        _sort_findings(list(r.get("findings", []))),
        list(r.get("dropped", [])),
        by_model=True,
        note="Merged on the last round; the merge may be partial." if run.exit_code == node.TURN_CEILING else "",
    )
