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

/* Pool offsets remain 32-bit in RC3. Do not silently wrap an allocation. */
static inline bool
mt6985_pool_place(uint32_t used, uint64_t size, uint32_t align,
                  uint64_t capacity, uint32_t *offset)
{
   if (!size || !align || (align & (align - 1)))
      return false;
   uint64_t start = ((uint64_t)used + align - 1) & ~((uint64_t)align - 1);
   if (start > UINT32_MAX || size > UINT32_MAX - start ||
       start > capacity || size > capacity - start)
      return false;
   *offset = (uint32_t)start;
   return true;
}

/* Clamp before multiplication. The hardware cannot use more than cap
 * simultaneous workgroups; a no-work dispatch still gets a valid layout.
 */
static inline uint32_t
mt6985_wls_instances(uint32_t x, uint32_t y, uint32_t z, uint32_t cap)
{
   if (!cap)
      return 0;
   if (!x || !y || !z)
      return 1;
   const uint32_t dims[3] = {x, y, z};
   uint32_t n = 1;
   for (unsigned i = 0; i < 3; ++i) {
      uint64_t rounded = 1;
      while (rounded < dims[i] && rounded < cap)
         rounded <<= 1;
      if (rounded >= cap || rounded > cap / n)
         return cap;
      n *= (uint32_t)rounded;
   }
   return n;
}

/* Match pan_wls_adjust_size, but compute and validate before narrowing. */
static inline bool
mt6985_wls_span(uint32_t requested, uint32_t instances, uint32_t cores,
                uint32_t *bytes)
{
   if (!requested || !instances || !cores || cores > 64)
      return false;
   uint64_t stride = 128;
   while (stride < requested)
      stride <<= 1;
   if (stride > UINT32_MAX / instances ||
       stride * instances > UINT32_MAX / cores)
      return false;
   *bytes = (uint32_t)(stride * instances * cores);
   return true;
}

static inline bool
mt6985_desc_add(uint64_t *count, uint32_t stride, uint32_t n,
                uint32_t desc_bytes)
{
   if (!desc_bytes)
      return false;
   uint64_t limit = UINT32_MAX / desc_bytes;
   uint64_t add = (uint64_t)stride * n;
   if (*count > limit || add > limit - *count)
      return false;
   *count += add;
   return true;
}


/* The pinned BC SPIR-V uses uint byte offsets before converting to
 * word indices. Validate the entire touched span without multiplication
 * overflow or narrowing a 64-bit layout pitch into a uint push constant.
 */
static inline bool
mt6985_bc_span(uint64_t row, uint64_t slice, uint32_t rows,
               uint32_t layers, uint64_t row_bytes, uint64_t *span)
{
   if (!row_bytes || !rows || !layers || row > UINT32_MAX ||
       slice > UINT32_MAX || row_bytes > row || row_bytes > UINT32_MAX ||
       (row & 3) || (slice & 3) || (row_bytes & 3))
      return false;
   uint64_t tail = row_bytes;
   if ((uint64_t)(rows - 1) > (UINT32_MAX - tail) / row)
      return false;
   tail += (uint64_t)(rows - 1) * row;
   if (layers > 1 && (slice < tail ||
       (uint64_t)(layers - 1) > (UINT32_MAX - tail) / slice))
      return false;
   *span = tail + (uint64_t)(layers - 1) * slice;
   return true;
}

static inline bool
mt6985_bc_axis(int32_t offset, uint32_t extent, uint32_t mip,
               uint32_t *start, uint32_t *size)
{
   if (offset < 0 || (uint32_t)offset >= mip || !extent)
      return false;
   uint32_t o = (uint32_t)offset;
   *start = o & ~3u;
   uint32_t n = extent < mip - o ? extent : mip - o;
   *size = n + o - *start;
   return true;
}

static inline bool
mt6985_bc_pitch(uint32_t pixels, uint32_t height, uint32_t block_bytes,
                uint64_t *row, uint64_t *slice)
{
   if (!pixels || !height || (block_bytes != 8 && block_bytes != 16))
      return false;
   *row = (((uint64_t)pixels + 3) / 4) * block_bytes;
   uint64_t rows = ((uint64_t)height + 3) / 4;
   if (*row > UINT32_MAX || rows > UINT32_MAX / *row)
      return false;
   *slice = *row * rows;
   return true;
}


/* Slice offsets include the plane's initial offset; data_size_B does not.
 * Validate the relative range before constructing the absolute GPU VA. */
static inline bool
mt6985_bc_plane_address(uint64_t base, uint64_t first, uint64_t mip,
                        uint64_t capacity, uint32_t z, uint64_t z_pitch,
                        uint32_t y, uint64_t row_pitch, uint32_t x,
                        uint32_t unit, uint64_t *addr, uint64_t *available)
{
   if (!base || mip < first || mip - first >= capacity ||
       !row_pitch || !unit)
      return false;
   uint64_t off = mip - first;
   const uint64_t indices[] = {z, y, x};
   const uint64_t strides[] = {z_pitch, row_pitch, unit};
   for (unsigned i = 0; i < 3; ++i) {
      if (indices[i] && strides[i] > (capacity - off - 1) / indices[i])
         return false;
      off += indices[i] * strides[i];
   }
   if (first > UINT64_MAX - base || off > UINT64_MAX - base - first)
      return false;
   *addr = base + first + off;
   *available = capacity - off;
   return true;
}


/* Check both the allocation's BO capacity and the addressable VA extent
 * without forming any overflow-prone sum. */
static inline bool
mt6985_bound_range(uint64_t base, uint64_t capacity, uint64_t offset,
                   uint64_t length)
{
   return base && length && offset <= capacity &&
          length <= capacity - offset && offset <= UINT64_MAX - base &&
          length - 1 <= UINT64_MAX - base - offset;
}

static inline bool
mt6985_plane_end(uint64_t first, uint64_t bytes, uint64_t *end)
{
   if (!bytes || first > UINT64_MAX - bytes)
      return false;
   *end = first + bytes;
   return true;
}


/* The kernel sync extent must stay in the BO even after rounding.
 * Validate the input first; never round an overflowing end address. */
static inline bool
mt6985_cache_range(uint64_t capacity, uint64_t offset, uint64_t length,
                   uint64_t granularity, uint64_t *start, uint64_t *end)
{
   if (!length || !granularity || (granularity & (granularity - 1)) ||
       offset >= capacity || length > capacity - offset)
      return false;
   *start = offset & ~(granularity - 1);
   uint64_t last = offset + length;
   uint64_t pad = (granularity - (last & (granularity - 1))) &
                  (granularity - 1);
   *end = last + (pad > capacity - last ? capacity - last : pad);
   return true;
}

/* -1: inconsistent cursor; 0: valid but full; 1: fits. */
static inline int
mt6985_ring_room(uint64_t insert, uint64_t extract, uint64_t capacity,
                  uint64_t required)
{
   if (!capacity || !required || required > capacity ||
       extract > insert || insert - extract > capacity ||
       required > UINT64_MAX - insert)
      return -1;
   return required <= capacity - (insert - extract);
}
static inline bool
mt6985_cs_extent(uint64_t addr, uint32_t bytes)
{
   return addr && bytes && !(addr & 7) && !(bytes & 7) &&
          (uint64_t)bytes - 1 <= UINT64_MAX - addr;
}
/* Patch 150 has two representations: compute uses a common base with
 * absolute slice offsets; gfx uses a separately offset shadow plane.
 * Normalize both to the same parent BO before comparing extents. */
static inline bool
mt6985_bc_binding_extent(uint64_t raw_first, uint64_t raw_bytes,
                         uint64_t decoded_offset, uint64_t decoded_first,
                         uint64_t decoded_bytes, uint64_t *total)
{
   uint64_t raw_end, decoded_start, decoded_end;
   if (!mt6985_plane_end(raw_first, raw_bytes, &raw_end) ||
       decoded_first > UINT64_MAX - decoded_offset)
      return false;
   decoded_start = decoded_offset + decoded_first;
   if (decoded_start < raw_end ||
       !mt6985_plane_end(decoded_start, decoded_bytes, &decoded_end))
      return false;
   *total = decoded_end;
   return true;
}
/* A full TLS generation's layout scales with its actual encoded stride. */
static inline bool
mt6985_tls_generation_span(uint32_t wanted, uint64_t requested,
                           uint32_t actual, uint64_t *span)
{
   if (!wanted || !requested || requested % wanted || actual < wanted ||
       (wanted & (wanted - 1)) || (actual & (actual - 1)))
      return false;
   uint64_t slots = requested / wanted;
   if (slots > UINT64_MAX / actual)
      return false;
   *span = slots * actual;
   return true;
}
/* Only free WLS slabs after a complete command-pool reset. Conservative
 * experimental ceiling per command pool, not a physical RAM budget. */
#define MT6985_BIG_CACHE_BUDGET (128ull * 1024 * 1024)
static inline bool
mt6985_cache_keep_bytes(uint64_t *retained, uint64_t bytes, uint64_t budget)
{
   if (!bytes || *retained > budget || bytes > budget - *retained)
      return false;
   *retained += bytes;
   return true;
}
static inline bool
mt6985_pool_better_fit(uint64_t need, uint64_t candidate, uint64_t best)
{
   return candidate >= need && candidate < best;
}
/* BO VA ranges are half-open. Do not construct base + size: an extent
 * ending exactly at UINT64_MAX is representable without wrapping. */
static inline bool
mt6985_va_contains(uint64_t base, uint64_t size, uint64_t addr, uint64_t bytes)
{
   return addr >= base && mt6985_bound_range(base, size, addr - base, bytes);
}
#define MT6985_VA_HISTORY_COUNT 256u
struct mt6985_va_record {
   uint64_t base, size;
};
struct mt6985_va_history {
   struct mt6985_va_record records[MT6985_VA_HISTORY_COUNT];
   uint32_t next, count;
};
static inline void
mt6985_va_retire(struct mt6985_va_history *h, uint64_t base, uint64_t size)
{
   if (!mt6985_bound_range(base, size, 0, size))
      return;
   h->records[h->next] = (struct mt6985_va_record){base, size};
   h->next = (h->next + 1) % MT6985_VA_HISTORY_COUNT;
   if (h->count < MT6985_VA_HISTORY_COUNT)
      ++h->count;
}
/* Latest retirement containing the first byte. No retained BO pointer. */
static inline bool
mt6985_va_recent(const struct mt6985_va_history *h, uint64_t addr,
                 struct mt6985_va_record *out)
{
   for (uint32_t i = 0; i < h->count; ++i) {
      uint32_t index = (h->next + MT6985_VA_HISTORY_COUNT - 1 - i) %
                       MT6985_VA_HISTORY_COUNT;
      struct mt6985_va_record r = h->records[index];
      if (mt6985_va_contains(r.base, r.size, addr, 1)) {
         *out = r;
         return true;
      }
   }
   return false;
}
/* Arena identity must be established before choosing a sync-object field.
 * Never send a sync instruction to an absent, mismatched or short BO. */
static inline bool
mt6985_prerast_sync_address(uint64_t arena, uint64_t draw, uint64_t tess,
                            uint64_t base, uint64_t capacity,
                            uint64_t draw_offset, uint64_t tess_offset,
                            uint64_t draw_size, uint64_t tess_size,
                            uint64_t *address)
{
   if (!arena || (arena != draw && arena != tess) ||
       (arena == draw && arena == tess))
      return false;
   bool is_tess = arena == tess;
   uint64_t offset = is_tess ? tess_offset : draw_offset;
   uint64_t bytes = is_tess ? tess_size : draw_size;
   if (!mt6985_bound_range(base, capacity, offset, bytes))
      return false;
   *address = base + offset;
   return true;
}
/* Completion is the GPU seqno, not firmware's fetch cursor. Limit fault
 * reports to the first 16 outstanding jobs and avoid wrap at UINT64_MAX. */
#define MT6985_CS_HISTORY_COUNT 64u
#define MT6985_CS_REPORT_COUNT 16u
static inline uint32_t
mt6985_cs_pending_report(uint64_t completed, uint64_t emitted)
{
   if (completed >= emitted)
      return 0;
   uint64_t count = emitted - completed;
   return count > MT6985_CS_REPORT_COUNT ? MT6985_CS_REPORT_COUNT : (uint32_t)count;
}
static inline uint32_t
mt6985_cs_history_index(uint64_t seq)
{
   return (uint32_t)(seq % MT6985_CS_HISTORY_COUNT);
}
/* Only the authoritative completion counter can retire normal submissions.
 * The explicitly requested initialization drain fallback is separate. */
static inline bool
mt6985_cs_wait_completed(uint64_t seqno, uint64_t target,
                         bool allow_init_drain, uint64_t extract,
                         uint64_t insert, uint32_t active)
{
   return seqno >= target ||
          (allow_init_drain && extract >= insert && !active);
}
#endif
