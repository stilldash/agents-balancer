"""Synthetic heavy task: allocate GB of memory (touching every page), then burn CPU for SECONDS.

    python3 hog.py GB SECONDS
"""
import os
import sys
import time

gb, seconds = float(sys.argv[1]), float(sys.argv[2])
t0 = time.time()
chunks = []
chunk = 64 * 2**20
# random bytes: the macOS memory compressor cannot shrink them (it works page by page and does not
# deduplicate), like real mesh/texture data; copying one random block keeps allocation fast
base = os.urandom(chunk)
for _ in range(int(gb * 2**30 / chunk)):
    chunks.append(bytearray(base))
alloc = time.time() - t0
x, i = 0, 0
end = time.time() + seconds
while time.time() < end:
    # keep touching memory so swapped pages have to come back, like a real generator would
    c = chunks[i % len(chunks)] if chunks else bytearray(1)
    x ^= c[(i * 4096) % len(c)]
    for _ in range(20000):
        x = (x * 1103515245 + 12345) & 0xFFFFFFFF
    i += 1
print(f"HOG_OK gb={gb} alloc_s={alloc:.1f} total_s={time.time() - t0:.1f}")
