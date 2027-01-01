#!/usr/bin/env bash
# Ubuntu 24.04 x86-64 build tools, installed only under this checkout.
set -euo pipefail
cd "$(dirname "$0")/../.."
mkdir -p .tmp/mcu
cd .tmp/mcu

fetch_archive() {
    local url=$1 file=$2 digest=$3 directory=$4
    if [[ ! -f $file ]]; then
        curl --fail --location --retry 2 "$url" -o "$file.part"
        mv "$file.part" "$file"
    fi
    printf '%s  %s\n' "$digest" "$file" | sha256sum --check
    if [[ ! -d $directory ]]; then
        local stage
        stage=$(mktemp -d)
        tar -xf "$file" --strip-components=1 -C "$stage"
        mv "$stage" "$directory"
    fi
}

arm=arm-gnu-toolchain-13.2.Rel1-x86_64-arm-none-eabi
fetch_archive "https://developer.arm.com/-/media/Files/downloads/gnu/13.2.Rel1/binrel/$arm.tar.xz" \
    gnu.tar.xz 6cd1bbc1d9ae57312bcd169ae283153a9572bd6a8e4eeae2fedfbc33b115fdbb "$arm"
fetch_archive https://codeload.github.com/zephyrproject-rtos/zephyr/tar.gz/refs/tags/v3.7.0 \
    zephyr.tar.gz 3b27e54752af40ff9854626aca609ef52e5cb4eee7de836065547681437e1f80 zephyr-3.7.0
# CMSIS revision pinned in Zephyr 3.7.0's west.yml.
fetch_archive https://codeload.github.com/zephyrproject-rtos/cmsis/tar.gz/4b96cbb174678dcd3ca86e11e1f24bc5f8726da0 \
    cmsis.tar.gz 2a65f1f77154f53f5ff17faf4cf7a66244e9179fa06d7b0404d8a38727352062 cmsis

if [[ ! -x tool/usr/bin/qemu-system-arm || ! -x tool/usr/bin/dtc ]]; then
    mkdir -p tool
    stage=$(mktemp -d)
    (cd "$stage" && apt-get download qemu-system-arm qemu-system-common qemu-system-data device-tree-compiler)
    for pkg in "$stage"/*.deb; do
        dpkg-deb -x "$pkg" tool
    done
fi
tool/usr/bin/qemu-system-arm --version
tool/usr/bin/dtc --version
"$arm/bin/arm-none-eabi-gcc" --version
/usr/bin/cmake --version
ninja --version

unset PYTHONPATH
python3 -m venv --without-pip zenv
python3 -m pip --python zenv/bin/python install --no-cache-dir -r zephyr-3.7.0/scripts/requirements-base.txt
