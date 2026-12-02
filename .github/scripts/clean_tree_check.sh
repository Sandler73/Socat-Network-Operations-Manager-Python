#!/usr/bin/env bash
# ==============================================================================
# SCRIPT      : clean_tree_check.sh
# ==============================================================================
# Synopsis    : Run a gate the way a hosted CI runner does: in a copy of the
#               tree that holds only what is shipped, optionally as an
#               unprivileged user.
# Description : A gate that passes in the working tree proves less than it
#               seems to. The working tree holds files that are not shipped
#               (runtime state, caches, local configuration), and a developer
#               machine or a container is often root, where a hosted runner is
#               an ordinary user. Both differences have hidden real failures:
#               a file that existed locally and was missing from the
#               repository, and a liveness check that behaved differently for
#               a user who may not signal another user's process.
#
#               This script removes both differences:
#
#                 1. It takes the snapshot `make archive` produces (no runtime
#                    state, no caches, no build output), unpacks it into a
#                    new temporary directory, and removes tasks/ from that
#                    copy: tasks/ holds the development environment's working
#                    records and is not part of the published repository.
#                 2. When git is available it commits that tree and clones it,
#                    so empty directories and anything git would not carry
#                    are absent, exactly as on a runner.
#                 3. It runs the requested make target there. With --user NAME
#                    (root only) the target runs as that user. With
#                    --no-reaper (root only) the target runs in a new PID
#                    namespace whose PID 1 does not collect orphaned
#                    processes, which is how a CI job container behaves: its
#                    PID 1 is a placeholder command, not an init, so a process
#                    that exits after its parent stays in the process table.
#
#               The temporary directory is removed afterwards, by its full
#               path, unless --keep is given.
# Execution   : bash .github/scripts/clean_tree_check.sh [--user NAME] [--no-reaper] [--keep] [TARGET...]
#               TARGET defaults to check-all.
# Examples    : bash .github/scripts/clean_tree_check.sh
#               bash .github/scripts/clean_tree_check.sh test-coverage
#               sudo bash .github/scripts/clean_tree_check.sh --user nobody check-all
#               sudo bash .github/scripts/clean_tree_check.sh --no-reaper test-coverage
# Notes       : - Run from the project root
#               - --user needs root and an existing account; the copy is
#                 created under that account's ownership in a directory the
#                 account can reach
#               - Exit status is the make target's
# Version     : 1.2.4
# ==============================================================================

set -euo pipefail

run_as=""
keep=0
no_reaper=0
targets=()

while [ "$#" -gt 0 ]; do
    case "$1" in
        --user)
            [ "$#" -ge 2 ] || { echo "clean_tree_check: --user needs a name" >&2; exit 2; }
            run_as="$2"; shift 2 ;;
        --keep) keep=1; shift ;;
        --no-reaper) no_reaper=1; shift ;;
        -h|--help) sed -n '2,50p' "$0"; exit 0 ;;
        -*) echo "clean_tree_check: unknown option: $1" >&2; exit 2 ;;
        *) targets+=("$1"); shift ;;
    esac
done
[ "${#targets[@]}" -gt 0 ] || targets=(check-all)

[ -f Makefile ] && [ -d src/socat_manager ] || {
    echo "clean_tree_check: run from the project root" >&2; exit 2; }

if [ -n "$run_as" ]; then
    [ "$(id -u)" -eq 0 ] || { echo "clean_tree_check: --user needs root" >&2; exit 2; }
    id "$run_as" >/dev/null 2>&1 || { echo "clean_tree_check: no such user: $run_as" >&2; exit 2; }
fi

if [ "$no_reaper" -eq 1 ]; then
    [ "$(id -u)" -eq 0 ] || { echo "clean_tree_check: --no-reaper needs root" >&2; exit 2; }
    [ -z "$run_as" ] || { echo "clean_tree_check: --no-reaper and --user cannot be combined" >&2; exit 2; }
    command -v unshare >/dev/null 2>&1 || { echo "clean_tree_check: --no-reaper needs unshare (util-linux)" >&2; exit 2; }
fi

# PID 1 of the new namespace: start the command, wait for that one child, and
# collect nothing else, as the placeholder PID 1 of a job container does.
PID_ONE='import os, subprocess, sys
child = subprocess.Popen(sys.argv[1:])
_, status = os.waitpid(child.pid, 0)
sys.exit(os.waitstatus_to_exitcode(status))'

name="$(basename "$PWD")"
work="$(mktemp -d "${TMPDIR:-/tmp}/socat-manager-clean.XXXXXX")"

# shellcheck disable=SC2329  # invoked by the EXIT trap below
cleanup() {
    if [ "$keep" -eq 1 ]; then
        echo "clean_tree_check: kept $work"
    else
        # The directory was created above by mktemp; it is removed by that path.
        rm -rf -- "$work"
    fi
}
trap cleanup EXIT

echo "clean_tree_check: snapshot of the shipped tree"
make --no-print-directory archive ARCHIVE_TAG=cleancheck >/dev/null
snapshot="$(find dist -maxdepth 1 -name '*+cleancheck.tar.gz' -print -quit)"
[ -n "$snapshot" ] || { echo "clean_tree_check: make archive produced no snapshot" >&2; exit 1; }
mkdir "$work/unpacked"
tar xzf "$snapshot" -C "$work/unpacked"
rm -f -- "$snapshot"

tree="$work/unpacked/$name"

# tasks/ holds working records of the development environment and is never
# published. The copy must not have it, or a gate that reads it would pass
# here and fail in the repository.
if [ -d "$tree/tasks" ]; then
    echo "clean_tree_check: removing tasks/ from the copy (it is not published)"
    rm -rf -- "$tree/tasks"
fi

if command -v git >/dev/null 2>&1; then
    echo "clean_tree_check: committing and cloning, so only what git carries is present"
    git -C "$tree" init -q
    git -C "$tree" add -A
    git -C "$tree" -c user.name=clean-check -c user.email=clean-check@example.invalid \
        commit -q -m "clean tree check"
    git clone -q "$tree" "$work/clone"
    tree="$work/clone"
else
    echo "clean_tree_check: git not found; using the unpacked snapshot as is"
fi

mode=""
[ "$no_reaper" -eq 0 ] || mode=" under a PID 1 that collects no orphans"
echo "clean_tree_check: make ${targets[*]}${run_as:+ as $run_as}${mode}"
status=0
if [ -n "$run_as" ]; then
    chmod 0755 "$work"
    chown -R "$run_as" "$tree"
    home="$(getent passwd "$run_as" | cut -d: -f6)"
    [ -d "$home" ] && [ "$home" != "/" ] || home="$work/home"
    mkdir -p "$home"; chown "$run_as" "$home"
    runuser -u "$run_as" -- test -w "$tree" || {
        echo "clean_tree_check: $run_as cannot reach $tree" >&2
        echo "  Set TMPDIR to a directory that user can enter, for example its home." >&2
        exit 2; }
    (cd "$tree" && runuser -u "$run_as" -- env HOME="$home" PATH="$PATH" make "${targets[@]}") || status=$?
elif [ "$no_reaper" -eq 1 ]; then
    (cd "$tree" && unshare --pid --fork --mount-proc python3 -c "$PID_ONE" make "${targets[@]}") || status=$?
else
    (cd "$tree" && make "${targets[@]}") || status=$?
fi

if [ "$status" -eq 0 ]; then
    echo "clean_tree_check: passed"
else
    echo "clean_tree_check: FAILED (make exited $status)" >&2
fi
exit "$status"
