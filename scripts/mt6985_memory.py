#!/usr/bin/env python3
"""V13 memory generation ownership, cache hysteresis and bounded BO telemetry.

Adapt selected ideas from upstream csf-v11/226, 227, 231 and 232 to RC3.
No sparse TLS aliases; no unverified kernel layout changes.
"""
from pathlib import Path
import re

def once(s, old, new):
    if s.count(old) != 1:
        raise ValueError(f"V13 memory anchor expected once: {old[:150]}")
    return s.replace(old, new, 1)

def function(s, name, fn):
    start = s.index("\n" + name + "(")
    end = s.index("\n}\n", start) + 3
    return s[:start] + fn(s[start:end]) + s[end:]

def device_header(s):
    return once(s, """   /* Device-wide thread local storage shared by all command buffers. The
    * last BO is the current one; outgrown ones stay alive for command
    * buffers that still point at them. */
   struct {
      simple_mtx_t lock;
      struct util_dynarray bos;
   } tls;""", """   /* One current TLS generation, plus references in recorded command
    * buffers. All accesses to the generation/stride are under this lock. */
   struct {
      simple_mtx_t lock;
      struct panvk_priv_bo *current;
      uint32_t stride;
      uint32_t small_uses;
   } tls;""")

def device_source(s):
    s = once(s, """   util_dynarray_foreach(&dev->tls.bos, struct panvk_priv_bo *, bo)
      panvk_priv_bo_unref(*bo);
   util_dynarray_fini(&dev->tls.bos);""", """   panvk_priv_bo_unref(dev->tls.current);
   dev->tls.current = NULL;""")
    return once(s, "   util_dynarray_init(&device->tls.bos, NULL);", """   device->tls.current = NULL;
   device->tls.stride = 0;
   device->tls.small_uses = 0;""")

def cmd_header(s):
    return once(s, "   struct list_head push_sets;", """   struct list_head push_sets;
   /* Holds the generation used by this recording until reset/destroy. */
   struct panvk_priv_bo *mt6985_tls_bo;""") + ""

TLS_GET = """get_device_tls(struct panvk_cmd_buffer *cmdbuf, uint64_t size,
               uint32_t wanted, uint32_t *actual_stride)
{
   struct panvk_device *dev = to_panvk_device(cmdbuf->vk.base.device);
   uint64_t addr = 0;

   /* EndCommandBuffer emits TLS once per recording. Never replace a
    * recording's reference without reset, even in a release build. */
   if (cmdbuf->mt6985_tls_bo) {
      vk_command_buffer_set_error(&cmdbuf->vk, VK_ERROR_UNKNOWN);
      return 0;
   }

   simple_mtx_lock(&dev->tls.lock);
   struct panvk_priv_bo *cur = dev->tls.current;
   bool grow = !cur || dev->tls.stride < wanted ||
               pan_kmod_bo_size(cur->bo) < size;
   bool shrink = !grow &&
      mt6985_tls_should_shrink(dev->tls.stride, wanted, &dev->tls.small_uses);
   if (grow || shrink) {
      struct panvk_priv_bo *bo = NULL;
      if (panvk_priv_bo_create(
             dev, size,
             panvk_device_adjust_bo_flags(dev, PAN_KMOD_BO_FLAG_NO_MMAP),
             VK_SYSTEM_ALLOCATION_SCOPE_DEVICE, &bo) == VK_SUCCESS) {
         struct panvk_priv_bo *old = cur;
         dev->tls.current = bo;
         dev->tls.stride = wanted;
         dev->tls.small_uses = 0;
         cur = bo;
         /* Other recordings own refs independently of this device ref. */
         panvk_priv_bo_unref(old);
         mesa_logi("MT6985 V14 TLS generation: stride=%u bytes=%llu VA=0x%llx BO=%llu",
                   wanted, (unsigned long long)size,
                   (unsigned long long)bo->addr.dev,
                   (unsigned long long)pan_kmod_bo_size(bo->bo));
      } else if (grow) {
         cur = NULL; /* Keep old device ref, but it is too small for this job. */
      } else {
         dev->tls.small_uses = 0; /* Optional shrink failure: reuse. */
      }
   }

   if (cur) {
      /* Check the actual generation's stride, not just this recording's
       * requested minimum. Every per-job TSD uses the generation stride. */
      uint64_t actual_span;
      if (!mt6985_tls_generation_span(wanted, size, dev->tls.stride,
                                       &actual_span) ||
          !mt6985_bound_range(cur->addr.dev, pan_kmod_bo_size(cur->bo),
                               0, actual_span)) {
         mesa_loge("MT6985 V14: invalid TLS generation extent");
      } else {
         cmdbuf->mt6985_tls_bo = panvk_priv_bo_ref(cur);
         addr = cur->addr.dev;
         *actual_stride = dev->tls.stride;
      }
   }
   simple_mtx_unlock(&dev->tls.lock);

   if (!addr)
      vk_command_buffer_set_error(&cmdbuf->vk, VK_ERROR_OUT_OF_DEVICE_MEMORY);
   return addr;
}
"""

def command_source(s):
    s = once(s, '#include "panvk_cmd_pool.h"', '#include "panvk_cmd_pool.h"\n#include "mt6985_memory_policy.h"')
    # Drop the obsolete 097 comment together with its get_device_tls body.
    begin = s.index("/* Mali indexes TLS by (core, thread slot)")
    end = s.index("\nstatic void\nemit_tls(", begin)
    s = s[:begin] + """/* Full TLS backing (not sparse aliases). All descriptors using a
 * generation must use the same stride. Device and recording own refs. */
static uint64_t
""" + TLS_GET + s[end:]
    s = once(s, """   if (cmdbuf->state.tls.info.tls.size) {
      unsigned thread_tls_alloc =
         pan_query_thread_tls_alloc(&phys_dev->kmod.dev->props);
      unsigned size = pan_get_total_stack_size(cmdbuf->state.tls.info.tls.size,
                                               thread_tls_alloc, core_id_range);

      cmdbuf->state.tls.info.tls.ptr = get_device_tls(cmdbuf, size);
   }""", """   uint32_t actual_stride = 0;
   if (cmdbuf->state.tls.info.tls.size) {
      unsigned thread_tls_alloc =
         pan_query_thread_tls_alloc(&phys_dev->kmod.dev->props);
      uint32_t wanted;
      uint64_t span;
      if (!mt6985_tls_layout(cmdbuf->state.tls.info.tls.size,
                             thread_tls_alloc, core_id_range, &wanted, &span)) {
         vk_command_buffer_set_error(&cmdbuf->vk, VK_ERROR_OUT_OF_DEVICE_MEMORY);
         return;
      }
      cmdbuf->state.tls.info.tls.ptr =
         get_device_tls(cmdbuf, span, wanted, &actual_stride);
      if (!cmdbuf->state.tls.info.tls.ptr)
         return;
   }""")
    s = once(s, """      GENX(pan_emit_tls)(&cmdbuf->state.tls.info, cmdbuf->state.tls.desc.cpu);""", """      struct pan_tls_info info = cmdbuf->state.tls.info;
      if (actual_stride)
         info.tls.size = actual_stride;
      GENX(pan_emit_tls)(&info, cmdbuf->state.tls.desc.cpu);""")
    # Both lifetime hooks are independent of whether the app trims its pool.
    s = function(s, "panvk_reset_cmdbuf", lambda b: once(b, "   vk_command_buffer_reset(&cmdbuf->vk);", """   vk_command_buffer_reset(&cmdbuf->vk);
   panvk_priv_bo_unref(cmdbuf->mt6985_tls_bo);
   cmdbuf->mt6985_tls_bo = NULL;"""))
    s = function(s, "panvk_destroy_cmdbuf", lambda b: once(b, "   panvk_pool_cleanup(&cmdbuf->cs_pool);", """   panvk_priv_bo_unref(cmdbuf->mt6985_tls_bo);
   cmdbuf->mt6985_tls_bo = NULL;
   panvk_pool_cleanup(&cmdbuf->cs_pool);"""))
    return s

TSD_COPY_OLD = """      cs_move64_to(b, cs_scratch_reg64(b, 0), cmdbuf->state.tls.desc.gpu);
      cs_load64_to(b, cs_scratch_reg64(b, 2), cs_scratch_reg64(b, 0), 8);
      cs_move64_to(b, cs_scratch_reg64(b, 0), tsd);
      cs_store64(b, cs_scratch_reg64(b, 2), cs_scratch_reg64(b, 0), 8);
      cs_flush_stores(b);"""
TSD_COPY_NEW = """      /* TLS pointer and stride belong to the same generation. Word 0
       * contains only TLS Size (v10-v14 LOCAL_STORAGE); WLS is untouched. */
      cs_move64_to(b, cs_scratch_reg64(b, 0), cmdbuf->state.tls.desc.gpu);
      cs_load64_to(b, cs_scratch_reg64(b, 2), cs_scratch_reg64(b, 0), 8);
      cs_load32_to(b, cs_scratch_reg32(b, 4), cs_scratch_reg64(b, 0), 0);
      cs_move64_to(b, cs_scratch_reg64(b, 0), tsd);
      cs_store64(b, cs_scratch_reg64(b, 2), cs_scratch_reg64(b, 0), 8);
      cs_store32(b, cs_scratch_reg32(b, 4), cs_scratch_reg64(b, 0), 0);
      cs_flush_stores(b);"""

def pool_header(s):
    s = once(s, '#include "panvk_mempool.h"', '#include "panvk_mempool.h"\n#include "mt6985_memory_policy.h"')
    return once(s, "   struct list_head push_sets;", """   struct list_head push_sets;
   struct mt6985_pool_history mt6985_history;""")

POOL_RESET_OLD = """   VK_FROM_HANDLE(panvk_cmd_pool, pool, commandPool);
   VkResult result = vk_common_ResetCommandPool(_device, commandPool, flags);

   if (result == VK_SUCCESS &&
       (flags & VK_COMMAND_POOL_RESET_RELEASE_RESOURCES_BIT))
      mt6985_release_free_pool_bos(pool);

   return result;"""
POOL_RESET_NEW = """   VK_FROM_HANDLE(panvk_cmd_pool, pool, commandPool);
   VK_FROM_HANDLE(panvk_device, device, _device);
   const bool release = flags & VK_COMMAND_POOL_RESET_RELEASE_RESOURCES_BIT;
   /* Limit policy to Kbase CSF; never trim live command buffers. */
   const bool autotrim = !release &&
      to_panvk_physical_device(device->vk.physical)->kbase_node_path[0] &&
      pan_arch(device->kmod.dev->props.gpu_id) >= 10;
   struct panvk_bo_pool *pools[MT6985_POOL_COUNT] = {
      &pool->cs_bo_pool, &pool->desc_bo_pool, &pool->varying_bo_pool,
      &pool->tls_bo_pool, &pool->tls_big_bo_pool,
   };
   uint32_t before[MT6985_POOL_COUNT] = {0};
   if (autotrim) {
      for (unsigned i = 0; i < MT6985_POOL_COUNT; ++i)
         before[i] = list_length(&pools[i]->free_bos);
   }
   VkResult result = vk_common_ResetCommandPool(_device, commandPool, flags);

   if (result == VK_SUCCESS && release) {
      mt6985_release_free_pool_bos(pool);
      pool->mt6985_history = (struct mt6985_pool_history){0};
   } else if (result == VK_SUCCESS && autotrim) {
      for (unsigned i = 0; i < MT6985_POOL_COUNT; ++i) {
         uint32_t after = list_length(&pools[i]->free_bos);
         uint32_t used = after > before[i] ? after - before[i] : 0;
         uint32_t keep = mt6985_pool_keep(&pool->mt6985_history, i, used);
         while (after > keep && !list_is_empty(&pools[i]->free_bos)) {
            struct panvk_priv_bo *bo = list_last_entry(
               &pools[i]->free_bos, struct panvk_priv_bo, node);
            list_del(&bo->node);
            panvk_priv_bo_unref(bo);
            --after;
         }
      }
      /* Counts alone cannot bound the byte cost of cached WLS slabs.
       * Keep free large slabs within a byte budget. All live
       * command buffer BOs remain on their recording-owned lists. */
      uint64_t retained = 0;
      list_for_each_entry_safe(struct panvk_priv_bo, bo,
                               &pool->tls_big_bo_pool.free_bos, node) {
         uint64_t bytes = pan_kmod_bo_size(bo->bo);
         if (!mt6985_cache_keep_bytes(&retained, bytes,
                                      MT6985_BIG_CACHE_BUDGET)) {
            list_del(&bo->node);
            panvk_priv_bo_unref(bo);
         }
      }
      mt6985_pool_next_reset(&pool->mt6985_history);
   }
   return result;"""

def pool_source(s):
    s = once(s, '#include "panvk_device.h"', '#include "panvk_device.h"\n#include "panvk_priv_bo.h"\n#include "pan_props.h"')
    s = once(s, "pool = vk_alloc2(&device->vk.alloc, pAllocator, sizeof(*pool), 8,", "pool = vk_zalloc2(&device->vk.alloc, pAllocator, sizeof(*pool), 8,")
    s = once(s, POOL_RESET_OLD, POOL_RESET_NEW)
    return function(s, "panvk_TrimCommandPool", lambda b: once(b,
        "   mt6985_release_free_pool_bos(pool);",
        """   mt6985_release_free_pool_bos(pool);
   pool->mt6985_history = (struct mt6985_pool_history){0};"""))

# Counts track bytes of BO VA, not RSS/committed pages. Imported backing
# can be shared or multiply mapped. No claim that these are physical bytes.
STATS_HELPER = """static void
mt6985_bo_report(struct kbase_kmod_dev *kd, const char *why)
{
   if (!kd->is_csf)
      return;
   mesa_logi("MT6985 V13 BO %s: native=%llu/%llu bytes dma=%llu/%llu bytes "
             "allocs=%llu frees=%llu (VA bytes, not RSS)",
             why,
             (unsigned long long)__atomic_load_n(&kd->mt6985_stats.native_live, __ATOMIC_RELAXED),
             (unsigned long long)__atomic_load_n(&kd->mt6985_stats.native_bytes, __ATOMIC_RELAXED),
             (unsigned long long)__atomic_load_n(&kd->mt6985_stats.dma_live, __ATOMIC_RELAXED),
             (unsigned long long)__atomic_load_n(&kd->mt6985_stats.dma_bytes, __ATOMIC_RELAXED),
             (unsigned long long)__atomic_load_n(&kd->mt6985_stats.allocs, __ATOMIC_RELAXED),
             (unsigned long long)__atomic_load_n(&kd->mt6985_stats.frees, __ATOMIC_RELAXED));
}

static void
mt6985_bo_track(struct kbase_kmod_dev *kd, struct kbase_kmod_bo *bo)
{
   if (!kd->is_csf)
      return;
   bo->mt6985_tracked = true;
   bool dma = bo->dmabuf_fd >= 0;
   __atomic_add_fetch(dma ? &kd->mt6985_stats.dma_live :
                           &kd->mt6985_stats.native_live, 1, __ATOMIC_RELAXED);
   __atomic_add_fetch(dma ? &kd->mt6985_stats.dma_bytes :
                           &kd->mt6985_stats.native_bytes, bo->base.size, __ATOMIC_RELAXED);
   uint64_t n = __atomic_add_fetch(&kd->mt6985_stats.allocs, 1, __ATOMIC_RELAXED);
   if (n <= 8 || !(n & 1023))
      mt6985_bo_report(kd, "sample");
}

static void
mt6985_bo_untrack(struct kbase_kmod_dev *kd, struct kbase_kmod_bo *bo)
{
   if (!kd->is_csf || !bo->mt6985_tracked)
      return;
   bo->mt6985_tracked = false;
   bool dma = bo->dmabuf_fd >= 0;
   __atomic_sub_fetch(dma ? &kd->mt6985_stats.dma_live :
                           &kd->mt6985_stats.native_live, 1, __ATOMIC_RELAXED);
   __atomic_sub_fetch(dma ? &kd->mt6985_stats.dma_bytes :
                           &kd->mt6985_stats.native_bytes, bo->base.size, __ATOMIC_RELAXED);
   uint64_t n = __atomic_add_fetch(&kd->mt6985_stats.frees, 1, __ATOMIC_RELAXED);
   if (!(n & 1023))
      mt6985_bo_report(kd, "free sample");
}

"""

def kbase_source(s):
    s = once(s, "   uint32_t csf_event_reader; /* atomic, one blocking read at a time */",
        """   uint32_t csf_event_reader; /* atomic, one blocking read at a time */
   struct {
      uint64_t native_live, native_bytes, dma_live, dma_bytes, allocs, frees;
   } mt6985_stats;""")
    s = once(s, "   bool cpu_gpu_coherent;", "   bool cpu_gpu_coherent;\n   bool mt6985_tracked;")
    # Put helpers after both full structs, before any use.
    s = once(s, "\nbool\nkbase_kmod_supports_dmabuf(", "\n" + STATS_HELPER + "bool\nkbase_kmod_supports_dmabuf(")
    s = once(s, "   p_atomic_set(&kbase_dev->csf_event_reader, 0);", """   memset(&kbase_dev->mt6985_stats, 0, sizeof(kbase_dev->mt6985_stats));
   p_atomic_set(&kbase_dev->csf_event_reader, 0);
   if (kbase_dev->is_csf)
      mesa_logi("MT6985-V14: CSF candidate; V10 WSI retained; V14.8 meta isolation; BC AFRC off");""")
    for name in ("kbase_kmod_import_dmabuf", "kbase_kmod_bo_alloc"):
        s = function(s, name, lambda b: once(b, "   return &kbase_bo->base;",
            "   mt6985_bo_track(kbase_dev, kbase_bo);\n   return &kbase_bo->base;"))
    s = function(s, "kbase_kmod_bo_free", lambda b: once(b, "   pan_kmod_bo_cleanup(bo);", """   mt6985_bo_untrack(container_of(bo->dev, struct kbase_kmod_dev, base), kbase_bo);
   pan_kmod_bo_cleanup(bo);"""))
    s = function(s, "kbase_kmod_dev_destroy", lambda b: once(b,
        "   pan_kmod_dev_cleanup(dev);",
        '   mt6985_bo_report(kbase_dev, "before context destroy");\n   pan_kmod_dev_cleanup(dev);'))
    s = once(s, 'mesa_logi("kbase_kmod_bo_alloc_dmabuf: succeeded for',
        'mesa_log(MESA_LOG_DEBUG, MESA_LOG_TAG, "kbase_kmod_bo_alloc_dmabuf: succeeded for')
    s = once(s, 'mesa_logi("kbase: import flags=',
        'mesa_log(MESA_LOG_DEBUG, MESA_LOG_TAG, "kbase: import flags=')
    # This is the same context-error latch already used for queue loss.
    s = function(s, "kbase_kmod_vm_query_state", lambda b: once(b,
        "   return PAN_KMOD_VM_USABLE;", """   if (kbase_kmod_csf_has_error(vm->dev))
      return PAN_KMOD_VM_FAULTY;
   return PAN_KMOD_VM_USABLE;"""))
    return s


# Sixth batch: checked compute and descriptor extents, and fail-closed
# precompiled dispatch. Keep the existing pool offset ABI and cache policy.
def mempool_bounds(s):
    s = once(s, '#include "panvk_mempool.h"', '#include "panvk_mempool.h"\n#include "mt6985_memory_policy.h"')
    s = once(s, """   size_t bo_sz = ALIGN_POT(MAX2(pool->base.slab_size, sz),
                            panvk_get_gpu_page_size(pool->dev));""", """   size_t page = panvk_get_gpu_page_size(pool->dev);
   size_t requested = MAX2(pool->base.slab_size, sz);
   if (!page || (page & (page - 1)) || requested > SIZE_MAX - (page - 1)) {
      errno = EINVAL;
      return NULL;
   }
   size_t bo_sz = ALIGN_POT(requested, page);""")
    s = once(s, """   assert(info.alignment == util_next_power_of_two(info.alignment));""", """   /* RC3 panvk_priv_mem.offset and transient_offset are unsigned.
    * Reject unrepresentable ranges before allocation, not after wrapping. */
   if (!info.size || info.size > UINT32_MAX || !info.alignment ||
       (info.alignment & (info.alignment - 1))) {
      errno = EINVAL;
      return (struct panvk_priv_mem){0};
   }""")
    s = once(s, """   unsigned offset = ALIGN_POT(pool->transient_offset, info.alignment);

   /* If we don't fit, allocate a new backing */
   if (unlikely(bo == NULL || offset + info.size > pan_kmod_bo_size(bo->bo))) {""", """   uint32_t offset = 0;

   /* If we don't fit, allocate a new backing; all arithmetic checked. */
   if (unlikely(bo == NULL ||
                !mt6985_pool_place(pool->transient_offset, info.size,
                                   info.alignment, pan_kmod_bo_size(bo->bo),
                                   &offset))) {""")
    return s

def compute_bounds(s):
    s = once(s, '#include "pan_desc.h"', '#include "pan_desc.h"\n#include "mt6985_memory_policy.h"')
    s = once(s, """      tlsinfo.wls.instances = pan_calc_wls_instances(
         &cs->cs.local_size, &phys_dev->kmod.dev->props, indirect ? NULL : dim);

      unsigned wls_total_size = pan_calc_total_wls_size(
         tlsinfo.wls.size, tlsinfo.wls.instances, core_id_range);""", """      /* Get the existing hardware cap without multiplying dispatch dims. */
      unsigned cap = pan_calc_wls_instances(
         &cs->cs.local_size, &phys_dev->kmod.dev->props, NULL);
      tlsinfo.wls.instances = indirect ? cap :
         mt6985_wls_instances(dim->x, dim->y, dim->z, cap);

      uint32_t wls_total_size;
      if (!mt6985_wls_span(tlsinfo.wls.size, tlsinfo.wls.instances,
                           core_id_range, &wls_total_size)) {
         vk_command_buffer_set_error(&cmdbuf->vk, VK_ERROR_OUT_OF_DEVICE_MEMORY);
         return 0;
      }""")
    return s

def precomp_bounds(s):
    s = once(s, "   assert(shader);", """   if (!shader) {
      vk_command_buffer_set_error(&cmdbuf->vk, VK_ERROR_OUT_OF_DEVICE_MEMORY);
      return;
   }
   if (data_size > UINT32_MAX - BIFROST_PRECOMPILED_KERNEL_SYSVALS_SIZE) {
      vk_command_buffer_set_error(&cmdbuf->vk, VK_ERROR_OUT_OF_HOST_MEMORY);
      return;
   }""")
    s = once(s, "   assert(push_uniforms.gpu);", """   if (!push_uniforms.gpu || !push_uniforms.cpu) {
      vk_command_buffer_set_error(&cmdbuf->vk, VK_ERROR_OUT_OF_DEVICE_MEMORY);
      return;
   }""")
    return once(s, "   assert(tsd);", """   if (!tsd)
      return; /* cmd_dispatch_prepare_tls already marks recording failure. */""")

def push_storage(s):
    # Vulkan counts logical descriptors. A combined image sampler needs
    # independent texture and sampler slots (up to three planes each).
    s = once(s, "struct panvk_push_set {", """#define MT6985_PUSH_SLOTS (6u * MAX_PUSH_DESCS)
struct panvk_push_set {""")
    return once(s, "descs[MAX_PUSH_DESCS];", "descs[MT6985_PUSH_SLOTS];")


def push_commands(s):
    if "MT6985_PUSH_SLOTS" in s:
        raise ValueError("push command guard already present")
    for cmd, args in (("cmd", "desc, info->set"), ("cmdbuf", "desc_state, set")):
        anchor = ("   struct panvk_descriptor_set *push_set =\n"
                  f"      cmd_get_push_desc_set(&{cmd}->vk, {args});")
        s = once(s, anchor, """   if (unlikely(set_layout->desc_count > MT6985_PUSH_SLOTS)) {
      vk_command_buffer_set_error(&COMMAND->vk, VK_ERROR_OUT_OF_HOST_MEMORY);
      return;
   }
   if (unlikely(set_layout->desc_count > MAX_PUSH_DESCS)) {
      static unsigned reported;
      if (!__atomic_exchange_n(&reported, 1, __ATOMIC_RELAXED))
         mesa_logi("MT6985 V14.8 expanded push PATH slots=%u",
                   (unsigned)set_layout->desc_count);
   }
""".replace("COMMAND", cmd).replace("PATH", "direct" if cmd == "cmd" else "template") + anchor)
    return '#include "util/log.h"\n' + s


# The RC3 CPU push object is command-buffer-owned. Separate internal
# set 0 from the application's set without copying a variable-length array.
META_HELPERS = """
static void
mt6985_meta_enter(struct panvk_descriptor_state *state,
                  struct mt6985_meta_saved *saved)
{
   saved->bound = state->sets[0];
   saved->push = state->push_sets[0];
   saved->dirty = BITSET_TEST(state->dirty_push_sets, 0);
   state->sets[0] = NULL;
   state->push_sets[0] = state->mt_meta_spare;
   state->mt_meta_spare = NULL;
   BITSET_CLEAR(state->dirty_push_sets, 0);
}

static void
mt6985_meta_leave(struct panvk_descriptor_state *state,
                  const struct mt6985_meta_saved *saved)
{
   /* Allocation and reset still use cmdbuf->push_sets. No object escapes
    * to another command buffer. Nested spare objects remain pool-owned. */
   if (state->push_sets[0])
      state->mt_meta_spare = state->push_sets[0];
   state->sets[0] = saved->bound;
   state->push_sets[0] = saved->push;
   if (saved->dirty)
      BITSET_SET(state->dirty_push_sets, 0);
   else
      BITSET_CLEAR(state->dirty_push_sets, 0);
}
"""


def meta_state_header(s):
    return once(s, "   struct panvk_descriptor_set *push_sets[MAX_SETS];",
                """   struct panvk_descriptor_set *push_sets[MAX_SETS];
   struct panvk_descriptor_set *mt_meta_spare;""")


def meta_context_header(s):
    old = """   const struct panvk_descriptor_set *set0;
   struct {
      struct panvk_opaque_desc desc_storage[MAX_PUSH_DESCS];
      uint64_t descs_dev_addr;
      uint32_t desc_count;
      bool dirty;
   } push_set0;"""
    if s.count(old) != 2:
        raise ValueError("unexpected graphics/compute meta context")
    s = s.replace(old, "   struct mt6985_meta_saved mt_saved;")
    return once(s, "struct panvk_cmd_meta_compute_save_ctx {", """struct mt6985_meta_saved {
   const struct panvk_descriptor_set *bound;
   struct panvk_descriptor_set *push;
   bool dirty;
};

struct panvk_cmd_meta_compute_save_ctx {""")


def meta_isolation(s):
    for stage in ("compute", "gfx"):
        state = "cmdbuf->state." + stage + ".desc_state"
        decl = "   struct panvk_descriptor_set *push_set0 =\n      " + state + ".push_sets[0];\n"
        def enter(b):
            start = b.index("   const struct panvk_descriptor_set *set0 =")
            end = b.index("   save_ctx->push_constants =", start)
            old = b[start:end]
            if decl not in old or "memcpy(save_ctx->push_set0.desc_storage," not in old:
                raise ValueError("unexpected meta save")
            return b[:start] + f"""   mt6985_meta_enter(&{state}, &save_ctx->mt_saved);
   if (save_ctx->mt_saved.push && save_ctx->mt_saved.bound == save_ctx->mt_saved.push) {{
      static unsigned observed;
      unsigned slots = save_ctx->mt_saved.push->desc_count;
      unsigned bit = slots > MAX_PUSH_DESCS ? 2u : 1u;
      if (!(__atomic_load_n(&observed, __ATOMIC_RELAXED) & bit) &&
          !(__atomic_fetch_or(&observed, bit, __ATOMIC_RELAXED) & bit))
         mesa_logi("MT6985 V14.8 meta {stage} push slots=%u dirty=%u",
                   slots, (unsigned)save_ctx->mt_saved.dirty);
   }}

""" + b[end:]
        def leave(b):
            b = once(b, decl, "")
            start = b.index("   " + state + ".sets[0] = save_ctx->set0;")
            end = b.index("   cmdbuf->state.push_constants =", start)
            if "memcpy(push_set0->descs.host," not in b[start:end]:
                raise ValueError("unexpected meta restore")
            return b[:start] + f"   mt6985_meta_leave(&{state}, &save_ctx->mt_saved);\n\n" + b[end:]
        s = function(s, "meta_" + stage + "_start", enter)
        s = function(s, "meta_" + stage + "_end", leave)
    return once(s, "static void\nmeta_compute_start(", '#include "util/log.h"\n' + META_HELPERS + "\nstatic void\nmeta_compute_start(")


def descriptor_bounds(s):
    s = once(s, '#include "panvk_device.h"', '#include "panvk_device.h"\n#include "mt6985_memory_policy.h"')
    # Calculate before creating the host object, so invalid requests cannot
    # leave a partially initialized pool to destroy.
    begin = s.index("   uint32_t desc_count = 0;", s.index("panvk_per_arch(CreateDescriptorPool)("))
    end = s.index("   /* initialize to all ones", begin)
    block = s[begin:end]
    block = once(block, "uint32_t desc_count = 0;", "uint64_t desc_count = 0;")
    block = once(block, """         desc_count += panvk_get_desc_stride(&layout) *
                       pCreateInfo->pPoolSizes[i].descriptorCount;""", """         if (!mt6985_desc_add(&desc_count, panvk_get_desc_stride(&layout),
                              pCreateInfo->pPoolSizes[i].descriptorCount,
                              PANVK_DESCRIPTOR_SIZE))
            return panvk_error(device, VK_ERROR_OUT_OF_DEVICE_MEMORY);""")
    block += """   if (desc_count && !mt6985_desc_add(&desc_count, 1, pCreateInfo->maxSets,
                                     PANVK_DESCRIPTOR_SIZE))
      return panvk_error(device, VK_ERROR_OUT_OF_DEVICE_MEMORY);

"""
    s = s[:begin] + s[end:]
    i = s.index("   VK_MULTIALLOC(ma);", s.index("panvk_per_arch(CreateDescriptorPool)("))
    s = s[:i] + block + s[i:]
    s = once(s, """      /* adjust desc_count to account for 1 dummy sampler per descriptor set */
      desc_count += pool->max_sets;

      uint64_t pool_size = desc_count * PANVK_DESCRIPTOR_SIZE;""", """      /* Dummy sampler slots included in the checked count above. */
      uint64_t pool_size = desc_count * PANVK_DESCRIPTOR_SIZE;""")
    return s



# Seventh batch: bounded draw progress and checked fan index calculation.
# Keep GPU chunk hand-off, primitive topology and upstream ABI layout.
def geometry_kernel(s):
    s = once(s, '#include "compiler/libcl/libcl.h"',
             '#include "compiler/libcl/libcl.h"\n#include "mt6985_geometry_policy.h"')
    s = once(s, """         next = i + step;
         prims = u_decomposed_prims_for_vertices(prim, n_verts);
         done = next + overlap >= verts;""", """         next = mt6985_draw_advance(i, step, verts);
         prims = u_decomposed_prims_for_vertices(prim, n_verts);
         done = overlap >= verts - next;""")
    # Fan kernel is a generated libpan entry point: both source and
    # caller are updated, and the normal Mesa build regenerates the ABI.
    s = once(s, "uint32_t hub, uint32_t first, uint32_t count)",
             "uint32_t hub, uint64_t first, uint32_t count)")
    s = once(s, "   uint32_t v = j ? first + j - 1 : hub;",
             "   uint64_t v = mt6985_fan_index(first, hub, j);")
    s = once(s, """      uintptr_t addr = (uintptr_t)(index_buffer + (uint64_t)v * index_size);

      if (v >= index_count_el)
         v = 0;
      else if (index_size == 4)
         v = *(global uint32_t *)addr;
      else if (index_size == 2)
         v = *(global uint16_t *)addr;
      else
         v = *(global uint8_t *)addr;""", """      if (v >= index_count_el || (index_size != 1 && index_size != 2 &&
                                   index_size != 4)) {
         v = 0;
      } else {
         uintptr_t addr = (uintptr_t)(index_buffer + v * index_size);
         if (index_size == 4)
            v = *(global uint32_t *)addr;
         else if (index_size == 2)
            v = *(global uint16_t *)addr;
         else
            v = *(global uint8_t *)addr;
      }""")
    return s

def geometry_draw(s):
    s = once(s, '#include "panvk_cmd_draw.h"',
             '#include "panvk_cmd_draw.h"\n#include "mt6985_geometry_policy.h"')
    # The final CPU chunk must not wrap on adding a full step.
    s = once(s, "for (uint32_t i = 0; i < draw->instance.count; i += step)",
             "for (uint32_t i = 0; i < draw->instance.count;\n           i = mt6985_draw_advance(i, step, draw->instance.count))")
    s = once(s, "for (uint32_t i = 0; i + overlap < draw->vertex.count; i += step)",
             """for (uint32_t i = 0;
           i < draw->vertex.count && overlap < draw->vertex.count - i;
           i = mt6985_draw_advance(i, step, draw->vertex.count))""")
    s = once(s, "for (uint32_t s = 1; s + 1 < draw->vertex.count; s += win - 1)",
             """for (uint32_t s = 1;
           s < draw->vertex.count && draw->vertex.count - s > 1;
           s = mt6985_draw_advance(s, win - 1, draw->vertex.count))""")
    s = once(s, "(isz ? draw->index.offset : 0) + s,",
             "(uint64_t)(isz ? draw->index.offset : 0) + s,")
    s = once(s, """   const uint32_t win = max_verts - 1;
   struct panvk_draw_info chunk = *draw;""", """   if (max_verts < 3) {
      vk_command_buffer_set_error(&cmdbuf->vk, VK_ERROR_OUT_OF_DEVICE_MEMORY);
      return true;
   }
   const uint32_t win = max_verts - 1;
   struct panvk_draw_info chunk = *draw;""")
    # Never emit arena-relative addresses if allocation was not available.
    s = once(s, """   uint64_t arena = panvk_priv_mem_dev_addr(dev->gpu_prerast_arena);
   uint64_t records = arena + PANVK_GPU_PRERAST_RECORD_OFFSET;""", """   uint64_t arena = panvk_priv_mem_dev_addr(dev->gpu_prerast_arena);
   if (!arena) {
      vk_command_buffer_set_error(&cmdbuf->vk, VK_ERROR_OUT_OF_DEVICE_MEMORY);
      return true;
   }
   uint64_t records = arena + PANVK_GPU_PRERAST_RECORD_OFFSET;""")
    s = once(s, """   const uint64_t arena = panvk_priv_mem_dev_addr(dev->gpu_prerast_arena);

   struct pan_ptr cd =""", """   const uint64_t arena = panvk_priv_mem_dev_addr(dev->gpu_prerast_arena);
   if (!arena || !gpu_prerast_max_verts(cmdbuf)) {
      vk_command_buffer_set_error(&cmdbuf->vk, VK_ERROR_OUT_OF_DEVICE_MEMORY);
      return;
   }

   struct pan_ptr cd =""")
    s = once(s, "   if (!cd.gpu || (!indirect && !direct.gpu)) {",
             "   if (!cd.gpu || !cd.cpu || (!indirect && (!direct.gpu || !direct.cpu))) {")
    # panvk_priv_mem_dev_addr dereferences backing; validate allocation first.
    s = once(s, """   uint64_t arena = panvk_priv_mem_dev_addr(dev->gpu_prerast_arena);
   if (!arena) {""", """   if (!panvk_priv_mem_check_alloc(dev->gpu_prerast_arena)) {
      vk_command_buffer_set_error(&cmdbuf->vk, VK_ERROR_OUT_OF_DEVICE_MEMORY);
      return true;
   }
   uint64_t arena = panvk_priv_mem_dev_addr(dev->gpu_prerast_arena);
   if (!arena) {""")
    s = once(s, """   const uint64_t arena = panvk_priv_mem_dev_addr(dev->gpu_prerast_arena);
   if (!arena || !gpu_prerast_max_verts(cmdbuf)) {""", """   if (!panvk_priv_mem_check_alloc(dev->gpu_prerast_arena)) {
      vk_command_buffer_set_error(&cmdbuf->vk, VK_ERROR_OUT_OF_DEVICE_MEMORY);
      return;
   }
   const uint64_t arena = panvk_priv_mem_dev_addr(dev->gpu_prerast_arena);
   if (!arena || !gpu_prerast_max_verts(cmdbuf)) {""")
    return s



# Eighth batch: verify BC decoder push-constant extents. Keep compact
# formats, AFRC choice, SPIR-V, and raw/shadow memory ownership unchanged.
def bc_bounds(s):
    s = once(s, '#include "panvk_cmd_precomp.h"',
             '#include "panvk_cmd_precomp.h"\n#include "mt6985_memory_policy.h"')
    s = once(s, """struct bc_decode_src {
   uint64_t addr;
   uint32_t row_B;
   uint32_t slice_B;
};""", """struct bc_decode_src {
   uint64_t addr;
   uint64_t row_B;
   uint64_t slice_B;
   uint64_t available_B;
};""")
    # Two distinct decoder paths share the same clipped XY calculation.
    old_gfx = """   const uint32_t x0 = offset.x & ~3, y0 = offset.y & ~3;
   const uint32_t w = MIN2(extent.width + (offset.x - x0), mip.width - x0);
   const uint32_t h = MIN2(extent.height + (offset.y - y0), mip.height - y0);
   const uint32_t layers = vk_image_subresource_layer_count(&img->vk, subres);"""
    new_gfx = """   uint32_t x0, y0, w, h;
   if (!mt6985_bc_axis(offset.x, extent.width, mip.width, &x0, &w) ||
       !mt6985_bc_axis(offset.y, extent.height, mip.height, &y0, &h) ||
       subres->baseArrayLayer >= img->vk.array_layers) {
      vk_command_buffer_set_error(&cmdbuf->vk, VK_ERROR_UNKNOWN);
      return;
   }
   const uint32_t layers = vk_image_subresource_layer_count(&img->vk, subres);
   uint64_t span;
   if (layers > img->vk.array_layers - subres->baseArrayLayer ||
       !mt6985_bc_span(src->row_B, src->slice_B, (h + 3) / 4, layers,
                        ((uint64_t)w + 3) / 4 *
                           vk_format_get_blocksize(img->vk.format), &span) ||
       !src->addr || span > src->available_B ||
       span - 1 > UINT64_MAX - src->addr) {
      vk_command_buffer_set_error(&cmdbuf->vk, VK_ERROR_OUT_OF_DEVICE_MEMORY);
      return;
   }"""
    s = once(s, old_gfx, new_gfx)
    old_compute = """   const uint32_t x0 = offset.x & ~3, y0 = offset.y & ~3;
   const uint32_t z0 = is_3d ? offset.z : subres->baseArrayLayer;
   const uint32_t w = MIN2(extent.width + (offset.x - x0), mip.width - x0);
   const uint32_t h = MIN2(extent.height + (offset.y - y0), mip.height - y0);"""
    new_compute = """   uint32_t x0, y0, w, h;
   if (!mt6985_bc_axis(offset.x, extent.width, mip.width, &x0, &w) ||
       !mt6985_bc_axis(offset.y, extent.height, mip.height, &y0, &h) ||
       (is_3d && offset.z < 0)) {
      vk_command_buffer_set_error(&cmdbuf->vk, VK_ERROR_UNKNOWN);
      return;
   }
   const uint32_t z0 = is_3d ? (uint32_t)offset.z : subres->baseArrayLayer;
   const uint32_t max_z = is_3d ? mip.depth : img->vk.array_layers;
   if (z0 >= max_z) {
      vk_command_buffer_set_error(&cmdbuf->vk, VK_ERROR_UNKNOWN);
      return;
   }"""
    s = once(s, old_compute, new_compute)
    s = once(s, """   if (!w || !h || !d)
      return;

   const uint64_t src =""", """   uint64_t src_span, dst_span;
   if (d > max_z - z0 ||
       !mt6985_bc_span(ss->tiled_or_linear.row_stride_B, src_z_B,
                        (h + 3) / 4, d, ((uint64_t)w + 3) / 4 * blk_B,
                        &src_span) ||
       !mt6985_bc_span(ds->tiled_or_linear.row_stride_B, dst_z_B,
                        h, d, (uint64_t)w * texel_B, &dst_span)) {
      vk_command_buffer_set_error(&cmdbuf->vk, VK_ERROR_OUT_OF_DEVICE_MEMORY);
      return;
   }

   const uint64_t src =""")
    s = once(s, """   const struct panvk_bc_decode_push push = {
      .src = {(uint32_t)src, (uint32_t)(src >> 32)},
      .dst = {(uint32_t)dst, (uint32_t)(dst >> 32)},""", """   if (!src || !dst || src_span - 1 > UINT64_MAX - src ||
       dst_span - 1 > UINT64_MAX - dst) {
      vk_command_buffer_set_error(&cmdbuf->vk, VK_ERROR_OUT_OF_DEVICE_MEMORY);
      return;
   }

   const struct panvk_bc_decode_push push = {
      .src = {(uint32_t)src, (uint32_t)(src >> 32)},
      .dst = {(uint32_t)dst, (uint32_t)(dst >> 32)},""")
    s = once(s, """         const uint32_t row_B = DIV_ROUND_UP(row_px, 4) * blk_B;
         const struct bc_decode_src src = {
            .addr = r->addressRange.address,
            .row_B = row_B,
            .slice_B = DIV_ROUND_UP(col_px, 4) * row_B,
         };""", """         uint64_t row_B, slice_B;
         if (!mt6985_bc_pitch(row_px, col_px, blk_B, &row_B, &slice_B)) {
            vk_command_buffer_set_error(&cmdbuf->vk, VK_ERROR_OUT_OF_DEVICE_MEMORY);
            break;
         }
         const struct bc_decode_src src = {
            .addr = r->addressRange.address,
            .row_B = row_B,
            .slice_B = slice_B,
            .available_B = r->addressRange.size,
         };""")
    s = once(s, """   const uint64_t src = img->planes[0].plane.base + ss->offset_B +
                        z0 * src_z_B +
                        (y0 / 4) * ss->tiled_or_linear.row_stride_B +
                        (x0 / 4) * blk_B;
   const uint64_t dst = img->bc_decoded.plane.base + ds->offset_B +
                        z0 * dst_z_B +
                        y0 * ds->tiled_or_linear.row_stride_B + x0 * texel_B;""", """   uint64_t src, dst, src_available, dst_available;
   if (!mt6985_bc_plane_address(img->planes[0].plane.base,
                                sl->slices[0].offset_B, ss->offset_B,
                                sl->data_size_B, z0, src_z_B, y0 / 4,
                                ss->tiled_or_linear.row_stride_B, x0 / 4,
                                blk_B, &src, &src_available) ||
       !mt6985_bc_plane_address(img->bc_decoded.plane.base,
                                dl->slices[0].offset_B, ds->offset_B,
                                dl->data_size_B, z0, dst_z_B, y0,
                                ds->tiled_or_linear.row_stride_B, x0,
                                texel_B, &dst, &dst_available) ||
       src_span > src_available || dst_span > dst_available) {
      vk_command_buffer_set_error(&cmdbuf->vk, VK_ERROR_OUT_OF_DEVICE_MEMORY);
      return;
   }""")
    s = once(s, """   return (struct bc_decode_src){
      .addr = img->planes[0].plane.base + sl->offset_B +
              subres->baseArrayLayer * l->array_stride_B +
              (offset.y / 4) * sl->tiled_or_linear.row_stride_B +
              (offset.x / 4) * blk_B,
      .row_B = sl->tiled_or_linear.row_stride_B,
      .slice_B = l->array_stride_B,
   };""", """   struct bc_decode_src src = {
      .row_B = sl->tiled_or_linear.row_stride_B,
      .slice_B = l->array_stride_B,
   };
   if (offset.x < 0 || offset.y < 0 ||
       !mt6985_bc_plane_address(img->planes[0].plane.base,
                                l->slices[0].offset_B, sl->offset_B,
                                l->data_size_B, subres->baseArrayLayer,
                                l->array_stride_B, offset.y / 4,
                                src.row_B, offset.x / 4, blk_B,
                                &src.addr, &src.available_B))
      return (struct bc_decode_src){0};
   return src;""")
    return s



def bc_bind_bounds(s):
    s = once(s, '#include "panvk_device.h"',
             '#include "panvk_device.h"\n#include "mt6985_memory_policy.h"')
    # Use the same fallback in both layout estimation and shadow creation.
    s = once(s, 'const unsigned cu = debug_get_num_option("PANVK_BC_AFRC", bc12 ? 24 : 32);',
             '''const unsigned requested_cu = debug_get_num_option("PANVK_BC_AFRC", bc12 ? 24 : 32);
   const unsigned cu = 0;
   static unsigned candidates;
   if ((requested_cu == 16 || requested_cu == 24 || requested_cu == 32) &&
       image->bc_format == VK_FORMAT_R8G8B8A8_UNORM &&
       !(image->vk.create_flags & VK_IMAGE_CREATE_CUBE_COMPATIBLE_BIT) &&
       pan_query_afrc(&phys_dev->kmod.dev->props)) {
      unsigned n = __atomic_add_fetch(&candidates, 1, __ATOMIC_RELAXED);
      if (n <= 8 || !(n & (n - 1)))
         mesa_logi("MT6985 V14.1 BC layout call=%u fmt=%u requestedCU=%u effectiveCU=0",
                   n, (unsigned)image->vk.format, requested_cu);
   }''')
    s = once(s, '#include "mt6985_memory_policy.h"',
             '#include "mt6985_memory_policy.h"\n#include "util/log.h"')
    # All checks run before either plane is bound or CRC memory initialized.
    # BC emulation allocates its raw and decoded planes in one BO.
    s = once(s, """   assert(mem);
   if (is_disjoint(image)) {""", """   if (!mem || !mem->bo)
      return VK_ERROR_OUT_OF_DEVICE_MEMORY;
   if (image->bc_emul) {
      const struct pan_image_layout *raw = &image->planes[0].plane.layout;
      const struct pan_image_layout *dec = &image->bc_decoded.plane.layout;
      uint64_t total;
      /* RC3 patch 150 uses a separate bc_decoded_offset for gfx shadows.
       * Its layout starts at zero; compare both planes in the parent
       * allocation's coordinate system, not in their local layouts. */
      if (is_disjoint(image) || image->plane_count != 1 ||
          !mt6985_bc_binding_extent(raw->slices[0].offset_B, raw->data_size_B,
                                   image->bc_decoded_offset,
                                   dec->slices[0].offset_B, dec->data_size_B,
                                   &total) ||
          !mt6985_bound_range(mem->addr.dev, pan_kmod_bo_size(mem->bo),
                               offset, total))
         return panvk_errorf(dev, VK_ERROR_OUT_OF_DEVICE_MEMORY,
                             "MT6985 V13.1: BC binding rejected: gfx=%u raw=%llu+%llu decoded=%llu+%llu+%llu offset=%llu BO=%llu",
                             (unsigned)image->bc_gfx,
                             (unsigned long long)raw->slices[0].offset_B,
                             (unsigned long long)raw->data_size_B,
                             (unsigned long long)image->bc_decoded_offset,
                             (unsigned long long)dec->slices[0].offset_B,
                             (unsigned long long)dec->data_size_B,
                             (unsigned long long)offset,
                             (unsigned long long)pan_kmod_bo_size(mem->bo));
      static unsigned accepted;
      unsigned n = __atomic_add_fetch(&accepted, 1, __ATOMIC_RELAXED);
      if (n <= 8 || !(n & (n - 1)))
         mesa_logi("MT6985 V14.1 BC checked=%u gfx=%u fmt=%u levels=%u layers=%u bytes=%llu",
                   n, (unsigned)image->bc_gfx, (unsigned)image->vk.format,
                   (unsigned)image->vk.mip_levels, (unsigned)image->vk.array_layers,
                   (unsigned long long)total);
   }
   if (is_disjoint(image)) {""")
    return s



def cache_sync_common(s):
    s = once(s, '#include "pan_kmod_backend.h"',
             '#include "pan_kmod_backend.h"\n#include "mt6985_memory_policy.h"')
    s = once(s, """   /* This can be racy, but that's fine, because we expect a future call to
    * pan_kmod_flush_bo_map_syncs() if new ops are being added while we check
    * this value.
    */
   if (!util_dynarray_num_elements(&dev->pending_bo_syncs.array,
                                   struct pan_kmod_deferred_bo_sync))
      return;

   simple_mtx_lock(&dev->pending_bo_syncs.lock);
   pan_kmod_flush_bo_map_syncs_locked(dev);
   simple_mtx_unlock(&dev->pending_bo_syncs.lock);""", """   /* Read the dynamic array only under its owning mutex. */
   simple_mtx_lock(&dev->pending_bo_syncs.lock);
   if (util_dynarray_num_elements(&dev->pending_bo_syncs.array,
                                  struct pan_kmod_deferred_bo_sync))
      pan_kmod_flush_bo_map_syncs_locked(dev);
   simple_mtx_unlock(&dev->pending_bo_syncs.lock);""")
    s = once(s, """   /* If we have userspace cache flushing ops, use them instead of trapping
    * through to the kernel.
    */""", """   if (!range)
      return;
   if (bo_offset >= bo->size || range > bo->size - bo_offset) {
      mesa_loge("MT6985 V13: invalid BO cache sync range");
      return;
   }

   /* If we have userspace cache flushing ops, use them instead of trapping
    * through to the kernel.
    */""")
    s = once(s, """   uint64_t start = bo_offset & ~(granularity - 1);
   uint64_t end = ALIGN_POT(bo_offset + range, granularity);""", """   uint64_t start, end;
   if (!mt6985_cache_range(bo->size, bo_offset, range, granularity,
                            &start, &end)) {
      mesa_loge("MT6985 V13: invalid aligned cache sync range");
      simple_mtx_unlock(&dev->pending_bo_syncs.lock);
      return;
   }""")
    s = once(s, """   util_dynarray_foreach(&dev->pending_bo_syncs.array,
                         struct pan_kmod_deferred_bo_sync, sync) {
      uint64_t sync_end = sync->start + sync->size;

      if (sync->bo == bo && sync->type == type &&""", """   /* Do not merge a later operation into an earlier one across an
    * intervening opposite operation (flush versus invalidate). Limit
    * coalescing to the last entry: preserves global ordering and O(1)
    * enqueue, rather than scanning thousands of pending entries. */
   unsigned count = util_dynarray_num_elements(&dev->pending_bo_syncs.array,
                                               struct pan_kmod_deferred_bo_sync);
   if (count) {
      struct pan_kmod_deferred_bo_sync *sync =
         util_dynarray_element(&dev->pending_bo_syncs.array,
                               struct pan_kmod_deferred_bo_sync, count - 1);
      uint64_t sync_end = sync->start + sync->size;

      if (sync->bo == bo && sync->type == type &&""")
    return s

def cache_sync_cleanup(s):
    return once(s, """   if (bo->has_pending_deferred_syncs) {
      struct pan_kmod_dev *dev = bo->dev;

      simple_mtx_lock(&dev->pending_bo_syncs.lock);
      pan_kmod_flush_bo_map_syncs_locked(dev);
      simple_mtx_unlock(&dev->pending_bo_syncs.lock);
   }""", """   struct pan_kmod_dev *dev = bo->dev;

   /* The flag is written/cleared under this mutex. Keep the BO alive
    * through the deferred sync and only then allow backend unmapping. */
   simple_mtx_lock(&dev->pending_bo_syncs.lock);
   if (bo->has_pending_deferred_syncs)
      pan_kmod_flush_bo_map_syncs_locked(dev);
   simple_mtx_unlock(&dev->pending_bo_syncs.lock);""")



def kbase_sync_failure(s):
    def edit(b):
        b = once(b, """   util_dynarray_foreach(&dev->pending_bo_syncs.array,""", """   struct kbase_kmod_dev *kd =
      container_of(dev, struct kbase_kmod_dev, base);
   util_dynarray_foreach(&dev->pending_bo_syncs.array,""")
        b = once(b, """      struct kbase_ioctl_mem_sync req = {""", """      /* Never form a user address outside the cached CPU mapping. */
      if (!kbase_bo->cpu_ptr ||
          sync->start >= sync->bo->size ||
          !sync->size || sync->size > sync->bo->size - sync->start ||
          sync->start > UINTPTR_MAX - (uintptr_t)kbase_bo->cpu_ptr ||
          sync->size - 1 > UINTPTR_MAX -
             (uintptr_t)kbase_bo->cpu_ptr - sync->start) {
         mesa_loge("MT6985 V13: invalid Kbase MEM_SYNC mapping");
         if (kd->is_csf)
            p_atomic_set(&kd->csf_error, true);
         return -1;
      }
      struct kbase_ioctl_mem_sync req = {""")
        return once(b, """         mesa_loge("kbase: KBASE_IOCTL_MEM_SYNC failed: %s", strerror(errno));
         return -1;""", """         mesa_loge("kbase: KBASE_IOCTL_MEM_SYNC failed: %s", strerror(errno));
         /* The generic API is void: persist failure until Vulkan observes
          * it. Never silently submit commands after a failed cache clean. */
         if (kd->is_csf)
            p_atomic_set(&kd->csf_error, true);
         return -1;""")
    return function(s, "kbase_kmod_flush_bo_map_syncs", edit)

def sync_failure_common(s):
    return once(s, """   ASSERTED int ret = dev->ops->flush_bo_map_syncs(dev);
   assert(!ret);""", """   int ret = dev->ops->flush_bo_map_syncs(dev);
   if (ret)
      mesa_loge("pan_kmod: deferred cache synchronization failed");
   /* The Kbase CSF backend latches errors before returning. Clear the
    * batch even on failure: it contains borrowed BO pointers, including
    * possibly the BO currently being destroyed. Never retain stale refs. */""")

def sync_failure_queue(s):
    def edit(b):
        b = once(b, "   pan_kmod_flush_bo_map_syncs(dev->kmod.dev);", """   if (kbase_kmod_csf_has_error(dev->kmod.dev))
      return vk_queue_set_lost(&queue->vk,
                               "kbase: error before submit cache synchronization");
   pan_kmod_flush_bo_map_syncs(dev->kmod.dev);
   if (kbase_kmod_csf_has_error(dev->kmod.dev))
      return vk_queue_set_lost(&queue->vk,
                               "kbase: failed submit cache synchronization");""")
        return once(b, """      if (!qsubmit->stream_size)
         continue;

      result = kbase_subqueue_emit_job""", """      if (!qsubmit->stream_size)
         continue;
      if (qsubmit->queue_index >= PANVK_SUBQUEUE_COUNT)
         return vk_queue_set_lost(&queue->vk, "kbase: invalid submit queue index");

      result = kbase_subqueue_emit_job""")
    return function(s, "panvk_queue_submit_ioctl_kbase", edit)

def queue_ring_bounds(s):
    s = once(s, '#include "panvk_device_memory.h"',
             '#include "panvk_device_memory.h"\n#include "mt6985_memory_policy.h"')
    def reserve(b):
        b = once(b, """   if (subq->kbase.insert - extract + required <= KBASE_RINGBUF_SIZE)
      return VK_SUCCESS;""", """   int room = mt6985_ring_room(subq->kbase.insert, extract,
                               KBASE_RINGBUF_SIZE, required);
   if (room < 0)
      return vk_queue_set_lost(&queue->vk, "kbase: invalid CS ring cursors");
   if (room > 0)
      return VK_SUCCESS;""")
        return once(b, """   if (subq->kbase.insert - extract + required > KBASE_RINGBUF_SIZE)""",
                    """   room = mt6985_ring_room(subq->kbase.insert, extract,
                            KBASE_RINGBUF_SIZE, required);
   if (room < 0)
      return vk_queue_set_lost(&queue->vk, "kbase: invalid reclaimed CS ring cursors");
   if (!room)""")
    s = function(s, "kbase_subqueue_reserve_ring", reserve)
    def emit(b):
        b = once(b, """   struct panvk_subqueue *subq = &queue->subqueues[subqueue];""",
                 """   if (subqueue >= PANVK_SUBQUEUE_COUNT ||
       !mt6985_cs_extent(stream_addr, stream_size))
      return vk_queue_set_lost(&queue->vk, "kbase: invalid CS stream extent");
   struct panvk_subqueue *subq = &queue->subqueues[subqueue];
   if (!subq->kbase.ringbuf_cpu || !subq->kbase.user_io ||
       subq->kbase.emitted_jobs == UINT64_MAX)
      return vk_queue_set_lost(&queue->vk, "kbase: invalid CS ring backing");""")
        b = once(b, """   assert(entry_size <= KBASE_RING_JOB_MAX_SIZE);""",
                 """   if (!entry_size || entry_size > KBASE_RING_JOB_MAX_SIZE)
      return vk_queue_set_lost(&queue->vk, "kbase: invalid CS entry size");""")
        return once(b, """   uint32_t padded_size = ALIGN_POT(entry_size, 64);""",
                    """   uint32_t padded_size = ALIGN_POT(entry_size, 64);
   if (padded_size > KBASE_RING_JOB_MAX_SIZE ||
       padded_size > KBASE_RINGBUF_SIZE - offset)
      return vk_queue_set_lost(&queue->vk, "kbase: CS entry padding exceeds ring");""")
    return function(s, "kbase_subqueue_emit_job", emit)



def v14_fault_snapshot(s):
    def edit(b):
        return once(b, """   kbase_log_ring_line(subq, subqueue, "extract", extract);""", """   /* The kernel notification can have zero sideband and cell->error=0.
    * Sample the already mapped CS output fault fields even in that case.
    * These are raw register values, not necessarily a valid fault VA. */
   uint32_t cs_fault = *(volatile uint32_t *)(output_page + 0x80);
   uint32_t cs_fault_lo = *(volatile uint32_t *)(output_page + 0x88);
   uint32_t cs_fault_hi = *(volatile uint32_t *)(output_page + 0x8c);
   mesa_loge("MT6985 V14: subqueue %u raw CS_FAULT=0x%08x INFO=0x%08x%08x",
             subqueue, cs_fault, cs_fault_hi, cs_fault_lo);
   /* Capture surrounding cache lines, not merely the last emitted CALL.
    * Limit to four lines; ring_qword wraps safely within the ring. */
   uint64_t line = extract & ~(uint64_t)63;
   if (line >= 64)
      kbase_log_ring_line(subq, subqueue, "extract-prev", line - 64);
   kbase_log_ring_line(subq, subqueue, "extract", extract);
   if (line <= UINT64_MAX - 128) {
      kbase_log_ring_line(subq, subqueue, "extract-next", line + 64);
      kbase_log_ring_line(subq, subqueue, "extract-next2", line + 128);
   }""")
    return function(s, "kbase_log_subqueue_state", edit)



def v14_pool_reuse(s):
    s = function(s, "panvk_pool_alloc_backing", lambda b: once(b, """         list_for_each_entry_safe(struct panvk_priv_bo, pooled_bo,
                                  &pool->big_bo_pool->free_bos, node) {
            const size_t picked_bo_sz = pan_kmod_bo_size(pooled_bo->bo);
            /* check if we have any sufficient match */
            if (picked_bo_sz >= bo_sz) {
               bo = pooled_bo;
               list_del(&bo->node);
               break;
            }
         }""", """         /* Best fit avoids pinning a very large WLS slab to a small
          * request while an adequate smaller cached slab is available. */
         uint64_t best = UINT64_MAX;
         list_for_each_entry(struct panvk_priv_bo, pooled_bo,
                             &pool->big_bo_pool->free_bos, node) {
            uint64_t bytes = pan_kmod_bo_size(pooled_bo->bo);
            if (mt6985_pool_better_fit(bo_sz, bytes, best)) {
               bo = pooled_bo;
               best = bytes;
               if (best == bo_sz)
                  break;
            }
         }
         if (bo)
            list_del(&bo->node);"""))
    return function(s, "panvk_pool_reset", lambda b: once(b,
        "   pool->transient_bo = NULL;",
        "   pool->transient_bo = NULL;\n   pool->transient_offset = 0;"))



# V14 block 3: identify GPU VA lifetime without dereferencing freed objects.
# Use the actual Kbase-assigned VA (not CPU mmap address or a DMA-BUF fd).
# The history records retirement initiation, not successful kernel unmap.
VA_TRACK_HELPER = """static void
mt6985_va_track(struct kbase_kmod_dev *kd, struct kbase_kmod_bo *bo)
{
   simple_mtx_lock(&kd->mt6985_va_lock);
   bo->mt6985_prev = NULL;
   bo->mt6985_next = kd->mt6985_live;
   if (kd->mt6985_live)
      kd->mt6985_live->mt6985_prev = bo;
   kd->mt6985_live = bo;
   simple_mtx_unlock(&kd->mt6985_va_lock);
}

static void
mt6985_va_untrack(struct kbase_kmod_dev *kd, struct kbase_kmod_bo *bo)
{
   simple_mtx_lock(&kd->mt6985_va_lock);
   if (kd->mt6985_hint == bo)
      kd->mt6985_hint = NULL;
   if (bo->mt6985_prev)
      bo->mt6985_prev->mt6985_next = bo->mt6985_next;
   else
      kd->mt6985_live = bo->mt6985_next;
   if (bo->mt6985_next)
      bo->mt6985_next->mt6985_prev = bo->mt6985_prev;
   mt6985_va_retire(&kd->mt6985_retired, bo->gpu_va, bo->base.size);
   bo->mt6985_prev = bo->mt6985_next = NULL;
   simple_mtx_unlock(&kd->mt6985_va_lock);
}

/* 2: fully within tracked live BO; 1: start in live BO, extent exceeds it;
 * -1: recently retiring BO; 0: unknown (e.g. kernel-owned heap or alias).
 * A live match always takes precedence over retired addresses after reuse.
 * Snapshot only scalar metadata while locked; never return a BO pointer. */
static int
mt6985_va_lookup(struct kbase_kmod_dev *kd, uint64_t addr, uint64_t bytes,
                 struct mt6985_va_record *out)
{
   int result = 0;
   simple_mtx_lock(&kd->mt6985_va_lock);
   struct kbase_kmod_bo *hint = kd->mt6985_hint;
   if (hint && mt6985_va_contains(hint->gpu_va, hint->base.size, addr, bytes)) {
      *out = (struct mt6985_va_record){hint->gpu_va, hint->base.size};
      result = 2;
   } else {
      for (struct kbase_kmod_bo *bo = kd->mt6985_live; bo;
           bo = bo->mt6985_next) {
         if (!mt6985_va_contains(bo->gpu_va, bo->base.size, addr, 1))
            continue;
         *out = (struct mt6985_va_record){bo->gpu_va, bo->base.size};
         result = 1;
         if (mt6985_va_contains(bo->gpu_va, bo->base.size, addr, bytes)) {
            kd->mt6985_hint = bo;
            result = 2;
            break;
         }
      }
   }
   if (!result && mt6985_va_recent(&kd->mt6985_retired, addr, out))
      result = -1;
   simple_mtx_unlock(&kd->mt6985_va_lock);
   return result;
}

void
kbase_kmod_mt6985_log_va(struct pan_kmod_dev *dev, const char *why,
                       uint64_t addr, uint64_t bytes)
{
   struct kbase_kmod_dev *kd = container_of(dev, struct kbase_kmod_dev, base);
   if (!kd->is_csf || !addr || !bytes)
      return;
   struct mt6985_va_record r = {0};
   int result = mt6985_va_lookup(kd, addr, bytes, &r);
   mesa_loge("MT6985 V14 VA %s: addr=0x%llx bytes=%llu match=%d base=0x%llx size=%llu (not residency)",
             why, (unsigned long long)addr, (unsigned long long)bytes, result,
             (unsigned long long)r.base, (unsigned long long)r.size);
}

void
kbase_kmod_mt6985_emit_record(struct pan_kmod_dev *dev, uint32_t group,
                              uint32_t sq, uint64_t seq, uint64_t addr,
                              uint32_t bytes, uint32_t flush)
{
   struct kbase_kmod_dev *kd = container_of(dev, struct kbase_kmod_dev, base);
   simple_mtx_lock(&kd->mt6985_va_lock);
   kd->mt_recent[kd->mt_next] = (struct mt6985_emit_record){
      seq, addr, group, sq, bytes, flush
   };
   kd->mt_next = (kd->mt_next + 1) % 64;
   if (kd->mt_count < 64)
      kd->mt_count++;
   simple_mtx_unlock(&kd->mt6985_va_lock);
}

static void
mt6985_dump_recent(struct pan_kmod_dev *dev)
{
   struct kbase_kmod_dev *kd = container_of(dev, struct kbase_kmod_dev, base);
   struct mt6985_emit_record recent[64];
   simple_mtx_lock(&kd->mt6985_va_lock);
   const unsigned count = kd->mt_count;
   for (unsigned i = 0; i < count; ++i)
      recent[i] = kd->mt_recent[(kd->mt_next + 63 - i) % 64];
   simple_mtx_unlock(&kd->mt6985_va_lock);
   for (unsigned i = 0; i < count; ++i) {
      const struct mt6985_emit_record *r = &recent[i];
      struct mt6985_va_record bo = {0};
      int match = mt6985_va_lookup(kd, r->addr, r->bytes, &bo);
      mesa_loge("MT6985 V14.5 emitted age=%u group=%u sq=%u seq=%llu bytes=%u observedFlush=%u match=%d",
                i, r->group, r->sq, (unsigned long long)r->seq, r->bytes, r->flush, match);
   }
}

bool
kbase_kmod_mt6985_validate_stream(struct pan_kmod_dev *dev,
                                 uint64_t addr, uint32_t bytes)
{
   struct kbase_kmod_dev *kd = container_of(dev, struct kbase_kmod_dev, base);
   if (!kd->is_csf)
      return true;
   struct mt6985_va_record r = {0};
   int result = mt6985_va_lookup(kd, addr, bytes, &r);
   if (result == 2)
      return true;
   /* Do not reject unknown/retiring matches: an alias or kernel allocation
    * may not appear in our registry. Only reject a known overrun. */
   static unsigned misses;
   unsigned n = __atomic_add_fetch(&misses, 1, __ATOMIC_RELAXED);
   if (result == 1 || n <= 8 || !(n & (n - 1)))
      mesa_loge("MT6985 V14 CS VA: addr=0x%llx bytes=%u match=%d base=0x%llx size=%llu count=%u",
                (unsigned long long)addr, bytes, result,
                (unsigned long long)r.base, (unsigned long long)r.size, n);
   return result != 1;
}

"""

def v14_va_tracking(s):
    if '#include "mt6985_memory_policy.h"' not in s:
        s = once(s, '#include "pan_kmod_backend.h"',
                 '#include "pan_kmod_backend.h"\n#include "mt6985_memory_policy.h"')
    s = once(s, "   } mt6985_stats;", """   } mt6985_stats;
   simple_mtx_t mt6985_va_lock;
   struct kbase_kmod_bo *mt6985_live, *mt6985_hint;
   struct mt6985_va_history mt6985_retired;
   struct mt6985_emit_record {
      uint64_t seq, addr;
      uint32_t group, sq, bytes, flush;
   } mt_recent[64];
   unsigned mt_next, mt_count;""")
    s = once(s, "   bool mt6985_tracked;", """   bool mt6985_tracked;
   struct kbase_kmod_bo *mt6985_prev, *mt6985_next;""")
    s = once(s, "static void\nmt6985_bo_report(", VA_TRACK_HELPER +
             "static void\nmt6985_bo_report(")
    s = once(s, "   bo->mt6985_tracked = true;", """   bo->mt6985_tracked = true;
   mt6985_va_track(kd, bo);""")
    s = once(s, "   bo->mt6985_tracked = false;", """   mt6985_va_untrack(kd, bo);
   bo->mt6985_tracked = false;""")
    s = once(s, "   simple_mtx_init(&kbase_dev->kcpu.lock, mtx_plain);",
             """   simple_mtx_init(&kbase_dev->kcpu.lock, mtx_plain);
   simple_mtx_init(&kbase_dev->mt6985_va_lock, mtx_plain);
   kbase_dev->mt_next = kbase_dev->mt_count = 0;
   kbase_dev->mt6985_live = kbase_dev->mt6985_hint = NULL;
   memset(&kbase_dev->mt6985_retired, 0, sizeof(kbase_dev->mt6985_retired));""")
    # Failure paths already destroy kcpu.lock after pan_kmod_dev_cleanup.
    # Device destroy is different; keep the registry lock through cleanup.
    old = "      simple_mtx_destroy(&kbase_dev->kcpu.lock);"
    if not s.count(old):
        raise ValueError("Kbase failure cleanup anchor missing")
    s = s.replace(old, old + "\n      simple_mtx_destroy(&kbase_dev->mt6985_va_lock);")
    return function(s, "kbase_kmod_dev_destroy", lambda b: once(b,
        "   pan_kmod_dev_cleanup(dev);",
        "   pan_kmod_dev_cleanup(dev);\n   simple_mtx_destroy(&kbase_dev->mt6985_va_lock);"))

def v14_va_header(s):
    return once(s, "bool kbase_kmod_supports_dmabuf(const struct pan_kmod_dev *dev);",
        """bool kbase_kmod_supports_dmabuf(const struct pan_kmod_dev *dev);
void kbase_kmod_mt6985_emit_record(struct pan_kmod_dev *dev, uint32_t group,
                                  uint32_t sq, uint64_t seq, uint64_t addr,
                                  uint32_t bytes, uint32_t flush);
void kbase_kmod_mt6985_log_va(struct pan_kmod_dev *dev, const char *why,
                            uint64_t addr, uint64_t bytes);
bool kbase_kmod_mt6985_validate_stream(struct pan_kmod_dev *dev,
                                      uint64_t addr, uint32_t bytes);""")

def v14_va_queue(s):
    s = function(s, "kbase_subqueue_emit_job", lambda b: once(b,
        '   if (kbase_kmod_csf_has_error(dev->kmod.dev))\n      return vk_queue_set_lost(&queue->vk,\n                               "kbase: CSF error before ring emission");',
        '''   if (kbase_kmod_csf_has_error(dev->kmod.dev))
      return vk_queue_set_lost(&queue->vk,
                               "kbase: CSF error before ring emission");
   if (!kbase_kmod_mt6985_validate_stream(dev->kmod.dev, stream_addr, stream_size))
      return vk_queue_set_lost(&queue->vk, "kbase: CS stream exceeds live BO");'''))
    s = function(s, "kbase_log_subqueue_state", lambda b: once(b,
        '   /* Capture surrounding cache lines, not merely the last emitted CALL.',
        '''   struct pan_kmod_dev *kmod = to_panvk_device(queue->vk.base.device)->kmod.dev;
   uint64_t candidate = ((uint64_t)cs_fault_hi << 32) | cs_fault_lo;
   if (candidate)
      kbase_kmod_mt6985_log_va(kmod, "raw fault INFO candidate", candidate, 1);
   if (subq->kbase.last_stream_size)
      kbase_kmod_mt6985_log_va(kmod, "last emitted CS (not fault attribution)",
                              subq->kbase.last_stream_addr,
                              subq->kbase.last_stream_size);
   /* Capture surrounding cache lines, not merely the last emitted CALL.'''))
    return function(s, "panvk_queue_submit_ioctl_kbase", lambda b: once(b,
        "   u_foreach_bit(i, touched)\n      kbase_subqueue_publish(queue, i);",
        """   u_foreach_bit(i, touched) {
      if (kbase_kmod_csf_has_error(dev->kmod.dev))
         return vk_queue_set_lost(&queue->vk, "kbase: CSF error before publish");
      kbase_subqueue_publish(queue, i);
   }
   if (kbase_kmod_csf_has_error(dev->kmod.dev))
      return vk_queue_set_lost(&queue->vk, "kbase: CSF error after publish");"""))

def v14_kick_retry(s):
    return function(s, "kbase_kmod_csf_queue_kick", lambda b: once(b,
        '''   if (ioctl(dev->fd, KBASE_IOCTL_CS_QUEUE_KICK, &kick)) {
      mesa_loge("kbase: KBASE_IOCTL_CS_QUEUE_KICK failed: %s",
                strerror(errno));
      return -1;
   }''',
        '''   int ret;
   do {
      ret = ioctl(dev->fd, KBASE_IOCTL_CS_QUEUE_KICK, &kick);
   } while (ret < 0 && errno == EINTR);
   if (ret) {
      int saved = errno;
      struct kbase_kmod_dev *kd = container_of(dev, struct kbase_kmod_dev, base);
      /* Only definitive fd/device failures latch lost state. Other errors
       * retain the existing retry/wait behaviour; no speculative resubmit. */
      if (saved == EIO || saved == ENODEV || saved == ENXIO || saved == EBADF)
         p_atomic_set(&kd->csf_error, true);
      mesa_loge("kbase: KBASE_IOCTL_CS_QUEUE_KICK failed: %s", strerror(saved));
      errno = saved;
      return -1;
   }'''))



# Upstream csf-v11/082 puts the preraster syncs in dedicated event memory.
# Its selector compared addresses even for absent optional arenas and used
# an assertion for membership. Reject a bad arena or sync extent in release
# builds as well, before emitting any GPU memory operation.
def v14_prerast_sync(s):
    s = once(s, '#include "mt6985_geometry_policy.h"',
             '#include "mt6985_geometry_policy.h"\n#include "mt6985_memory_policy.h"')
    s = function(s, "gpu_prerast_arena_sync", lambda b: once(b,
        """   const bool tess =
      arena == panvk_priv_mem_dev_addr(dev->gpu_prerast_tess_arena);

   assert(tess || arena == panvk_priv_mem_dev_addr(dev->gpu_prerast_arena));
   return dev->gpu_prerast_syncs->addr.dev +
          (tess ? offsetof(struct panvk_gpu_prerast_syncs, tess_arena)
                : offsetof(struct panvk_gpu_prerast_syncs, arena));""",
        """   uint64_t draw = 0, tess = 0, address = 0;
   if (panvk_priv_mem_check_alloc(dev->gpu_prerast_arena))
      draw = panvk_priv_mem_dev_addr(dev->gpu_prerast_arena);
   if (panvk_priv_mem_check_alloc(dev->gpu_prerast_tess_arena))
      tess = panvk_priv_mem_dev_addr(dev->gpu_prerast_tess_arena);
   if (!dev->gpu_prerast_syncs ||
       !mt6985_prerast_sync_address(
          arena, draw, tess, dev->gpu_prerast_syncs->addr.dev,
          pan_kmod_bo_size(dev->gpu_prerast_syncs->bo),
          offsetof(struct panvk_gpu_prerast_syncs, arena),
          offsetof(struct panvk_gpu_prerast_syncs, tess_arena),
          sizeof(((struct panvk_gpu_prerast_syncs *)0)->arena),
          sizeof(((struct panvk_gpu_prerast_syncs *)0)->tess_arena),
          &address)) {
      mesa_loge("MT6985 V14: invalid prerast arena/sync extent");
      return 0;
   }
   return address;"""))
    for name in ("gpu_prerast_acquire_arena", "gpu_prerast_release_arena"):
        s = function(s, name, lambda b: once(b,
            "   cs_move64_to(b, addr, gpu_prerast_arena_sync(dev, arena));",
            """   uint64_t sync = gpu_prerast_arena_sync(dev, arena);
   if (!sync) {
      vk_command_buffer_set_error(&cmdbuf->vk, VK_ERROR_OUT_OF_DEVICE_MEMORY);
      return;
   }
   cs_move64_to(b, addr, sync);"""))
    return s

def v14_prerast_backing(s):
    if '#include "mt6985_memory_policy.h"' not in s:
        s = once(s, '#include "panvk_device.h"',
                 '#include "panvk_device.h"\n#include "mt6985_memory_policy.h"')
    return function(s, "alloc_gpu_prerast_arena", lambda b: once(b,
        "   return (struct panvk_priv_mem){.bo = (uintptr_t)bo};",
        """   /* The arena is dedicated and fully committed (patch 100); require
    * its whole requested span to fit its actual BO and 64-bit address. */
   if (!mt6985_bound_range(bo->addr.dev, pan_kmod_bo_size(bo->bo), 0, size)) {
      mesa_loge("MT6985 V14: invalid dedicated prerast BO extent");
      panvk_priv_bo_unref(bo);
      return (struct panvk_priv_mem){0};
   }
   return (struct panvk_priv_mem){.bo = (uintptr_t)bo};"""))



# V14 block 5: identify pending jobs rather than confusing the last
# emitted CALL with the first incomplete submission. Keep only scalar
# metadata in the queue, not references to command buffers or BOs.
def v14_job_header(s):
    s = once(s, "      uint64_t last_stream_addr;", """      uint64_t last_stream_addr;
      struct {
         uint64_t seqno, insert, stream_addr;
         uint32_t stream_size, ring_size;
      } mt6985_jobs[64];""")
    return s

# RC3 007: only the immediate loaded into the FLUSH_CACHE2 operand
# changes. Preserve the observed ID in job history for comparison.
FLUSH_MOV = "      cs_move32_to(&b, val32, flush_id);"
FULL_MOV = "      cs_move32_to(&b, val32, 0); /* MT6985 unconditional CS flush */"

def full_cs_flush(s):
    def edit(b):
        b = once(b, FLUSH_MOV, FULL_MOV)
        start = b.index(FULL_MOV)
        flush = b.index("cs_flush_caches(&b, MALI_CS_FLUSH_MODE_CLEAN_AND_INVALIDATE,", start)
        wait = b.index("cs_wait_slot(&b, SB_ID(IMM_FLUSH));", flush)
        call = b.index("cs_call(&b, addr64, val32);", wait)
        if "MALI_CS_OTHER_FLUSH_MODE_INVALIDATE, val32" not in b[flush:wait] or "stream_size" not in b[wait:call]:
            raise ValueError("unexpected Kbase CS flush sequence")
        return b
    return function(s, "kbase_subqueue_emit_job", edit)

def v14_job_history(s):
    s = function(s, "kbase_subqueue_emit_job", lambda b: once(b,
        "   subq->kbase.emitted_jobs++;",
        """   subq->kbase.emitted_jobs++;
   kbase_kmod_mt6985_emit_record(dev->kmod.dev, subq->kbase.group_handle,
                                 subqueue, subq->kbase.emitted_jobs,
                                 stream_addr, stream_size, flush_id);
   uint32_t history = mt6985_cs_history_index(subq->kbase.emitted_jobs);
   STATIC_ASSERT(ARRAY_SIZE(subq->kbase.mt6985_jobs) == MT6985_CS_HISTORY_COUNT);
   /* Invalidate the slot before reusing it. All scalar accesses use
    * sequentially consistent atomics so a concurrent fault reporter
    * cannot combine metadata from two generations of the same slot. */
   __atomic_store_n(&subq->kbase.mt6985_jobs[history].seqno, 0, __ATOMIC_SEQ_CST);
   __atomic_store_n(&subq->kbase.mt6985_jobs[history].insert, subq->kbase.insert - padded_size, __ATOMIC_SEQ_CST);
   __atomic_store_n(&subq->kbase.mt6985_jobs[history].stream_addr, stream_addr, __ATOMIC_SEQ_CST);
   __atomic_store_n(&subq->kbase.mt6985_jobs[history].stream_size, stream_size, __ATOMIC_SEQ_CST);
   __atomic_store_n(&subq->kbase.mt6985_jobs[history].ring_size, padded_size, __ATOMIC_SEQ_CST);
   __atomic_store_n(&subq->kbase.mt6985_jobs[history].seqno, subq->kbase.emitted_jobs, __ATOMIC_SEQ_CST);"""))
    return function(s, "kbase_log_subqueue_state", lambda b: once(b,
        "   /* Capture surrounding cache lines, not merely the last emitted CALL.",
        """   uint64_t completed = cell->seqno;
   uint64_t emitted = subq->kbase.emitted_jobs;
   uint32_t pending = mt6985_cs_pending_report(completed, emitted);
   for (uint32_t i = 0; i < pending; ++i) {
      uint64_t seq = completed + 1 + i;
      uint32_t index = mt6985_cs_history_index(seq);
      if (__atomic_load_n(&subq->kbase.mt6985_jobs[index].seqno, __ATOMIC_SEQ_CST) != seq) {
         mesa_loge("MT6985 V14 pending CS: subqueue=%u seq=%" PRIu64 " history unavailable",
                   subqueue, seq);
         continue;
      }
      uint64_t start = __atomic_load_n(&subq->kbase.mt6985_jobs[index].insert, __ATOMIC_SEQ_CST);
      uint32_t bytes = __atomic_load_n(&subq->kbase.mt6985_jobs[index].ring_size, __ATOMIC_SEQ_CST);
      uint64_t va = __atomic_load_n(&subq->kbase.mt6985_jobs[index].stream_addr, __ATOMIC_SEQ_CST);
      uint32_t size = __atomic_load_n(&subq->kbase.mt6985_jobs[index].stream_size, __ATOMIC_SEQ_CST);
      if (__atomic_load_n(&subq->kbase.mt6985_jobs[index].seqno, __ATOMIC_SEQ_CST) != seq) {
         mesa_loge("MT6985 V14 pending CS: subqueue=%u seq=%" PRIu64 " history changed",
                   subqueue, seq);
         continue;
      }
      bool fetched = extract >= start && extract - start >= bytes;
      mesa_loge("MT6985 V14 pending CS: subqueue=%u seq=%" PRIu64
                " ring_start=%" PRIu64 " ring_bytes=%u stream=0x%" PRIx64
                "/%u fetched=%u (not execution completion)",
                subqueue, seq, start, bytes, va, size, fetched);
      kbase_kmod_mt6985_log_va(kmod, "pending CS candidate", va, size);
   }
   /* Capture surrounding cache lines, not merely the last emitted CALL."""))

def v14_wait_events(s):
    # A pending KCPU fence normally times out every 20 ms while a job is
    # executing. Previously only the unavailable-fence path consumed CSF
    # notifications, so a valid but unsignalled fence could hide a fatal
    # notification until the watchdog. Poll nonblocking after every CQS
    # slice; never turn a timeout into completion or block twice per slice.
    def edit(b):
        b = once(b, """      if (cqs_ret < 0) {
         int error_type = kbase_kmod_csf_wait_event(dev->kmod.dev, remaining);""",
            """      {
         int error_type = kbase_kmod_csf_wait_event(dev->kmod.dev,
                                                     cqs_ret < 0 ? remaining : 0);""")
        return once(b, """         prev_error_type = error_type;
      }
   }

   bool completed =""",
            """         prev_error_type = error_type;
         if (kbase_kmod_csf_has_error(dev->kmod.dev)) {
            for (uint32_t i = 0; i < PANVK_SUBQUEUE_COUNT; i++)
               kbase_log_subqueue_state(queue, i, "fatal during fence wait");
            return vk_queue_set_lost(&queue->vk,
                                     "kbase: fatal CSF event during fence wait");
         }
      }
   }

   bool completed =""")
    # The pinned file has a forward declaration before the definition.
    # The two exact, unique anchors in edit identify the definition body.
    return edit(s)

def v14_notification_va(s):
    s = once(s, '#include "mt6985_memory_policy.h"', '#include "mt6985_memory_policy.h"\nstruct pan_kmod_dev;\nstatic void mt6985_dump_recent(struct pan_kmod_dev *dev);')
    # The kernel's group error sideband may be zero or a non-address
    # encoding. Classify only as a candidate, not an asserted fault VA.
    return function(s, "kbase_log_csf_notification", lambda b: once(b,
        """                (uint64_t)payload->sideband);
      break;""",
        """                (uint64_t)payload->sideband);
      if (payload->sideband)
         kbase_kmod_mt6985_log_va(dev, "fatal group sideband candidate",
                                 (uint64_t)payload->sideband, 1);
      mt6985_dump_recent(dev);
      break;"""))



def v14_kcpu_wait_cleanup(s):
    # A timeout slice is not an unlimited retry budget. EINTR returns
    # to the outer loop, which recalculates the absolute deadline.
    s = function(s, "kbase_kcpu_poll_fence", lambda b: once(b,
        """   int ret;
   do {
      ret = ppoll(&pfd, 1, &ts, NULL);
   } while (ret < 0 && errno == EINTR);

   if (ret <= 0)
      return ret;""",
        """   int ret = ppoll(&pfd, 1, &ts, NULL);
   if (ret < 0 && errno == EINTR)
      return 0;
   if (ret <= 0)
      return ret;"""))
    def edit(b):
        b = once(b, """         if (ret < 0) {
            mesa_loge("kbase: kbase_kcpu_poll_fence (%d) failed: %s", __LINE__, strerror(errno));
         }""",
            """         if (ret < 0) {
            mesa_loge("kbase: kbase_kcpu_poll_fence (%d) failed: %s", __LINE__, strerror(errno));
            goto disable;
         }""")
        b = once(b, """      mesa_logd("kbase: KCPU CQS wait unavailable: %s",
                fence.basep.fd < 0 && errno == 0 ? "no sync fence" :
                                                  strerror(errno));
      goto disable;""",
            """      int saved = errno;
      /* The fence output starts at -1. If a partial enqueue supplied
       * an fd, close it before disabling this private wait queue. */
      if (fence.basep.fd >= 0)
         close(fence.basep.fd);
      mesa_logd("kbase: KCPU CQS wait unavailable: %s",
                fence.basep.fd < 0 && saved == 0 ? "no sync fence" :
                                                  strerror(saved));
      goto disable;""")
        return b
    return function(s, "kbase_kmod_csf_wait_cqs64", edit)



def v14_completion_order(s):
    # The optional LS breadcrumb precedes the authoritative SYNC_ADD64.
    # It must never retire a submission. Check actual reported fault
    # before accepting completion; an all-zero diagnostic register pair
    # still follows the existing nonfatal treatment.
    s = once(s, """      if (cell->seqno >= target_seqno ||
          (PANVK_DEBUG(KBASE_DIAG) && *ls_copy >= target_seqno) ||
          (allow_ring_drain && extract >= target_insert && !active))
         break;

      if (cell->error) {""",
        """      if (cell->error) {""")
    s = once(s, """         if (exc == 0 && cs_fault_lo == 0 && cs_fault_hi == 0)
            goto kbase_wait_continue;""",
        """         if (exc == 0 && cs_fault_lo == 0 && cs_fault_hi == 0)
            goto mt6985_check_completion;""")
    s = once(s, """   kbase_wait_continue:

      int64_t now = os_time_get_nano();""",
        """   mt6985_check_completion:
      if (mt6985_cs_wait_completed(cell->seqno, target_seqno,
                                    allow_ring_drain, extract,
                                    target_insert, active)) {
         /* A nonblocking notification check closes the fast-path gap
          * without changing the existing explicit init fallback. */
         kbase_kmod_csf_wait_event(dev->kmod.dev, 0);
         if (kbase_kmod_csf_has_error(dev->kmod.dev)) {
            for (uint32_t i = 0; i < PANVK_SUBQUEUE_COUNT; i++)
               kbase_log_subqueue_state(queue, i, "fatal before completion");
            return vk_queue_set_lost(&queue->vk,
                                     "kbase: fatal CSF event before completion");
         }
         break;
      }

      int64_t now = os_time_get_nano();""")
    s = once(s, """   bool completed =
      cell->seqno >= target_seqno ||
      (PANVK_DEBUG(KBASE_DIAG) && *ls_copy >= target_seqno);""",
        """   bool completed = cell->seqno >= target_seqno;""")
    # Two fault-only diagnostic dumps use a monotonic insert/extract as
    # an offset into one physical ring. After wrap they can decode outside
    # the mapping and obscure the original GPU fault with a CPU failure.
    # Preserve bounded raw ring context; never recursively decode faulted
    # command memory with unvalidated addresses.
    for pattern in (
        r"(?m)^         if \(dev->debug.decode_ctx && insert > extract\) \{\n[\s\S]*?^         \}",
        r"(?m)^         if \(dev->debug.decode_ctx && insert > extract && error_type\) \{\n[\s\S]*?^         \}"):
        matches = list(re.finditer(pattern, s))
        if len(matches) != 1 or "pandecode_cs_binary" not in matches[0].group():
            raise ValueError("V14 unsafe fault decoder anchor changed")
        old = matches[0].group()
        cond = old.splitlines()[0]
        replacement = cond + """
            mesa_loge("MT6985 V14 fault ring: insert=%" PRIu64
                      " extract=%" PRIu64 " last=%u previous=%u",
                      insert, extract, last_job_offset, last_last_job_offset);
            kbase_log_ring_line(subq, subqueue, "fault-extract-bounded", extract);
         }"""
        s = once(s, old, replacement)
    return s


def guard_global_reads(s):
    if "mt6985_global_read" in s:
        raise ValueError("global read guard already installed")
    # Physical pointers have no descriptor range. Do not treat other
    # nonzero addresses as invalid, even near the bottom of the VA space.
    anchor = "static void\npanvk_lower_nir(struct panvk_device *dev,"
    helper = """static bool
mt6985_global_read(nir_builder *b, nir_intrinsic_instr *intr, void *data)
{
   if (intr->intrinsic != nir_intrinsic_load_global)
      return false;

   nir_def *addr = intr->src[0].ssa;
   if (addr->bit_size != 64 || addr->num_components != 1)
      return false;

   /* Guard the memory instruction itself. A select on the result would
    * still issue the read. Keep alignment and memory qualifiers intact. */
   b->cursor = nir_before_instr(&intr->instr);
   nir_def *zero = nir_imm_zero(b, intr->def.num_components, intr->def.bit_size);
   nir_push_if(b, nir_ine_imm(b, addr, 0));
   nir_instr *copy = nir_instr_clone(b->shader, &intr->instr);
   nir_intrinsic_instr *read = nir_instr_as_intrinsic(copy);
   nir_intrinsic_set_access(read, nir_intrinsic_access(read) & ~ACCESS_CAN_SPECULATE);
   nir_builder_instr_insert(b, copy);
   nir_pop_if(b, NULL);
   nir_def_rewrite_uses(&intr->def, nir_if_phi(b, &read->def, zero));
   nir_instr_remove(&intr->instr);
   (*(unsigned *)data)++;
   return true;
}

"""
    s = once(s, anchor, helper + anchor)
    io = """   NIR_PASS(_, nir, nir_lower_explicit_io, nir_var_mem_global,
            nir_address_format_64bit_global);"""
    return once(s, io, io + """
   if (to_panvk_physical_device(dev->vk.physical)->kmod.dev->props.gpu_id ==
       0xb8a21020u) {
      unsigned guarded = 0;
      NIR_PASS(_, nir, nir_shader_intrinsics_pass, mt6985_global_read,
               nir_metadata_none, &guarded);
      if (guarded) {
         static unsigned reports;
         if (__atomic_fetch_add(&reports, 1, __ATOMIC_RELAXED) < 24)
            mesa_logi("MT6985 V14.9 global read guards stage=%u sites=%u",
                      (unsigned)stage, guarded);
      }
   }""")


def mt_recording_header(s):
    anchor = "      bool contains_timestamp_queries;"
    return once(s, anchor, anchor + """
      struct {
         unsigned draws, indirect, dispatches, passes, color, depth;
         unsigned width, height;
      } mt_record;""")


def mt_record_draw(s):
    anchor = "   update_prims_generated_query(cmdbuf, &draw);"
    s = once(s, anchor, """   cmdbuf->state.mt_record.draws++;
   cmdbuf->state.mt_record.indirect += draw.indirect.buffer_dev_addr != 0;
""" + anchor)
    anchor = "   /* Now initialize the fragment bits. */"
    return once(s, anchor, """   {
      const struct pan_fb_layout *layout = &cmdbuf->state.gfx.render.fb.layout;
      cmdbuf->state.mt_record.passes++;
      cmdbuf->state.mt_record.color += layout->rt_count != 0;
      cmdbuf->state.mt_record.depth += layout->z_format != PIPE_FORMAT_NONE;
      cmdbuf->state.mt_record.width = layout->width_px;
      cmdbuf->state.mt_record.height = layout->height_px;
   }
""" + anchor)


def mt_record_compute(s):
    anchor = "   cs_next_iter_sb(cmdbuf, PANVK_SUBQUEUE_COMPUTE,"
    return once(s, anchor, "   cmdbuf->state.mt_record.dispatches++;\n" + anchor)


def mt_record_end(s):
    anchor = "   return vk_command_buffer_end(&cmdbuf->vk);"
    return once(s, anchor, """   /* Match recordings to pending queue roots. No inference of completion.
    * Rate limit small recordings separately so intro traffic cannot hide
    * large command buffers at the transition to gameplay. */
   {
      const __typeof__(cmdbuf->state.mt_record) *r = &cmdbuf->state.mt_record;
      static unsigned samples[2];
      const unsigned large = r->draws >= 32 || r->dispatches >= 16 ||
                             r->passes >= 8 || cmdbuf->state.tls.info.tls.size >= 1024;
      if ((r->draws || r->dispatches || r->passes) &&
          __atomic_fetch_add(&samples[large], 1, __ATOMIC_RELAXED) <
             (large ? 512u : 6u)) {
         uint64_t roots[PANVK_SUBQUEUE_COUNT] = {0};
         for (unsigned q = 0; q < PANVK_SUBQUEUE_COUNT; q++) {
            struct cs_builder *stream = &cmdbuf->state.cs[q].builder;
            if (cs_is_valid(stream) && !cs_is_empty(stream))
               roots[q] = cs_root_chunk_gpu_addr(stream);
         }
         mesa_logi("MT6985 V14.10 recorded draws=%u indirect=%u compute=%u "
                   "frag=%u rtSlotsPresent=%u depth=%u last=%ux%u tls=%u "
                   "roots=0x%llx/0x%llx/0x%llx",
                   r->draws, r->indirect, r->dispatches, r->passes, r->color,
                   r->depth, r->width, r->height,
                   (unsigned)cmdbuf->state.tls.info.tls.size,
                   (unsigned long long)roots[PANVK_SUBQUEUE_VERTEX_TILER],
                   (unsigned long long)roots[PANVK_SUBQUEUE_FRAGMENT],
                   (unsigned long long)roots[PANVK_SUBQUEUE_COMPUTE]);
      }
   }

""" + anchor)


def mt_null_policy(s):
    # Optional robustness2 capability. Keep robustness2, push descriptors,
    # core Vulkan and existing null descriptor encoding for other GPUs.
    anchor = "      .nullDescriptor = PAN_ARCH >= 10,"
    s = once(s, anchor, "      .nullDescriptor = PAN_ARCH >= 10 && !mt_target,")
    anchor = "   *features = (struct vk_features){"
    return once(s, anchor, """   if (mt_target)
      mesa_logi("MT6985 V14.10 nullDescriptor=0 (application fallback)");

""" + anchor)


def apply(root):
    vk = root / "src/panfrost/vulkan"
    changes = {
        vk / "panvk_vX_shader.c": guard_global_reads,
        vk / "panvk_device.h": device_header,
        vk / "panvk_vX_device.c": device_source,
        vk / "csf/panvk_cmd_buffer.h": cmd_header,
        vk / "csf/panvk_vX_cmd_buffer.c": command_source,
        vk / "panvk_cmd_pool.h": pool_header,
        vk / "panvk_cmd_pool.c": pool_source,
        root / "src/panfrost/lib/kmod/kbase_kmod.c": kbase_source,
    }
    for f in ("dispatch", "draw", "precomp"):
        changes[vk / f"csf/panvk_vX_cmd_{f}.c"] = lambda s: once(s, TSD_COPY_OLD, TSD_COPY_NEW)
    # Calculate every change before writing any file; fail on source drift.
    updates = {p: fn(p.read_text()) for p, fn in changes.items()}
    for p, fn in ((root / "src/panfrost/lib/kmod/kbase_kmod.c", kbase_sync_failure),
                  (root / "src/panfrost/lib/kmod/pan_kmod.c", sync_failure_common),
                  (vk / "csf/panvk_vX_gpu_queue.c", sync_failure_queue),
                  (vk / "csf/panvk_vX_gpu_queue.c", queue_ring_bounds),
                  (vk / "csf/panvk_vX_gpu_queue.c", v14_fault_snapshot),
                  (root / "src/panfrost/lib/kmod/kbase_kmod.c", v14_va_tracking),
                  (root / "src/panfrost/lib/kmod/kbase_kmod.c", v14_kick_retry),
                  (root / "src/panfrost/lib/kmod/kbase_kmod.h", v14_va_header),
                  (vk / "csf/panvk_vX_gpu_queue.c", v14_va_queue),
                  (vk / "csf/panvk_queue.h", v14_job_header),
                  (vk / "csf/panvk_vX_gpu_queue.c", v14_job_history),
                  (vk / "csf/panvk_vX_gpu_queue.c", full_cs_flush),
                  (vk / "csf/panvk_vX_gpu_queue.c", v14_wait_events),
                  (vk / "csf/panvk_vX_gpu_queue.c", v14_completion_order),
                  (root / "src/panfrost/lib/kmod/kbase_kmod.c", v14_notification_va),
                  (root / "src/panfrost/lib/kmod/kbase_kmod.c", v14_kcpu_wait_cleanup),
                  (root / "src/panfrost/lib/kmod/pan_kmod.c", cache_sync_common),
                  (root / "src/panfrost/lib/kmod/pan_kmod_backend.h", cache_sync_cleanup),
                  (vk / "panvk_image.c", bc_bind_bounds),
                  (vk / "panvk_vX_cmd_meta.c", bc_bounds),
                  (root / "src/panfrost/libpan/draw_helper.cl", geometry_kernel),
                  (vk / "csf/panvk_vX_cmd_draw.c", geometry_draw),
                  (vk / "csf/panvk_vX_cmd_draw.c", v14_prerast_sync),
                  (vk / "panvk_vX_device.c", v14_prerast_backing),
                  (vk / "panvk_mempool.c", mempool_bounds),
                  (vk / "panvk_mempool.c", v14_pool_reuse),
                  (vk / "csf/panvk_vX_cmd_dispatch.c", compute_bounds),
                  (vk / "csf/panvk_vX_cmd_precomp.c", precomp_bounds),
                  (vk / "panvk_cmd_desc_state.h", push_storage),
                  (vk / "panvk_cmd_desc_state.h", meta_state_header),
                  (vk / "panvk_cmd_meta.h", meta_context_header),
                  (vk / "panvk_vX_cmd_meta.c", meta_isolation),
                  (vk / "panvk_vX_cmd_desc_state.c", push_commands),
                  (vk / "csf/panvk_cmd_buffer.h", mt_recording_header),
                  (vk / "csf/panvk_vX_cmd_draw.c", mt_record_draw),
                  (vk / "csf/panvk_vX_cmd_dispatch.c", mt_record_compute),
                  (vk / "csf/panvk_vX_cmd_buffer.c", mt_record_end),
                  (vk / "panvk_vX_physical_device.c", mt_null_policy),
                  (vk / "panvk_vX_descriptor_set.c", descriptor_bounds)):
        updates[p] = fn(updates[p] if p in updates else p.read_text())
    for p, content in updates.items():
        p.write_text(content)
    (vk / "mt6985_memory_policy.h").write_bytes(
        Path(__file__).with_name("mt6985_memory_policy.h").read_bytes())
    (root / "src/panfrost/lib/kmod/mt6985_memory_policy.h").write_bytes(
        Path(__file__).with_name("mt6985_memory_policy.h").read_bytes())
    geometry = Path(__file__).with_name("mt6985_geometry_policy.h").read_bytes()
    (vk / "mt6985_geometry_policy.h").write_bytes(geometry)
    (root / "src/panfrost/libpan/mt6985_geometry_policy.h").write_bytes(geometry)
    print("MT6985 V13: TLS generations, checked size/stride, pool hysteresis, BO accounting and geometry bounds")

def selftest():
    h = push_storage("struct panvk_push_set { int descs[MAX_PUSH_DESCS]; };")
    assert "6u * MAX_PUSH_DESCS" in h and "descs[MT6985_PUSH_SLOTS]" in h
    fixture = "".join("   struct panvk_descriptor_set *push_set =\n"
                      f"      cmd_get_push_desc_set(&{args});\n"
                      for args in ("cmd->vk, desc, info->set", "cmdbuf->vk, desc_state, set"))
    guarded = push_commands(fixture)
    assert guarded.count("desc_count > MT6985_PUSH_SLOTS") == 2
    for invalid in ("", fixture * 2, guarded):
        try:
            push_commands(invalid)
        except ValueError:
            continue
        raise AssertionError("push command drift accepted")
    assert "cs_load32_to" in once(TSD_COPY_OLD, TSD_COPY_OLD, TSD_COPY_NEW)
    assert TSD_COPY_NEW.index("cs_load32_to") < TSD_COPY_NEW.index("cs_store32")
    assert TSD_COPY_NEW.index("cs_store32") < TSD_COPY_NEW.index("cs_flush_stores")
    assert TLS_GET.index("dev->tls.current = bo") < TLS_GET.index("panvk_priv_bo_unref(old)")
    assert TLS_GET.index("panvk_priv_bo_ref(cur)") < TLS_GET.index("simple_mtx_unlock")
    assert POOL_RESET_NEW.index("vk_common_ResetCommandPool") < POOL_RESET_NEW.index("list_del")
    for invalid in ("", TSD_COPY_OLD * 2):
        try:
            once(invalid, TSD_COPY_OLD, TSD_COPY_NEW)
        except ValueError:
            pass
        else:
            raise AssertionError("TLS copy drift not rejected")
    print("MT6985 V13 memory transformation fixtures: PASS")
