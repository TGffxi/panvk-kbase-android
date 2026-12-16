/* MT6985 V13: pure, host-testable allocation and cache retention policy.
 * SPDX-License-Identifier: MIT
 */
#ifndef MT6985_MEMORY_POLICY_H
#define MT6985_MEMORY_POLICY_H
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define MT6985_POOL_COUNT 5
#define MT6985_POOL_WINDOW 64u
#define MT6985_TLS_SHRINK_USES 128u

struct mt6985_pool_history {
   uint32_t cur[MT6985_POOL_COUNT], prev[MT6985_POOL_COUNT];
   uint32_t resets;
};

/* Hardware stack units are 16 B, rounded to the next power of two.
 * Preserve the full physical core-ID range and never narrow the product.
 */
static inline bool
mt6985_tls_layout(uint32_t requested, uint32_t threads, uint32_t core_range,
                  uint32_t *stride, uint64_t *span)
{
   if (!requested || !threads || !core_range || core_range > 64)
      return false;
   uint64_t s = 16;
   while (s < requested)
      s <<= 1;
   if (s > UINT32_MAX || s > UINT64_MAX / threads)
      return false;
   uint64_t core = s * threads;
   if (core > UINT64_MAX / core_range || core * core_range > SIZE_MAX)
      return false;
   *stride = (uint32_t)s;
   *span = core * core_range;
   return true;
}

/* Return true after sustained low stack demand, not on alternating jobs.
 * Called under the device TLS lock. A failed optional shrink keeps old BO.
 */
static inline bool
mt6985_tls_should_shrink(uint32_t current, uint32_t wanted, uint32_t *small)
{
   if (!current || wanted > current / 4) {
      *small = 0;
      return false;
   }
   if (*small < MT6985_TLS_SHRINK_USES)
      ++*small;
   return *small == MT6985_TLS_SHRINK_USES;
}

/* Two windows prevent freeing/recreating the same slabs every light frame.
 * Big TLS/WLS slabs do not get two unconditional spare allocations.
 */
static inline uint32_t
mt6985_pool_keep(struct mt6985_pool_history *h, unsigned i, uint32_t used)
{
   if (h->cur[i] < used)
      h->cur[i] = used;
   uint32_t base = h->cur[i] > h->prev[i] ? h->cur[i] : h->prev[i];
   uint32_t extra = base / 4;
   if (i != MT6985_POOL_COUNT - 1 && extra < 2)
      extra = 2;
   return base > UINT32_MAX - extra ? UINT32_MAX : base + extra;
}

static inline void
mt6985_pool_next_reset(struct mt6985_pool_history *h)
{
   if (++h->resets < MT6985_POOL_WINDOW)
      return;
   h->resets = 0;
   for (unsigned i = 0; i < MT6985_POOL_COUNT; ++i) {
      h->prev[i] = h->cur[i];
      h->cur[i] = 0;
   }
}
#endif
