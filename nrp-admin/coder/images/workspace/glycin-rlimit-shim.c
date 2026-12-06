/*
 * Preloaded shim (via /etc/ld.so.preload) that ignores absurdly small RLIMIT_AS caps.
 *
 * Why: on Ubuntu 26.04, GTK/gdk-pixbuf load every image (icons, SVGs) through glycin, which runs
 * each loader in a child process capped at ~80% of /proc/meminfo's MemAvailable (+ SwapFree).
 * Some NRP nodes report "MemAvailable: 0 kB" inside pods, so the cap is 0, the loader can't even
 * exec ("Argument list too long"), and GTK aborts. In the VNC desktop this crash-looped the Xfce panel we used before
 * and the screen stays black. Caps of at least MIN_AS pass through unchanged.
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <sys/resource.h>

#define MIN_AS (512UL << 20) /* 512 MiB */

typedef int (*setrlimit_fn)(__rlimit_resource_t, const struct rlimit *);
static setrlimit_fn real_setrlimit;

/* Resolve at load time: glycin calls setrlimit after fork(), where dlsym isn't safe. */
__attribute__((constructor)) static void init(void) {
    real_setrlimit = (setrlimit_fn)dlsym(RTLD_NEXT, "setrlimit");
}

int setrlimit(__rlimit_resource_t resource, const struct rlimit *rlim) {
    if (resource == RLIMIT_AS && rlim->rlim_cur < MIN_AS)
        return 0;
    return real_setrlimit(resource, rlim);
}

/* Same layout as struct rlimit on 64-bit glibc; cover callers that link the 64 name. */
int setrlimit64(__rlimit_resource_t resource, const struct rlimit64 *rlim) {
    return setrlimit(resource, (const struct rlimit *)rlim);
}
