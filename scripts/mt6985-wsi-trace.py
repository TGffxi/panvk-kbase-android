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
    if not (a.self_test or a.mesa):
        p.error("provide --mesa and/or --self-test")
