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
    check(root, vk + "panvk_vX_shader.c",
          ["rs = panvk_internal_robustness();", ".images = VK_PIPELINE_ROBUSTNESS_IMAGE_BEHAVIOR_DISABLED_EXT",
           ".storage_buffers = VK_PIPELINE_ROBUSTNESS_BUFFER_BEHAVIOR_DISABLED_EXT",
           ".uniform_buffers = VK_PIPELINE_ROBUSTNESS_BUFFER_BEHAVIOR_DISABLED_EXT",
           ".vertex_inputs = VK_PIPELINE_ROBUSTNESS_BUFFER_BEHAVIOR_DISABLED_EXT"])
    if full:
        check(root, "src/panfrost/compiler/bifrost/bi_ra.c",
              ["[MT6985-V13] LCRA baseline"], ["lcra_flush_pending", "bi_update_lcra"])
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
