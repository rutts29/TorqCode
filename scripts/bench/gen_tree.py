"""Generate a synthetic source tree of at least TARGET_MB megabytes: gen_tree.py OUT_DIR TARGET_MB [SEED].

Why synthetic: the claim under test is about checkout size, and a 1 GB+ real repo (a kernel, Kubernetes)
means a multi-GB network download for a tree whose only role here is "many files, a lot of bytes".
Shape (fixed by SEED, so a rerun makes the same tree):
  - file sizes log-normal (median 6 KB, sigma 1.5, capped at 8 MB), i.e. many small files and a heavy tail;
  - ~15 files per directory on average, directories 2-7 levels deep, uneven fan-out;
  - a mix of extensions with the sizes a real tree has (.py .c .h .js .json .md .txt .yaml .html);
  - text content drawn from a Zipf-weighted vocabulary, so it compresses roughly like source code
    (a few x with zlib); every file is a different slice of a shared text pool plus a unique header line, so no two
    blobs are identical and git cannot dedupe them (it can still delta them when packing).
It is NOT a real codebase: no import graph, no realistic delta structure between files.
"""
import math
import os
import random
import sys

out, target_mb = sys.argv[1], int(sys.argv[2])
seed = int(sys.argv[3]) if len(sys.argv) > 3 else 4
rng = random.Random(seed)

vocab = ["".join(rng.choices("abcdefghijklmnopqrstuvwxyz_", k=rng.randint(2, 10))) for _ in range(3000)]
weights = [1 / (i + 1) ** 0.9 for i in range(len(vocab))]
pool = [" ".join(rng.choices(vocab, weights, k=rng.randint(3, 14))) for _ in range(60000)]
corpus = ""
for _ in range(4):  # ~16 MB of text; each file is a random slice of it plus a unique header
    rng.shuffle(pool)
    corpus += "\n".join(pool) + "\n"
exts = [(".py", 40), (".c", 10), (".h", 8), (".js", 10), (".json", 8), (".md", 5), (".txt", 8), (".yaml", 5), (".html", 6)]
ext_names, ext_w = zip(*exts)

dirs = [out]
os.makedirs(out, exist_ok=True)
total, n = 0, 0
target = target_mb * 1024 * 1024
while total < target:
    # grow the directory tree as files arrive: ~1 new directory per 15 files
    if rng.random() < 1 / 15 or len(dirs) == 1:
        parent = rng.choice(dirs)
        depth = parent[len(out):].count(os.sep)
        if depth < 7:
            d = os.path.join(parent, f"{rng.choice(vocab[:400])}{len(dirs)}")
            os.makedirs(d, exist_ok=True)
            dirs.append(d)
    d = rng.choice(dirs)
    size = min(int(rng.lognormvariate(math.log(6000), 1.5)), 8 * 1024 * 1024)
    off = rng.randrange(len(corpus) - size - 1) if size < len(corpus) - 2 else 0
    body = f"# file {n} seed {seed}\n" + corpus[off:off + size] + "\n"
    path = os.path.join(d, f"f{n}{rng.choices(ext_names, ext_w)[0]}")
    with open(path, "w") as f:
        f.write(body)
    total += len(body)
    n += 1
print(f"generated {n} files, {len(dirs)} directories, {total / 1e6:.0f} MB apparent in {out}")
