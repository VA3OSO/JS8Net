cmake_minimum_required(VERSION 3.22)
project(js8net_android LANGUAGES C CXX)

# One library, libjs8net.so: JS8Core + Chris's bridge (bridge/src, unchanged) +
# Hamlib for Android (from Easy JS8, patched so it can reach USB and Bluetooth
# serial ports through Android) + the JNI glue for Kotlin.

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)

get_filename_component(REPO "${CMAKE_CURRENT_SOURCE_DIR}/../../../../.." ABSOLUTE)
get_filename_component(ANDROID_DIR "${CMAKE_CURRENT_SOURCE_DIR}/../../../.." ABSOLUTE)

# Eigen (header only) for JS8Core, fetched once at build time.
include(FetchContent)
FetchContent_Declare(eigen
  URL https://gitlab.com/libeigen/eigen/-/archive/3.4.0/eigen-3.4.0.tar.gz
  URL_HASH SHA256=8586084f71f9bde545ee7fa6d00288b264a2b7ac3607b974e54d13e7162c1c72)
FetchContent_GetProperties(eigen)
if(NOT eigen_POPULATED)
  FetchContent_Populate(eigen)
endif()
set(EIGEN3_INCLUDE_DIR "${eigen_SOURCE_DIR}" CACHE PATH "" FORCE)

set(BUILD_TESTING OFF CACHE BOOL "" FORCE)
add_subdirectory("${REPO}/JS8Core" "${CMAKE_BINARY_DIR}/js8core")

set(HAMLIB_ROOT "${ANDROID_DIR}/libs/hamlib/${ANDROID_ABI}")
if(NOT EXISTS "${HAMLIB_ROOT}/lib/libhamlib.a")
  message(FATAL_ERROR "Hamlib for ${ANDROID_ABI} not found at ${HAMLIB_ROOT}")
endif()

add_library(js8net SHARED
  "${REPO}/bridge/src/js8bridge.cpp"
  "${REPO}/bridge/src/miniaudio_backend.cpp"
  "${REPO}/bridge/src/hamlib_backend.cpp"
  js8net_jni.cpp
  usb_serial_bridge_jni.cpp
  bluetooth_serial_bridge_jni.cpp
)

target_include_directories(js8net PRIVATE
  "${REPO}/bridge/include"
  "${REPO}/bridge/src"
  "${REPO}/bridge/third_party"
  "${HAMLIB_ROOT}/include"
  "${CMAKE_CURRENT_SOURCE_DIR}"
)

# Hamlib's backends are reached through tables, so keep every object in it.
target_link_libraries(js8net PRIVATE
  js8core::js8core
  -Wl,--whole-archive "${HAMLIB_ROOT}/lib/libhamlib.a" -Wl,--no-whole-archive
  log android dl m
)
