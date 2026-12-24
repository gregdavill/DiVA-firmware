#include "buttons.h"
#include "diva.h"

#define PRESS_TICKS 2u      /* 20 ms */
#define HOLD_TICKS  60u     /* 600 ms */

static uint16_t down[2];
static volatile uint32_t events;

void buttons_tick(void)
{
    uint32_t b = SYS_BUTTONS;
    for (int i = 0; i < 2; i++) {
        if ((b >> i) & 1u) {
            if (down[i] < 0xFFFFu)
                down[i]++;
            if (down[i] == HOLD_TICKS)
                events |= BTN_A_HOLD << i;
        } else {
            if (down[i] >= PRESS_TICKS && down[i] < HOLD_TICKS)
                events |= BTN_A_PRESS << i;
            down[i] = 0;
        }
    }
}

uint32_t buttons_take(void)
{
    uint32_t mstatus;
    __asm__ volatile ("csrrci %0, mstatus, 8" : "=r"(mstatus));
    uint32_t e = events;
    events = 0;
    __asm__ volatile ("csrs mstatus, %0" :: "r"(mstatus & 8u));
    return e;
}
