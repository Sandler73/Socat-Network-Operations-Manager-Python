#!/usr/bin/env python3
# ==============================================================================
# FILE        : .github/scripts/check_docs.py
# ==============================================================================
# Synopsis    : Check the documentation against the code it describes
# Description : Reads every Markdown document in the repository and verifies
#               each statement a program can verify:
#
#                 commands   every socat-manager command line shown is accepted
#                            by the real argument parser
#                 options    every --option shown as code is one the tool has,
#                            or a listed option of another program
#                 functions  every `name()` shown as code exists in the source
#                 paths      every repository path shown as code exists
#                 links      every relative link resolves, and every anchor
#                            matches a heading as GitHub computes it
#                 make       every `make target` exists in the Makefile
#                 counts     every stated count (tests, files, modules, lines,
#                            functions, coverage floor) equals the tree's
#                 modes      every `chmod` mode is a valid octal mode
#                 versions   no release number other than the current one
#                            appears outside the changelogs
#                 retired    no description of behavior the tool no longer has
#                 wording    none of the words the project does not use
#
#               A finding is printed as  path:line: [check] message  and the
#               exit status is 1 when any enforced check has a finding.
#
# Notes       : - Standard library only. The argument parser is imported from
#                 src/, so the check always reflects the tree it runs in.
#               - PENDING names checks that report without failing. A check
#                 leaves PENDING when the documents have been brought up to
#                 it; nothing else changes.
#               - Changelogs are history: commands, options, functions, paths,
#                 counts, versions, retired terms, and wording are not checked
#                 there. Links are.
#               - Lines can opt out of one check with an HTML comment on the
#                 same line:  <!-- docs-check: ignore=commands -->
#               - The tests are counted by asking pytest to collect them, so
#                 the counts check needs pytest; without it that check is
#                 skipped with a notice, never passed silently.
#
# Execution   : python3 .github/scripts/check_docs.py [--root DIR] [--check NAME]...
#                                           [--strict] [--list] [--json]
#                                           [--write-counts]
#                 --root DIR    repository root (default: this file's parent's parent)
#                 --check NAME  run only the named check; repeatable
#                 --strict      treat PENDING checks as enforced
#                 --list        list the checks and whether each is enforced
#                 --json        print the findings as a JSON document
#                 --write-counts  set every stated count to the tree's value
#                               and print each change; only numbers inside a
#                               phrase that says what is counted are replaced
#
# Examples    : python3 .github/scripts/check_docs.py
#               python3 .github/scripts/check_docs.py --check links --check commands
#               python3 .github/scripts/check_docs.py --strict --json
#
# Version     : 1.2.4
# ==============================================================================

"""Check the documentation against the code it describes."""

from __future__ import annotations

import argparse
import ast
import contextlib
import io
import json
import logging
import re
import shlex
import subprocess
import sys
import tomllib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

# ==============================================================================
# CONFIGURATION
# ==============================================================================

# Checks that report without failing the run. Each leaves this set when the
# documents have been brought up to it. Every check is now enforced; a new
# check may start here while the documents are being brought up to it.
PENDING: frozenset[str] = frozenset()

# Options of other programs that the documents show as code. An option that
# is neither one of the tool's nor listed here is a finding, so documenting a
# new external option means adding it here on purpose.
EXTERNAL_OPTIONS: frozenset[str] = frozenset({
    # pip, venv, build
    "--upgrade", "--break-system-packages", "--user", "--editable", "--no-deps",
    "--force-reinstall", "--require-hashes", "--sdist", "--wheel",
    # pytest and coverage
    "--cov", "--cov-report", "--cov-branch", "--cov-fail-under", "--tb", "--collect-only",
    "--durations", "--strict-markers", "--strict-config",
    # ruff, mypy
    "--select", "--ignore", "--fix", "--unsafe-fixes", "--statistics",
    # git
    "--depth", "--oneline", "--stat", "--abbrev-ref", "--global", "--no-pager",
    # systemd, shadow-utils, journalctl
    "--now", "--system", "--home-dir", "--shell", "--since", "--follow",
    "--user-unit", "--unit", "--no-create-home", "--no-block",
    # logrotate, tcpdump, curl, openssl, setpriv, tar
    "--debug", "--force", "--cacert", "--reuid", "--regid", "--wildcards", "--insecure",
    # this script
    "--root", "--check", "--strict", "--list", "--write-counts",
})

# Names written as `name()` that are not defined in the package: builtins and
# standard-library functions the documents refer to without their module.
EXTERNAL_FUNCTIONS: frozenset[str] = frozenset({
    "main", "print", "open", "input", "len", "range", "str", "int", "sorted", "set",
    "flock", "fork", "setsid", "killpg", "kill", "waitpid", "replace", "chmod",
    "umask", "getpid", "parse_args", "add_argument", "add_parser", "run", "Popen",
    "wait", "print_help",
    # named in the security documents as things the code never calls
    "eval", "exec", "compile", "__import__",
})

# Top-level directories whose paths are checked for existence when shown as code.
CHECKED_DIRECTORIES: tuple[str, ...] = (
    "src", "tests", "docs", "templates", "certs", "conf", ".github",
)

# Descriptions of behavior the tool no longer has: (pattern, what replaced it).
RETIRED: tuple[tuple[str, str], ...] = (
    (r"preexec_fn", "sessions start with start_new_session=True"),
    (r"daemon thread|daemon=True", "the watchdog is one supervisor process per state directory"),
    (r"\b(seven|7) (operational )?modes\b|\ball seven\b", "the tool has fifteen commands"),
    (r"tests/stubs|mock (socat|stubs)|stub (binaries|executables)", "the stubs were removed"),
    (r"socat_manager\.sh|bash (variant|version|implementation)|functional parity",
     "the documents describe this project on its own terms"),
    (r"status --detail", "status takes a target; there is no --detail option"),
    (r"WATCHDOG_PID", "the supervisor is recorded in sessions/supervisor.id"),
    (r"[Pp]aired forward", "the paired-forward prompt was removed"),
    (r"os\.kill\(pid, 0\)", "liveness is decided by the identity token, in three states"),
)

# Words the project's documents do not use.
UNWANTED_WORDS: tuple[str, ...] = (
    "comprehensive", "streamline", "robust", "leverage", "delve", "seamless",
    "utilize", "crucial", "pivotal", "cutting-edge", "game-changer", "empower",
)

MARKER = re.compile(r"<!--\s*docs-check:\s*ignore=([a-z,\s]+?)\s*-->")
VERSION_NUMBER = re.compile(r"(?<![\w.])v?(\d+\.\d+\.\d+)(?![\w.]*\d)")

# ==============================================================================
# DATA
# ==============================================================================


@dataclass(frozen=True)
class Finding:
    """One statement in a document that does not hold."""

    check: str
    path: str
    line: int
    message: str

    def render(self) -> str:
        """Format as path:line: [check] message."""
        return f"{self.path}:{self.line}: [{self.check}] {self.message}"


@dataclass
class Document:
    """A Markdown file, with its lines classified once."""

    path: Path
    rel: str
    lines: list[str]
    in_code: list[bool] = field(default_factory=list)
    code_lang: list[str] = field(default_factory=list)

    @property
    def is_changelog(self) -> bool:
        """Changelogs are history and are exempt from the content checks."""
        return "changelog" in self.path.name.lower()

    @property
    def is_wiki(self) -> bool:
        """Wiki pages link to each other by page name, without an extension."""
        return "wiki" in self.path.parts

    def ignored(self, index: int, check: str) -> bool:
        """Report whether line ``index`` opts out of ``check``."""
        marker = MARKER.search(self.lines[index])
        return bool(marker) and check in {c.strip() for c in marker.group(1).split(",")}

    def prose(self) -> Iterator[tuple[int, str]]:
        """Yield (index, text) for lines outside fenced code blocks."""
        for index, text in enumerate(self.lines):
            if not self.in_code[index]:
                yield index, text


@dataclass
class Tree:
    """Facts about the repository that the documents are checked against."""

    root: Path
    parser: argparse.ArgumentParser
    modes: set[str]
    options: set[str]
    functions: set[str]
    make_targets: set[str]
    version: str
    documents: list[Document]
    counts: dict[str, int] = field(default_factory=dict)
    notices: list[str] = field(default_factory=list)


# ==============================================================================
# LOADING
# ==============================================================================


def load_document(path: Path, root: Path) -> Document:
    """Read a Markdown file and mark which lines are inside a fenced block."""
    lines: list[str] = path.read_text(encoding="utf-8").split("\n")
    doc = Document(path=path, rel=str(path.relative_to(root)), lines=lines)
    fence: str = ""
    lang: str = ""
    for text in lines:
        stripped: str = text.lstrip()
        opened = re.match(r"(`{3,}|~{3,})(.*)$", stripped)
        if fence:
            doc.in_code.append(True)
            doc.code_lang.append(lang)
            if opened and opened.group(1).startswith(fence) and not opened.group(2).strip():
                fence, lang = "", ""
            continue
        if opened:
            fence = opened.group(1)
            lang = opened.group(2).strip().split()[0].lower() if opened.group(2).strip() else ""
            doc.in_code.append(True)
            doc.code_lang.append(lang)
            continue
        doc.in_code.append(False)
        doc.code_lang.append("")
    return doc


def find_documents(root: Path) -> list[Document]:
    """Return every Markdown document the project publishes."""
    paths: list[Path] = [root / "README.md"]
    paths += sorted((root / "docs").glob("*.md"))
    paths += sorted((root / "docs" / "wiki").glob("*.md"))
    paths += [root / name / "README.md" for name in ("certs", "conf", "templates")]
    paths += sorted((root / ".github").glob("*.md"))
    return [load_document(p, root) for p in paths if p.is_file()]


def parser_facts(root: Path) -> tuple[argparse.ArgumentParser, set[str], set[str]]:
    """Import the real parser and collect its modes and option strings."""
    source: str = str(root / "src")
    if source not in sys.path:
        sys.path.insert(0, source)
    # Building the parser logs nothing useful here. Logging is silenced for
    # the import only and restored afterwards: this module is also imported
    # by the test suite, where a global change would outlive the call.
    previous: int = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        from socat_manager.cli import build_parser  # noqa: PLC0415 -- needs sys.path set first

        parser = build_parser()
    finally:
        logging.disable(previous)
    options: set[str] = set()
    modes: set[str] = set()

    def _walk(current: argparse.ArgumentParser, top: bool) -> None:
        for action in current._actions:
            options.update(action.option_strings)
            if isinstance(action, argparse._SubParsersAction):
                if top:
                    modes.update(action.choices)
                for child in action.choices.values():
                    _walk(child, False)

    _walk(parser, True)
    return parser, modes, options


def source_functions(root: Path) -> set[str]:
    """Return every callable name defined in the package.

    Functions, methods, and classes anywhere in a module, and names bound
    at module level (an alias such as ``short = long_name`` is callable
    under both names).
    """
    names: set[str] = set()
    for source in (root / "src").rglob("*.py"):
        module = ast.parse(source.read_text(encoding="utf-8"))
        for node in ast.walk(module):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(node.name)
        for node in module.body:
            if isinstance(node, ast.Assign):
                names.update(t.id for t in node.targets if isinstance(t, ast.Name))
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                names.add(node.target.id)
    return names


def is_module(source: Path) -> bool:
    """Report whether a source file defines anything.

    A package marker that holds only a docstring is not counted as a module;
    one that defines names (the package's version, for example) is.
    """
    body = ast.parse(source.read_text(encoding="utf-8")).body
    for node in body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue  # docstring
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            continue
        return True
    return False


def tree_counts(root: Path, notices: list[str]) -> dict[str, int]:
    """Measure the quantities the documents state."""
    package: Path = root / "src" / "socat_manager"
    sources: list[Path] = sorted(package.rglob("*.py"))
    counts: dict[str, int] = {
        "source_lines": sum(len(p.read_text(encoding="utf-8").splitlines()) for p in sources),
        "source_functions": sum(
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            for p in sources for node in ast.walk(ast.parse(p.read_text(encoding="utf-8")))
        ),
        "source_modules": sum(1 for p in sources if is_module(p)),
        "unit_files": len(list((root / "tests" / "unit").glob("test_*.py"))),
        "integration_files": len(list((root / "tests" / "integration").glob("test_*.py"))),
    }
    with (root / "pyproject.toml").open("rb") as handle:
        project = tomllib.load(handle)
    counts["coverage_floor"] = int(
        project.get("tool", {}).get("coverage", {}).get("report", {}).get("fail_under", 0)
    )
    for key, target in (("tests_total", "tests"), ("tests_unit", "tests/unit"),
                        ("tests_integration", "tests/integration")):
        collected: int | None = collect_tests(root, target)
        if collected is None:
            notices.append("counts: pytest could not collect the tests; test counts were not checked")
            break
        counts[key] = collected
    return counts


def collect_tests(root: Path, target: str) -> int | None:
    """Ask pytest how many tests ``target`` holds; None when it cannot say."""
    try:
        done = subprocess.run(  # noqa: S603 -- fixed argv, no shell
            [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", target],
            cwd=root, capture_output=True, text=True, timeout=120, check=False,
            env={"PYTHONPATH": str(root / "src"), "PATH": "/usr/local/bin:/usr/bin:/bin"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    found = re.search(r"(\d+) tests? collected", done.stdout)
    return int(found.group(1)) if found else None


def load_tree(root: Path, with_counts: bool) -> Tree:
    """Gather everything the checks compare the documents with."""
    parser, modes, options = parser_facts(root)
    makefile: str = (root / "Makefile").read_text(encoding="utf-8")
    init: str = (root / "src" / "socat_manager" / "__init__.py").read_text(encoding="utf-8")
    version = re.search(r'__version__\s*(?::\s*\w+\s*)?=\s*"([^"]+)"', init)
    tree = Tree(
        root=root, parser=parser, modes=modes, options=options,
        functions=source_functions(root),
        make_targets=set(re.findall(r"^([A-Za-z][A-Za-z0-9_-]*)\s*:(?!=)", makefile, re.M)),
        version=version.group(1) if version else "",
        documents=find_documents(root),
    )
    if with_counts:
        tree.counts = tree_counts(root, tree.notices)
    return tree


# ==============================================================================
# HELPERS
# ==============================================================================

COMMAND_START = re.compile(
    r"^(?:\$\s+)?(?:sudo\s+(?:-[A-Za-z]+\s+\S+\s+)*)?(?:env\s+)?(?:[A-Z_][A-Z0-9_]*=\S+\s+)*"
    r"(?:socat-manager|(?:\./)?socat-manager\.py|python3?\s+-m\s+socat_manager"
    r"|python3?\s+(?:\./)?socat-manager\.py)(?:\s+|$)(.*)$"
)
SHELL_OPERATOR = re.compile(r"\s+(?:\d?>{1,2}|\d?>&\d|<|\|{1,2}|&&|&$)|;")
PLACEHOLDER = re.compile(r"<[^>]+>|\[[^\]]*\]|\.\.\.|\$[\w{(]|%[a-zA-Z]|\{[^}]*\}|\bN\b|\bFILE\b|\bPORT\b|\bHOST\b")


def command_arguments(text: str) -> list[str] | None:
    """Return the tool's arguments from a shell line, or None when not a command.

    The line is cut at the first shell operator or comment, so what remains
    is what the tool itself would receive. A line with a placeholder
    (``<port>``, ``[options]``, ``$VAR``) cannot be parsed and returns None.
    """
    started = COMMAND_START.match(text.strip())
    if not started:
        return None
    # Cut at the first shell operator: a pipe, a list operator, or a
    # redirection (with or without a file-descriptor number). The documents
    # do not quote these characters inside the tool's own arguments.
    whole: str = started.group(1)
    if PLACEHOLDER.search(re.split(r"\s#", whole, maxsplit=1)[0]):
        return None  # see template_options() for what is still checked
    rest: str = SHELL_OPERATOR.split(whole, maxsplit=1)[0]
    try:
        tokens: list[str] = shlex.split(rest, comments=True, posix=True)
    except ValueError:
        return None
    if tokens and tokens[0].startswith("("):
        return None  # a label in a diagram, such as "socat-manager (launcher)"
    return tokens


def template_options(text: str) -> tuple[str, list[str]] | None:
    """Return (mode, long options) of a command line that has a placeholder.

    A line such as ``socat-manager status --cleanup <SESSION_ID>`` cannot be
    parsed, but the mode and the option names in it can still be checked.
    Returns None when the line is not a command, has no placeholder, or its
    mode is itself a placeholder.
    """
    started = COMMAND_START.match(text.strip())
    if not started:
        return None
    whole: str = re.split(r"\s#", started.group(1), maxsplit=1)[0]
    if not PLACEHOLDER.search(whole):
        return None
    whole = SHELL_OPERATOR.split(whole.replace("<", " ").replace(">", " "), maxsplit=1)[0]
    words: list[str] = whole.split()
    mode: str = next((w for w in words if re.fullmatch(r"[a-z][a-z-]*", w)), "")
    options: list[str] = [w.split("=")[0] for w in words if re.fullmatch(r"--[a-z][a-z0-9-]*(=.*)?", w)]
    return (mode, options) if mode else None


def joined_code_lines(doc: Document) -> Iterator[tuple[int, str]]:
    """Yield (index, text) for fenced lines, with backslash continuations joined."""
    index: int = 0
    total: int = len(doc.lines)
    while index < total:
        if not doc.in_code[index]:
            index += 1
            continue
        start: int = index
        text: str = doc.lines[index]
        while text.rstrip().endswith("\\") and index + 1 < total and doc.in_code[index + 1]:
            index += 1
            text = text.rstrip()[:-1] + " " + doc.lines[index].strip()
        yield start, text
        index += 1


def code_spans(text: str) -> list[str]:
    """Return the contents of the inline code spans in a line of prose."""
    return re.findall(r"`([^`\n]+)`", text)


def github_slug(heading: str, seen: dict[str, int]) -> str:
    """Compute the anchor GitHub gives a heading.

    Inline formatting is removed, the text is lowercased, every character
    that is not a letter, digit, space, hyphen, or underscore is dropped,
    and spaces become hyphens. A repeated heading gets ``-1``, ``-2``, ...
    """
    text: str = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading)
    text = re.sub(r"<[^>]+>", "", text).replace("`", "").strip().lower()
    slug: str = re.sub(r"[^\w\- ]", "", text).replace(" ", "-")
    count: int = seen.get(slug, 0)
    seen[slug] = count + 1
    return slug if count == 0 else f"{slug}-{count}"


def anchors_of(doc: Document) -> set[str]:
    """Return every anchor a document defines."""
    seen: dict[str, int] = {}
    anchors: set[str] = set()
    for _index, text in doc.prose():
        heading = re.match(r"^#{1,6}\s+(.*?)\s*#*\s*$", text)
        if heading:
            anchors.add(github_slug(heading.group(1), seen))
        anchors.update(re.findall(r"<a\s+(?:name|id)=\"([^\"]+)\"", text))
    return anchors


def number(text: str) -> int:
    """Read a count written with or without thousands separators."""
    return int(text.replace(",", ""))


# ==============================================================================
# CHECKS
# ==============================================================================


def check_commands(tree: Tree) -> Iterator[Finding]:
    """Every command line shown is accepted by the real parser."""
    mode_options: dict[str, set[str]] = {}
    common: set[str] = {o for a in tree.parser._actions for o in a.option_strings}
    for action in tree.parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, child in action.choices.items():
                found: set[str] = set(common)
                stack: list[argparse.ArgumentParser] = [child]
                while stack:
                    current = stack.pop()
                    for inner in current._actions:
                        found.update(inner.option_strings)
                        if isinstance(inner, argparse._SubParsersAction):
                            stack.extend(inner.choices.values())
                mode_options[name] = found
    for doc in tree.documents:
        if doc.is_changelog:
            continue
        # (line index, text, True when the text is an inline span in prose)
        candidates: list[tuple[int, str, bool]] = [(i, t, False) for i, t in joined_code_lines(doc)]
        for index, text in doc.prose():
            candidates += [(index, span, True) for span in code_spans(text)]
        for index, text, inline in candidates:
            if doc.ignored(index, "commands"):
                continue
            argv: list[str] | None = command_arguments(text)
            if not argv:
                template = template_options(text)
                if template and template[0] in mode_options:
                    for option in template[1]:
                        if option not in mode_options[template[0]]:
                            yield Finding("commands", doc.rel, index + 1,
                                          f"`socat-manager {template[0]}` has no option `{option}`")
                continue
            captured = io.StringIO()
            try:
                with contextlib.redirect_stderr(captured), contextlib.redirect_stdout(io.StringIO()):
                    tree.parser.parse_args(argv)
            except SystemExit as exc:
                if exc.code in (0, None):
                    continue
                said: list[str] = captured.getvalue().strip().splitlines()
                reason: str = said[-1].split("error: ")[-1] if said else "rejected by the parser"
                # Prose names a command by its leading words (`socat-manager
                # batch --file`). An inline span is a finding only when it
                # contains something the parser does not know, not when it
                # stops short of a full command.
                if inline and ("expected one argument" in reason or "are required" in reason):
                    continue
                yield Finding("commands", doc.rel, index + 1,
                              f"`socat-manager {' '.join(argv)}`: {reason}")


def check_options(tree: Tree) -> Iterator[Finding]:
    """Every option shown as code in prose is the tool's or a listed external one."""
    known: set[str] = tree.options | EXTERNAL_OPTIONS
    for doc in tree.documents:
        if doc.is_changelog:
            continue
        for index, text in doc.prose():
            if doc.ignored(index, "options"):
                continue
            for span in code_spans(text):
                named = re.fullmatch(r"(--[a-z][a-z0-9-]*)(?:[ =].*)?", span.strip())
                if named and named.group(1) not in known:
                    yield Finding("options", doc.rel, index + 1,
                                  f"`{named.group(1)}` is not an option of the tool "
                                  "(add it to EXTERNAL_OPTIONS if it belongs to another program)")


def check_functions(tree: Tree) -> Iterator[Finding]:
    """Every bare `name()` shown as code is defined in the package."""
    known: set[str] = tree.functions | EXTERNAL_FUNCTIONS
    for doc in tree.documents:
        if doc.is_changelog:
            continue
        for index, text in doc.prose():
            if doc.ignored(index, "functions"):
                continue
            for span in code_spans(text):
                named = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)\(\)", span.strip())
                if named and named.group(1) not in known:
                    yield Finding("functions", doc.rel, index + 1,
                                  f"`{named.group(1)}()` is not defined in src/")


def check_paths(tree: Tree) -> Iterator[Finding]:
    """Every repository path shown as code exists."""
    prefix: str = "|".join(re.escape(name) for name in CHECKED_DIRECTORIES)
    shape = re.compile(rf"(?:{prefix})/[A-Za-z0-9_./@()+-]+")
    for doc in tree.documents:
        if doc.is_changelog:
            continue
        for index, text in doc.prose():
            if doc.ignored(index, "paths"):
                continue
            for span in code_spans(text):
                candidate: str = span.strip()
                if not shape.fullmatch(candidate) or "*" in candidate:
                    continue
                target: str = candidate.rstrip("/").split("::")[0]
                if not (tree.root / target).exists():
                    yield Finding("paths", doc.rel, index + 1, f"`{candidate}` does not exist")


def check_links(tree: Tree) -> Iterator[Finding]:
    """Every relative link resolves and every anchor matches a heading."""
    by_path: dict[Path, Document] = {doc.path.resolve(): doc for doc in tree.documents}
    anchors: dict[Path, set[str]] = {}

    def _anchors(path: Path) -> set[str]:
        if path not in anchors:
            target_doc: Document = by_path.get(path) or load_document(path, tree.root)
            anchors[path] = anchors_of(target_doc)
        return anchors[path]

    # A link target may contain balanced parentheses, as CommonMark allows.
    link = re.compile(r"(?<!\!)\[[^\]]*\]\(\s*(<[^>]+>|(?:[^()\s]|\([^()\s]*\))+)(?:\s+\"[^\"]*\")?\s*\)")
    for doc in tree.documents:
        for index, text in doc.prose():
            if doc.ignored(index, "links"):
                continue
            for raw in link.findall(re.sub(r"`[^`]*`", "", text)):
                target: str = raw.strip("<>")
                if re.match(r"[a-z][a-z0-9+.-]*:", target):
                    continue  # http:, https:, mailto:
                file_part, _, anchor = target.partition("#")
                resolved: Path = doc.path.resolve()
                if file_part:
                    candidates: list[Path] = [doc.path.parent / file_part]
                    if doc.is_wiki or not Path(file_part).suffix:
                        candidates.append(doc.path.parent / f"{file_part}.md")
                    existing = next((c for c in candidates if c.exists()), None)
                    if existing is None:
                        yield Finding("links", doc.rel, index + 1, f"link target `{file_part}` does not exist")
                        continue
                    resolved = existing.resolve()
                if anchor and resolved.suffix == ".md" and resolved.is_file() \
                        and anchor.lower() not in _anchors(resolved):
                    where: str = f" in {file_part}" if file_part else ""
                    yield Finding("links", doc.rel, index + 1, f"no heading produces the anchor `#{anchor}`{where}")


def check_make(tree: Tree) -> Iterator[Finding]:
    """Every `make target` shown exists in the Makefile."""
    shown = re.compile(r"^(?:\$\s+)?(?:sudo\s+)?make((?:\s+[A-Za-z][A-Za-z0-9_-]*(?:=\S+)?)+)\s*(?:#.*)?$")
    for doc in tree.documents:
        if doc.is_changelog:
            continue
        candidates: list[tuple[int, str]] = [(i, t) for i, t in joined_code_lines(doc)]
        for index, text in doc.prose():
            candidates += [(index, span) for span in code_spans(text)]
        for index, text in candidates:
            if doc.ignored(index, "make"):
                continue
            found = shown.match(text.strip())
            if not found:
                continue
            for word in found.group(1).split():
                if "=" not in word and word not in tree.make_targets:
                    yield Finding("make", doc.rel, index + 1, f"`make {word}`: no such target in the Makefile")


# (pattern, fact, what the number counts). Group 1 of each pattern is the number.
COUNT_STATEMENTS: tuple[tuple[str, str, str], ...] = (
    (r"pytest-(\d+)%20tests", "tests_total", "tests in the badge"),
    (r'alt="([\d,]+) Tests"', "tests_total", "tests in the badge text"),
    (r"(?:full|test) suite (?:with |\()([\d,]+) tests", "tests_total", "tests in the suite"),
    (r"Test suite \(([\d,]+) tests\)", "tests_total", "tests in the suite"),
    (r"\| Tests \| ([\d,]+) \(", "tests_total", "tests in the suite"),
    (r"unit/\s+#\s+([\d,]+) tests", "tests_unit", "tests in tests/unit"),
    (r"Unit tests \(([\d,]+) tests\)", "tests_unit", "tests in tests/unit"),
    (r"`tests/unit/` \| ([\d,]+) \|", "tests_unit", "tests in tests/unit"),
    (r"\(([\d,]+) in `tests/unit/`", "tests_unit", "tests in tests/unit"),
    (r"integration/\s+#\s+([\d,]+) tests", "tests_integration", "tests in tests/integration"),
    (r"([\d,]+) in `tests/integration/`\)", "tests_integration", "tests in tests/integration"),
    (r"unit/\s+#\s+[\d,]+ tests \((\d+) files\)", "unit_files", "test files in tests/unit"),
    (r"integration/\s+#\s+[\d,]+ tests \((\d+) files\)", "integration_files", "test files in tests/integration"),
    (r"(\d+) (?:source )?modules, [\d,]+ lines", "source_modules", "source modules"),
    (r"\d+ (?:source )?modules, ([\d,]+) lines", "source_lines", "source lines"),
    (r"\d+ (?:source )?modules, [\d,]+ lines, (\d+) functions", "source_functions", "functions"),
    (r"[Cc]urrent threshold: (\d+)%", "coverage_floor", "the coverage floor"),
    (r"floor enforced at (\d+)%", "coverage_floor", "the coverage floor"),
)


def check_counts(tree: Tree) -> Iterator[Finding]:
    """Every stated count equals the tree's."""
    if not tree.counts:
        return
    for doc in tree.documents:
        if doc.is_changelog:
            continue
        for index, text in enumerate(doc.lines):
            if doc.ignored(index, "counts"):
                continue
            for pattern, fact, what in COUNT_STATEMENTS:
                if fact not in tree.counts:
                    continue
                for found in re.finditer(pattern, text):
                    stated: int = number(found.group(1))
                    if stated != tree.counts[fact]:
                        yield Finding("counts", doc.rel, index + 1,
                                      f"states {stated:,} for {what}; the tree has {tree.counts[fact]:,}")


def write_counts(tree: Tree) -> list[str]:
    """Rewrite every stated count that differs from the tree's.

    Only the number inside a COUNT_STATEMENTS pattern is replaced, so the
    words that say what is counted are part of the match. A bare number
    elsewhere in a document is never touched (a count that happened to equal
    a file mode was once replaced everywhere it appeared).

    Returns:
        One line per replacement made: ``path:line: what, old -> new``.
    """
    changes: list[str] = []
    for doc in tree.documents:
        if doc.is_changelog:
            continue
        dirty: bool = False
        for index, text in enumerate(doc.lines):
            if doc.ignored(index, "counts"):
                continue
            for pattern, fact, what in COUNT_STATEMENTS:
                if fact not in tree.counts:
                    continue
                current: str = doc.lines[index]
                pieces: list[str] = []
                last: int = 0
                for found in re.finditer(pattern, current):
                    stated: str = found.group(1)
                    actual: int = tree.counts[fact]
                    if number(stated) == actual:
                        continue
                    shown: str = f"{actual:,}" if "," in stated or (actual >= 1000 and "%20" not in found.group(0)) else str(actual)
                    pieces.append(current[last:found.start(1)] + shown)
                    last = found.end(1)
                    changes.append(f"{doc.rel}:{index + 1}: {what}, {stated} -> {shown}")
                if pieces:
                    doc.lines[index] = "".join(pieces) + current[last:]
                    dirty = True
        if dirty:
            doc.path.write_text("\n".join(doc.lines), encoding="utf-8")
    return changes


def check_modes(tree: Tree) -> Iterator[Finding]:
    """Every chmod mode shown is a valid octal mode."""
    # A numeric mode is what follows chmod when it starts with a digit;
    # symbolic modes (u+x, go-rwx) and prose after the word are not judged.
    shown = re.compile(r"\bchmod\s+(?:-[A-Za-z]+\s+)*(\d[\d,.]*)")
    for doc in tree.documents:
        for index, text in enumerate(doc.lines):
            if doc.ignored(index, "modes"):
                continue
            for mode in shown.findall(text):
                if not re.fullmatch(r"[0-7]{3,4}", mode):
                    yield Finding("modes", doc.rel, index + 1, f"`chmod {mode}`: not a file mode")


def check_versions(tree: Tree) -> Iterator[Finding]:
    """No release number other than the current one outside the changelogs."""
    series: str = tree.version.split(".")[0]
    for doc in tree.documents:
        if doc.is_changelog:
            continue
        for index, text in doc.prose():
            if doc.ignored(index, "versions"):
                continue
            for found in VERSION_NUMBER.finditer(re.sub(r"https?://\S+", "", text)):
                stated: str = found.group(1)
                if stated.split(".")[0] == series and stated != tree.version \
                        and re.search(r"socat-manager|release|version|since|as of|in v?\d", text, re.I):
                    yield Finding("versions", doc.rel, index + 1,
                                  f"release {stated} in prose; history belongs in the changelog")


def check_retired(tree: Tree) -> Iterator[Finding]:
    """No description of behavior the tool no longer has."""
    for doc in tree.documents:
        if doc.is_changelog:
            continue
        for index, text in enumerate(doc.lines):
            if doc.ignored(index, "retired"):
                continue
            for pattern, now in RETIRED:
                found = re.search(pattern, text)
                if found:
                    yield Finding("retired", doc.rel, index + 1, f"\"{found.group(0)}\": {now}")


def check_wording(tree: Tree) -> Iterator[Finding]:
    """None of the words the project does not use."""
    words = re.compile(r"\b(" + "|".join(re.escape(w) for w in UNWANTED_WORDS) + r")\w*", re.I)
    for doc in tree.documents:
        if doc.is_changelog:
            continue
        for index, text in doc.prose():
            if doc.ignored(index, "wording"):
                continue
            for found in words.finditer(text):
                yield Finding("wording", doc.rel, index + 1, f"\"{found.group(0)}\"")


CHECKS: dict[str, Callable[[Tree], Iterator[Finding]]] = {
    "commands": check_commands,
    "options": check_options,
    "functions": check_functions,
    "paths": check_paths,
    "links": check_links,
    "make": check_make,
    "counts": check_counts,
    "modes": check_modes,
    "versions": check_versions,
    "retired": check_retired,
    "wording": check_wording,
}

# ==============================================================================
# ENTRY POINT
# ==============================================================================


def run(root: Path, selected: list[str], strict: bool) -> tuple[list[Finding], list[Finding], list[str]]:
    """Run the selected checks.

    Returns:
        (enforced findings, pending findings, notices).
    """
    tree: Tree = load_tree(root, with_counts="counts" in selected)
    enforced: list[Finding] = []
    pending: list[Finding] = []
    for name in selected:
        bucket: list[Finding] = pending if (name in PENDING and not strict) else enforced
        bucket.extend(CHECKS[name](tree))
    return enforced, pending, tree.notices


def main(argv: list[str] | None = None) -> int:
    """Parse arguments, run the checks, print the findings.

    Returns:
        0 when no enforced check has a finding, 1 when one has, 2 on a
        usage error.
    """
    cli = argparse.ArgumentParser(description="Check the documentation against the code it describes.")
    cli.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    cli.add_argument("--check", action="append", choices=sorted(CHECKS), default=None)
    cli.add_argument("--strict", action="store_true", help="treat pending checks as enforced")
    cli.add_argument("--list", action="store_true", help="list the checks and exit")
    cli.add_argument("--json", action="store_true", help="print findings as JSON")
    cli.add_argument("--write-counts", action="store_true",
                     help="rewrite the stated counts to the tree's, then exit")
    args = cli.parse_args(argv)

    if args.list:
        for name, function in CHECKS.items():
            state: str = "pending " if name in PENDING else "enforced"
            print(f"{name:10s} {state}  {(function.__doc__ or '').strip()}")
        return 0

    root: Path = args.root.resolve()
    if not (root / "src" / "socat_manager").is_dir():
        print(f"check_docs: {root} is not the repository root", file=sys.stderr)
        return 2

    if args.write_counts:
        counted: Tree = load_tree(root, with_counts=True)
        if counted.notices:
            for notice in counted.notices:
                print(f"notice: {notice}", file=sys.stderr)
            return 1  # never write counts that could not all be measured
        for change in write_counts(counted):
            print(change)
        return 0

    selected: list[str] = args.check or list(CHECKS)
    enforced, pending, notices = run(root, selected, args.strict)

    if args.json:
        print(json.dumps({
            "enforced": [vars(f) for f in enforced],
            "pending": [vars(f) for f in pending],
            "notices": notices,
        }, indent=2))
    else:
        for finding in enforced:
            print(finding.render())
        if pending:
            by_check: dict[str, int] = {}
            for finding in pending:
                by_check[finding.check] = by_check.get(finding.check, 0) + 1
            summary: str = ", ".join(f"{name} {count}" for name, count in sorted(by_check.items()))
            print(f"pending (reported, not enforced; --strict to list): {summary}", file=sys.stderr)
        for notice in notices:
            print(f"notice: {notice}", file=sys.stderr)
        verdict: str = f"{len(enforced)} finding(s)" if enforced else "no findings"
        print(f"docs-check: {len(selected)} check(s), {verdict}", file=sys.stderr)
    return 1 if enforced else 0


if __name__ == "__main__":
    sys.exit(main())
