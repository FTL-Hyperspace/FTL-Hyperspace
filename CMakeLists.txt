cmake_minimum_required(VERSION 3.16)
project(Hyperspace CXX)

set(CMAKE_MODULE_PATH "${CMAKE_CURRENT_SOURCE_DIR}/cmake")

# compile_commands.json for editors and clangd
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

# Rules for generated/: hook definitions, swig runtime, version header
include(GeneratedSources)

if(APPLE)
    # Prefer static libraries for dependencies on macOS
    set(BUILD_SHARED_LIBS OFF)
endif()

# Let vcpkg handle Boost automatically
find_package(Boost REQUIRED COMPONENTS filesystem system)

# Let vcpkg handle Lua automatically
find_package(Lua REQUIRED)

# Let vcpkg handle minizip automatically
find_package(minizip REQUIRED)
find_package(ZLIB REQUIRED)

# Let vcpkg handle SDL3 automatically
find_package(SDL3 CONFIG REQUIRED)

if(WIN32)
    find_package(OpenGL REQUIRED)
endif()

# pthread
set(THREADS_PREFER_PTHREAD_FLAG ON)
find_package(Threads REQUIRED)

# SWIG
find_package(SWIG REQUIRED COMPONENTS lua)
include(UseSWIG)

# Setup SWIG *.i files
set(
    swigfiles
        lua/modules/defines.i
        lua/modules/graphics.i
        lua/modules/hyperspace.i
        lua/modules/rapidxml.i
)
set_property(SOURCE ${swigfiles} PROPERTY USE_TARGET_INCLUDE_DIRECTORIES TRUE)
set_property(SOURCE ${swigfiles} PROPERTY CPLUSPLUS ON)

# Name the binary as Hyperspace.dll instead of libHyperspace.dll
set(CMAKE_SHARED_LIBRARY_PREFIX_CXX "")

swig_add_library(
    Hyperspace
    TYPE SHARED
    LANGUAGE lua
    SOURCES ${swigfiles}
)

# Swig runs as part of this target and includes the generated headers
add_dependencies(Hyperspace hs_generated)

target_compile_features(Hyperspace PRIVATE cxx_std_11)

# src/game mirrors FTL's source folders; its headers are included by name, so names must be unique
file(GLOB_RECURSE GAME_HEADERS CONFIGURE_DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/src/game/*.h")
set(GAME_INCLUDE_DIRS "")
set(GAME_HEADER_NAMES "")
foreach(header ${GAME_HEADERS})
    get_filename_component(header_dir ${header} DIRECTORY)
    get_filename_component(header_name ${header} NAME)
    if(header_name IN_LIST GAME_HEADER_NAMES)
        message(FATAL_ERROR "More than one header under src/game is named ${header_name}")
    endif()
    list(APPEND GAME_HEADER_NAMES ${header_name})
    list(APPEND GAME_INCLUDE_DIRS ${header_dir})
endforeach()
list(REMOVE_DUPLICATES GAME_INCLUDE_DIRS)

target_include_directories(
    Hyperspace PRIVATE

    ${Boost_INCLUDE_DIRS}
    ${LUA_INCLUDE_DIR}

    # Include roots; include from a root and not with "../"
    ${GAME_INCLUDE_DIRS}   # "CustomCrew.h", from every src/game folder
    src/zhl                # "zhl.h", "SigScan.h"
    src                    # "Global.h", "helpers/PALMemoryProtection.h", "features/discord/DiscordIntegration.h"
    lua                    # "LuaScriptInit.h"
    generated              # "Version.autogen.hpp", FTLGame<Platform>.*
    ${HS_SWIG_RUNTIME_DIR}  # "swigluarun.h", generated per build folder
    third_party/detours    # "detours.h", "hde.h"

    # Note: Don't vcpkg-fy rapidxml. It's already more than a decade old and we've customized the code to avoid its bug
    #       that leads to a compilation failure. See https://sourceforge.net/p/rapidxml/bugs/16/ for more info.
    third_party/rapidxml   # "rapidxml.hpp"
)
target_link_libraries(
    Hyperspace PRIVATE
    ${LUA_LIBRARIES}
    minizip::minizip
    ZLIB::ZLIB
    Boost::filesystem
    Threads::Threads
    SDL3::SDL3
)

# Sources belong in src/
file(GLOB ROOT_SOURCES "${CMAKE_CURRENT_SOURCE_DIR}/*.cpp" "${CMAKE_CURRENT_SOURCE_DIR}/*.h")
if(ROOT_SOURCES)
    message(FATAL_ERROR "Move these files from the repository root into src/game: ${ROOT_SOURCES}")
endif()

# All src/ sources
file(GLOB_RECURSE HS_SOURCES CONFIGURE_DEPENDS
    "${CMAKE_CURRENT_SOURCE_DIR}/src/*.cpp"
    "${CMAKE_CURRENT_SOURCE_DIR}/src/*.h"
)

# Placed explicitly below
list(FILTER HS_SOURCES EXCLUDE REGEX "/src/(zhl/|loader/|main\\.cpp$)")

# Hooking engine
file(GLOB ZHL_SOURCES CONFIGURE_DEPENDS
    "${CMAKE_CURRENT_SOURCE_DIR}/src/zhl/*.cpp"
    "${CMAKE_CURRENT_SOURCE_DIR}/src/zhl/*.h"
)

# Generated hook definitions for this platform
if(WIN32)
    set(FTLGAME_PLATFORM Win32)
elseif(APPLE)
    set(FTLGAME_PLATFORM MacOSAMD64)
elseif(CMAKE_SIZEOF_VOID_P EQUAL 8)
    set(FTLGAME_PLATFORM ELF64)
else()
    set(FTLGAME_PLATFORM ELF32)
endif()

# Include lua sources
file(GLOB LUA_SOURCES CONFIGURE_DEPENDS
    "${CMAKE_CURRENT_SOURCE_DIR}/lua/*.cpp"
    "${CMAKE_CURRENT_SOURCE_DIR}/lua/*.h"
)

# Enable testing - controlled by ENABLE_TESTING option
option(ENABLE_TESTING "Enable Hyperspace automated testing" OFF)

# The FTL version to build for, code checks it as a number: 1.6.13 is 10613, #if FTL_VERSION_NUM >= 10613
set(FTL_VERSION "" CACHE STRING "FTL version to build for")
if(NOT FTL_VERSION MATCHES "^([0-9]+)\\.([0-9]+)\\.([0-9]+)$")
    message(FATAL_ERROR "Set FTL_VERSION, e.g. -DFTL_VERSION=1.6.13")
endif()
math(EXPR FTL_VERSION_NUM "${CMAKE_MATCH_1} * 10000 + ${CMAKE_MATCH_2} * 100 + ${CMAKE_MATCH_3}")
set(FTL_KNOWN_VERSIONS 1.6.9 1.6.12 1.6.13)
if(NOT FTL_VERSION IN_LIST FTL_KNOWN_VERSIONS)
    message(WARNING "FTL ${FTL_VERSION} is not a known version, known are 1.6.9, 1.6.12 and 1.6.13")
endif()
target_compile_definitions(Hyperspace PRIVATE FTL_VERSION_NUM=${FTL_VERSION_NUM})
set(FTLGAME_CPP generated/FTLGame${FTLGAME_PLATFORM}.cpp)

if(ENABLE_TESTING)
    # Automatically include all test files recursively
    file(GLOB_RECURSE TEST_SOURCES CONFIGURE_DEPENDS
     "${CMAKE_CURRENT_SOURCE_DIR}/tests/*.cpp"
     "${CMAKE_CURRENT_SOURCE_DIR}/tests/*.h"
    )
    target_compile_definitions(Hyperspace PRIVATE HYPERSPACE_TESTING)
    message(STATUS "Hyperspace Testing: ENABLED")
else()
    set(TEST_SOURCES "")
    message(STATUS "Hyperspace Testing: DISABLED")
endif()

target_sources(
    Hyperspace PRIVATE

    # Hook definitions for this platform
    generated/FTLGame${FTLGAME_PLATFORM}.h
    ${FTLGAME_CPP}

    # Test sources first (if enabled) - ensures TestScript hooks into the game loop first
    ${TEST_SOURCES}

    # All src/ sources
    ${HS_SOURCES}

    # all lua files
    ${LUA_SOURCES}

    # Vendored sources
    third_party/detours/hde.cpp

    # Generated files
    ${HS_SWIG_RUNTIME}
    ${CMAKE_CURRENT_SOURCE_DIR}/generated/Version.autogen.hpp

    ${ZHL_SOURCES}

    # Calls ZHL::Init() at load on Linux/macOS, so after every hook and definition
    src/main.cpp
)

target_compile_options(
    Hyperspace PRIVATE

    # Enable SSE2
    -msse -msse2 -mfpmath=sse

    # Error on narrowing conversion
    -Werror=narrowing

    # Error on missing return
    -Werror=return-type

    # No warning for this == nullptr (can be removed once ShipSystem::GetPowerCap workaround is replaced)
    -fno-delete-null-pointer-checks

    # Warn everything
    # TODO: Check if it's meaningful
    # -Wall
)

target_compile_options(Hyperspace PRIVATE -std=c++11)
if(APPLE)
    target_compile_options(Hyperspace PRIVATE -Wno-deprecated-declarations)
endif()

target_compile_definitions(Hyperspace PRIVATE _REENTRANT)
if(UNIX)
    if (APPLE)
        # SDL3 loads OpenGL dynamically on macOS. 
        target_link_libraries(Hyperspace PRIVATE "-framework OpenGL")
    endif()

    # Naming the binary
    if(CMAKE_SIZEOF_VOID_P EQUAL 8)
        set(name_suffix "amd64")
    else()
        set(name_suffix "x86")
    endif()

    set_target_properties(Hyperspace PROPERTIES OUTPUT_NAME "Hyperspace.${FTL_VERSION}.${name_suffix}")
elseif(WIN32)
    # OpenGL, just raw OpenGL goodness
    target_link_libraries(Hyperspace PRIVATE OpenGL::GL)

    target_compile_definitions(Hyperspace PRIVATE BUILD_DLL)

    # Strip symbols from releas builds
    target_link_options(Hyperspace PRIVATE $<$<CONFIG:Release>:-s>)

    # Builds from 1.6.12+ have naming parity with Linux & macOS. 1.6.9 stays Hyperspace.dll
    if(FTL_VERSION_NUM GREATER_EQUAL 10612)
        set_target_properties(Hyperspace PROPERTIES OUTPUT_NAME "Hyperspace.${FTL_VERSION}.x86")
    endif()
endif()

# Discord Rich Presence, on by default on Windows
option(USE_DISCORD "Enable the Discord Rich Presence integration" ${WIN32})

if(USE_DISCORD)
    find_package(DiscordRpc REQUIRED) # From vcpkg & our custom find module

    target_compile_definitions(Hyperspace PRIVATE USE_DISCORD)
    target_link_libraries(Hyperspace PRIVATE DiscordRpc::DiscordRpc)
endif()

