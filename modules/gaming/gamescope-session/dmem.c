// Gamescope 3.17.4 uses one fprintf per GPU. The kernel accepts one region
// per write, so never let stdio combine those lines into a single syscall.
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdio.h>
#include <string.h>

FILE *fopen64(const char *path, const char *mode)
{
    FILE *(*open_stream)(const char *, const char *) = dlsym(RTLD_NEXT, "fopen64");
    FILE *stream = open_stream(path, mode);
    const char *name = strrchr(path, '/');
    if (stream && mode[0] == 'w' && name && !strcmp(name, "/dmem.low")
        && !strncmp(path, "/sys/fs/cgroup/", sizeof("/sys/fs/cgroup/") - 1))
        setvbuf(stream, NULL, _IONBF, 0);
    return stream;
}
