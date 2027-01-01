"""minimal-review: a multi-agent code review on minimal's headless node mode.

  request -> review-planner -> review-node per unit (parallel) ->
  review-merger on the planner's session -> report
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import shlex
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

from minimal_core import groups

from . import __version__, pipeline, presets, report

DEFAULT_REQUEST = "Review this repository."

EXIT_OK = 0
EXIT_FAILED = 1  # also: nothing was reviewed
EXIT_PARTIAL = 3  # units or paths not reviewed, or the merge fell back or ran out of rounds
EXIT_INTERRUPTED = 130


def _positive_int(s: str) -> int:
    v = int(s)
    if v < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return v


def _positive_float(s: str) -> float:
    v = float(s)
    if not math.isfinite(v) or v <= 0:
        raise argparse.ArgumentTypeError("must be a positive number")
    return v


def _non_negative_float(s: str) -> float:
    v = float(s)
    if not math.isfinite(v) or v < 0:
        raise argparse.ArgumentTypeError("must be zero or a positive number")
    return v


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="minimal-review",
        description="Plan a code review, run one headless review-node per unit in parallel, "
        "merge the results on the planner's session, and write a report.",
        epilog="Exit codes: 0 reviewed, 1 failed, 2 usage, 3 partial (units or paths not reviewed, or the merge "
        "fell back or ran out of rounds), 130 interrupted.",
    )
    p.add_argument("request", nargs="*", help=f"what to review, free-form (default: {DEFAULT_REQUEST!r}); "
                   "e.g. 'main..HEAD', 'the uncommitted changes', 'src/auth for races'")
    p.add_argument("-j", "--concurrency", type=_positive_int, default=4, help="reviewers running at once (default 4)")
    p.add_argument("-n", "--max-units", type=_positive_int, default=12, help="most units the plan may have (default 12)")
    p.add_argument("-m", "--model", help="PROVIDER/MODEL for every node (default: minimal's default_model)")
    p.add_argument("--planner-model", metavar="PROVIDER/MODEL", help="model for planning (default: --model)")
    p.add_argument("--merger-model", metavar="PROVIDER/MODEL",
                   help="model for the merge, which resumes the planner's session on it (default: --model)")
    p.add_argument("--worker-model", metavar="PROVIDER/MODEL",
                   help="model for the review-node workers (default: --model)")
    p.add_argument("-C", "--workdir", default=".", help="repository to review (default: the current directory)")
    p.add_argument("-o", "--output", help="report path (default: <repo>/.minimal/code-reviews/<YYYYMMDD>/<report_name>.md; a .json is written beside it)")
    p.add_argument("--unit-timeout", type=_positive_float, metavar="SECONDS",
                   help="cancel a reviewer after this long and split its unit (default: none)")
    p.add_argument("--retry-delay", type=_non_negative_float, default=60.0, metavar="SECONDS",
                   help="wait before relaunching after a provider or server error (default 60)")
    p.add_argument("--full-report", action="store_true",
                   help="also put minor findings' detail, reporting units and each unit's checks in the markdown "
                   "(the .json always has them)")
    p.add_argument("--plan-only", action="store_true",
                   help="print the plan as JSON and stop; keeps nothing (no group, the planner's session is not retained)")
    p.add_argument("--no-group", action="store_true",
                   help="do not put the review's sessions in a minimal session group")
    p.add_argument("--retention", default="runs", metavar="CLASS",
                   help="retention class of the session group (default: runs)")
    p.add_argument("--max-usd", type=_positive_float, metavar="USD",
                   help="cap the whole review's spend (the session group's budget): once reached, "
                   "no further unit starts and the run is partial")
    p.add_argument("--minimal-bin", default=os.environ.get("MINIMAL_BIN", "minimal"),
                   help="the minimal command, shell-split (default: $MINIMAL_BIN or 'minimal')")
    p.add_argument("--install-presets", action="store_true",
                   help=f"install {', '.join(presets.SHIPPED)} into {presets.config_dir() / 'agents'} and exit")
    p.add_argument("--force", action="store_true", help="with --install-presets: replace edited copies (keeps a .bak)")
    p.add_argument("--no-preset-check", action="store_true", help="skip checking that the presets are installed")
    p.add_argument("-q", "--quiet", action="store_true", help="no progress on stderr")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def _repo_root(workdir: str) -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "--show-toplevel"], cwd=workdir, capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return str(Path(workdir).resolve())


async def _run(
    args: argparse.Namespace, cfg: pipeline.Config, request: str, group: groups.Group | None, state: dict[str, Any]
) -> int:
    the_plan = await pipeline.plan(cfg, request)
    if args.plan_only:
        print(json.dumps(the_plan.__dict__, indent=2))
        return EXIT_OK
    if not the_plan.units:
        cfg.log("plan: no units -- nothing to review")
    # The code state the reviewers are given, taken before the first one starts.
    snapshot = report.git_snapshot(cfg.workdir, the_plan.range)
    outcomes: list[pipeline.Outcome] = []
    pending: dict[str, pipeline.Unit] = {}
    interrupted = False
    try:
        await pipeline.review(cfg, the_plan, outcomes, pending)
        merged = await pipeline.merge(cfg, the_plan, outcomes)
    except asyncio.CancelledError:
        # Ctrl-C or SIGTERM after planning: keep what finished, without another model call.
        interrupted = True
        done = sum(o.reviewed for o in outcomes)
        outcomes.extend(pipeline.Outcome(u, None, None, "interrupted before it finished") for u in pending.values())
        cfg.warn(f"interrupted: writing a partial report ({done} of {len(the_plan.units)} planned units reviewed)")
        merged = pipeline.mechanical_merge(
            outcomes, f"Interrupted: {done} of {len(the_plan.units)} planned units were reviewed; "
            "findings are listed as the units reported them."
        )

    date = report.today()
    # One directory per day, so many reviews over many days stay findable.
    day_dir = Path(cfg.workdir) / ".minimal" / "code-reviews" / date.replace("-", "")
    md_path = Path(args.output) if args.output else day_dir / f"{the_plan.report_name}.md"
    if not args.output:
        md_path = report.unique_path(md_path)
    # report.md -> report.json; any other name (out.json, out.txt) gets .json appended,
    # so the JSON never overwrites the markdown or an unrelated <stem>.json.
    json_path = md_path.with_suffix(".json") if md_path.suffix == ".md" else md_path.with_name(md_path.name + ".json")
    data = report.to_json(request, the_plan, outcomes, merged, date, snapshot)
    if group:
        data["group"] = {"id": group.id, "name": group.name, "title": group.title}
    cost = groups.cost(cfg.minimal_cmd, cfg.workdir, group, cfg.log, cfg.warn) if group else None
    data["cost"] = cost
    target = md_path
    try:
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(
            report.render_markdown(
                request, the_plan, outcomes, merged, date, full=args.full_report, snapshot=snapshot, cost=cost
            ),
            encoding="utf-8",
        )
        target = json_path
        json_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        state["report"] = md_path
        state["reviewed"] = sum(o.reviewed for o in outcomes)
    except OSError as e:
        # Do not lose a finished review to a bad path: the JSON goes to stdout.
        print(f"minimal-review: cannot write {target}: {e}; the review follows as JSON", file=sys.stderr)
        print(json.dumps(data, indent=2))
        return EXIT_FAILED

    # The reply: where the review is, and what blocks.
    print(md_path)
    if interrupted:
        print(f"  interrupted: {state['reviewed']} of {len(the_plan.units)} planned units reviewed")
        return EXIT_INTERRUPTED
    top = [f for f in merged.findings if f.get("severity") in ("blocking", "major")]
    for f in top:
        line = f.get("line") or 0
        loc = f"{f.get('file')}:{line}" if line else f.get("file")
        print(f"  [{f.get('severity')}] {loc} -- {f.get('summary')}")
    minor = len(merged.findings) - len(top)
    not_reviewed = sum(not o.reviewed for o in outcomes)
    # Paths no unit reached -- a unit's leftovers its follow-up missed too -- make it partial.
    unreached = sum(st != report.FULL for st, _ in report.file_coverage(outcomes).values())
    tail = [f"{len(top)} blocking/major", f"{minor} minor"]
    if cost:
        tail.append(f"cost {report.money(cost)}")
    if cfg.budget_reached:
        tail.append("budget reached")
    if not_reviewed:
        tail.append(f"{not_reviewed} units not reviewed")
    if unreached:
        tail.append(f"{unreached} paths not fully reviewed")
    if merged.note:
        tail.append("merge: " + merged.note)
    print("  " + ", ".join(tail))
    merge_partial = bool(merged.note)  # fell back to unmerged, or submitted on its last round
    if not any(o.reviewed for o in outcomes):
        return EXIT_FAILED  # nothing was reviewed: never report that as clean
    return EXIT_PARTIAL if not_reviewed or unreached or merge_partial else EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.install_presets:
        lines, ok = presets.install(force=args.force)
        for line in lines:
            print(line)
        print("A running minimal server keeps the presets it has already loaded: restart it "
              "(minimal-server) so an updated preset takes effect.")
        return EXIT_OK if ok else EXIT_FAILED

    log = (lambda _msg: None) if args.quiet else (lambda msg: print(f"[minimal-review] {msg}", file=sys.stderr, flush=True))

    if not args.no_preset_check:
        errors, warnings = presets.check()
        for w in warnings:  # not through `log`: -q silences progress, not warnings
            print(f"minimal-review: warning: {w}", file=sys.stderr)
        if errors:
            for e in errors:
                print(f"minimal-review: {e}", file=sys.stderr)
            return EXIT_FAILED

    if args.max_usd is not None and (args.no_group or args.plan_only):
        parser.error("--max-usd is the session group's budget: it cannot go with --no-group or --plan-only")  # exits 2

    workdir = Path(args.workdir)
    if not workdir.is_dir():
        parser.error(f"no such directory: {workdir}")  # exits 2

    try:
        minimal_cmd = shlex.split(args.minimal_bin)
    except ValueError as e:
        minimal_cmd, err = [], str(e)
    else:
        err = "empty command"
    if not minimal_cmd:
        print(f"minimal-review: bad --minimal-bin {args.minimal_bin!r}: {err}", file=sys.stderr)
        return EXIT_FAILED

    cfg = pipeline.Config(
        minimal_cmd=minimal_cmd,
        workdir=_repo_root(str(workdir)),
        concurrency=args.concurrency,
        max_units=args.max_units,
        planner_model=args.planner_model or args.model,
        merger_model=args.merger_model or args.model,
        worker_model=args.worker_model or args.model,
        unit_timeout=args.unit_timeout,
        retry_delay=args.retry_delay,
        log=log,
    )
    request = " ".join(args.request).strip() or DEFAULT_REQUEST
    # --plan-only keeps nothing: no group, and the planner's session is purged when it ends.
    grouped = not (args.no_group or args.plan_only)
    if args.plan_only:
        cfg.planner_retention = "scratch"
    state: dict[str, Any] = {"report": None, "reviewed": 0}
    code = EXIT_FAILED
    group: groups.Group | None = None
    # SIGTERM stops the review the way Ctrl-C does -- children cancelled, a partial
    # report, the group closed -- and Ctrl-C works even where the caller started
    # us with SIGINT ignored (a background job of a non-interactive shell).
    # Installed before the group exists, and the group made inside the try, so
    # no signal between its creation and the run can leave it open.
    previous_int = signal.signal(signal.SIGINT, signal.default_int_handler)
    previous_term = signal.signal(signal.SIGTERM, lambda *_: signal.raise_signal(signal.SIGINT))
    try:
        group = groups.create(
            cfg.minimal_cmd, cfg.workdir, "minimal-review", args.retention, groups.title_for(request), log,
            max_usd=args.max_usd, warn=cfg.warn,
        ) if grouped else None
        if grouped and group is None and args.max_usd is not None:
            # The budget lives on the group: without one, nothing would enforce it.
            print("minimal-review: --max-usd needs the session group, which could not be created; "
                  "not starting the review", file=sys.stderr)
        else:
            cfg.group_id = group.id if group else None
            code = asyncio.run(_run(args, cfg, request, group, state))
    except groups.Unsupported as e:
        print(f"minimal-review: minimal refused the group command ({e}); a minimal with session "
              "groups is needed, or pass --no-group", file=sys.stderr)
        code = EXIT_FAILED
    except pipeline.PipelineError as e:
        print(f"minimal-review: {e}", file=sys.stderr)
        code = EXIT_FAILED
    except KeyboardInterrupt:
        print("minimal-review: interrupted", file=sys.stderr)
        code = EXIT_INTERRUPTED
    finally:
        # Every way out closes the group, so the server never waits on it; a
        # second Ctrl-C or SIGTERM must not cut that short.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        try:
            if group:
                if code == EXIT_INTERRUPTED:
                    status = "partial" if state["report"] and state["reviewed"] else "failed"
                else:
                    status = {EXIT_OK: "ok", EXIT_PARTIAL: "partial"}.get(code, "failed")
                output = str(state["report"].resolve()) if state["report"] else None
                groups.finish(cfg.minimal_cmd, cfg.workdir, group, status, output, log, cfg.warn)
        finally:
            signal.signal(signal.SIGINT, previous_int)
            signal.signal(signal.SIGTERM, previous_term)
    return code


if __name__ == "__main__":
    sys.exit(main())
