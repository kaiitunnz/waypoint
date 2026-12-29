from pathlib import Path

from waypointctl.workspace import APP_DIRS, ROOT_LOCKFILE, WORKSPACE_MANIFESTS


def needs_install(home: Path) -> bool:
    node_modules = home / "node_modules"
    if not node_modules.is_dir():
        return True

    install_marker = node_modules / ".package-lock.json"
    if not install_marker.exists():
        return True

    if _legacy_node_modules(home):
        return True

    return manifests_newer(home, install_marker.stat().st_mtime)


def manifests_newer(home: Path, mtime: float) -> bool:
    for name in (ROOT_LOCKFILE, *WORKSPACE_MANIFESTS):
        path = home / name
        try:
            if path.stat().st_mtime > mtime:
                return True
        except FileNotFoundError:
            continue
    return False


def install_command(root: Path) -> list[str]:
    return ["npm", "ci"] if (root / ROOT_LOCKFILE).exists() else ["npm", "install"]


def _legacy_node_modules(home: Path) -> list[Path]:
    # npm writes `.package-lock.json` only at an install root, so one inside an
    # app directory is a standalone install that would shadow the shared one.
    return [
        path
        for app_dir in APP_DIRS.values()
        if (path := home / app_dir / "node_modules").is_dir()
        and (path / ".package-lock.json").exists()
    ]
