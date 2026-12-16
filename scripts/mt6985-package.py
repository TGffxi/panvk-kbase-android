#!/usr/bin/env python3
"""Create experimental loader metadata, not upstream release certification."""
import hashlib
import json
import pathlib
import subprocess
import sys
out = pathlib.Path(sys.argv[1])
root = pathlib.Path(__file__).resolve().parents[1]
def write(name, data):
    (out / name).write_text(json.dumps(data, indent=2) + "\n")
def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()
write("meta.json", {
    "schemaVersion": 1, "name": "PanVK MT6985 V13", "author": "TGffxi",
    "packageVersion": "0.1.0-mt6985-trace.13", "vendor": "Mesa",
    "driverVersion": "Mesa 26.3.0-devel MT6985 V13",
    "minApi": 35, "libraryName": "libvulkan_panfrost.so",
    "description": "Experimental V13: V10 display path, V12 LCRA rollback, scoped RC3 backports, conservative synchronization, pool trimming, fatal CSF handling, bounded GPU mappings, TLS generation ownership, cache hysteresis, BO accounting and checked compute/descriptor extents, bounded draw progress and BC decode bounds. Hardware validation pending.",
    "abi": "android-aarch64-bionic", "backend": "panvk-kbase",
    "kernelInterface": "mali_kbase", "profile": "g615-v11-csf",
    "panArch": 11, "frontend": "CSF", "prerelease": True, "published": False
})
write("SOURCE.json", {
    "mesaCommit": json.loads((root / "sources.lock").read_text())["mesaCommit"],
    "upstreamRC3": "fd6ed91eff1c8d3a83307a2348b959bb93797011",
    "forkCommit": subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip(),
    "traceSha256": sha(root / "scripts/mt6985-wsi-trace.py"),
    "memoryTransformSha256": sha(root / "scripts/mt6985_memory.py"),
    "memoryPolicySha256": sha(root / "scripts/mt6985_memory_policy.h"),
    "geometryPolicySha256": sha(root / "scripts/mt6985_geometry_policy.h"),
    "binarySha256": sha(out / "libvulkan_panfrost.so"),
    "hardwareValidation": "not performed"
})
