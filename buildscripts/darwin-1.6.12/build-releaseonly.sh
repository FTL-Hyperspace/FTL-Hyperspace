#!/bin/bash
set -e

SCRIPT_DIR=$( cd -- "$( dirname -- "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )
REPO_ROOT=$(cd $SCRIPT_DIR/../.. && pwd)

$SCRIPT_DIR/../build-one-variant.sh build-darwin-1.6.12-release amd64-darwin-ftl 1.6.12 Release "${REPO_ROOT}/vcpkg"
