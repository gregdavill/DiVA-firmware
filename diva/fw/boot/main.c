/* The boot program: calibrate the HyperRAM, then run the application from flash.
 *
 * For each CK setting (DELAYF taps and the hr/hr_90 divider slips) step CK's PLL phase
 * through 64 steps, testing a word at each, and stop at the first run of at least 5
 * passing steps, backing up to its middle. Each step is tested with the hardware
 * memory test over 32 words, rather than one word from the CPU. */
#include "console.h"
#include "diva.h"
#include "spi.h"

/* HrPhy bits (rdl/blocks/hyperram.rdl). */
enum {
    IO_LOADN = 1u << 0, IO_MOVE = 1u << 1, IO_DIR = 1u << 2,
    CLK_LOADN = 1u << 3, CLK_MOVE = 1u << 4, CLK_DIR = 1u << 5,
    SLIP_HR = 1u << 6, SLIP_HR90 = 1u << 7,
    PHASE_DIR = 1u << 10, PHASE_STEP = 1u << 11,
};

static uint32_t phy = IO_LOADN | CLK_LOADN;

static void phy_set(uint32_t bits, int on)
{
    phy = on ? (phy | bits) : (phy & ~bits);
    HR_PHY = phy;
}

static void set_delay(uint32_t loadn, uint32_t move, uint32_t dir, int taps)
{
    phy_set(loadn, 0);
    phy_set(loadn, 1);
    phy_set(dir, 0);
    for (int i = 0; i < taps; i++) {
        phy_set(move, 1);
        phy_set(move, 0);
    }
}

static int phase;     /* CK's phase: PLL steps (1/8 VCO period, 1/40 of CK) taken, net */

static void phase_step(int dir)
{
    phase += dir ? -1 : 1;
    phy_set(PHASE_DIR, dir);
    phy_set(PHASE_STEP, 0);
    phy_set(PHASE_STEP, 1);
}

/* The memory test engine beside the HyperRAM controller: an xorshift32 sequence over `words`
 * words from word `base`, written and read back. Returns the words that read back wrong. */
static uint32_t hw_memtest(uint32_t base, uint32_t words, uint32_t seed)
{
    HR_TEST_BASE = base;
    HR_TEST_LENGTH = words;
    HR_TEST_SEED = seed;
    HR_TEST_CTRL = 1u | 1u << 1 | 1u << 2;   /* start, write, read */
    while (HR_TEST_STATUS & 1) {}
    return HR_TEST_ERRORS;
}

#define MARGIN 4

/* The divider slips between search settings `next - 1` and `next`. */
static void slip(int next)
{
    phy_set(SLIP_HR90, next & 1);
    phy_set(SLIP_HR, next & 2);
    phy_set(SLIP_HR90 | SLIP_HR, 0);
}

static int phase_ok(void)
{
    return hw_memtest(0, 32, 0x9E3779B9u + (uint32_t)phase) == 0;
}

/* The preset, checked at the centre and MARGIN steps either side; left at the centre. */
static int hyperram_preset(void)
{
    HR_PHY = phy;
    for (int next = 1; next <= HR_CAL_SETTING; next++)   /* the search's slips, to this one */
        slip(next);
    set_delay(CLK_LOADN, CLK_MOVE, CLK_DIR, HR_CAL_SETTING >> 2);
    set_delay(IO_LOADN, IO_MOVE, IO_DIR, 0);
    while (phase < HR_CAL_PHASE)
        phase_step(0);
    int ok = phase_ok();
    for (int i = 0; i < MARGIN; i++)
        phase_step(1);
    ok &= phase_ok();
    for (int i = 0; i < 2 * MARGIN; i++)
        phase_step(0);
    ok &= phase_ok();
    for (int i = 0; i < MARGIN; i++)
        phase_step(1);
    return ok;
}

/* A heavier check than `phase_ok`: 4096 words near the top, so the command's high address bits
 * are set (the 32 words at 0 leave them all clear). */
static int phase_ok_wide(void)
{
    return hw_memtest(0x1C0000, 4096, 0x7F4A7C15u + (uint32_t)phase) == 0;
}

/* From a working phase, find the passing window's edges with `phase_ok_wide` and settle in
 * its middle. The search and the preset, tested over 32 words, find it only roughly. */
static void hyperram_centre(void)
{
    int start = phase, hi = 0, lo = 0;
    while (hi < 40) { phase_step(0); if (!phase_ok_wide()) break; hi++; }
    while (phase > start) phase_step(1);
    while (lo < 40) { phase_step(1); if (!phase_ok_wide()) break; lo++; }
    while (phase < start) phase_step(0);
    int target = start + (hi - lo) / 2;
    while (phase < target) phase_step(0);
    while (phase > target) phase_step(1);
    LOG("hyperram: window %d..%d around %d, centred at %d\n", start - lo, start + hi, start, phase);
}

static int hyperram_search(void)
{
    int window = 0;
    phy = IO_LOADN | CLK_LOADN;
    HR_PHY = phy;
    for (int clk_del = 0; clk_del < 128; clk_del++) {
        set_delay(CLK_LOADN, CLK_MOVE, CLK_DIR, clk_del >> 2);
        set_delay(IO_LOADN, IO_MOVE, IO_DIR, 0);
        for (int i = 0; i < 64; i++) {
            int pass = hw_memtest(0, 32, (uint32_t)(clk_del * 64 + i + 1)) == 0;
            phase_step(0);
            if (pass) {
                window++;
            } else if (window >= 6) {
                break;
            } else {
                window = 0;
            }
        }
        if (window >= 5) {
            for (int i = 0; i < window / 2; i++)
                phase_step(1);
            LOG("hyperram: searched: setting %u (clk %u slip %u) phase %d window %u\n",
                clk_del, clk_del >> 2, clk_del & 3, phase, window);
            return 1;
        }
        window = 0;
        slip(clk_del + 1);
    }
    return 0;
}

#define READ_STATUS2 0x35u
#define STATUS2_QE   (1u << 1)

/* Read the flash on four lines, if its Quad Enable bit says that it will. */
static void flash_quad(void)
{
    SPI_OUT = SPI_OUT_ENABLE(1);
    SPI_OUT = SPI_OUT_ENABLE(1) | SPI_OUT_CS(1);
    spi(READ_STATUS2);
    uint32_t status = spi(0);
    SPI_OUT = SPI_OUT_ENABLE(1);
    SPI_OUT = 0;
    int quad = (status & STATUS2_QE) != 0;
    SPI_CTRL = SPI_CTRL_QUAD(quad);
    LOG("flash: status 2 %x, quad %u\n", status, quad);
}

int main(void)
{
    console_init();
    SYS_LEDS = LED_MANUAL | LED_B;
    LOG("boot: DiVA %08x\n", SYS_GIT_REV);

    int ok = HR_STATUS & 1;
    if (ok && HR_CAL_SETTING >= 0 && hyperram_preset()) {
        LOG("hyperram: preset setting %u phase %d, margin +-%u ok\n", HR_CAL_SETTING,
            HR_CAL_PHASE, MARGIN);
    } else if (ok) {
        LOG("hyperram: preset failed, searching\n");
        ok = hyperram_search();
    }
    if (ok)
        hyperram_centre();
    if (!ok) {
        LOG("hyperram: calibration failed\n");
        SYS_LEDS = LED_MANUAL | LED_R;
        for (;;) {}
    }
    /* All of the memory (nothing is in it yet), twice, with different data. The registers
     * keep the last test's result, for
     * the application's boot screen: stop at one that fails. */
    static const uint32_t SEEDS[] = { 0x2545F491u, 0x9E3779B9u };
    uint32_t t = TIMER_UPTIME, errors = 0;
    for (int i = 0; i < 2 && !errors; i++)
        errors = hw_memtest(0, HYPERRAM_SIZE / 4, SEEDS[i]);
    LOG("hyperram: %u MiB tested in %u ms, %u errors, the first at %x\n", HYPERRAM_SIZE >> 20,
        (TIMER_UPTIME - t) / 60000u, errors, errors ? HR_TEST_FIRST * 4 : 0);

    flash_quad();
    const struct app_header *app = (const struct app_header *)APP_BASE;
    if (app->magic == APP_MAGIC) {
        LOG("boot: app at %08x\n", (uint32_t)app->entry);
        SYS_LEDS = 0;
        app->entry();
    }
    LOG("boot: no app; waiting for a debugger\n");
    SYS_LEDS = LED_MANUAL | LED_B | LED_G;
    for (;;) {}
}
