# minimal-tools

Standalone tools built on minimal's headless mode. Each
subdirectory is its own Python project, installable on its own with uv:

```sh
uv tool install ./<tool>
# or from a remote: uv tool install "git+<repo-url>#subdirectory=<tool>"
```

| Tool | What it does |
|---|---|
| [minimal-review](minimal-review/) | Multi-agent code review: a planner node splits the request into units, one `review-node` per unit runs in parallel, the planner's session merges and dedupes, and a report is written. |
