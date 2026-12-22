/* The settings, kept in the I2C EEPROM (0x50) from EEPROM_OFFSET: a magic number, a version, the
 * settings and a CRC-16. (The LiteX firmware kept its own at offset 0; these leave it be.) */
#pragma once
#include "model.h"

int settings_load(struct settings *s);        /* 0: loaded (those an older save lacks
                                                 * untouched); else *s untouched */
int settings_save(const struct settings *s);  /* 0: written and read back */
