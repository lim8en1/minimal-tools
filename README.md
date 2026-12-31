# minimal-tools

Standalone tools built on [minimal](https://github.com/lim8en1/minimal)'s
headless mode (`minimal run`, node presets, session groups). Each subdirectory
is its own Python project with its own README, installable on its own with
[uv](https://docs.astral.sh/uv/).

| Tool | What it does |
|---|---|
| [minimal-review](minimal-review/) | Multi-agent code review: a planner node splits the request into units, one `review-node` per unit runs in parallel, the merge resumes the planner's session, and a compact report is written. |

## Requirements

- [minimal](https://github.com/lim8en1/minimal), built and installed from its
  current `main`. The tools follow minimal's main and do not support older
  versions.
- Python 3.10 or newer, and uv.

## Install

From GitHub, one tool at a time:

```sh
uv tool install "git+https://github.com/lim8en1/minimal-tools#subdirectory=minimal-review"
```

or from a checkout: `uv tool install ./minimal-review`. Each tool's README
covers its setup (`minimal-review --install-presets`, for example).

## Develop

```sh
cd minimal-review
uv run --group dev pytest
```

The tests need no model and no minimal: a fake `minimal` stands in for it.
See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

Apache License 2.0 -- see [LICENSE](LICENSE) and [NOTICE](NOTICE).
