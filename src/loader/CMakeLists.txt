# Builds the xinput1_4.dll loader from source (Previously it was shipped as a binary blob)
cmake_minimum_required(VERSION 3.16)
project(HyperspaceLoader CXX)

add_library(HyperspaceLoader SHARED xinput1_4.cpp)
set_target_properties(HyperspaceLoader PROPERTIES OUTPUT_NAME "xinput1_4" PREFIX "")
target_link_libraries(HyperspaceLoader PRIVATE user32)
# Strip the dll to reduce the size and to prevent it from being flagged by antiviruses
target_link_options(HyperspaceLoader PRIVATE -s)
