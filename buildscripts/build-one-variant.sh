#!/bin/bash
set -e

SCRIPT_DIR=$( cd -- "$( dirname -- "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )

BUILD_DIR="$1"
TOOLCHAIN_NAME="$2"
FTL_VERSION="$3"
BUILD_TYPE="$4"
VCPKG_ROOT="${5:-/vcpkg}"  # Default to /vcpkg for Linux/Windows, can override for macOS

pushd $SCRIPT_DIR/..

# Enable testing for all debug builds
if [ "$BUILD_TYPE" = "Debug" ]; then
    TESTING_FLAG="-DENABLE_TESTING=ON"
else
    TESTING_FLAG="-DENABLE_TESTING=OFF"
fi

cmake -DCMAKE_TOOLCHAIN_FILE=${VCPKG_ROOT}/scripts/buildsystems/vcpkg.cmake \
    "-DVCPKG_HOST_TRIPLET=$TOOLCHAIN_NAME" \
    "-DVCPKG_TARGET_TRIPLET=$TOOLCHAIN_NAME" \
    "-DVCPKG_CHAINLOAD_TOOLCHAIN_FILE=${VCPKG_ROOT}/scripts/toolchains/${TOOLCHAIN_NAME}.cmake" \
    "-DCMAKE_BUILD_TYPE=$BUILD_TYPE" \
    "-DFTL_VERSION=$FTL_VERSION" \
    $TESTING_FLAG \
    -S . -B $BUILD_DIR -G Ninja

ninja -C $BUILD_DIR

# Editors and clangd pick up the last built variant from the repository root
if [ -z "$HS_SKIP_COMPILE_COMMANDS" ]; then
    cp -f "$BUILD_DIR/compile_commands.json" compile_commands.json
fi

popd
