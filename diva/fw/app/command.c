#include "command.h"
#include "app.h"
#include "board.h"
#include "diva.h"
#include "model.h"

void command_poll(void)
{
    uint32_t cmd = FW_CMD;
    uint32_t op = (cmd & FW_CMD_OP_MASK) >> FW_CMD_OP_SHIFT;
    if (!op)
        return;
    uint32_t item = (cmd & FW_CMD_ITEM_MASK) >> FW_CMD_ITEM_SHIFT;
    uint32_t value = (cmd & FW_CMD_VALUE_MASK) >> FW_CMD_VALUE_SHIFT;
    int known = item < N_MODEL, bad = 0;
    uint32_t reply = 0;
    /* While the host tools drive the video and the camera themselves, or the camera is being
     * set up, leave both alone. */
    if ((fw_ctrl_host_get() || !app_ready)
        && (op == FW_CMD_OP_SET || op == FW_CMD_OP_DEFAULTS || op == FW_CMD_OP_FFC))
        op = 0;
    switch (op) {
    case FW_CMD_OP_COUNT: reply = model_count(item);                                  break;
    case FW_CMD_OP_GET:   bad = !known; reply = model_get(item);                      break;
    case FW_CMD_OP_SET:   bad = model_set(item, value) != 0; reply = model_get(item); break;
    case FW_CMD_OP_LABEL: bad = !known; reply = (uint32_t)(uintptr_t)model_label(item);          break;
    case FW_CMD_OP_NAME:
        bad = value >= model_count(item);
        reply = (uint32_t)(uintptr_t)model_name(item, value);
        break;
    case FW_CMD_OP_BOARD:    reply = (uint32_t)(uintptr_t)board_id; break;
    case FW_CMD_OP_SAVE:     bad = model_save() != 0;     break;
    case FW_CMD_OP_DEFAULTS: bad = model_defaults() != 0; break;
    case FW_CMD_OP_FFC:      bad = app_run_ffc() != 0;    break;
    default: bad = 1;
    }
    FW_REPLY = reply;
    FW_CMD = FW_CMD_FAILED(bad ? 1 : 0);        /* taken: the host waits for op to clear */
}
