#!/usr/bin/env bats
# End-to-end BATS tests for matrixos-overlay shell scripts.

setup() {
    REPO_ROOT="$(cd "${BATS_TEST_DIRNAME}/../.." && pwd)"
    TMP_ROOT="$(mktemp -d)"
    MOCK_BIN="${TMP_ROOT}/bin"
    EBUILD_LOG="${TMP_ROOT}/ebuild.log"
    TEST_REPO="${TMP_ROOT}/overlay"

    mkdir -p "${MOCK_BIN}" "${TEST_REPO}"

    cat > "${MOCK_BIN}/ebuild" <<EOF
#!/bin/bash
set -eu
printf "%s %s\n" "\$1" "\$2" >> "${EBUILD_LOG}"
pkg_dir="\$(dirname "\$1")"
ls -1 "\${pkg_dir}"/*.ebuild > "\${pkg_dir}/Manifest"
EOF
    chmod +x "${MOCK_BIN}/ebuild"

    # Build a minimal kernel quartet git repo
    for pkg in \
        sys-kernel/matrixos-kernel \
        sys-kernel/matrixos-initramfs \
        sys-kernel/matrixos-kconfig \
        virtual/dist-kernel; do
        pn="$(basename "${pkg}")"
        mkdir -p "${TEST_REPO}/${pkg}"
        cat > "${TEST_REPO}/${pkg}/${pn}.skel" <<'EOF'
EAPI=8
KEYWORDS="amd64"
EOF
        for ver in 7.0.9 7.3 7.3.1 7.3.8 7.3.10; do
            cp "${TEST_REPO}/${pkg}/${pn}.skel" "${TEST_REPO}/${pkg}/${pn}-${ver}.ebuild"
        done
        echo "INITIAL" > "${TEST_REPO}/${pkg}/Manifest"
    done

    git -C "${TEST_REPO}" init -q
    git -C "${TEST_REPO}" config user.email "test@example.com"
    git -C "${TEST_REPO}" config user.name "Test"
    git -C "${TEST_REPO}" add .
    git -C "${TEST_REPO}" commit -q -m "initial"

    export PATH="${MOCK_BIN}:${PATH}"
}

teardown() {
    rm -rf "${TMP_ROOT}"
}

@test "bump-kernel.sh exits non-zero when version argument is missing" {
    run "${REPO_ROOT}/scripts/bump-kernel.sh"
    [ "${status}" -ne 0 ]
    [[ "${output}" == *"<to_ver>"* ]]
}

@test "bump-kernel.sh creates all four kernel quartet ebuilds and regenerates manifests without staging by default" {
    run bash -c "cd '${TEST_REPO}' && '${REPO_ROOT}/scripts/bump-kernel.sh' 7.3.11"
    [ "${status}" -eq 0 ]

    for pkg in \
        sys-kernel/matrixos-kernel \
        sys-kernel/matrixos-initramfs \
        sys-kernel/matrixos-kconfig \
        virtual/dist-kernel; do
        pn="$(basename "${pkg}")"
        [ -f "${TEST_REPO}/${pkg}/${pn}-7.3.11.ebuild" ]
        grep -q "${pn}-7.3.11.ebuild" "${TEST_REPO}/${pkg}/Manifest"
    done

    # Mock ebuild should have been invoked 4 times (once per quartet package)
    [ "$(wc -l < "${EBUILD_LOG}")" -eq 4 ]
    # Default mode does not touch git index
    [ -z "$(git -C "${TEST_REPO}" diff --cached --name-only)" ]
}

@test "bump-kernel.sh --stage stages new ebuilds and updated manifests in git" {
    run bash -c "cd '${TEST_REPO}' && '${REPO_ROOT}/scripts/bump-kernel.sh' --stage 7.3.11"
    [ "${status}" -eq 0 ]
    staged="$(git -C "${TEST_REPO}" diff --cached --name-only)"
    [[ "${staged}" == *"sys-kernel/matrixos-kernel/matrixos-kernel-7.3.11.ebuild"* ]]
    [[ "${staged}" == *"sys-kernel/matrixos-kernel/Manifest"* ]]
}

@test "bump-kernel.sh rejects invalid version or already-existing version without --force" {
    run bash -c "cd '${TEST_REPO}' && '${REPO_ROOT}/scripts/bump-kernel.sh' matrixos-7.3.11"
    [ "${status}" -ne 0 ]
    [[ "${output}" == *"not a valid Portage version"* ]]

    run bash -c "cd '${TEST_REPO}' && '${REPO_ROOT}/scripts/bump-kernel.sh' 7.3.10"
    [ "${status}" -ne 0 ]
    [[ "${output}" == *"already exists"* ]]

    run bash -c "cd '${TEST_REPO}' && '${REPO_ROOT}/scripts/bump-kernel.sh' --force 7.3.10"
    [ "${status}" -eq 0 ]
}

@test "clean-kernel.sh --dry-run preserves repo state and ranks Portage versions" {
    run "${REPO_ROOT}/scripts/clean-kernel.sh" --repo "${TEST_REPO}" --dry-run
    [ "${status}" -eq 0 ]
    [[ "${output}" == *"Keeping latest 3 kernel version(s): 7.3.10, 7.3.8, 7.3.1"* ]]
    [ -f "${TEST_REPO}/sys-kernel/matrixos-kernel/matrixos-kernel-7.0.9.ebuild" ]
    [ ! -f "${EBUILD_LOG}" ]
}

@test "clean-kernel.sh keeps latest 3 kernel versions and updates manifests without touching git index" {
    run "${REPO_ROOT}/scripts/clean-kernel.sh" --repo "${TEST_REPO}"
    [ "${status}" -eq 0 ]

    for pkg in \
        sys-kernel/matrixos-kernel \
        sys-kernel/matrixos-initramfs \
        sys-kernel/matrixos-kconfig \
        virtual/dist-kernel; do
        pn="$(basename "${pkg}")"
        [ ! -f "${TEST_REPO}/${pkg}/${pn}-7.0.9.ebuild" ]
        [ ! -f "${TEST_REPO}/${pkg}/${pn}-7.3.ebuild" ]
        [ -f "${TEST_REPO}/${pkg}/${pn}-7.3.1.ebuild" ]
        [ -f "${TEST_REPO}/${pkg}/${pn}-7.3.8.ebuild" ]
        [ -f "${TEST_REPO}/${pkg}/${pn}-7.3.10.ebuild" ]
        # .skel must remain untouched
        [ -f "${TEST_REPO}/${pkg}/${pn}.skel" ]
    done

    [ "$(wc -l < "${EBUILD_LOG}")" -eq 4 ]
    [ -z "$(git -C "${TEST_REPO}" diff --cached --name-only)" ]
}

@test "clean-kernel.sh fails on nonexistent explicit version" {
    run "${REPO_ROOT}/scripts/clean-kernel.sh" --repo "${TEST_REPO}" 9.9.9
    [ "${status}" -ne 0 ]
    [[ "${output}" == *"not found"* ]]
}
