# Walkthrough 2: the landing lane

This walks the landing lane as the code stands on commit 4a1eb67: `internal/queue` (the pure state machine, the part to know cold), `internal/lander` (the one worker that does the git and Docker work), `internal/gitx` (every git command fleetd runs), and the few lines elsewhere where the lane meets the leases (`internal/engine/state.go`), the API (`internal/api/land.go`) and the verifier (`internal/verify/verify.go`). Every `file:line` is correct on that commit. Sections follow one `land_submit` through the code in the order it runs. Width, trunk moves, crashes and step failures come after, because they bend that path.

Read walkthrough 1 first. The queue follows the same pattern as the leases: commands in, events out, state folded from events, no clock and no disk in the core. `0.1.0-batched-lane-and-operations.md` goes deeper on the baseline hand-off and the operator commands; this file covers what the queue and the lander do at any width.

## The lane in one picture

```
agent: land_submit(workspace, commit, lease)
          │  lease_frozen + job_submitted              (one batch)
          ▼
 submitted ─check─► checked ─rebase─► rebased ─► verifying ─► landing ─► landed
     │                ▲  ▲               ▲          │   │   ▲      │   job_landed + lease_released
     │                │  │               └─ moved ──┘   │   │      └─ git update-ref main <new> <old>
     │                │  └── restart (crash)            ▼   │
     │                └───── invalidated ◄───────── needs_human ─approve─┘
     ▼
  rejected, from any state before landing     job_rejected + lease_unfrozen
```

One lane, first in first out. Only the oldest job lands, and it lands by compare-and-swap on the trunk ref. The commit that is verified is the exact commit that lands. With `verify_width` above 1, up to that many jobs from the front of the lane are verified at once, each on the commit of the job ahead; they still land one at a time, in order.

---

## 1. The vocabulary: `internal/queue/queue.go`

**`JobState`, queue.go:16–27.** Eight states. Two are terminal (`landed`, `rejected`; `Terminal`, queue.go:60). `needs_human` is a parking state: the job holds the lane until a person decides. `Built` (queue.go:63–65) is true for `rebased`, `verifying`, `needs_human` and `landing`: the job has a rebased commit that a job behind it may build on.

**`canMove`, queue.go:39–57.** The transition table. The forward path is `submitted → checked → rebased → verifying → landing → landed`. Every other arrow exists for one reason:

| Arrow | Why |
|---|---|
| any non-terminal → `rejected` | a check failed, the verifier said no, or a human rejected it |
| `verifying → verifying` | the one automatic retry of a failed verification, or a new attempt after a crash or a cut |
| `verifying → needs_human → landing` | the verdict needs a person; approval goes straight to landing |
| `verifying`, `landing → rebased` | trunk moved under the job; the verified commit can no longer land |
| `checked`, `rebased → submitted` | crash recovery: redo from check |
| `rebased`, `verifying`, `needs_human`, `landing → checked` | invalidated: the job it was built on will not land as the commit it was verified on |

**`RejectReason`, queue.go:68–81.** A fixed vocabulary, because agents act on it: `out_of_lease` (extend the lease, or rebase), `lease_lost` (the lease is no longer the one the job froze), `bad_candidate` (cannot fetch or merge the commit), `merge_commit` (rebase instead), `empty_diff`, `rebase_conflict` (sync and resolve), `verification_failed` (with test ids), `verifier_error`, `trunk_moved_externally`, `human_rejected`. `Rejection` (queue.go:84–91) carries the paths, the failing tests, `Retry` (which way the retry rule went: `no_retry_static` or `retried`, queue.go:105–110), and for a conflict `Conflicts`, a list of `Overlap` (queue.go:96–102): per file, the landings that touched it.

**`Verdict`, queue.go:119–132.** What the log keeps of one verifier run: the verdict string (`pass`, `fail`, `needs_human`, `error`), the summary, `Codes` (the checker's reason codes alone, which is what the retry rule reads), and the failing tests. The full JSON stays on disk.

**`Job`, queue.go:135–165.** What recovery needs is on the job: the lease id and the fencing `Epoch` captured at submit, the `Candidate`, the `MergeBase` and touched `Paths` from check, the `Base` it was rebased onto, `SpeculativeOn` (the unlanded jobs ahead whose commits `Base` holds), the `Rebased` commit under verification, and `Old`/`New` for the ref move. `Attempt` never resets, so a verifier result from an older run can never match. `Failures` counts failed verifications of the current `Rebased`. `Approved` records that a human accepted its flags. `Failing` is set while a retried step keeps failing (section 6).

**`Times` and `Settled`, queue.go:175–187.** A timestamp per stage feeds the benchmark's queue-wait numbers. `Settled` is when `land_wait` returns: terminal, or parked for a person.

**`State`, queue.go:196–207.** `Trunk` is what the tip *should* be according to the log: the SHA recorded at init, the last landing, or a move a human accepted. `Paused`, `Draining` and `TrunkMoved` are the operator and safety holds. `Jobs` is every job ever, looked up by id. `Lane` is the non-terminal jobs, oldest first. Two private indexes: `byLease` for submit's dedupe, and `landed` (per agent, per workspace, the candidate of its latest landing; `LastLanded`, queue.go:215), which the workspace sync reads.

**`Head` and `Next`, queue.go:218–234.** `Next` answers the lander's first question, "what at the front do I work on?": the head job, unless it is parked, the queue is paused, or an unexplained trunk move is pending. One exception: a job already in `landing` always finishes, because its outcome is decided and only the ref is left.

**`Ready`, queue.go:242–259.** The full answer at width `w`: `Next`, then, if the lane is not paused and trunk has not moved, each job at positions 1 to w−1 that can move without the ones ahead landing. `submitted`, `rebased` and `verifying` jobs are ready; a `checked` job is ready only once the job directly ahead is `Built`; a parked or `landing` job behind the head waits. Note that a parked head does not stop the window: jobs behind it still check, rebase onto its commit and verify, and none of them can land. `Ready` is a function of `(state, w)` only, so the scheduling choice is as replayable as the rest.

**`Apply`, queue.go:266–361.** Same rules as the lease fold: no clock, and every job move is checked against `canMove` (queue.go:350–352), so a log that does not replay cleanly stops the daemon. Details worth knowing:
- `job_verify_result` (queue.go:310–319) is checked against the current attempt and adds the attempt's seconds to `Spent`; a `fail` adds one to `Failures`.
- `job_rebased` (queue.go:322–324) resets `Failures`, `Spent`, `Old` and `New`: a new commit to verify owes nothing to earlier failures. It does not reset `Approved`.
- `job_verify_invalidated` (queue.go:325–326) clears the rebased commit and sends the job back to `checked`.
- `job_landed` (queue.go:336–342) sets `Trunk = New`. That is how the next "is trunk where we left it?" check knows the answer.
- `job_step_failing` and `job_step_recovered` (queue.go:290–299) are notes on a job, not moves; a rejection clears the note (queue.go:353–355).
- A terminal job leaves the lane (queue.go:357–359).

---

## 2. One landing, step by step

### 2.1 Submit: API, queue, engine

**`landSubmit`, internal/api/land.go:67–99.** The agent names a workspace; fleetd looks up its host path (`landingPath`, land.go:106–127), so an agent cannot point fleetd at an arbitrary directory. Before any job exists, `refuseOutOfLease` (internal/api/wscheck.go:537–575) diffs the candidate against the trunk tip and runs `Policy.Outside` on it. A candidate that touches a file outside its lease is refused here with `out_of_lease` and an `edit_warned` record, and no job is made. That pre-check is a convenience: it is skipped when the lease is not usable or trunk is unknown. The fence that always holds is in check (2.3).

**`submit`, internal/queue/decide.go:508–523.** Dedupe first: the same commit under the same lease from the same agent returns the job it already made (a `job_resubmitted` record, no new job), unless that job was rejected, in which case the same commit is a real new attempt. Then a drain refuses new jobs (`ErrDraining`, decide.go:286). The job id is `J<NextJob>` and the job captures the lease's epoch at this moment.

**`engine.State.Decide`, internal/engine/state.go:79–125.** The queue never writes lease state; the engine adds the lease change in the same batch:

| Queue event | Lease event added | Why |
|---|---|---|
| `job_submitted` | `lease_frozen`, decided first (state.go:93–106) | A lease must not expire while its change waits in the queue. If the lease is lapsed, released, already frozen or someone else's, the batch is just the denial and no job exists. That is the fence at submit. |
| `job_landed` | `lease_released` (state.go:107–116) | The work is on trunk. |
| `job_rejected` | `lease_unfrozen`, with a fresh TTL | The agent gets its lease back to fix and resubmit. If the agent's token has ended, the lease is released instead (`settle`, internal/lease/decide.go:544–558): an agent that cannot call would hold the paths a full TTL. |

Because the batch is one SQLite transaction, there is no moment where a job exists with an unfrozen lease, or a landed job still holds its paths. This file is the only place that rule lives.

### 2.2 The lander picks it up

**`Run`, internal/lander/lander.go:92–270.** All side effects are in the lander. Its loop: recover (section 5), then wait on the engine (`Await` on the `"queue"` key, lander.go:158–198) until `Ready(width)` has work, then act. Git steps run in this one goroutine, one at a time, oldest job first; each verification runs in its own goroutine (2.5). After one git step the loop goes back to waiting (lander.go:267), so every decision is made on fresh state. `step` (lander.go:353–368) maps a state to its function: `submitted → check`, `checked → rebase`, `rebased → StartVerify`, `landing → land`. A `verifying` job never goes through `step`: `Run` starts its attempt itself (lander.go:211–243), so the `verifying` branch of `step` and the `verify` function it calls (lander.go:642–651) are not reached from `Run`.

The lander never changes state directly. It reports what it found (`CheckDone`, `RebaseDone`, `VerifyDone`, `LandDone`, `Reject`) and `Decide` applies the rules. That keeps every rule testable without a repository or a container. `do` (lander.go:845–848) sends each report through `engine.Do` with a fresh idempotency key.

### 2.3 Check: fetch, fork point, the first fence

**`check`, lander.go:380–436.**
1. Report the trunk tip (`observeTrunk`, lander.go:371–377). If that put an outside move on record, stop: the lane is paused (section 4).
2. Fetch the candidate from the workspace into `trunk.git` as `refs/fleet/cand/<job>`, with `transfer.fsckObjects`, no tags, no submodules, and an upload-pack that allows fetching a bare SHA (lander.go:394–402). If the ref already holds the candidate, skip the fetch: a recovered job may be redoing this after its workspace is gone. A failed fetch is `bad_candidate`.
3. Find the fork point (`merge-base tip candidate`); no common history is `bad_candidate`.
4. Refuse merge commits (`rev-list --min-parents=2`): `merge_commit`.
5. List every path the candidate's diff touches with rename detection (`gitx.Changes`), both sides of a rename. No changes is `empty_diff`.
6. Report `CheckDone`.

Rejections from check carry the width (lander.go:389–391), because what check finds is true on any trunk, so it may reject a job behind the head too.

**`checkDone`, decide.go:527–540: the fence.** Two checks, against the lease state passed in read-only:
1. The lease is still frozen, by this agent, at the epoch the job captured. Otherwise `lease_lost`.
2. Every touched path is covered by the lease or is a hot file (`Policy.Outside`, internal/lease/lease.go:374–386, the one definition of "out of lease"). Otherwise `out_of_lease`, listing the paths.

This is "leases enforced at landing". The edit hook can be bypassed with a shell command; this cannot.

### 2.4 Rebase: one merged tree, one commit

**`rebase`, lander.go:449–539.** At the head, read the trunk tip. If it differs from the log's `Trunk`, someone pushed since check: that goes to `movedUnder` (section 4). Behind the head, the base is instead the rebased commit of the job directly ahead (lander.go:454–466).

1. **A scratch repo, made fresh each time** (`freshScratch`, lander.go:574–598): an empty bare repo under `.fleet/scratch/rebase.git` that borrows trunk's objects through `objects/info/alternates`. No working tree is involved, so neither the human's checkout nor the agent's workspace is touched. One fixed path is enough because git steps run one at a time.
2. **Hot files** get their merge rule through the scratch repo's `info/attributes` (lander.go:593–597), one line per hot file, anchored at the root (`/CHANGELOG.md merge=union`). `info/attributes` outranks any `.gitattributes` a candidate carries, so a candidate cannot pick its own merge rule. The rule list comes from the config (`Config.Hot`, internal/api/config.go:210–223), which refuses any rule but `union`; the default hot file is `CHANGELOG.md` (lease.go:161).
3. **The merge** (`gitx.MergeTree`, internal/gitx/gitx.go:79–90): one `git merge-tree --write-tree` of (merge base, tip, candidate). The candidate's *combined* change is merged, not its commits one by one. A commit git cannot merge at all is `bad_candidate` (lander.go:484–490), because it would fail the same way forever and block the lane.
4. **A conflict** is `rebase_conflict` with the conflicting paths (lander.go:498–505). At the head, `overlaps` (lander.go:551–571) adds, for each conflicting file (at most 10), the newest landings (at most 3) on trunk since the candidate's fork point that touched it: `git log base..tip -- file` with the `Fleet-Job` trailer of each commit. A trailer counts only if the queue's job of that id landed exactly that SHA (lander.go:563), so a commit pushed from outside with a copied trailer is named by its SHA alone. The job's agent and lease goal are added. The MCP layer quotes these as agent-written text (`quoteOverlaps`, internal/mcp/tools.go:1083). Behind the head no overlaps are computed, because the outcome is decided again later.
5. **Nothing left** (merged tree equals the tip's tree) is `empty_diff`, as `git rebase` would drop it (lander.go:506–512).
6. **What lands** is listed: `Changes(tip, mergedTree)`, both sides of renames (lander.go:513–523). The queue fences these paths (below), not only the candidate's own diff.
7. **One commit per landing** (`squashCommit`, lander.go:604–619): the merged tree is written as a single commit on top of the tip with `git commit-tree`. Author is the candidate's first author (name, email, date copied from `git show`); committer is `fleetd <fleetd@fleet.invalid>`, because fleetd made this commit and the agent made the change. `landingMessage` (lander.go:624–639) joins the candidate's messages oldest first, so the first subject stays the subject, then adds fleet's trailers as the last paragraph: `Fleet-Job`, `Fleet-Lease`, `Fleet-Candidate`, `Fleet-Goal` (the goal as one line, cut to 200 runes, `GoalLine`, decide.go:157–159). Trailers go last because that is the only place git reads trailers from, so a line an agent wrote in its own message cannot pass for one. `workspace_sync` reads `Fleet-Candidate` (`CandidateTrailer`, decide.go:150) to drop what already landed from an agent's branch.
8. The commit is written to `refs/fleet/rebased/<job>` and fetched into `trunk.git` (lander.go:531–537) before `RebaseDone`, because the CAS can only point at an object trunk already has.

**`RebaseDone` in `decide`, decide.go:337–361.** Three rules:
- At the head, the base must be the log's `Trunk` unless the lander says trunk moved (decide.go:347–351). The landed chain is the log's, not just git's.
- Behind the head, the base must be the `Rebased` commit of the job directly ahead, that job must be `Built`, and this job must be coming from `checked`; otherwise `ErrNotYet` (decide.go:341–346). The event records `SpeculativeOn`, every job ahead.
- **The fence runs on what lands** (decide.go:354–360). Merging follows renames, so an edit made on an old base can land in a file the lease does not cover; at the head that is `out_of_lease` with a message that says to fetch trunk, rebase, extend if needed and resubmit. Behind the head it is `ErrNotYet`: what lands is decided on trunk, once the jobs ahead have landed.

### 2.5 Verify: one attempt

**`StartVerify`, decide.go:362–363**, gives the job attempt `Attempt+1`. **`attempt`, lander.go:679–722**, runs it. It touches no git refs, so several can run at once.

1. **Submodules first** (`submodules`, lander.go:730–742; `gitx.Submodules`, gitx.go:133–150). The verifier exports trees with `git archive`, which leaves a gitlink as an empty directory, so no gate would ever see what a submodule pointer brings in. A changed gitlink (mode 160000 on either side) or root `.gitmodules` becomes a `fail` verdict with code `submodule_changed`, before any container runs, naming each path. The code is static, so it is rejected without a rerun.
2. **The verifier** (`verify.Runner.Verify`, internal/verify/verify.go:142): export the base and the rebased tree, build or reuse the dependency directory from the base, take a test slot, run the checker container with no network and read-only mounts, named after job and attempt (verify.go:207) so orphans can be found. Behind the head the request is `Speculative`, and its baseline is handed off from the job ahead's own full-suite result once that job's pass is on record (`HandOff`, lander.go:688–695; walkthrough 0.1.0 §4).
3. **Dependency changes** (`dependencyBuildChanged`, verify.go:242–255): if the candidate changes what the dependency build reads, a `pass` or `needs_human` verdict becomes `needs_human` with code `dependency_build_changed`, naming the files. The suite ran on trunk's dependencies, so the ones the candidate asks for were never built or tested. A `fail` stays a `fail`.
4. **Outcomes that are not the candidate's to answer for** (lander.go:703–720):
   - Behind the head, a Go error or a verdict of `error` may be about the commit ahead, which no gate has passed. The attempt returns `errHeld`; nothing is reported as a verdict, and the job runs again when it is the head (section 3).
   - At the head, a failed dependency build (`verify.ErrDepsBuild`) is trunk's problem. The attempt waits the retry interval (5 s, lander.go:77) and returns an error, so the lane retries with the failure on record instead of rejecting every job in turn. The message tells the human how to repair trunk.
   - Any other Go error at the head becomes a verdict of `error`.
5. A cancelled context means the attempt is void (stopping, invalidated or narrowed): nothing is reported, and a later attempt replaces it.
6. Otherwise report `VerifyDone`.

### 2.6 The verdict: `verifyDone` and the retry rule

**`verifyDone`, decide.go:544–584.**
- A result for any attempt other than the current one, or for a job no longer verifying, returns no events at all (decide.go:549–551). A verifier started before a crash cannot affect the job afterwards.
- `pass` → `landing`, recording `old = Base`, `new = Rebased` (`landing`, decide.go:618–622). If an earlier attempt failed, the tests that failed then are recorded as `flaky` on the result.
- `needs_human` → park (`job_parked`), unless a human already approved this job, in which case it goes to `landing`.
- `fail` the first time, if the retry rule allows it → the result and `job_verify_started` for the next attempt, in the same batch. Otherwise `rejected(verification_failed)` with the failing tests and `Retry` set to `no_retry_static` (first failure, not retried) or `retried`.
- `error` → `rejected(verifier_error)`.

"First" means `Failures == 0`, and `Failures` counts verdicts, not attempts, so an attempt lost to a crash does not spend the retry.

**`MayBeFlaky`, decide.go:591–596, and `staticCode`, decide.go:601–616.** A failing verdict runs once more only if none of its codes is static. Static codes are read off the diff or a rule about it and repeat identically: `new_test_passes_on_trunk`, `vacuous_test`, `declared_check_unsatisfied`, `harness_modified`, `existing_test_modified`, `assertion_removed`, `test_removed`, `test_file_removed`, `skip_added`, `test_support_modified`, `test_data_modified`, `test_module_shadowed`, `verifier_tamper`, `submodule_changed`, `dependency_build_changed`, `trunk_regression`. One static code fails the rerun whatever the other codes are. Everything else (`pass_to_pass_failed`, `new_test_fails_on_candidate`, `candidate_run_crashed`, a code this build does not know, or no code at all) gets the rerun: wasting one run is the cheap side of being wrong. A retried failure that comes back with a static code is still marked `retried`.

### 2.7 Parked for a person

A job parks when its verdict is `needs_human`. The checker and fleetd produce that verdict for changes a lease cannot authorise, because they weaken what the gate checks or bring in what it cannot see:
- **Tamper flags at level `needs_human`** from the checker (an existing test or assertion changed or removed, a skip added, a harness file changed, and the rest of that list): `verifier/fleet_verifier/verdict.py:148–151`.
- **Regression guards only** (`regression_guards_only`, verdict.py:125–134): every new test already passes on trunk, so nothing proves the change does anything. That is right for a refactor that pins today's behaviour and wrong for a feature, and a person tells them apart. When the lease declared an `establish` check, the same situation is the hard failure `new_test_passes_on_trunk` instead. A new test that passes on trunk beside one that fails there is a guard and is kept; it parks nothing.
- **Dependency changes** (`dependency_build_changed`, verify.go:242–255, above).

A parked job holds the lane: at width 1 nothing behind it moves, and at any width nothing behind it lands. `Settled` is true, so `land_wait` returns `parked` to the agent.

**`Approve`, decide.go:376–378.** Head only, parked only (`head`, decide.go:453). It moves the job straight to `landing` with `Approved: true`; there is no second verification. Approval is sticky: `Approved` survives a later rebase onto a moved trunk, and a `needs_human` verdict on the new commit then goes to `landing` without parking again (queue.go:158, decide.go:564–566). The code does not compare the new verdict's codes with the ones the person saw.

**`HumanReject`, decide.go:323–324 and 379–380.** Any job in the lane that is not yet `landing`, parked or not, wherever it stands; a job in `landing` always finishes, because its ref update may have run. Both commands need the human token (`landDecide`, internal/api/land.go:252–279).

`trunk_regression` is the other case that needs a person, and it does not park: when a test stops passing on trunk itself, the verifier's baseline keeps it required (`storeBaseline`, verify.go:384–392), and every candidate fails it as `trunk_regression`, static and not retried, until a change makes it pass, a person removes it, or the human accepts it with `fleet baseline accept`.

### 2.8 Land: the compare-and-swap

By the time `land` runs, `job_landing` with `old` and `new` is already in the log.

**`land`, lander.go:747–770.**

```
git update-ref refs/heads/main <new> <old>
```

Git moves the ref only if it still equals `<old>`. That is the compare-and-swap. On success, `finish`. On failure, read the tip: if it is `<new>`, the ref moved anyway, so `finish`; if it is still `<old>`, the CAS failed for another reason (a lock, the disk), so return the error and retry; anything else means someone pushed, so `movedUnder` (section 4). `PauseBeforeCAS` (lander.go:51–53) exists only so a proof can `kill -9` exactly between the event and the ref.

**`finish`, lander.go:785–800.** Tell the verifier the landed commit is trunk now (`PromoteBaseline`), before `job_landed`, so the next job finds its baseline; a failure there costs that job one extra suite run, no more. Then list the landed diff (`Changes(Old, New)`), the Python symbols it touches (`PythonSymbols`), and report `LandDone`.

**`LandDone` in `decide`, decide.go:364–371.** Head only, `landing` only, and `Old` must equal the log's `Trunk`: each landing sits on the last one the log recorded. The `job_landed` event carries a `Digest` (decide.go:136–146): files changed with status and symbols, the declared checks, the commit count, and the lease goal cut to 200 runes and wrapped in `AgentText{AgentWritten: true}` so a reader treats it as quoted data, not instructions. The file list is bounded where it is built (`capFiles`, decide.go:114–125): at most 50 files and 25 symbols per file, with counts of what was left out. The engine then releases the lease in the same batch.

---

## 3. Width: more than one verification at once

`verify_width` (config, default 1; internal/api/config.go:61–65) is how many jobs from the front of the lane the lander works at once. At 1 the lane is serial: only the head moves (`window` with `w = 1`).

**What the queue allows.** `window` (decide.go:456–467) accepts a command for a job among the lane's `w` oldest. `CheckDone`, `RebaseDone`, `StartVerify` and the lander's `Reject` carry `Width`; `LandDone`, `Restart` and `Approve` are head only (decide.go:308–325). `VerifyDone` has no window: any verifying job's current attempt may report. So a job behind the head may be checked, rebased onto the job ahead's commit, verified, and even reach `landing` or `needs_human`, but it lands only when it is the head, and then `Old` is the commit the job ahead landed.

**Invalidation, `invalidateBehind`, decide.go:473–502.** When a batch rejects a job, restarts it, or gives it a new commit, every `Built` job behind it was verified on a tree that will not be trunk. Each gets `job_verify_invalidated` in the same batch, back to `checked`, with the job that broke the chain, why, and the verification seconds it had spent: the price of speculating. No later command can land a job on that verification.

**What the lander does** (`Run`, lander.go:92–270):
- Behind the head, the base is the job ahead's `Rebased` (`heads`, lander.go:183–185). A rebase there that returns `ErrNotYet` is not retried until the commit ahead changes (`deferred`, lander.go:192 and 256–257).
- A speculative verification starts only while fewer than `width` are running (lander.go:191 and 212). The head is never held back by that count: a slot frees with a kick, and the head never waits for a job behind it.
- On every wake-up, an attempt whose job is no longer verifying at that attempt (invalidated, rebased, ended) is cancelled, which stops its container (lander.go:160–163).
- **Narrowing** (`SetWidth`, lander.go:67–73, on a config reload) cancels attempts now outside the window and notes them as voided; each starts again as a new attempt once it is inside the window (lander.go:164–166 and 216–222).
- **A speculative attempt that gave no verdict** (`errHeld`, lander.go:665) is held: recorded once as a failing step, not rerun while behind, and started again as a new attempt when it becomes the head (lander.go:134–136, 190, 216–219). If it is invalidated meanwhile, the hold ends and its failing-step note is closed (lander.go:172–174, 200–202).

---

## 4. When trunk moves without fleetd

Only fleetd moves `refs/heads/main`, one landing at a time, so a tip the log does not explain is a push from outside. The rule is: put it on record first, which pauses the lane, and let a human accept it.

- **`ObserveTrunk`, decide.go:381–388.** The first report becomes `trunk_initialized`. A tip that differs from `Trunk` (and from a move already on record) becomes `trunk_moved_externally`, which makes `Next` and `Ready` return nothing until a human runs `fleet queue resume --accept-trunk`. Check observes before each job; recovery observes on start.
- **`headMoved`, lander.go:655–661**, before every head verification: if the tip is no longer the job's base, verifying this commit can no longer land it.
- **`movedUnder`, lander.go:776–781**: observe (pausing the lane), then rebase the job onto the new tip with `Moved` set, so it is ready to verify once the move is accepted. That `job_rebased` invalidates whatever was built behind it.
- **`Resume`, decide.go:394–403**: refuses to clear a move unless told to accept it; with accept, the API reads the current tip (internal/api/land.go:315–323) and `queue_resumed` sets `Trunk` to it.

---

## 5. Crash recovery

**`Recover`, lander.go:275–330.** On start, before working the lane:
1. Write `trunk.git/info/attributes` (lander.go:280–287): `* -export-ignore -export-subst`, so a candidate's own `.gitattributes` cannot hide files from the verifier's `git archive`, and `*.py !diff`, so the digest's symbols come from git's default hunk rule and not a candidate's.
2. Kill orphan verifier containers. No Docker at all is a warning here, not a failure.
3. Settle the head:

| Head state | What recovery does |
|---|---|
| `landing`, tip = `new` | The ref moved, the event did not: `finish`. |
| `landing`, tip = `old` | The ref did not move: redo the CAS. |
| `landing`, `new` is an ancestor of the tip | It landed and someone pushed on top: `finish`; the observe below records the push and pauses the lane. |
| `landing`, anything else | `rejected(trunk_moved_externally)`. |
| `verifying` | Start a new attempt; the old attempt's number no longer matches. |
| `checked`, `rebased` | `Restart` back to `submitted`, redo from check (which observes trunk first); this invalidates whatever was built behind it. |

4. Every job behind the head that was verifying starts a new attempt (lander.go:314–326). Behind the head nothing has moved trunk, so nothing else is redone.
5. Observe trunk, after the landing is settled, or a crash between the ref and `job_landed` would read as an outside move.

The ref is the only record of whether the CAS ran, which is why `old` and `new` are logged *before* touching it (`recoverLanding`, lander.go:332–351).

---

## 6. When a step fails: retries and the record

A step that fails for an outside reason (a git lock, the disk, a dependency build) leaves nothing it did on record, so the lander waits `retry` (5 s) and tries again (lander.go:258–265). An engine that has diverged from its log (`engine.ErrBroken`) stops the lander instead.

The log still has to show that a job is stuck. `noteFailing` and `noteRecovered` (lander.go:825–843) send `StepFailed` and `StepRecovered` on every failure and success, and the queue decides what is news (`stepEvents`, decide.go:421–450): one `job_step_failing` for the first failure of a run, with the error cut to 500 runes, and one `job_step_recovered` when that same step next succeeds. A success of another step says nothing. A job that ends while failing simply ends; its rejection is the record.

---

## 7. Operator holds in the queue

- **Pause and resume** (decide.go:389–403): `queue_paused` holds the lane at the next step; a job in `landing` still finishes.
- **Drain** (decide.go:404–411): the lane finishes the jobs it has and refuses new submits, except a resubmit of a job it already has. The next daemon start ends it (internal/engine/engine.go:112–114).
- **Human reject** of any job not yet landing (2.7).

All of these are human-token commands (`byHuman`, decide.go:173–176); the lander's reports are `byLander` with actor `fleetd` (decide.go:168–171); `Submit` is the only command an agent sends.

---

## 8. `internal/gitx`: every git command fleetd runs

fleet links no git library. What it does to a repository is what a human could type.

- **`exec`, gitx.go:39–57.** Runs `git` with the context. git does work through children (fetch, gc), so the command gets its own process group and a cancel kills the whole group (gitx.go:43–45); a cancelled git once left a child running for its full run (6a0c567). A failure carries the command line and git's stderr.
- **`Hermetic`, gitx.go:60–62.** For fleetd-owned repos: `GIT_DIR` set, system config off, global config `/dev/null`. The human's merge settings, hooks path or fsmonitor must not change what fleetd does to trunk, or the same log could give another tree. `With` (gitx.go:65–68) adds environment, which is how `squashCommit` sets author and committer.
- **`CommitTree`, gitx.go:71–74.** `git commit-tree <tree> -p <parent>`, message on stdin.
- **`MergeTree`, gitx.go:79–90.** `git merge-tree --write-tree --name-only --no-messages -z --merge-base=<base> <ours> <theirs>`. Exit 0 gives the tree; exit 1 means conflicts and the rest of the output is the conflicting paths, deduplicated because a path can list once per stage; any other failure is an error.
- **`Changes`, gitx.go:100–126.** `git diff --name-status -M -z`, parsed into status, path and, for a rename or copy, the old path.
- **`Submodules`, gitx.go:133–150.** `git diff --raw --no-renames --ignore-submodules=none -z`; a path whose old or new mode is 160000, or the root `.gitmodules`. `--ignore-submodules=none` means a `.gitmodules` that says `ignore = all` cannot hide a pointer change.
- **`PythonSymbols`, gitx.go:164–201.** For the digest: `git diff -U0 -M -- '*.py'`, and for each file the top-level `def`/`class` names from hunk-header context (git's default funcname rule) and from changed lines that start one. A cheap heuristic, not a parse: a change inside a method reports its class, and it can over-report a neighbour, which for a digest is better than missing a change.
- **`export.go`.** Helpers for `fleet export`, the human's step that pushes a trunk commit to a remote branch, not part of the lane: `RefSHA` (export.go:12–19), `IsAncestor` (export.go:23–36), `CheckBranchName` (export.go:39–47), `CheckRemote` (export.go:53–64, which refuses a remote that git would read as an option or whose transport runs a command), `RemoteDefaultBranch`, `RemoteBranch` (export.go:68–96), and `PushCommit` (export.go:102–112, an ordinary push, or with force a `--force-with-lease` from the commit the caller saw).

---

## 9. Choices and why

- **The lander reports; the queue decides.** Every rule is a pure function of state and a report, so it is tested without a repository, replayed from the log, and the scheduling (`Ready`) is replayable too.
- **Every result is an event before anything acts on it.** `job_landing` with `old` and `new` precedes the ref update, so a crash on either side is decided by reading one ref.
- **One squashed commit per landing.** A landing's identity (what was verified, under which lease, from which candidate) is one commit, and that commit is the one the verifier ran; an agent that fixed and recommitted leaves no untested commit on trunk (b61e998).
- **Merge in a scratch bare repo, with hermetic config.** No working tree to dirty, no hooks, no user config, and the merge rules come from fleetd, not from the candidate.
- **The fence runs twice.** At check on the candidate's own diff, and at rebase on what actually lands, because merging follows renames on trunk (review A, F4).
- **A conflict is rejected, and it names who caused it.** fleet does not resolve conflicts for the agent; it tells the author which landings touched each file so the author can resolve them with `workspace_sync`. This became the main path when leases became shared by default (863c506).
- **One automatic retry, only where a rerun can differ.** A static reason costs a whole suite to repeat and repeats identically.
- **A person, not a lease, approves weakening.** Changed tests, harness, regression guards only, dependency inputs: the lane parks them, and a parked head holds the lane so FIFO order is never broken.
- **Submodule changes and dependency changes are human steps.** No gate sees a submodule's content, and the suite runs on trunk's dependencies, not the candidate's (d24cd26, 3094724).
- **Speculation only on the job ahead's commit, invalidated in the same batch.** A job behind is verified on exactly the tree trunk will be if the jobs ahead land, and is never landed on a verification of anything else.
- **The log is the landed chain.** A push from outside is put on record and pauses the lane; it is never absorbed silently (review B1).
- **One event per run of step failures.** The log shows a stuck job without a row per retry.

## 10. What is deliberately not built

- No automatic conflict resolution, and no partial landing: a candidate lands whole or not at all. Merge commits are refused.
- One merge rule for hot files, `union`. Any other rule is refused at config load.
- No reordering or priority: FIFO only, and a parked head is never skipped.
- No more than one automatic retry, and none for static reasons.
- No submodule landings, and no dependency change without a person.
- No second trunk branch: one ref, `refs/heads/main` in `.fleet/trunk.git`.
- No push to GitHub from the lane. Pushing stays a human step by design; `fleet export` is that step.
- Width parallelises verification, not landing: the compare-and-swap is always one at a time, in order.
- The lane runs the verifier's full check. A fast first check in the lane is designed (`docs/design/0.1.0-no-idle-agents.md`) and not in this code.
- No git or Docker library.

## 11. How it is tested, and how it was proven

- **Property tests on `queue`.** `TestQueueInvariants` (internal/queue/property_test.go:23) drives random commands at width 1 through the engine and checks after each: no job leaves a terminal state; at most one job is past `submitted` and not finished, and it is the head; a live job's lease is frozen; a stale-attempt result changes nothing; the batch that lands a job releases its lease and the batch that rejects one makes it active again; and a replica fed the same events through JSON stays deeply equal (replay equals live). `TestSpeculativeLaneInvariants` (internal/queue/batched_test.go:332) does the same at width W: every landing is from the log's trunk, of exactly the verified commit, in submit order, never on a verification older than its last invalidation or rebase. `TestWidthOneIsTheSerialLane` (batched_test.go:551) pins width 1 to the serial lane.
- **Queue tests** (internal/queue/queue_test.go, review_test.go): the transition table, the retry rule (`TestRetryRule`, `TestReviewRetryDoesNotRerunAStaticFailure`), a crash attempt not spending the retry, stale results void, sticky approval, the landed chain enforced by the core.
- **Lander tests with real git repos and a fake verifier** (internal/lander/*_test.go): exactly the verified commit lands; out-of-lease, rename out of lease, the submit fence; `TestRebaseConflict` (lander_test.go:492), which checks the rejection names the landing that touched the file; CHANGELOG union merge; the squash (author, committer, trailers last, an agent message that cannot forge a trailer); a candidate that cannot pick its own merge rule or hide files with `export-ignore`; the lost CAS that pauses and rebases; each recovery branch; submodule rejection before verification; the dependency-change park and the head's retried dependency build; held speculative errors and live width changes.
- **gitx tests**: both sides of a rename, merge-tree conflicts, submodules, Python symbols, a cancel that kills git's children, remotes that are options or command transports refused.
- **Real-binary proofs.** `scripts/proof/m2.sh` (transcript `docs/proof/m2-transcript.txt`, run with exclusive leases) lands real task solutions on the Rich benchmark trunk through the real verifier: a clean landing, two agents taking turns on one file with both CHANGELOG lines surviving, out-of-lease then extend and land, a breaking change rejected after two attempts, vacuous and assertion-deleting submissions not landing, a stale lease refused, `kill -9` during verification and between the landing event and the ref update, and an outside push pausing the lane until accepted. `docs/proof/batched-lane/` measures width 2 against width 1; `docs/proof/lane-review/` shows the held speculative error, narrowing, the dependency-change park and the head's dependency-build retry on the real binaries; `docs/proof/conflict-smoke/agno.txt` has two real agents conflicting on one file under shared leases, the second rejected with the landing named, resolved and landed.

## 12. What to be able to do closed-book

1. Draw the state machine with every arrow and say why each non-forward arrow exists.
2. Trace one `land_submit` from the API to `job_landed`: which events, in which batches, and which git commands run on the way.
3. Explain why submit freezes the lease, what "same batch" buys, and what a rejection does to the lease when the agent's token has ended.
4. State the two checks in `checkDone`, the fence on what lands after the merge, why the second fence exists, and what each rejection tells the agent to do.
5. Explain why a landing is one squashed commit with the trailers last, who is author and who is committer, and how a conflict rejection uses the `Fleet-Job` trailer without trusting a copied one.
6. Name the three places hot files are handled, and why the merge rule goes in `info/attributes` anchored at the root.
7. State the retry rule: which verifier reasons are rerun once and which are rejected at once, why, and why a crash attempt does not spend the retry.
8. Name every way a job reaches `needs_human`, what `Approve` does, and what sticky approval means after trunk moves.
9. Explain why `submodule_changed` is decided by the lander before any verifier runs, and why `trunk_regression` does not park.
10. Explain why one verification is enough at width 1, and the three ways a second one happens.
11. At width 3: what `Ready` returns, what invalidation does when the head is rejected, why the head never waits for a slot, and what happens to a speculative attempt that gave no verdict.
12. Explain attempt numbers with the "a verifier still running after a restart" story.
13. Walk the crash table for `landing` from memory: why log `old`/`new` first, and how recovery decides, including the ancestor case.
14. Say what `git update-ref <ref> <new> <old>` guarantees and the three things fleetd does when it fails.
15. A dependency build fails at the head after a human approved a dependency change: what the lane does, and why it does not reject the job.
