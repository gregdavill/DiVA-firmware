/* The application: a timer interrupt served from the boot RAM, the rest run from flash. */
#include "console.h"
#include "diva.h"

#define SYNC_HZ 60000000u
#define TICK    (SYNC_HZ / 100)          /* 100 Hz */

volatile uint32_t ticks;                 /* .bss, in the HyperRAM */
static uint32_t greeting_count = 3;      /* .data, copied from flash */

__attribute__((interrupt("machine"), section(".fast")))
void trap(void)
{
    uint32_t cause;
    __asm__ volatile ("csrr %0, mcause" : "=r"(cause));
    if (cause == 0x80000007u) {          /* machine timer */
        TIMER_CMP = TIMER_CMP + TICK;
        uint32_t t = ++ticks;
        LEDS = LED_MANUAL | ((t / 50) & 1 ? LED_G : 0);
    }
}

int main(void)
{
    puts_("app: hello from flash, ");
    putdec(greeting_count);
    puts_(" greetings\n");

    __asm__ volatile ("csrw mtvec, %0" :: "r"(&trap));
    TIMER_CMP = UPTIME + TICK;
    TIMER_CTRL = 1;
    __asm__ volatile ("csrs mie, %0" :: "r"(1u << 7));     /* MTIE */
    __asm__ volatile ("csrs mstatus, %0" :: "r"(1u << 3)); /* MIE */

    uint32_t last = 0;
    for (;;) {
        uint32_t t = ticks;
        if (t / 100 != last / 100) {
            puts_("app: ");
            putdec(t / 100);
            puts_(" s\n");
        }
        last = t;
    }
}
