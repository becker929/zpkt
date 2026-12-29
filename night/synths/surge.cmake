# Adds our bench to Surge XT's own build, without a change to Surge: -DCMAKE_PROJECT_INCLUDE=this file
if(NOT ZB_DONE)
  set(ZB_DONE TRUE CACHE INTERNAL "")
  set(ZB_HERE "${CMAKE_CURRENT_LIST_DIR}" CACHE INTERNAL "")
  cmake_language(DEFER DIRECTORY "${CMAKE_SOURCE_DIR}" CALL include "${ZB_HERE}/surge_bench.cmake")
endif()
