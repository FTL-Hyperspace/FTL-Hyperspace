#! /bin/bash

SOURCE="${BASH_SOURCE[0]}"
while [ -h "$SOURCE" ]; do # resolve $SOURCE until the file is no longer a symlink
  DIR="$( cd -P "$( dirname "$SOURCE" )" >/dev/null 2>&1 && pwd )"
  SOURCE="$(readlink "$SOURCE")"
  [[ $SOURCE != /* ]] && SOURCE="$DIR/$SOURCE" # if $SOURCE was a relative symlink, we need to resolve it relative to the path where the symlink file was located
done
DIR="$( cd -P "$( dirname "$SOURCE" )" >/dev/null 2>&1 && pwd )"

# Ubuntu names the interpreter lua5.3, so let the caller say which one to use
LUA="${LUA:-lua}"

GENERATED="$DIR/../generated"
mkdir -p "$GENERATED"

TEMP=$(mktemp -d)
trap 'rm -rf "$TEMP"' EXIT

cd $DIR/lua

# Keeps the old file when nothing changed so build folders sharing generated/ don't recompile
# after a run that produced the same code
install_generated() {
    local file=$1 name=$2
    if ! cmp -s "$file" "$GENERATED/$name"; then
        mv -f "$file" "$GENERATED/$name"
        echo "updated $name"
    fi
}

# Generates under the final names, the .cpp includes its header by name. versions are the
# FTL_VERSION_NUM values the code is for, conditions that differ between them stay in the code
generate() {
    local stripped_header=$1 signatures=$2 out=$3 name=$4 triple=$5 versions=$6

    mkdir -p "$out"
    # The generator prints every file it writes, which is all of them, every run
    $LUA parsefuncs.lua "$stripped_header" "$signatures" "$out/$name.cpp" "$out/$name.h" "$triple" "$versions" > /dev/null
}

# TODO: Solve this more nicely, windows currently needs special care because it offers multiple versions.
generate ../test/functions/win32/FTLGameStripped.h "../test/functions/win32/1.6.9=10609;../test/functions/win32/1.6.13=10612,10613,10614" "$TEMP" FTLGameWin32 i386-w64-mingw32 ""
install_generated "$TEMP/FTLGameWin32.h" FTLGameWin32.h
install_generated "$TEMP/FTLGameWin32.cpp" FTLGameWin32.cpp

generate ../test/functions/ELF_x86/FTLGameStripped.ELF32.h ../test/functions/ELF_x86/1.6.13   "$TEMP" FTLGameELF32      i386-pc-linux    10612,10613 && install_generated "$TEMP/FTLGameELF32.cpp" FTLGameELF32.cpp && install_generated "$TEMP/FTLGameELF32.h" FTLGameELF32.h
generate ../test/functions/ELF_amd64/FTLGameStripped.h     ../test/functions/ELF_amd64/1.6.13 "$TEMP" FTLGameELF64      x86_64-pc-linux  10612,10613 && install_generated "$TEMP/FTLGameELF64.cpp" FTLGameELF64.cpp && install_generated "$TEMP/FTLGameELF64.h" FTLGameELF64.h
generate ../test/functions/mac/FTLGameStripped.h           ../test/functions/mac/1.6.13       "$TEMP" FTLGameMacOSAMD64 x86_64-pc-darwin 10612,10613 && install_generated "$TEMP/FTLGameMacOSAMD64.cpp" FTLGameMacOSAMD64.cpp && install_generated "$TEMP/FTLGameMacOSAMD64.h" FTLGameMacOSAMD64.h
