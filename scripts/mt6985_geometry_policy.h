/* MT6985 V13: common CPU / OpenCL draw-window arithmetic.
 * SPDX-License-Identifier: MIT
 */
#ifndef MT6985_GEOMETRY_POLICY_H
#define MT6985_GEOMETRY_POLICY_H
#ifndef __OPENCL_C_VERSION__
#include <stdint.h>
#endif

/* Advance at most to the exclusive end; never wrap or move backwards. */
static inline uint32_t
mt6985_draw_advance(uint32_t pos, uint32_t step, uint32_t end)
{
   if (pos >= end)
      return end;
   uint32_t remaining = end - pos;
   return pos + (step < remaining ? step : remaining);
}

/* Fan indexing: retain the entire addition until the bounds check. */
static inline uint64_t
mt6985_fan_index(uint64_t first, uint32_t hub, uint32_t j)
{
   return j ? first + (uint64_t)j - 1 : (uint64_t)hub;
}
#endif
