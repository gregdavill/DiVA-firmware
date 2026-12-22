/* Which board this is: the UUID in the configuration flash's security register 1, as the
 * bootloader keeps it (a JSON record with a "uuid" string: tinybx-bootloader's
 * tools/program_security_page.py, or `python -m diva.sw.board --program`). */
#pragma once
#include <stdint.h>

#define BOARD_ID_MAX 36
/* The UUID; without one, "flash-" and the start of security register 0, which the flash's maker
 * has filled in differently on each (undocumented on the AT25SF081); or "unknown". */
extern char board_id[BOARD_ID_MAX + 1];
extern int board_has_uuid;
void board_read(void);
const char *board_short(void);          /* its last 12 characters */

/* The value of "uuid" in the record `b`; 0, or -1 if there is none. */
int board_uuid(const uint8_t *b, uint32_t n, char *out);
