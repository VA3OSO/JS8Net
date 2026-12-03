cmake_minimum_required(VERSION 3.20)
project(JS8Net VERSION 0.1.0 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)

set(BUILD_TESTING OFF CACHE BOOL "" FORCE)
if(MSVC)
  # JS8Core's jsc_map.cpp has more sections than a normal Visual Studio object file allows
  add_compile_options(/bigobj)
endif()
add_subdirectory(JS8Core)

if(WIN32)
  # Windows: no pkg-config. Point HAMLIB_ROOT at an unpacked Hamlib Windows
  # release (the folder holding bin\, include\ and lib\libhamlib-4.lib).
  set(HAMLIB_ROOT "" CACHE PATH "Hamlib Windows release folder")
  find_path(HAMLIB_INCLUDE_DIR hamlib/rig.h PATHS "${HAMLIB_ROOT}/include" REQUIRED)
  add_library(hamlib_win INTERFACE)
  target_include_directories(hamlib_win INTERFACE "${HAMLIB_INCLUDE_DIR}")
  if(MSVC)
    # Hamlib's rig.h includes <pthread.h>, which Visual Studio lacks.
    target_include_directories(hamlib_win INTERFACE
      "${CMAKE_CURRENT_SOURCE_DIR}/bridge/third_party/win_pthread")
    # The libhamlib-4.lib in Hamlib's Windows release is made by MinGW, and
    # Visual Studio reads its DLL name as "(null)", so the built DLL can't
    # load. Make a fresh import library from libhamlib-4.dll's export list.
    set(HAMLIB_DLL "${HAMLIB_ROOT}/bin/libhamlib-4.dll")
    get_filename_component(MSVC_BIN_DIR "${CMAKE_LINKER}" DIRECTORY)
    find_program(MSVC_DUMPBIN dumpbin HINTS "${MSVC_BIN_DIR}" REQUIRED)
    find_program(MSVC_LIB lib HINTS "${MSVC_BIN_DIR}" REQUIRED)
    execute_process(COMMAND "${MSVC_DUMPBIN}" /nologo /exports "${HAMLIB_DLL}"
      OUTPUT_VARIABLE hamlib_exports RESULT_VARIABLE rc)
    if(NOT rc EQUAL 0)
      message(FATAL_ERROR "dumpbin could not read ${HAMLIB_DLL}")
    endif()
    string(REGEX MATCHALL "\n +[0-9]+ +[0-9A-F]+ +[0-9A-F]+ +[A-Za-z_][A-Za-z0-9_@]*"
      hamlib_rows "${hamlib_exports}")
    set(hamlib_def "LIBRARY libhamlib-4.dll\nEXPORTS\n")
    foreach(row IN LISTS hamlib_rows)
      string(REGEX REPLACE ".* ([A-Za-z_][A-Za-z0-9_@]*)$" "\\1" name "${row}")
      string(APPEND hamlib_def "  ${name}\n")
    endforeach()
    set(HAMLIB_GEN_DIR "${CMAKE_CURRENT_BINARY_DIR}/hamlib-msvc")
    file(WRITE "${HAMLIB_GEN_DIR}/libhamlib-4.def" "${hamlib_def}")
    execute_process(COMMAND "${MSVC_LIB}" /nologo /machine:x64
      "/def:${HAMLIB_GEN_DIR}/libhamlib-4.def" "/out:${HAMLIB_GEN_DIR}/libhamlib-4.lib"
      RESULT_VARIABLE rc)
    if(NOT rc EQUAL 0)
      message(FATAL_ERROR "lib.exe could not make the Hamlib import library")
    endif()
    set(HAMLIB_IMPORT_LIB "${HAMLIB_GEN_DIR}/libhamlib-4.lib")
  else()
    find_library(HAMLIB_IMPORT_LIB NAMES libhamlib-4 hamlib PATHS "${HAMLIB_ROOT}/lib" REQUIRED)
  endif()
  target_link_libraries(hamlib_win INTERFACE "${HAMLIB_IMPORT_LIB}")
  add_library(PkgConfig::HAMLIB ALIAS hamlib_win)
else()
  find_package(PkgConfig REQUIRED)
  pkg_check_modules(HAMLIB REQUIRED IMPORTED_TARGET hamlib)
endif()

add_library(js8bridge SHARED
  bridge/src/js8bridge.cpp
  bridge/src/miniaudio_backend.cpp
  bridge/src/hamlib_backend.cpp
)

target_include_directories(js8bridge
  PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/bridge/include
  PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/bridge/src ${CMAKE_CURRENT_SOURCE_DIR}/bridge/third_party
)

target_link_libraries(js8bridge PRIVATE js8core::js8core PkgConfig::HAMLIB)

if(APPLE)
  target_link_libraries(js8bridge PRIVATE
    "-framework CoreFoundation" "-framework CoreAudio" "-framework AudioToolbox")
elseif(UNIX)
  target_link_libraries(js8bridge PRIVATE dl m pthread)
elseif(WIN32)
  # Copy the Hamlib DLLs (and the MinGW runtime DLLs they need) beside
  # js8bridge.dll so Python can load it from the build folder.
  file(GLOB HAMLIB_RUNTIME_DLLS "${HAMLIB_ROOT}/bin/*.dll")
  add_custom_command(TARGET js8bridge POST_BUILD
    COMMAND ${CMAKE_COMMAND} -E copy_if_different ${HAMLIB_RUNTIME_DLLS} $<TARGET_FILE_DIR:js8bridge>)
endif()

set_target_properties(js8bridge PROPERTIES
  OUTPUT_NAME "js8bridge"
  CXX_VISIBILITY_PRESET hidden
  VISIBILITY_INLINES_HIDDEN ON
)
