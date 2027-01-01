ENTRY(Reset_Handler)
MEMORY {
    ROM (rx)  : ORIGIN = 0, LENGTH = 4M
    RAM (rwx) : ORIGIN = 0x20000000, LENGTH = 4M
}
_stack_top = ORIGIN(RAM) + LENGTH(RAM);
SECTIONS {
    .vectors : { KEEP(*(.vectors)) } > ROM
    .text : { *(.text*) *(.rodata*) } > ROM
    .ARM.exidx : { __exidx_start = .; *(.ARM.exidx*) __exidx_end = .; } > ROM
    .data : {
        . = ALIGN(8);
        _data_start = .;
        *(.data*) *(.sdata*)
        . = ALIGN(8);
        _data_end = .;
    } > RAM AT> ROM
    _data_load = LOADADDR(.data);
    .bss (NOLOAD) : {
        _bss_start = .;
        *(.bss*) *(.sbss*) *(COMMON)
        . = ALIGN(8);
        _bss_end = .;
        end = .;
    } > RAM
    ASSERT(_stack_top - _bss_end >= MT_STACK_BYTES, "insufficient MT stack")
}
