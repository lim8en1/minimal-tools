# minimal-tools

Standalone tools built on [minimal](https://github.com/lim8en1/minimal)'s
headless mode (`minimal run`, node presets, session groups). Each subdirectory
is its own Python project with its own README, installable on its own with
[uv](https://docs.astral.sh/uv/).

| Tool | What it does |
|---|---|
| [minimal-review](minimal-review/) | Multi-agent code review: a planner node splits the request into units, one `review-node` per unit runs in parallel, the merge resumes the planner's session, and a compact report is written. |

## Requirements

- [minimal](https://github.com/lim8en1/minimal) with the same major and minor
  version: minimal-tools 1.2.x works with minimal 1.2.x. The tools' `main`
  follows minimal's `main`; older minimal versions are not supported.
- Python 3.10 or newer, and uv.

## Install

From GitHub, one tool at a time -- the release matching your minimal:

```sh
uv tool install "git+https://github.com/lim8en1/minimal-tools@v1.2.0#subdirectory=minimal-review"
```

Drop `@v1.2.0` for `main`, which needs minimal built from its `main`, or
install from a checkout: `uv tool install ./minimal-review`. Each tool's
README covers its setup (`minimal-review --install-presets`, for example).

## Develop

```sh
cd minimal-review
uv run --group dev pytest
```

The tests need no model and no minimal: a fake `minimal` stands in for it.
The repository is a uv workspace: the tools share
[minimal-core](minimal-core/), which comes with them on install. See
[CONTRIBUTING.md](CONTRIBUTING.md).

## License

Apache License 2.0 -- see [LICENSE](LICENSE) and [NOTICE](NOTICE).
