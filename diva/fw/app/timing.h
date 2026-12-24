/* Time from TIMER_UPTIME, the system clock's cycle count (60 MHz; wraps every 71 s). */
#pragma once
#include <stdint.h>
#include "diva.h"

#define SYNC_HZ    60000000u
#define CYCLES_MS  (SYNC_HZ / 1000u)

static inline uint32_t deadline_ms(uint32_t ms) { return TIMER_UPTIME + ms * CYCLES_MS; }
static inline int time_after(uint32_t t) { return (int32_t)(TIMER_UPTIME - t) >= 0; }
static inline void delay_ms(uint32_t ms)
{
    uint32_t t = deadline_ms(ms);
    while (!time_after(t)) {}
}
