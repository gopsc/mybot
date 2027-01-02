/* MPS2 AN386, Cortex-M4. A single foreground task owns this reset cycle. */
#include <stdint.h>

extern uint32_t _stack_top, _data_load, _data_start, _data_end, _bss_start, _bss_end;
extern _Noreturn void mt_console(void);
extern _Noreturn void mt_exit(int);

void Reset_Handler(void) {
    uint32_t *source = &_data_load;
    for (uint32_t *p = &_data_start; p < &_data_end;)
        *p++ = *source++;
    for (uint32_t *p = &_bss_start; p < &_bss_end;)
        *p++ = 0;
    mt_console();
}

static void fault(void) {
    mt_exit(4);
}

__attribute__((used, section(".vectors")))
const uintptr_t vectors[16] = {
    (uintptr_t)&_stack_top, (uintptr_t)Reset_Handler, [2 ... 15] = (uintptr_t)fault,
};
