"""The presets this tool ships, and installing them into minimal's config dir.

They go in the config dir, not the project's `.minimal/agents/`: a
project-local preset may only narrow the operator's permissions, so its
read-only bash allows would ask -- and a headless run denies every ask.
"""

from __future__ import annotations

import os
import shutil
from importlib import resources
from pathlib import Path

SHIPPED = ("review-planner", "review-merger")
REQUIRED = (*SHIPPED, "review-node")  # review-node is bundled with minimal


def config_dir() -> Path:
    """minimal's config dir, resolved the way minimal resolves it."""
    if d := os.environ.get("MINIMAL_CONFIG_DIR"):
        return Path(d)
    if d := os.environ.get("XDG_CONFIG_HOME"):
        return Path(d) / "minimal"
    return Path.home() / ".config" / "minimal"


def shipped_text(name: str) -> str:
    return resources.files("minimal_review").joinpath("presets", f"{name}.md").read_text(encoding="utf-8")


def install(force: bool = False) -> list[str]:
    """Copy the shipped presets in; never overwrite an edited one unless `force`."""
    agents = config_dir() / "agents"
    agents.mkdir(parents=True, exist_ok=True)
    lines = []
    for name in SHIPPED:
        dest = agents / f"{name}.md"
        text = shipped_text(name)
        if dest.exists():
            if dest.read_text(encoding="utf-8") == text:
                lines.append(f"{dest}: up to date")
                continue
            if not force:
                lines.append(f"{dest}: differs from the shipped version, left alone (--force replaces it, keeping a .bak)")
                continue
            shutil.copy2(dest, dest.with_name(dest.name + ".bak"))
        tmp = dest.with_name(f".{dest.name}.tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, dest)  # atomic: an interrupted install leaves the old file
        lines.append(f"{dest}: installed")
    if not (agents / "review-node.md").exists():
        lines.append(f"{agents / 'review-node.md'}: missing -- it ships with minimal (bundled/agents/review-node.md)")
    return lines


def check() -> tuple[list[str], list[str]]:
    """(errors, warnings) about the presets a run needs."""
    agents = config_dir() / "agents"
    errors, warnings = [], []
    for name in REQUIRED:
        path = agents / f"{name}.md"
        if not path.exists():
            hint = "run `minimal-review --install-presets`" if name in SHIPPED else "it ships with minimal (bundled/agents/)"
            errors.append(f"preset {name} not found at {path}: {hint}")
        elif name in SHIPPED and path.read_text(encoding="utf-8") != shipped_text(name):
            warnings.append(f"{path} differs from the version this tool ships (`--install-presets --force` updates it)")
    return errors, warnings
