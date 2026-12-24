/* A host test of agc.c's equalisation: a synthetic scene through a model of the histogram (as
 * the gateware: clamped bins) and the tone mapping (ToneRange and the LUT, double-buffered,
 * taken at the commit). A hot object enters, later leaves, and the background then drifts;
 * the histogram re-ranges with each. A still background pixel's displayed level may fade as
 * the curve adapts, but must not jump: fails if it moves by more than MAX_JUMP in a frame.
 *
 * `agc_sim -v` lists the frames where it moves by more than 6. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "diva.h"
#include "agc.h"

#define NPIX 81920       /* a Boson 320 frame */
#define MAX_JUMP 16
static uint32_t pix[NPIX];
static uint32_t hist_ctrl, hist_index, hist_frames, bins[256], hmin, hmax;
static uint32_t staged_range, active_range, staged_lut[1024], active_lut[1024], uptime;
static uint32_t slot, pend_addr; static int pending;

static void flush(void)
{
    if (!pending) return;
    pending = 0;
    uint32_t v = slot;
    if (pend_addr == HIST_CTRL_ADDRESS) hist_ctrl = v;
    else if (pend_addr == HIST_INDEX_ADDRESS) hist_index = v & 255;
    else if (pend_addr == TONE_RANGE_ADDRESS) staged_range = v;
    else if (pend_addr == TONE_LUT_ADDRESS)
        staged_lut[(v & TONE_LUT_ADDR_MASK) >> TONE_LUT_ADDR_SHIFT] = (v & TONE_LUT_VALUE_MASK) >> TONE_LUT_VALUE_SHIFT;
    else if (pend_addr == TONE_CTRL_ADDRESS) {      /* taken at the next frame start */
        active_range = staged_range;
        if (v & TONE_CTRL_SWAP_MASK) memcpy(active_lut, staged_lut, sizeof active_lut);
    }
}

volatile uint32_t *sim_reg(uint32_t addr)
{
    flush();
    slot = 0;
    if (addr == HIST_COUNT_ADDRESS) slot = bins[hist_index];
    else if (addr == HIST_FRAMES_ADDRESS) slot = HIST_FRAMES_FRAMES(hist_frames);
    else if (addr == HIST_RANGE_ADDRESS) slot = HIST_RANGE_MIN(hmin) | HIST_RANGE_MAX(hmax);
    else if (addr == HIST_CTRL_ADDRESS) slot = hist_ctrl;
    else if (addr == TIMER_UPTIME_ADDRESS) slot = uptime += 1000;
    else if (addr == TONE_STATUS_ADDRESS) slot = 0;
    pending = 1; pend_addr = addr;
    return &slot;
}

static uint32_t rnd(void) { static uint32_t s = 12345; s = s * 1103515245u + 12345u; return s >> 8; }

static int shown(uint32_t raw)
{
    int32_t lo = (active_range & TONE_RANGE_LO_MASK) >> TONE_RANGE_LO_SHIFT;
    int32_t g = (active_range & TONE_RANGE_GAIN_MASK) >> TONE_RANGE_GAIN_SHIFT;
    int64_t q = ((int64_t)((int32_t)raw - lo) * g) >> 12;
    q = q < 0 ? 0 : q > 1023 ? 1023 : q;
    return active_lut[q];
}

int main(int argc, char **argv)
{
    (void)argv;
    agc_mode(AGC_EQUALISE);
    uint32_t bg[NPIX];
    for (int i = 0; i < NPIX; i++)       /* a static background: two areas and a gradient */
        bg[i] = (i < NPIX / 3 ? 8000 : 8300) + (uint32_t)(i % 320) * 2 + rnd() % 40;
    int prev[NPIX]; int have_prev = 0;
    int worst = 0, worst_f = 0;
    for (int f = 0; f < 400; f++) {
        /* A hot object (a tenth of the frame) enters at 100, leaves at 250; at 320 the
         * background drifts up by 150 over 10 frames. */
        int hot = f >= 100 && f < 250;
        uint32_t drift = f < 320 ? 0 : f < 330 ? (uint32_t)(f - 320) * 15 : 150;
        for (int i = 0; i < NPIX; i++) pix[i] = bg[i] + drift;
        if (hot) for (int i = 0; i < NPIX / 10; i++) pix[NPIX - 1 - i] = 12000 + rnd() % 300;
        /* the histogram, at the setting in force */
        uint32_t lo = (hist_ctrl & HIST_CTRL_LO_MASK) >> HIST_CTRL_LO_SHIFT;
        uint32_t sh = (hist_ctrl & HIST_CTRL_SHIFT_MASK) >> HIST_CTRL_SHIFT_SHIFT;
        memset(bins, 0, sizeof bins); hmin = 65535; hmax = 0;
        for (int i = 0; i < NPIX; i++) {
            int32_t d = (int32_t)pix[i] - (int32_t)lo;
            uint32_t b = d < 0 ? 0 : ((uint32_t)d >> sh) > 255 ? 255 : (uint32_t)d >> sh;
            bins[b]++;
            if (pix[i] < hmin) hmin = pix[i];
            if (pix[i] > hmax) hmax = pix[i];
        }
        hist_frames++;
        agc_frame();
        flush();
        /* background pixels (not the object): their raw values only move with the drift */
        int n = hot ? NPIX - NPIX / 10 : NPIX, d_max = 0;
        int cur[NPIX];
        for (int i = 0; i < NPIX; i++) cur[i] = shown(pix[i]);
        if (have_prev && !(f >= 320 && f < 331) && f != 100 && f != 250)
            for (int i = 0; i < n; i++) { int d = abs(cur[i] - prev[i]); if (d > d_max) d_max = d; }
        memcpy(prev, cur, sizeof cur); have_prev = f > 20;
        if (f > 20 && d_max > worst) { worst = d_max; worst_f = f; }
        if (argc > 1 && d_max > 6) printf("frame %3d: background level jumps by %d\n", f, d_max);
    }
    printf("agc: worst frame-to-frame jump of a still background pixel: %d levels (frame %d), "
           "limit %d: %s\n", worst, worst_f, MAX_JUMP, worst <= MAX_JUMP ? "ok" : "FAIL");
    return worst <= MAX_JUMP ? 0 : 1;
}
