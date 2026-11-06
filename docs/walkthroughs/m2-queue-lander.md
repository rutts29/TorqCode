# Walkthrough 2: the landing queue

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

**`rebase`.** Replays each candidate commit onto the trunk tip with `git merge-tree` and `git commit-tree`, in a scratch bare repo made fresh each time that borrows trunk's objects. No working tree is involved, so neither the human's checkout nor the agent's workspace is touched. Hot files get the union merge rule through the scratch repo's `info/attributes`, which outranks any `.gitattributes` a candidate carries, so a candidate cannot choose its own merge rule. A conflict anywhere else is `rejected(rebase_conflict)` with the paths.

**`verify`.** Exports the trunk tree and the rebased tree, makes sure the dependency directory and the trunk baseline exist (cached), and runs the verifier container with no network and read-only mounts. The container is named after the job and attempt so orphans can be found.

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
- **Lander tests** with a fake verifier and real git repos: out-of-lease, rename out of lease, rebase conflict, CHANGELOG union merge, the lost-CAS path, each recovery branch.
- **The proof** (`scripts/proof/m2.sh`, transcript in `docs/proof/m2-transcript.txt`): the real `fleetd` against the benchmark trunk built from Rich, landing real task solutions through the real verifier container. It covers a clean landing, two agents taking turns on `rich/console.py` with both CHANGELOG lines surviving, out-of-lease rejection then extend and land, a breaking change rejected after two attempts, vacuous and assertion-deleting submissions not landing, a stale lease refused at submit, `kill -9` during verification and between the `landing` event and the ref update, and an outside push pausing the queue until accepted.

## 6. What to be able to do closed-book

1. Draw the state machine with every arrow and say why each non-forward arrow exists.
2. Explain why submit freezes the lease, and what "same batch" buys.
3. State the two checks in `checkDone` and what each rejection tells the agent to do.
4. Explain why one verification is enough in a serial lane, and when a second one happens.
5. Walk the crash table for `landing` from memory: why log `old`/`new` first, and how recovery decides.
6. Explain attempt numbers with the "two verifiers after a restart loop" story.
7. Say what `git update-ref <ref> <new> <old>` guarantees and what fleetd does when it fails.
