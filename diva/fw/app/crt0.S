    .section .header, "a"
    .word   0x41564944              /* "DIVA" */
    .word   _start
    .word   _app_end - ORIGIN_FLASH
    .word   0

    .section .text.start
    .global _start
_start:
    la      sp, _stack_top
    /* .fast and .data from flash; .bss cleared. */
    la      a0, _fast_start
    la      a1, _fast_end
    la      a2, _fast_load
    call    copy
    la      a0, _data_start
    la      a1, _data_end
    la      a2, _data_load
    call    copy
    la      a0, _bss_start
    la      a1, _bss_end
1:  bgeu    a0, a1, 2f
    sw      zero, 0(a0)
    addi    a0, a0, 4
    j       1b
2:  fence.i                         /* .fast is new code: drop stale instruction cache lines */
    call    main
3:  j       3b

copy:
    bgeu    a0, a1, 1f
    lw      t0, 0(a2)
    sw      t0, 0(a0)
    addi    a0, a0, 4
    addi    a2, a2, 4
    j       copy
1:  ret
