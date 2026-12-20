#!/bin/bash
set -e

# Fake xinput1_4.dll picks the correct dll when launching (replaces the old blob)
SCRIPT_DIR=$( cd -- "$( dirname -- "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )
REPO_ROOT=$(cd "$SCRIPT_DIR/.." && pwd)

cmake -DCMAKE_TOOLCHAIN_FILE=/vcpkg/scripts/toolchains/x86-windows-ftl.cmake \
    -DCMAKE_BUILD_TYPE=Release \
    -S "$REPO_ROOT/src/loader" -B "$REPO_ROOT/build-windows-loader" -G Ninja
ninja -C "$REPO_ROOT/build-windows-loader"
