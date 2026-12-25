cmake_minimum_required(VERSION 3.10)
project(bigos_update_library VERSION 0.1.0 LANGUAGES C)
add_library(bigos_update SHARED bigos_update.c)
set_target_properties(bigos_update PROPERTIES
  PUBLIC_HEADER bigos_update.h
  OUTPUT_NAME "bigos_update"
  C_VISIBILITY_PRESET hidden)
target_compile_definitions(bigos_update PUBLIC DART_SHARED_LIB)
