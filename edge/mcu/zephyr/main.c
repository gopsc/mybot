#include <zephyr/kernel.h>

extern _Noreturn void mt_console(void);

static void mt_task(void *a, void *b, void *c) {
    ARG_UNUSED(a);
    ARG_UNUSED(b);
    ARG_UNUSED(c);
    mt_console();
}

K_THREAD_DEFINE(mt_control, 524288, mt_task, NULL, NULL, NULL, 5, 0, 0);

int main(void) {
    return 0;
}
