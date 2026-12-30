import os
from pathlib import Path

import pytest

from waypointctl.frontend_install import install_command, needs_install


def _make_workspace(root: Path) -> None:
    (root / "package.json").write_text("{}")
    (root / "package-lock.json").write_text("{}")
    for rel in ("frontend", "frontend-v2", "packages/web-core"):
        (root / rel).mkdir(parents=True)
        (root / rel / "package.json").write_text("{}")


def _age_manifests(root: Path, mtime: float = 1000) -> None:
    for rel in (
        "package.json",
        "package-lock.json",
        "frontend/package.json",
        "frontend-v2/package.json",
        "packages/web-core/package.json",
    ):
        os.utime(root / rel, (mtime, mtime))


def _mark_installed(root: Path, *, mtime: float | None = None) -> Path:
    node_modules = root / "node_modules"
    node_modules.mkdir(exist_ok=True)
    marker = node_modules / ".package-lock.json"
    marker.write_text("{}")
    if mtime is not None:
        os.utime(marker, (mtime, mtime))
    return marker


def test_needs_install_when_root_node_modules_missing(tmp_path: Path) -> None:
    _make_workspace(tmp_path)
    assert needs_install(tmp_path) is True


def test_needs_install_when_install_marker_missing(tmp_path: Path) -> None:
    _make_workspace(tmp_path)
    (tmp_path / "node_modules").mkdir()
    assert needs_install(tmp_path) is True


def test_no_install_when_marker_is_newer(tmp_path: Path) -> None:
    _make_workspace(tmp_path)
    _age_manifests(tmp_path)
    _mark_installed(tmp_path, mtime=2000)
    assert needs_install(tmp_path) is False


@pytest.mark.parametrize(
    "touched",
    [
        "package-lock.json",
        "package.json",
        "frontend/package.json",
        "frontend-v2/package.json",
        "packages/web-core/package.json",
    ],
)
def test_needs_install_when_any_manifest_is_newer(tmp_path: Path, touched: str) -> None:
    _make_workspace(tmp_path)
    _age_manifests(tmp_path)
    _mark_installed(tmp_path, mtime=1500)
    os.utime(tmp_path / touched, (2000, 2000))
    assert needs_install(tmp_path) is True


def test_needs_install_when_an_app_still_has_a_standalone_install(
    tmp_path: Path,
) -> None:
    _make_workspace(tmp_path)
    _age_manifests(tmp_path)
    _mark_installed(tmp_path, mtime=2000)
    legacy = tmp_path / "frontend" / "node_modules"
    legacy.mkdir()
    (legacy / ".package-lock.json").write_text("{}")
    assert needs_install(tmp_path) is True


def test_workspace_bin_links_in_an_app_are_not_a_standalone_install(
    tmp_path: Path,
) -> None:
    _make_workspace(tmp_path)
    _age_manifests(tmp_path)
    _mark_installed(tmp_path, mtime=2000)
    (tmp_path / "frontend" / "node_modules" / ".bin").mkdir(parents=True)
    assert needs_install(tmp_path) is False


def test_install_command_follows_the_lockfile(tmp_path: Path) -> None:
    _make_workspace(tmp_path)
    assert install_command(tmp_path) == ["npm", "ci"]

    (tmp_path / "package-lock.json").unlink()

    assert install_command(tmp_path) == ["npm", "install"]
