#!/usr/bin/env bash
# ==============================================================================
# SCRIPT      : bump_version.sh
# ==============================================================================
# Synopsis    : Version bump utility.
# Description : Replaces the current version string with a new version across
#               every location that must track the current release: source
#               module headers, package metadata, the standalone runner, test
#               headers, packaging metadata, and documentation version metadata
#               (badges, titles, footers, configuration tables, tag examples).
#
#               Changelog files are deliberately excluded -- they carry version
#               history and must retain prior version references.
#
# Execution   : bash .github/scripts/bump_version.sh <OLD_VERSION> <NEW_VERSION>
#               bash .github/scripts/bump_version.sh 0.8.0 0.8.1
#
# Notes       : - Run from the project root
#               - Verifies zero remaining occurrences of OLD_VERSION outside
#                 the changelog files and audit/task records
#               - Exits non-zero if any tracked file still holds OLD_VERSION
#
# Version     : 1.2.4
# ==============================================================================

set -euo pipefail

OLD="${1:?usage: bump_version.sh OLD NEW}"
NEW="${2:?usage: bump_version.sh OLD NEW}"

# Files whose version metadata tracks the current release.
mapfile -t TARGETS < <(
    find src tests -name '*.py' -not -path '*__pycache__*'
    # Ancillary files that carry a version header and must track the release:
    # example configs, certificate helpers, deployment templates, CI workflows,
    # and issue-form templates.
    find certs -maxdepth 1 -type f \( -name '*.cnf' -o -name '*.sh' \) 2>/dev/null
    find conf -maxdepth 1 -type f -name '*.example' 2>/dev/null
    find templates -type f 2>/dev/null
    find .github/workflows -type f -name '*.yml' 2>/dev/null
    find .github/ISSUE_TEMPLATE -type f -name '*.yml' 2>/dev/null
    find .github/codeql -type f -name '*.yml' 2>/dev/null
    printf '%s\n' \
        socat-manager.py \
        pyproject.toml \
        README.md \
        docs/README.md \
        docs/DEVELOPER_GUIDE.md \
        docs/DEVELOPMENT_GUIDE.md \
        docs/SECURITY.md \
        docs/USAGE_GUIDE.md \
        docs/wiki/_Footer.md \
        docs/wiki/Configuration-Reference.md \
        docs/wiki/Development-Guide.md \
        docs/wiki/Security-Policy.md \
        .github/scripts/bump_version.sh \
        .github/scripts/add_changelog.py \
        .github/scripts/resync_devguide_lines.py \
        .github/scripts/check_docs.py \
        .github/scripts/build_wiki.py \
        .github/scripts/e2e.py \
        .github/scripts/package_check.sh \
        .github/scripts/clean_tree_check.sh \
        .github/scripts/release_check.py \
        requirements-dev.txt \
        MANIFEST.in \
        .github/dependabot.yml \
        .github/actionlint.yaml \
        .github/CODEOWNERS
)

for f in "${TARGETS[@]}"; do
    [ -f "$f" ] || continue
    sed -i "s/${OLD//./\\.}/${NEW}/g" "$f"
done

# Verify no tracked file retains the old version.
STALE=0
for f in "${TARGETS[@]}"; do
    [ -f "$f" ] || continue
    if grep -q "${OLD//./\\.}" "$f"; then
        echo "STALE version reference remains: $f" >&2
        STALE=1
    fi
done

if [ "$STALE" -ne 0 ]; then
    exit 1
fi

echo "Version bumped: ${OLD} -> ${NEW} across ${#TARGETS[@]} files"
