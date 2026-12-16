#!/usr/bin/env python3
"""Summarize threadtime evidence locally. Never interpret missing stats as zero FPS."""
import re
import sys
from collections import Counter

def summarize(lines):
    sessions = {}
    counts = Counter()
    for line in lines:
        for key, token in [('image_alloc_errors', 'bytes of image memory not allocated (-2'),
                           ('fault_records', 'exception 0xc1'),
                           ('layout_samples', 'V14.1 BC layout call='),
                           ('range_samples', 'V14.1 BC checked=')]:
            if token in line:
                counts[key] += 1
        if '[video-debug-dec]' not in line:
            continue
        match = re.search(r'\s(\d+)\s+\d+\s+\w\s+MediaCodec:\s+\[mId: (\d+)\]', line)
        if not match:
            continue
        key = match.groups()
        if 'setState: INITIALIZING' in line or key not in sessions:
            sessions.setdefault(key, []).append(Counter())
        current = sessions[key][-1]
        if '] queueInputBuffer: index:' in line:
            current['logged_inputs'] += 1
        stats = re.search(r'Stats (\d+)ms:.*c2\.mtk\.av1\.decoder,Qin:(\d+),.*DQout:(\d+)/', line)
        if stats:
            current['windows'] += 1
            current.update(dict(zip(('ms','qin','dqout'), map(int, stats.groups()))))
    return counts, sessions

if __name__ == '__main__':
    for i, path in enumerate(sys.argv[1:], 1):
        with open(path, errors='replace') as stream:
            counts, sessions = summarize(stream)
        print(i, dict(counts))
        for (_, mid), instances in sessions.items():
            for record in instances:
                print('  mId', mid, dict(record), '' if record['windows'] else 'throughput unknown')
