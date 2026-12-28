"""Group a review's sessions -- planner, nodes, merger -- as one minimal session group.

The group is created with a display title (the user's request), so the
picker shows what the review was for; its slug stays the server's default
(`minimal-review-<date>`, suffixed on collision). Always use the id the
server reports back.

A minimal without session groups or titles is not supported: `create`
raises `Unsupported`. Any other group error is a warning and the review
runs ungrouped. The calls are short and synchronous, so `finish` also runs
from an interrupted review.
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
    name: str  # the slug, as the server reported it
    title: str  # the display title, as the server reported it


class Unsupported(Exception):
    """This minimal rejects the group command or its flags (a usage error)."""


TITLE_MAX = 128


def title_for(request: str) -> str:
    """The request as a group title: one line, trimmed, at most TITLE_MAX characters."""
    text = " ".join(request.split())
    return text if len(text) <= TITLE_MAX else text[: TITLE_MAX - 1].rstrip() + "…"


def _call(minimal_cmd: list[str], args: list[str], cwd: str) -> dict:
    """Run `minimal group ...`; return its --json output."""
    try:
        proc = subprocess.run(
            [*minimal_cmd, "group", *args], cwd=cwd, capture_output=True, text=True, timeout=_TIMEOUT_S
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(str(e)) from e
    if proc.returncode == _USAGE:
        raise Unsupported(proc.stderr.strip().splitlines()[0] if proc.stderr.strip() else "usage error")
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


def create(
    minimal_cmd: list[str], cwd: str, retention: str | None, title: str, log: Callable[[str], None]
) -> Group | None:
    """The new group, or None after a warning. Raises Unsupported on a minimal without groups."""
    args = ["create", "--tool", TOOL, "--title", title, "--json"]
    if retention:
        args += ["--retention", retention]
    try:
        data = _call(minimal_cmd, args, cwd)
    except RuntimeError as e:
        log(f"group: could not create one ({e}); running ungrouped")
        return None
    group = Group(str(data["id"]), str(data.get("name") or data["id"]), str(data.get("title") or title))
    log(f"group: {group.name} ({group.id}) -- {group.title}")
    return group


def finish(
    minimal_cmd: list[str], cwd: str, group: Group, status: str, output: str | None, log: Callable[[str], None]
) -> None:
    args = ["finish", group.id, "--status", status]
    if output:
        args += ["--output", output]
    try:
        _call(minimal_cmd, args, cwd)
    except (RuntimeError, Unsupported) as e:
        log(f"group: could not finish {group.name} ({e})")
        return
    log(f"group: {group.name} finished ({status})")
