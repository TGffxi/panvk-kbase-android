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

## V10 display PASS / gameplay MMU fault; V11 address-width fix — 2026-12-16
Preserve known visible-output baseline commit 1348b432521b6a20e33ef25933a4aa4326757a31 (diagnostic run 49778207661, artifact 16988601825). V10 log 23332–23338 confirms fd1=13,365,248 bytes, mapper size 13,364,736, 512-byte page rounding, modifier 0, correct physical picture reported by tester. GameplayCrash log 399632: sync-idle result=0 count=8192 build=V10. At 412849–412851 all three CSF groups report 0x250002c1, exception 0xc1, sideband 0; 413690–413697 reports DEVICE_LOST and a pending submission containing 4827 draws at frame 10565. Exit-info 352–354: EXIT_SELF status 0, not a native signal. Translation fault is confirmed; exact originating instruction is not. Related [upstream report](https://github.com/wonderkast02/panvk-g720-kbase-csf/issues/9) describes a truncated CS call target with different source/sideband. Pinned Mesa panvk_vX_cmd_draw.c contains uint32_t fn_addr despite a 64-bit GPU address; V11 checks the post-patch source, uses uint64_t and widens multiplication, logs bounded high address bits and helper generation, retaining all V10 functional WSI/import/release code. If RC3 already corrected the address, trace only. If anchor differs, fail build rather than guessing. Hardware gate: V11 marker, visible intro, same transition, no 0xc1, actual gameplay. No kernel changes, no proof of exact root cause yet.

## V11 display regression / V10 retest / V12 scoped LCRA rollback — 2026-12-16

V11 black physical screen and screenshots reported by tester; do not ship the V11 draw-address change in V12. Restore V10 source commit 1348b432521b6a20e33ef25933a4aa4326757a31 for the instrumentation and package scripts, preserving its actual linear mapper import and ordered release path.

Retest: Cherry 1.1.3 build 349, V10 package. Android log lines 8648–8651 confirm unique fd1, size 13,365,248, allocation 13,364,736. Lines 63430–63431: sync-submit and sync-idle result=0 through count 8192. Cherry full log frame 11718 before failure; 5596 prewarm keys. At Android log lines 79967–79969 at 12:27:55.577, all 3 CSF groups report status 0x230002c1, exception 0xc1, sideband 0. At line 79980 at 12:27:55.948 (371 ms later), vk-prewarm reports Scudo corrupted chunk header, then SIGABRT. The GPU fault precedes heap corruption detection; do not assert one caused the other.

Downloaded exact V10 artifact 16988601825; checksum verified, source metadata fork 1348b432521b6a20e33ef25933a4aa4326757a31, binary SHA256 19849e4338d6033290a6482fa7863a5d65ebe9f0e6fe72ee6c302a2b6dde362a. Android tombstone lines 80997–81010: Scudo deallocate, then ELF PCs 0x153b9b4, 0x150a1b0, 0x14d5220, 0xf3ad7c, 0xf351a4, 0xf30fdc, 0x1298aec, 0x1291044. addr2line resolves bi_register_allocate (bi_ra.c), bi_compile_variant, bifrost_compile_shader_nir, panvk_compile_nir, panvk_compile_shader, panvk_compile_shaders, vk_compile_shaders, vk_common_CreateComputePipelines. AArch64 disassembly at 0x153b9b0 loads a nodearray pointer and 0x153b9b4 calls free@plt in the cleanup loop. This localizes where the CPU heap error is detected, not necessarily its origin. V10 build logs prove csf-v11 patches 160/161/164 were applied. They change constraint batching, incremental spill updates and sparse/dense storage in this same file.

V12 reverses exactly those three related patches (164,161,160 in dependency order) after applying the pinned RC3 series. Each is scoped to bi_ra.c, each reverse is checked, failure restores the original file and fails the build. Retain the earlier 152/153/154 RA changes, SSA repair 162 and NIR patch 163, and all non-RA V10 code. Add bounded large-shader RA markers, with no kernel flags or changes to shader semantics intended. This is a conservative A/B rollback hypothesis, not a confirmed root-cause repair. Performance may regress in complex shader compilation. Hardware gate: visible V10-like intro, same transition, no Scudo/0xc1, at least 5 minutes actual gameplay. If 0xc1 remains without heap error, investigate the CSF submission separately. If Scudo remains, investigate pre-160 RA and earlier memory corruption rather than suppressing free or Scudo checks.

## V13 staged source batch — 2026-12-16

Staging only; parent V12 a122281cd7b13e3f856d534a2281721979f5d4e9. Do not move mt6985/rc3-diagnostics while its V12 job runs: the diagnostic workflow cancels the previous run on a same-ref push. No new ARM64 build from the staging branch. Merge/fast-forward only after review and V12 result.

Device log 6303–6308: CSF 1.18, 4096-byte pages; gpu_id 0xb8a21020, variant 0x4, v11, model Mali-G715, native compressed mask 0xc7fe001e (BC emulation enabled). The g615-v11-csf build profile is architecture-family naming, not a forced model. 131 already selects Immortalis branding by core count. Do not copy MT6993 SLC ioctl layout (186, CSF 1.38) or substitute a GPU model: current ALLOC_EX, queue group, tiler heap and dmabuf imports succeeded. 0xc1 still unresolved; sideband zero does not establish a specific faulting address or instruction.

Selected exact upstream patches from cf70e02b918e1864cbcd746a7fefa57b96c673ce (apply in numbered order on pinned RC3):
- 188: correct dual-source attachment limit to one, consistent with shader compiler single SRC1 type. Does not disable dualSrcBlend.
- 190: preserve u_trace for secondary command buffers split into earlier VMR segments, including when final segment is empty.
- 191: preserve API firstInstance and instance attribute divisors across CPU/GPU preraster instance splits.
- 194: replace DEVICE_DEFAULT zeroed robustness state with explicit disabled state for internal depth-bounds FS, avoiding documented undefined behavior.

All four exact patch contents retained; upstream marks them build-only, not device validated. They fix independent source issues or improve trace correctness; no evidence they resolve this title's 0xc1. Patch scope restricted to the listed files, no Android WSI, allocator ioctl, or synchronization change. Retain V12 rollback and V10 linear FD selection/ordered release. V13 preflight checks actual generated source for all four fixes and display/RA invariants; normal build.yml performs patch applicability and source checks, not ARM64 compilation. Diagnostic build requires the full preflight plus binary identity.

Deferred: 186 newer MT6993 ABI not applicable to observed successful 1.18 import; 189 float-control reporting needs CTS evidence; 195 clamps oversized indirect fans by dropping excess geometry, not a complete fix; 196 opt-in fan loop depends on it; 192 async heap retirement, 220–232 memory/performance changes introduce additional lifetime dependencies and are not blanket backports. 232 fixes a regression introduced by 230 (neither in RC3), so not a standalone repair. No broad cache-flush reductions or unvalidated optimizations.

Next technical gates: V12 outcome separates CPU allocator from GPU fault, then V13 applicability/full preflight, one ARM64 compilation after the batch is reviewed, visible intro and actual gameplay. GPU fault analysis must correlate command stream/submission state, VA/BO lifetime and tiler retirement rather than repeat V11's address change. Consider the existing PANVK_DEBUG=kbase_diag/trace paths only when necessary; trace has synchronous overhead and changes timing.

### V13 second source batch: RC3 adaptation, conservative synchronization

Static run 49787932123 proved 188, 190, 191 apply but rejected 194: missing panvk_vX_clip_vp.h and later shader-file tail. Adapt 194's same four explicit DISABLED enum values to the existing RC3 depth-bounds shader from 092, via an exact anchored post-series transform. No new dependency on the newer header; preserve original upstream attribution. The original 194 patch is removed from the numbered series.

Source review of 059/103: 059 recorded 1–3/17769 CTS device losses with GPU semaphore waits on G615, none with CPU waits; 103 enabled them for throughput on CSF 1.21. MT6985 CSF 1.18 has unresolved 0xc1. Restore CPU waits by default in V13; env opt-in remains. This is a conservative fallback, not proof of the 0xc1 origin. The optional GPU-wait code also compares a GPU-written cached seqno without explicit cache invalidation. Add the same invalidate call/stride used in 107 before comparing targets. No new GPU semaphore or fence semantics. Performance can decline; compare actual game timing later.

Full source-only CI now applies the WSI and RA transforms and all V13 checks, including explicit depth robustness state, CPU default, coherent read ordering, and V10 ordered release invariants. No NDK build in staging. V12 completed successfully (run 49786824608, artifact 16994328155); remains available independently. Do not fast-forward the diagnostic branch yet.

Tiler review: 102/107 already track retired descriptor slots with both graphics subqueue completion counters and invalidate the cached counters. 104 pre-creates spare heaps; no evidence in the V10 retest that retirement is the direct cause of 0xc1. Do not remove or force asynchronous heap retirement without a verified failure; investigate command submission and GPU VA lifetimes next. Shared TLS 097 retains outgrown BOs until device destroy; do not graft sparse TLS 230/232 onto RC3. Fault log shows all three groups report 0xc1 nearly simultaneously and no preceding specific tiler error. Preserve actual allocation and layout.

### V12 hardware evidence / V13 third source batch

V12 retest 12:45:28–12:49:29 local 2026-12-16, 84077 physical log lines. User reports good intro again. V12 marker at 7374–14995: large shader RA reached 50044 nodes (arch 11); no Scudo ERROR, fatal signal, or abort message recorded in this file. This is encouraging for V12's rollback, not proof all shaders are safe. WSI release counts 8192 success (61208–61211). 75368–75373: RSS increased 6198680 -> 6820200 kB, three CSF groups fatal 0x250002c1 with zero sideband. 74122 FD count reached 12334, 75024 fell to 10479. This is high churn/pressure, not proof of a leak. 75552–75578: 10 s later sequence wait timed out, all three subqueues stalled at 76399/76409, Cherry device loss frame 10903, compute preparation 7 hits/256 misses/0 failures, 235631.3 ms create time. No specific faulting BO can be established. 75382: another dma-buf import after fatal notification; don't infer all RSS/FDs belong to driver. Import 0x41000 is mmap cookie on NEED_MMAP; not proof of repeated GPU VA. No 32-bit conversion or guessed address modifications.

Third batch: adapt upstream 220 (edb014e7ce9f554d9f5723a560043b3e3aeff4d4) to pinned RC3. Source review confirms pool cleanup only removes free-list BOs, and original reset trims only TLS big before common reset. Free all five cache lists and free push sets only after successful RELEASE_RESOURCES reset or explicit vkTrimCommandPool; no automatic freeing of live/in-flight BOs, no shared static getenv race. This respects API requests, does not promise to solve game memory pressure if app never calls these operations.

CSF error propagation: existing kbase_log_csf_notification atomically sets context error, but seqno wait ignored it and ran watchdog. Check same existing latch at the top of the wait loop before accepting completion and around ring reservation. Snapshot existing subqueue state once at loss. Avoid submitting to a known-lost device; this is failure containment, not prevention of 0xc1. No kernel changes.

Previous V13 source-only run 49788851496 passed the complete second-batch preflight. Third-batch fixtures and full generated-source checks added; no ARM64 build requested, no extra phone test required. Keep staging branch independent pending verification. Prioritize DMA-BUF mapping/ownership and descriptor lifetimes, plus compiler memory overhead; don't infer actual FD leak solely from RSS or high FD count. Retain proven display and allocator rollback.

### V13 fourth batch: GPU address validation, DMA-BUF bounds, CSF notification ownership

Prior source-only run 49790220064 passed, including explicit pool trimming and fatal-latch guards. This batch addresses independently identifiable correctness problems, not a claim that the V12 0xc1 root cause is known.

Review of RC3 kbase import, native allocation, VM bind and cache sync:
- Verify returned DMA-BUF kernel page count fits SIZE_MAX, is nonzero and covers the requested size before multiplying/mapping. Invalid response releases the pending region/cookie and original duplication via existing error path.
- Reject zero or overflowing page-rounded sizes before dma-heap or native allocation. Preserve original successful IOCTL selection and cookie mapping semantics. No changes to SAME_VA/NEED_MMAP handling; observed V10/V12 presentation is retained.
- GPU VM map validates BO ownership, nonnegative offset, nonzero extent, containment and 64-bit addition overflow before exposing AUTO_VA. Existing VM API checks did not cover range bounds. No guessed address truncation, no change to physical GPU profile.
- Blocking kbase event fd has a poll/read race when separate queue waiters observe one event. Use one atomic consumer around a second zero-timeout poll and read, release on all exit paths. Initial ppoll remains outside guard; no new wait on mutex. Only CSF reader uses this guard, JM event path unchanged. This removes a possible indefinite block, not a proven cause of translation fault.
- Restore common cache granularity fallback of 64 when cache ops are unavailable; 003 had dropped it while adding coalescing. Existing userland cache path unchanged.
- Verify existing BO unmap-hook use in device memory, private BO and host copy (010), rather than alter proven mapping lifetime. Existing descriptor pool resets release set ranges; no evidence to justify freeing descriptor BOs still referenced by live sets. Don't implement broad implicit free or dedup across independently imported handles without kernel ownership evidence.

Added deterministic anchor and generated-source checks. Source-only CI, no additional ARM64 build or phone test requested. Next work: classify memory usage and FD ownership (not equivalent to leak), inspect TLS/per-job descriptors and driver cache, investigate CSF tiler/descriptor lifetime. No kernel changes, no blanket newer series import.

### V13 fifth batch: TLS generation ownership, bounded caches and actual BO accounting

The fourth-batch source gate 49790978378 passed. V12 peak ~6.5 GiB RSS and >12k FDs warrant addressing caches and lifetime, but do not identify their owner or a leak.

Selected adaptations of upstream 226/227/231/232 (RC5 tree cf70e02b918e1864cbcd746a7fefa57b96c673ce; references bd5303fb, b80e9ff6, 9bf7534a, 62c9906b):
* 097 used a grow-only array holding all device TLS BOs until device destroy; a command buffer records its TLS pointer once at EndCommandBuffer. Replace device array with one current generation + stride under existing TLS lock. Each recorded command buffer owns one BO ref until reset/destroy. Older generations survive as long as a recording needs them. No raw unmaps; existing priv_bo refcount. Optional shrink after 128 consecutive small requests (<=1/4 stride); failed shrink retains sufficiently large BO, failed growth sets command-buffer OOM. No sparse alias layout. Secondary command buffers retain their own refs; Vulkan forbids resetting/freeing a pending secondary, and invalidates referencing primary recordings on reset/free.
* pan_get_total_stack_size returns unsigned and multiplies without overflow guard. CSF uses new checked 64-bit calculation, minimum 16 B and power-of-two stack rounding, full core-ID range (not core count). Use one stride per backing generation, including per-job TSDs for dispatch/draw/precomp. Verified pinned v10/v11/v12/v13/v14 Local Storage XML: word 0 contains TLS Size only, words 1 and 4+ contain WLS. Preserve other WLS words. This also avoids mixing incompatible strides in a shared full TLS BO; 232 demonstrated stride mismatch with sparse TLS. No claim that a mismatch caused V12 0xc1.
* Ordinary Kbase CSF command-pool reset now retains the high-water count over two 64-reset windows + spare slabs, only trims the free lists after common reset succeeds. No per-frame reset/free oscillation; big TLS/WLS list has no unconditional 2 spare BO minimum. Explicit RELEASE_RESOURCES and trim still fully release cached resources and clear history. Actual list lifetime remains externally synchronized per Vulkan; JM unaffected by auto-trim.
* Kbase CSF per-context counters for native BOs and DMA-BUF BOs count live objects and their VA extents separately. Atomic increments/decrements at successful construction and BO free, bounded log at first 8 and every 1024 allocation/free events plus pre-context teardown. VA extents include reservations/shared backing, not committed/RSS; concurrent snapshots can be approximate. No claim that all app memory is driver memory. Import success noise moves to debug as upstream 222; errors remain visible. VM query reflects existing fatal context latch.
* New pure C policy header compiled and tested on host (checked arithmetic incl 8 GiB span on 64-bit, invalid requests, 8192 request sizes, 10k oscillating shrink requests, two-window eviction, saturating count). Same header copied to generated Mesa. Python anchor gates and generated source checks cover references and TSD copy. No new ARM64 driver build/phone test for staging.

Not adopted: 230 sparse alias implementation, 221 partial cache flushing, 224 smaller tiler heap defaults, speculative global cache-coherency changes, unverified FD dedup. These change timing, mapping/lifetime or hardware assumptions and would obscure the remaining MMU investigation. The 10 MiB u_trace reservation also remains until actual use can be established. This batch is a source improvement, not hardware certification.

### V13 sixth batch: checked compute/descriptor/pool extents

Previous full source gate 49792659556 passed, including C memory-policy tests. Review found three independent 32-bit arithmetic paths in pinned Mesa: direct workgroup dimension product before clamping to hardware occupancy, WLS allocation product, and suballocator aligned offset. Descriptor pool counts and count*stride/bytes also used narrow intermediate values. Fix in the existing generated-source transform, not by changing Vulkan features or kernel ABI.

- Compute dispatch: preserve hardware occupancy cap, clamp rounded workgroup product before multiplication (large legal dispatches can otherwise wrap); compute WLS bytes with checked arithmetic and report command-buffer OOM if not representable by RC3 pool offsets. Zero workgroup dimensions still receive valid minimum descriptor layout. Indirect dispatch keeps maximum hardware occupancy. No changes to WLS scheduling or address packing.
- Pool: reject invalid size/alignment before allocation, check aligned start/end and capacity before narrowing; check page-rounding overflow. Keep existing unsigned offset ABI and ownership, do not silently create >4 GiB suballocations. Native dedicated BO allocation remains separate.
- Descriptor pool: count with uint64 and checked multiplication/addition including dummy sampler slots BEFORE host object creation; cap at UINT32_MAX bytes because downstream descriptor byte calculations remain 32-bit. Extremely large requests fail cleanly rather than allocate undersized backing. Existing pool reset/set lifetime untouched.
- Internal precompiled dispatch: replace assertion-only shader/push/TS descriptor checks with recorded error and early return. Avoid CPU write to null or GPU dispatch at zero address after failed allocation; no new successful path semantics.
- Extend the exact host C policy tests with 4096 workgroup dimension pairs, extreme dispatch dimensions, pool offset/capacity cases, WLS products and descriptor overflow. These test arithmetic, not hardware. Static source integration verifies every changed call site. No ARM64 driver build initiated.
- Upstream 205 lazy fully committed preraster arenas considered; existing 100 already avoids GPU fault growth on MediaTek. Do not switch to on-fault allocation or introduce new lazy arena ownership in this batch. No evidence the V12 0xc1 originated in these specific paths; this is preventative hardening.

### V13 seventh batch: geometry windows and indirect draw bounds

Sixth source gate 49793589772 passed. Reviewed 094/096 GPU chunk planner, 112 CPU triangle fan split, 191 firstInstance fix, 043/102/107 tiler accounting/retirement. Existing tiler work counter saturates (including secondary command buffers); retirement waits for both graphics subqueues. Do not change heap size or retirement cadence absent evidence. Existing 100 fully commits preraster backing before use; preserve.

Concrete changes:
- GPU non-restart chunk next position and completion use bounded advance and subtraction rather than potentially wrapping next+overlap. CPU instance, vertex and fan splits also advance at most to the exclusive end; compare remaining length rather than potentially overflowing additions. Preserve overlap, topology, primitive bases and firstInstance semantics. Shared C/OpenCL arithmetic header is byte-identical across generated trees.
- The CPU fan split previously added API index offset and window start in 32 bits, and GPU fan helper added j in 32 bits before comparing to buffer length. Widen only this logical element-index parameter and computation, not CS addresses. Matching libpan caller and kernel source changed; Mesa regenerates entry point ABI on actual build. Test boundary indices, avoid forming out-of-range addresses before the existing zero-index fallback, preserve valid fan geometry.
- Check preraster arena availability before calculating records/index pointers, guard zero chunk capacity and tiny fan window, check CPU as well as GPU allocation pointers for chunk descriptors. Record OOM rather than dispatch with null backing.
- Host C tests cover 16,384 combinations of chunk count/step and boundary advances, plus fan-index arithmetic crossing UINT32_MAX. These are arithmetic tests, not execution of OpenCL or Vulkan.
- 193 clip/cull/ViewportIndex rewrite is broad, build-only upstream; 195 clamps oversized indirect fans by dropping geometry and 196 adds a new loop. Neither accepted as a general correctness solution. Indirect indexed chunk firstIndex representation above UINT32_MAX and indexed fans with restart need a dedicated robust-indexing review. No claim these rare overflow paths caused V12 0xc1. No ARM64 compilation or phone test requested.

### V13 eighth batch: BC decode bounds and checked pitches

Seventh source gate 49794059226 passed. Reviewed 022/150/151/180 and RC5 BC series. The pinned GLSL/SPIR-V decoders form uint byte offsets (z * slice + row * pitch) before word indexing. Narrowing layout pitches and upload pitch products can silently wrap. Preserve existing decoder binaries and representation for normal textures; validate both compute and graphics decode footprints before emission. Use widened source pitch struct, checked 64-bit row/slice arithmetic, block-rounded row widths, clipped XY without underflow, valid layer/depth bounds, and reject decoder-relative spans beyond UINT32_MAX. Fail with recorded OOM instead of emitting a wrapped decode. Extremely large otherwise valid regions can now fail; splitting into smaller regions / 64-bit shader indexing is a separate task. These checks cover decoder operations, not the preceding generic raw copy. No claim that V12 used BC uploads at the fault. The raw-plane base construction and actual binding/ownership need separate auditing.

Existing AFRC settings (including 180 lossy BC1/2 default) and compact formats are intentionally unchanged; no additional lossy ETC2/ASTC transcode, raw spill store, or experimental BC eviction from RC5 197–218/225. These would change format fidelity/lifetime substantially and require independent Vulkan readback testing. No actual reduction in memory footprint established from this batch. Host policy tests add 16,384 odd/small BC texture dimension pairs and boundary cases; full source gate verifies both decode paths. No ARM64 driver build/phone test.

### V13 ninth batch: BC plane-relative address and footprint validation

Run 49871512556 failed on duplicate local test variable span; afb1500 corrected it and the subsequent host regression step passed. Full integration still pending at start of this batch. The previous BC bounds check validated pitch and decoder-relative span but did not check actual plane-relative capacity or overflow during initial GPU address construction. Pinned pan_layout.c defines data_size_B excluding the first mip's offset; use that offset as the plane-relative origin rather than treating absolute mip offsets as relative. Check each multiplication/addition against remaining plane capacity before forming VA. Compute decoder validates raw AND decoded plane ranges; graphics decoder validates the raw source remaining bytes or supplied VkDeviceAddressRangeKHR size. Keep original format and decoder shader binaries. Reject out-of-range operations through existing command-buffer error handling. These are layout bounds, not proof of actual bound BO ownership or physical mapping. Generic raw copy remains separate. Host tests cover nonzero plane origins, boundary extent, multiplication overflow and GPU VA overflow. No hardware/ARM64 test or further format loss introduced.

### V13 tenth batch: actual BC backing BO bounds at binding

Ninth source gate 49877604229 passed. Pinned panvk_image_bind binds both raw and decoded planes to the same memory object, with offsets defined in their respective layouts. Before either binding or CRC initialization, validate nonzero memory/BO, each plane's overflow-safe end, non-overlap of raw and decoded ranges, and the complete extent at memoryOffset against actual pan_kmod_bo_size and GPU VA overflow. Scope plane-specific checks to BC emulation; native image and WSI format/layout policy unchanged. No extra BO references: Vulkan requires the application to retain bound memory for use, and we must not obscure lifetime errors by retaining all allocations. Host C policy regression adds boundary cases and 278784 small capacity/offset/length combinations. This checks BO capacity, not physical commitment or command execution; no claim that BC caused V12 device loss. Cache coherency policy unchanged pending evidence. No ARM64 driver build initiated.

### V13 eleventh batch: deferred cache synchronization

Tenth source integration still running when this batch began; its host C test passed. Pinned pan_kmod.c plus kbase-common/003 coalesces arbitrary same-type ranges, which can move a later flush ahead of an intervening invalidate. Limit coalescing to the immediately preceding matching BO/type/range, preserving order and constant-time enqueue. Read pending array length only under its mutex; read has_pending_deferred_syncs under that same mutex during BO teardown, preserving existing lock order (handle_to_bo then pending_sync). No new reference retention or unmap operations. Validate byte ranges before CPU cache ops and check aligned kernel sync extent against BO capacity with overflow-safe rounding. Invalid void-API requests log and return; this does not add Vulkan error propagation. Host tests include 8256 capacity/tail pairs and extreme 64-bit bounds. Preserve Kbase MEM_SYNC, native coherence flags, existing userspace fence behavior and JM import sync; no broad cache invalidation or speculative changes to WSI. Actual MEM_SYNC error handling and hardware behavior still need verification. No ARM64 build.

### V13 twelfth batch: fail closed on Kbase cache synchronization errors

Eleventh source integration 49879484863 passed. Kbase MEM_SYNC failures previously returned -1 to a generic void path that asserted in debug builds and discarded the failure in release builds. Validate CPU mapping and range at the final ioctl boundary. On invalid mapping or failed ioctl latch the existing CSF context-error bit, before returning failure. Generic deferred synchronization logs failure rather than assert-aborting; it must still clear all borrowed BO pointers even on error because a BO can be in destruction. Kbase submission checks the fatal latch before and immediately after flushing and returns VK_ERROR_DEVICE_LOST instead of proceeding. Existing ring emission/wait/VM status checks also observe the latch. Native coherent imports still bypass MEM_SYNC as before. No attempt to convert a transient queue kick into fatal device loss; preserve existing re-kick behavior. Generic API remains void, non-Kbase backends log instead of assert (release semantics unchanged); explicit Vulkan map/flush errors outside this submission path are not yet propagated directly. This is failure containment, not a proven fix for the underlying MMU translation fault. Generated-source audit checks both latch sites and the pre-submit gate. No ARM64 driver compilation or phone test.

### V13 thirteenth batch: ring validation and first integrated candidate

Twelfth source gate 49881067975 failed because the unscoped cache-flush insertion was ambiguous. Scope it to panvk_queue_submit_ioctl_kbase, before/after its single flush. Validate queue index before indexing GPU-wait targets. Protect monotonic ring cursor arithmetic before/after reclaim, reject null/misaligned/overflowing command-stream extents, invalid ring backing and sequence exhaustion, and replace release-disabled entry-size assertions with checked errors including alignment padding. Host regression covers exact-full, overflow and small occupancy combinations. Preserve publication/scheduling, WSI, and tiler retirement. No proof this fixes V12 MMU fault.

After thirteen batches request one full Android ARM64 candidate build through explicit [V13-build] marker on staging. Other staging commits do not compile a driver and do not cancel the candidate. Full workflow independently runs host regression, exact-source gates, whitespace checks, NDK compilation, ELF/ICD validation, ZIP and checksum checks. Package includes source commit, binary digest, audit/test hashes and workflow ID. Hardware validation remains pending. Do not merge to diagnostics branch or request phone testing until the candidate binary passes. The host checks are not a full compiler test.

### V13.1: first hardware retest and confirmed BC binding regression

V13 candidate 1 at 6863492 passed full Android ARM64 build 49881949308 and source build 49881949913. Hardware log MT6985-V13.txt (2026-12-16, 22:41–22:46 local) verifies driver load, CSF 1.18/G715, ordered WSI releases through 8192, no Scudo or native signal, no MEM_SYNC/ring guard failures. 193 texture allocation failure messages (-2) start at 22:42:12.359; fatal CSF 0xc1 status 0x030002c1 at 22:45:41.771, frame 10955, immediate lost-device propagation. Sample 22:45:38.642 reports 10240 BO allocations, 7465 frees, 2775 live native/imported BOs, 2772914176 VA bytes (not RSS); last reported RSS 5059808 KiB. TLS generation 4096/192937984 bytes shortly before loss; neither it nor the reported upload wait establishes the precise faulting allocation. Submission 65733 contained 4827 draws. Zero sideband and no fault VA prevent definitive MMU attribution.

Confirmed source regression in our tenth batch: RC3 150 gfx shadow has its own layout starting at 0 and its own bc_decoded_offset (applied at binding and included in GetImageMemoryRequirements). V13 guard compared the shadow-local first slice against the parent raw-plane end and omitted the extra base offset from BO containment, falsely rejecting valid graphics shadows. Normalize both layouts to parent coordinates, check every addition and retain the overlap and actual BO bounds checks. Preserve compute convention (bc_decoded_offset zero). Report rejection details if any remain. Add host regression for both representations, nonzero allocation offsets, overlap and overflow, 512 representative raw/shadow extent pairs. This is a concrete driver regression explaining plausible -2 returns, not proof all 193 errors share this cause or that 0xc1 is solved. Build one targeted V13.1 candidate; retain original V13 artifact and all other changes.

### V14 staging, first block: full TLS generation extent and fault context

Branch from V13.1 f20466f; leave that candidate build undisturbed. Actual V13 log lines 73617 and 74250–74273 show TLS stride 4096, 192937984 bytes (184 MiB) created 0.788 s before fatal 0xc1; all three queues report completed 76705, target 76715. The last emitted job is not necessarily the failing job. Add checked full-generation span calculation before acquiring the command buffer reference, using actual rather than requested stride and actual BO size/VA. Log new generation VA and BO extent. Add pre-dereference allocation checks to both prerast arena paths. Collect raw existing CS output fault fields even when the completion cell error is zero, and bounded ring context around extract; no assumption INFO is a valid fault address and no extra kernel ioctl. Preserve full TLS allocation and existing generation ownership, no sparse aliases or arbitrary memory size reductions. 5760 representative stride/slot combinations plus exact 184 MiB regression and overflow checks. Source gates only on this branch. This does not identify the faulting shader/BO or prove resolution; avoid another phone test yet.

### V14 second block: size-aware free WLS slab reuse

V13.1 source gate 49913343239 passed; V14 first gate 49914073638 still running at start. The pinned pool allocator selects the first sufficiently large free big BO, not the closest fit. Select the smallest adequate free slab, breaking on an exact match; preserve ordinary slab handling and recording ownership. Reset stale transient offsets when clearing the current slab. The existing per-pool reset count hysteresis does not limit the byte total of variable-sized WLS BOs. After successful full command-pool reset, on the existing Kbase CSF autotrim path only, enforce an additional 128 MiB experimental cap on free big TLS/WLS slab VA bytes. This is a per-command-pool policy choice, not a global memory limit or a claim about physical RAM. It may increase reallocations under repeated heavy WLS workloads; no live BO is touched, no limit on requested allocation sizes, and explicit release behavior is unchanged. Check every retained byte using subtract-before-add; add exhaustive host fixtures. No phone test or full Android build in this block.

### V14 third block: GPU VA lifetime and publish guards

Research: upstream #29 reports a v11 gpu_prerast translation fault avoided by disabling vertexPipelineStoresAndAtomics (0xc3, not our 0xc1); #73 has a distinct deterministic v12 0xc1 trace, #46 concerns shared USER_IO on uAPI 1.38 (not observed on our 1.18), #72 concerns fault propagation to pending fences. The previous #9 description is not proof of a 32-bit CALL truncation in our build. V13 already guarded VM-bind arithmetic; retain those checks. Preserve V10 presentation, actual allocation flags, shader features, and V14 TLS/WLS ownership. Add a mutex-protected live BO list and 256-entry retirement history storing only VA/extent scalars, never dereferencing a retired object. On fault, classify nonzero raw INFO as a candidate only and last emitted CS independently. Live match takes precedence after VA reuse; unknown ranges may include aliases or kernel-owned heaps. Before emitting a CS CALL reject a demonstrable overrun of a tracked BO, but do not reject unknown ranges; cache last matching BO under the same lock. History records retirement initiation, not proof of successful unmap or physical residency. Retry CS_QUEUE_KICK only on EINTR; latch definitive fd/device errors, preserve other existing fallback behavior. Check fatal latch before/after publishing touched subqueues. Host range/history fixtures and generated-source gates added; no shader semantic changes, no kernel changes, no full Android build or hardware test in this block. Additional prerast and cross-subqueue barriers require specific verified anchors; do not blindly reapply V11 or copy uAPI 1.38 workaround.

### V14 fourth block: GPU preraster backing and cross-subqueue sync address guards

Source review of 077/082/097/100/103 and upstream 205/219: system-scope signals and dedicated CSF event sync BOs are already in RC3, 100 fully commits both dedicated arenas after confirmed MediaTek alloc-on-fault failure, 219 depends on newer fused tessellation and is not applicable. CPU semaphore waits are already default in V13. Keep them, full commit, and shader feature reporting. The 082 arena selector uses an unconditional optional tessellation address lookup and an assertion-only membership check; in release builds an invalid arena can select an unrelated sync field. Validate optional arena existence before obtaining its VA, distinguish draw/tess identities, validate the exact sync field in the actual event BO, and mark the command recording failed before CS_SYNC emission on invalid mapping, in both acquire and release. Validate the entire dedicated arena BO extent on creation. Add host regression cases for absent/mismatched arenas, duplicate identity, high addresses and short event BOs, plus 16512 capacity/offset pairs. Source gates only; no claim this resolves 0xc1. No forced disable of vertex stores/atomics, speculative cache barriers or lazy/fault-grown arenas. Broad shader semantics changes 193 and newer fused-tess optimizations remain unported without a directly matching reproduction.

### V14 fifth block: outstanding CS job history and notification progress

Previous block e895b4c passed full source gate 49918174295. Further research: upstream G615 DXVK progress report groups Dark Souls on v11 as an open RC3 translation fault 0xc1 (nonzero sideband 0x175300); this is comparable but not proven identical to MT6985 zero-sideband failure. Source inspection of 007 shows only last/penultimate ring offsets are retained; V13 had ten outstanding jobs per queue and last emitted CALL is not the first incomplete one. Store 64 scalar metadata entries per subqueue tagged with full seqno, absolute insert and stream VA/extent. On fault report first 16 incomplete jobs from GPU completion counter, identify missing overwritten history rather than misattribute; distinguish firmware fetch from execution completion. Classify nonzero fatal group sideband against V14 BO registry as candidate only. Existing KCPU CQS wait path consumes CSF notifications only when CQS fallback is unavailable, not when valid fence remains pending. After each KCPU wait slice perform zero-time CSF event poll; when fallback unavailable keep original blocking wait. Latch check before another iteration and snapshot on fatal. No changes to fence signal semantics or WSI, no speculative kernel changes; no full Android build or device test. Add pure C pending-count/index boundary tests, V13 exact seqno regression and source integration checks. Research: https://github.com/zenithblue-oss/panvk-kbase-android/blob/main/worklogs/g615-dxvk/PROGRESS.md ; Mesa 0c74ff7466254d3e8e883391001be96fa8f160ee addresses CRC state at execution time on a newer source revision, not evidence for this MMU fault; do not blindly backport.

### V14 sixth block: KCPU wait cleanup and reproducible fetch

Block 5 original source gate 49918784992 failed at a Python transformation selecting a forward declaration, fixed in b821e95. Its gate 49918869630 passed host C regression but failed upstream fetch (curl 56 reset, early EOF) before generated-source checks. Avoid cloning moving Mesa history; fetch the locked commit with bounded retries, verify exact HEAD, retain existing checkout if object exists. Shallow fresh clones may no longer have upstream tags for git describe; exact pinned source remains unchanged. KCPU wait review: the existing pending-fence poll-error branch logged and kept the broken persistent wait queued, unlike initial-fence error handling. Route it through existing private queue disable/close cleanup. Close an fd produced by partial enqueue before disabling. Interrupted ppoll returns to outer absolute-deadline loop rather than extending a slice indefinitely. Retain distinction between a fence wake and GPU completion, existing CQS event checks and fallback; no changes to sync_file export or presentation. Linux dma-buf/fence docs: https://www.kernel.org/doc/html/latest/driver-api/dma-buf.html ; upstream #65 reports a different KCPU timeout/kernel dump crash, not proof our case is identical. Host/source gate requested; no full Android build or device test yet.

### V14 seventh block: authoritative completion and bounded fault diagnostics

Block 6 source gate 49919395832 completed successfully. Additional research: Pocket Foundry issue 35 (https://github.com/JulioFerrero/pocket-foundry/issues/35) reproduces three group faults 0xc1 with zero sideband on G615 MC2; a newer driver plus disabling vertex pipeline stores/atomics helped Factorio, but does not isolate a single root cause. Retain the feature for Cherry, do not misrepresent the workaround as a tested MT6985 fix. Review of RC3 007: diagnostic LS copy is written before the authoritative SYNC_ADD64 and normal wait path previously accepted it as completion. Remove that diagnostic-only completion shortcut, preserve explicit init ring-drain fallback, check actual reported CS fault before completion and poll notification once before success. The two fault-only pandecode calls use unbounded monotonic counters as offsets in a physical wrapping ring; replace them with bounded raw-ring logs and retain the new per-job metadata. Protect newly added history slots with sequentially consistent atomic invalidation/publication and double-check the seq tag, so concurrent diagnostics do not read torn history. This does not make all pre-existing queue telemetry atomic. Host completion policy regression and source checks added; no kernel changes or WSI changes. No claim this alone repairs the title's MMU translation fault.

### V14 candidate 1 compile gate

Seventh block source gate 49920165804 passed (host C UBSan and generated Mesa source audit). Trigger an explicitly marked Android ARM64 staging candidate, not a release or phone test. V14-specific package name, version and binary startup marker; old V13 WSI/RA markers remain intentional regression anchors. Build workflow checks actual pinned source, full source preflight, NDK compilation, AArch64 identity, binary markers, SHA256 and ZIP integrity. Candidate artifacts are separate from V13.1 and the diagnostics branch, and new V14 staging commits do not cancel a running candidate. Hardware validation is not yet performed; no claim that 0xc1 is solved.

### V14 candidate 1 hardware regression (2026-12-16)

User observed logo/menu, then black after New Game; no video. MT6985-V14.txt (42860 physical lines) confirms V14 startup marker (4400, 6415), unique ANB fd 1 (6533–6584), sync-submit/idle success through count 4096 (24230–24231), frame 6972 at 23:36:12.703 (36195), 60.0 presented FPS at 23:35:00 (20467). No fatal CSF 0xc1, DEVICE_LOST, texture allocation failures, invalid CS VA/prerast/BC range, MEM_SYNC errors or native fatal signal in captured run. Scudo population warnings at 10902 and 11016 are not native aborts. The 184 MiB TLS generation from V13 is not reproduced: V14 only logs 256-byte stride, 12058624 bytes at 14634. Therefore this run does not demonstrate resolution of the original gameplay fault. AV1 decoder created at 12600 and 15460, outputs 1920x1080 byte buffers; first decoder stop statistics at 15238: Qin=18 over 25173ms, vs V13 16313: Qin=303 over 5007ms; V13 also has the same buffer ownership warnings and Render=0/Drop counters (byte-buffer output), so neither proves codec malfunction. Compare logs' 58 launcher env entries: only DM_VK_DRIVER differs. However prewarm skip time differs, V13 2.6s/15 keys vs V14 31.9s/236 keys (V14 11149). Not a controlled identical workload. Last BO sample V14 33027: native=333/708501504 bytes, dma=1758/1124532224 bytes, allocs=7211 frees=5120; VA bytes not RSS. Do not blindly change WSI, reapply V11, or claim crash solved. Existing intermediate V13.1 candidate f20466f (run 49913343346 artifact 17053655122) isolates BC binding fix from all V14 changes; hardware status not established here. Recommend a single same-settings V13.1 comparison, matching prewarm skip timing as closely as practical and observing intro, screenshot if black, and transition. If visible, isolate V14 runtime blocks on this known-visible baseline; if black, investigate V13.1 BC binding/video upload interaction or Cherry timing first. No additional runtime changes on this evidence alone.

### V14.1 BC storage control and split decoder evidence

Private captures, Cherry Native 1.1.3 (349). Compare MediaCodec sessions separately.
Run python3 scripts/mt6985-codec.py on threadtime logs locally. Only numeric summaries
are needed. The input index lines are sampled, never a count of decoded frames.

| Driver | Session 0 DQout sum | Session 1 stats windows | Session 1 DQout sum |
|---|---:|---:|---:|
| V12 | 283 | 36 | 9253 |
| V13 | 440 | 37 | 9253 |
| V13.1 | 803 | 0 | unknown |
| V14 | 13 | 0 | unknown |

In both black runs the second session starts and logs inputs at PTS 0, 17000000,
33000000. No later stats for it in the capture despite ongoing presentation.
The normal throughput of session 0 cannot establish intro throughput. Session IDs
are local to each capture. Neither missing telemetry nor presentation proves pixel content.

Patch 150 binds both the shadow and decoded mirror at memoryOffset + bc_decoded_offset.
Keep the corrected V13.1 range check. The graphics path reads the upload source in
a fragment pass. Patches 151 and 180 add a second, lossy compression step for
eligible RGBA8 shadows. A property lookup alone does not establish AFRC selection.
V14.1 forces CU zero in the shared shadow creation helper for layout estimation and
creation. Ordinary optimal tiling remains available. This may increase memory use.
The sampled layout counter records eligible calls, including estimates. The checked
counter records successful bounds checks before actual binding. Neither proves
successful GPU execution. No changes to WSI, atomics, queues, decoder or kernel.
If no eligible calls appear, do not attribute any change to disabling AFRC.
Compare session 1 progress, visible intro and transition before evaluating 0xc1.
The new array fixture uses synthetic padded offsets, not GPU readback.

Android ARM64 build 49926930203 succeeded for 7643ffdd804aa96bdbbfc0e63a32d1aa5191eeb5.
Outer artifact 17059606497 SHA256 f4af08448816a41419ab13d00cb3f70f041495321195cc5783c0bee2f367327e.
The workflow filename retains V14. Select V14.1 BC control in loader metadata.

### V14.2 compute spill control

V14.1 retest confirmed the package and AFRC bypass. Intro visible, second
codec 9253 DQout. First CPU crash report at 00:26:25.406 predates the
4096 TLS generation at 27.576 and CSF report at 30.146. V14.1 ELF
2c3fc8092f01019a9b5bd947a172a0c48423b108 resolves LR-4 (0x12fcb74)
to unsafe_free's destructor dispatch, with a non-executable Mali mapping
as destination. Two recursive returns then bi_compile_variant, compute
pipeline creation. The invalid header is observed at teardown. The writer
and relationship to 0xc1 remain unknown. All 30 pending stream ranges
matched live BO extents, which says nothing about referenced data residency.

Test a single change to patch 153. Recompute interference after one compute
spill so subsequent choices see the rewritten instructions and temporaries.
Leave the second half of the existing iteration budget available for batch
spilling. Other stages unchanged. Potentially slower. Trace rebuilds and
large compute teardown by thread. No suppression of destructors or errors.
No proof of a spill bug. If the rebuild marker is absent the control has
not demonstrated a multi-failure case. Keep V14.1 WSI and BC behavior.

### V14.3 G715 control

V14.2 hardware: first decoder 702 DQout, second started without throughput
stats. Presentation continued. No observed 0xc1 or SIGSEGV. 78 sampled RA
rebuilds, 36 paired cleanup logs. No world load to validate the crash.
Restore V14.1 patch 153 batch behavior. Keep the cleanup telemetry.
Relative to V14.1 the behavioral control is the default vertex store feature
only on GPU 0xb8a21020. Honor explicit force and log the effective value.
Check for vertexStores=0 before interpreting results. Fragment features,
WSI, BC and TLS policies unchanged. Patches 078/119/jm-v9 013 establish
the feature path. See zenithblue-oss/panvk-kbase-android issue 29 (different
device and fault) and skoghostz/cherry-native issue 17 (possible increased
residency on fallback). This is an app-path experiment, not an MMU fix.
Keep prewarm skip near three seconds and start promptly at the menu.

### V14.4 notification coverage

V14.3 vertexStores=0 forced=0, full video (9253 DQout), 49 paired
cleanup logs, no recorded native signal. CSF 0xc1 still occurred 72 ms
after TLS stride 4096. Nonzero sideband classified unknown. Six captures
show a 4827 draw / 12 clear-copy submission in the hang report, but only
a partial submission is confirmed here. No per-queue snapshot in V14.3.
Keep V14.3 behavior for comparison. Add missing completion error snapshot
and device-wide scalar history at group notification (64 records newest
first). No queue pointer retention. Emission does not mean published,
fetched or pending. Match reflects VA tracking at dump time only.

### V14.5 pre-CALL cache control

V14.4 confirmed group 0 exception 0xc1 with zero sideband 19 ms after
TLS stride 4096. All 64 emission records and nine pending stream ranges
matched live BO extents. At seq 78439 all three extract positions were
just past the ring CALL. That does not identify a faulting instruction.
Recent observed flush IDs include 19809, 1 and 0xffffe0. These may be
legitimate values. No native fatal signal or unpaired compute cleanup.
The 4827 draw / 12 clear-copy workload recurred.

RC3 patches/csf/007-gpu-queue-kbase.patch uses FLUSH_CACHE2 before CALL.
The pinned kbase_kmod.c uses ID 0 on missing user register mapping.
Linux include/uapi/drm/panthor_drm.h latest_flush documents zero as
unconditional. Use that operand in the equivalent CS sequence here, not
Panthor ioctls. Keep the real observed ID for diagnostics. No changes to
CPU MEM_SYNC, TLS, vertex policy or completion. More cache traffic possible.
This tests stale command/descriptor visibility, not proof of cause.

### V14.6 compiler liveness

V14.5: 9253 second-session outputs, no CSF fault recorded before vk-prewarm
SIGSEGV. ELF SHA256 1950456f751e478bf8b6596533256f321259596a0a8a63b44e8a7bea24280bfa.
LR-4 0x12fd004 unsafe_free, caller 0x1544a74 bi_compute_liveness_ssa,
second ralloc_free (+112 block field, ssa_live_out). Execution attempted
in a non-executable Mali mapping. Similar teardown symptom in V14.1.
This identifies the victim, not the writer. GPU cache experiment inconclusive.

Droid-Deck/DroidDeck external/MaliBridge -> ASEbrahim/MaliBridge.
server/server_hang.c inspired pre-RA identification using Mesa's existing
source hash prefix (zero may be unavailable, not a unique pipeline ID).
No copying code, no signal/longjmp recovery, skipped draws or server dependency.
Use one block-owned pair and one pass-local scratch instead of retaining a
new temporary per predecessor visit until block destruction. Same worklist
and transfer equations. Test for native fault, CSF fault and first visible
world frame separately. No assumption that this fixes GPU translation.

### V14.7 – push storage and end of vertex suppression experiment

DroidDeck uses the phone's Vulkan driver via ASEbrahim/MaliBridge. Its
server/server_nulldesc.c distinguishes absent descriptors from real resources.
PanVK v11 already emits native null descriptors. Keep those semantics. Audit
the destination storage instead. In pinned Mesa panvk_cmd_desc_state.h the
push array has MAX_PUSH_DESCS (32) hardware slots. panvk_get_desc_stride
sums texture and sampler counts for combined bindings. 17 ordinary combined
descriptors need 34 slots. The CPU writes and upload copy both use the expanded
layout. V14.6 AArch64 cmd_get_push_desc_set clears 1024 bytes on reuse.
Provision six slots per logical descriptor (three texture plus three sampler
planes), check layout capacity before either entry point mutates command
state, report first crossing per path. Preserve the advertised logical limit.
The existing sizeof-based allocation and recycling track the new size.

V14.1 retest and V14.5 show 0x350000000019 and a second 0x10000000019
32 bytes later in the compiler crash dump. These match Simple Buffer headers
of size 53 and 256 in genxml/v10.xml. This does not identify a writer or
prove use of push descriptors. The ordinary aligned UBO/SSBO path would not
normally generate size 53. Check expanded push markers on device.

Restore the RC3 vertex feature expression, retaining logging. V14.3 and
V14.4 still hit 0xc1. Cherry explicitly warns about missing vertex-only
texture reads in V14.3/4/5 (3/3/2 occurrences, none in earlier V14.x logs).
Do not force capabilities. WSI, compiler and TLS unchanged from V14.6.
Hardware validation pending. Keep the CPU and GPU failure hypotheses separate.

### V14.8 – isolate internal set 0 during graphics and compute operations

V14.7 widened the command object but missed both fixed 32-slot snapshots
in panvk_cmd_meta.h. With an active push set 0, meta_*_start still copied
desc_count * 32 bytes into those arrays. 34 slots cross that boundary by
64 bytes. Stop using V14.7. No V14.7 phone log or evidence of actual
crossing on this workload yet.

Reference: Mesa d21aa333708f96fc76ecd6416a2765a35353c052 and
Alhkxsj/mesa src/panfrost/vulkan/panvk_vX_cmd_meta.c separate application
push state from meta draws. Retain the RC3 pool, CPU staging and upload ABI.
Save the bound set, push pointer and dirty bit independently. Reuse an
internal staging object per descriptor state. Nested operations detach the
spare while in use. Additional objects stay on the original command buffer
list until reset. Graphics and compute have separate state. No stack copy,
no new BO ownership, no change to WSI or features.

Asterwake dm/gfx/vk_android/vka_pso.c selects push by logical count and
driver limit. The compiled Cherry APK may differ. New bounded log markers
report actual active push slot usage on entry per path and size class.
Inspiration from Alhkxsj/panvk-kbase-validation: test observable data, not
just successful calls. Run the exact generated enter/leave helpers on host
with 4632 combinations of sizes, bindings, dirty bits and reuse, checking
nested restores and byte preservation. Not GPU readback or CTS validation.
G720 device parameters, Panthor kernel handling, and MaliBridge dummy
resources were not transplanted. No -5 placement signature in V14.1/4/5.
