#!/bin/bash
set -euo pipefail

force=0
stage=0
to_ver=""

while [ $# -gt 0 ]; do
	case "${1}" in
		-f|--force)
			force=1
			shift
			;;
		--stage)
			stage=1
			shift
			;;
		-h|--help)
			echo "Usage: ${0} [--force] [--stage] <to_ver>"
			exit 0
			;;
		-*)
			echo "Error: unknown option: ${1}" >&2
			echo "Usage: ${0} [--force] [--stage] <to_ver>" >&2
			exit 1
			;;
		*)
			if [ -n "${to_ver}" ]; then
				echo "Error: unexpected extra argument: ${1}" >&2
				exit 1
			fi
			to_ver="${1}"
			shift
			;;
	esac
done

if [ -z "${to_ver}" ]; then
	echo "${0} <to_ver>" >&2
	exit 1
fi

if ! python3 -c 'import sys, portage.versions as pv; sys.exit(0 if pv.ververify(sys.argv[1]) else 1)' "${to_ver}"; then
	echo "Error: '${to_ver}' is not a valid Portage version (pass e.g. 7.3.11, without 'matrixos-' prefix)." >&2
	exit 1
fi

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="${PWD}"

packages=(
	sys-kernel/matrixos-kernel
	sys-kernel/matrixos-initramfs
	sys-kernel/matrixos-kconfig
	virtual/dist-kernel
)

# Pre-flight validation across all four packages before mutating any file.
for pkg in "${packages[@]}"; do
	pn="$(basename "${pkg}")"
	skel="${pkg}/${pn}.skel"
	to_ebuild="${pkg}/${pn}-${to_ver}.ebuild"
	if [ ! -f "${skel}" ]; then
		echo "Error: missing skeleton template: ${skel}" >&2
		exit 1
	fi
	if [ -f "${to_ebuild}" ] && [ "${force}" -eq 0 ]; then
		echo "Error: ${to_ebuild} already exists (pass --force to overwrite)." >&2
		exit 1
	fi
done

for pkg in "${packages[@]}"; do
	pn="$(basename "${pkg}")"
	skel="${pkg}/${pn}.skel"
	to_ebuild="${pkg}/${pn}-${to_ver}.ebuild"
	cp "${skel}" "${to_ebuild}"
	"${script_dir}/portage-run.py" --repo "${repo_root}" -- ebuild "${to_ebuild}" manifest
	if [ "${stage}" -eq 1 ]; then
		git add -- "${to_ebuild}" "${pkg}/Manifest"
	fi
done
