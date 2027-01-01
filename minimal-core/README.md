# minimal-core

The code the minimal-tools share, so a change in how minimal is driven is
made once:

- `minimal_core.node` -- run a node preset with `minimal run`: its exit codes,
  its result, and the `[session]`, `[group]` and `[stopped]` status lines.
- `minimal_core.groups` -- create, finish and cost a session group.
- `minimal_core.presets` -- install a tool's presets into minimal's config
  dir, and check them.

Not a tool of its own, and not installed by hand: each tool depends on it.
