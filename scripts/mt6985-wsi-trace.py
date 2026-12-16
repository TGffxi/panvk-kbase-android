#!/usr/bin/env python3
"""Instrument the RC3 Android WSI path; no functional or import-flag changes."""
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
            int candidate = -1;
            unsigned matches = 0;
            for (int j = 0; j < raw->numFds; j++) {
               off_t size = lseek(raw->data[j], 0, SEEK_END);
               if (size > 0 && (uint64_t)size == allocation) {
                  candidate = j;
                  matches++;
               }
            }
            static unsigned mt6985_fd_count;
            unsigned n = __atomic_add_fetch(&mt6985_fd_count, 1, __ATOMIC_RELAXED);
            if (n <= 8 || (n & (n - 1)) == 0)
               mesa_logi("[MT6985-WSI] native-fd original_size=%lld allocation=%llu matches=%u selected=%d",
                         (long long)original_size, (unsigned long long)allocation,
                         matches, matches == 1 ? candidate : fd_index);
            if (matches == 1)
               fd_index = candidate;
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
        print("MT6985: native single-plane fd selection guarded by allocation size")
        runtime = a.mesa / "src/vulkan/runtime/vk_android.c"
        runtime.write_text(fix_anb_import(runtime.read_text()))
        print("MT6985: ANB import reuses validated mapper fd")
    if not (a.self_test or a.mesa):
        p.error("provide --mesa and/or --self-test")
