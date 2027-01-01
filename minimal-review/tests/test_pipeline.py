import json
import subprocess
import sys
from pathlib import Path

import pytest

from minimal_review import cli

FAKE = Path(__file__).with_name("fake_minimal.py")


@pytest.fixture
def env(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    monkeypatch.setenv("FAKE_DIR", str(state))

    def run(units, *extra, make_paths=True, **plan_extra):
        (state / "calls.jsonl").unlink(missing_ok=True)
        if make_paths:  # unit paths must exist to be dispatched; directories are made by their tests
            paths = [p for u in units for p in u["paths"]]
            for p in paths + (["partial-rest"] if any("partial" in p for p in paths) else []):
                if not (repo / p).exists():
                    (repo / p).parent.mkdir(parents=True, exist_ok=True)
                    (repo / p).write_text(p)
        plan = {"report_name": "Test Topic!", "range": "main..HEAD", "purpose": "i", "units": units, "left_out": [], **plan_extra}
        (state / "plan.json").write_text(json.dumps(plan))
        out = tmp_path / "review.md"
        code = cli.main([
            "-q", "--no-preset-check", "--retry-delay", "0",
            "--minimal-bin", f"{sys.executable} {FAKE}",
            "-C", str(repo), "-o", str(out), *extra,
        ])
        log = state / "calls.jsonl"
        all_calls = [json.loads(ln) for ln in log.read_text().splitlines()] if log.exists() else []
        run.group_calls = [c["args"] for c in all_calls if c["agent"] == "group"]
        run.plugin_calls = [c["args"] for c in all_calls if c["agent"] == "plugin"]
        calls = [c for c in all_calls if c["agent"] not in ("group", "plugin")]
        data = json.loads(out.with_suffix(".json").read_text()) if out.with_suffix(".json").exists() else None
        return code, calls, data, out

    run.repo = repo
    return run


def unit(name, *paths):
    return {"name": name, "paths": list(paths), "topics": ["bugs"], "intent": f"intent {name}"}


def by_id(data):
    return {u["id"]: u for u in data["units"]}


def test_happy_path_merges_on_planner_session(env):
    code, calls, data, out = env([unit("a", "a.c"), unit("b", "b.c")], "-m", "p/m")
    assert code == 0
    assert [c["agent"] for c in calls].count("review-node") == 2
    merge = [c for c in calls if c["agent"] == "review-merger"]
    assert len(merge) == 1 and merge[0]["resume"] == "S-plan" and merge[0]["model"] == "p/m"
    # the merger's input matches review-merger's input_schema
    m = merge[0]["input"]
    assert set(m) == {"results", "not_reviewed"} and m["not_reviewed"] == []
    assert [set(r) for r in m["results"]] == [{"unit", "scope", "findings"}] * 2
    assert {r["scope"] for r in m["results"]} == {"a.c", "b.c"}
    # the planner's input matches review-planner's input_schema
    assert calls[0]["input"] == {"request": "Review this repository.", "max_units": 12}
    dup = [f for f in data["findings"] if f["summary"] == "dup"]
    assert len(dup) == 1 and sorted(dup[0]["units"]) == ["u01-a", "u02-b"]
    # briefs match review-node's input_schema exactly
    brief = next(c for c in calls if c["agent"] == "review-node")["input"]
    assert set(brief) == {"paths", "range", "topics", "intent"} and brief["range"] == "main..HEAD"
    text = out.read_text()
    assert "# Review: test-topic" in text
    assert data["verdict"] == "merged" and "\nmerged\n" in text  # the merger's verdict, as the report shows it
    # compact by default: minor details, reporting units and checks only in --full-report
    assert "read a.c" not in text and "u01-a" not in text


def test_failures_retries_splits_and_followups(env):
    code, calls, data, _ = env([
        unit("f", "fail.c"),
        unit("big", "big1.c", "big2.c"),
        unit("flaky", "flaky.c"),
        unit("part", "partial.c"),
        unit("rej", "reject.c"),
        unit("brk", "broken.c"),
    ])
    assert code == 3  # partial: some units not reviewed
    units = by_id(data)
    assert not units["u01-f"]["reviewed"] and "reported failure" in units["u01-f"]["reason"]
    assert "u02-big" not in units and units["u02-big.1"]["reviewed"] and units["u02-big.2"]["reviewed"]
    assert units["u03-flaky"]["reviewed"] and len(units["u03-flaky"]["attempts"]) == 2
    assert units["u04-part+rest"]["brief"]["paths"] == ["partial-rest"]
    assert "u04-part+rest+rest" not in units  # a follow-up's not_covered stays uncovered
    assert not units["u05-rej"]["reviewed"] and "rejected" in units["u05-rej"]["reason"]
    assert not units["u06-brk"]["reviewed"] and "failed twice" in units["u06-brk"]["reason"]
    # 7 and 65 are not retried
    assert sum(c["input"].get("paths") == ["fail.c"] for c in calls) == 1
    assert sum(c["input"].get("paths") == ["reject.c"] for c in calls) == 1


def test_unsplittable_too_big_unit(env):
    code, _, data, _ = env([unit("big", "big1.c", "big2.c")], "--unit-timeout", "60")
    assert code == 0  # split succeeds
    _, _, data, _ = env([unit("slow", "slow.c")], "--unit-timeout", "1")
    u = by_id(data)["u01-slow"]
    assert not u["reviewed"] and "timed out" in u["reason"]


def test_no_findings_skips_merger(env):
    code, calls, data, out = env([unit("c", "clean.c")])
    assert code == 0
    assert not any(c["agent"] == "review-merger" for c in calls)
    assert "found no defects" in out.read_text()


def test_merge_failure_falls_back(env, monkeypatch):
    monkeypatch.setenv("FAKE_MERGE_FAIL", "1")
    code, calls, data, _ = env([unit("a", "a.c"), unit("b", "b.c")])
    assert code == 3
    assert sum(c["agent"] == "review-merger" for c in calls) == 2  # one relaunch
    assert not data["merged_by_model"] and "merge step failed" in data["note"]
    assert len([f for f in data["findings"] if f["summary"] == "dup"]) == 1


def test_max_units_enforced(env):
    _, calls, data, _ = env([unit(str(i), f"{i}.c") for i in range(5)], "-n", "2", "-j", "1")
    assert sum(c["agent"] == "review-node" for c in calls) == 2
    assert len(data["plan"]["left_out"]) == 3


def test_plan_failure(env, monkeypatch):
    monkeypatch.setenv("FAKE_PLAN_FAIL", "1")
    code, calls, data, _ = env([])
    assert code == 1 and data is None


def test_plan_only(env, capsys):
    code, calls, _, _ = env([unit("a", "a.c")], "--plan-only")
    assert code == 0 and [c["agent"] for c in calls] == ["review-planner"]
    assert json.loads(capsys.readouterr().out)["session_id"] == "S-plan"


def test_planner_and_worker_models(env):
    _, calls, _, _ = env([unit("a", "a.c"), unit("b", "b.c")], "-m", "p/default", "--worker-model", "p/cheap")
    models = {(c["agent"], c["model"]) for c in calls}
    assert models == {("review-planner", "p/default"), ("review-node", "p/cheap"), ("review-merger", "p/default")}
    _, calls, _, _ = env([unit("a", "a.c"), unit("b", "b.c")], "--planner-model", "p/fast", "--merger-model", "p/smart")
    models = {(c["agent"], c["model"]) for c in calls}
    assert models == {("review-planner", "p/fast"), ("review-node", None), ("review-merger", "p/smart")}
    # each role falls back to --model, not to another role's model
    _, calls, _, _ = env([unit("a", "a.c"), unit("b", "b.c")], "-m", "p/m", "--planner-model", "p/fast")
    models = {(c["agent"], c["model"]) for c in calls}
    assert models == {("review-planner", "p/fast"), ("review-node", "p/m"), ("review-merger", "p/m")}


def test_empty_plan_is_not_a_clean_review(env):
    code, _, data, out = env([])
    assert code == 1
    assert "Nothing was reviewed" in out.read_text()


def test_missing_minimal_binary(tmp_path, capsys):
    code = cli.main(["-q", "--no-preset-check", "--retry-delay", "0", "--minimal-bin", str(tmp_path / "nope"), "-C", str(tmp_path)])
    assert code == 1
    err = capsys.readouterr().err
    assert "cannot run" in err and "exit 127" in err


def test_bad_minimal_bin_quoting(tmp_path, capsys):
    assert cli.main(["-q", "--no-preset-check", "--minimal-bin", "'unbalanced", "-C", str(tmp_path)]) == 1
    assert "bad --minimal-bin" in capsys.readouterr().err


def test_other_exit_codes(env):
    code, calls, data, _ = env([
        unit("nores", "nores1.c", "nores2.c"),
        unit("noserver", "noserver.c"),
        unit("stop", "stop8.c"),
        unit("ceil", "ceiling.c"),
    ])
    assert code == 3  # u03-stop is not reviewed
    units = by_id(data)
    assert {"u01-nores.1", "u01-nores.2"} <= set(units)  # exit 6: split
    assert len(units["u02-noserver"]["attempts"]) == 2  # exit 69: relaunched
    assert len(units["u03-stop"]["attempts"]) == 1 and not units["u03-stop"]["reviewed"]  # exit 8: not relaunched
    assert "stopped by a plugin: spend limit" in units["u03-stop"]["reason"]
    assert units["u04-ceil"]["reviewed"] and units["u04-ceil"]["exit_code"] == 2  # result on the last round


def test_split_expands_a_directory(env):
    d = env.repo / "bigdir"
    d.mkdir()
    (d / "x.c").write_text("x")
    (d / "y.c").write_text("y")
    subprocess.run(["git", "add", "."], cwd=env.repo, check=True)
    code, _, data, _ = env([unit("dir", "bigdir")], range="")
    assert code == 0
    units = by_id(data)
    assert units["u01-dir.1"]["brief"]["paths"] == ["bigdir/x.c"]
    assert units["u01-dir.2"]["brief"]["paths"] == ["bigdir/y.c"]


def test_full_report(env):
    _, _, _, out = env([unit("a", "a.c"), unit("b", "b.c")], "--full-report")
    text = out.read_text()
    assert "read a.c" in text and "u01-a, u02-b" in text  # checks and reporting units


def test_coverage_section(env):
    _, _, _, out = env([unit("a", "a.c"), unit("f", "fail.c"), unit("c", "ceiling.c"), unit("p", "partial.c")])
    text = out.read_text().split("## Coverage", 1)[1]
    # partial.c itself was covered (its leftover was not); ceiling.c's unit submitted
    # on its last round with nothing in not_covered, so it reached the file
    assert "**Full:** `a.c`, `ceiling.c`, `partial.c`" in text
    assert "last round" not in text and "checked:" not in text
    assert "- `fail.c` -- u02-f: reviewer reported failure: paths missing" in text
    # the follow-up reached partial-rest but listed it again as not covered
    assert "- `partial-rest` -- not reached by u04-p+rest" in text


def test_output_json_never_clobbers(env, tmp_path):
    _, _, _, out = env([unit("a", "a.c")], "-o", str(tmp_path / "out.json"))
    assert (tmp_path / "out.json").read_text().startswith("# Review")  # the markdown, as asked
    assert json.loads((tmp_path / "out.json.json").read_text())["findings"]


def _outcome(uid, paths, result=None, exit_code=0, reason=""):
    from minimal_review.pipeline import Outcome, Unit
    return Outcome(Unit(uid, paths, ["bugs"], ""), result, exit_code, reason)


def _res(not_covered=()):
    return {"scope": "", "checked": [], "not_covered": list(not_covered), "findings": []}


def test_coverage_directory_and_order():
    from minimal_review.report import file_coverage
    parent = _outcome("u01-src", ["src"], _res(["src/a.c", "src/b.c"]))
    follow = _outcome("u01-src+rest", ["src/a.c", "src/b.c"], _res(["src/b.c"]))
    # completion order must not matter
    for outcomes in ([parent, follow], [follow, parent]):
        cov = file_coverage(outcomes)
        assert cov["src/a.c"][0] == "full"
        assert cov["src"] == ("partial", "not reached: `src/b.c`")  # only what is still missing
        assert cov["src/b.c"] == ("not reviewed", "not reached by u01-src+rest")
    cov = file_coverage([parent, _outcome("u01-src+rest", ["src/a.c", "src/b.c"], _res())])
    assert cov["src"] == ("full", "")


def test_failed_unit_shown_when_its_paths_were_covered():
    from minimal_review.pipeline import Merged, Plan
    from minimal_review.report import render_markdown
    outcomes = [_outcome("u01-a", ["a.c"], _res()), _outcome("u02-contracts", ["a.c"], None, 7, "boom")]
    md = render_markdown("r", Plan("t", "", "", [], [], None), outcomes, Merged("", [], [], True), "d")
    assert "- u02-contracts -- boom" in md


def test_parse_result_skips_trailing_noise():
    from minimal_core.node import _parse_result
    assert _parse_result('{"a": 1}\nsome warning\n') == {"a": 1}
    assert _parse_result("no json here") is None


@pytest.mark.parametrize("flag,value", [("--unit-timeout", "nan"), ("--unit-timeout", "inf"), ("--retry-delay", "-1")])
def test_bad_numbers_are_usage_errors(flag, value):
    with pytest.raises(SystemExit) as e:
        cli.main([flag, value, "--no-preset-check"])
    assert e.value.code == 2


def test_force_install_keeps_every_backup(tmp_path, monkeypatch):
    from minimal_review import presets
    monkeypatch.setenv("MINIMAL_CONFIG_DIR", str(tmp_path))
    agents = tmp_path / "agents"
    presets.install()
    for edit in ("first edit", "second edit"):
        (agents / "review-planner.md").write_text(edit)
        presets.install(force=True)
    assert (agents / "review-planner.md.bak").read_text() == "first edit"
    assert (agents / "review-planner.md.bak.2").read_text() == "second edit"
    (agents / "review-merger.md").write_bytes(b"\xff\xfe")
    errors, _ = presets.check()
    assert any("cannot be read" in e for e in errors)


def test_default_report_path_is_per_day(env, monkeypatch):
    from minimal_review import report
    monkeypatch.setattr(report, "today", lambda: "2026-12-27")
    (env.repo / "a.c").write_text("a")
    (env.repo.parent / "state" / "plan.json").write_text(json.dumps(
        {"report_name": "day-check", "range": "", "purpose": "", "units": [unit("a", "a.c")], "left_out": []}))
    args = ["-q", "--no-preset-check", "--retry-delay", "0", "--minimal-bin", f"{sys.executable} {FAKE}", "-C", str(env.repo)]
    assert cli.main(args) == 0 and cli.main(args) == 0
    day = env.repo / ".minimal" / "code-reviews" / "20261227"
    assert sorted(p.name for p in day.iterdir()) == ["day-check-2.json", "day-check-2.md", "day-check.json", "day-check.md"]


def test_coverage_directory_full_covers_failed_child():
    from minimal_review.pipeline import Merged, Plan
    from minimal_review.report import file_coverage, render_markdown
    outcomes = [_outcome("u03-api", ["src/api.h"], None, 7, "boom"), _outcome("u01-src", ["src"], _res())]
    cov = file_coverage(outcomes)
    assert cov["src"] == ("full", "") and cov["src/api.h"] == ("full", "")  # u01 reviewed all of src
    md = render_markdown("r", Plan("t", "", "", [], [], None), outcomes, Merged("", [], [], True), "d")
    assert "**Other units not reviewed:**" in md and "- u03-api -- boom" in md


def test_coverage_shared_directory_needs_every_unit_to_miss():
    from minimal_review.report import file_coverage
    cov = file_coverage([_outcome("u01-a", ["src"], _res(["src/a.c"])), _outcome("u02-b", ["src"], _res(["src/b.c"]))])
    assert cov["src"] == ("full", "") and cov["src/a.c"] == ("full", "") and cov["src/b.c"] == ("full", "")
    cov = file_coverage([_outcome("u01-a", ["src"], _res(["src/a.c"])), _outcome("u02-b", ["src"], _res(["src/a.c"]))])
    assert cov["src"] == ("partial", "not reached: `src/a.c`")


def test_multiline_reasons_stay_on_one_line():
    from minimal_review.report import file_coverage
    cov = file_coverage([_outcome("u01-a", ["a.c"], None, 3, "error: boom\n  at line 2")])
    assert cov["a.c"] == ("not reviewed", "u01-a: error: boom at line 2")


def test_leftover_paths_make_the_run_partial(env):
    code, _, _, _ = env([unit("p", "partial.c")])  # its follow-up misses partial-rest again
    assert code == 3


def test_install_failure_exits_1(tmp_path, monkeypatch, capsys):
    (tmp_path / "not-a-dir").write_text("x")
    monkeypatch.setenv("MINIMAL_CONFIG_DIR", str(tmp_path / "not-a-dir"))
    assert cli.main(["--install-presets"]) == 1
    assert "cannot create it" in capsys.readouterr().out


def test_quiet_still_shows_preset_warnings(env, tmp_path, monkeypatch, capsys):
    from minimal_review import presets
    monkeypatch.setenv("MINIMAL_CONFIG_DIR", str(tmp_path / "cfg"))
    presets.install()
    (tmp_path / "cfg" / "agents" / "review-node.md").write_text("x")
    (tmp_path / "cfg" / "agents" / "review-planner.md").write_text("edited")
    (env.repo.parent / "state" / "plan.json").write_text(json.dumps(
        {"report_name": "q", "range": "", "purpose": "", "units": [unit("a", "a.c")], "left_out": []}))
    (env.repo / "a.c").write_text("a")  # so the only warning can be the preset's
    assert cli.main(["-q", "--plan-only", "--minimal-bin", f"{sys.executable} {FAKE}", "-C", str(env.repo)]) == 0
    assert "review-planner.md differs from the version this tool ships" in capsys.readouterr().err


def test_unique_path_keeps_the_json_pair_free(tmp_path):
    from minimal_review.report import unique_path
    (tmp_path / "r.json").write_text("{}")  # a leftover JSON without its markdown
    assert unique_path(tmp_path / "r.md") == tmp_path / "r-2.md"


def test_write_error_names_the_file_that_failed(env, tmp_path, capsys):
    (tmp_path / "x.json").mkdir()  # the JSON cannot be written; the markdown can
    code, _, _, _ = env([unit("a", "a.c")], "-o", str(tmp_path / "x.md"))
    assert code == 1 and f"cannot write {tmp_path / 'x.json'}" in capsys.readouterr().err


def test_group_line_stays_out_of_reasons():
    from minimal_core.node import NodeRun
    run = NodeRun(7, None, "[session S1]\n[group 01GROUP minimal-review-2026-12-28]\npaths missing\n", "S1")
    assert run.reason == "paths missing"



def _commit(repo, name):
    (repo / name).write_text(name)
    subprocess.run(["git", "add", name], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", name], cwd=repo, check=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()


def test_snapshot_resolves_the_range(env):
    _commit(env.repo, "a.c")  # the unit's own file, committed: the tree stays clean
    c1 = _commit(env.repo, "one.c")
    c2 = _commit(env.repo, "two.c")
    _, _, data, out = env([unit("a", "a.c")], range=f"{c1[:7]}..HEAD")
    assert data["snapshot"] == {"head": c2, "dirty": False, "range_resolved": [c2, "^" + c1]}
    assert f"`{c1[:7]}..HEAD` = `{c2[:7]} ^{c1[:7]}`" in out.read_text().splitlines()[2]


def test_snapshot_without_range_marks_uncommitted_changes(env):
    c1 = _commit(env.repo, "one.c")
    (env.repo / "one.c").write_text("edited")
    _, _, data, out = env([unit("a", "a.c")], range="")
    assert data["snapshot"] == {"head": c1, "dirty": True}
    assert f"files as they are at `{c1[:7]}` (with uncommitted changes)" in out.read_text()


def test_snapshot_failures_leave_fields_out(env):
    # no commits yet, and a range git cannot resolve: nothing breaks, nothing is made up
    _, _, data, out = env([unit("a", "a.c")], range="no-such..HEAD")
    assert "head" not in data["snapshot"] and "range_resolved" not in data["snapshot"]
    assert "`no-such..HEAD` ·" in out.read_text()
    _, _, data, _ = env([unit("a", "a.c")], range="--output=x")
    assert "range_resolved" not in data["snapshot"]



def test_bogus_unit_is_not_dispatched(env):
    (env.repo / "a.c").write_text("a")
    code, calls, data, _ = env([unit("a", "a.c"), unit("tmp", "x")], make_paths=False)
    assert all(c["input"].get("paths") != ["x"] for c in calls if c["agent"] == "review-node")
    assert [u["id"] for u in data["units"]] == ["u01-a"]
    assert {"paths": [], "why": "unit 'tmp' planned with paths that do not exist: x"} in data["plan"]["left_out"]


def test_prose_in_not_covered_gets_no_follow_up(env):
    code, calls, data, out = env([unit("p", "prosey.c")])
    u = by_id(data)
    assert list(u) == ["u01-p"]  # no +rest unit for a sentence
    assert u["u01-p"]["result"]["not_covered"] == [] and len(u["u01-p"]["result"]["not_covered_invalid"]) == 1
    coverage = out.read_text().split("## Coverage", 1)[1]
    assert "`foo.c" not in coverage  # not listed as a path ...
    assert "**Limits** (what the reviewers could not check):\n\n- u01-p -- foo.c (path does not exist in working tree; likely refers to bar.c)" in coverage


def test_plan_at_the_cap_warns(env, capsys):
    code, _, data, _ = env([unit("a", "a.c"), unit("b", "b.c")], "-n", "1")
    assert [u["id"] for u in data["units"]] == ["u01-a"]
    assert any("over --max-units 1" in e["why"] for e in data["plan"]["left_out"])
    assert "all 1 units (-n) are used" in capsys.readouterr().err


def test_code_spans_survive_odd_paths():
    from minimal_review.report import _code
    assert _code("a`b.c") == "`` a`b.c ``" and _code("a\nb") == "`a b`"


def test_works_without_git(tmp_path, monkeypatch):
    """A plain directory, and no git on PATH at all: the review still runs."""
    state = tmp_path / "state"
    state.mkdir()
    plain = tmp_path / "plain"
    (plain / "src").mkdir(parents=True)
    (plain / "src" / "a.c").write_text("a")
    (plain / "src" / "b.c").write_text("b")
    monkeypatch.setenv("FAKE_DIR", str(state))
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))  # no git, nothing else either
    plan = {"report_name": "plain", "range": "", "purpose": "", "left_out": [],
            "units": [unit("src", "src"), unit("big", "bigdir")]}
    (plain / "bigdir").mkdir()
    for f in ("x.c", "y.c"):
        (plain / "bigdir" / f).write_text(f)
    (state / "plan.json").write_text(json.dumps(plan))
    out = tmp_path / "r.md"
    code = cli.main(["-q", "--no-preset-check", "--no-group", "--retry-delay", "0",
                     "--minimal-bin", f"{sys.executable} {FAKE}", "-C", str(plain), "-o", str(out)])
    data = json.loads(out.with_suffix(".json").read_text())
    assert code == 0 and data["snapshot"] == {}  # no git: no snapshot, nothing else lost
    units = by_id(data)
    assert units["u02-big.1"]["brief"]["paths"] == ["bigdir/x.c"]  # split by the directory's entries on disk
    assert "files as they are" in out.read_text()


def test_notice_lines_stay_out_of_reasons():
    from minimal_core.node import NodeRun
    run = NodeRun(7, None, "[session S]\nnotice: project-local 1 instructions file ... /trust-directory\nfailed: no such path\n", "S")
    assert run.reason == "failed: no such path"


def test_group_lifecycle(env):
    code, calls, data, out = env([unit("a", "a.c"), unit("b", "b.c")])
    assert code == 0
    create, finish = env.group_calls
    assert create == ["create", "--tool", "minimal-review", "--title=Review this repository.", "--json",
                      "--retention", "runs"]
    assert finish == ["finish", "01GROUPULID", "--status", "ok", "--output", str(out.resolve())]
    # every run joins by id, the merge resume included
    assert {c["group"] for c in calls} == {"01GROUPULID"}
    assert {c["agent"] for c in calls} == {"review-planner", "review-node", "review-merger"}
    # what the server reported is what is recorded
    assert data["group"] == {"id": "01GROUPULID", "name": "minimal-review-2026-12-27", "title": "Review this repository."}


def test_group_title_is_one_short_line():
    from minimal_core.groups import TITLE_MAX, title_for
    assert title_for("  review\n  the   diff ") == "review the diff"
    long = title_for("x " * 200)
    assert len(long) == TITLE_MAX and long.endswith("…")


def test_group_status_follows_exit_code(env, monkeypatch):
    code, *_ = env([unit("a", "a.c"), unit("f", "fail.c")])
    assert code == 3 and env.group_calls[-1][:4] == ["finish", "01GROUPULID", "--status", "partial"]
    monkeypatch.setenv("FAKE_PLAN_FAIL", "1")
    code, *_ = env([])
    assert code == 1 and env.group_calls[-1] == ["finish", "01GROUPULID", "--status", "failed"]  # no report


def test_minimal_without_groups_is_refused(env, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_NO_GROUPS", "1")
    code, calls, data, _ = env([unit("a", "a.c")])
    assert code == 1 and calls == [] and data is None
    assert "minimal refused the group command (unexpected argument: group)" in capsys.readouterr().err


def test_group_errors_never_fail_the_review(env, monkeypatch):
    monkeypatch.setenv("FAKE_GROUP_FAIL", "1")
    code, calls, _, _ = env([unit("a", "a.c")])
    assert code == 0 and {c["group"] for c in calls} == {None}


def test_no_group_flag(env, monkeypatch):
    monkeypatch.setenv("FAKE_NO_GROUPS", "1")  # --no-group never asks minimal about groups
    code, calls, _, _ = env([unit("a", "a.c")], "--no-group")
    assert code == 0 and env.group_calls == [] and {c["group"] for c in calls} == {None}


def test_plan_only_keeps_nothing(env):
    code, calls, _, _ = env([unit("a", "a.c")], "--plan-only")
    assert code == 0 and env.group_calls == []  # no group for a lone planner session
    assert [(c["agent"], c["retention"]) for c in calls] == [("review-planner", "scratch")]


def test_max_usd_cannot_go_with_plan_only(env):
    with pytest.raises(SystemExit) as e:
        env([unit("a", "a.c")], "--plan-only", "--max-usd", "1")
    assert e.value.code == 2


def test_group_failure_with_max_usd_stops_the_review(env, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_GROUP_FAIL", "1")
    code, calls, data, _ = env([unit("a", "a.c")], "--max-usd", "1")
    assert code == 1 and calls == [] and data is None
    err = capsys.readouterr().err  # -q is on: the reasons still show
    assert "could not create one" in err and "--max-usd needs the session group" in err



def test_group_budget_and_cost(env, capsys):
    code, calls, data, out = env([unit("a", "a.c"), unit("b", "budget.c"), unit("c", "c.c"), unit("d", "d.c")],
                                 "--max-usd", "5", "-j", "1")
    create = env.group_calls[0]
    assert create[-2:] == ["--plugin-option", "cost-tracker.group_max_usd=5"]
    reviewed = [c["input"]["paths"] for c in calls if c["agent"] == "review-node"]
    assert reviewed == [["a.c"], ["budget.c"]]  # nothing starts after the budget stop
    assert not any(c["agent"] == "review-merger" for c in calls)  # nor the merge
    u = by_id(data)
    assert u["u02-b"]["reason"].startswith("stopped by a plugin: group budget reached")
    assert u["u03-c"]["reason"] == "not started: the review's budget was reached (cost-tracker.group_budget)"
    assert code == 3 and "budget was reached" in data["note"]
    assert data["cost"]["total_usd"] == 0.4237 and env.plugin_calls == [["call", "cost-tracker", "totals", '{"group": "01GROUPULID"}']]
    assert "· $0.42" in out.read_text().splitlines()[3]
    assert "budget (--max-usd) was reached" in capsys.readouterr().err


def test_cost_failure_is_only_a_warning(env, monkeypatch):
    monkeypatch.setenv("FAKE_COST_FAIL", "1")
    code, _, data, _ = env([unit("a", "a.c")])
    assert code == 0 and data["cost"] is None


def test_max_usd_needs_the_group(env):
    with pytest.raises(SystemExit) as e:
        env([unit("a", "a.c")], "--max-usd", "5", "--no-group")
    assert e.value.code == 2


def test_stop_code_line_stays_out_of_reasons():
    from minimal_core.node import NodeRun
    run = NodeRun(8, None, "[session S]\n[stopped repetition-guard.repeated_response]\n", "S")
    assert run.stop_code == "repetition-guard.repeated_response" and run.reason == "stopped (repetition-guard.repeated_response)"



def test_paths_have_one_spelling(env):
    from minimal_review.report import file_coverage
    assert file_coverage([_outcome("u01-all", ["."], _res())])["."] == ("full", "")
    (env.repo / "src").mkdir()
    (env.repo / "src" / "a.c").write_text("a")
    code, calls, data, _ = env([unit("src", "./src/")], make_paths=False)
    assert by_id(data)["u01-src"]["brief"]["paths"] == ["src"]


def test_unlistable_directory_is_not_split(tmp_path, monkeypatch):
    from pathlib import Path as P
    from minimal_review.pipeline import Unit, split_unit
    (tmp_path / "d").mkdir()
    def boom(self):
        raise PermissionError("denied")
    monkeypatch.setattr(P, "iterdir", boom)
    assert split_unit(Unit("u01", ["d"], ["bugs"], ""), str(tmp_path)) is None


def test_unreadable_shipped_preset_is_an_error(tmp_path, monkeypatch):
    from minimal_review import presets
    monkeypatch.setenv("MINIMAL_CONFIG_DIR", str(tmp_path))
    presets.install()
    (tmp_path / "agents" / "review-node.md").write_text("x")
    import minimal_core.presets as core
    def broken(package, name):
        raise OSError("gone")
    monkeypatch.setattr(core, "shipped_text", broken)
    errors, warnings = presets.check()
    assert any("packaged with minimal_review cannot be read" in e for e in errors) and not warnings



def _interrupt(tmp_path, sig, units, env_extra=None, wait_for=None):
    """Run the CLI as a process, signal it once `wait_for` shows in the call log, and return (code, calls, report)."""
    import os, signal as sg, time
    state, repo = tmp_path / "state", tmp_path / "repo"
    state.mkdir(); repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    for u in units:
        for path in u["paths"]:
            (repo / path).write_text(path)
    (state / "plan.json").write_text(json.dumps(
        {"report_name": "t", "range": "", "purpose": "", "units": units, "left_out": []}))
    out = tmp_path / "r.md"
    proc = subprocess.Popen(
        [sys.executable, "-m", "minimal_review", "-q", "--no-preset-check", "--minimal-bin", f"{sys.executable} {FAKE}",
         "-C", str(repo), "-o", str(out)],
        env={**os.environ, "FAKE_DIR": str(state), **(env_extra or {})},
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    log = state / "calls.jsonl"
    deadline = time.time() + 20
    while time.time() < deadline and not (log.exists() and wait_for in log.read_text()):
        time.sleep(0.1)
    time.sleep(0.5)
    proc.send_signal(sg.SIGINT if sig == "INT" else sg.SIGTERM)
    proc.communicate(timeout=60)
    calls = [json.loads(ln) for ln in log.read_text().splitlines()]
    return proc.returncode, calls, out


@pytest.mark.parametrize("sig", ["INT", "TERM"])
def test_interrupt_writes_a_partial_report_and_finishes_the_group(tmp_path, sig):
    code, calls, out = _interrupt(tmp_path, sig, [unit("a", "a.c"), unit("s", "slow.c")], wait_for="slow.c")
    finish = [c["args"] for c in calls if c["agent"] == "group" and c["args"][0] == "finish"]
    assert code == 130
    assert finish == [["finish", "01GROUPULID", "--status", "partial", "--output", str(out.resolve())]]
    assert "Interrupted: 1 of 2 planned units were reviewed" in out.read_text()
    assert "- `slow.c` -- u02-s: interrupted before it finished" in out.read_text()  # the unit that did not finish


def test_interrupt_while_planning_fails_the_group(tmp_path):
    code, calls, out = _interrupt(tmp_path, "TERM", [unit("a", "a.c")], {"FAKE_PLAN_SLOW": "1"}, wait_for="review-planner")
    finish = [c["args"] for c in calls if c["agent"] == "group" and c["args"][0] == "finish"]
    assert code == 130 and finish == [["finish", "01GROUPULID", "--status", "failed"]] and not out.exists()


def test_a_sentence_is_not_a_path(tmp_path):
    from minimal_review.pipeline import path_exists
    sentence = "The external skill documents the prompts defer to live outside the repository " * 8
    assert not path_exists(str(tmp_path), sentence)  # longer than a file name may be: no OSError
    assert not path_exists(str(tmp_path), "a\x00b")  # a NUL byte: no ValueError



def test_review_node_limits_are_reported(env):
    _, _, data, out = env([unit("a", "limited.c"), unit("b", "b.c")])
    coverage = out.read_text().split("## Coverage", 1)[1]
    assert "- u01-a -- docs/spec.md is outside the repository: checked for internal consistency only" in coverage
    assert "u02-b --" not in coverage  # an empty `limits` adds nothing


def test_attached_session_line():
    from minimal_core.node import NodeRun, _SESSION_RE
    assert _SESSION_RE.search("[session 01ABC, attached]").group(1) == "01ABC"
    run = NodeRun(7, None, "[session 01ABC, attached]\nno usable input\n", "01ABC")
    assert run.reason == "no usable input"  # the status line stays out of the reason



def test_malformed_cost_reply_is_only_a_warning(env, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_COST_BAD", "1")
    code, _, data, out = env([unit("a", "a.c")])
    assert code == 0 and data["cost"] is None and out.exists()
    assert "could not read its cost" in capsys.readouterr().err


def test_planner_out_of_rounds_is_not_relaunched(env, monkeypatch):
    monkeypatch.setenv("FAKE_PLAN_CEILING", "1")
    code, calls, data, _ = env([unit("a", "a.c")])
    assert code == 1 and [c["agent"] for c in calls] == ["review-planner"]


def test_install_keeps_mode_and_leaves_no_temp_files(tmp_path, monkeypatch):
    import os, stat
    from minimal_review import presets
    monkeypatch.setenv("MINIMAL_CONFIG_DIR", str(tmp_path))
    presets.install()
    planner = tmp_path / "agents" / "review-planner.md"
    assert stat.S_IMODE(planner.stat().st_mode) == 0o644
    planner.write_text("edited")
    os.chmod(planner, 0o600)
    presets.install(force=True)
    assert stat.S_IMODE(planner.stat().st_mode) == 0o600  # --force does not widen a restricted copy
    assert not [p.name for p in (tmp_path / "agents").iterdir() if p.name.endswith(".tmp")]


def test_fallback_merge_keeps_the_most_severe_copy():
    from minimal_review.pipeline import mechanical_merge
    def res(sev, detail):
        return {"scope": "", "checked": [], "not_covered": [], "findings": [
            {"severity": sev, "file": "a.c", "line": 3, "summary": "Same bug", "detail": detail, "verified": True}]}
    m = mechanical_merge([_outcome("u01-a", ["a.c"], res("minor", "weak")), _outcome("u02-b", ["a.c"], res("major", "strong"))], "")
    assert len(m.findings) == 1
    assert (m.findings[0]["severity"], m.findings[0]["detail"], m.findings[0]["units"]) == ("major", "strong", ["u01-a", "u02-b"])


def test_request_stays_on_one_header_line():
    from minimal_review.pipeline import Merged, Plan
    from minimal_review.report import render_markdown
    md = render_markdown("check this\n## Coverage\n**Full:** everything", Plan("t", "", "", [], [], None), [],
                         Merged("v", [], [], True), "d")
    assert not any(line.startswith("## ") for line in md.splitlines())  # no section injected
    assert "check this ## Coverage **Full:** everything" in md.splitlines()[2]


def test_interrupt_lists_the_exact_half_that_did_not_finish(tmp_path):
    # u01-b is split; its first half finishes, the second is running when the signal comes
    code, calls, out = _interrupt(tmp_path, "TERM", [unit("b", "big1.c", "bigslow.c")], wait_for='["bigslow.c"]')
    text = out.read_text()
    assert code == 130
    assert "- `bigslow.c` -- u01-b.2: interrupted before it finished" in text
    assert "`big1.c`" in text.split("**Full:**", 1)[1].split("\n", 1)[0]


def test_backup_never_writes_through_a_dangling_symlink(tmp_path, monkeypatch):
    from minimal_review import presets
    monkeypatch.setenv("MINIMAL_CONFIG_DIR", str(tmp_path))
    presets.install()
    agents = tmp_path / "agents"
    target = tmp_path / "elsewhere.txt"
    (agents / "review-planner.md.bak").symlink_to(target)  # dangling: target does not exist
    (agents / "review-planner.md").write_text("edited")
    presets.install(force=True)
    assert not target.exists() and (agents / "review-planner.md.bak.2").read_text() == "edited"


def test_verdict_stays_on_one_line():
    from minimal_review.pipeline import Merged, Plan
    from minimal_review.report import render_markdown
    md = render_markdown("r", Plan("t", "", "", [], [], None), [], Merged("Sound.\n## Fake section\n- fake", [], [], True), "d")
    assert not any(line.startswith(("## Fake", "- fake")) for line in md.splitlines())
