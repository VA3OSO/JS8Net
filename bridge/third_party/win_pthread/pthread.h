/*
 * Minimal pthread.h for building against the Windows Hamlib release with
 * Visual Studio. Hamlib's rig.h includes <pthread.h> only to declare a few
 * struct members. The Hamlib Windows DLL is built with MinGW (winpthreads),
 * so these types match winpthreads' sizes. Nothing here creates threads.
 */
#pragma once
#include <stdint.h>
#include <time.h>

typedef uintptr_t pthread_t;
typedef void* pthread_mutex_t;
typedef void* pthread_cond_t;
typedef unsigned pthread_mutexattr_t;
typedef int pthread_attr_t;
