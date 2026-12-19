/* Reflected IEEE CRC-32 (poly 0xEDB88320), zlib.crc32 compatible, with a
 * 16-entry nibble table. dp_crc32(0, p, n) starts fresh; passing a previous
 * result continues it. */
#define DP_COMP_NAME "crc32"
#include "daisypack_comp.h"

DP_COMP("version=1\n"
        "stack=8\n" /* -fstack-usage: dp_crc32 8, a leaf */
        "work=0\n"
        "leaves=nothing\n"
        "desc=CRC-32 (zlib), used by the core for the table and row checks\n");

static const u32 nibble[16] = {
    0x00000000u, 0x1DB71064u, 0x3B6E20C8u, 0x26D930ACu,
    0x76DC4190u, 0x6B6B51F4u, 0x4DB26158u, 0x5005713Cu,
    0xEDB88320u, 0xF00F9344u, 0xD6D6A3E8u, 0xCB61B38Cu,
    0x9B64C2B0u, 0x86D3D2D4u, 0xA00AE278u, 0xBDBDF21Cu};

u32 dp_crc32(u32 crc, const u8 *p, u32 n)
{
    crc = ~crc;
    while (n--) {
        crc ^= *p++;
        crc = (crc >> 4) ^ nibble[crc & 15];
        crc = (crc >> 4) ^ nibble[crc & 15];
    }
    return ~crc;
}
