add_executable(surge-bench "${ZB_HERE}/surge_bench.cpp")
target_link_libraries(surge-bench PRIVATE surge::surge-common)
