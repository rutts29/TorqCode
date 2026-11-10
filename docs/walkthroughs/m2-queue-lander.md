# Walkthrough 2: the landing queue

> **Read with `0.1.0-batched-lane-and-operations.md`.** This file describes the lane at `verify_width` 1, which is the default and is unchanged. Where it says "serial", "only the head moves" or "one verification", that is width 1; at width W the first W jobs verify at once, each on the commit of the job ahead.


Milestone 2 adds one serial, verified landing lane. This walks `internal/queue` (the pure state machine, the part to know cold), `internal/engine/state.go` (where queue and leases meet), and the important parts of `internal/lander` (the worker that does the git and Docker work). Line numbers refer to the milestone 2 commit; function names are given too.

Read walkthrough 1 first. The queue follows the same pattern: commands in, events out, state folded from events.

## The lane in one picture

```
agent: land_submit(workspace, commit, lease)
          │  job_submitted + lease_frozen   (one batch)
          ▼
 submitted ──check──► checked ──rebase──► rebased ──► verifying ──► landing ──► landed
     │                                        ▲           │  │          │   job_landed + lease_released
     │                                        └───────────┘  │          │
     │                              trunk moved under the job │          └─ git update-ref main <new> <old>
     ▼                                                        ▼
  rejected (reason the agent can act on)                 needs_human ──approve──► landing
  job_rejected + lease_unfrozen
```

One lane, first in first out. Only the oldest unfinished job moves. The commit that is verified is the exact commit that lands, and trunk moves by compare-and-swap.

---

## 1. `internal/queue/queue.go`: states and `Apply`

**Lines 15–27, `JobState`.** Eight states. Two are terminal (`landed`, `rejected`). `needs_human` is a parking state: the job holds the lane until a person decides.

**Lines 29–55, `canMove`.** The transition table. The forward path is `submitted → checked → rebased → verifying → landing → landed`. The other arrows each exist for one reason:

| Arrow | Why |
|---|---|
| any non-terminal → `rejected` | a check failed |
| `verifying → verifying` | the one automatic retry of a failed verification, or a new attempt after a crash |
| `verifying → needs_human → landing` | the checker flagged something only a person may approve |
| `verifying`, `landing → rebased` | trunk moved under the job; the verified commit can no longer land |
| `checked`, `rebased → submitted` | crash recovery: redo from check |

**Lines 60–74, `RejectReason`.** A fixed vocabulary, because agents act on it: `out_of_lease` means extend the lease, `rebase_conflict` means sync and fix, `verification_failed` comes with test ids.

**Lines 105–130, `Job`.** What recovery needs is on the job: the lease id and the fencing `Epoch` captured at submit, the candidate SHA, the `Base` it was rebased onto, the `Rebased` commit being verified, and `Old`/`New` for the ref move. `Attempt` never resets, so a verifier result from an older run can never match the current attempt.

**Lines 132–144, `Times` and `Settled`.** Timestamps per stage feed the benchmark's queue-wait numbers. `Settled` is when `land_wait` returns: terminal, or parked for a human.

**Lines 146–182, `State`, `Head`, `Next`.** `Trunk` is what the tip *should* be according to the log: the SHA recorded at init, the last landing, or a move a human accepted. `Lane` is the non-terminal jobs, oldest first. `Next` is the lander's only question, "what do I work on?": the head job, unless it is parked, the queue is paused, or an unexplained trunk move is pending. One exception: a job already in `landing` always finishes, because its outcome is decided and only the ref is left.

**Lines 184–260, `Apply`.** Same rules as the lease fold: no clock, and every job move is checked against `canMove`, so a log that does not replay cleanly stops the daemon. Details worth knowing:
- `job_rebased` (line 232) resets `Failures`: a new commit to verify owes nothing to earlier failures.
- `job_landed` (line 244) sets `Trunk = New`. That is how the next "is trunk where we left it?" check knows the answer.
- A terminal job leaves the lane (line 257).

---

## 2. `internal/queue/decide.go`: commands and `Decide`

**Lines 95–178, commands.** Who may send what is in the types: commands embedding `byLander` have actor `fleetd`, those embedding `byHuman` have actor `human`, and `Submit` is the only one an agent sends. The lander never changes state directly; it reports what it found (`CheckDone`, `RebaseDone`, `VerifyDone`, `LandDone`) and `Decide` applies the rules. That keeps every rule testable without a repository or a container.

**Lines 190–270, `Decide`.** Two switches. The first (lines 197–214) is the FIFO rule: for each command, the job must be the head of the lane and in an allowed state (`head`, lines 272–284). The second builds the event.

- `ObserveTrunk` (lines 243–250): the lander reports the tip it just read. The first report becomes `trunk_initialized`. A tip that differs from `State.Trunk` becomes `trunk_moved_externally`, which makes `Next` return nothing until a human runs `fleet queue resume --accept-trunk`.
- `Resume` (lines 256–265): refuses to clear an external move unless told to accept it.

**Lines 286–302, `submit`.** Dedupe first: the same commit under the same lease returns the job it already made (a `job_resubmitted` record, no new job), unless that job was rejected, in which case the same commit is a genuine new attempt. The job captures the lease's epoch at this moment.

**Lines 304–325, `checkDone`: the fence.** Two checks, both against the lease state passed in read-only:
1. The lease is still frozen, by this agent, at the epoch the job captured. Otherwise `lease_lost`.
2. Every path the candidate touches (both sides of a rename) is covered by the lease or is a hot file. Otherwise `out_of_lease`, listing the paths.

This is "leases enforced at landing". The edit hook can be bypassed with a shell command; this cannot.

**Lines 327–365, `verifyDone`: the gate's rule.**
- A result for any attempt other than the current one returns no events at all (line 334). A verifier that was started before a crash cannot affect the job afterwards.
- `pass` → `landing`, recording `old = Base`, `new = Rebased`. If an earlier attempt had failed, the tests that failed then are recorded as flaky.
- `fail` the first time → start attempt 2. `fail` again → `rejected(verification_failed)` with the failing tests.
- `needs_human` → park, unless a human already approved this job.
- `error` → `rejected(verifier_error)`.

**Lines 66–93, the digest.** A `job_landed` event carries a `Digest`: files changed, Python symbols touched, declared checks. fleetd builds it from the landed diff. The only agent-written string is the lease goal, cut to 200 characters and wrapped in `AgentText{AgentWritten: true}` so a reader treats it as quoted data, not instructions.

---

### 2b. Changes in 0.0.2 (reviews A and B)

- **The landed chain is the log's** (decide.go:243, :257; review B1). `RebaseDone` is refused unless the base equals the log's trunk (or trunk moved outside fleetd, which records `trunk_moved_externally` and pauses the lane), and `LandDone` is refused unless `Old` equals the log's trunk. Before this, only git's compare-and-swap enforced the chain; a push between check and rebase was absorbed silently.
- **The fence runs on what lands** (decide.go:249; review A, F4). After `merge-tree`, the lander computes the paths of trunk..merged-tree and the queue checks those against the lease, not only the candidate's own diff: a rename on trunk can no longer move an edit into another agent's file. Rejection names the paths and says to sync, rebase and extend.
- **No flaky rerun on a static code** (`MayBeFlaky`, decide.go:400; review B7): one static reason fails the rerun whatever the other reasons are.
- **Recovery and a landed commit** (lander.go:160; review B2): after a crash between `update-ref` and `job_landed` followed by a human push, recovery runs `merge-base --is-ancestor` before rejecting; a job whose commit is already on trunk finishes as landed, then the push is recorded and the lane pauses.
- **Hot files** (lander.go:355; review B8): the union-merge attribute is anchored at the root, `/CHANGELOG.md`, so nested changelogs are leased like any file.
- **Baseline from the landed candidate** (`internal/verify`, `PromoteBaseline`; pilot finding): a landed candidate's full-suite result is stored as the next trunk's baseline, so a verification runs the suite once; fail and error verdicts keep nothing, flaky reruns keep the passing attempt's result, dependency-file changes fall back to a computed baseline, 16 entries kept.

## 3. `internal/engine/state.go`: where the two halves meet (118 lines)

The engine's state is now `{Lease, Queue}`. `Decide` (lines 56–101) routes by command type, and for three queue events it adds the lease change **in the same batch**:

| Queue event | Lease event added | Why |
|---|---|---|
| `job_submitted` | `lease_frozen` | A lease must not expire while its change waits in the queue. Freeze is decided first; if the lease is lapsed, released, already frozen or someone else's, the batch is just the denial and no job exists. That is the fence at submit. |
| `job_landed` | `lease_released` | The work is on trunk. |
| `job_rejected` | `lease_unfrozen` | The agent gets its lease back to fix and resubmit. |

Because the batch is one SQLite transaction, there is no moment where a job exists with an unfrozen lease, or a landed job still holds its paths. This file is the only place that rule lives.

---

## 4. `internal/lander/lander.go`: the worker

All side effects are here. Its loop (`Run`, lines 66–97): recover, then repeatedly ask `Queue.Next()` for the head job and run one step for its state. A step that fails for an outside reason (a git lock, the disk) leaves nothing on record and is retried.

**`check`.** Read the trunk tip and report it (`ObserveTrunk`); fetch the candidate from the workspace into `trunk.git` under `refs/fleet/cand/<job>`; reject merge commits; list every path the diff touches with rename detection; report `CheckDone`.

**`rebase`** (lines 250–330). The candidate's commits are listed oldest first, and their *combined* change is merged onto the trunk tip with one `git merge-tree` of (merge base, tip, candidate) in a scratch bare repo made fresh each time that borrows trunk's objects. No working tree is involved, so neither the human's checkout nor the agent's workspace is touched. Hot files get the union merge rule through the scratch repo's `info/attributes`, which outranks any `.gitattributes` a candidate carries, so a candidate cannot choose its own merge rule. A conflict is `rejected(rebase_conflict)` with the paths; a merge result equal to trunk's tree is `rejected(empty_diff)`, as `git rebase` would drop it.

**One commit per landing (`squashCommit`, `landingMessage`, lines 339–376).** The merged tree is written as a single commit on top of the tip with `git commit-tree`. Author is the candidate's first author (name, email, date copied from `git show`); committer is `fleetd`, because fleetd made this commit and the agent made the change. The message is the candidate's commit messages joined oldest first, so the first subject stays the subject, and then fleet's trailers as the last paragraph: `Fleet-Job`, `Fleet-Lease`, `Fleet-Candidate`, `Fleet-Goal`. Trailers go last because that is the only place git reads trailers from, so a line an agent wrote in its own message cannot pass for one. Why squash at all: before this change an agent that fixed and recommitted landed two commits, and a landing's identity (what was verified, under which lease) had to be reconstructed from several. Now `job_landed` names exactly one commit, and that commit is the one the verifier ran. The commit is written under `refs/fleet/rebased/<job>` and fetched into `trunk.git` before `RebaseDone`, because the CAS can only point at an object trunk already has.

**`verify`** (lines 377–399). Reads the trunk tip again: if it is no longer the job's base, verifying this commit can no longer land it, and the job goes to `movedUnder` instead. Otherwise it exports the trunk tree and the rebased tree, makes sure the dependency directory and the trunk baseline exist (cached), and runs the verifier container with no network and read-only mounts. The container is named after the job and attempt so orphans can be found. A daemon stop during the run voids the attempt; recovery starts the next.

**The retry rule (`MayBeFlaky`, `queue/decide.go` lines 379–400).** A failing verdict gets one automatic rerun, and only if something in it could come out differently. The verifier's reason codes split in two: ones read off the diff (`vacuous_test`, `existing_test_modified`, `assertion_removed`, `test_removed`, `skip_added`, `harness_modified`, `new_test_passes_on_trunk`, `declared_check_unsatisfied`, and the rest of that list in `staticCode`) repeat identically and cost a whole suite to repeat, so they are rejected at once with `Retry: no_retry_static` and a message that says a rerun cannot change this. Everything else (`pass_to_pass_failed`, `new_test_fails_on_candidate`, `candidate_run_crashed`, a code this build does not know, or no code at all) gets the rerun: wasting one run is the cheap side of being wrong. A pass after a failure is recorded with the failing test ids in `flaky` on the `job_verify_result` event (finding C2), which is the data behind the benchmark's flaky-rerun rule: every setup pays one full-suite rerun before a rejection, the same as this lane.

**`land`.** By the time this runs, `job_landing` with `old` and `new` is already in the log. Then:

```
git update-ref refs/heads/main <new> <old>
```

Git moves the ref only if it still equals `<old>`. That is the compare-and-swap. Then `LandDone` appends `job_landed`.

**Crash recovery (`Recover`, `recoverLanding`).** On start, before working the lane, for the head job:

| State found | What recovery does |
|---|---|
| `landing`, trunk tip = `new` | The ref moved, the event did not: append `job_landed`. |
| `landing`, trunk tip = `old` | The ref did not move: redo the CAS. |
| `landing`, anything else | `rejected(trunk_moved_externally)`. |
| `verifying` | Kill any orphan container and start a new attempt; the old attempt's number no longer matches. |
| `checked`, `rebased` | Back to `submitted`, redo from check. |

The ref is the only record of whether the CAS ran, which is why `old` and `new` are logged *before* touching it.

**Trunk moved from outside (`movedUnder`).** The lane is serial, so if the tip changes under a job past check, or the CAS loses, someone pushed to `trunk.git` behind fleetd. The lander records it first (which pauses the lane), then replays the job onto the new tip so it is ready to verify once a human accepts the move.

---

## 5. How it is tested, and how it was proven

- **Property tests on `queue`**: no job leaves a terminal state; at most one job is past `submitted` and not finished; a stale-attempt result never changes state; every landed job's lease is released and every rejected job's lease is active again; replay equals live state. The builder checked these by breaking the code on purpose: the first version of the tests let most broken variants through, so the generator was rewritten until all seven were caught.
- **Lander tests** with a fake verifier and real git repos: out-of-lease, rename out of lease, rebase conflict, CHANGELOG union merge, the squash (author, committer, trailers last), the lost-CAS path that pauses the lane and rebases again, each recovery branch. **Queue tests**: a static rejection is not retried; a flaky failure is retried once and recorded.
- **The proof** (`scripts/proof/m2.sh`, transcript in `docs/proof/m2-transcript.txt`): the real `fleetd` against the benchmark trunk built from Rich, landing real task solutions through the real verifier container. It covers a clean landing, two agents taking turns on `rich/console.py` with both CHANGELOG lines surviving, out-of-lease rejection then extend and land, a breaking change rejected after two attempts, vacuous and assertion-deleting submissions not landing, a stale lease refused at submit, `kill -9` during verification and between the `landing` event and the ref update, and an outside push pausing the queue until accepted.

## 6. What to be able to do closed-book

1. Draw the state machine with every arrow and say why each non-forward arrow exists.
2. Explain why submit freezes the lease, and what "same batch" buys.
3. Explain why a landing is one squashed commit with the trailers last, and who is author and who is committer.
4. State the retry rule: which verifier reasons are rerun once and which are rejected at once, and why.
3. State the two checks in `checkDone` and what each rejection tells the agent to do.
4. Explain why one verification is enough in a serial lane, and when a second one happens.
5. Walk the crash table for `landing` from memory: why log `old`/`new` first, and how recovery decides.
6. Explain attempt numbers with the "two verifiers after a restart loop" story.
7. Say what `git update-ref <ref> <new> <old>` guarantees and what fleetd does when it fails.
