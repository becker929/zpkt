# Adds our bench to Surge XT's own build, without a change to Surge: -DCMAKE_PROJECT_INCLUDE=this file
get_property(ZB_IN GLOBAL PROPERTY ZB_IN)
if(NOT ZB_IN)
  set_property(GLOBAL PROPERTY ZB_IN TRUE)
  set(ZB_HERE "${CMAKE_CURRENT_LIST_DIR}" CACHE INTERNAL "")
  cmake_language(DEFER DIRECTORY "${CMAKE_SOURCE_DIR}" CALL include "${ZB_HERE}/surge_bench.cmake")
endif()
