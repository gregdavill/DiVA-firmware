/* The boot program: calibrate the HyperRAM, then run the application from flash.
 *
 * For each CK setting (DELAYF taps and the hr/hr_90 divider slips) step CK's PLL 
 * phase through 64 steps, testing a word at each, and stop at the first run of at
 * least 5 passing steps, backing up to its middle. */
#include "console.h"
#include "diva.h"

/* HrPhy bits (registers.rdl). */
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

static void phase_step(int dir)
{
    phy_set(PHASE_DIR, dir);
    phy_set(PHASE_STEP, 0);
    phy_set(PHASE_STEP, 1);
}

static int memtest_word(void)
{
    volatile uint32_t *ram = (volatile uint32_t *)HYPERRAM_BASE;
    ram[0] = 0xFF55AACD;
    if (ram[0] != 0xFF55AACD)
        return 0;
    ram[0] = 0xA3112233;
    return ram[0] == 0xA3112233;
}

static int hyperram_init(void)
{
    int window = 0;
    HR_PHY = phy;
    for (int clk_del = 0; clk_del < 128; clk_del++) {
        set_delay(CLK_LOADN, CLK_MOVE, CLK_DIR, clk_del >> 2);
        set_delay(IO_LOADN, IO_MOVE, IO_DIR, 0);
        for (int i = 0; i < 64; i++) {
            int pass = memtest_word();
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
            puts_("hyperram: clk ");
            putdec(clk_del >> 2);
            puts_(" slip ");
            putdec(clk_del & 3);
            puts_(" window ");
            putdec(window);
            putch('\n');
            return 1;
        }
        window = 0;
        int next = clk_del + 1;
        phy_set(SLIP_HR90, next & 1);
        phy_set(SLIP_HR, next & 2);
        phy_set(SLIP_HR90 | SLIP_HR, 0);
    }
    return 0;
}

static int hyperram_check(void)
{
    volatile uint32_t *ram = (volatile uint32_t *)HYPERRAM_BASE;
    uint32_t x = 0x12345678;
    for (int i = 0; i < 1024; i++) {
        x = x * 1664525u + 1013904223u;
        ram[i * 131] = x;
    }
    x = 0x12345678;
    int errors = 0;
    for (int i = 0; i < 1024; i++) {
        x = x * 1664525u + 1013904223u;
        errors += ram[i * 131] != x;
    }
    return errors;
}

int main(void)
{
    console_init();
    LEDS = LED_MANUAL | LED_B;
    puts_("\nboot: DiVA ");
    puthex(GIT_REV);
    putch('\n');

    if (!(HR_STATUS & 1) || !hyperram_init()) {
        puts_("hyperram: calibration failed\n");
        LEDS = LED_MANUAL | LED_R;
        for (;;) {}
    }
    int errors = hyperram_check();
    puts_("hyperram: 1024-word check, ");
    putdec(errors);
    puts_(" errors\n");

    const struct app_header *app = (const struct app_header *)APP_BASE;
    if (app->magic == APP_MAGIC) {
        puts_("boot: app at ");
        puthex((uint32_t)app->entry);
        putch('\n');
        LEDS = 0;
        app->entry();
    }
    puts_("boot: no app; waiting for a debugger\n");
    LEDS = LED_MANUAL | LED_B | LED_G;
    for (;;) {}
}
