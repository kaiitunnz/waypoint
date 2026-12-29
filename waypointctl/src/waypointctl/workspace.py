from pathlib import Path
from typing import Literal

FrontendVariant = Literal["v1", "v2"]

APP_DIRS: dict[FrontendVariant, str] = {"v1": "frontend", "v2": "frontend-v2"}
PACKAGES_DIR = "packages"
WEB_CORE_DIR = f"{PACKAGES_DIR}/web-core"
ROOT_LOCKFILE = "package-lock.json"

WORKSPACE_MANIFESTS: tuple[str, ...] = (
    "package.json",
    *(f"{app_dir}/package.json" for app_dir in APP_DIRS.values()),
    f"{WEB_CORE_DIR}/package.json",
)


def as_variant(raw: str) -> FrontendVariant | None:
    match raw.strip().lower():
        case "v1" | "v2" as variant:
            return variant
    return None


def parse_variant(raw: str | None) -> FrontendVariant:
    if variant := as_variant(raw or "v1"):
        return variant
    raise ValueError(f"WAYPOINT_STACK_FRONTEND must be v1 or v2, got {raw!r}")


def other_variant(variant: FrontendVariant) -> FrontendVariant:
    return "v2" if variant == "v1" else "v1"


def workspace_dirs(home: Path) -> list[str]:
    """The workspace folders of the checkout, relative to it."""
    packages = sorted(
        f"{PACKAGES_DIR}/{path.parent.name}"
        for path in (home / PACKAGES_DIR).glob("*/package.json")
    )
    return [*(d for d in APP_DIRS.values() if (home / d).is_dir()), *packages]
