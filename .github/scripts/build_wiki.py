#!/usr/bin/env python3
# ==============================================================================
# SCRIPT      : build_wiki.py
# ==============================================================================
# Synopsis    : Generate the wiki pages that carry the same text as a document
#               in docs/.
# Description : docs/ is the source for every page that says the same thing in
#               both places. This utility writes each such wiki page from its
#               source document, changing only what a wiki needs changed:
#
#                 - A link to another generated document becomes a link to that
#                   wiki page (USAGE_GUIDE.md#anchor -> Usage-Guide#anchor).
#                 - A link to a file of the repository (the README, conf/,
#                   templates/, the LICENSE) becomes a link to that file on
#                   GitHub, because a wiki has no such file beside it.
#                 - A link into docs/wiki/ becomes a link to that wiki page.
#                 - A bare mention of a generated document's file name in
#                   prose becomes a link to its wiki page.
#                 - A first line records where the page came from.
#
#               Text inside code fences and code spans is copied unchanged.
#               The pages that exist only in the wiki (Home, Quick-Start-Guide,
#               Operational-Scenarios, Architecture-and-Design,
#               Configuration-Reference, _Sidebar, _Footer) are written by
#               hand and are not touched. Changelog.md is kept by
#               add_changelog.py and is not touched either.
# Execution   : python3 .github/scripts/build_wiki.py            write the pages
#               python3 .github/scripts/build_wiki.py --check    exit 1 if a page is stale
#               python3 .github/scripts/build_wiki.py --list     show source -> page
# Notes       : - Run from the project root, or pass --root
#               - --check writes nothing; `make docs-check` runs it
#               - A page is written only when its content would change
#               - Standard library only
# Version     : 1.2.4
# ==============================================================================

"""Generate the wiki pages that carry the same text as a document in docs/."""

from __future__ import annotations

import argparse
import posixpath
import re
import sys
from pathlib import Path

# Source document in docs/ -> wiki page (file name without .md).
PAGES: dict[str, str] = {
    "USAGE_GUIDE.md": "Usage-Guide",
    "SETUP_GUIDE.md": "Setup-Guide",
    "SECURITY.md": "Security-Policy",
    "TROUBLESHOOTING_GUIDE.md": "Troubleshooting-Guide",
    "Frequently_Asked_Questions_(FAQ).md": "Frequently-Asked-Questions-(FAQ)",
    "DEVELOPER_GUIDE.md": "Developer-Guide",
    "DEVELOPMENT_GUIDE.md": "Development-Guide",
    "CONTRIBUTING.md": "Contributing",
}

# Documents in docs/ that are not generated but have a wiki page of their own.
OTHER_PAGES: dict[str, str] = {
    "CHANGELOG.md": "Changelog",
    "README.md": "Home",
}

REPOSITORY: str = "https://github.com/Sandler73/Socat-Network-Operations-Manager"
BRANCH: str = "main"

# [text](target) or [text](target "title"); the target may hold balanced
# parentheses, as the FAQ's file name does. Images are left alone.
LINK = re.compile(r"(?<!\!)\[([^\]]*)\]\(\s*(<[^>]+>|(?:[^()\s]|\([^()\s]*\))+)((?:\s+\"[^\"]*\")?)\s*\)")
CODE_SPAN = re.compile(r"`[^`]*`")
SCHEME = re.compile(r"[a-z][a-z0-9+.-]*:")


def banner(source: str) -> str:
    """Return the first line of a generated page.

    Args:
        source: File name of the source document in docs/.
    """
    return (f"<!-- Generated from docs/{source} by .github/scripts/build_wiki.py. "
            "Edit that file, then run: make wiki -->")


def rewrite_target(target: str, root: Path) -> str:
    """Return the wiki form of one link target found in a docs/ document.

    Args:
        target: The link target as written, relative to docs/.
        root: Project root, used to tell a directory from a file.

    Returns:
        The target a wiki page should use: unchanged for an external link or
        an in-page anchor, a page name for a document that has a wiki page,
        and a GitHub URL for any other file of the repository.
    """
    if SCHEME.match(target) or target.startswith("#"):
        return target
    file_part, hash_mark, anchor = target.partition("#")
    suffix: str = hash_mark + anchor
    if file_part in PAGES:
        return PAGES[file_part] + suffix
    if file_part in OTHER_PAGES:
        return OTHER_PAGES[file_part] + suffix
    normal: str = posixpath.normpath(posixpath.join("docs", file_part))
    if normal == "docs/wiki":
        return "Home"
    if normal.startswith("docs/wiki/"):
        page: str = normal[len("docs/wiki/"):]
        return (page[:-3] if page.endswith(".md") else page) + suffix
    kind: str = "tree" if (root / normal).is_dir() else "blob"
    return f"{REPOSITORY}/{kind}/{BRANCH}/{normal}{suffix}"


def rewrite_line(line: str, root: Path) -> str:
    """Rewrite the links and document names in one line of prose.

    Code spans are set aside first and restored last, so a file name shown as
    code stays the file name.

    Args:
        line: One line outside any code fence.
        root: Project root.
    """
    held: list[str] = []

    def _hold(text: str) -> str:
        held.append(text)
        return f"\x00{len(held) - 1}\x00"

    work: str = CODE_SPAN.sub(lambda found: _hold(found.group(0)), line)

    def _link(found: re.Match[str]) -> str:
        text, target, title = found.group(1), found.group(2).strip("<>"), found.group(3)
        new_target: str = rewrite_target(target, root)
        new_text: str = PAGES.get(text, text) if text == target else text
        if "(" in new_target and not new_target.startswith("<"):
            new_target = f"<{new_target}>"
        return _hold(f"[{new_text}]({new_target}{title})")

    work = LINK.sub(_link, work)
    for name, page in PAGES.items():
        if name in work:
            target: str = f"<{page}>" if "(" in page else page
            work = work.replace(name, _hold(f"[{page}]({target})"))
    # Restore in reverse so a held link that itself holds a code span resolves.
    for index in range(len(held) - 1, -1, -1):
        work = work.replace(f"\x00{index}\x00", held[index])
    return work


def render(source: str, text: str, root: Path) -> str:
    """Return the wiki page for one source document.

    Args:
        source: File name of the document in docs/.
        text: The document's content.
        root: Project root.
    """
    out: list[str] = [banner(source)]
    fence: str = ""
    for line in text.split("\n"):
        stripped: str = line.lstrip()
        marker = re.match(r"(`{3,}|~{3,})", stripped)
        if marker:
            if not fence:
                fence = marker.group(1)
            elif stripped.startswith(fence) and stripped.strip() == fence:
                fence = ""
            out.append(line)
            continue
        out.append(line if fence else rewrite_line(line, root))
    return "\n".join(out)


def build(root: Path) -> dict[Path, str]:
    """Return every generated page's path and content.

    Args:
        root: Project root.

    Raises:
        FileNotFoundError: If a source document is missing.
    """
    pages: dict[Path, str] = {}
    for source, page in PAGES.items():
        document: Path = root / "docs" / source
        if not document.is_file():
            raise FileNotFoundError(f"source document not found: {document}")
        pages[root / "docs" / "wiki" / f"{page}.md"] = render(
            source, document.read_text(encoding="utf-8"), root)
    return pages


def stale(root: Path) -> list[str]:
    """Return the generated pages whose file differs from what would be written.

    Args:
        root: Project root.
    """
    out: list[str] = []
    for path, content in build(root).items():
        current: str | None = path.read_text(encoding="utf-8") if path.is_file() else None
        if current != content:
            out.append(str(path.relative_to(root)))
    return out


def main(argv: list[str] | None = None) -> int:
    """Write, check, or list the generated wiki pages.

    Returns:
        0 on success; 1 when --check finds a stale page or a source is missing.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--check", action="store_true", help="write nothing; exit 1 if a page is stale")
    parser.add_argument("--list", action="store_true", help="list source -> page and exit")
    args = parser.parse_args(argv)
    root: Path = args.root.resolve()

    if args.list:
        for source, page in PAGES.items():
            print(f"docs/{source} -> docs/wiki/{page}.md")
        return 0
    try:
        if args.check:
            behind: list[str] = stale(root)
            for name in behind:
                print(f"{name}: differs from its source document; run: make wiki", file=sys.stderr)
            if not behind:
                print(f"wiki: {len(PAGES)} generated page(s) match their source documents")
            return 1 if behind else 0
        written: int = 0
        for path, content in build(root).items():
            if not path.is_file() or path.read_text(encoding="utf-8") != content:
                path.write_text(content, encoding="utf-8")
                print(f"wrote {path.relative_to(root)}")
                written += 1
        print(f"wiki: {written} page(s) written, {len(PAGES) - written} already current")
    except (FileNotFoundError, OSError) as exc:
        print(f"build_wiki: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
