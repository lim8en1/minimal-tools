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
            [*minimal_cmd, "group", *args], cwd=cwd, capture_output=True, text=True, errors="replace",
            timeout=_TIMEOUT_S,
            start_new_session=True,  # out of the terminal's process group: Ctrl-C does not reach it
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
    minimal_cmd: list[str], cwd: str, retention: str | None, title: str, log: Callable[[str], None],
    max_usd: float | None = None, warn: Callable[[str], None] | None = None,
) -> Group | None:
    """The new group, or None after a warning. Raises Unsupported on a minimal without groups.

    `max_usd` caps the whole review's spend: every member inherits the group's
    `cost-tracker.group_max_usd`, and a run that meets it exits 8 with
    `[stopped cost-tracker.group_budget]`.
    """
    args = ["create", "--tool", TOOL, f"--title={title}", "--json"]  # =: a title may start with "-"
    if retention:
        args += ["--retention", retention]
    if max_usd is not None:
        args += ["--plugin-option", f"cost-tracker.group_max_usd={max_usd:g}"]
    try:
        data = _call(minimal_cmd, args, cwd)
    except RuntimeError as e:
        (warn or log)(f"group: could not create one ({e})")
        return None
    group = Group(str(data["id"]), str(data.get("name") or data["id"]), str(data.get("title") or title))
    log(f"group: {group.name} ({group.id}) -- {group.title}")
    return group


def finish(
    minimal_cmd: list[str], cwd: str, group: Group, status: str, output: str | None, log: Callable[[str], None],
    warn: Callable[[str], None] | None = None,
) -> None:
    args = ["finish", group.id, "--status", status]
    if output:
        args += ["--output", output]
    try:
        _call(minimal_cmd, args, cwd)
    except (RuntimeError, Unsupported) as e:
        (warn or log)(f"group: could not finish {group.name} ({e})")
        return
    log(f"group: {group.name} finished ({status})")


def cost(
    minimal_cmd: list[str], cwd: str, group: Group, log: Callable[[str], None], warn: Callable[[str], None] | None = None
) -> dict | None:
    """The group's spend from cost-tracker: total, and per member. None after a warning."""
    try:
        proc = subprocess.run(
            [*minimal_cmd, "plugin", "call", "cost-tracker", "totals", json.dumps({"group": group.id})],
            cwd=cwd, capture_output=True, text=True, errors="replace", timeout=_TIMEOUT_S,
            start_new_session=True,  # out of the terminal's process group: Ctrl-C does not reach it
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or f"exit {proc.returncode}")
        data = json.loads(proc.stdout)
        if not isinstance(data, dict) or not _is_amount(data.get("total_cost")):
            raise RuntimeError(f"no numeric total_cost in {proc.stdout.strip()[:200]!r}")
        members = data.get("members") or []
        if not isinstance(members, list):
            raise RuntimeError(f"members is not a list in {proc.stdout.strip()[:200]!r}")
        return {
            "total_usd": float(data["total_cost"]),
            # False when some turn could not be priced: the total is then a floor.
            "known": bool(data.get("total_cost_known", True)),
            "currency": str(data.get("currency") or "USD"),
            "members": [
                {"session_id": m.get("session_id"),
                 "total_usd": float(m["total_cost"]) if _is_amount(m.get("total_cost")) else None,
                 "known": bool(m.get("total_cost_known", True))}
                for m in members if isinstance(m, dict)
            ],
        }
    except (OSError, subprocess.TimeoutExpired, RuntimeError, ValueError) as e:  # JSONDecodeError is a ValueError
        (warn or log)(f"group: could not read its cost ({e})")
        return None


def _is_amount(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)
