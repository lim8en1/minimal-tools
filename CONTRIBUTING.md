# Contributing

Issues and pull requests are welcome. For anything larger than a small fix,
open an issue first so the approach can be agreed before you write it.
Security problems go through private reporting instead -- see
[SECURITY.md](SECURITY.md).

## Layout

The repository is a uv workspace (the root `pyproject.toml` lists its
members, and one `uv.lock` pins them all). Each tool is its own project in
its own directory (`minimal-review/`), with its own `pyproject.toml`, README
and tests, installable on its own. What the tools share -- running minimal
nodes, session groups, preset installs -- lives in `minimal-core/`, a member
every tool depends on (`minimal-core = { workspace = true }`); a change in how
minimal is driven is made there once. A new tool is a new member and a row in
the top-level README's table; the root itself is not a package.

## Principles

- **Current minimal only.** The tools follow minimal's `main`. When minimal
  changes a command or a contract, the tools change with it; no compatibility
  paths for older versions.
- **The agents decide, the code checks little.** Planning, scoping and judging
  belong to the model's prompt and tools. Deterministic checks are kept for
  what is cheap and certain (a path exists on disk), not to second-guess the
  agent.
- **No version control assumed.** Git is an optional help (commit ranges, the
  code state in a report header); a tool must work in a plain directory and
  without git installed.
- **Prompts are code.** A change to a preset (`presets/*.md`) is reviewed with
  minimal's `prompt-writing-and-qa` checklist: one name per thing, a size for
  every field the model writes, no contradicting rules, a stop condition.

## Build and test

```sh
cd minimal-review
uv run --group dev pytest
```

A pull request should pass the tests of the tools it touches; CI runs them on
Python 3.10 and the newest supported version. The tests never call a model:
`tests/fake_minimal.py` stands in for `minimal`, so a change to how a tool
talks to minimal also changes the fake. Behaviour that only a live run shows
(a new minimal contract, a prompt change) is worth one live run noted in the
pull request.

## Versioning

One version for the whole repository, its major and minor taken from
minimal: minimal-tools 1.2.x works with minimal 1.2.x. `main` follows
minimal's `main`, so it may need a minimal newer than the last release.

- When minimal releases X.Y, the commit that works with it is released as
  X.Y.0: every member's version (the tools and minimal-core) set to X.Y.0, a signed-off commit, a `vX.Y.0`
  tag and a GitHub release.
- Fixes and features in between are patch releases (X.Y.1, ...), as long as
  they still work with minimal X.Y.
- The READMEs' install lines name the current release's tag.

## Style

- Match the surrounding code: its naming, comment density and idioms.
- Comments explain why, not what.
- New behaviour comes with tests.
- Commit messages: `tool: what changed` as the subject (e.g.
  `minimal-review: ...`), and a body that says why.

## Sign your commits (DCO)

Contributions are accepted under the project's
[Apache 2.0 license](LICENSE). Each commit must carry a sign-off certifying
the [Developer Certificate of Origin](https://developercertificate.org/):
that you wrote the change, or otherwise have the right to submit it under
this license.

```sh
git commit -s      # adds "Signed-off-by: Your Name <you@example.com>"
```

Use your real name or a consistent public identity, and an email you can be
reached at. To sign off commits already on your branch:
`git rebase --signoff main`.
