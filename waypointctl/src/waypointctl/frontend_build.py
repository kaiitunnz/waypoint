import subprocess
from pathlib import Path

from waypointctl.workspace import APP_DIRS, ROOT_LOCKFILE, WEB_CORE_DIR, FrontendVariant


def build_inputs(variant: FrontendVariant) -> tuple[str, ...]:
    app_dir = APP_DIRS[variant]
    return (
        f"{app_dir}/src",
        f"{app_dir}/public",
        f"{app_dir}/package.json",
        f"{app_dir}/next.config.ts",
        f"{app_dir}/tsconfig.json",
        "package.json",
        ROOT_LOCKFILE,
        f"{WEB_CORE_DIR}/src",
        f"{WEB_CORE_DIR}/package.json",
    )


def _next_dir(home: Path, variant: FrontendVariant) -> Path:
    return home / APP_DIRS[variant] / ".next"


def is_fresh(
    home: Path,
    variant: FrontendVariant,
    *,
    backend_port: int,
    force: bool = False,
    next_dir: Path | None = None,
    until: float | None = None,
) -> bool:
    """Whether the build in ``next_dir`` (the app's own by default) is current.

    With ``until``, an input dated later than it is not counted as newer.
    """
    if force:
        return False

    next_dir = next_dir or _next_dir(home, variant)
    marker = next_dir / "BUILD_ID"
    if not marker.exists():
        return False

    # NEXT_PUBLIC_* env vars are baked into the bundle at build time.
    # A cached build with a different port serves a stale value to the
    # client, so the port is part of the cache key.
    port_marker = next_dir / "BUILD_BACKEND_PORT"
    if not port_marker.exists() or _read_ref(port_marker) != str(backend_port):
        return False

    ref_file = next_dir / "BUILD_REF"
    if ref_file.exists():
        current_ref = current_git_head(home)
        last_ref = _read_ref(ref_file)
        if current_ref and last_ref and current_ref != last_ref:
            changes = _git_diff_inputs(home, variant, last_ref, current_ref)
            if changes is None:
                return False
            if changes:
                return False
            record_build_ref(next_dir, current_ref)

    return not _has_newer_input(home, variant, marker, until)


def record_build(next_dir: Path, *, backend_port: int, head: str | None) -> None:
    """Record what the build in ``next_dir`` was made from."""
    if head:
        record_build_ref(next_dir, head)
    (next_dir / "BUILD_BACKEND_PORT").write_text(f"{backend_port}\n", encoding="utf-8")


def record_build_ref(next_dir: Path, head: str) -> None:
    (next_dir / "BUILD_REF").write_text(f"{head}\n", encoding="utf-8")


def _read_ref(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip() or None
    except OSError:
        return None


def current_git_head(home: Path) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(home), "rev-parse", "HEAD"],
            check=False,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def _git_diff_inputs(
    home: Path, variant: FrontendVariant, base: str, head: str
) -> list[str] | None:
    try:
        result = subprocess.run(
            [
                "git",
                "-C",
                str(home),
                "diff",
                "--name-only",
                base,
                head,
                "--",
                *build_inputs(variant),
            ],
            check=False,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        return None
    if result.returncode != 0:
        return None
    return [line for line in result.stdout.splitlines() if line]


def _has_newer_input(
    home: Path, variant: FrontendVariant, marker: Path, until: float | None
) -> bool:
    marker_mtime = marker.stat().st_mtime
    inputs = [home / rel for rel in build_inputs(variant) if (home / rel).exists()]
    if not inputs:
        return True
    latest = float("inf") if until is None else until
    for path in inputs:
        if _any_newer(path, marker_mtime, latest):
            return True
    return False


def _any_newer(path: Path, marker_mtime: float, latest: float) -> bool:
    try:
        if path.is_file():
            return marker_mtime < path.stat().st_mtime <= latest
        for sub in path.rglob("*"):
            try:
                if sub.is_file() and marker_mtime < sub.stat().st_mtime <= latest:
                    return True
            except FileNotFoundError:
                continue
    except FileNotFoundError:
        return False
    return False
