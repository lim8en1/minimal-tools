"""Installing a tool's presets into minimal's config dir, and checking them.

A tool ships its presets as package data (`<package>/presets/<name>.md`) and
calls `install`/`check` with its package name, the presets it ships, and the
presets a run needs (its own, plus any bundled with minimal).

They go in the config dir, not the project's `.minimal/agents/`: a
project-local preset may only narrow the operator's permissions, so its
read-only bash allows would ask -- and a headless run denies every ask.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import stat
from importlib import resources
from pathlib import Path

def config_dir() -> Path:
    """minimal's config dir, resolved the way minimal resolves it."""
    if d := os.environ.get("MINIMAL_CONFIG_DIR"):
        return Path(d)
    if d := os.environ.get("XDG_CONFIG_HOME"):
        return Path(d) / "minimal"
    return Path.home() / ".config" / "minimal"


def shipped_text(package: str, name: str) -> str:
    # One name per joinpath: several at once needs Python 3.11 on some resource readers.
    return resources.files(package).joinpath("presets").joinpath(f"{name}.md").read_text(encoding="utf-8")


def _shipped_or_none(package: str, name: str) -> str | None:
    try:
        return shipped_text(package, name)
    except (OSError, UnicodeDecodeError):
        return None


def _read(path: Path) -> tuple[str | None, str]:
    """(the file's text, "") -- or (None, why it cannot be read)."""
    try:
        return path.read_text(encoding="utf-8"), ""
    except UnicodeDecodeError:
        return None, "not UTF-8"
    except OSError as e:
        return None, e.strerror or str(e)


def _write_atomically(dest: Path, text: str) -> None:
    """Replace `dest` in one step, through a temp file of its own (no fixed name
    two installs could share, nothing followed through a planted link), keeping
    the mode `dest` had -- 0644 for a new file."""
    mode = stat.S_IMODE(dest.stat().st_mode) if dest.exists() else 0o644
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, dest)  # atomic: an interrupted install leaves the old file
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _backup_path(dest: Path) -> Path:
    """<name>.bak, or .bak.2, .bak.3, ... so no earlier backup is lost."""
    bak = dest.with_name(dest.name + ".bak")
    n = 2
    while os.path.lexists(bak):  # a dangling symlink is taken too: never write through it
        bak = dest.with_name(f"{dest.name}.bak.{n}")
        n += 1
    return bak


def install(package: str, shipped: tuple[str, ...], required: tuple[str, ...], force: bool = False) -> tuple[list[str], bool]:
    """Copy the shipped presets in; never overwrite an edited one unless `force`.

    Returns the lines to print, and whether every preset a run needs is in
    place (an edited copy left alone counts: it is the user's choice).
    """
    agents = config_dir() / "agents"
    try:
        agents.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return [f"{agents}: cannot create it: {e}"], False
    lines, ok = [], True
    for name in shipped:
        dest = agents / f"{name}.md"
        try:
            text = shipped_text(package, name)
            if dest.exists():
                current, why = _read(dest)
                if current == text:
                    lines.append(f"{dest}: up to date")
                    continue
                if not force:
                    if current is None:  # not something a run can use either
                        ok = False
                        lines.append(f"{dest}: cannot be read ({why}), left alone (--force replaces it, keeping a .bak)")
                    else:
                        lines.append(f"{dest}: differs from the shipped version, left alone (--force replaces it, keeping a .bak)")
                    continue
                bak = _backup_path(dest)
                shutil.copy2(dest, bak)
                lines.append(f"{dest}: previous copy kept as {bak.name}")
            _write_atomically(dest, text)
            lines.append(f"{dest}: installed")
        except (OSError, UnicodeDecodeError) as e:
            ok = False
            lines.append(f"{dest}: not installed: {e}")
    for name in required:
        if name not in shipped and not (agents / f"{name}.md").exists():  # bundled with minimal
            ok = False
            lines.append(f"{agents / f'{name}.md'}: missing -- it ships with minimal (bundled/agents/{name}.md)")
    return lines, ok


def check(package: str, shipped: tuple[str, ...], required: tuple[str, ...], install_hint: str) -> tuple[list[str], list[str]]:
    """(errors, warnings) about the presets a run needs."""
    agents = config_dir() / "agents"
    errors, warnings = [], []
    for name in required:
        path = agents / f"{name}.md"
        if not path.exists():
            hint = install_hint if name in shipped else "it ships with minimal (bundled/agents/)"
            errors.append(f"preset {name} not found at {path}: {hint}")
        elif (read := _read(path))[0] is None:
            errors.append(f"preset {name} at {path} cannot be read ({read[1]})")
        elif name in shipped and (text := _shipped_or_none(package, name)) is None:
            errors.append(f"the {name} preset packaged with {package} cannot be read: reinstall it")
        elif name in shipped and read[0] != text:
            warnings.append(f"{path} differs from the version this tool ships (`--install-presets --force` updates it)")
    return errors, warnings
