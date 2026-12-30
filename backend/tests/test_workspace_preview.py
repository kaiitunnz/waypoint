import os
from pathlib import Path

import pytest

from waypoint.settings import Settings, _env_overrides
from waypoint.workspace_preview import (
    PRIVATE_FOLDER,
    WorkspacePathError,
    is_denied,
    list_dir,
    rank_files,
    read_text_capped,
    read_text_prefix,
    resolve_existing_file,
    resolve_in_base,
    walk_files,
)


def test_list_dir_orders_dirs_first_and_skips_denied(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path)
    (tmp_path / "zeta.txt").write_text("z", encoding="utf-8")
    (tmp_path / "alpha").mkdir()
    (tmp_path / "beta.txt").write_text("b", encoding="utf-8")
    (tmp_path / ".git").mkdir()  # denied by the default denylist

    entries, truncated, overflow, resolved_dir = list_dir(
        tmp_path,
        "",
        10,
        denylist=settings.workspace_denylist,
        follow_symlinks=settings.workspace_follow_symlinks,
    )

    assert resolved_dir == tmp_path.resolve()
    assert [entry["name"] for entry in entries] == ["alpha", "beta.txt", "zeta.txt"]
    assert [entry["kind"] for entry in entries] == ["dir", "file", "file"]
    assert all(entry["size"] >= 0 for entry in entries)
    assert all(entry["mtime"] > 0 for entry in entries)
    assert truncated is False
    assert overflow is None


def test_list_dir_reports_overflow(tmp_path: Path) -> None:
    for index in range(4):
        (tmp_path / f"file-{index}.txt").write_text(str(index), encoding="utf-8")

    entries, truncated, overflow, _ = list_dir(tmp_path, "", 2)

    assert [entry["name"] for entry in entries] == ["file-0.txt", "file-1.txt"]
    assert truncated is True
    assert overflow == 2


def test_list_dir_filters_by_name_prefix_before_paging(tmp_path: Path) -> None:
    for index in range(5):
        (tmp_path / f"alpha-{index}.txt").write_text(str(index), encoding="utf-8")
    (tmp_path / "Zeta.txt").write_text("z", encoding="utf-8")
    (tmp_path / "zed").mkdir()

    entries, truncated, overflow, _ = list_dir(tmp_path, "", 2, name_prefix="z")

    assert [entry["name"] for entry in entries] == ["zed", "Zeta.txt"]
    assert truncated is False
    assert overflow is None


def test_list_dir_pages_with_offset(tmp_path: Path) -> None:
    for index in range(5):
        (tmp_path / f"file-{index}.txt").write_text(str(index), encoding="utf-8")

    # The stable sort makes offset paging deterministic across requests.
    first, first_trunc, first_overflow, _ = list_dir(tmp_path, "", 2, offset=0)
    second, _, second_overflow, _ = list_dir(tmp_path, "", 2, offset=2)
    last, last_trunc, last_overflow, _ = list_dir(tmp_path, "", 2, offset=4)

    assert [entry["name"] for entry in first] == ["file-0.txt", "file-1.txt"]
    assert [entry["name"] for entry in second] == ["file-2.txt", "file-3.txt"]
    assert [entry["name"] for entry in last] == ["file-4.txt"]
    assert first_trunc is True and first_overflow == 3
    assert second_overflow == 1
    assert last_trunc is False and last_overflow is None


def test_rank_files_matches_subsequence_and_ranks_basename() -> None:
    paths = [
        "src/components/WorkspaceExplorer.tsx",
        "src/lib/explorer-helpers.ts",
        "docs/explore.md",
        "README.md",
    ]
    matches, truncated = rank_files("explorer", paths, limit=10)

    # "README.md" and "docs/explore.md" lack an "explorer" subsequence (no
    # trailing "r") and are dropped.
    assert matches == [
        "src/lib/explorer-helpers.ts",  # query leads the basename → top
        "src/components/WorkspaceExplorer.tsx",
    ]
    assert truncated is False


_SEGMENT_PATHS = [
    "frontend/src/lib/composer-completions.ts",
    "frontend/src/lib/fuzzy.ts",
    "frontend/src/components/CommandSuggestions.tsx",
    "backend/src/waypoint/runtime.py",
    "docs/frontend-composer.md",
]


def test_rank_files_segment_query_skips_folders_in_order() -> None:
    matches, _ = rank_files("fe/comp", _SEGMENT_PATHS, limit=10)
    assert matches == ["frontend/src/lib/composer-completions.ts"]

    # Each query segment stays inside one path segment, and folder order matters.
    assert rank_files("src/fe/comp", _SEGMENT_PATHS, limit=10)[0] == []
    assert rank_files("lib/fuz", _SEGMENT_PATHS, limit=10)[0] == [
        "frontend/src/lib/fuzzy.ts"
    ]


def test_rank_files_segment_matches_fuzzily_within_a_segment() -> None:
    # Word starts of "composer-completions" and of "CommandSuggestions".
    assert rank_files("lib/cc", _SEGMENT_PATHS, limit=10)[0] == [
        "frontend/src/lib/composer-completions.ts"
    ]
    assert rank_files("comp/cs", _SEGMENT_PATHS, limit=10)[0] == [
        "frontend/src/components/CommandSuggestions.tsx"
    ]
    # A one-letter segment matches only by prefix or word start.
    assert rank_files("f/s/l/f", _SEGMENT_PATHS, limit=10)[0] == [
        "frontend/src/lib/fuzzy.ts"
    ]


def test_rank_files_segment_prefers_abbreviation_over_inner_substring() -> None:
    paths = [
        "docs/references/compaction.md",
        "frontend/src/lib/composer.ts",
    ]
    # "fe" abbreviates "frontend" from its first letter; inside "references"
    # it is only a substring.
    matches, _ = rank_files("fe/comp", paths, limit=10)
    assert matches == ["frontend/src/lib/composer.ts", "docs/references/compaction.md"]


def test_rank_files_trailing_slash_lists_files_under_matched_folders() -> None:
    matches, _ = rank_files("fe/lib/", _SEGMENT_PATHS, limit=10)
    assert sorted(matches) == [
        "frontend/src/lib/composer-completions.ts",
        "frontend/src/lib/fuzzy.ts",
    ]


def test_rank_files_segment_ranks_tighter_matches_first() -> None:
    paths = ["a/deep/nested/src/util.py", "src/util.py", "src/utilities/x.py"]
    matches, _ = rank_files("src/util", paths, limit=10)
    # Exact-ish basename on the shortest path wins; a folder named "utilities"
    # can't satisfy the file-name segment.
    assert matches == ["src/util.py", "a/deep/nested/src/util.py"]


def test_rank_files_empty_query_matches_nothing() -> None:
    assert rank_files("", ["a.py", "b.py"]) == ([], False)


def test_rank_files_reports_truncation() -> None:
    paths = [f"file-{i}-match.txt" for i in range(5)]
    matches, truncated = rank_files("match", paths, limit=2)
    assert len(matches) == 2
    assert truncated is True


def test_walk_files_prunes_denied_dirs(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("x", encoding="utf-8")

    found, truncated = walk_files(tmp_path, denylist=[".git"])
    assert "src/app.py" in found
    assert all(".git" not in path for path in found)
    assert truncated is False


def test_walk_files_honors_visit_cap(tmp_path: Path) -> None:
    for index in range(10):
        (tmp_path / f"f{index}.txt").write_text("x", encoding="utf-8")
    found, truncated = walk_files(tmp_path, visit_cap=4)
    assert truncated is True
    assert len(found) <= 4


def _touch(root: Path, *rels: str) -> None:
    for rel in rels:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")


def test_walk_files_skips_bulky_dirs(tmp_path: Path) -> None:
    _touch(
        tmp_path,
        "src/app.py",
        "dist/bundle.js",
        "target/notes.txt",
        "web/node_modules/pkg/index.js",
        "src/__pycache__/app.pyc",
        "env/pyvenv.cfg",
        "env/lib/site.py",
        "rust/target/CACHEDIR.TAG",
        "rust/target/debug/out",
        "conda/conda-meta/history",
        "conda/bin/tool",
    )

    found, truncated = walk_files(tmp_path)

    assert sorted(found) == ["dist/bundle.js", "src/app.py", "target/notes.txt"]
    assert truncated is False


def test_walk_files_keeps_a_marked_root(tmp_path: Path) -> None:
    _touch(tmp_path, "pyvenv.cfg", "lib/site.py")

    found, _ = walk_files(tmp_path)

    assert sorted(found) == ["lib/site.py", "pyvenv.cfg"]


def test_walk_files_reads_overlapping_roots_once(tmp_path: Path) -> None:
    _touch(tmp_path, "a/b/c.log", "cache/CACHEDIR.TAG", "cache/3/data", "x.log")

    found, truncated = walk_files(
        tmp_path,
        roots=["a", "a/b", "a/b/c.log", "cache", "cache/3", "x.log", "gone.log"],
        exclude={"x.log"},
    )

    assert found == ["a/b/c.log"]
    assert truncated is False


def test_walk_files_cap_keeps_shallow_files_of_every_root(tmp_path: Path) -> None:
    deep = [f"{root}/d/f{i}" for root in ("a", "b") for i in range(10)]
    _touch(tmp_path, "a/top.md", "b/top.md", *deep)

    found, truncated = walk_files(tmp_path, roots=["a", "b"], visit_cap=4)

    assert {"a/top.md", "b/top.md"} <= set(found)
    assert truncated is True


def test_walk_files_cap_takes_shallow_folders_before_deeper_listed_files(
    tmp_path: Path,
) -> None:
    loose = ["src/a.o", "src/b.o", "src/c.o"]
    _touch(tmp_path, "tmp/notes.md", *loose)

    found, truncated = walk_files(tmp_path, roots=[*loose, "tmp"], visit_cap=2)

    assert "tmp/notes.md" in found
    assert truncated is True


def test_walk_files_leaves_out_names_that_are_not_utf8(tmp_path: Path) -> None:
    _touch(tmp_path, "good.log")
    with open(os.fsencode(tmp_path) + b"/bad\xff.log", "wb"):
        pass

    assert walk_files(tmp_path) == (["good.log"], False)


def test_walk_files_symlinks(tmp_path: Path) -> None:
    _touch(tmp_path, "real/file.txt")
    (tmp_path / "link").symlink_to(tmp_path / "real")
    (tmp_path / "real" / "loop").symlink_to(tmp_path)
    (tmp_path / "file-link").symlink_to(tmp_path / "real" / "file.txt")

    assert walk_files(tmp_path)[0] == ["real/file.txt"]

    found, truncated = walk_files(tmp_path, follow_symlinks=True)

    # The linked folder is listed beside the real one, and the loop ends.
    assert sorted(found) == ["file-link", "link/file.txt", "real/file.txt"]
    assert truncated is False


def test_walk_files_follows_no_link_out_of_the_workspace(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    outside = tmp_path / "ws-outside"
    _touch(tmp_path, "ws/file.txt", "ws-outside/secret.txt")
    (workspace / "dir-link").symlink_to(outside)
    (workspace / "file-link").symlink_to(outside / "secret.txt")

    # The links don't count against the cap either.
    found = walk_files(workspace, follow_symlinks=True, visit_cap=1)

    assert found == (["file.txt"], False)


def test_resolve_in_base_rejects_parent_traversal(tmp_path: Path) -> None:
    with pytest.raises(WorkspacePathError):
        resolve_in_base(tmp_path, "../outside.txt")


def test_resolve_in_base_rejects_symlink_escape(tmp_path: Path) -> None:
    outside = tmp_path.parent / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    link = tmp_path / "outside-link"
    link.symlink_to(outside)

    with pytest.raises(WorkspacePathError):
        resolve_in_base(tmp_path, link.name)


def test_denied_dotfile_and_custom_glob(tmp_path: Path) -> None:
    # The default denylist hides .git and .ssh but leaves other dotfiles
    # (e.g. .env) previewable.
    assert is_denied(".git/config")
    assert is_denied("nested/.ssh/id_rsa")
    assert not is_denied(".env")
    assert not is_denied("nested/.env")
    # Custom globs match case-insensitively; ".*" hides every dotfile.
    assert is_denied("certs/private.pem", ["*.pem"])
    assert is_denied("certs/PRIVATE.PEM", ["*.pem"])
    assert is_denied(".env", [".*"])
    # An explicit empty denylist disables all filtering.
    assert not is_denied(".git/config", [])
    assert not is_denied(".env", [])

    (tmp_path / "visible.txt").write_text("ok", encoding="utf-8")
    (tmp_path / "private.pem").write_text("secret", encoding="utf-8")

    entries, _, _, _ = list_dir(tmp_path, "", 10, denylist=["*.pem"])

    assert [entry["name"] for entry in entries] == ["visible.txt"]


def test_read_text_capped_returns_placeholder_over_limit(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path, workspace_max_file_bytes=3)
    path = tmp_path / "large.txt"
    path.write_text("hello", encoding="utf-8")

    content, truncated, binary, encoding = read_text_capped(
        path, settings.workspace_max_file_bytes
    )

    assert content is None
    assert truncated is True
    assert binary is False
    assert encoding == "utf-8"


def test_read_text_capped_returns_placeholder_for_binary(tmp_path: Path) -> None:
    path = tmp_path / "binary.bin"
    path.write_bytes(b"abc\x00def")

    content, truncated, binary, encoding = read_text_capped(path, 100)

    assert content is None
    assert truncated is False
    assert binary is True
    assert encoding == "utf-8"


# ─── read_text_prefix ───


def test_prefix_reads_small_text_whole(tmp_path: Path) -> None:
    path = tmp_path / "a.txt"
    path.write_text("hello", encoding="utf-8")
    assert read_text_prefix(path, 64) == ("hello", False, False)


def test_prefix_at_exact_limit_is_not_truncated(tmp_path: Path) -> None:
    path = tmp_path / "a.txt"
    path.write_text("abcde", encoding="utf-8")
    content, truncated, binary = read_text_prefix(path, 5)
    assert (content, truncated, binary) == ("abcde", False, False)


def test_prefix_truncates_and_returns_leading_text(tmp_path: Path) -> None:
    path = tmp_path / "a.txt"
    path.write_text("abcdefghij", encoding="utf-8")
    content, truncated, binary = read_text_prefix(path, 4)
    assert (content, truncated, binary) == ("abcd", True, False)


def test_prefix_trims_split_multibyte_character(tmp_path: Path) -> None:
    path = tmp_path / "a.txt"
    path.write_text("é" * 8, encoding="utf-8")
    # 3 bytes cuts the second 2-byte character in half.
    content, truncated, binary = read_text_prefix(path, 3)
    assert (content, truncated, binary) == ("é", True, False)


def test_prefix_reports_binary_for_nul_bytes(tmp_path: Path) -> None:
    path = tmp_path / "a.bin"
    path.write_bytes(b"pre\x00post")
    content, _, binary = read_text_prefix(path, 64)
    assert content is None
    assert binary is True


def test_prefix_reports_binary_for_undecodable_bytes(tmp_path: Path) -> None:
    path = tmp_path / "a.bin"
    path.write_bytes(b"\xff\xfe\xfd")
    content, _, binary = read_text_prefix(path, 64)
    assert content is None
    assert binary is True


def test_prefix_does_not_read_beyond_the_ceiling(tmp_path: Path) -> None:
    path = tmp_path / "big.txt"
    path.write_bytes(b"x" * 10_000)
    content, truncated, _ = read_text_prefix(path, 100)
    assert content is not None
    assert len(content) == 100
    assert truncated is True


def test_env_overrides_parse_workspace_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("WAYPOINT_WORKSPACE_PREVIEW_ENABLED", "false")
    monkeypatch.setenv("WAYPOINT_WORKSPACE_MAX_FILE_BYTES", "1024")
    monkeypatch.setenv("WAYPOINT_WORKSPACE_DENYLIST", ".git, *.pem ,")
    monkeypatch.setenv("WAYPOINT_WORKSPACE_FOLLOW_SYMLINKS", "1")

    overrides = _env_overrides({})

    assert overrides["workspace_preview_enabled"] is False
    assert overrides["workspace_max_file_bytes"] == 1024
    assert overrides["workspace_denylist"] == [".git", "*.pem"]
    assert overrides["workspace_follow_symlinks"] is True


def test_waypoints_private_folder_is_denied_whatever_the_denylist(
    tmp_path: Path,
) -> None:
    private = tmp_path / "data" / PRIVATE_FOLDER / "requests"
    private.mkdir(parents=True)
    (private / "request.json").write_text("secret", encoding="utf-8")

    assert is_denied(f"data/{PRIVATE_FOLDER}/requests/request.json", [])
    found, _ = walk_files(tmp_path, denylist=[])
    assert not any("request.json" in path for path in found)
    with pytest.raises(WorkspacePathError):
        resolve_existing_file(
            tmp_path, f"data/{PRIVATE_FOLDER}/requests/request.json", [], False
        )
    with pytest.raises(WorkspacePathError):
        list_dir(tmp_path, f"data/{PRIVATE_FOLDER}", 10, denylist=[])
