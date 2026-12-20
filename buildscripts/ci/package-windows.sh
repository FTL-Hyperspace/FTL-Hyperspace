#!/bin/bash
set -e

SCRIPT_DIR=$( cd -- "$( dirname -- "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )
REPO_ROOT=$(cd $SCRIPT_DIR/../.. && pwd)
VERSION="$1"

if [ -z "$VERSION" ]; then
    echo "Error: Version number required"
    echo "Usage: $0 <version>"
    exit 1
fi

cd "$REPO_ROOT"

EXTRACT_DIR="Windows - Extract these files into where FTLGame.exe is"

echo "=== Packaging Windows release $VERSION ==="

# --- Mod zip ---
rm -rf build-package-windows
mkdir -p "build-package-windows/${EXTRACT_DIR}"

cp -r "Release Files/Windows/mod/"* "build-package-windows/${EXTRACT_DIR}/"
cp "Release Files/Windows/README.txt" "build-package-windows/"
cp LICENSE COPYRIGHT.md "build-package-windows/"

# Package Hyperspace.ftl from Mod Files
"$SCRIPT_DIR/package-basemod.sh" build-package-windows/Hyperspace.ftl

# Built dll for each version
cp build-windows-1.6.9-release/Hyperspace.dll "build-package-windows/${EXTRACT_DIR}/"
cp build-windows-1.6.12-release/Hyperspace.1.6.12.x86.dll "build-package-windows/${EXTRACT_DIR}/"
cp build-windows-1.6.13-release/Hyperspace.1.6.13.x86.dll "build-package-windows/${EXTRACT_DIR}/"
# New open-source xinput1_4.dll with smart version detection (no longer a binary blob)
cp build-windows-loader/xinput1_4.dll "build-package-windows/${EXTRACT_DIR}/"

cd build-package-windows
zip -r "../FTL.Hyperspace.${VERSION}-Windows.zip" *
cd ..

echo "=== Package created: FTL.Hyperspace.${VERSION}-Windows.zip ==="
