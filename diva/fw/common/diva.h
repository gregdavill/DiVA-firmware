#pragma once
#include <stdint.h>
#include "regs.h"

/* SysLeds: [2:0] R, G, B; [3] manual (else the status blink). */
#define LED_R      1u
#define LED_G      2u
#define LED_B      4u
#define LED_MANUAL 8u

/* The application in flash: flash offset 0xC0000, 512 KiB after the gateware (from 0x40000). */
#define APP_BASE   (FLASH_BASE + 0xC0000u)
#define APP_MAGIC  0x41564944u     /* "DIVA" */

struct app_header {
    uint32_t magic;
    void (*entry)(void);
    uint32_t size;                 /* bytes, header included */
    uint32_t reserved;
};
