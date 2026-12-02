#!/usr/bin/env python3
# ==============================================================================
# SCRIPT      : add_changelog.py
# ==============================================================================
# Synopsis    : Changelog entry insertion utility.
# Description : Inserts a release entry into both changelog files
#               (docs/CHANGELOG.md and docs/wiki/Changelog.md) immediately
#               below the Unreleased section, keeping the two files in sync.
#               The entry body is read from a file so that Markdown content
#               is preserved exactly.
#
# Execution   : python3 .github/scripts/add_changelog.py <VERSION> <DATE> <BODY_FILE>
#               python3 .github/scripts/add_changelog.py 0.8.1 2026-07-14 /tmp/entry.md
#
# Notes       : - Run from the project root
#               - The body file contains the section content only, without the
#                 version heading (the heading is generated)
#               - Exits non-zero if the anchor cannot be located
#
# Version     : 1.2.4
# ==============================================================================

"""Insert a release entry into both changelog files."""

from __future__ import annotations

import sys
from pathlib import Path

CHANGELOGS: tuple[str, ...] = ("docs/CHANGELOG.md", "docs/wiki/Changelog.md")

# The entry is inserted directly before the most recent released version
# heading, which always follows the Unreleased section's horizontal rule.
ANCHOR: str = "\n---\n\n## ["


def main() -> None:
    """Insert the release entry into every changelog file."""
    if len(sys.argv) != 4:
        print("usage: add_changelog.py <VERSION> <DATE> <BODY_FILE>", file=sys.stderr)
        sys.exit(1)

    version: str = sys.argv[1]
    date: str = sys.argv[2]
    body: str = Path(sys.argv[3]).read_text().rstrip("\n")

    entry: str = f"\n---\n\n## [{version}] -- {date}\n\n{body}\n"

    for path_str in CHANGELOGS:
        path: Path = Path(path_str)
        text: str = path.read_text()

        # Locate the rule that closes the Unreleased section.
        index: int = text.find(ANCHOR)
        if index == -1:
            print(f"Anchor not found in {path}", file=sys.stderr)
            sys.exit(1)

        path.write_text(text[:index] + entry + text[index:])
        print(f"Inserted [{version}] into {path}")


if __name__ == "__main__":
    main()
