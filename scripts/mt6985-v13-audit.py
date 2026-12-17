#!/usr/bin/env python3
"""V13 preflight: verify concrete backports and preserve V10/V12 invariants.

Runs on the actual patched Mesa tree; no device claims and no compilation.
"""
import argparse
from pathlib import Path
import re

def check(root, path, required, forbidden=()):
    s = (root / path).read_text()
    for token in required:
        if token not in s:
            raise ValueError(f"{path}: missing {token!r}")
    for token in forbidden:
        if token in s:
            raise ValueError(f"{path}: forbidden {token!r}")
    return s

def validate(root, full):
    vk = "src/panfrost/vulkan/"
    check(root, vk + "panvk_vX_physical_device.c",
          [".maxFragmentDualSrcAttachments = 1,"],
          [".maxFragmentDualSrcAttachments = max_cbuf_atts,"])
    check(root, vk + "csf/panvk_vX_cmd_buffer.c",
          ["bool called = !cs_is_empty(sec_b);", "called = segs[s].size[j] != 0;"])
    check(root, vk + "csf/panvk_cmd_buffer.h",
          ["uint32_t gpu_prerast_inst_base;"])
    check(root, vk + "csf/panvk_vX_cmd_draw.c",
          ["gpu_prerast_inst_base", "gpu_prerast_lowers(", "STORE_PARAM32(chunk_instance, cmdbuf->state.gpu_prerast_inst_base);"],
          ["[MT6985-V11] provoking-vertex helper"])
    if full:
        shader = check(root, vk + "panvk_vX_shader.c",
              ['"panvk-depth-bounds-fs"', "const struct vk_pipeline_robustness_state rs = {"])
        i = shader.index('"panvk-depth-bounds-fs"')
        block = shader[i:shader.index("struct vk_shader_compile_info info", i)]
        for field in ("images", "storage_buffers", "uniform_buffers", "vertex_inputs"):
            if not re.search(r"\." + field + r" = VK_PIPELINE_ROBUSTNESS_(IMAGE|BUFFER)_BEHAVIOR_DISABLED_EXT", block):
                raise ValueError("depth bounds robustness: missing " + field)
        queue = check(root, vk + "csf/panvk_vX_gpu_queue.c",
              ['"PANVK_KBASE_GPU_SEMAPHORE_WAITS", false)', "MT6985 V13: CPU semaphore waits by default"])
        kbase = check(root, "src/panfrost/lib/kmod/kbase_kmod.c",
              ["MT6985 V13: invalid dma-buf import extent",
               "req.out.va_pages > SIZE_MAX / page_size",
               "MT6985 V13: invalid kbase BO map range",
               "MT6985 V13: overflowing kbase GPU VA range",
               "p_atomic_cmpxchg(&kd->csf_event_reader, 0, 1)",
               "p_atomic_set(&kbase_dev->csf_event_reader, 0)"])
        if kbase.count("size > SIZE_MAX - (page_size - 1)") < 2:
            raise ValueError("native/dma allocation size guard missing")
        event = kbase[kbase.index("p_atomic_cmpxchg(&kd->csf_event_reader, 0, 1)"):]
        event = event[:event.index("return result;")]
        if not (event.index("poll(&pfd, 1, 0)") < event.index("rd = read") and
                event.count("p_atomic_set(&kd->csf_event_reader, 0)") == 2):
            raise ValueError("CSF single-consumer recheck/release invariant")
        check(root, "src/panfrost/lib/kmod/pan_kmod.c",
              ["util_has_cache_ops() ? util_cache_granularity() : 64"])
        # Preserve existing Kbase-specific unmap hook on the actual source.
        for path in ("panvk_device_memory.c", "panvk_priv_bo.c", "panvk_host_copy.c"):
            check(root, vk + path, ["pan_kmod_bo_munmap("])
        pool = check(root, vk + "panvk_cmd_pool.c",
              ["mt6985_release_free_pool_bos", "panvk_TrimCommandPool",
               "VkResult result = vk_common_ResetCommandPool",
               "VK_COMMAND_POOL_RESET_RELEASE_RESOURCES_BIT"])
        for name in ("cs", "desc", "varying", "tls", "tls_big"):
            if "panvk_bo_pool_cleanup(&pool->" + name + "_bo_pool)" not in pool:
                raise ValueError("missing command-pool release " + name)
        reset = pool[pool.index("panvk_ResetCommandPool("):pool.index("panvk_TrimCommandPool(")]
        if reset.index("vk_common_ResetCommandPool") > reset.index("mt6985_release_free_pool_bos(pool)"):
            raise ValueError("pool reset release ordering")
        policy = check(root, vk + "mt6985_memory_policy.h",
              ["mt6985_tls_layout", "mt6985_pool_keep", "MT6985_TLS_SHRINK_USES 128u"])
        check(root, vk + "panvk_device.h", ["struct panvk_priv_bo *current;", "uint32_t small_uses;"])
        check(root, vk + "panvk_vX_device.c",
              ["panvk_priv_bo_unref(dev->tls.current);", "device->tls.current = NULL;"],
              ["dev->tls.bos", "device->tls.bos"])
        tls = check(root, vk + "csf/panvk_vX_cmd_buffer.c",
              ["mt6985_tls_layout(", "cmdbuf->mt6985_tls_bo = panvk_priv_bo_ref(cur);",
               "info.tls.size = actual_stride;", "mt6985_tls_should_shrink("],
              ["dev->tls.bos", "pan_get_total_stack_size(cmdbuf->state.tls.info.tls.size"])
        if tls.count("panvk_priv_bo_unref(cmdbuf->mt6985_tls_bo);") != 2:
            raise ValueError("TLS recording references not released on reset AND destroy")
        for stage in ("dispatch", "draw", "precomp"):
            check(root, vk + "csf/panvk_vX_cmd_" + stage + ".c",
                ["TLS pointer and stride belong to the same generation",
                 "cs_load32_to(b, cs_scratch_reg32(b, 4), cs_scratch_reg64(b, 0), 0);",
                 "cs_store32(b, cs_scratch_reg32(b, 4), cs_scratch_reg64(b, 0), 0);"])
        check(root, vk + "panvk_mempool.c",
              ["mt6985_pool_place(pool->transient_offset", "requested > SIZE_MAX - (page - 1)",
               "info.size > UINT32_MAX"],
              ["unsigned offset = ALIGN_POT(pool->transient_offset"])
        check(root, vk + "csf/panvk_vX_cmd_dispatch.c",
              ["mt6985_wls_instances(dim->x", "mt6985_wls_span(tlsinfo.wls.size"],
              ["unsigned wls_total_size = pan_calc_total_wls_size"])
        check(root, vk + "csf/panvk_vX_cmd_precomp.c",
              ["if (!shader)", "if (!push_uniforms.gpu || !push_uniforms.cpu)", "if (!tsd)"],
              ["assert(tsd);", "assert(push_uniforms.gpu);"])
        draw = check(root, vk + "csf/panvk_vX_cmd_draw.c",
              ["mt6985_draw_advance(i, step, draw->instance.count)",
               "mt6985_draw_advance(i, step, draw->vertex.count)",
               "mt6985_draw_advance(s, win - 1, draw->vertex.count)",
               "(uint64_t)(isz ? draw->index.offset : 0) + s",
               "if (!arena || !gpu_prerast_max_verts(cmdbuf))"],
              ["i + overlap < draw->vertex.count", "s + 1 < draw->vertex.count"])
        geom = check(root, "src/panfrost/libpan/draw_helper.cl",
              ["next = mt6985_draw_advance(i, step, verts);",
               "done = overlap >= verts - next;",
               "uint64_t v = mt6985_fan_index(first, hub, j);",
               "uint32_t hub, uint64_t first, uint32_t count)"])
        if (root / (vk + "mt6985_geometry_policy.h")).read_bytes() != (
                root / "src/panfrost/libpan/mt6985_geometry_policy.h").read_bytes():
            raise ValueError("CPU and OpenCL geometry policy differ")
        bc = check(root, vk + "panvk_vX_cmd_meta.c",
              ["mt6985_bc_axis(offset.x", "mt6985_bc_span(src->row_B",
               "mt6985_bc_span(ss->tiled_or_linear.row_stride_B",
               "mt6985_bc_span(ds->tiled_or_linear.row_stride_B",
               "mt6985_bc_pitch(row_px, col_px, blk_B",
               "src_span - 1 > UINT64_MAX - src"],
              ["const uint32_t row_B = DIV_ROUND_UP(row_px, 4) * blk_B;"])
        if bc.count("mt6985_bc_axis(offset.x") != 2:
            raise ValueError("BC bounds must cover compute and graphics decoders")
        bc = check(root, vk + "panvk_vX_cmd_meta.c",
              ["span > src->available_B", ".available_B = r->addressRange.size",
               "src_span > src_available || dst_span > dst_available"])
        if bc.count("mt6985_bc_plane_address(") != 3:
            raise ValueError("BC plane address coverage incomplete")
        image = check(root, vk + "panvk_image.c",
              ["mt6985_bound_range(mem->addr.dev, pan_kmod_bo_size(mem->bo)",
               "mt6985_bc_binding_extent(raw->slices[0].offset_B",
               "image->bc_decoded_offset,",
               "MT6985 V14.1 BC checked=", "MT6985 V14.1 BC layout call=",
               "const unsigned cu = 0;",
               "MT6985 V13.1: BC binding rejected: gfx="],
              ["dec->slices[0].offset_B < raw_end"])
        binding = image.index("mt6985_bound_range(mem->addr.dev")
        if image.index("panvk_image_plane_bind_mem(dev, &image->planes[plane]", binding) <= binding:
            raise ValueError("BC range check must precede binding")
        common = check(root, "src/panfrost/lib/kmod/pan_kmod.c",
              ["mt6985_cache_range(bo->size", "range > bo->size - bo_offset",
               "Limit\n    * coalescing to the last entry", "struct pan_kmod_deferred_bo_sync, count - 1"],
              ["uint64_t end = ALIGN_POT(bo_offset + range"])
        backend = check(root, "src/panfrost/lib/kmod/pan_kmod_backend.h",
              ["The flag is written/cleared under this mutex."])
        cleanup = backend[backend.index("pan_kmod_bo_cleanup("):]
        if cleanup.index("simple_mtx_lock") > cleanup.index("if (bo->has_pending_deferred_syncs)"):
            raise ValueError("deferred sync cleanup lock ordering")
        sync_start = kbase.index("\nkbase_kmod_flush_bo_map_syncs(")
        sync_end = kbase.index("\n}\n", sync_start)
        sync = kbase[sync_start:sync_end]
        if sync.count("p_atomic_set(&kd->csf_error, true);") != 2 or "invalid Kbase MEM_SYNC mapping" not in sync:
            raise ValueError("Kbase MEM_SYNC error latch missing")
        qsync = queue.index("kbase: failed submit cache synchronization")
        if "pan_kmod_flush_bo_map_syncs(dev->kmod.dev);" not in queue[qsync-400:qsync]:
            raise ValueError("submit cache failure check missing")
        if "pan_kmod: deferred cache synchronization failed" not in common:
            raise ValueError("generic deferred sync error not logged")
        if queue.count("mt6985_ring_room(subq->kbase.insert, extract,") != 2:
            raise ValueError("CS ring cursor validation missing before/after wait")
        for marker in ("invalid submit queue index", "invalid CS stream extent",
                       "invalid CS ring backing", "invalid CS entry size",
                       "CS entry padding exceeds ring"):
            if marker not in queue:
                raise ValueError("missing ring guard: " + marker)
        cb = check(root, vk + "csf/panvk_vX_cmd_buffer.c",
              ["mt6985_tls_generation_span(wanted, size, dev->tls.stride,",
               "mt6985_bound_range(cur->addr.dev, pan_kmod_bo_size(cur->bo)",
               "MT6985 V14 TLS generation: stride=%u bytes=%llu VA="])
        if "raw CS_FAULT=0x%08x INFO=" not in queue or "extract-next2" not in queue:
            raise ValueError("V14 bounded fault snapshot missing")
        draw = check(root, vk + "csf/panvk_vX_cmd_draw.c",
              ["if (!panvk_priv_mem_check_alloc(dev->gpu_prerast_arena))"])
        if draw.count("if (!panvk_priv_mem_check_alloc(dev->gpu_prerast_arena))") < 2:
            raise ValueError("prerast arena checks incomplete")
        check(root, vk + "panvk_mempool.c",
              ["mt6985_pool_better_fit(bo_sz, bytes, best)", "pool->transient_offset = 0;"])
        if "mt6985_cache_keep_bytes(&retained, bytes," not in reset or "MT6985_BIG_CACHE_BUDGET" not in reset:
            raise ValueError("V14 free WLS byte budget missing")
        check(root, "src/panfrost/lib/kmod/kbase_kmod.c",
              ["mt6985_va_track(kd, bo);", "mt6985_va_untrack(kd, bo);",
               "mt6985_va_retire(&kd->mt6985_retired, bo->gpu_va, bo->base.size)",
               "simple_mtx_init(&kbase_dev->mt6985_va_lock, mtx_plain)",
               "if (kd->mt6985_hint == bo)", "result != 1",
               "saved == EIO || saved == ENODEV || saved == ENXIO || saved == EBADF"])
        check(root, "src/panfrost/lib/kmod/kbase_kmod.h",
              ["kbase_kmod_mt6985_log_va(", "kbase_kmod_mt6985_validate_stream("])
        check(root, vk + "csf/panvk_vX_gpu_queue.c",
              ["kbase_kmod_mt6985_validate_stream(dev->kmod.dev, stream_addr, stream_size)",
               "CS stream exceeds live BO", "raw fault INFO candidate",
               "last emitted CS (not fault attribution)", "CSF error before publish",
               "CSF error after publish"])
        if queue.index("kbase_kmod_mt6985_validate_stream(dev->kmod.dev") > queue.index("kbase_subqueue_reserve_ring(queue, subqueue)", queue.index("kbase: CSF error before ring emission")):
            raise ValueError("CS stream validation must precede ring reservation")
        check(root, vk + "panvk_vX_device.c",
              ["MT6985 V14: invalid dedicated prerast BO extent",
               "mt6985_bound_range(bo->addr.dev, pan_kmod_bo_size(bo->bo), 0, size)"])
        draw = check(root, vk + "csf/panvk_vX_cmd_draw.c",
              ["mt6985_prerast_sync_address(", "MT6985 V14: invalid prerast arena/sync extent"],
              ["assert(tess || arena == panvk_priv_mem_dev_addr(dev->gpu_prerast_arena))",
               "cs_move64_to(b, addr, gpu_prerast_arena_sync(dev, arena));"])
        if draw.count("uint64_t sync = gpu_prerast_arena_sync(dev, arena);") != 2:
            raise ValueError("prerast acquire/release range guards missing")
        check(root, vk + "csf/panvk_queue.h", ["mt6985_jobs[64]"])
        check(root, vk + "csf/panvk_vX_gpu_queue.c",
              ["mt6985_cs_pending_report(completed, emitted)",
               "mt6985_cs_history_index(subq->kbase.emitted_jobs)",
               "__atomic_load_n(&subq->kbase.mt6985_jobs[index].seqno, __ATOMIC_SEQ_CST) != seq",
               "pending CS candidate", "cqs_ret < 0 ? remaining : 0",
               "fatal CSF event during fence wait",
               "mt6985_cs_wait_completed(cell->seqno, target_seqno",
               "cs_move32_to(&b, val32, 0); /* MT6985 unconditional CS flush */",
               "fatal CSF event before completion", "fatal before completion", "kbase_kmod_mt6985_emit_record(dev->kmod.dev",
               "fault-extract-bounded", "history changed"])
        if "(PANVK_DEBUG(KBASE_DIAG) && *ls_copy >= target_seqno)" in queue:
            raise ValueError("diagnostic LS breadcrumb used as submission completion")
        wait_start = queue.index("mt6985_check_completion:")
        if queue.rfind("if (cell->error)", 0, wait_start) < queue.rfind("while (true)", 0, wait_start):
            raise ValueError("CS fault check must precede completion")
        if queue.count("fault-extract-bounded") != 2:
            raise ValueError("unsafe fault decode replacement incomplete")
        check(root, "src/panfrost/lib/kmod/kbase_kmod.c",
              ["fatal group sideband candidate", "mt6985_dump_recent(dev);", "MT6985 V14.5 emitted",
               "MT6985-V14: CSF candidate; V10 WSI retained",
               "int ret = ppoll(&pfd, 1, &ts, NULL);",
               "if (ret < 0 && errno == EINTR)\n      return 0;",
               "if (fence.basep.fd >= 0)\n         close(fence.basep.fd);"])
        poll_error = kbase.index('kbase: kbase_kcpu_poll_fence (%d) failed:')
        if "goto disable;" not in kbase[poll_error:poll_error+200]:
            raise ValueError("pending KCPU poll failure does not disable private wait queue")
        desc = check(root, vk + "panvk_vX_descriptor_set.c",
              ["mt6985_desc_add(&desc_count", "uint64_t desc_count = 0;"])
        start = desc.index("panvk_per_arch(CreateDescriptorPool)(")
        if desc.index("mt6985_desc_add(&desc_count", start) > desc.index("VK_MULTIALLOC(ma);", start):
            raise ValueError("descriptor extent check must precede allocation")
        if "mt6985_pool_keep(&pool->mt6985_history" not in reset or "mt6985_pool_next_reset" not in reset:
            raise ValueError("pool hysteresis absent")
        if kbase.count("mt6985_bo_track(kbase_dev, kbase_bo);") != 2:
            raise ValueError("native/import BO accounting not balanced at construction")
        if "mt6985_bo_untrack(container_of(bo->dev" not in kbase or "VA bytes, not RSS" not in kbase:
            raise ValueError("BO accounting release or units missing")
        wait = queue.index("fatal CSF notification while waiting")
        if "kbase_kmod_csf_has_error(dev->kmod.dev)" not in queue[wait-550:wait]:
            raise ValueError("CSF fatal latch not checked in wait")
        emit = queue.index("CSF error before ring emission")
        reserve = queue.index("kbase_subqueue_reserve_ring(queue, subqueue)", emit)
        if queue.index("CSF error during ring reservation", reserve) < reserve:
            raise ValueError("CSF fatal latch not checked after reserve")
        i = queue.index("for (uint32_t i = 0; owner && i < PANVK_SUBQUEUE_COUNT; i++)")
        j = queue.index("if (targets[i]", i)
        if "kbase_cache_invalidate_range(" not in queue[i:j] or "kbase_seqno_stride()" not in queue[i:j]:
            raise ValueError("GPU semaphore fast path: missing cache invalidation")

        check(root, "src/panfrost/compiler/bifrost/bi_liveness.c",
              ["block->ssa_live_out = block->ssa_live_in + words;", "ralloc_free(mt_edge);"],
              ["ralloc_free(block->ssa_live_out)", "ralloc_array(blk, BITSET_WORD, words)"])
        check(root, "src/panfrost/compiler/bifrost/bi_ra.c",
              ["[MT6985-V13] LCRA baseline", "f < l->failed_count"], ["lcra_flush_pending", "bi_update_lcra", "iter_count < max_iters / 2"])
        check(root, vk + "panvk_vX_physical_device.c", ["MT6985 V14.8 vertexStores=", "gpu_id == 0xb8a21020u", "mt_vertex,"], ["!mt_target &&"])
        check(root, vk + "panvk_cmd_desc_state.h",
              ["MT6985_PUSH_SLOTS (6u * MAX_PUSH_DESCS)", "descs[MT6985_PUSH_SLOTS]"])
        check(root, vk + "panvk_cmd_meta.h", ["struct mt6985_meta_saved"], ["desc_storage[MAX_PUSH_DESCS]"])
        meta = check(root, vk + "panvk_vX_cmd_meta.c", ["meta gfx push slots", "meta compute push slots"],
                     ["push_set0.desc_storage"])
        for stage in ("compute", "gfx"):
            for action in ("enter", "leave"):
                if meta.count(f"mt6985_meta_{action}(&cmdbuf->state.{stage}.desc_state,") != 1:
                    raise ValueError("unbalanced meta descriptor state")
        from mt6985_meta_test import run as test_meta
        test_meta(meta, (root / vk / "panvk_cmd_meta.h").read_text())
        pushes = check(root, vk + "panvk_vX_cmd_desc_state.c",
                       ["expanded push direct", "expanded push template"])
        if pushes.count("set_layout->desc_count > MT6985_PUSH_SLOTS") != 2:
            raise ValueError("Both push updates must check physical capacity")
        check(root, "src/panfrost/compiler/bifrost/bifrost_compile.c",
              ["MT6985 V14.6 pre-RA hash64=", "MT6985 V14.6 compute cleanup begin", "MT6985 V14.6 compute cleanup end"])
        check(root, "src/util/u_gralloc/u_gralloc_fallback.c",
              ["[MT6985-V13] fd candidate", "sysconf(_SC_PAGESIZE)",
               "size == rounded", "if (matches == 1)", "rc = -EINVAL;"])
        runtime = check(root, "src/vulkan/runtime/vk_android.c",
              ["mt6985_gralloc_linear()", "sync-submit", "sync-idle",
               "AHARDWAREBUFFER_USAGE_CPU_READ_RARELY", "AHARDWAREBUFFER_USAGE_CPU_WRITE_RARELY",
               "build=V13"])
        # Validate ordering specifically within the conservative Kbase release
        # branch, not an unrelated submit or wait elsewhere in the source.
        trace = runtime.index('"sync-submit"')
        start = runtime.rfind("QueueSubmit2", 0, trace)
        idle = runtime.index('"sync-idle"', trace)
        end = runtime.index("*pNativeFenceFd = -1", idle)
        if start < 0 or "QueueWaitIdle" not in runtime[trace:idle] or end <= idle:
            raise ValueError("V10 ordered release invariant missing")
    print("MT6985 V13 " + ("full generated source" if full else "upstream backports") + " preflight: PASS")

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--mesa", type=Path, required=True)
    p.add_argument("--full", action="store_true")
    a = p.parse_args()
    validate(a.mesa, a.full)
