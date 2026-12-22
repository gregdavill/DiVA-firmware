#include "board.h"

int board_uuid(const uint8_t *b, uint32_t n, char *out)
{
    static const char KEY[] = "\"uuid\"";
    const uint32_t K = sizeof KEY - 1;
    for (uint32_t i = 0; i + K <= n; i++) {
        uint32_t k = 0;
        while (k < K && b[i + k] == (uint8_t)KEY[k])
            k++;
        if (k < K)
            continue;
        uint32_t p = i + K, len = 0;
        while (p < n && b[p] == ' ')
            p++;
        if (p >= n || b[p++] != ':')
            continue;
        while (p < n && b[p] == ' ')
            p++;
        if (p >= n || b[p++] != '"')
            continue;
        while (p < n && b[p] > ' ' && b[p] < 0x7F && b[p] != '"' && len < BOARD_ID_MAX)
            out[len++] = (char)b[p++];
        if (len && p < n && b[p] == '"') {
            out[len] = 0;
            return 0;
        }
    }
    return -1;
}
