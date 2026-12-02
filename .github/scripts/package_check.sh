#!/usr/bin/env bash
# ==============================================================================
# FILE        : .github/scripts/package_check.sh
# ==============================================================================
# Synopsis    : Build the distributions and check them as an installed program
# Description : The test suite runs from the source tree with PYTHONPATH set.
#               A defect that exists only in an installed copy (a file missing
#               from the package, state written beside the executable, an
#               entry point that cannot import the package) passes that suite.
#               This script builds the source distribution and the wheel,
#               installs the wheel into a new virtual environment, and runs
#               the tool from a different directory with no PYTHONPATH:
#
#                 1. build the sdist and the wheel into a temporary directory
#                 2. `twine check` both
#                 3. the sdist holds the project files and no run-time files
#                 4. the wheel installs into a clean virtual environment
#                 5. the installed command reports the version in pyproject.toml
#                 6. the installed copy resolves its state directory to the
#                    per-user location (or /var/lib/socat-manager for root),
#                    `doctor` creates nothing, and a session started and
#                    stopped writes nothing inside the virtual environment
#                 7. the end-to-end scenarios pass against the installed command
#
# Notes       : - Needs python3 (3.12 or later), the `build` and `twine`
#                 packages, socat, and network access to fetch the build
#                 backend. Everything is created under one temporary directory
#                 that is removed on exit. Nothing is written to a system
#                 location, including when the script runs as root.
#               - Exit status: 0 when every step passed, 1 otherwise.
#
# Execution   : .github/scripts/package_check.sh [--keep]
#                 --keep   leave the temporary directory in place and print it
#
# Examples    : .github/scripts/package_check.sh
#               make package-check
#
# Version     : 1.2.4
# ==============================================================================

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
KEEP=0
if [[ "${1:-}" == "--keep" ]]; then
    KEEP=1
elif [[ $# -gt 0 ]]; then
    echo "usage: package_check.sh [--keep]" >&2
    exit 2
fi

WORK="$(mktemp -d -t socat-manager-package-XXXXXX)"

# Building the sdist makes setuptools write an egg-info directory beside the
# package. It is removed on exit unless it was there before this run.
EGG_INFO="${ROOT}/src/socat_manager.egg-info"
EGG_INFO_EXISTED=0
[[ -e "${EGG_INFO}" ]] && EGG_INFO_EXISTED=1

cleanup() {
    local status=$?
    # Stop anything step 6 or 7 left running in the temporary state directories.
    if [[ -x "${WORK}/venv/bin/socat-manager" && -d "${WORK}/state/socat-manager" ]]; then
        SOCAT_MANAGER_BASE="${WORK}/state/socat-manager" \
            "${WORK}/venv/bin/socat-manager" stop --all >/dev/null 2>&1 || true
    fi
    if [[ ${EGG_INFO_EXISTED} -eq 0 && -d "${EGG_INFO}" ]]; then
        rm -rf -- "${EGG_INFO}"
    fi
    if [[ ${KEEP} -eq 1 ]]; then
        echo "  work directory kept: ${WORK}"
    else
        rm -rf -- "${WORK}"
    fi
    exit "${status}"
}
trap cleanup EXIT

step() { printf '\n== %s\n' "$1"; }
fail() { printf '  FAIL  %s\n' "$1" >&2; exit 1; }
pass() { printf '  ok    %s\n' "$1"; }

# Run from outside the source tree with a clean import path from here on.
unset PYTHONPATH SOCAT_MANAGER_BASE
EXPECTED_VERSION="$(python3 - "${ROOT}/pyproject.toml" <<'PY'
import sys, tomllib
with open(sys.argv[1], "rb") as handle:
    print(tomllib.load(handle)["project"]["version"])
PY
)"

step "1. Build the source distribution and the wheel"
python3 -m build --outdir "${WORK}/dist" "${ROOT}" >"${WORK}/build.log" 2>&1 \
    || { tail -n 40 "${WORK}/build.log" >&2; fail "python -m build"; }
SDIST="${WORK}/dist/socat_manager-${EXPECTED_VERSION}.tar.gz"
WHEEL="$(find "${WORK}/dist" -maxdepth 1 -name "socat_manager-${EXPECTED_VERSION}-*.whl" | head -n 1)"
[[ -f "${SDIST}" ]] || fail "no sdist named socat_manager-${EXPECTED_VERSION}.tar.gz"
[[ -n "${WHEEL}" && -f "${WHEEL}" ]] || fail "no wheel for version ${EXPECTED_VERSION}"
pass "$(basename "${SDIST}")"
pass "$(basename "${WHEEL}")"

step "2. twine check"
python3 -m twine check "${SDIST}" "${WHEEL}" >"${WORK}/twine.log" 2>&1 \
    || { cat "${WORK}/twine.log" >&2; fail "twine check"; }
pass "metadata and long description render"

step "3. Contents of the source distribution"
tar -tzf "${SDIST}" | sed -E 's#^[^/]+/##' | sort >"${WORK}/sdist.list"
REQUIRED=(
    LICENSE README.md Makefile pyproject.toml requirements-dev.txt socat-manager.py
    src/socat_manager/__init__.py src/socat_manager/__main__.py src/socat_manager/modes/pipeline.py
    docs/USAGE_GUIDE.md docs/SETUP_GUIDE.md docs/CHANGELOG.md docs/wiki/Home.md
    templates/systemd/socat-manager-restore.service templates/systemd/socat-manager@.service
    templates/logrotate/socat-manager templates/README.md
    conf/README.md conf/sessions.toml.example conf/ports.conf.example
    certs/README.md certs/generate-example-cert.sh certs/example-san.cnf
    tests/conftest.py tests/support.py tests/unit/test_validation.py
    .github/scripts/check_docs.py .github/scripts/e2e.py .github/scripts/package_check.sh
)
for wanted in "${REQUIRED[@]}"; do
    grep -qxF -- "${wanted}" "${WORK}/sdist.list" || fail "sdist is missing ${wanted}"
done
pass "${#REQUIRED[@]} required files present"
if grep -E '(^|/)(sessions|logs|audit)/.+|\.session$|socat-(cert|key)-.*\.pem$|\.db$|__pycache__|\.pyc$' \
        "${WORK}/sdist.list" >"${WORK}/sdist.bad"; then
    cat "${WORK}/sdist.bad" >&2
    fail "sdist contains run-time files"
fi
pass "no session records, logs, audit data, generated keys, or bytecode"

unzip -Z1 "${WHEEL}" | sort >"${WORK}/wheel.list"
while IFS= read -r module; do
    grep -qxF -- "${module#src/}" "${WORK}/wheel.list" || fail "wheel is missing ${module#src/}"
done < <(cd "${ROOT}" && find src/socat_manager -name '*.py' | sort)
pass "every source module is in the wheel"

step "4. Install the wheel into a clean virtual environment"
python3 -m venv "${WORK}/venv"
"${WORK}/venv/bin/python" -m pip install --quiet --no-deps "${WHEEL}" >"${WORK}/pip.log" 2>&1 \
    || { cat "${WORK}/pip.log" >&2; fail "pip install"; }
TOOL="${WORK}/venv/bin/socat-manager"
[[ -x "${TOOL}" ]] || fail "the socat-manager command was not installed"
pass "installed with no dependency"

mkdir -p "${WORK}/elsewhere" "${WORK}/home" "${WORK}/state"
cd "${WORK}/elsewhere"

step "5. The installed command reports the version"
REPORTED="$("${TOOL}" --version 2>&1)"
[[ "${REPORTED}" == *"${EXPECTED_VERSION}"* ]] \
    || fail "--version printed '${REPORTED}', expected ${EXPECTED_VERSION}"
pass "${REPORTED}"
IMPORTED="$("${WORK}/venv/bin/python" -c 'import socat_manager, sys; print(socat_manager.__file__)')"
[[ "${IMPORTED}" == "${WORK}/venv/"* ]] || fail "the package was imported from ${IMPORTED}, not from the environment"
pass "imported from the environment, not from the source tree"

step "6. State goes to the state directory, never into the environment"
# Where an installed copy keeps its state depends on who runs it: root uses
# /var/lib/socat-manager, anyone else $XDG_STATE_HOME/socat-manager. `doctor`
# reports the directory without creating it, so the answer is checked first
# and nothing is written to a system location by this script.
if [[ "$(id -u)" -eq 0 ]]; then
    EXPECTED_BASE="/var/lib/socat-manager"
else
    EXPECTED_BASE="${WORK}/state/socat-manager"
fi
EXISTED_BEFORE=0
[[ -e "${EXPECTED_BASE}" ]] && EXISTED_BEFORE=1
REPORTED_BASE="$(HOME="${WORK}/home" XDG_STATE_HOME="${WORK}/state" "${TOOL}" doctor --json 2>/dev/null \
    | python3 -c 'import json, sys
checks = json.load(sys.stdin)["checks"]
detail = next(c["detail"] for c in checks if c["check"] == "base directory")
print(detail.split(" (")[0])')"
[[ "${REPORTED_BASE}" == "${EXPECTED_BASE}" ]] \
    || fail "the installed copy would keep its state in '${REPORTED_BASE}', expected '${EXPECTED_BASE}'"
[[ "${REPORTED_BASE}" != "${WORK}/venv/"* ]] || fail "the state directory is inside the virtual environment"
pass "state directory resolves to ${EXPECTED_BASE}"
if [[ ${EXISTED_BEFORE} -eq 0 && -e "${EXPECTED_BASE}" ]]; then
    fail "doctor created ${EXPECTED_BASE}; it must not write anything"
fi
pass "doctor created nothing"

# Start and stop one session. As root the state directory is given
# explicitly, so the run stays inside the temporary directory.
SESSION_ENV=(HOME="${WORK}/home" XDG_STATE_HOME="${WORK}/state")
if [[ "$(id -u)" -eq 0 ]]; then
    SESSION_ENV+=(SOCAT_MANAGER_BASE="${WORK}/state/socat-manager")
fi
find "${WORK}/venv" -type f -not -name '*.pyc' | sort >"${WORK}/venv.before"
PORT="$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')"
env "${SESSION_ENV[@]}" "${TOOL}" listen --port "${PORT}" --bind 127.0.0.1 --name package-check \
    >"${WORK}/listen.log" 2>&1 || { cat "${WORK}/listen.log" >&2; fail "listen from the installed command"; }
RECORDS=0
if [[ -d "${WORK}/state/socat-manager/sessions" ]]; then
    RECORDS="$(find "${WORK}/state/socat-manager/sessions" -name '*.session' | wc -l)"
fi
[[ "${RECORDS}" -eq 1 ]] || fail "expected one session record under ${WORK}/state/socat-manager, found ${RECORDS}"
pass "session recorded in the state directory"
env "${SESSION_ENV[@]}" "${TOOL}" stop --name package-check >/dev/null 2>&1 \
    || fail "stop from the installed command"
find "${WORK}/venv" -type f -not -name '*.pyc' | sort >"${WORK}/venv.after"
if ! diff "${WORK}/venv.before" "${WORK}/venv.after" >"${WORK}/venv.diff"; then
    cat "${WORK}/venv.diff" >&2
    fail "the tool wrote files inside the virtual environment"
fi
pass "nothing written inside the virtual environment"

step "7. End-to-end scenarios against the installed command"
"${WORK}/venv/bin/python" "${ROOT}/.github/scripts/e2e.py" -- "${TOOL}" || fail "end-to-end scenarios"

printf '\npackage-check: all steps passed (version %s)\n' "${EXPECTED_VERSION}"
