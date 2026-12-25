cmake_minimum_required(VERSION 3.10)
set(PROJECT_NAME "bigos_update")
project(${PROJECT_NAME} LANGUAGES CXX)
add_subdirectory("${CMAKE_CURRENT_SOURCE_DIR}/../src" "${CMAKE_CURRENT_BINARY_DIR}/shared")
set(bigos_update_bundled_libraries
  $<TARGET_FILE:bigos_update>
  PARENT_SCOPE)
