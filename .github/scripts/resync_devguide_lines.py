#!/usr/bin/env python3
# ==============================================================================
# SCRIPT      : resync_devguide_lines.py
# ==============================================================================
# Synopsis    : Resynchronize DEVELOPER_GUIDE line annotations with source.
# Description : The developer guide records, per module, a "Lines:" count and,
#               per documented function, a "Defined at: line N-M (K lines)"
#               annotation. Code changes shift these. This utility recomputes
#               each value directly from the source modules and rewrites the
#               annotations in place. Function boundaries are located by AST,
#               so ranges reflect the actual definition span including its
#               decorators and body.
# Execution   : python3 .github/scripts/resync_devguide_lines.py
# Notes       : - Run from the project root
#               - Only rewrites the numeric annotations; prose is untouched
#               - Reports any documented function it cannot locate in source
# Version     : 1.2.4
# ==============================================================================

"""Resynchronize DEVELOPER_GUIDE line annotations with source."""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

GUIDE = Path("docs/DEVELOPER_GUIDE.md")
SRC = Path("src/socat_manager")

# Map each documented module heading to its source file.
MODULE_FILES = {
    "__init__.py": SRC / "__init__.py",
    "config.py": SRC / "config.py",
    "logging_setup.py": SRC / "logging_setup.py",
    "validation.py": SRC / "validation.py",
    "session.py": SRC / "session.py",
    "commands.py": SRC / "commands.py",
    "process.py": SRC / "process.py",
    "watchdog.py": SRC / "watchdog.py",
    "childproc.py": SRC / "childproc.py",
    "results.py": SRC / "results.py",
    "supervision.py": SRC / "supervision.py",
    "certs.py": SRC / "certs.py",
    "audit.py": SRC / "audit.py",
    "cli.py": SRC / "cli.py",
    "menu.py": SRC / "menu.py",
    "__main__.py": SRC / "__main__.py",
    "modes/pipeline.py": SRC / "modes" / "pipeline.py",
    "modes/listen.py": SRC / "modes" / "listen.py",
    "modes/forward.py": SRC / "modes" / "forward.py",
    "modes/tunnel.py": SRC / "modes" / "tunnel.py",
    "modes/redirect.py": SRC / "modes" / "redirect.py",
    "modes/batch.py": SRC / "modes" / "batch.py",
    "modes/status.py": SRC / "modes" / "status.py",
    "modes/stop.py": SRC / "modes" / "stop.py",
    "modes/restore.py": SRC / "modes" / "restore.py",
    "modes/apply.py": SRC / "modes" / "apply.py",
    "modes/completion.py": SRC / "modes" / "completion.py",
    "modes/doctor.py": SRC / "modes" / "doctor.py",
    "modes/logs.py": SRC / "modes" / "logs.py",
    "modes/audit_view.py": SRC / "modes" / "audit_view.py",
}


def function_spans(path: Path) -> dict[str, tuple[int, int]]:
    """Return {func_name: (start_line, end_line)} for a source file."""
    tree = ast.parse(path.read_text())
    spans: dict[str, tuple[int, int]] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            start = min(
                [d.lineno for d in node.decorator_list] + [node.lineno]
            )
            spans[node.name] = (start, node.end_lineno)
    return spans


def line_count(path: Path) -> int:
    """Return the number of lines in a file."""
    return len(path.read_text().splitlines())


def module_constants(path: Path) -> dict[str, tuple[str, int]]:
    """Return {const_name: (rendered_value, def_line)} for a source file.

    Covers module-level assignments and those one level deep inside a class body
    (dataclass fields and the like). String literals are rendered single-quoted
    to match the guide's convention; every other value is reproduced from its
    exact source expression.
    """
    src = path.read_text()
    tree = ast.parse(src)
    result: dict[str, tuple[str, int]] = {}

    def handle(node: ast.AST) -> None:
        if isinstance(node, ast.Assign):
            names = [t.id for t in node.targets if isinstance(t, ast.Name)]
            value = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names = [node.target.id]
            value = node.value
        else:
            return
        if value is None:
            return
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            rendered = f"'{value.value}'"
        else:
            rendered = ast.get_source_segment(src, value) or ""
        for name in names:
            result[name] = (rendered, node.lineno)

    for node in tree.body:
        handle(node)
        if isinstance(node, ast.ClassDef):
            for sub in node.body:
                handle(sub)
    return result


def main() -> None:
    text = GUIDE.read_text()
    lines = text.split("\n")

    # Per-module span and count tables. Spans are looked up within the module
    # the guide is currently documenting, so a helper defined in several
    # modules (for example _create_capture_log) resolves to the right copy.
    module_spans: dict[str, dict[str, tuple[int, int]]] = {}
    module_consts: dict[str, dict[str, tuple[str, int]]] = {}
    counts: dict[str, int] = {}
    for label, fpath in MODULE_FILES.items():
        if not fpath.is_file():
            continue
        counts[label] = line_count(fpath)
        module_spans[label] = function_spans(fpath)
        module_consts[label] = module_constants(fpath)

    malformed: list[str] = []
    func_re = re.compile(r"^#### `([A-Za-z_][A-Za-z0-9_]*)\(")
    defined_re = re.compile(r"^\*\*Defined at\*\*: line \d+[–-]\d+ \(\d+ lines\)")
    lines_re = re.compile(r"^\*\*Lines\*\*: \d+")
    module_re = re.compile(r"^## `([^`]+)`$")
    const_re = re.compile(
        r"^(- \*\*`)([A-Za-z_][A-Za-z0-9_]*)(`\*\* `[^`]*` = `)(.*)(` \(line )(\d+)(\)\s*)$"
    )
    # A multi-line constant value: the "- **`NAME`** ... = `" opens here but the
    # closing backtick and "(line N)" land on a later line.
    const_open_re = re.compile(
        r"^- \*\*`([A-Za-z_][A-Za-z0-9_]*)`\*\* `[^`]*` = `(?!.*` \(line \d+\)\s*$)"
    )
    const_close_re = re.compile(r"^(.*\(line )(\d+)(\)\s*)$")
    # A constant annotation with no value shown: "- **`NAME`** `TYPE` (line N)".
    const_novalue_re = re.compile(
        r"^(- \*\*`)([A-Za-z_][A-Za-z0-9_]*)(`\*\* `[^`]*` \(line )(\d+)(\)\s*)$"
    )

    updated_defined = 0
    updated_counts = 0
    updated_consts = 0
    missing: list[str] = []
    current_module: str | None = None
    pending_func: str | None = None
    pending_const: str | None = None

    for i, line in enumerate(lines):
        m = module_re.match(line)
        if m:
            current_module = m.group(1)
            pending_func = None
            continue

        if lines_re.match(line) and current_module in counts:
            trailing = "  " if line.endswith("  ") else ""
            lines[i] = f"**Lines**: {counts[current_module]}{trailing}"
            updated_counts += 1
            continue

        cm = const_re.match(line)
        if cm and current_module in module_consts:
            name = cm.group(2)
            consts = module_consts[current_module]
            if name in consts:
                value, lineno = consts[name]
                lines[i] = (
                    f"{cm.group(1)}{name}{cm.group(3)}{value}"
                    f"{cm.group(5)}{lineno}{cm.group(7).rstrip()}"
                )
                updated_consts += 1
            else:
                missing.append(f"{current_module}:{name}")
            pending_const = None
            continue

        # Constant annotation with no value shown.
        nvm = const_novalue_re.match(line)
        if nvm and current_module in module_consts:
            name = nvm.group(2)
            consts = module_consts[current_module]
            if name in consts:
                _, lineno = consts[name]
                lines[i] = (
                    f"{nvm.group(1)}{name}{nvm.group(3)}{lineno}"
                    f"{nvm.group(5).rstrip()}"
                )
                updated_consts += 1
            else:
                missing.append(f"{current_module}:{name}")
            pending_const = None
            continue

        # Opening line of a multi-line constant value: remember the name so its
        # closing "(line N)" line can be resynced.
        com = const_open_re.match(line)
        if com and current_module in module_consts:
            pending_const = com.group(1)
            continue

        # Closing line of a multi-line constant value.
        if pending_const is not None:
            ccm = const_close_re.match(line)
            if ccm and current_module in module_consts:
                consts = module_consts[current_module]
                if pending_const in consts:
                    _, lineno = consts[pending_const]
                    lines[i] = f"{ccm.group(1)}{lineno}{ccm.group(3).rstrip()}"
                    updated_consts += 1
                else:
                    missing.append(f"{current_module}:{pending_const}")
                pending_const = None
                continue

        fm = func_re.match(line)
        if fm:
            pending_func = fm.group(1)
            continue

        # A function's annotation that the pattern cannot read is damage (a
        # number rewritten with a thousands separator, a missing dash). It
        # would otherwise be skipped silently and stay wrong.
        if pending_func and line.startswith("**Defined at**") and not defined_re.match(line):
            malformed.append(f"line {i + 1} ({current_module}:{pending_func}): {line.strip()}")
            pending_func = None
            continue

        if defined_re.match(line) and pending_func:
            spans = module_spans.get(current_module or "", {})
            if pending_func in spans:
                start, end = spans[pending_func]
                lines[i] = (
                    f"**Defined at**: line {start}–{end} ({end - start + 1} lines)"
                )
                updated_defined += 1
            else:
                missing.append(f"{current_module}:{pending_func}")
            pending_func = None

    GUIDE.write_text("\n".join(lines))
    print(f"Updated {updated_defined} 'Defined at' annotations")
    print(f"Updated {updated_counts} module 'Lines' counts")
    print(f"Updated {updated_consts} constant '(line N)' annotations")
    if missing:
        print("Could not locate in source:", ", ".join(sorted(set(missing))))
    if malformed:
        print("Unreadable 'Defined at' annotations (reset each to 'line 0\u20130 (0 lines)' and rerun):")
        for item in malformed:
            print("  " + item)
    if missing or malformed:
        sys.exit(1)


if __name__ == "__main__":
    main()
