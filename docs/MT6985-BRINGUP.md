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
