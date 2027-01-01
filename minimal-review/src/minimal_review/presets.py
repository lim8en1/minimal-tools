"""minimal-review's presets: which it ships, which a run needs. The install and
check themselves are minimal-core's."""

from __future__ import annotations

from minimal_core import presets as _core
from minimal_core.presets import config_dir  # noqa: F401  (the CLI's help names it)

PACKAGE = "minimal_review"
SHIPPED = ("review-planner", "review-merger")
REQUIRED = (*SHIPPED, "review-node")  # review-node is bundled with minimal
INSTALL_HINT = "run `minimal-review --install-presets`"


def install(force: bool = False) -> tuple[list[str], bool]:
    return _core.install(PACKAGE, SHIPPED, REQUIRED, force=force)


def check() -> tuple[list[str], list[str]]:
    return _core.check(PACKAGE, SHIPPED, REQUIRED, INSTALL_HINT)
