#include "model.h"
#include "agc.h"
#include "app.h"
#include "font.h"
#include "palettes.h"
#include "settings.h"
#include "widgets.h"

static const struct settings DEFAULTS = {
    .palette = 4, .agc = AGC_EQUALISE, .scaling = SCALE_FIT, .smooth = 1,
};

static const char *const SCALE_NAMES[N_SCALE] = { "1:1", "Integer", "Fit", "Fill", "Stretch" };
static const char *const STATUS_NAMES[N_STATUS] = {
    "Off", "Panel", "Top bar", "Bottom bar", "Debug", "Log",
};
static const char *const FFC_NAMES[N_FFC] = {
    "Camera", "Off", "Every 1 min", "Every 5 min", "Every 15 min",
    "At 0.5" SYM_DEGREE "C", "At 1" SYM_DEGREE "C", "At 2" SYM_DEGREE "C",
};
static const char *const OFF_ON[] = { "Off", "On" };

static const struct {
    const char *label;
    const char *const *names;
    uint8_t count;
} ITEMS[N_MODEL] = {
    [M_PALETTE]   = { "Colour palette", PALETTE_NAMES, N_PALETTES },
    [M_CONTRAST]  = { "Contrast",       AGC_NAMES,     N_AGC },
    [M_SCALING]   = { "Scaling",        SCALE_NAMES,   N_SCALE },
    [M_AVERAGER]  = { "Averager",       OFF_ON,        2 },
    [M_STATUS]    = { "Status",         STATUS_NAMES,  N_STATUS },
    [M_SMOOTHING] = { "Smoothing",      OFF_ON,        2 },
    [M_OUTPUT]    = { "Output",         0,             0 },     /* the build's: app.h */
    [M_FFC]       = { "Auto FFC",       FFC_NAMES,     N_FFC },
    [M_WIDGETS]   = { "Widgets",        WIDGET_NAMES,  N_WIDGETS },
};
_Static_assert(sizeof(struct settings) == N_MODEL, "a byte per item");

static union {
    struct settings s;
    uint8_t v[N_MODEL];
} now, saved;
static uint32_t revision;

const struct settings *model(void) { return &now.s; }
uint32_t model_revision(void) { return revision; }
void model_touch(void) { revision++; }

uint32_t model_count(uint32_t item)
{
    return item >= N_MODEL ? 0 : item == M_OUTPUT ? app_output_count() : ITEMS[item].count;
}

uint32_t model_get(uint32_t item) { return item < N_MODEL ? now.v[item] : 0; }

void model_load(int reset)
{
    now.s = DEFAULTS;
    if (reset) {
        settings_save(&now.s);
    } else if (settings_load(&now.s) == 0) {
        for (uint32_t i = 0; i < N_MODEL; i++)      /* from another build, perhaps */
            if (now.v[i] >= model_count(i))
                now.v[i] = ((const uint8_t *)&DEFAULTS)[i];
    }
    saved = now;
    revision++;
}

int model_set(uint32_t item, uint32_t value)
{
    if (value >= model_count(item))
        return -1;
    if (now.v[item] == value && !(item == M_OUTPUT && app_output_fallback()))
        return 0;
    now.v[item] = (uint8_t)value;
    revision++;
    app_apply(item);
    return 0;
}

int model_save(void)
{
    uint32_t i = 0;
    while (i < N_MODEL && now.v[i] == saved.v[i])
        i++;
    if (i == N_MODEL)
        return 0;
    if (settings_save(&now.s) != 0)
        return -1;
    saved = now;
    return 0;
}

int model_save_item(uint32_t item)
{
    if (item >= N_MODEL || now.v[item] == saved.v[item])
        return 0;
    uint8_t was = saved.v[item];
    saved.v[item] = now.v[item];
    if (settings_save(&saved.s) == 0)
        return 0;
    saved.v[item] = was;
    return -1;
}

int model_defaults(void)
{
    int bad = 0;
    for (uint32_t i = 0; i < N_MODEL; i++)
        bad |= model_set(i, ((const uint8_t *)&DEFAULTS)[i]);
    return bad;
}

const char *model_label(uint32_t item) { return item < N_MODEL ? ITEMS[item].label : ""; }

const char *model_name(uint32_t item, uint32_t value)
{
    if (value >= model_count(item))
        return "";
    return item == M_OUTPUT ? app_output_name(value) : ITEMS[item].names[value];
}
