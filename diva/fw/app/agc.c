#include "agc.h"
#include "diva.h"
#include "timing.h"

const char *const AGC_NAMES[N_AGC] = { "Linear", "Equalise" };

#define GAIN_SHIFT 12           /* ToneMap: q = (raw - lo) * gain >> 12, 0..1023 */
#define LOW   1                 /* percent */
#define HIGH  99

static uint32_t mode = AGC_LINEAR;
static uint32_t last_frame;
static uint32_t h_lo, h_shift = 8;      /* the histogram's setting */
static int skip;                        /* the next histogram straddles a setting change */
static int32_t lo_s = -1, hi_s;         /* smoothed range, x16 */
static uint32_t bins[256];
static uint32_t bins_lo, bins_shift;     /* the setting they were counted at */
static int have_bins;
static struct agc_stats stats;

/* The equalised curve, smoothed over frames in raw values (not histogram bins, whose meaning
 * changes when the histogram's setting does, nor tone indices, which move with the range):
 * level (x256) at N_PT + 1 points evenly over [c_lo, c_hi], the range it was made for. */
#define N_PT 256
static uint16_t curve[N_PT + 1], next[N_PT + 1];
static uint16_t edge[257];              /* this frame's target, at the histogram's bin edges */
static int32_t c_lo, c_hi;
static int have_curve;
#define SMOOTH 3                        /* each frame moves 1/2^SMOOTH of the way */

/* The tone mapping changes a frame at a time: ToneRange and the LUT (written to the bank not
 * in use) are taken at the next frame's start after a ToneCtrl write, which sets
 * ToneStatus.pending until then. */
static int tone_wait(void)
{
    uint32_t end = deadline_ms(50);
    while (tone_status_pending_get())
        if (time_after(end))
            return 0;
    return 1;
}

void agc_mode(uint32_t m)
{
    mode = m;
    have_curve = 0;                     /* a new mode shows at once; the scene's changes fade */
    if (m == AGC_LINEAR && tone_wait()) {
        for (uint32_t q = 0; q < 1024; q++)
            TONE_LUT = TONE_LUT_VALUE(q >> 2) | TONE_LUT_ADDR(q);
        TONE_CTRL = TONE_CTRL_SWAP(1);
    }
}

const struct agc_stats *agc_stats(void) { return &stats; }

int agc_histogram(struct agc_histogram *h)
{
    *h = (struct agc_histogram){ bins, bins_lo, bins_shift };
    return have_bins;
}

/* The last curve's level (x256) at a raw value; beyond its range, its end. */
static uint32_t curve_at(int32_t raw)
{
    int32_t x = (raw - c_lo) * 16 * N_PT / (c_hi - c_lo);       /* its point, x16 */
    if (x <= 0)
        return curve[0];
    if (x >= N_PT * 16)
        return curve[N_PT];
    return curve[x >> 4] + (uint32_t)(((int32_t)curve[(x >> 4) + 1] - (int32_t)curve[x >> 4])
                                      * (x & 15) >> 4);
}

uint32_t agc_level(uint32_t raw)
{
    if (mode == AGC_EQUALISE && have_curve)
        return curve_at((int32_t)raw) >> 8;
    if (raw <= stats.lo)
        return 0;
    return raw >= stats.hi ? 255 : (raw - stats.lo) * 255u / (stats.hi - stats.lo);
}

static uint32_t bits(uint32_t v)
{
    uint32_t n = 0;
    while (v) {
        n++;
        v >>= 1;
    }
    return n;
}

int agc_frame(void)
{
    uint32_t f = hist_frames_frames_get();
    if (f == last_frame)
        return 0;
    last_frame = f;
    stats.frames++;
    uint32_t mn = hist_range_min_get(), mx = hist_range_max_get();
    stats.min = mn;
    stats.max = mx;

    /* Keep the histogram over the frame's range (with a margin), changing it only when the
     * range leaves it or would fit at a finer scale: a frame's histogram after a change is
     * mixed, and skipped. */
    uint32_t span = mx > mn ? mx - mn : 1;
    uint32_t want = bits(span + span / 4);
    want = want > 8 ? want - 8 : 0;
    if (mn < h_lo || mx >= h_lo + (256u << h_shift) || want + 1 < h_shift) {
        uint32_t margin = span / 8;
        h_lo = mn > margin ? mn - margin : 0;
        h_shift = want;
        HIST_CTRL = HIST_CTRL_LO(h_lo) | HIST_CTRL_SHIFT(h_shift);
        skip = 2;
        return 1;
    }
    if (skip) {
        skip--;
        return 1;
    }

    uint32_t total = 0;
    for (uint32_t i = 0; i < 256; i++) {
        HIST_INDEX = i;
        bins[i] = HIST_COUNT;
        total += bins[i];
    }
    bins_lo = h_lo;
    bins_shift = h_shift;
    have_bins = total != 0;
    if (!total)
        return 1;

    /* The range: the LOW and HIGH percentiles. */
    uint32_t acc = 0, b_lo = 0, b_hi = 255;
    int found_lo = 0;
    for (uint32_t i = 0; i < 256; i++) {
        acc += bins[i];
        if (!found_lo && acc * 100u >= total * LOW) {
            b_lo = i;
            found_lo = 1;
        }
        if (acc * 100u >= total * HIGH) {
            b_hi = i;
            break;
        }
    }
    int32_t lo = (int32_t)(h_lo + (b_lo << h_shift));
    int32_t hi = (int32_t)(h_lo + ((b_hi + 1) << h_shift));
    if (lo_s < 0) {
        lo_s = lo * 16;
        hi_s = hi * 16;
    } else {
        lo_s += (lo * 16 - lo_s) / 8;
        hi_s += (hi * 16 - hi_s) / 8;
    }
    uint32_t r_lo = (uint32_t)lo_s / 16, r_hi = (uint32_t)hi_s / 16;
    if (r_hi < r_lo + 64)
        r_hi = r_lo + 64;                  /* the gain's limit (16 bits) */
    uint32_t gain = (1023u << GAIN_SHIFT) / (r_hi - r_lo);
    stats.lo = r_lo;
    stats.hi = r_hi;
    if (!tone_wait())
        return 1;                          /* the last change not yet shown: no frames? */
    TONE_RANGE = TONE_RANGE_LO(r_lo) | TONE_RANGE_GAIN(gain);

    if (mode != AGC_EQUALISE) {
        TONE_CTRL = TONE_CTRL_SWAP(0);
        return 1;
    }
    /* Equalised: the clipped histogram's CDF over the range (clipping at 3x the mean keeps
     * flat scenes from turning to noise), a quarter linear, at the bins' edges: edge e is raw
     * h_lo + e << h_shift. */
    uint32_t nb = b_hi - b_lo + 1, limit = 3 * total / nb + 1, sum = 0;
    for (uint32_t i = b_lo; i <= b_hi; i++)
        sum += bins[i] < limit ? bins[i] : limit;
    acc = 0;
    for (uint32_t e = 0; e <= 256; e++) {
        uint32_t level;
        if (e <= b_lo) {
            level = 0;
        } else if (e > b_hi) {
            level = 255u << 8;
        } else {
            uint32_t i = e - 1;
            acc += bins[i] < limit ? bins[i] : limit;
            uint32_t cdf = (acc << 12) / sum;           /* x4096 (acc < 2^19 pixels) */
            uint32_t lin = ((i - b_lo + 1) << 12) / nb;
            level = ((3 * cdf + lin) / 4 * 255u) >> 4;  /* x256 */
        }
        edge[e] = (uint16_t)level;
    }
    /* The new curve over the new range: at each point, the target (between its bin's edges)
     * blended with the last curve at the same raw value (beyond its range: its end). */
    int32_t r_span = (int32_t)(r_hi - r_lo);
    uint32_t bin_w = 1u << h_shift;
    for (int32_t k = 0; k <= N_PT; k++) {
        int32_t raw = (int32_t)r_lo + r_span * k / N_PT;
        int32_t d = raw - (int32_t)h_lo;
        uint32_t target;
        if (d <= 0) {
            target = edge[0];
        } else if ((uint32_t)d >= (256u << h_shift)) {
            target = edge[256];
        } else {
            uint32_t e = (uint32_t)d >> h_shift, f = (uint32_t)d & (bin_w - 1);
            target = edge[e] + (uint32_t)(((int32_t)edge[e + 1] - (int32_t)edge[e]) * (int32_t)f
                                          >> h_shift);
        }
        uint32_t level = target;
        if (have_curve) {
            uint32_t was = curve_at(raw);
            level = (uint32_t)((int32_t)was + (((int32_t)target - (int32_t)was) >> SMOOTH));
        }
        next[k] = (uint16_t)level;
    }
    for (int k = 0; k <= N_PT; k++)
        curve[k] = next[k];
    c_lo = (int32_t)r_lo;
    c_hi = (int32_t)r_hi;
    have_curve = 1;
    /* The LUT over the tone range: tone index q is point q / 4 of the curve. */
    for (uint32_t q = 0; q < 1024; q++) {
        uint32_t k = q >> 2, f = q & 3;
        uint32_t v = k < N_PT ? (curve[k] * (4 - f) + curve[k + 1] * f) >> 2 : curve[N_PT];
        TONE_LUT = TONE_LUT_VALUE(v >> 8) | TONE_LUT_ADDR(q);
    }
    TONE_CTRL = TONE_CTRL_SWAP(1);
    return 1;
}
