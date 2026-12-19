cmake_minimum_required(VERSION 3.22)
project(LumaCapture LANGUAGES CXX)

add_library(luma_capture SHARED screen_capture.cpp recycle.cpp)
target_compile_features(luma_capture PRIVATE cxx_std_20)
target_link_libraries(luma_capture PRIVATE windowsapp d3d11 dwmapi ole32 shell32 advapi32)
