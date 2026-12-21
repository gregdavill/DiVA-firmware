/* The two buttons, sampled by the timer interrupt: a press (released after 20..600 ms) or a
 * hold (down for 600 ms, reported while still down; its release is not a press). */
#pragma once
#include <stdint.h>

#define BTN_A_PRESS 1u
#define BTN_B_PRESS 2u
#define BTN_A_HOLD  4u
#define BTN_B_HOLD  8u

void buttons_tick(void);           /* from the 100 Hz timer interrupt */
uint32_t buttons_take(void);       /* the events since the last call */
