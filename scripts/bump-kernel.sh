#!/bin/bash
set -euo pipefail

to_ver="${1:-}"

if [ -z "${to_ver}" ]; then
	echo "${0} <to_ver>"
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

for pkg in "${packages[@]}"; do
	pn="$(basename "${pkg}")"
	skel="${pkg}/${pn}.skel"
	to_ebuild="${pkg}/${pn}-${to_ver}.ebuild"
	cp "${skel}" "${to_ebuild}"
	git add "${to_ebuild}"
	"${script_dir}/portage-run.py" --repo "${repo_root}" -- ebuild "${to_ebuild}" manifest
	git add -u "${pkg}"
done
