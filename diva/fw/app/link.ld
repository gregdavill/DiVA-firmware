/* The application: run in place from the SPI flash at 0x200C_0000 (flash offset 0xC0000).
 * .fast (interrupt code and data that must not wait on the flash) is copied into the boot RAM at
 * 0x1000; .data and .bss live in the HyperRAM, which the boot program has calibrated. */
OUTPUT_ARCH(riscv)
ENTRY(_start)
MEMORY {
    flash (rx)  : ORIGIN = 0x200C0000, LENGTH = 0x00040000   /* to the end of a 1 MiB flash */
    fast  (rwx) : ORIGIN = 0x00001000, LENGTH = 0x00000800
    ram   (rw)  : ORIGIN = 0x10000000, LENGTH = 0x00100000   /* below the overlay planes */
}
ORIGIN_FLASH = ORIGIN(flash);

SECTIONS {
    .header : { KEEP(*(.header)) } > flash
    .text : { *(.text.start) *(.text .text.*) } > flash
    .rodata : { *(.rodata .rodata.* .srodata .srodata.*) . = ALIGN(4); } > flash
    .fast : { _fast_start = .; *(.fast .fast.*) . = ALIGN(4); _fast_end = .; } > fast AT > flash
    _fast_load = LOADADDR(.fast);
    .data : { _data_start = .; *(.data .data.* .sdata .sdata.*) . = ALIGN(4); _data_end = .; } > ram AT > flash
    _data_load = LOADADDR(.data);
    .bss (NOLOAD) : { _bss_start = .; *(.bss .bss.* .sbss .sbss.* COMMON) . = ALIGN(4); _bss_end = .; } > ram
    _app_end = LOADADDR(.data) + SIZEOF(.data);
    _stack_top = 0x1F00;
    .logstr 0 (INFO) : { KEEP(*(.logstr)) }   /* in the ELF only: see console.h */
    /DISCARD/ : { *(.comment) *(.riscv.attributes) }
}
