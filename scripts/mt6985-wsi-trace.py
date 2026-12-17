#!/usr/bin/env python3
"""Instrument and repair RC3 Android WSI; keep kernel import flags unchanged."""
import argparse
from pathlib import Path

MARK = "MT6985-WSI"
INCLUDE = '#include "vk_object.h"'
HELPER = '''
#include "util/log.h"

/* First eight errors per call site, then powers of two. No handle addresses. */
static void
mt6985_wsi_trace(const char *stage, int result, unsigned image,
                 unsigned width, unsigned height, unsigned *counter)
{
   if (result == 0)
      return;
   unsigned n = __atomic_add_fetch(counter, 1, __ATOMIC_RELAXED);
   if (n <= 8 || (n & (n - 1)) == 0)
      mesa_loge("[MT6985-WSI] stage=%s result=%d image=%u size=%ux%u count=%u",
                stage, result, image, width, height, n);
}
'''
STAGES = {
    "CreateImage": "result = dev->dispatch_table.CreateImage(device, &ici, pAllocator, &chain->images[i].base.image);",
    "GetAndroidHardwareBufferPropertiesANDROID": "result = panvk_GetAndroidHardwareBufferPropertiesANDROID(device, chain->images[i].ahb, &ahb_props);",
    "AllocateMemory": "result = dev->dispatch_table.AllocateMemory(device, &mai, pAllocator, &chain->images[i].base.memory);",
    "BindImageMemory2": "result = dev->dispatch_table.BindImageMemory2(device, 1, &bmi);",
}

def replace_one(src, needle, replacement):
    if src.count(needle) != 1:
        raise ValueError(f"Expected exactly one RC3 match: {needle}")
    return src.replace(needle, replacement, 1)

def instrument(src):
    if MARK in src:
        raise ValueError("Already instrumented")
    src = replace_one(src, INCLUDE, INCLUDE + "\n" + HELPER)
    for stage, call in STAGES.items():
        name = "mt6985_count_" + stage
        extra = (f"\n      static unsigned {name};"
                 f'\n      mt6985_wsi_trace("{stage}", (int)result, i,'
                 "\n                       pCreateInfo->imageExtent.width,"
                 "\n                       pCreateInfo->imageExtent.height,"
                 f" &{name});")
        src = replace_one(src, call, call + extra)
    return src


# MT6985 device trace: mapper reports one plane, then fd property lookup fails.
# RC3 android/008 documents auxiliary descriptors before the image dma-buf.
# Only recover when the first descriptor is unseekable and exactly one
# other descriptor matches the mapper's full allocation size. Keep layout
# and all kernel import flags unchanged. No speculative multi-plane mapping.
FD_ANCHOR = "      fds[i] = raw->data[fd_index];"
FD_FIX = r'''      if (planes == 1 && i == 0) {
         off_t original_size = lseek(raw->data[fd_index], 0, SEEK_END);
         if (original_size < 0 && raw->numFds > 1) {
            /* Mapper allocation may describe the unpadded image payload.
             * Accept only an unambiguous exact or page-rounded candidate.
             * Preserve stride, offsets and modifier; never truncate a fd. */
            long page = sysconf(_SC_PAGESIZE);
            uint64_t rounded = allocation;
            if (page > 0 && allocation <= UINT64_MAX - ((uint64_t)page - 1))
               rounded = ((allocation + (uint64_t)page - 1) /
                          (uint64_t)page) * (uint64_t)page;
            int candidate = -1;
            unsigned matches = 0;
            static unsigned mt6985_fd_count;
            unsigned n = __atomic_add_fetch(&mt6985_fd_count, 1, __ATOMIC_RELAXED);
            bool trace = n <= 8 || (n & (n - 1)) == 0;
            for (int j = 0; j < raw->numFds; j++) {
               off_t size = lseek(raw->data[j], 0, SEEK_END);
               if (trace)
                  mesa_logi("[MT6985-V13] fd candidate index=%d size=%lld allocation=%llu rounded=%llu page=%ld count=%u",
                            j, (long long)size, (unsigned long long)allocation,
                            (unsigned long long)rounded, page, n);
               if (size > 0 && ((uint64_t)size == allocation ||
                                (uint64_t)size == rounded)) {
                  candidate = j;
                  matches++;
               }
            }
            if (trace)
               mesa_logi("[MT6985-WSI] native-fd original_size=%lld allocation=%llu matches=%u selected=%d build=V13",
                         (long long)original_size, (unsigned long long)allocation,
                         matches, matches == 1 ? candidate : fd_index);
            if (matches == 1)
               fd_index = candidate;
            else {
               rc = -EINVAL;
               break;
            }
         }
      }
      fds[i] = raw->data[fd_index];'''

def fix_native_fd(src):
    if "native-fd original_size" in src:
        raise ValueError("Already instrumented native fd")
    return replace_one(src, FD_ANCHOR, FD_FIX)



# Device round 2 (09:52): mapper selected fd index 1, but ANB import still
# queried handle->data[0] in pinned Mesa vk_android_import_anb_memory.
# Reuse the same validated mapper result for single-plane buffers when fd0
# is unseekable; never invent a layout or override memory type compatibility.
ANB_ANCHOR = "   int dma_buf_fd = anb->handle->data[0];"
ANB_FIX = r'''   int dma_buf_fd = anb->handle->data[0];
   if (lseek(dma_buf_fd, 0, SEEK_END) < 0) {
      struct u_gralloc_buffer_handle gr_handle = {
         .handle = anb->handle,
         .hal_format = anb->format,
         .pixel_stride = anb->stride,
      };
      struct u_gralloc_buffer_basic_info info = {0};
      struct u_gralloc *gralloc = vk_android_get_ugralloc();
      if (!gralloc ||
          u_gralloc_get_buffer_basic_info(gralloc, &gr_handle, &info) != 0 ||
          info.num_planes != 1 || info.fds[0] < 0 ||
          lseek(info.fds[0], 0, SEEK_END) <= 0)
         return VK_ERROR_INVALID_EXTERNAL_HANDLE;

      int selected = -1;
      for (int j = 0; j < anb->handle->numFds; j++) {
         if (anb->handle->data[j] == info.fds[0]) {
            selected = j;
            break;
         }
      }
      if (selected < 0)
         return VK_ERROR_INVALID_EXTERNAL_HANDLE;
      dma_buf_fd = info.fds[0];
      static unsigned mt6985_anb_count;
      unsigned n = __atomic_add_fetch(&mt6985_anb_count, 1, __ATOMIC_RELAXED);
      if (n <= 8 || (n & (n - 1)) == 0)
         mesa_logi("[MT6985-WSI] ANB import selected=%d count=%u", selected, n);
   }'''

def fix_anb_import(src):
    if "ANB import selected" in src:
        raise ValueError("Already patched ANB import")
    return replace_one(src, ANB_ANCHOR, ANB_FIX)



# V3 hardware result, 2026-12-16 10:03:49–10:04:01:
# ANB import selected=1 and kbase DMA-BUF import succeeds; no CreateSwapchain
# or GetMemoryFdProperties errors. QueueSignalReleaseImageANDROID now fails
# with VK_ERROR_UNKNOWN (-13). Do not assume which internal stage returns it.
# Trace init/submit/copy/export; use a synchronous fallback ONLY on UNKNOWN
# from export after a successful actual queue submit and successful idle wait.
# This is a diagnostic tradeoff (serialization), not the final async fix.
RELEASE_START = "VKAPI_ATTR VkResult VKAPI_CALL\nvk_common_QueueSignalReleaseImageANDROID("
RELEASE_END = "\n#if ANDROID_API_LEVEL >= 26"
RELEASE_INIT = "   result = vk_anb_semaphore_init_once(queue, device);\n   if (result != VK_SUCCESS)\n      return result;"
RELEASE_SUBMIT = "   STACK_ARRAY_FINISH(wait_infos);\n   if (result != VK_SUCCESS)\n      return result;"
RELEASE_EXPORT = "   return device->dispatch_table.GetSemaphoreFdKHR(vk_device_to_handle(device),\n                                                   &get_fd, pNativeFenceFd);"
RELEASE_HELPER = "static void\nmt6985_release_trace(const char *stage, VkResult result, unsigned *counter)\n{\n   unsigned n = __atomic_add_fetch(counter, 1, __ATOMIC_RELAXED);\n   if (n <= 8 || (n & (n - 1)) == 0)\n      mesa_logi(\"[MT6985-WSI] release stage=%s result=%d count=%u build=V13\",\n                stage, (int)result, n);\n}\n\n"
RELEASE_INIT_FIX = "   result = vk_anb_semaphore_init_once(queue, device);\n   if (result != VK_SUCCESS) {\n      static unsigned init_errors;\n      mt6985_release_trace(\"init\", result, &init_errors);\n      return result;\n   }"
RELEASE_SUBMIT_FIX = "   STACK_ARRAY_FINISH(wait_infos);\n   if (result != VK_SUCCESS) {\n      static unsigned submit_errors;\n      mt6985_release_trace(device->copy_sync_payloads ? \"copy\" : \"submit\",\n                           result, &submit_errors);\n      return result;\n   }"
RELEASE_EXPORT_FIX = "   int exported_fd = -1;\n   result = device->dispatch_table.GetSemaphoreFdKHR(vk_device_to_handle(device),\n                                                     &get_fd, &exported_fd);\n   if (result == VK_SUCCESS) {\n      *pNativeFenceFd = exported_fd;\n      return VK_SUCCESS;\n   }\n\n   static unsigned export_errors;\n   mt6985_release_trace(\"export\", result, &export_errors);\n   /* GetSemaphoreFd may have exported an fd before failing to reset the\n    * private semaphore. Do not hand an fd from a failed operation to Android. */\n   if (exported_fd >= 0)\n      close(exported_fd);\n\n   /* Only recover the observed UNKNOWN error after a real, successful\n    * QueueSubmit2. Never claim completion after a failed submit or copy.\n    * AOSP allows -1 when the queue is idle and the waits are complete.\n    * https://source.android.com/docs/core/graphics/implement-vulkan */\n   if (result != VK_ERROR_UNKNOWN || device->copy_sync_payloads != NULL)\n      return result;\n\n   result = device->dispatch_table.QueueWaitIdle(_queue);\n   static unsigned idle_results;\n   mt6985_release_trace(\"wait-idle\", result, &idle_results);\n   if (result != VK_SUCCESS)\n      return result;\n\n   /* The queue no longer references this private semaphore; replace it\n    * rather than reusing a possibly still-signaled payload. */\n   device->dispatch_table.DestroySemaphore(vk_device_to_handle(device),\n                                           queue->anb_semaphore, NULL);\n   queue->anb_semaphore = VK_NULL_HANDLE;\n   *pNativeFenceFd = -1;\n   return VK_SUCCESS;"

def fix_release(src):
    if "mt6985_release_trace" in src:
        raise ValueError("Already patched release")
    if src.count(RELEASE_START) != 1:
        raise ValueError("Expected exactly one native release function")
    start = src.index(RELEASE_START)
    end = src.index(RELEASE_END, start)
    fn = src[start:end]
    fn = replace_one(fn, RELEASE_INIT, RELEASE_INIT_FIX)
    fn = replace_one(fn, RELEASE_SUBMIT, RELEASE_SUBMIT_FIX)
    fn = replace_one(fn, RELEASE_EXPORT, RELEASE_EXPORT_FIX)
    return src[:start] + RELEASE_HELPER + fn + src[end:]

def test_release():
    fixture = RELEASE_START + "\\n" + RELEASE_INIT + "\\n" + RELEASE_SUBMIT + "\\n" + RELEASE_EXPORT + RELEASE_END
    out = fix_release(fixture)
    assert out.count("QueueWaitIdle(_queue)") == 1
    assert out.index("result = device->dispatch_table.QueueWaitIdle") < out.index("queue->anb_semaphore = VK_NULL_HANDLE")
    assert out.index("queue->anb_semaphore = VK_NULL_HANDLE") < out.index("*pNativeFenceFd = -1")
    assert "if (result != VK_ERROR_UNKNOWN || device->copy_sync_payloads != NULL)" in out
    try:
        fix_release(out)
    except ValueError:
        pass
    else:
        raise AssertionError("Double release application not rejected")
    print("MT6985 release fixture: PASS")



# V4 device log 2026-12-16 10:22:01: 93 release failures, stage=copy,
# VK_ERROR_UNKNOWN; no native memory import or swapchain creation failures.
# Pinned panvk_vX_device.c sets the DRM callback unconditionally, although
# RC3 Kbase exposes kbase_cpu_sync, not vk_drm_syncobj. The Mesa runtime
# already selects QueueSubmit2 when copy_sync_payloads is NULL.
# Keep the DRM callback unchanged on DRM devices; do not retry failed waits.
KBASE_COPY_ANCHOR = "   device->vk.copy_sync_payloads = vk_drm_syncobj_copy_payloads;"
KBASE_COPY_FIX = "   device->vk.copy_sync_payloads = vk_drm_syncobj_copy_payloads;\n#ifdef HAVE_PAN_KMOD_KBASE\n   /* Kbase CPU syncs are not DRM syncobjs. Use the runtime's ordered\n    * QueueSubmit2 path rather than casting them to DRM sync objects. */\n   if (physical_device->kbase_node_path[0])\n      device->vk.copy_sync_payloads = NULL;\n#endif"

def fix_kbase_copy(src):
    if "Kbase CPU syncs are not DRM syncobjs" in src:
        raise ValueError("Already patched Kbase copy dispatch")
    return replace_one(src, KBASE_COPY_ANCHOR, KBASE_COPY_FIX)

def test_kbase_copy():
    out = fix_kbase_copy(KBASE_COPY_ANCHOR)
    assert out.count("vk_drm_syncobj_copy_payloads;") == 1
    assert out.count("device->vk.copy_sync_payloads = NULL;") == 1
    assert "#ifdef HAVE_PAN_KMOD_KBASE" in out
    assert "if (physical_device->kbase_node_path[0])" in out
    try:
        fix_kbase_copy(out)
    except ValueError:
        pass
    else:
        raise AssertionError("Double Kbase copy application not rejected")
    print("MT6985 Kbase copy dispatch fixture: PASS")



# V6 diagnostic, 2026-12-16 10:52:43: forced client composition causes
# simultaneous vendor Mali CPU queue errors, CSF exception 0x88 in
# three PanVK groups, then VK_ERROR_DEVICE_LOST and graceful game exit.
# 0x88 is GPU_SHAREABILITY_FAULT in ARM CSF regmap. Normal HWC output
# is corrupt while screenshot is correct. Neither proves a fence race.
# Isolate cross-driver async release only; retain V5 import/layout and
# no kernel flag changes. Expect possible throughput loss.
SYNC_RELEASE_ANCHOR = "   const VkSemaphoreSubmitInfo signal_info = {"
SYNC_RELEASE_FIX = "   /* MT6985 V6: isolate asynchronous cross-driver release fences.\n    * The Kbase device has copy_sync_payloads disabled by fix_kbase_copy.\n    * Consume the original waits once, without an exportable semaphore,\n    * and return an already-signaled Android fence only after queue idle.\n    * This is a conservative diagnostic, not a claim of cache coherency. */\n   if (device->copy_sync_payloads == NULL) {\n      const VkSubmitInfo2 wait_submit = {\n         .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO_2,\n         .waitSemaphoreInfoCount = waitSemaphoreCount,\n         .pWaitSemaphoreInfos = wait_infos,\n      };\n      result = device->dispatch_table.QueueSubmit2(_queue, 1, &wait_submit,\n                                                   VK_NULL_HANDLE);\n      STACK_ARRAY_FINISH(wait_infos);\n      static unsigned submit_results;\n      mt6985_release_trace(\"sync-submit\", result, &submit_results);\n      if (result != VK_SUCCESS)\n         return result;\n      result = device->dispatch_table.QueueWaitIdle(_queue);\n      static unsigned idle_results;\n      mt6985_release_trace(\"sync-idle\", result, &idle_results);\n      if (result != VK_SUCCESS)\n         return result;\n      *pNativeFenceFd = -1;\n      return VK_SUCCESS;\n   }\n   const VkSemaphoreSubmitInfo signal_info = {"

def fix_sync_release(src):
    if "MT6985 V6: isolate" in src:
        raise ValueError("Already patched synchronous release")
    start = src.index(RELEASE_START)
    end = src.index(RELEASE_END, start)
    return src[:start] + replace_one(src[start:end], SYNC_RELEASE_ANCHOR, SYNC_RELEASE_FIX) + src[end:]

def test_sync_release():
    fixture = RELEASE_START + "\n" + SYNC_RELEASE_ANCHOR + "\n" + RELEASE_END
    out = fix_sync_release(fixture)
    assert out.count("sync-submit") == 1
    assert out.count("sync-idle") == 1
    assert out.count("STACK_ARRAY_FINISH(wait_infos)") == 1
    assert out.index("QueueSubmit2") < out.index("QueueWaitIdle") < out.index("*pNativeFenceFd = -1")
    assert out.count("if (result != VK_SUCCESS)") == 2
    assert "if (device->copy_sync_payloads == NULL)" in out
    try:
        fix_sync_release(out)
    except ValueError:
        pass
    else:
        raise AssertionError("Double sync release application not rejected")
    print("MT6985 synchronous release fixture: PASS")



# V7 hardware: AFBC 0x0800000000000072, 60 FPS, sync-idle success,
# no CPU-readable request marker in 29003 lines. Identical package names
# could cause stale loading; tag V8 in binary and package metadata.
# Reference: https://github.com/mamcjr/Swap2-Native/blob/main/dm/gfx/vk_android/vka_dev.c
# Reference: https://github.com/JimVulkan/mali-panvk/blob/main/src/vulkan/runtime/vk_android.c
# Use CPU read AND write as in these projects. No arbitrary modifier override;
# keep V6 ordered release. Do not infer linear layout until mapper confirms.
GRALLOC0_ANCHOR = "   return setup_gralloc0_usage(format, imageUsage, grallocUsage);"
GRALLOC0_FIX = "   VkResult result = setup_gralloc0_usage(format, imageUsage, grallocUsage);\n   if (result != VK_SUCCESS)\n      return result;\n   if (mt6985_gralloc_linear())\n      *grallocUsage |= GRALLOC_USAGE_SW_READ_RARELY |\n                       GRALLOC_USAGE_SW_WRITE_RARELY;\n   mesa_logi(\"[MT6985-V8] gralloc0 usage=0x%x linear_request=%d\",\n             (unsigned)*grallocUsage, mt6985_gralloc_linear());\n   return VK_SUCCESS;"
GRALLOC1_ANCHOR = "   /* for front buffer rendering */\n   if (swapchainImageUsage & VK_SWAPCHAIN_IMAGE_USAGE_SHARED_BIT_ANDROID)"
GRALLOC1_FIX = "   /* Match JimVulkan's CPU read/write request, without rewriting metadata.\n    * Only the ordinary swapchain path is changed in this diagnostic. */\n   const bool linear = mt6985_gralloc_linear() &&\n      !(swapchainImageUsage & VK_SWAPCHAIN_IMAGE_USAGE_SHARED_BIT_ANDROID);\n   if (linear) {\n      *grallocConsumerUsage |= GRALLOC1_CONSUMER_USAGE_CPU_READ;\n      *grallocProducerUsage |= GRALLOC1_PRODUCER_USAGE_CPU_WRITE;\n   }\n   mesa_logi(\"[MT6985-V8] gralloc1 consumer=0x%llx producer=0x%llx linear_request=%d\",\n             (unsigned long long)*grallocConsumerUsage,\n             (unsigned long long)*grallocProducerUsage, linear);\n\n   /* for front buffer rendering */\n   if (swapchainImageUsage & VK_SWAPCHAIN_IMAGE_USAGE_SHARED_BIT_ANDROID)"
GRALLOC_HELPER_ANCHOR = "static VkResult\nsetup_gralloc0_usage("
GRALLOC_HELPER_FIX = "/* Default on for this MT6985-only diagnostic package, independent of the\n * release-copy callback. An app may explicitly opt out before creation. */\nstatic bool\nmt6985_gralloc_linear(void)\n{\n   const char *env = getenv(\"MESA_GRALLOC_LINEAR\");\n   return !env || !env[0] || env[0] != '0';\n}\n\nstatic VkResult\nsetup_gralloc0_usage("

def fix_gralloc_usage(src):
    if "[MT6985-V8] gralloc0" in src:
        raise ValueError("Already patched gralloc usage")
    src = replace_one(src, "#include <unistd.h>", "#include <stdlib.h>\\n#include <unistd.h>".replace("\\n", "\n")) if "#include <stdlib.h>" not in src else src
    src = replace_one(src, GRALLOC_HELPER_ANCHOR, GRALLOC_HELPER_FIX)
    return replace_one(replace_one(src, GRALLOC0_ANCHOR, GRALLOC0_FIX),
                       GRALLOC1_ANCHOR, GRALLOC1_FIX)

def test_gralloc_usage():
    out = fix_gralloc_usage("#include <unistd.h>\n" + GRALLOC_HELPER_ANCHOR + "\n" + GRALLOC0_ANCHOR + "\n" + GRALLOC1_ANCHOR)
    for flag in ("GRALLOC_USAGE_SW_READ_RARELY", "GRALLOC_USAGE_SW_WRITE_RARELY",
                 "GRALLOC1_CONSUMER_USAGE_CPU_READ", "GRALLOC1_PRODUCER_USAGE_CPU_WRITE"):
        assert out.count(flag) == 1
    assert out.count("[MT6985-V8] gralloc") == 2
    assert 'getenv("MESA_GRALLOC_LINEAR")' in out
    assert "copy_sync_payloads" not in out
    assert "!(swapchainImageUsage & VK_SWAPCHAIN_IMAGE_USAGE_SHARED_BIT_ANDROID)" in out
    try:
        fix_gralloc_usage(out)
    except ValueError:
        pass
    else:
        raise AssertionError("Double gralloc application not rejected")
    print("MT6985 V8 CPU read/write swapchain fixture: PASS")


# V8 device log 2026-12-16: build=V8 present 30 times, no legacy
# gralloc callback markers, mapper AFBC 0x0800000000000072, 1024
# successful serialized releases, same corrupt physical screen.
# AOSP getProducerUsage prioritizes GetPhysicalDeviceImageFormatProperties2
# with VkAndroidHardwareBufferUsageANDROID over legacy callbacks.
# https://android.googlesource.com/platform/frameworks/native/+/refs/heads/main/vulkan/libvulkan/swapchain.cpp
# Pinned Mesa itself documents Android 16/17's AHB usage query here.
# Apply CPU read/write preference in shared AHB query/allocation helper
# only for ordinary 8-bit RGBA/BGRA render/transfer-dst images.
# No change to returned mapper metadata or external import rules.
AHB_USAGE_ANCHOR = "   if (force_linear)\n      ahb_usage |= AHARDWAREBUFFER_USAGE_CPU_WRITE_RARELY;\n\n   return ahb_usage;"
AHB_USAGE_FIX = "   if (force_linear)\n      ahb_usage |= AHARDWAREBUFFER_USAGE_CPU_WRITE_RARELY;\n\n   /* Android 16 uses the AHB image-format query before legacy gralloc\n    * usage callbacks. Apply the same preference to allocation and query\n    * for ordinary RGBA8 window-like images, not protected or depth images. */\n   const bool mt6985_window_color =\n      (vk_format == VK_FORMAT_R8G8B8A8_UNORM ||\n       vk_format == VK_FORMAT_R8G8B8A8_SRGB ||\n       vk_format == VK_FORMAT_B8G8R8A8_UNORM ||\n       vk_format == VK_FORMAT_B8G8R8A8_SRGB) &&\n      (vk_usage & (VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT |\n                   VK_IMAGE_USAGE_TRANSFER_DST_BIT)) &&\n      !(vk_create & (VK_IMAGE_CREATE_PROTECTED_BIT |\n                     VK_IMAGE_CREATE_CUBE_COMPATIBLE_BIT));\n   if (mt6985_gralloc_linear() && mt6985_window_color)\n      ahb_usage |= AHARDWAREBUFFER_USAGE_CPU_READ_RARELY |\n                   AHARDWAREBUFFER_USAGE_CPU_WRITE_RARELY;\n\n   return ahb_usage;"
AHB_QUERY_ANCHOR = "   const uint64_t ahb_usage = vk_image_format_info_to_ahb_usage(info);\n   if (!vk_ahb_probe_format(ahb_format, ahb_usage)) {"
AHB_QUERY_FIX = "   const uint64_t ahb_usage = vk_image_format_info_to_ahb_usage(info);\n   static unsigned mt6985_ahb_queries;\n   unsigned n = __atomic_add_fetch(&mt6985_ahb_queries, 1, __ATOMIC_RELAXED);\n   if (n <= 32 || (n & (n - 1)) == 0)\n      mesa_logi(\"[MT6985-V9] AHB usage query format=%u ahb_format=%u usage=0x%llx vk_usage=0x%llx count=%u\",\n                (unsigned)info->format, (unsigned)ahb_format,\n                (unsigned long long)ahb_usage,\n                (unsigned long long)vk_image_format_info_2_usage(info), n);\n   if (!vk_ahb_probe_format(ahb_format, ahb_usage)) {"

def fix_ahb_usage(src):
    if "[MT6985-V9] AHB usage query" in src:
        raise ValueError("Already patched AHB usage")
    return replace_one(replace_one(src, AHB_USAGE_ANCHOR, AHB_USAGE_FIX),
                       AHB_QUERY_ANCHOR, AHB_QUERY_FIX)

def test_ahb_usage():
    out = fix_ahb_usage(AHB_USAGE_ANCHOR + "\n" + AHB_QUERY_ANCHOR)
    assert out.count("AHARDWAREBUFFER_USAGE_CPU_READ_RARELY") == 1
    assert "VK_IMAGE_CREATE_PROTECTED_BIT" in out
    assert "VK_IMAGE_CREATE_CUBE_COMPATIBLE_BIT" in out
    assert "VK_IMAGE_USAGE_TRANSFER_DST_BIT" in out
    assert "mt6985_gralloc_linear() && mt6985_window_color" in out
    assert out.count("vk_image_format_info_to_ahb_usage(info)") == 1
    assert out.count("vk_ahb_probe_format(ahb_format, ahb_usage)") == 1
    assert "[MT6985-V9] AHB usage query" in out
    try:
        fix_ahb_usage(out)
    except ValueError:
        pass
    else:
        raise AssertionError("Double AHB usage application not rejected")
    print("MT6985 V9 modern Android AHB usage fixture: PASS")



# V12: remove only the three coupled LCRA performance patches after the
# pinned RC3 series has applied.  The V10 ELF maps the Scudo abort to free()
# in the nodearray cleanup of bi_register_allocate; this is a targeted
# rollback, not a proven origin of the corruption.
RA_ROLLBACK = (
    "164-ra-keep-lcra-rows-sparse-up-to-a-quarter-of-nodes.patch",
    "161-ra-update-lcra-constraints-after-spilling.patch",
    "160-ra-build-lcra-constraints-once-per-pass-cheaply.patch",
)
RA_PATH = "src/panfrost/compiler/bifrost/bi_ra.c"
RA_ENTRY = "bi_register_allocate(bi_context *ctx)\n{"
RA_LOG = r'''bi_register_allocate(bi_context *ctx)
{
   if (ctx->ssa_alloc >= 8192) {
      static unsigned mt6985_ra_large;
      unsigned n = __atomic_add_fetch(&mt6985_ra_large, 1, __ATOMIC_RELAXED);
      if (n <= 16 || (n & (n - 1)) == 0)
         mesa_logi("[MT6985-V13] LCRA baseline nodes=%u arch=%u count=%u",
                   ctx->ssa_alloc, ctx->arch, n);
   }'''

def trace_ra_baseline(src):
    for removed in ("lcra_flush_pending", "bi_update_lcra"):
        if removed in src:
            raise ValueError("RA rollback incomplete: " + removed)
    if "[MT6985-V13] LCRA baseline" in src:
        raise ValueError("RA trace already applied")
    if '#include "util/log.h"' not in src:
        src = replace_one(src, '#include "util/u_memory.h"',
                          '#include "util/u_memory.h"\n#include "util/log.h"')
    return replace_one(src, RA_ENTRY, RA_LOG)

def ra_patch_paths():
    root = Path(__file__).resolve().parents[1] / "patches" / "csf-v11"
    patches = [root / name for name in RA_ROLLBACK]
    expected = "diff --git a/" + RA_PATH + " b/" + RA_PATH
    for patch in patches:
        headers = [line for line in patch.read_text().splitlines()
                   if line.startswith("diff --git ")]
        if headers != [expected]:
            raise ValueError("RA rollback patch scope changed: " + str(patch))
    return patches

# Restrict this diagnostic to the GPU ID reported in both loader probes.
VERTEX_DEFAULT = "(PAN_ARCH >= 9 && instance->drirc.misc.enable_vertex_pipeline_stores_atomics) ||"
VERTEX_PROBE = """const bool mt_target = device->kmod.dev->props.gpu_id == 0xb8a21020u;
   const bool mt_vertex = (PAN_ARCH >= 9 &&
                           instance->drirc.misc.enable_vertex_pipeline_stores_atomics) ||
                          instance->drirc.misc.force_enable_shader_atomics;
   if (mt_target)
      mesa_logi("MT6985 V14.7 vertexStores=%u forced=%u",
                (unsigned)mt_vertex, (unsigned)instance->drirc.misc.force_enable_shader_atomics);

   *features = (struct vk_features){"""

def vertex_control(s):
    s = replace_one(s, VERTEX_DEFAULT + "\n         instance->drirc.misc.force_enable_shader_atomics,", "mt_vertex,")
    s = replace_one(s, "*features = (struct vk_features){", VERTEX_PROBE)
    return '#include "util/log.h"\n' + s

def compact_ssa(src):
    # Both vectors have the same lifetime. Only the base is an owner.
    src = replace_one(src, """      ralloc_free(block->ssa_live_in);
      ralloc_free(block->ssa_live_out);

      block->ssa_live_in = rzalloc_array(block, BITSET_WORD, words);
      block->ssa_live_out = rzalloc_array(block, BITSET_WORD, words);""",
        """      ralloc_free(block->ssa_live_in);
      /* MT6985 paired SSA masks. Keep a valid base for zero-word passes. */
      block->ssa_live_in = rzalloc_array(block, BITSET_WORD,
                                        2 * (size_t)MAX2(words, 1u));
      if (!block->ssa_live_in)
         abort();
      block->ssa_live_out = block->ssa_live_in + words;""")
    # Edge propagation overwrites all words before use and does not
    # retain the temporary. Reuse it across the fixed-point iteration.
    src = replace_one(src, "   /* Iterate the work list */",
        """   BITSET_WORD *mt_edge = NULL;
   /* Iterate the work list */""")
    src = replace_one(src, "         BITSET_WORD *live = ralloc_array(blk, BITSET_WORD, words);",
        """         if (!mt_edge) {
            mt_edge = ralloc_array(ctx, BITSET_WORD, MAX2(words, 1u));
            if (!mt_edge)
               abort();
         }
         BITSET_WORD *live = mt_edge;""")
    return replace_one(src, "   u_worklist_fini(&worklist);",
                       "   ralloc_free(mt_edge);\n   u_worklist_fini(&worklist);")

def trace_cleanup(src):
    src = replace_one(src, "   bi_register_allocate(ctx);", """   if (ctx->stage == MESA_SHADER_COMPUTE && ctx->ssa_alloc >= 4096) {
      uint64_t mt_id = 0;
      memcpy(&mt_id, &nir->info.source_blake3, sizeof(mt_id));
      mesa_logi("MT6985 V14.6 pre-RA hash64=%016llx nodes=%u blocks=%u",
                (unsigned long long)mt_id, (unsigned)ctx->ssa_alloc,
                (unsigned)ctx->num_blocks);
   }
   bi_register_allocate(ctx);""")
    src = replace_one(src, '#include "util/u_hexdump.h"',
                      '#include "util/u_hexdump.h"\n#include "util/log.h"')
    return replace_one(src, "   ralloc_free(ctx);", """   const bool mt_trace = ctx->stage == MESA_SHADER_COMPUTE &&
                         (ctx->ssa_alloc >= 8192 || ctx->info.tls_size >= 1024);
   if (mt_trace)
      mesa_logi("MT6985 V14.6 compute cleanup begin nodes=%u tls=%u blocks=%u",
                (unsigned)ctx->ssa_alloc, (unsigned)ctx->info.tls_size,
                (unsigned)ctx->num_blocks);
   ralloc_free(ctx);
   if (mt_trace)
      mesa_logi("MT6985 V14.6 compute cleanup end");""")

def rollback_ra(mesa):
    import subprocess
    target = mesa / RA_PATH
    before = target.read_bytes()
    if not all(token in before for token in
               (b"lcra_flush_pending", b"bi_update_lcra")):
        raise ValueError("unexpected RC3 register allocator; refuse rollback")
    # Each reverse must match the pinned, fully patched tree. Restore the
    # original source on any failure; do not build a half-reverted compiler.
    try:
        for patch in ra_patch_paths():
            cmd = ["git", "-C", str(mesa.resolve()), "apply", "--reverse"]
            subprocess.run(cmd + ["--check", str(patch)], check=True)
            subprocess.run(cmd + [str(patch)], check=True)
        target.write_text(trace_ra_baseline(target.read_text()))
        compiler = target.with_name("bifrost_compile.c")
        compiler.write_text(trace_cleanup(compiler.read_text()))
        live = target.with_name("bi_liveness.c")
        live.write_text(compact_ssa(live.read_text()))
    except BaseException:
        target.write_bytes(before)
        raise
    print("MT6985 V13: reverted LCRA patches 164, 161, 160 only")

def test_ra_baseline():
    assert len(ra_patch_paths()) == 3
    sample = "*features = (struct vk_features){\n" + VERTEX_DEFAULT + "\n         instance->drirc.misc.force_enable_shader_atomics,"
    assert "mt_vertex," in vertex_control(sample) and "!mt_target" not in vertex_control(sample)
    for bad in ("", sample * 2, vertex_control(sample)):
        try:
            vertex_control(bad)
        except ValueError:
            continue
        raise AssertionError("vertex feature drift accepted")
    fixture = '#include "util/u_memory.h"\n' + RA_ENTRY + "\n}"
    out = trace_ra_baseline(fixture)
    assert out.count("[MT6985-V13] LCRA baseline") == 1
    assert out.count('#include "util/log.h"') == 1
    assert "ctx->ssa_alloc >= 8192" in out
    for broken in (out, fixture + "\nlcra_flush_pending", fixture + "\nbi_update_lcra"):
        try:
            trace_ra_baseline(broken)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid RA state accepted")
    print("MT6985 V13 RA rollback scope and trace fixture: PASS")



# Adapt upstream 194 to the actual RC3 tree, after all numbered patches.
# The later clip/viewport header does not exist in RC3. The four enum
# values are identical to the upstream fix; use an inline initializer.
DEPTH_OLD = '''      "panvk-depth-bounds-fs");
   b.shader->info.internal = true;

   const struct vk_pipeline_robustness_state rs = {0};'''
DEPTH_NEW = '''      "panvk-depth-bounds-fs");
   b.shader->info.internal = true;

   const struct vk_pipeline_robustness_state rs = {
      .images = VK_PIPELINE_ROBUSTNESS_IMAGE_BEHAVIOR_DISABLED_EXT,
      .storage_buffers = VK_PIPELINE_ROBUSTNESS_BUFFER_BEHAVIOR_DISABLED_EXT,
      .uniform_buffers = VK_PIPELINE_ROBUSTNESS_BUFFER_BEHAVIOR_DISABLED_EXT,
      .vertex_inputs = VK_PIPELINE_ROBUSTNESS_BUFFER_BEHAVIOR_DISABLED_EXT,
   };'''

# 059 documented sporadic CTS DEVICE_LOST on G615 with GPU waits enabled.
# 103 switched this optimization back on. Restore the conservative
# default in this MT6985 build only, retain the environment opt-in.
WAIT_OLD = '''DEBUG_GET_ONCE_BOOL_OPTION(kbase_gpu_semaphore_waits,
                           "PANVK_KBASE_GPU_SEMAPHORE_WAITS", true)'''
WAIT_NEW = '''/* MT6985 V13: CPU semaphore waits by default; opt into GPU waits
 * with PANVK_KBASE_GPU_SEMAPHORE_WAITS=1 after device validation. */
DEBUG_GET_ONCE_BOOL_OPTION(kbase_gpu_semaphore_waits,
                           "PANVK_KBASE_GPU_SEMAPHORE_WAITS", false)'''
# The opt-in fast path reads a GPU-written CPU-cached sequence cell.
# Use the same cache invalidation as upstream 107 before comparing it.
SEQ_OLD = '''         for (uint32_t i = 0; owner && i < PANVK_SUBQUEUE_COUNT; i++) {
            if (targets[i] <= kbase_subqueue_seqno_cell(queue, i)->seqno)
               continue;'''
SEQ_NEW = '''         for (uint32_t i = 0; owner && i < PANVK_SUBQUEUE_COUNT; i++) {
            kbase_cache_invalidate_range(
               (const void *)kbase_subqueue_seqno_cell(queue, i),
               kbase_seqno_stride());
            if (targets[i] <= kbase_subqueue_seqno_cell(queue, i)->seqno)
               continue;'''

def v13_depth(src):
    return replace_one(src, DEPTH_OLD, DEPTH_NEW)

def v13_queue(src):
    return replace_one(replace_one(src, WAIT_OLD, WAIT_NEW), SEQ_OLD, SEQ_NEW)

def v13_stability(mesa):
    shader = mesa / "src/panfrost/vulkan/panvk_vX_shader.c"
    queue = mesa / "src/panfrost/vulkan/csf/panvk_vX_gpu_queue.c"
    # Check all anchors before writing either source.
    new_shader = v13_depth(shader.read_text())
    new_queue = v13_queue(queue.read_text())
    shader.write_text(new_shader)
    queue.write_text(new_queue)
    print("MT6985 V13: RC3 internal shader robustness, conservative CPU waits, coherent GPU-wait reads")

def test_v13_stability():
    depth = v13_depth(DEPTH_OLD)
    for field in ("images", "storage_buffers", "uniform_buffers", "vertex_inputs"):
        assert depth.count("." + field + " = VK_PIPELINE_ROBUSTNESS_") == 1
    assert "rs = {0}" not in depth
    queue = v13_queue(WAIT_OLD + "\n" + SEQ_OLD)
    assert '"PANVK_KBASE_GPU_SEMAPHORE_WAITS", false)' in queue
    assert queue.index("kbase_cache_invalidate_range(") < queue.index("if (targets[i]")
    for fn, invalid in ((v13_depth, depth), (v13_queue, queue),
                        (v13_depth, DEPTH_OLD + DEPTH_OLD),
                        (v13_queue, WAIT_OLD)):
        try:
            fn(invalid)
        except ValueError:
            pass
        else:
            raise AssertionError("V13 anchor validation failed")
    print("MT6985 V13 stability fixtures: PASS")



# Adapt upstream 220 (edb014e7ce9f554d9f5723a560043b3e3aeff4d4)
# to RC3 without the upstream unsynchronized static getenv cache.
# Vulkan requires external synchronization of each command pool. Only
# free objects on the free lists, after the common reset/trim succeeds.
POOL_OLD = '''VKAPI_ATTR VkResult VKAPI_CALL
panvk_ResetCommandPool(VkDevice _device, VkCommandPool commandPool,
                       VkCommandPoolResetFlags flags)
{
   VK_FROM_HANDLE(panvk_cmd_pool, pool, commandPool);

   const bool release_resources =
      (flags & VK_COMMAND_POOL_RESET_RELEASE_RESOURCES_BIT) != 0;
   if (release_resources) {
      panvk_bo_pool_cleanup(&pool->tls_big_bo_pool);
   }

   return vk_common_ResetCommandPool(_device, commandPool, flags);
}'''
POOL_NEW = '''/* MT6985 V13: release only cached, unused command-pool resources. */
static void
mt6985_release_free_pool_bos(struct panvk_cmd_pool *pool)
{
   panvk_bo_pool_cleanup(&pool->cs_bo_pool);
   panvk_bo_pool_cleanup(&pool->desc_bo_pool);
   panvk_bo_pool_cleanup(&pool->varying_bo_pool);
   panvk_bo_pool_cleanup(&pool->tls_bo_pool);
   panvk_bo_pool_cleanup(&pool->tls_big_bo_pool);

   list_for_each_entry_safe(struct panvk_cmd_pool_obj, obj, &pool->push_sets,
                            node) {
      list_del(&obj->node);
      vk_free(&pool->vk.alloc, obj);
   }
}

VKAPI_ATTR VkResult VKAPI_CALL
panvk_ResetCommandPool(VkDevice _device, VkCommandPool commandPool,
                       VkCommandPoolResetFlags flags)
{
   VK_FROM_HANDLE(panvk_cmd_pool, pool, commandPool);
   VkResult result = vk_common_ResetCommandPool(_device, commandPool, flags);

   if (result == VK_SUCCESS &&
       (flags & VK_COMMAND_POOL_RESET_RELEASE_RESOURCES_BIT))
      mt6985_release_free_pool_bos(pool);

   return result;
}

VKAPI_ATTR void VKAPI_CALL
panvk_TrimCommandPool(VkDevice _device, VkCommandPool commandPool,
                      VkCommandPoolTrimFlags flags)
{
   VK_FROM_HANDLE(panvk_cmd_pool, pool, commandPool);
   vk_common_TrimCommandPool(_device, commandPool, flags);
   mt6985_release_free_pool_bos(pool);
}'''

# The backend sets its atomic context-error latch when it consumes a
# CSF group error. V12 saw three fatal notifications, then waited 10 s.
# Honor the already-existing device-wide latch before accepting a
# completion and before reserving/emitting a new ring entry.
FAULT_WAIT_OLD = '''   int prev_error_type = 0xffffffff;
   while (true) {
      uint64_t insert ='''
FAULT_WAIT_NEW = '''   int prev_error_type = 0xffffffff;
   while (true) {
      if (kbase_kmod_csf_has_error(dev->kmod.dev)) {
         for (uint32_t i = 0; i < PANVK_SUBQUEUE_COUNT; i++)
            kbase_log_subqueue_state(queue, i, "fatal notification");
         return vk_queue_set_lost(&queue->vk,
                                  "kbase: fatal CSF notification while waiting");
      }
      uint64_t insert ='''
FAULT_EMIT_OLD = '''   VkResult result = kbase_subqueue_reserve_ring(queue, subqueue);
   if (result != VK_SUCCESS)
      return result;'''
FAULT_EMIT_NEW = '''   if (kbase_kmod_csf_has_error(dev->kmod.dev))
      return vk_queue_set_lost(&queue->vk,
                               "kbase: CSF error before ring emission");

   VkResult result = kbase_subqueue_reserve_ring(queue, subqueue);
   if (result != VK_SUCCESS)
      return result;
   if (kbase_kmod_csf_has_error(dev->kmod.dev))
      return vk_queue_set_lost(&queue->vk,
                               "kbase: CSF error during ring reservation");'''

def v13_pool(src):
    return replace_one(src, POOL_OLD, POOL_NEW)

def v13_fault(src):
    return replace_one(replace_one(src, FAULT_WAIT_OLD, FAULT_WAIT_NEW),
                       FAULT_EMIT_OLD, FAULT_EMIT_NEW)

def v13_memory_fault(mesa):
    pool = mesa / "src/panfrost/vulkan/panvk_cmd_pool.c"
    queue = mesa / "src/panfrost/vulkan/csf/panvk_vX_gpu_queue.c"
    p = v13_pool(pool.read_text())
    q = v13_fault(queue.read_text())
    pool.write_text(p)
    queue.write_text(q)
    print("MT6985 V13: explicit command pool release/trim and prompt fatal CSF propagation")

def test_v13_memory_fault():
    p = v13_pool(POOL_OLD)
    for name in ("cs", "desc", "varying", "tls", "tls_big"):
        assert p.count("panvk_bo_pool_cleanup(&pool->" + name + "_bo_pool)") == 1
    assert p.index("VkResult result = vk_common_ResetCommandPool") < p.index("if (result == VK_SUCCESS")
    assert p.index("vk_common_TrimCommandPool(_device") < p.rindex("mt6985_release_free_pool_bos(pool)")
    assert "getenv" not in p
    q = v13_fault(FAULT_WAIT_OLD + "\n" + FAULT_EMIT_OLD)
    assert q.count("kbase_kmod_csf_has_error(dev->kmod.dev)") == 3
    assert q.index("fatal CSF notification while waiting") < q.index("uint64_t insert =")
    assert q.index("CSF error before ring emission") < q.index("kbase_subqueue_reserve_ring(queue")
    assert q.index("kbase_subqueue_reserve_ring(queue") < q.index("CSF error during ring reservation")
    for fn, invalid in ((v13_pool, p), (v13_fault, q),
                        (v13_pool, POOL_OLD + POOL_OLD), (v13_fault, FAULT_WAIT_OLD)):
        try:
            fn(invalid)
        except ValueError:
            pass
        else:
            raise AssertionError("V13 memory/fault anchor validation failed")
    print("MT6985 V13 memory/fault fixtures: PASS")



# V13 fourth batch: bounds, ownership and concurrent notification reads.
# Keep the observed MediaTek 1.18 cookie/mmap semantics unchanged.
KBASE_IMPORT_SIZE_OLD = '''   const uint64_t bo_size = req.out.va_pages * page_size;
   /* SAME_VA and NEED_MMAP'''
KBASE_IMPORT_SIZE_NEW = '''   /* Reject invalid kernel sizes before multiplication or mmap. */
   if (!req.out.va_pages || req.out.va_pages > SIZE_MAX / page_size ||
       req.out.va_pages * page_size < size) {
      mesa_loge("MT6985 V13: invalid dma-buf import extent");
      struct kbase_ioctl_mem_free free_req = { .gpu_addr = req.out.gpu_va };
      ioctl(dev->fd, KBASE_IOCTL_MEM_FREE, &free_req);
      errno = EINVAL;
      goto err_close_dmabuf;
   }
   const uint64_t bo_size = req.out.va_pages * page_size;
   /* SAME_VA and NEED_MMAP'''
KBASE_DMA_SIZE_OLD = '''   struct dma_heap_allocation_data alloc = {
      .len = ALIGN_POT(size, page_size),'''
KBASE_DMA_SIZE_NEW = '''   if (!size || size > SIZE_MAX - (page_size - 1)) {
      errno = EINVAL;
      return NULL;
   }
   struct dma_heap_allocation_data alloc = {
      .len = ALIGN_POT(size, page_size),'''
KBASE_NATIVE_SIZE_OLD = '''   uint64_t va_pages = (size + page_size - 1) / page_size;

   struct kbase_kmod_bo *kbase_bo ='''
KBASE_NATIVE_SIZE_NEW = '''   if (!size || size > SIZE_MAX - (page_size - 1)) {
      errno = EINVAL;
      return NULL;
   }
   uint64_t va_pages = (size + page_size - 1) / page_size;

   struct kbase_kmod_bo *kbase_bo ='''
KBASE_VM_OLD = '''         struct kbase_kmod_bo *kbase_bo =
            container_of(op->map.bo, struct kbase_kmod_bo, base);
         uint64_t va = kbase_bo->gpu_va + op->map.bo_offset;'''
KBASE_VM_NEW = '''         if (!op->map.bo || op->map.bo->dev != vm->dev ||
             op->map.bo_offset < 0 || !op->va.size ||
             (uint64_t)op->map.bo_offset > op->map.bo->size ||
             op->va.size > op->map.bo->size - (uint64_t)op->map.bo_offset) {
            mesa_loge("MT6985 V13: invalid kbase BO map range");
            errno = EINVAL;
            return -1;
         }
         struct kbase_kmod_bo *kbase_bo =
            container_of(op->map.bo, struct kbase_kmod_bo, base);
         if (!kbase_bo->gpu_va ||
             (uint64_t)op->map.bo_offset > UINT64_MAX - kbase_bo->gpu_va ||
             op->va.size - 1 > UINT64_MAX - kbase_bo->gpu_va -
                                  (uint64_t)op->map.bo_offset) {
            mesa_loge("MT6985 V13: overflowing kbase GPU VA range");
            errno = EINVAL;
            return -1;
         }
         uint64_t va = kbase_bo->gpu_va + op->map.bo_offset;'''
# Use an atomic single-consumer guard only around the non-blocking
# readiness recheck and blocking read. Never hold it across the initial
# ppoll timeout. On this blocking fd, two threads can otherwise both
# observe POLLIN and the second read can hang indefinitely.
KBASE_EVENT_FIELD_OLD = '''   uint32_t csf_error;'''
KBASE_EVENT_FIELD_NEW = '''   uint32_t csf_error;
   uint32_t csf_event_reader; /* atomic, one blocking read at a time */'''
KBASE_EVENT_OLD = '''   struct base_csf_notification event;
   ssize_t rd;

   do {
      rd = read(dev->fd, &event, sizeof(event));
   } while (rd < 0 && errno == EINTR);

   if (rd < 0)
      return -1;

   if (rd != sizeof(event)) {
      errno = EIO;
      return -1;
   }

   return kbase_log_csf_notification(dev, &event);'''
KBASE_EVENT_NEW = '''   struct kbase_kmod_dev *kd =
      container_of(dev, struct kbase_kmod_dev, base);
   if (p_atomic_cmpxchg(&kd->csf_event_reader, 0, 1) != 0)
      return 0;

   /* Another consumer may have drained the notification since ppoll. */
   pfd.revents = 0;
   ret = poll(&pfd, 1, 0);
   if (ret <= 0 || !(pfd.revents & POLLIN)) {
      p_atomic_set(&kd->csf_event_reader, 0);
      return ret < 0 && errno != EINTR ? -1 : 0;
   }

   struct base_csf_notification event;
   ssize_t rd;
   do {
      rd = read(dev->fd, &event, sizeof(event));
   } while (rd < 0 && errno == EINTR);

   int result;
   if (rd < 0) {
      result = -1;
   } else if (rd != sizeof(event)) {
      errno = EIO;
      result = -1;
   } else {
      result = kbase_log_csf_notification(dev, &event);
   }
   p_atomic_set(&kd->csf_event_reader, 0);
   return result;'''
# Explicitly initialize the guard irrespective of allocator implementation.
KBASE_EVENT_INIT_OLD = '''   return &kbase_dev->base;'''
KBASE_EVENT_INIT_NEW = '''   p_atomic_set(&kbase_dev->csf_event_reader, 0);
   return &kbase_dev->base;'''
CACHE_GRAN_OLD = '''   uint64_t start = bo_offset & ~((uint64_t)util_cache_granularity() - 1);
   uint64_t end = ALIGN_POT(bo_offset + range, util_cache_granularity());'''
CACHE_GRAN_NEW = '''   /* cache_ops_null has granularity zero, even for kernel sync. */
   uint64_t granularity = util_has_cache_ops() ? util_cache_granularity() : 64;
   uint64_t start = bo_offset & ~(granularity - 1);
   uint64_t end = ALIGN_POT(bo_offset + range, granularity);'''

def v13_kbase_bounds(src):
    for old, new in ((KBASE_IMPORT_SIZE_OLD, KBASE_IMPORT_SIZE_NEW),
                     (KBASE_DMA_SIZE_OLD, KBASE_DMA_SIZE_NEW),
                     (KBASE_NATIVE_SIZE_OLD, KBASE_NATIVE_SIZE_NEW),
                     (KBASE_VM_OLD, KBASE_VM_NEW),
                     (KBASE_EVENT_FIELD_OLD, KBASE_EVENT_FIELD_NEW),
                     (KBASE_EVENT_OLD, KBASE_EVENT_NEW),
                     (KBASE_EVENT_INIT_OLD, KBASE_EVENT_INIT_NEW)):
        src = replace_one(src, old, new)
    return src

def v13_cache_granularity(src):
    return replace_one(src, CACHE_GRAN_OLD, CACHE_GRAN_NEW)

def v13_address_lifetime(mesa):
    kbase = mesa / "src/panfrost/lib/kmod/kbase_kmod.c"
    common = mesa / "src/panfrost/lib/kmod/pan_kmod.c"
    k = v13_kbase_bounds(kbase.read_text())
    c = v13_cache_granularity(common.read_text())
    kbase.write_text(k)
    common.write_text(c)
    print("MT6985 V13: BO extent validation, serialized CSF event reads, cache granularity fallback")

def test_v13_address_lifetime():
    pairs = ((KBASE_IMPORT_SIZE_OLD, KBASE_IMPORT_SIZE_NEW),
             (KBASE_DMA_SIZE_OLD, KBASE_DMA_SIZE_NEW),
             (KBASE_NATIVE_SIZE_OLD, KBASE_NATIVE_SIZE_NEW),
             (KBASE_VM_OLD, KBASE_VM_NEW),
             (KBASE_EVENT_FIELD_OLD, KBASE_EVENT_FIELD_NEW),
             (KBASE_EVENT_OLD, KBASE_EVENT_NEW),
             (KBASE_EVENT_INIT_OLD, KBASE_EVENT_INIT_NEW))
    fixture = "\n".join(old for old, new in pairs)
    out = v13_kbase_bounds(fixture)
    for old, new in pairs:
        assert out.count(new) == 1
    assert "SIZE_MAX / page_size" in out
    assert "op->va.size > op->map.bo->size -" in out
    assert "UINT64_MAX - kbase_bo->gpu_va" in out
    assert KBASE_EVENT_NEW.index("p_atomic_cmpxchg") < KBASE_EVENT_NEW.index("poll(&pfd, 1, 0)") < KBASE_EVENT_NEW.index("rd = read")
    assert KBASE_EVENT_NEW.count("p_atomic_set(&kd->csf_event_reader, 0)") == 2
    assert "util_has_cache_ops() ? util_cache_granularity() : 64" in v13_cache_granularity(CACHE_GRAN_OLD)
    for fn, invalid in ((v13_kbase_bounds, out),
                        (v13_kbase_bounds, fixture + KBASE_EVENT_OLD),
                        (v13_cache_granularity, "")):
        try:
            fn(invalid)
        except ValueError:
            pass
        else:
            raise AssertionError("V13 address/lifetime anchor validation failed")
    print("MT6985 V13 address/lifetime fixtures: PASS")


import mt6985_memory

def test_patch(path):
    # Reconstruct the added portion of the upstream WSI patch for a fixture.
    lines = path.read_text().splitlines()
    start = lines.index("diff --git a/src/panfrost/vulkan/panvk_wsi.c b/src/panfrost/vulkan/panvk_wsi.c")
    end = next(i for i in range(start+1,len(lines)) if lines[i].startswith("diff --git "))
    fixture = "\n".join(l[1:] for l in lines[start:end] if l.startswith("+") and not l.startswith("+++"))
    result = instrument(fixture)
    for stage, call in STAGES.items():
        assert result.count(call) == 1
        assert result.count('mt6985_wsi_trace("' + stage + '"') == 1
    try:
        instrument(result)
    except ValueError:
        pass
    else:
        raise AssertionError("Double application not rejected")
    assert fix_anb_import(ANB_ANCHOR).count("ANB import selected") == 1
    assert fix_native_fd(FD_ANCHOR).count("native-fd original_size") == 1
    fd_fixture = fix_native_fd(FD_ANCHOR)
    assert "sysconf(_SC_PAGESIZE)" in fd_fixture
    assert "size == rounded" in fd_fixture
    assert "if (matches == 1)" in fd_fixture
    assert "rc = -EINVAL;" in fd_fixture
    assert "[MT6985-V13] fd candidate" in fd_fixture
    test_release()
    test_kbase_copy()
    test_sync_release()
    test_gralloc_usage()
    test_ahb_usage()
    test_ra_baseline()
    test_v13_stability()
    test_v13_memory_fault()
    test_v13_address_lifetime()
    mt6985_memory.selftest()
    print("RC3 WSI trace fixture: PASS")

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--mesa", type=Path)
    p.add_argument("--self-test", type=Path)
    a = p.parse_args()
    if a.self_test:
        test_patch(a.self_test)
    if a.mesa:
        target = a.mesa / "src/panfrost/vulkan/panvk_wsi.c"
        out = instrument(target.read_text())
        target.write_text(out)
        print(f"Instrumented {target}: four bounded failure traces")
        mapper = a.mesa / "src/util/u_gralloc/u_gralloc_fallback.c"
        mapper.write_text(fix_native_fd(mapper.read_text()))
        print("MT6985 V10: native single-plane fd selection by exact or page-rounded allocation")
        runtime = a.mesa / "src/vulkan/runtime/vk_android.c"
        runtime.write_text(fix_ahb_usage(fix_gralloc_usage(fix_sync_release(fix_release(fix_anb_import(runtime.read_text()))))))
        print("MT6985 V9: modern AHB image-format usage query")
        print("MT6985 V8: CPU read/write swapchain request; preserve actual modifier")
        print("MT6985 V6: ordered waits and verified idle before native release")
        print("MT6985: release stage trace and completion-checked export fallback")
        dev = a.mesa / "src/panfrost/vulkan/panvk_vX_device.c"
        dev.write_text(fix_kbase_copy(dev.read_text()))
        print("MT6985: Kbase uses ordered queue submit instead of DRM copy callback")
        print("MT6985: ANB import reuses validated mapper fd")
        rollback_ra(a.mesa)
        physical = a.mesa / "src/panfrost/vulkan/panvk_vX_physical_device.c"
        physical.write_text(vertex_control(physical.read_text()))
        v13_stability(a.mesa)
        v13_memory_fault(a.mesa)
        v13_address_lifetime(a.mesa)
        mt6985_memory.apply(a.mesa)
    if not (a.self_test or a.mesa):
        p.error("provide --mesa and/or --self-test")
