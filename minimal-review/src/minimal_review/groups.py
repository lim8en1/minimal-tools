"""Group a review's sessions -- planner, nodes, merger -- as one minimal session group.

Best effort: grouping never fails a review. A minimal without groups (it
rejects `group` as a usage error) means the review runs ungrouped; any other
error is a warning. The calls are short and synchronous, so `finish` also
runs from an interrupted review.

The server names a new group (`minimal-review-<date>`) and may suffix a name
on collision: always use the id and name it reports back.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from typing import Callable

TOOL = "minimal-review"
_TIMEOUT_S = 30.0
_USAGE = 64


@dataclass
class Group:
    id: str  # the ULID: passed to every run, never changes
    name: str  # the public name, as the server reported it


class _Unsupported(Exception):
    pass


def _call(minimal_cmd: list[str], args: list[str], cwd: str) -> dict:
    """Run `minimal group ...`; return its --json output."""
    try:
        proc = subprocess.run(
            [*minimal_cmd, "group", *args], cwd=cwd, capture_output=True, text=True, timeout=_TIMEOUT_S
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(str(e)) from e
    if proc.returncode == _USAGE and "unexpected argument: group" in proc.stderr:
        raise _Unsupported()
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"exit {proc.returncode}")
    if "--json" not in args:
        return {}
    try:
        data = json.loads(proc.stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError) as e:
        raise RuntimeError(f"unreadable output {proc.stdout.strip()!r}") from e
    if not isinstance(data, dict) or not data.get("id"):
        raise RuntimeError(f"no group id in {proc.stdout.strip()!r}")
    return data


def create(minimal_cmd: list[str], cwd: str, retention: str | None, log: Callable[[str], None]) -> Group | None:
    args = ["create", "--tool", TOOL, "--json"]
    if retention:
        args += ["--retention", retention]
    try:
        data = _call(minimal_cmd, args, cwd)
    except _Unsupported:
        log("group: this minimal has no session groups; running ungrouped")
        return None
    except RuntimeError as e:
        log(f"group: could not create one ({e}); running ungrouped")
        return None
    group = Group(str(data["id"]), str(data.get("name") or data["id"]))
    log(f"group: {group.name} ({group.id})")
    return group


def rename(minimal_cmd: list[str], cwd: str, group: Group, name: str, log: Callable[[str], None]) -> None:
    """Rename to `name`, keeping the server's spelling (it may add a suffix)."""
    try:
        data = _call(minimal_cmd, ["rename", group.id, name, "--json"], cwd)
    except (RuntimeError, _Unsupported) as e:
        log(f"group: could not rename {group.name} to {name} ({e})")
        return
    group.name = str(data.get("name") or name)
    log(f"group: renamed to {group.name}")


def finish(
    minimal_cmd: list[str], cwd: str, group: Group, status: str, output: str | None, log: Callable[[str], None]
) -> None:
    args = ["finish", group.id, "--status", status]
    if output:
        args += ["--output", output]
    try:
        _call(minimal_cmd, args, cwd)
    except (RuntimeError, _Unsupported) as e:
        log(f"group: could not finish {group.name} ({e})")
        return
    log(f"group: {group.name} finished ({status})")
