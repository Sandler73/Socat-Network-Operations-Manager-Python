#!/usr/bin/env python3
# ==============================================================================
# FILE        : .github/scripts/release_check.py
# ==============================================================================
# Synopsis    : Check that a tag names the release the tree contains
# Description : A release is published from a tag. Before anything is built,
#               this script confirms the tag and the tree agree:
#
#                 - the tag is `v` followed by a version of three numbers
#                 - that version equals `__version__` in the package and
#                   `version` in pyproject.toml
#                 - both changelogs have an entry for it, with a date and
#                   with text under it
#                 - the two changelogs' entries for it are the same text
#                 - no changelog entry is newer than the tag (the release is
#                   the top entry)
#
#               A tag typed wrong, a tag on a commit that was not bumped, or
#               a release with no changelog entry stops here.
#
# Notes       : - Standard library only; reads files, runs nothing.
#               - Exit status: 0 when the tag matches, 1 when it does not,
#                 2 on a usage error.
#               - With --notes FILE the changelog entry's text is written to
#                 FILE, for use as the body of the published release.
#
# Execution   : python3 .github/scripts/release_check.py TAG [--root DIR] [--notes FILE]
#
# Examples    : python3 .github/scripts/release_check.py v1.2.4
#               python3 .github/scripts/release_check.py "$GITHUB_REF_NAME" --notes notes.md
#
# Version     : 1.2.4
# ==============================================================================

"""Check that a tag names the release the tree contains."""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path

TAG = re.compile(r"v(\d+\.\d+\.\d+)")
ENTRY = re.compile(r"^## \[(\d+\.\d+\.\d+)\] -- (\d{4}-\d{2}-\d{2})\s*$", re.M)


def changelog_entry(text: str, version: str) -> tuple[str, str, str] | None:
    """Return (date, body, top version) for ``version``, or None when absent.

    The body is the text between the entry's heading and the next entry's,
    without the horizontal rule that separates entries.
    """
    entries = list(ENTRY.finditer(text))
    for position, found in enumerate(entries):
        if found.group(1) != version:
            continue
        end: int = entries[position + 1].start() if position + 1 < len(entries) else len(text)
        body: str = re.sub(r"(?:^|\n)---\s*$", "", text[found.end():end].strip()).strip()
        return found.group(2), body, entries[0].group(1)
    return None


def check(tag: str, root: Path) -> tuple[list[str], str]:
    """Compare ``tag`` with the tree under ``root``.

    Returns:
        (problems, release notes). No problems means the tag matches.
    """
    problems: list[str] = []
    matched = TAG.fullmatch(tag)
    if not matched:
        return [f"tag '{tag}' is not of the form vX.Y.Z"], ""
    version: str = matched.group(1)

    init: str = (root / "src" / "socat_manager" / "__init__.py").read_text(encoding="utf-8")
    declared = re.search(r'__version__\s*(?::\s*\w+\s*)?=\s*"([^"]+)"', init)
    package_version: str = declared.group(1) if declared else ""
    if package_version != version:
        problems.append(f"the package declares version '{package_version}', the tag says {version}")

    with (root / "pyproject.toml").open("rb") as handle:
        project_version: str = str(tomllib.load(handle).get("project", {}).get("version", ""))
    if project_version != version:
        problems.append(f"pyproject.toml declares version '{project_version}', the tag says {version}")

    bodies: list[str] = []
    for relative in ("docs/CHANGELOG.md", "docs/wiki/Changelog.md"):
        entry = changelog_entry((root / relative).read_text(encoding="utf-8"), version)
        if entry is None:
            problems.append(f"{relative} has no entry for {version}")
            continue
        _date, body, top = entry
        if not body:
            problems.append(f"{relative}: the entry for {version} is empty")
        if top != version:
            problems.append(f"{relative}: the newest entry is {top}, not {version}")
        bodies.append(body)
    if len(bodies) == 2 and bodies[0] != bodies[1]:
        problems.append(f"the two changelogs' entries for {version} differ")

    return problems, (bodies[0] if bodies else "")


def main(argv: list[str] | None = None) -> int:
    """Parse arguments, run the check, report.

    Returns:
        0 when the tag matches the tree, 1 when it does not, 2 on a usage error.
    """
    cli = argparse.ArgumentParser(description="Check that a tag names the release the tree contains.")
    cli.add_argument("tag")
    cli.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    cli.add_argument("--notes", type=Path, default=None, help="write the changelog entry here")
    args = cli.parse_args(argv)

    root: Path = args.root.resolve()
    if not (root / "pyproject.toml").is_file():
        print(f"release-check: {root} is not the repository root", file=sys.stderr)
        return 2

    problems, notes = check(args.tag, root)
    if problems:
        for problem in problems:
            print(f"release-check: {problem}", file=sys.stderr)
        return 1
    if args.notes is not None:
        args.notes.write_text(notes + "\n", encoding="utf-8")
    print(f"release-check: {args.tag} matches the package, pyproject.toml, and both changelogs")
    return 0


if __name__ == "__main__":
    sys.exit(main())
