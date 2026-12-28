"""What a review has to account for, from git and the file system only.

Nothing here reads the request or the planner's prose: the inputs are the
plan's `range` field (a git revision expression) and the paths in units and
`left_out` entries.

- In scope: the files the range changes, deletions excluded (with `HEAD`,
  untracked files too), or every tracked file when the range is `""`.
- A valid unit path exists in the working tree, or is a path the range
  touches (a deleted file included), or a directory holding one.
- Accounted for: a file in scope under some unit's path or `left_out` path.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath


def _git_paths(workdir: str, *args: str) -> list[str] | None:
    try:
        proc = subprocess.run(["git", *args], cwd=workdir, capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return [p for p in proc.stdout.decode("utf-8", "surrogateescape").split("\0") if p]


def norm(path: str) -> str:
    return path.strip().strip("/")


def _ancestors(path: str) -> list[str]:
    """`a/b/c` -> [`a/b/c`, `a/b`, `a`]."""
    parts = path.split("/")
    return ["/".join(parts[:i]) for i in range(len(parts), 0, -1)]


@dataclass
class Scope:
    workdir: str
    files: list[str] | None  # in scope; None when git cannot say (no repo, bad range)
    touched: set[str] = field(default_factory=set)  # every path the range touches, deletions included
    _touched_dirs: set[str] = field(default_factory=set, repr=False)

    def __post_init__(self) -> None:
        self._touched_dirs = {a for p in self.touched for a in _ancestors(p)[1:]}

    def valid(self, path: str) -> bool:
        p = norm(path)
        if not p or path.strip().startswith("/") or ".." in PurePosixPath(p).parts:
            return False
        return (Path(self.workdir) / p).exists() or p in self.touched or p in self._touched_dirs

    def unaccounted(self, paths: list[str]) -> list[str]:
        """Files in scope under none of `paths` (unit paths and left_out paths)."""
        if self.files is None:
            return []
        covered = {norm(p) for p in paths if norm(p)}
        return [f for f in self.files if not any(a in covered for a in _ancestors(f))]


def scope_for(workdir: str, rng: str) -> Scope:
    if rng.startswith("-"):  # a range is never an option
        return Scope(workdir, None)
    if not rng:
        return Scope(workdir, _git_paths(workdir, "ls-files", "-z"))
    files = _git_paths(workdir, "diff", "--name-only", "-z", "--diff-filter=d", rng, "--")
    touched = _git_paths(workdir, "diff", "--name-only", "-z", rng, "--")
    if files is None or touched is None:
        return Scope(workdir, None)
    if rng == "HEAD":  # the uncommitted changes: new files are not in any diff yet
        untracked = _git_paths(workdir, "ls-files", "--others", "--exclude-standard", "-z") or []
        files += untracked
        touched += untracked
    return Scope(workdir, sorted(set(files)), set(touched))


def group_paths(paths: list[str], limit: int = 30) -> list[tuple[str, int]]:
    """(path or directory, file count), at the deepest directory level that fits `limit` rows."""
    for depth in (4, 3, 2, 1):
        groups: dict[str, int] = {}
        for p in paths:
            parts = p.split("/")
            key = p if len(parts) <= depth else "/".join(parts[:depth]) + "/"
            groups[key] = groups.get(key, 0) + 1
        if len(groups) <= limit or depth == 1:
            return sorted(groups.items())
    return []
