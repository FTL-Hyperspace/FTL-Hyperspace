#!/bin/bash
set -e

SCRIPT_DIR=$( cd -- "$( dirname -- "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )

$SCRIPT_DIR/build-one-variant.sh build-windows-1.6.12-debug x86-windows-ftl 1.6.12 Debug
$SCRIPT_DIR/build-one-variant.sh build-windows-1.6.13-debug x86-windows-ftl 1.6.13 Debug
$SCRIPT_DIR/build-one-variant.sh build-windows-1.6.9-debug x86-windows-ftl 1.6.9 Debug
$SCRIPT_DIR/build-one-variant.sh build-linux-1.6.12-debug amd64-linux-ftl 1.6.12 Debug
$SCRIPT_DIR/build-one-variant.sh build-linux-1.6.13-debug amd64-linux-ftl 1.6.13 Debug
$SCRIPT_DIR/build-xinput.sh


$SCRIPT_DIR/build-one-variant.sh build-windows-1.6.12-release x86-windows-ftl 1.6.12 Release
$SCRIPT_DIR/build-one-variant.sh build-windows-1.6.13-release x86-windows-ftl 1.6.13 Release
$SCRIPT_DIR/build-one-variant.sh build-windows-1.6.9-release x86-windows-ftl 1.6.9 Release
$SCRIPT_DIR/build-one-variant.sh build-linux-1.6.12-release amd64-linux-ftl 1.6.12 Release
$SCRIPT_DIR/build-one-variant.sh build-linux-1.6.13-release amd64-linux-ftl 1.6.13 Release
