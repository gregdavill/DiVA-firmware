/* The boot program: the first 4 KiB of the boot RAM (preloaded with the bitstream). The rest:
 * 0x1000-0x17FF the application's .fast (interrupt code), 0x1800-0x1EFF the stack,
 * 0x1F00-0x1FFF the console. */
OUTPUT_ARCH(riscv)
ENTRY(_start)
MEMORY { boot (rwx) : ORIGIN = 0x00000000, LENGTH = 0x1000 }
SECTIONS {
    .text : { KEEP(*(.text.start)) *(.text .text.*) } > boot
    .rodata : { *(.rodata .rodata.* .srodata .srodata.*) } > boot
    .data : { *(.data .data.* .sdata .sdata.*) } > boot
    .bss (NOLOAD) : { _bss_start = .; *(.bss .bss.* .sbss .sbss.* COMMON) . = ALIGN(4); _bss_end = .; } > boot
    _stack_top = 0x1F00;
    .logstr 0 (INFO) : { KEEP(*(.logstr)) }      /* in the ELF only: see console.h */
    /DISCARD/ : { *(.comment) *(.riscv.attributes) }
}
