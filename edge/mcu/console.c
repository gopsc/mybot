/* Binary transport for the two QEMU system targets. No host paths are opened.
 * Link with --wrap so Zephyr's text console never inserts CRs in binary frames. */
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <sys/reent.h>
#include <sys/types.h>

enum { SYS_OPEN = 1, SYS_WRITE = 5, SYS_READ = 6, SYS_EXIT_EXTENDED = 0x20 };

static int semihost(int op, const uintptr_t args[]) {
    register int r0 __asm__("r0") = op;
    register const uintptr_t *r1 __asm__("r1") = args;
    __asm__ volatile("bkpt 0xab" : "+r"(r0) : "r"(r1) : "memory", "cc");
    return r0;
}

static int handles[3];

static _ssize_t transfer(int op, int fd, const void *p, size_t size) {
    if (fd < 0 || fd > 2)
        return -1;
    uintptr_t args[] = {handles[fd], (uintptr_t)p, size};
    int remaining = semihost(op, args);
    if (remaining < 0 || (size_t)remaining > size)
        return -1;
    return size - remaining;
}

_ssize_t __wrap__read_r(struct _reent *r, int fd, void *p, size_t n) {
    (void)r;
    return transfer(SYS_READ, fd, p, n);
}

_ssize_t __wrap__write_r(struct _reent *r, int fd, const void *p, size_t n) {
    (void)r;
    return transfer(SYS_WRITE, fd, p, n);
}

/* newlib's arena is owned by the one MT invocation. Never grow into the stack. */
static unsigned char arena[MT_HEAP_BYTES] __attribute__((aligned(8)));
static ptrdiff_t used;

void *__wrap__sbrk_r(struct _reent *r, ptrdiff_t increment) {
    if (increment < -used || increment > MT_HEAP_BYTES - used) {
        r->_errno = ENOMEM;
        return (void *)-1;
    }
    void *previous = arena + used;
    used += increment;
    return previous;
}

_Noreturn void mt_exit(int code) {
    uintptr_t args[] = {0x20026, code};
    semihost(SYS_EXIT_EXTENDED, args);
    for (;;)
        __asm__ volatile("wfi");
}

extern int mt_host_main(void);

_Noreturn void mt_console(void) {
    for (int fd = 0; fd < 3; ++fd) {
        uintptr_t args[] = {(uintptr_t)":tt", 1 + 4 * fd, 3};
        handles[fd] = semihost(SYS_OPEN, args);
        if (handles[fd] < 0)
            mt_exit(4);
    }
    int result = mt_host_main();
    if (fflush(NULL) != 0)
        result = 4;
    mt_exit(result);
}
