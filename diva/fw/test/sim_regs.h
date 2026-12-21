/* For host tests: register accesses go to sim_reg(), which returns the register's slot (a
 * write is taken at the next access, a read's value is put there first). */
#pragma once
#include <stdint.h>
volatile uint32_t *sim_reg(uint32_t addr);
#define REG32(addr) (*sim_reg(addr))
