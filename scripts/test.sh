#!/bin/bash
# test.sh - Run all script syntax checks, Python unit tests, and BATS tests in matrixos-overlay.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${PYTHON:-python3}"
BATS="${BATS:-bats}"

failed=0

echo "=== Shell syntax checks (bash -n) ==="
sh_files=()
while IFS= read -r -d '' f; do
    sh_files+=("${f}")
done < <(find "${REPO_ROOT}/scripts" -maxdepth 2 -name '*.sh' -print0 | sort -z)

if [ ${#sh_files[@]} -eq 0 ]; then
    echo "No .sh scripts found."
else
    for f in "${sh_files[@]}"; do
        if bash -n "${f}"; then
            echo "OK: ${f#"${REPO_ROOT}/"}"
        else
            echo "FAIL: ${f#"${REPO_ROOT}/"}"
            failed=1
        fi
    done
fi
echo

echo "=== Python unit tests ==="
if command -v "${PYTHON}" &>/dev/null; then
    if ! "${PYTHON}" -m unittest discover -s "${REPO_ROOT}/scripts/tests" -p 'test_*.py' -v; then
        failed=1
    fi
else
    echo "FAIL: ${PYTHON} not found in PATH"
    failed=1
fi
echo

echo "=== BATS tests ==="
if command -v "${BATS}" &>/dev/null; then
    bats_files=()
    while IFS= read -r -d '' f; do
        bats_files+=("${f}")
    done < <(find "${REPO_ROOT}/scripts/tests" -name '*_test.bats' -print0 2>/dev/null | sort -z)

    if [ ${#bats_files[@]} -eq 0 ]; then
        echo "No .bats test files found."
    else
        if ! "${BATS}" "${bats_files[@]}"; then
            failed=1
        fi
    fi
else
    echo "SKIP: ${BATS} not found in PATH (set BATS env var to override)"
fi
echo

exit "${failed}"
