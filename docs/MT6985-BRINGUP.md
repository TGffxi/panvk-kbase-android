# MT6985 bring-up: RC3 diagnostic branch

Target: Redmi K60 Ultra 23078RKD5C / Dimensity 9200+ / Immortalis-G715 MC11 / Android 16.
Reference: [Cherry Native issue 17](https://github.com/skoghostz/cherry-native/issues/17), [upstream issue 52](https://github.com/zenithblue-oss/panvk-kbase-android/issues/52).

Baseline: exact RC3 tag commit `fd6ed91eff1c8d3a83307a2348b959bb93797011`. Do not replace the proven initialization path with another Mesa version. Original main remains upstream.

## Phase 1
Instrument CreateImage, GetAndroidHardwareBufferPropertiesANDROID, AllocateMemory, BindImageMemory2 errors in the existing Android WSI path. No behavioral changes. Existing gralloc logs (P0A-V19-FULLPLANE) remain enabled as upstream allows. If no MT6985-WSI trace is observed, investigate Android loader/WSI route instead of assuming this code is reached.

CI attempts an Android arm64 build, validates the ELF and diagnostic marker, and uploads an experimental ZIP. This is not a hardware-validated release. Do not copy upstream validation results to this diagnostic package. If CI fails, inspect the first failing step before changing dependencies or code.

## Hardware gate
Use app-local driver loading only, never replace system GPU libraries. Collect Android logcat filtered for MT6985-WSI, P0A-V19-FULLPLANE, panvk, gralloc, mapper, kbase, and swapchain, after reproducing the black screen. Record the actual driver name/version. Compare with RC3. No arbitrary import flags or linear layout override until the failing operation and layout are identified.

Success means actual visible swapchain output, then stable acquire/present and placed-memory regression tests. Internal game FPS alone is not evidence of success.

## CI progress — 2026-12-16
Run [49693899332](https://github.com/TGffxi/panvk-kbase-android/actions/runs/49693899332) passed SDK setup, NDK installation, all 172 patches and WSI instrumentation. The strict diff check then rejected inherited trailing whitespace from jm-v9/002 at panvk_vX_gpu_queue.c:236. Normalize exactly that blank line in the generated Mesa tree, with a context assertion, retaining the strict check and original patch-series bytes. No driver logic or kernel flags changed. Compilation and hardware validation remain pending.

## V7 device result and V8 plan — 2026-12-16
V7 log: 29,003 lines, 60 FPS, no GPU hang, successful ordered release through sample 512; mapper still reports AFBC modifier 0x0800000000000072 and no V7 CPU-readable request marker. Cannot distinguish stale package from an uncalled usage callback. V8 gives the package a distinct identity and tags actual release traces with build=V8. It requests CPU read and write as documented by [Swap2-Native](https://github.com/mamcjr/Swap2-Native/blob/main/dm/gfx/vk_android/vka_dev.c) and [JimVulkan](https://github.com/JimVulkan/mali-panvk/blob/main/src/vulkan/runtime/vk_android.c). The diagnostic defaults to on; MESA_GRALLOC_LINEAR=0 opts out. Existing mapper interpretation and V6 release remain intact. No AHB-wide change or arbitrary kernel flags. Next gate: verify build=V8, usage callback and actual modifier, then visible display. If the callback is absent despite version marker, inspect Android loader dispatch before more allocation experiments.

## V8 hardware result / V9 modern AHB path — 2026-12-16
Actual V8 log: 28,391 lines, selected package PanVK MT6985 V8 at line 4074, 30 build=V8 release markers (successful through count 1024), no [MT6985-V8] legacy usage markers. AFBC 0x0800000000000072 persists (4702–4740), correct screenshot but corrupt physical screen. AOSP [getProducerUsage](https://android.googlesource.com/platform/frameworks/native/+/refs/heads/main/vulkan/libvulkan/swapchain.cpp) queries GetPhysicalDeviceImageFormatProperties2 with VkAndroidHardwareBufferUsageANDROID before legacy usage calls. Pinned Mesa's vk_image_info_to_ahb_usage explicitly documents Android 16/17's loader path. V9 adds the same CPU read/write preference there, for non-protected non-cube RGBA/BGRA8 render/transfer-destination images, preserving the actual allocator probe and metadata. No kernel changes. This also affects equivalent exported AHB images, not just swapchains. New package and release markers distinguish V9. Hardware gate: query marker and flags, successful allocation, modifier 0, visible picture; if vendor still chooses AFBC or rejects request, inspect allocator and compositor path rather than relabeling compressed buffers.

## V9 device regression / V10 bounded descriptor selection — 2026-12-16
Actual V9 log 99,083 lines: 38 AHB query markers (usage=0x222), linear modifier 0, no successful release, 2,556 swapchain failures with VK_ERROR_INVALID_EXTERNAL_HANDLE. First failure lines 5569–5586: mapper allocation 13,364,736 = 4928 * 2712, fd0 unseekable, no exact-size candidate. Kernel logs page_size=4096 (3251). Mapper allocation is 3584 bytes modulo 4096; page-rounded size 13,365,248. Actual fd sizes not yet measured. V10 logs every candidate size (rate limited), permits a unique exact or exact system-page-rounded positive size, rejects missing/ambiguous candidates rather than guessing, retains real mapper layout and existing Vulkan memory-property/import validation. No arbitrary kernel changes. Preserve V9 AHB allocation request and V6 release ordering. Hardware gate: establish actual fd size, correct fd selection, successful swapchain and physical picture. If no candidate or import fails, inspect the logged descriptors and memory requirements before further changes.
