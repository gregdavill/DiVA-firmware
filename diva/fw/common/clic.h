/* The CPU's interrupts: a RISC-V CLIC (`smclic`, specification v0.10; diva/blocks/cpu/clic.py has
 * its parameters). One level: a handler is not interrupted by another interrupt. Each interrupt
 * has a priority, for which of those waiting is handled first. Their numbers are regs.h's
 * CLIC_<NAME>. */
#pragma once
#include <stdint.h>
#include "regs.h"

#define CSR_MTVT       0x307        /* the table of the handlers, aligned on its size */
#define CSR_MNXTI      0x345        /* the next to handle: its entry in the table, or 0 */
#define CSR_MINTTHRESH 0x347
#define CSR_MISELECT   0x350
#define CSR_MIREG      0x351
#define CSR_MIREG2     0x352
#define CSR_MINTSTATUS 0xFB1

#define CSR_NAME_(n)      #n
#define CSR_NAME(n)       CSR_NAME_(n)
#define csr_read(csr)     ({ uint32_t v_; \
    __asm__ volatile ("csrr %0, " CSR_NAME(csr) : "=r"(v_) :: "memory"); v_; })
#define csr_write(csr, v) __asm__ volatile ("csrw " CSR_NAME(csr) ", %0" :: "r"((uint32_t)(v)) : "memory")
#define csr_set(csr, v)   __asm__ volatile ("csrs " CSR_NAME(csr) ", %0" :: "r"((uint32_t)(v)) : "memory")
#define csr_clear(csr, v) __asm__ volatile ("csrc " CSR_NAME(csr) ", %0" :: "r"((uint32_t)(v)) : "memory")

/* What `miselect` selects: `mireg` clicintctl (of 4), `mireg2` clicintattr; `mireg` clicintip
 * (of 32), `mireg2` clicintie. */
#define CLIC_CTL_ATTR 0x1000u
#define CLIC_IP_IE    0x1400u
/* clicintattr: machine mode, and the trigger. */
#define CLIC_LEVEL    0xC0u
#define CLIC_EDGE     0xC2u
/* clicintctl: a priority from 0 to 7, the highest first. */
#define CLIC_PRIORITY(p) ((uint32_t)(p) << 5 | 0x1Fu)

/* Interrupts off, and as they were. */
__attribute__((always_inline)) static inline uint32_t irq_off(void)
{
    uint32_t mstatus;
    __asm__ volatile ("csrrci %0, mstatus, 8" : "=r"(mstatus) :: "memory");
    return mstatus;
}

__attribute__((always_inline)) static inline void irq_restore(uint32_t mstatus)
{
    __asm__ volatile ("csrs mstatus, %0" :: "r"(mstatus & 8u) : "memory");
}

/* (interrupts off: a handler may use `miselect` too) */
__attribute__((always_inline)) static inline void clic_enable(uint32_t irq, int on)
{
    uint32_t s = irq_off();
    csr_write(CSR_MISELECT, CLIC_IP_IE + irq / 32);
    if (on)
        csr_set(CSR_MIREG2, 1u << irq % 32);
    else
        csr_clear(CSR_MIREG2, 1u << irq % 32);
    irq_restore(s);
}

/* An interrupt's trigger (CLIC_LEVEL, CLIC_EDGE) and priority; off, and not pending if by an
 * edge. */
static inline void clic_setup(uint32_t irq, uint32_t trigger, uint32_t priority)
{
    uint32_t shift = irq % 4 * 8;
    uint32_t s = irq_off();
    clic_enable(irq, 0);
    csr_write(CSR_MISELECT, CLIC_CTL_ATTR + irq / 4);
    csr_write(CSR_MIREG, (csr_read(CSR_MIREG) & ~(0xFFu << shift)) | CLIC_PRIORITY(priority) << shift);
    csr_write(CSR_MIREG2, (csr_read(CSR_MIREG2) & ~(0xFFu << shift)) | trigger << shift);
    csr_write(CSR_MISELECT, CLIC_IP_IE + irq / 32);
    csr_clear(CSR_MIREG, 1u << irq % 32);
    irq_restore(s);
}

/* Those pending, and those enabled (of the first 32), to report. */
static inline uint32_t clic_pending(void)
{
    uint32_t s = irq_off();
    csr_write(CSR_MISELECT, CLIC_IP_IE);
    uint32_t v = csr_read(CSR_MIREG);
    irq_restore(s);
    return v;
}

static inline uint32_t clic_enabled(void)
{
    uint32_t s = irq_off();
    csr_write(CSR_MISELECT, CLIC_IP_IE);
    uint32_t v = csr_read(CSR_MIREG2);
    irq_restore(s);
    return v;
}
