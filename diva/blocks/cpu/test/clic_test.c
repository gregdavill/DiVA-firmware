/* The hart's side of the CLIC, on the core itself (test_vexriscv.py): each check is a rule of the
 * `smclic` specification, v0.10. Reports the line of the first that fails, or 1 if none does. */
#include "clic.h"

#define DONE  (*(volatile uint32_t *)0xF0000000u)
#define LINES (*(volatile uint32_t *)0xF0000004u)     /* the interrupts' inputs, by number */
#define CHECK(c) do { if (!(c)) { DONE = __LINE__; for (;;) {} } } while (0)
#define CSR_MSCRATCHCSW  0x348
#define CSR_MSCRATCHCSWL 0x349
#define MIE 8u
#define MIL (csr_read(CSR_MINTSTATUS))
#define mnxti_csrrci() ({ uint32_t v_; __asm__ volatile ("csrrci %0, 0x345, 8" : "=r"(v_) :: "memory"); v_; })
#define mnxti_csrrsi() ({ uint32_t v_; __asm__ volatile ("csrrsi %0, 0x345, 8" : "=r"(v_) :: "memory"); v_; })
#define mnxti_csrrs(x) ({ uint32_t v_; __asm__ volatile ("csrrs %0, 0x345, %1" : "=r"(v_) : "r"((uint32_t)(x)) : "memory"); v_; })
#define csrrw(csr, x)  ({ uint32_t v_; __asm__ volatile ("csrrw %0, " CSR_NAME(csr) ", %1" : "=r"(v_) : "r"((uint32_t)(x)) : "memory"); v_; })

__attribute__((aligned(128))) uint32_t vectors[32];
#define ENTRY(n) ((uint32_t)&vectors[n])
#define TRAP(n)  (0x80000000u | 3u << 28 | 1u << 27 | (n))      /* mcause: from M, MIE 1, level 0 */

static volatile uint32_t traps, cause, order[8], n_order, mode;

static void pend(uint32_t mask) { csr_write(CSR_MISELECT, CLIC_IP_IE); csr_set(CSR_MIREG, mask); }

__attribute__((interrupt("machine"), aligned(64)))
void trap(void)
{
    uint32_t c = csr_read(mcause), epc = csr_read(mepc);
    traps++;
    if (!(c >> 31)) {                           /* an ecall: the level stays as it was */
        cause = c;
        CHECK(MIL == (mode == 2 ? 0xFF000000u : 0) && !(csr_read(mstatus) & MIE));
        CHECK(!csr_read(CSR_MNXTI) || (c >> 16 & 0xFF) == 0);
        csr_write(mepc, epc + 4);
        return;
    }
    cause = c;
    CHECK(MIL == 0xFF000000u && !(csr_read(mstatus) & MIE));
    switch (mode) {
    case 0: {                                   /* mnxti, all its forms */
        CHECK(csr_read(CSR_MNXTI) == ENTRY(17) && csr_read(CSR_MNXTI) == ENTRY(17));  /* no claim */
        CHECK(csr_read(mcause) == c && (clic_pending() & 1u << 17));
        CHECK(!mnxti_csrrs(0x00FF0008) && (csr_read(mstatus) & MIE));   /* saved level 255 */
        csr_write(CSR_MINTTHRESH, 255);
        CHECK(!csr_read(CSR_MNXTI) && !mnxti_csrrsi());                 /* by the threshold */
        csr_write(CSR_MINTTHRESH, 254);
        CHECK(mnxti_csrrs(c & 0x00FF0000u) == ENTRY(17));               /* mstatus not changed: */
        CHECK(clic_pending() & 1u << 17);                               /* no claim either */
        csr_write(CSR_MINTTHRESH, 0);
        CHECK(mnxti_csrrs((c & 0x00FF0000u) | MIE) == ENTRY(17));
        CHECK(!(clic_pending() & 1u << 17) && !csr_read(CSR_MNXTI));
        /* The next, with interrupts on: no preemption at one level; mcause and mepc hold. */
        pend(1u << 16);
        __asm__ volatile ("nop; nop; nop; nop; nop; nop; nop; nop");
        CHECK(traps == 1 && mnxti_csrrci() == ENTRY(16) && !(csr_read(mstatus) & MIE));
        CHECK(csr_read(mcause) == TRAP(16) && csr_read(mepc) == epc && MIL == 0xFF000000u);
        CHECK(!mnxti_csrrsi() && csr_read(mcause) == TRAP(16));
        break;
    }
    case 1:                                     /* by priority, one after the other */
        for (uint32_t e; (e = mnxti_csrrsi());)
            order[n_order++ & 7] = (e - ENTRY(0)) / 4;
        break;
    case 2: {                                   /* an exception in a handler */
        CHECK(mnxti_csrrci() == ENTRY(16));
        uint32_t saved = csr_read(mcause);
        __asm__ volatile ("ecall");
        CHECK(MIL == 0xFF000000u && cause == (3u << 28 | 255u << 16 | 11));
        CHECK((csr_read(mcause) >> 16 & 0xFF) == 0xFF);     /* mret leaves mpil */
        csr_write(mcause, saved);                           /* mpp and mpie are mstatus's */
        csr_write(mepc, epc);
        CHECK(csr_read(mcause) == saved && (csr_read(mstatus) & 0x1880u) == 0x1880u);
        /* mscratchcswl: swaps between a handler and what is not one. */
        csr_write(mscratch, 0x1234);
        CHECK(csrrw(CSR_MSCRATCHCSWL, 0x5678) == 0x1234 && csr_read(mscratch) == 0x5678);
        CHECK(csrrw(CSR_MSCRATCHCSW, 0x9ABC) == 0x9ABC && csr_read(mscratch) == 0x5678);
        break;
    }
    case 3:                                     /* a level: until its source is quiet */
        CHECK(mnxti_csrrci() == ENTRY(19) && mnxti_csrrci() == ENTRY(19));
        LINES = 0;
        (void)LINES;
        CHECK(!mnxti_csrrci());
        break;
    }
}

int main(void)
{
    /* CLIC mode only: mtvec's mode is 3 and its submode 0; mie and mip are 0. */
    CHECK(!(csr_read(mstatus) & MIE) && MIL == 0 && csr_read(CSR_MNXTI) == 0);
    csr_write(mtvec, 0xFFFFFFFC);
    CHECK(csr_read(mtvec) == 0xFFFFFFC3);
    csr_write(mtvec, (uint32_t)&trap);
    CHECK(csr_read(mtvec) == ((uint32_t)&trap | 3));
    csr_write(mie, 0xFFFFFFFF);
    csr_write(mip, 0xFFFFFFFF);
    CHECK(csr_read(mie) == 0 && csr_read(mip) == 0);
    csr_write(CSR_MTVT, 0xFFFFFFFF);
    CHECK(csr_read(CSR_MTVT) == 0xFFFFFF80);
    csr_write(CSR_MTVT, vectors);
    CHECK(csr_read(CSR_MTVT) == ENTRY(0));
    csr_write(CSR_MINTTHRESH, 0xFFFFFF5A);
    CHECK(csr_read(CSR_MINTTHRESH) == 0x5A);
    csr_write(CSR_MINTTHRESH, 0);
    csr_write(mscratch, 0xCAFE);
    CHECK(csrrw(CSR_MSCRATCHCSWL, 0x77) == 0x77 && csr_read(mscratch) == 0xCAFE);
    csr_write(mcause, 0x90AA0007);
    CHECK(csr_read(mcause) == 0xB0AA0007 && !(csr_read(mstatus) & 0x80));
    csr_write(mcause, 0x38000000);
    CHECK(csr_read(mcause) == 0x38000000 && (csr_read(mstatus) & 0x80));

    clic_setup(16, CLIC_EDGE, 1);
    clic_setup(17, CLIC_EDGE, 6);
    clic_setup(18, CLIC_EDGE, 1);
    clic_setup(19, CLIC_LEVEL, 7);
    CHECK(csr_read(CSR_MISELECT) == CLIC_IP_IE);
    csr_write(CSR_MISELECT, CLIC_CTL_ATTR + 4);
    CHECK(csr_read(CSR_MIREG) == 0xFF3FDF3Fu && csr_read(CSR_MIREG2) == 0xC0C2C2C2u);
    CHECK(csr_read(0x353) == 0 && csr_read(0x355) == 0 && csr_read(0x356) == 0 && csr_read(0x357) == 0);

    /* Pending but not enabled, or enabled with interrupts off: nothing happens. */
    pend(1u << 17);
    csr_set(mstatus, MIE);
    __asm__ volatile ("nop; nop; nop; nop; nop; nop; nop; nop");
    CHECK(!traps && !csr_read(CSR_MNXTI));
    irq_off();
    clic_enable(17, 1);
    clic_enable(16, 1);
    __asm__ volatile ("nop; nop; nop; nop; nop; nop; nop; nop");
    CHECK(!traps && csr_read(CSR_MNXTI) == ENTRY(17));
    csr_write(CSR_MINTTHRESH, 255);
    csr_set(mstatus, MIE);
    __asm__ volatile ("nop; nop; nop; nop; nop; nop; nop; nop");
    CHECK(!traps);
    csr_write(CSR_MINTTHRESH, 0);
    __asm__ volatile ("nop; nop; nop; nop; nop; nop; nop; nop");
    CHECK(traps == 1 && cause == TRAP(17) && MIL == 0 && (csr_read(mstatus) & MIE));

    /* Edges on the inputs, together: the highest priority first, then the highest number. */
    mode = 1;
    irq_off();
    clic_enable(18, 1);
    LINES = 7u << 16;
    LINES = 0;
    (void)LINES;
    CHECK(traps == 1);
    csr_set(mstatus, MIE);
    __asm__ volatile ("nop; nop; nop; nop; nop; nop; nop; nop");
    CHECK(traps == 2 && cause == TRAP(17) && n_order == 3);
    CHECK(order[0] == 17 && order[1] == 18 && order[2] == 16);

    /* Exceptions, outside a handler and in one. */
    mode = 0;
    __asm__ volatile ("ecall");
    CHECK(traps == 3 && cause == (3u << 28 | 1u << 27 | 11) && MIL == 0 && (csr_read(mstatus) & MIE));
    mode = 2;
    pend(1u << 16);
    __asm__ volatile ("nop; nop; nop; nop; nop; nop; nop; nop");
    CHECK(traps == 5 && MIL == 0 && (csr_read(mstatus) & MIE) && csr_read(mscratch) == 0x5678);

    mode = 3;
    clic_enable(19, 1);
    LINES = 1u << 19;
    (void)LINES;
    __asm__ volatile ("nop; nop; nop; nop; nop; nop; nop; nop");
    CHECK(traps == 6 && cause == TRAP(19) && MIL == 0);

    /* Interrupts at every place in a loop of loads, multiplies and branches: none is lost, and
     * what they interrupt goes on as if they had not been. */
    mode = 1;
    uint32_t sum = 0, before = traps;
    n_order = 0;
    for (uint32_t i = 0; i < 400; i++) {
        if (i % 2) {
            LINES = 1u << 16;
            for (uint32_t k = 0; k < i % 13; k++)
                __asm__ volatile ("nop");
            LINES = 0;
        }
        sum += vectors[i % 32] + i * (i ^ 5) + i / 3;
    }
    (void)LINES;
    __asm__ volatile ("nop; nop; nop; nop; nop; nop; nop; nop");
    uint32_t want = 0;
    irq_off();
    for (uint32_t i = 0; i < 400; i++)
        want += i * (i ^ 5) + i / 3;
    CHECK(sum == want && traps == before + 200 && n_order == 200);
    DONE = 1;
    for (;;) {}
}
