#!/bin/bash

SCRIPT_DIR=$( cd -- "$( dirname -- "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )
$SCRIPT_DIR/../docker-run-in-devcontainer.sh buildscripts/windows-1.6.13/build-releaseonly.sh
