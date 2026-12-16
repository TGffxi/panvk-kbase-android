#!/usr/bin/env python3
"""Offline logcat timeline and AArch64 call sites. Input: log and extracted adpkg directory."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

def analyze(path, package):
    src = json.loads((package / 'SOURCE.json').read_text())
    meta = json.loads((package / 'meta.json').read_text())
    lib = package / 'libvulkan_panfrost.so'
    if hashlib.sha256(lib.read_bytes()).hexdigest() != src['binarySha256']:
        raise ValueError('package binary SHA mismatch')
    print('Package', meta['name'], src['forkCommit'])
    jobs = set()
    live = set()
    cleanup = set()
    matched = set()
    trace = set()
    counters = [0, 0]
    with path.open(errors='replace') as lines:
        for i, line in enumerate(lines, 1):
            fields = line.split(maxsplit=5)
            if len(fields) != 6:
                continue
            _, t, pid, tid, _, msg = fields
            if '[nxlaunch] GPU driver:' in msg:
                matched.discard(pid)
                trace.discard(pid)
                if '[nxlaunch] GPU driver: ' + meta['name'] + ' (' in msg:
                    matched.add(pid)
            if pid not in matched:
                continue
            if 'compute rebuild pass=' in msg:
                counters[0] += 1
            if 'compute cleanup begin' in msg:
                cleanup.add((pid, tid))
                counters[1] += 1
            if 'compute cleanup end' in msg:
                cleanup.discard((pid, tid))
            if 'CRASH sig=' in msg:
                print(i, t, 'CPU signal report')
                trace.add(pid)
            if 'Fatal signal ' in msg:
                print(i, t, 'libc fatal signal', tid)
            if 'TLS generation: stride=' in msg:
                print(i, t, 'TLS stride', msg.split('stride=')[1].split()[0])
            if 'exception 0xc1' in msg:
                print(i, t, 'CSF 0xc1')
            if pid in trace and ('CRASH sig=' in msg or '[dm] bt:' in msg):
                # The return PC points past the four-byte AArch64 call.
                calls = [hex(int(x, 16)-4) for x in re.findall(r'libvulkan_panfrost\.so\+(0x[\da-fA-F]+)', msg)]
                if calls:
                    result = subprocess.check_output(['addr2line','-f','-e',str(lib),*calls], text=True)
                    print('Driver call sites', list(zip(calls, result.splitlines()[::2])))
                if '[dm] bt:' in msg:
                    trace.discard(pid)
            entry = re.search(r'pending CS: subqueue=(\d+) seq=(\d+).*stream=(0x\w+)/(\d+)', msg)
            if entry:
                jobs.add((pid,*entry.groups()))
            hit = re.search(r'VA pending CS candidate: addr=(0x\w+) bytes=(\d+) match=2 ', msg)
            if hit:
                live.add((pid,*hit.groups()))
    if not matched:
        raise ValueError('no matching launcher package name in capture')
    print('Unique pending jobs',len(jobs),'live range matches',sum((p,a,n) in live for p,q,s,a,n in jobs))
    print('Rebuild samples, cleanup starts',counters,'unpaired cleanup threads',sorted(cleanup))

if __name__ == '__main__':
    analyze(Path(sys.argv[1]),Path(sys.argv[2]))
