"""Run one minimal node preset headlessly: JSON in, schema-checked JSON out.

Wraps `minimal run - --agent PRESET --output-format result` (`run --resume ID`
for a follow-up turn on a stored session). The exit codes are
the ones the `minimal-headless-node` skill documents:

  0 result · 2 turn ceiling (with JSON: submitted on the last round) ·
  3 model/provider error or refusal · 4 cancelled · 6 no result ·
  7 the node reported failure · 8 a plugin stopped it · 65 rejected input ·
  69 no server
"""

from __future__ import annotations

import asyncio
import json
import re
import signal
from dataclasses import dataclass
from typing import Any

OK = 0
TURN_CEILING = 2
MODEL_ERROR = 3
CANCELLED = 4
NO_RESULT = 6
FAILED = 7
STOPPED = 8
REJECTED = 65
NO_SERVER = 69
CANNOT_RUN = 127  # ours, not minimal's: the command could not be started

# `[session <id>]`, or `[session <id>, attached]` when a resume joined a session
# another client has open (it queues its turn there).
_SESSION_RE = re.compile(r"\[session ([^\]\s,]+)(?:, attached)?\]")
_GROUP_LINE_RE = re.compile(r"\[group [^\]]*\]")  # printed when a run creates or joins a group
# Printed when a plugin stopped the run (exit 8): `[stopped <plugin>.<code>]`, a documented contract.
_STOPPED_RE = re.compile(r"\[stopped ([^\]\s]+)\]")
GROUP_BUDGET = "cost-tracker.group_budget"
# Grace period between SIGINT (which cancels the turn through the protocol)
# and SIGKILL.
_CANCEL_GRACE_S = 20.0


def describe_exit(code: int | None) -> str:
    """`exit N`, or `killed` for a run ended by a signal or our timeout."""
    return "killed" if code is None else f"exit {code}"


@dataclass
class NodeRun:
    """What one headless node run produced."""

    exit_code: int | None  # None: killed after a timeout
    result: dict[str, Any] | None  # the JSON result on stdout, if any
    stderr: str
    session_id: str | None
    timed_out: bool = False

    @property
    def stop_code(self) -> str | None:
        """`<plugin>.<code>` when a plugin stopped the run, e.g. `cost-tracker.group_budget`."""
        for ln in self.stderr.splitlines():
            if m := _STOPPED_RE.fullmatch(ln.strip()):
                return m.group(1)
        return None

    @property
    def reason(self) -> str:
        """The run's stderr minus minimal's status lines: why it failed, if it did."""
        lines = [
            ln for ln in self.stderr.splitlines()
            if ln.strip()
            and not _SESSION_RE.fullmatch(ln.strip())
            and not _GROUP_LINE_RE.fullmatch(ln.strip())
            and not _STOPPED_RE.fullmatch(ln.strip())
            and not ln.startswith("notice: ")  # minimal's own notices: not why the run failed
        ]
        text = "\n".join(lines).strip()
        if self.timed_out:
            return ("timed out" + (f": {text}" if text else "")).strip()
        if not text and self.stop_code:
            return f"stopped ({self.stop_code})"
        return text or describe_exit(self.exit_code)


def _parse_result(stdout: str) -> dict[str, Any] | None:
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue  # a stray trailing line: the result may be above it
        if isinstance(value, dict):
            return value
    return None


async def _stop(proc: asyncio.subprocess.Process) -> None:
    """Cancel the child's turn (SIGINT), then kill it if it does not exit."""
    if proc.returncode is not None:
        return
    try:
        proc.send_signal(signal.SIGINT)
    except ProcessLookupError:
        return
    try:
        await asyncio.wait_for(proc.wait(), _CANCEL_GRACE_S)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        await proc.wait()


async def _drain(stream: asyncio.StreamReader | None) -> bytes:
    if stream is None:
        return b""
    try:
        return await asyncio.wait_for(stream.read(), 5.0)
    except asyncio.TimeoutError:
        return b""


async def run_node(
    minimal_cmd: list[str],
    preset: str,
    payload: dict[str, Any] | str,
    *,
    cwd: str,
    model: str | None = None,
    resume: str | None = None,
    timeout: float | None = None,
    group: str | None = None,
    retention: str | None = None,
) -> NodeRun:
    """Run `preset` on `payload` in `cwd`; resume session `resume` if given."""
    # `run -`: the prompt comes on stdin; every flag below is one `run` takes.
    argv = [*minimal_cmd, "run", "-"]
    if resume:
        argv += ["--resume", resume]
    argv += ["--agent", preset, "--output-format", "result"]
    if model:
        argv += ["--model", model]
    if group:
        argv += ["--group", group]
    if retention:
        argv += ["--retention", retention]

    # A dict is the node's JSON input; a string is a follow-up turn's text, sent as is.
    # Encoded before the child exists: a bad payload leaks nothing.
    data = (payload if isinstance(payload, str) else json.dumps(payload)).encode()
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except (OSError, ValueError) as e:
        return NodeRun(CANNOT_RUN, None, f"cannot run {argv[0]!r}: {e}", None)
    timed_out = False
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(data), timeout)
    except asyncio.TimeoutError:
        timed_out = True
        await asyncio.shield(_stop(proc))
        # Bounded: a descendant left holding the pipes would keep them open.
        stdout_b = await _drain(proc.stdout)
        stderr_b = await _drain(proc.stderr)
    except asyncio.CancelledError:
        await asyncio.shield(_stop(proc))
        raise

    stdout = stdout_b.decode(errors="replace")
    stderr = stderr_b.decode(errors="replace")
    match = _SESSION_RE.search(stderr)
    code = proc.returncode
    return NodeRun(
        exit_code=None if timed_out or code is None or code < 0 else code,
        result=_parse_result(stdout),
        stderr=stderr,
        session_id=match.group(1) if match else None,
        timed_out=timed_out,
    )
