# M4 workspace microbenchmark v2: a copy-on-write provider on a real large tree

Scripts: `scripts/bench/workspaces-v2.sh`, `workspaces-v2-feel.sh`, `feel-ops.sh`, `feel-edit.sh`, `profile-create.sh`, `mechanisms.sh`, `lookupcost/`.
Evidence, all beside this file, named per claim below: `m4-overlay-bench.tsv` (58 series), `m4-overlay-bench.log`, `m4-overlay-feel.tsv`, `m4-overlay-feel-summary.md`, `m4-overlay-feel.log`, `m4-overlay-feel-edit.tsv`, `m4-overlay-profile.txt`, `m4-overlay-profile-stores.txt`, `m4-overlay-lookupcost.txt`, `m4-overlay-queue.log`, `m4-overlay-mechanisms.txt`, `m4-overlay-env.txt`. LLM-free.

## Verdict

**Supported for disk and create time. The stated cost is real and larger than expected on cold reads through FUSE.**

Claim, written before running (header of `workspaces-v2.sh`): "An overlay workspace of the Linux tree costs a mount and a few KB of git state, not a checkout: 1,000 workspaces fit where full-copy providers stop at about 40 on the same disk, and it costs reads through FUSE and one helper process per mount."

- **Disk:** 1,000 Linux workspaces take 1,977 MB in total, with each one past the base costing 124 KB (N=10 to N=1000 `du` difference, `m4-overlay-bench.tsv`). A full copy takes 1,856 MB per workspace. "A few KB" was too low by a factor of about 30, and is still 15,000 times below a copy.
- **Create:** 70 ms per Linux workspace at N=1000 over fuse-overlayfs, against 27–35 s for the full copies. Create time does not depend on the tree: Rich and Linux match at N=1000 (73 and 70 ms).
- **The cost:** the first `git status` in a fresh FUSE workspace is 10–15 s on Linux (2.3–5.6 s for a full copy, 0.8–1.0 s on kernel overlay), and each helper grows from about 1.6 MB to about 50 MB RSS once a workspace has been walked. Warm status is 1.7x a clone on both mechanisms. A warm edit and commit shows no measurable difference.
- **"About 40" was not measured.** The full-copy Linux series ended early by a script failure, after 3 of 10 rows. It is arithmetic from those rows: 43–46 workspaces (see below).

## Environment

From `m4-overlay-env.txt` and `m4-overlay-mechanisms.txt`: kernel 7.0.0-42, 4 cores, 7,931,912 kB RAM, ext4 on `/dev/sdb` (non-rotational, attached volume), git 2.53.0 on the host and 2.47.3 in the container, fuse-overlayfs 1.13-dev, fusermount3 3.18.2, bubblewrap 0.11.1. Runs from 2026-11-06 21:19 to 2026-11-07 01:56 UTC (timestamps in `m4-overlay-bench.log`, `m4-overlay-feel.log` and `m4-overlay-queue.log`).

**The machine was loaded throughout.** Other builders shared the 4 cores: load across the 58 series was 4.65 to 15.36 (columns `load0`, `load1` of the TSV, per row in the table), and 6.98 to 12.42 during the feel runs (`m4-overlay-feel.tsv`). Providers were interleaved within a repetition in each phase, but the phases ran hours apart: Linux overlay and Linux full-copy rows did not see the same load. Their differences are large enough for that not to matter; smaller ones are called out below.

Trees (`m4-overlay-env.txt`):

| tree | commit | tracked files | checkout, allocated | `.git` |
|---|---|---|---|---|
| Linux | `a91337fb` (2026-11-06), `git clone --depth 1`; the bench trunk is that exact tree as one root commit `62266e76`, because a shallow trunk cannot be walked from a workspace | 97,360 in 6,338 directories | 1,935,118,336 B | shallow clone 314,421,248 B; trunk after gc 304,312,320 B |
| Rich | `9d8f9a37`, a copy of `.work/rich-upstream` | 553 | 20,934,656 B | trunk 52,846,592 B |

Binaries: `fleet` built at 21:10 from the working tree at that moment, which held another builder's uncommitted edits (`build.txt` text in `m4-overlay-env.txt`); `overlayctl` at 21:14. Later provider edits (`context.WithoutCancel` on the failure path, `workspace_root`, `Open`) do not touch a measured path.

## Mechanism of each number

`overlay` in every table is **fuse-overlayfs on the host**, mounted with `xattr_permissions=2,lowerdir=…,upperdir=…,workdir=…` and nothing else. `overlay-kernel` is the **kernel's overlayfs inside one rootless container** with `--cap-add SYS_ADMIN`, git 2.47.3. In the feel table the kernel side is **the kernel's overlayfs through bubblewrap's own `--overlay`**, with the host's git. Evidence for what this user can mount, including why a process inside bwrap cannot mount for itself: `m4-overlay-mechanisms.txt`.

**Tuning gap:** a tuning pass over `threaded=1`, `timeout=60`, `noacl`, `static_nlink`, `writeback=1` and `fsync=0` showed no clear gain, with three repetitions at high load. Its output was not saved, so no number from it is reported and defaults stand. `fuse-overlayfs` is therefore not proven tuned: the checklist's question 2 is open for this side.

## Columns

| column | meaning |
|---|---|
| runs, created | repetitions of the series; workspaces it actually made |
| base s | build of the immutable base, once per series, apart from the create loop; overlay only |
| create ms/ws | wall time of the create loop divided by workspaces created, one process per create as `fleet workspace create` runs; median (min–max) over runs |
| destroy ms/ws | wall time of destroying all of them including a final `sync`, per workspace |
| du MB | `du -xsB1` of the series root in MiB: allocated blocks, each hard-linked inode once, never walking a mount. Overlay includes the base |
| df MB | `df` used delta on the volume in MiB. Others wrote to this volume, so trust `du` where they differ (Rich N=1010: 389 against 89) |
| helper PSS MB, all idle | sum of PSS over every fuse-overlayfs process after the create loop. PSS, since RSS counts shared libraries once per process: at Linux N=1000 the RSS sum is 1,661,136 kB and the PSS sum 286,184 kB |
| helper RSS MB, one after status | the largest single helper after the sample was walked (status, `ls-files`, `find`) |
| status s | first `git status` in each sampled workspace (time to first usable state); median of the sample, then median (min–max) over runs |
| fail | failed creates and destroys, plus leftovers after destroy, summed over runs |
| verified | sampled workspaces with the right tracked count, the right non-directory file count and a clean status. Sample: all at N≤20, else 20 evenly spaced |
| isolated | sampled workspaces where an edit and a new file in each one appeared in no other, with the base unchanged by hash |
| load | lowest and highest 1-minute load at the start and end of any create loop in the row |

Repetitions fall short of the checklist's five wherever the row says so: N=100 has 3, N=1000 has 1, and Linux full copy has 2 and 1. Read those as single measurements, not as medians.

## Results

| tree | N asked | provider | runs | created | base s | create ms/ws | destroy ms/ws | du MB | df MB | helper PSS MB, all idle | helper RSS MB, one after status | status s | fail | verified | isolated | load | stop |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| rich | 10 | clone | 5 | 10 | – | 357 (337–511) | 81 (59–153) | 201 (201–201) | 201 (190–201) | – | – | 0.17 (0.12–0.20) | 0 | 10/10 | 10/10 | 8.4–11.1 |  |
| rich | 10 | worktree | 5 | 10 | – | 274 (252–332) | 50 (38–227) | 200 (200–200) | 201 (198–201) | – | – | 0.21 (0.14–0.32) | 0 | 10/10 | 10/10 | 8.8–11.5 |  |
| rich | 10 | overlay | 5 | 10 | 1.5 (1.4–3.6) | 122 (91–221) | 63 (36–116) | 21 (21–21) | 21 (21–23) | 3 | 1.9 | 0.14 (0.07–0.27) | 0 | 10/10 | 10/10 | 8.9–11.3 |  |
| rich | 10 | overlay-kernel | 5 | 10 | 1.5 (1.4–2.0) | 78 (50–141) | 64 (52–88) | 21 (21–21) | 21 (21–22) | – | – | 0.04 (0.02–0.04) | 0 | 10/10 | 10/10 | 8.6–11.4 |  |
| rich | 100 | clone | 3 | 100 | – | 465 (349–570) | 49 (43–49) | 2013 (2013–2013) | 2011 (2011–2016) | – | – | 1.02 (0.36–1.07) | 0 | 20/20 | 20/20 | 8.1–11.9 |  |
| rich | 100 | worktree | 3 | 100 | – | 302 (296–333) | 37 (33–60) | 1997 (1997–1997) | 2006 (1998–2009) | – | – | 0.90 (0.48–1.03) | 0 | 20/20 | 20/20 | 8.3–11.3 |  |
| rich | 100 | overlay | 3 | 100 | 1.6 (1.5–1.6) | 88 (78–128) | 64 (53–80) | 32 (32–32) | 31 (2–33) | 25 | 1.9 | 0.08 (0.07–0.08) | 0 | 20/20 | 20/20 | 8.5–11.1 |  |
| rich | 100 | overlay-kernel | 3 | 100 | 1.5 (1.4–1.9) | 86 (46–98) | 60 (41–60) | 32 (32–32) | 33 (31–35) | – | – | 0.02 (0.02–0.02) | 0 | 20/20 | 20/20 | 9.3–11.4 |  |
| rich | 1000 | clone | 1 | 1000 | – | 275 | 38 | 20125 | 20131 | – | – | 0.86 | 0 | 20/20 | 20/20 | 4.4–4.7 |  |
| rich | 1000 | worktree | 1 | 1000 | – | 305 | 69 | 19969 | 20058 | – | – | 0.89 | 0 | 20/20 | 20/20 | 4.8–5.2 |  |
| rich | 1000 | overlay | 1 | 1000 | 1.9 | 73 | 37 | 141 | 150 | 245 | 1.9 | 0.06 | 0 | 20/20 | 20/20 | 6.9–7.1 |  |
| rich | 1000 | overlay-kernel | 1 | 1000 | 1.5 | 58 | 60 | 141 | 150 | – | – | 0.02 | 0 | 20/20 | 20/20 | 5.5–6.8 |  |
| rich | 1010 | overlay | 1 | 570 | 2.2 | 181 | 114 | 89 | 389 | 139 | 1.9 | 0.12 | 0 | 20/20 | 20/20 | 10.3–12.1 | stopped at N=570: MemAvailable under 1 GB (575 MB) |
| linux | 10 | clone | 2 | 10 | – | 33942 (32922–34961) | 11059 (10454–11664) | 18556 (18556–18556) | 18290 (18134–18446) | – | – | 2.29 (1.84–2.73) | 0 | 10/10 | 10/10 | 10.4–12.4 |  |
| linux | 10 | worktree | 1 | 10 | – | 27082 | 12104 | 18455 | 17946 | – | – | 5.64 | 0 | 10/10 | 10/10 | 11.1–11.3 |  |
| linux | 10 | overlay | 5 | 10 | 29.1 (28.0–42.9) | 94 (58–248) | 273 (196–937) | 1857 (1857–1857) | 1868 (1800–1915) | 3 | 49.2 | 14.57 (11.43–20.11) | 0 | 10/10 | 10/10 | 9.1–15.4 |  |
| linux | 10 | overlay-kernel | 5 | 10 | 24.7 (21.7–27.4) | 50 (42–86) | 329 (253–369) | 1857 (1857–1857) | 1857 (1857–1968) | – | – | 1.00 (0.86–1.27) | 0 | 10/10 | 10/10 | 9.0–14.8 |  |
| linux | 100 | overlay | 3 | 100 | 28.4 (24.2–31.8) | 96 (85–98) | 92 (81–109) | 1868 (1868–1868) | 1872 (1868–1884) | 29 | 49.9 | 13.02 (10.87–13.04) | 0 | 20/20 | 20/20 | 8.6–13.8 |  |
| linux | 100 | overlay-kernel | 3 | 100 | 22.3 (21.1–25.9) | 47 (43–66) | 71 (71–88) | 1868 (1868–1868) | 1869 (1846–1882) | – | – | 0.79 (0.76–1.16) | 0 | 20/20 | 20/20 | 7.4–10.9 |  |
| linux | 1000 | overlay | 1 | 1000 | 23.4 | 70 | 72 | 1977 | 1985 | 279 | 49.4 | 10.03 | 0 | 20/20 | 20/20 | 5.5–5.9 |  |
| linux | 1000 | overlay-kernel | 1 | 1000 | 21.4 | 60 | 60 | 1977 | 1975 | – | – | 0.85 | 0 | 20/20 | 20/20 | 6.5–7.3 |  |

Failures: 0 across all 58 series; every sample verified and isolated in full; 0 `VERIFY FAIL`, `ISOLATION FAIL` or `LEFTOVER` lines in `m4-overlay-bench.log`.

**What limited each series:**

| series | limited by | evidence |
|---|---|---|
| Linux clone, worktree | CPU and I/O inside git's checkout at load above 10; disk would stop them next | `unpack_trees` is 27.4 of 27.5 s in the clone and 31.9 of 33.0 s in the worktree (`m4-overlay-profile.txt` section 1). Ended early by the script, below |
| Rich clone, worktree, N=1000 | nothing: all 1,000 made, about 20 GB each | table |
| Overlay, fuse and kernel, N≤1000 | nothing: all asked for were made | Create time per workspace is flat with tree size and N, so it is process and mount cost. Inferred from that; **not profiled** |
| Overlay fuse, N=1010 | MemAvailable on a loaded box, at the 1 GB safety floor | below |
| FUSE first status | crossings to the helper per file; not profiled | 13.0 s against 0.79 s on kernel overlay over the same base shape at N=100, same tree |

A side cost of mount churn: PID 1 used 1,156 clock ticks (11.6 s at `CLK_TCK` 100) during the Linux FUSE N=1000 series, against 19 and 4 ticks for the Rich N=1000 full copies (`pid1` column). Other builders' Docker use also lands here, so read it as an order of magnitude.

### The N=570 memory stop

`rich overlay` asked for N=1010 and stopped at **N=570: MemAvailable under 1 GB (575 MB)** (`m4-overlay-bench.tsv`, `m4-overlay-bench.log`). That is a measured stop for this box under that load. **It is not a per-helper ceiling:**

| series | MemAvailable, start → end of create (kB) | drop | helper PSS, idle | load |
|---|---|---|---|---|
| Rich overlay, N=1000, completed | 3,637,068 → 3,247,304 | 380 MiB | 250,384 kB | 7.11→6.92 |
| Rich overlay, N=1010, stopped at 570 | 2,665,328 → 799,572 | 1,822 MiB | 142,670 kB | 10.26→12.08 |

The same provider made 1,000 with a 380 MiB drop, so most of the 1,822 MiB went to something else, while 570 helpers held 139 MiB. It started with about 1 GB less free as well. What consumed it was not recorded in a file, so the run does not name the process.

**The helper ceiling that the data does support is active helpers.** An idle helper costs about 286 kB PSS (286,184 kB / 1,000). A helper whose workspace has been walked holds about 50 MB: with 20 of 100 helpers walked on Linux, the sum is 999,188–999,568 kB PSS. That is about 49 MB each. Arithmetic: 1 GB of free memory holds about 20 active Linux workspaces. Rich helpers stay small (1.9 MB after status), because the cost follows the file count. Kernel overlay has no helpers, so this limit does not exist there.

**`mount_max` was not reached.** fusermount3's default of 1000 is what `m4-overlay-mechanisms.txt` records from `/etc/fuse.conf`. Linux and Rich both made exactly 1,000 with 0 failures, and the N=1010 probe stopped first on memory. A 1,001st mount was never attempted, so 1,000 as the hard limit is the documented default, not an observation here.

### Full-copy Linux rows and the disk floor

Three rows exist: clone N=10 reps 1 and 2, worktree N=10 rep 1 (`m4-overlay-bench.log`). The next series, worktree rep 2, created nothing and `workspaces-v2.sh` died on `ids[0]: unbound variable`. No create error was printed and the disk was far from its floor, which points to the memory floor, then applied to every provider, stopping it at N=0; the script died before logging the reason, so this is inference. The guard for this is now in place and exercised (`inner rich clone 0 0 no` exits 0), and the memory floor applies only where a workspace holds helper memory. A resume attempt died with its session and left an empty log and no rows.

**The disk floor was therefore not reached in a run.** Arithmetic, not measurement: one clone is 1,945,744,589 B (`du` / 10), the rule stops under 5 GiB, so **46** workspaces fit in the 96,023,240,704 B free just after the Linux clone and **43** in the 89,569,341,440 B free when this was written (`m4-overlay-env.txt`). Against 1,000 overlay workspaces in 2,072,662,016 B.

## What an agent feels, on the Linux tree

5 alternating runs per side plus one unreported warm-up (`m4-overlay-feel-summary.md`, from `m4-overlay-feel.tsv`). Load 6.98–12.42. Seconds, median (min–max). Each op checked its work: status empty, 16,257,583 bytes read from 998 files, `Linus Torvalds` in 574 files, HEAD moved (`m4-overlay-feel.log`).

| op | clone | overlay, fuse-overlayfs | overlay, kernel | fuse / clone | kernel / clone |
|---|---|---|---|---|---|
| status_cold | 2.28 (1.76–2.87) | 41.13 (34.06–50.07) | 4.02 (3.73–4.55) | 18.0x | 1.8x |
| status_warm | 0.76 (0.51–0.85) | 1.30 (0.85–1.72) | 1.29 (1.21–1.64) | 1.7x | 1.7x |
| read1000_first | 1.87 (1.60–2.26) | 2.32 (1.94–2.48) | 1.89 (1.76–3.35) | 1.2x | 1.0x |
| read1000_again | 0.07 (0.05–1.01) | 0.23 (0.21–1.77) | 0.09 (0.08–1.52) | 3.5x | 1.4x |
| grep_first | 147.49 (130.56–159.64) | 224.89 (217.01–278.05) | 169.26 (145.71–176.74) | 1.5x | 1.1x |
| grep_again | 155.90 (146.69–168.20) | 261.80 (200.59–328.75) | 169.08 (155.17–187.94) | 1.7x | 1.1x |
| edit_commit | 2.58 (1.53–3.01) | 16.80 (16.54–50.44) | 4.74 (2.67–5.15) | 6.5x | 1.8x |

Read these with the run order in mind, since it shapes the worst numbers:

- **"cold" is a fresh mount, not a cold disk.** The underlying ext4 caches cannot be dropped without root. A clone has no mount to refresh, so its cold column is only the first status of its run.
- **Cold FUSE status here (41 s) is worse than in the table above (10–15 s)**, because each reported run follows the previous runs' full-tree greps, which churn the caches on a box this size. Kernel shows the same pattern (4.0 s against 0.8–1.0 s). 41 s is what status feels like after heavy reads under memory pressure; 10–15 s is the fresh-workspace figure.
- **`edit_commit` at 6.5x is that same cache churn, not the cost of editing.** It runs straight after two full-tree greps. With status run just before it instead, on warm caches (`m4-overlay-feel-edit.tsv`, 5 alternating runs, load 10.59–13.56): **clone 1.46 s (1.45–2.58), FUSE 1.42 s (1.30–1.68). No measurable difference.**
- **`grep -r` is not bound by grep's own CPU.** One run per side (`m4-overlay-feel-edit.tsv`): clone wall 153.3 s with user 2.0 + sys 8.6; FUSE wall 312.6 s with user 2.4 + sys 8.6, helper CPU not counted. Wall time is spent waiting, so the medians above are mostly I/O and contention at this load, and the 1.5–1.7x gap is the figure to carry.
- **The kernel warm-up's 150.8 s first status is excluded by design and is an artefact of this rig** (`m4-overlay-feel.log`, `rep=0`): the base index was built as container root and read on the host as uid 1000, so one re-hash ran. Reported runs are 3.7–4.6 s.
- A FUSE helper ended every run at 48–49 MB RSS (`m4-overlay-feel.log`), matching the table.

## What a kernel-overlay host would change

Same base, same layers, same git state: measured in `overlay-kernel` and the feel kernel column. First status 0.8–1.0 s instead of 10–15 s on Linux; warm status unchanged at 1.7x a clone; `grep` 1.1x instead of 1.5–1.7x; no helper processes, so no per-workspace memory and no `mount_max`. Disk is identical (1,977 MB at N=1000). The seal becomes a read-only bind enforced by the kernel. What it requires is privilege over the mount namespace, and the mounts live only in that namespace, so fleetd and the agents must share it. On this host that means a container with `CAP_SYS_ADMIN`, or one bwrap namespace per agent process.

## The 14–18% slower clone create from v1

**Cause named for the large tree, and it is partial; not worth fixing.** The one counted difference between the two creates is failed loose-object lookups: a clone-with-alternates probes its own empty object store for each file before reaching trunk's. Failed lookups under `objects/XX`: 408,652 against 97,658 (`m4-overlay-profile.txt` section 3); split by store (`m4-overlay-profile-stores.txt`), the clone makes 200,957 failed opens and 110,037 failed stats in its own store (310,994, or 3.19 per file) plus 97,254 opens in trunk's, while the worktree makes only 97,254 in its own. `strace -c` agrees: 408,364 `openat` and 323,865 `newfstatat` against 201,021 and 110,089 (section 2). Each failed lookup costs 3.64 µs (3.55–3.80, 5 runs at load 3.7, `m4-overlay-lookupcost.txt`), so that is 1.13 s of a Linux create and, scaled to v1's 62,897 files, 0.73 s of v1's 1.6 s gap: about half at that lookup cost, with the rest unattributed. On Rich it is only 6 ms of an 83 ms gap, so it does not explain the small tree, where process starts remain the likely cause and were not separately timed. The gap itself is load-sensitive: this run shows 30% on Rich at N=10, 54% at N=100, the reverse at N=1000 (one run each) and 25% on Linux (2 runs against 1), while the five alternating untraced factor runs at load 10–12 show no measurable difference (`m4-overlay-profile.txt` section 4): `fleet-clone` 34.91 s (24.52–42.44) against `worktree-own-pack` 27.08 s (23.66–48.45). **`checkout-alternates` at 19.82 s is the fastest of its five runs and is not evidence:** its median is 27.18 s (19.82–71.81), and the same checkout with no alternates at all was slower, 33.73 s (23.59–39.82). Fixing it would need a change in git; the overlay provider removes the checkout altogether.

## Noise and limits of this run

- Rich clone first status rises from 0.17 s at N=10 to 1.02 s at N=100 and 0.86 s at N=1000, with the worktree tracking it. Not investigated. The expected cause, 20 GB of checkouts pushing files out of the page cache, is unconfirmed.
- Overlay Rich N=100 `df` has a minimum of 2 MB against a `du` of 32: others freed space during that series.
- Differences inside these ranges are no measurable difference: overlay against overlay-kernel create time (Linux N=100: 96 (85–98) against 47 (43–66) separates; Rich N=100: 88 (78–128) against 86 (46–98) does not).
- N=1000 rows are one run each and N=1010 is one run; the destroy figures include a `sync`, so small-N rows on a large tree are dominated by it.
