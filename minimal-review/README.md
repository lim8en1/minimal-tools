# minimal-review

A multi-agent code review built on minimal's headless node mode, modelled on
its bundled `review-lead` preset, with the orchestration moved out of the
model and into Python:

```
request ──▶ review-planner ──▶ review-node × N (parallel, -j) ──▶ review-merger ──▶ report
              (session S)                                         (resumes S)
```

1. **Plan** -- `review-planner` turns the request into a range and up to
   `--max-units` units (a few files each, plus a contracts unit), and lists
   what it left out, with paths and why. A unit path that does not exist on
   disk is dropped before anything runs (a unit left with none is not run, and
   is listed as left out); a plan using all `-n` units while leaving things
   out gets a warning to raise `-n` or narrow the request.
2. **Review** -- one `minimal run --agent review-node` process per unit, at most
   `--concurrency` at once. Outcomes follow `review-lead`'s rules:
   - JSON on stdout is the result whatever the exit code; paths it lists as
     `not_covered` get one follow-up unit (whose own leftovers stay uncovered),
     after the same existence check (an entry that is not a path is ignored);
   - exit 2/6 without a result, or `--unit-timeout`: split the unit's paths in
     two (a unit of one directory is first expanded to its entries on disk, hidden ones skipped)
     -- the halves are never split again,
     though they may be relaunched once after an error, like any unit;
   - exit 3/69: relaunch once after `--retry-delay`; any other code: relaunch
     once at once; exit 7/65, exit 8 (a plugin stopped it: a spend limit or a
     looping response, which a relaunch would meet again), or a
     `--minimal-bin` that cannot start (127): not reviewed, with the reason.
3. **Merge** -- `minimal run --resume S --agent review-merger`: the planner's own
   session, so the merger has the plan in context, with its own preset and
   output schema. It dedupes, merges findings sharing a cause, re-reads the
   lines behind blocking findings and unverified major ones, and drops what
   does not hold up. Skipped
   when no unit found anything; if it fails, findings are listed unmerged
   (exact duplicates removed).
4. **Report** -- `<repo>/.minimal/code-reviews/<YYYYMMDD>/<report_name>.md`: a header
   (in a git repository, naming the code state reviewed: the range as `git
   rev-parse` resolved it when the review started, or the commit checked out
   and whether the tree had uncommitted changes), a short verdict, the findings by severity (minor ones as one line
   each), and coverage per file -- full, partial (a directory: the files
   not reached), or not reviewed (why) -- plus **Limits**: what the reviewers
   could not check (review-node's `limits`, and any prose a reviewer wrote in
   `not_covered`, where only paths belong).
   `--full-report` adds minor findings'
   detail, the reporting units, and what each unit checked. A `.json` beside
   it always has all of that, with the plan, each unit's brief, attempts, session ids and raw
   result. stdout gets the report path and the blocking/major findings.

### Session groups

A review's sessions -- the planner, every node, the merge -- form one minimal
session group, shown as one row in the session picker under the review's
request: `minimal group create --tool minimal-review --title "<request>"
--retention runs` before planning, `--group <id>` on every run, and `minimal
group finish --status ok|partial|failed --output <report.md>` on every way
out, an interrupt included. It needs a minimal with session groups; an older
one is refused. A group error at run time is a warning (shown even with
`-q`): the review runs ungrouped -- unless `--max-usd` was given, which needs
the group to be enforced, so the review does not start. `--no-group` turns
grouping off; `--retention CLASS` sets the group's class. `--plan-only`
creates no group.

`--max-usd X` is the group's budget (`cost-tracker.group_max_usd`, inherited
by every member). A run that meets it is stopped (`[stopped
cost-tracker.group_budget]`); after that no further unit starts and the merge
is skipped -- the units not started are listed as not reviewed, and the run is
partial. Parallel units can overshoot the cap by the requests they already
have in flight. The review's cost (`cost-tracker totals` for the group) goes
in the report header, the JSON (`cost`, with each member's share) and the
summary line; `>= $X` means some turn could not be priced.

### Without git

Git is optional. In a plain directory, or with no git installed, the planner
maps the files with the `glob` and `grep_files` tools and plans the files as they are
(range `""`); the reviewers read them whole. Where git is there, it only adds:
commit ranges to review, and the code state in the report header (the range
as `git rev-parse` resolved it, or the commit checked out and whether the
tree had uncommitted changes) -- left out without git.

## Install

Needs [minimal](https://github.com/lim8en1/minimal) with the same major and
minor version (minimal-review 1.2.x: minimal 1.2.x; `main`: minimal's
`main`), and Python 3.10+.

```sh
uv tool install "git+https://github.com/lim8en1/minimal-tools@v1.2.0#subdirectory=minimal-review"
# or, from a checkout of minimal-tools: uv tool install ./minimal-review
minimal-review --install-presets          # review-planner, review-merger -> ~/.config/minimal/agents/
```

`review-node` ships with minimal (seeded into the config dir from
`bundled/agents/`). The presets go in the config dir, not the project's
`.minimal/agents/`: a project-local preset may only narrow permissions, so its
read-only bash allows would ask, and headless runs deny every ask. The
minimal server caches a preset once it has resolved it: after updating one
(`--install-presets --force`), restart the server, or it keeps running the old
version.
`--install-presets` never overwrites an edited copy unless `--force` (which
keeps a `.bak`).

## Use

```sh
minimal-review                                   # "Review this repository."
minimal-review main..HEAD
minimal-review the uncommitted changes -j 2
minimal-review "src/server for races and lock ordering" -n 8
minimal-review --planner-model P/fast-model --worker-model P/smart-model --merger-model P/smart-model
minimal-review --plan-only main..HEAD            # print the plan JSON; no reviewers, nothing kept
```

| Option | Default | |
|---|---|---|
| `-j, --concurrency N` | 4 | reviewers at once; they share one provider, so more mostly buys rate limits |
| `-n, --max-units N` | 12 | most units in the plan; the rest is listed as left out |
| `-m, --model P/M` | minimal's `default_model` | every node |
| `--planner-model P/M` | `--model` | planning; a fast model can do, but its unit intents are all a reviewer knows |
| `--merger-model P/M` | `--model` | the merge: resumes the planner's session on this model |
| `--worker-model P/M` | `--model` | the review-node workers |
| `-C, --workdir DIR` | `.` | repository to review (its git root is used) |
| `-o, --output PATH` | `.minimal/code-reviews/<YYYYMMDD>/<report_name>.md` | report path; never overwrites when defaulted. The JSON goes beside it: `x.md` → `x.json`, any other name → `<name>.json` |
| `--unit-timeout S` | none | cancel and split a unit that runs longer |
| `--retry-delay S` | 60 | wait before relaunching after a provider/server error |
| `--no-group` | | do not group the review's sessions |
| `--retention CLASS` | `runs` | retention class of the session group |
| `--max-usd USD` | none | the whole review's budget (needs the group) |
| `--minimal-bin CMD` | `$MINIMAL_BIN` or `minimal` | shell-split, e.g. `"python3 fake.py"` |
| `--plan-only` | | print the plan as JSON; run no reviewers, create no group, and keep no session (the planner runs with retention `scratch`) |
| `--full-report` | | put minor details, reporting units and per-unit checks in the markdown |
| `--install-presets [--force]` | | install the presets and exit |
| `--no-preset-check` | | skip checking the presets are in the config dir |
| `-q, --quiet` | | no progress on stderr; warnings and errors still print |
| `--version` | | |

Exit codes: 0 reviewed · 1 failed (planning, presets missing, nothing reviewed) · 2 usage ·
3 partial (units not reviewed, paths no unit reached, or the merge fell back
or stopped on its last round) · 130 interrupted. If the report cannot be written, the review is
printed to stdout as JSON (exit 1).
Ctrl-C or SIGTERM cancels the running nodes' turns (SIGINT through the
protocol); after planning, it writes a partial report of the units that
finished (no further model call), and closes the group as `partial` with that
report, or `failed` when nothing was reviewed. It exits 130.

## Develop

```sh
uv run --group dev pytest      # offline: tests/fake_minimal.py stands in for minimal
```

## License

Apache License 2.0 -- see the repository's [LICENSE](../LICENSE) and [NOTICE](../NOTICE).
