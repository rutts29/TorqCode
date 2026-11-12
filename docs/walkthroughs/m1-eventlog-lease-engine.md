# Walkthrough 1: event log, leases, engine

This walks fleetd's core in the order a request flows through it, at commit `4a1eb67`. Every `file:line` refers to that commit (`git show 4a1eb67:<path>`). The five files are 2,430 lines: `internal/eventlog/eventlog.go` (175), `internal/lease/lease.go` (580), `internal/lease/decide.go` (980), `internal/engine/engine.go` (553) and `internal/engine/state.go` (142). They are the part to know cold. The landing queue that shares the engine is walkthrough 2 (`m2-queue-lander.md`).

Read it with the code open. Most sections end with the questions a reviewer is likely to ask and the short answer.

## The shape in one paragraph

Every change to fleetd's state is an **event** appended to one SQLite table. The in-memory state (who holds which lease, who is queued for which paths, which jobs are in the lane) is a **projection**: a fold of those events. A request becomes a **command**; a pure function `Decide(command, now)` on the state returns the events it produces; the **engine** appends them in one transaction and then folds them into the state with `Apply`. If the batch freed any paths, the engine then decides a `Serve` command under the same lock, which grants the queued requests whose turn has come, and appends that as a second batch. On start the engine replays the whole log before it accepts anything. There is one mutex and one database connection, so there is exactly one order in which things happen.

```
HTTP over a unix socket
  │  token, key tag, wait cap, lease mode, per-agent cap            (internal/api, section 0)
  ▼
engine.Do ──► engine.exec ──► State.Decide(cmd, now) ──► []Event
                 │                                          │
                 │       commit: eventlog.Append ◄──────────┘   BEGIN IMMEDIATE; the caller cannot cut it
                 │                    │
                 │       gap check, State.Apply(ev), wake watchers   (the same Apply runs at replay)
                 │                    │
                 └── batch freed paths? Decide(Serve) ──► commit (second batch, same lock)
  ▼
answer rebuilt from the events; queued and asked to wait? WaitTicket
```

---

## 0. Before the engine: what the API does to a lease call (`internal/api`, not core)

The core never sees HTTP, but five things happen before a lease command reaches it, and a reviewer will ask where they live.

- **Who is calling.** `auth` (internal/api/server.go:481) hashes the bearer token and looks it up with `State.AgentByToken` (lease.go:395); the token itself is never stored. `standing` (internal/api/ops.go:198) answers 401 to an agent whose token was revoked or has expired, saying which, and attaches a notice when the human evicted one of its leases. A GET by an agent renews its leases with a `Touch` command (server.go:523); a write renews inside its own decision.
- **The idempotency key.** `decode` (server.go:538) takes the client's `Idempotency-Key` header or makes a random key. A client key is tagged with a hash of the method, the URL path and the canonical body, so the key that reaches the engine is `client~tag`. The same client key with another body is a 409 (`KeyUsedWithOtherBody`, engine.go:426, over `FirstKeyOutside`, eventlog.go:145).
- **The wait.** `lease` (server.go:219) caps the requested wait at the policy's `DefaultWait` (`lease_wait`, one minute by default). A caller may shorten it, never lengthen it (server.go:243).
- **The mode.** `shared` (server.go:283): under `lease_mode: shared` a request is shared unless it sets `exclusive`. `fleet init` writes `shared` (`DefaultConfig`, internal/api/config.go:126); a config file with no `lease_mode` key is exclusive (`LoadConfig`, config.go:144). The lease package never sees the config mode, only a `Shared` flag on each command.
- **The per-agent cap.** `admitAcquire` (internal/api/limits.go:122) counts the agent's live leases (frozen ones included), its live ticket and its acquires still in flight, under a lock of its own, and refuses a new acquire with 409 at `max_leases_per_agent` (16 by default, limits.go:30). Counting in-flight acquires is what stops several concurrent acquires of one agent from all passing on the same count. A retry under a key already used is let through, because the engine will replay it and grant nothing new. Extends are not counted: extending a held lease is what the refusal tells the agent to do.

After a grant, `withOthers` (server.go:289) adds to the answer every other agent's live lease in the same files (`Others`, decide.go:842). It is advice and never changes what was granted.

Questions:
- *Where is the limit on how many leases one agent holds?* In the API, not the core. The lease core caps patterns per lease and refuses root globs; the per-agent count needs requests in flight, which the pure core never sees.

---

## 1. `exec`: the one write path (`engine.go`)

**`Engine` (engine.go:63).** The log, two clocks (the wall clock for records, a monotonic reading for durations), and under one mutex: the state, the last event id, the last time handed out with its monotonic reading, a `broken` error, and `watch`, a map from a key (`"queue"`, `"job:J1"`, `"ticket:7"`, `""` for anything) to a channel that is closed when what the key names changes.

**`exec` (engine.go:194)**, in order, all under the mutex:
1. If the engine is broken, refuse with the reason (line 197).
2. Look the key up (`ByIdempotencyKey`, line 201). If it has rows, check that each was written by the same actor and for the same kind of command (line 207; the kind is the Go type name, `lease.Acquire`, written into the row key), or fail with `ErrKeyReused`. Then answer from those rows (`replayed`, section 8) and stop.
3. `now := e.now()` (section 9), then `Decide` (line 214). An error writes nothing.
4. If there are events, `commit` them under the key `key#kind` (line 220) and build the answer with `outcome`.
5. If the command was a `Reap`, or any event in the batch can free paths (`lease.Frees`, decide.go:731: a release, an expiry, an eviction, or a ticket ending other than by grant), decide `Serve` with the same `now` and commit it as a second batch under a fresh key, actor `fleetd` (lines 226–236). That commit runs on `context.WithoutCancel`: the request's own batch is already durable, so its caller can no longer cut the serve. If the serve batch fails anyway, the next `Reap` serves again, and `Open` reaps at every start, so a lost serve batch delays a grant and never loses it.

The order *append, then apply* is the durability rule: memory never holds something the log does not. A stored row key looks like `client~tag#lease.Acquire#0`; section 7 explains the `#0`.

Questions:
- *What if fleetd is killed between the append and the apply?* Nothing is lost: the event is in the log and replay applies it at the next start. The client got no answer; it retries with the same key and gets the recorded outcome.
- *What if it is killed before the append?* The transaction did not commit, so the request never happened, and the retry runs fresh.
- *What if it is killed after the request's batch but before the serve batch?* The request is recorded and answered on retry. The grant it made possible is made by the reap at the next start.
- *Who makes idempotency keys?* The API layer, or the client program (the MCP server, the CLI) through the header. Never the model: a model that retries a tool call would invent a new key.
- *Why bind a key to agent and command kind?* So one agent cannot replay another's key and read its answer, and a key reused for a different request is refused by name instead of answered with the wrong outcome.
- *Why one mutex instead of finer locks?* Correctness is the product. The critical section is microseconds of logic plus one fsync per batch; the workload is a handful of requests per second.

---

## 2. Routing: `State.Decide` (`state.go`)

**`State` (state.go:15).** Both halves, `Lease *lease.State` and `Queue *queue.State`, plus `Digests`, a window of the newest landings (section 9). **`Event` (state.go:48)** is either a lease event or a queue event; `Type` and `payload` (state.go:54, 61) give the stored name and the JSON; `Apply` (state.go:69) routes to the half it belongs to.

**`Decide` (state.go:79).** A lease command goes straight to `lease.State.Decide`. A queue command's events come with the lease events they imply, and this function is the only place that pairing happens:
- `JobSubmitted` (line 93): freeze the lease first with `lease.Freeze`. A lease that is lapsed, released, frozen or someone else's is denied there, and then no job is created (line 103). That is the fence at submit.
- `JobLanded` and `JobRejected` (line 107): `lease.Settle` to `Released` on a landing and back to `Active` on a rejection, in the same batch as the queue event. A landing and its lease change are one transaction.

The rest of this walkthrough is the lease half.

---

## 3. What a decision reads: lease state (`lease.go`)

**`Status` and `canMove` (lease.go:20, 32).** Five states. `canMove` is the whole transition table:

| from | to |
|---|---|
| active | frozen, released, expired, evicted |
| frozen | active, released |
| released, expired, evicted | nothing (terminal) |

`frozen` means the lease's change is in the landing lane: live, no TTL, and no longer the agent's to release. `evicted` is the human taking an active lease back. Terminal states are what make expiry safe: once a lease is `expired` it can never be renewed or revived over a lease granted after it. The `exhaustive` linter fails the build if a status is added and a switch does not handle it.

**`Check` (lease.go:53).** A pytest node id plus `keep` or `establish`. Stored on the lease, enforced by the verifier.

**`Lease` (lease.go:59).** `Paths` are patterns for existing files, `NewPaths` for files the agent will create; both take part in overlap, which catches two agents planning to create the same file. `Epoch` is the fencing token. `Shared` is the mode; it is `omitempty`, so a lease logged before the field reads as exclusive and an old log replays as it did. `Evicted` says who took the lease back, why and when (`Eviction`, lease.go:76).

**`Live` (lease.go:111).** The only definition of liveness, a function of `(lease, now)`, not a stored flag. Frozen is live whatever the clock says. Active is live only if `ExpiresAt` is set and in the future: **a missing expiry counts as expired**. The rule comes from a bug read in Gas Town's Refinery before milestone 1 (2a67f96), where a claim with no timestamp was held forever.

**`Token` and `Ended` (lease.go:84, 99).** The same idea for agent tokens: a token ends when the human revoked it or when its optional expiry has passed, computed from `now` and never flipped by a timer.

**`Policy` (lease.go:140).** TTL (30 minutes), renew step (one minute), pattern cap (32), hot files (`CHANGELOG.md`), `DefaultWait` (one minute) and `TicketWait` (ten minutes) (`DefaultPolicy`, lease.go:160). `TicketCap` (lease.go:153) is `max(TicketWait, DefaultWait)`. Policy is configuration, not derived from events: every grant event carries its own `expires_at`, so a new TTL changes future grants and never past ones, and the log replays to the same state under any policy. That is why a live reload is safe (`SetPolicy`, engine.go:382). The config becomes a policy in `Config.Policy` (internal/api/config.go:154): the renew step is `min(1 minute, TTL/4)`, and `ticket_wait` must lie between `lease_wait` and 15 minutes.

**`Wait` (lease.go:170).** An agent's ticket: the patterns it wants, its number (`Ticket`, lower is older), when it lapses (`Until`, one TTL after the agent's last call), the full request to grant (`Request`: no ID for an acquire, the lease's ID for an extend), the dropped hot files, when it was taken, and a `Victim` flag. It stores what the agent *wants*, not who blocks it: the wait-for edges are computed each time from the patterns against live leases and older tickets, so they cannot go stale. `Wait.Live` (lease.go:189): a wait logged before tickets had expiries lives until it ends.

**`blocks` (lease.go:185).** The one rule for who stands in whose way:

```go
func blocks(shared, other bool) bool { return !shared || !other }
```

Two overlapping claims of different agents, leases or tickets, block each other unless both are shared. Every place that asks "is this in the way" goes through it: blockers, tickets ahead, serve, deadlock edges, ticket status and the board. `Wait.shared` (lease.go:181) reads a ticket's mode from its request; a wait logged before modes is exclusive.

**`State` (lease.go:206).** The projection: the policy; the highest epoch and the highest ticket handed out; agents (name to SHA-256 of the token); every lease ever granted, by id; the tickets, by agent (one per agent); how each ended ticket ended (`Ended`); the early warning's paths (`Warned`); token expiries and revocations (`Tokens`); and per agent the leases the human evicted since its last grant (`Evicted`). Then four indexes, kept by `Apply` from status alone and never the clock: token hash to agent; each agent's open leases (active or frozen, lapsed or not); and a sorted index of the literal of every open lease's pattern (`byLit`, with a count per literal in `lits`). The indexes are why a decision costs what is open now and not every lease ever granted.

**`openWhere`, `LiveOf`, `LiveLeases` (lease.go:404, 390, 398)** read the open set. **`overlapping` (lease.go:426)** is the index lookup behind `blockersOf`, `conflicts`, `Others` and the merge; section 4b shows why it only needs literals that are prefixes of each other. **`byID` (lease.go:493)** sorts `L9` before `L10`: ids compare by length, then by text.

Questions:
- *Why is liveness computed and not stored?* A stored "expired" flag needs something to flip it on time. Computing it from `(state, now)` means a crashed reaper cannot leave a dead lease looking alive.
- *Why does the policy not live in the log?* Events carry absolute times, so the policy is only an input to future decisions. Changing it needs no migration and cannot change history.

---

## 4. Lease decisions (`decide.go`)

**Event types and `Event` (decide.go:13, 49).** Twenty-two event types, one struct with optional fields. `lease_granted` and `lease_extended` carry the *whole* lease after the change, so applying them is an overwrite, not a patch.

**`Reason`, `Denial`, `Blocker` (decide.go:84, 104, 118).** A refusal is data: the reason; for a conflict, who holds the paths, for what goal, in which mode and when they free up; the tickets ahead, the request's position (`len(Ahead)+1`) and its own ticket. `FreeAt` is zero for a frozen blocker, because it frees when its landing resolves, not on a clock (`blockerOf`, decide.go:854).

**Commands (decide.go:177).** Plain structs with an `Actor()` (decide.go:230–249). `Touch` is "this agent made an authenticated call": it only renews. `Reap`, `Serve`, `Start`, `Settle` and `RecordWorkspace` act as `fleetd`; `Revoke`, `Evict`, `RecordExport` and `RecordBaselineAccept` act as `human`.

**`Decide` (decide.go:264).** The entry point. First (lines 265–274), any other actor must be a registered agent (unless it is registering) and its token must not have ended: a revoked or expired agent gets `ErrTokenEnded` and nothing is written. Then a type switch routes to a helper. Two rules:
- **Policy refusals are events, errors are for nonsense.** "Someone else holds that file" is a `lease_denied` event, recorded and counted. "Unknown lease id" or a malformed pattern is an error and writes nothing.
- `Decide` does not mutate. It reads the state and returns events.

### 4a. Acquire and extend: `grow`

**`acquire` (decide.go:356)** builds a lease with id `L<epoch+1>`, the goal, the checks and the requested mode, and calls `grow`. The id is unique because epochs only rise.

**`extend` (decide.go:361)** loads the lease and sets its mode to `l.Shared && c.Shared`: an extend can make a shared lease exclusive but never makes an exclusive one shared. When the holder upgrades shared to exclusive, the request is widened to every path the lease already holds (lines 368–371), because an exclusive lease must be free of others on all its paths, not only the new ones.

**`grow` (decide.go:380)**, in order:
1. Line 381, `clean`: normalise patterns, drop hot files, de-duplicate (4b).
2. Line 385, `renewals`: any call renews the agent's leases and its ticket (4e).
3. Lines 387–388: the pattern lists the lease would have after the change.
4. Lines 393–402: deny an extend of someone else's lease (`not_holder`), of an evicted lease (`evicted`, with who and why), or of a lease that is not active and live (`not_active`); otherwise apply the caps (`refuse`: too many patterns in the merged lease, or a root glob without human approval).
5. Lines 415–427, **the merge**, for extends only (below).
6. Line 428, `conflicts`: live leases of other agents that block this request, plus `lease_expired` for overlapping ones that have lapsed (4c).
7. Line 429, `ahead`: live tickets this request would block or be blocked by. A request with no ticket is behind every one of them, its own agent's included.
8. Lines 430–446: if anything blocks, deny with `conflict` when the caller did not ask to wait. If it asked and already holds a live ticket, fail with `ErrAlreadyWaiting` (one ticket per agent, so one set of wait-for edges). A lapsed ticket of its own is ended on record first. Otherwise take a ticket (`enqueue`, 4d).
9. Lines 447–454: otherwise grant. Epoch `s.Epoch+1`, expiry `now + TTL`, status active, and the event carries the full lease. Before the grant, each of the agent's own leases that the new lease now wholly covers in the same mode is released, so the batch ends on the grant and the answer is the surviving lease.

**The merge (decide.go:406–427).** An extend over paths the agent already holds in another of its own active, live leases is judged on the rest: if what remains has no blockers and no tickets ahead, the paths the agent already holds are left out of the conflict check (`want = rest`). Only an own lease at least as strong as the result counts (an exclusive one for an exclusive result, line 419), and `within` (decide.go:459) decides which requested patterns it covers; two globs count only when they are equal. It is safe because another agent's live lease can overlap a path this agent holds only when both are shared, so the grant blocks nobody the own lease did not block, and a ticket on that path was already waiting on this agent. An acquire is never a merge, and a request that mixes own paths with a contested one is checked whole. The merge was added when an agent with two leases could not land a commit across both: the extend `land_submit` told it to make queued behind a ticket that was waiting on the agent itself and was answered `deadlock` (four real agents on agno, 5d622e1).

Questions:
- *Why do acquire and extend share one function?* They are the same operation, adding patterns to a lease, so they pass the same caps and the same overlap rule, and both take a new epoch.
- *Can an extend weaken a lease?* No. The mode is `old && new`; the property test fails if an exclusive lease is ever made shared.
- *What is the fencing epoch for?* It is a number that only goes up, stamped on every grant and extension and moved by an eviction. A job records the epoch of the lease it froze; at landing the queue checks the lease is still frozen, still the agent's and still at that epoch (`checkDone`, internal/queue/decide.go:529). An agent that stalled, lost its lease and came back cannot land stale work. On one host the freeze at submit already refuses a lapsed lease, so the epoch is the second fence; it becomes load-bearing with several processes or hosts.

### 4b. Patterns: `clean`, `normalize`, `IsHot`, `refuse`, `Overlap`, `Covers`

**`clean` (decide.go:896)** normalises each pattern, moves hot files into `dropped` (returned to the agent, so it knows they will be merged at landing), de-duplicates, removes from `NewPaths` anything also listed as existing (so it counts once against the cap), and fails with `ErrNoPaths` if nothing is left.

**`normalize` (lease.go:561)** cleans a pattern and rejects it if it is empty, absolute, the root, escapes the repo (`../`) or is not a valid glob.

**`IsHot` (lease.go:573).** Hot files are never leased, or every task would queue on `CHANGELOG.md`; they are merged by rule at landing. A plain hot-file entry names only that file and a glob entry matches by pattern. A plain entry is not read as a directory, because a directory named like a hot file would then carry any file past the landing fence (lane review L7, 3094724).

**`refuse` (decide.go:926).** The caps: at most `MaxPatterns` in the merged lease, and no pattern with an empty literal (`**`, `*.py`) unless a human approved it on the CLI, so one agent cannot lease the whole repo.

**`literal` and `Overlap` (lease.go:529, 541).** The function to be able to derive on a whiteboard. A pattern is a literal path (a file, or a directory and everything under it) or a glob. `literal(p)` is the part before the first glob metacharacter. The claim: *every path a pattern covers starts with its literal.* So if some path is covered by both `p` and `q`, it starts with both literals, which forces one literal to be a prefix of the other. `Overlap` therefore reports overlap when one literal is a prefix of the other.

- It errs in one direction only. `rich/*.py` and `rich/sub/x.py` are reported as overlapping although `*` does not cross `/`. That costs a wait. It never misses a real overlap, which would cost a conflict.
- `rich/exp*.py` and `rich/export*.py` have literals `rich/exp` and `rich/export`: a prefix, so overlap. That is the add/add case.
- Two plain literals get the exact answer (lease.go:544): equal, or one is a directory holding the other. `rich/table.py` and `rich/table.pyi` do not overlap, because the comparison adds the `/`.

General glob intersection is a hard problem people get wrong; this trades a few unnecessary waits for a rule that fits in three lines and has a proof. The property tests check it against the real matcher.

**The index follows from the same claim.** `overlapping` (lease.go:426) only has to look at index entries whose literal is a proper prefix of `literal(q)` (lines 437–444: each prefix is skipped at once when `lits` has no entry for it) or has `literal(q)` as a prefix (line 445, a range scan from `lowerBound`), and then confirms each candidate with `anyOverlap`. `track` (lease.go:458) inserts and deletes entries as leases open and close; `move` (lease.go:504) calls it when a lease reaches a terminal state.

**`Covers` (lease.go:550)** is the other direction: a pattern against one concrete path, with globs matched by the `doublestar` library. `Lease.Covers` (lease.go:129) asks it for each pattern of a lease.

Questions:
- *Is your overlap check exact?* No, deliberately. It is sound: no false negatives. Say which direction it errs and why that direction is the cheap one.

### 4c. Who stands in the way: `conflicts`, `blockersOf`, `ahead`, `Others`

**`blockersOf` (decide.go:836)** is the live leases of other agents that overlap the request and that `blocks` puts in the way. `holders` (decide.go:846) does the lookup through `overlapping`; `Others` (decide.go:842) is the same lookup for every mode.

**`conflicts` (decide.go:866)** has the subtle line: when a request finds an overlapping lease of another agent that is `active` but lapsed, it emits `lease_expired` for it *in the same batch*. That makes the lapse permanent in the log; without it, a wall clock stepping backwards could make the old lease look live again next to the new one.

**`ahead` (decide.go:791)** lists the live tickets, victims excluded, that overlap the request, that `blocks` puts in the way, and that are older than the request's own ticket. Ticket 0, a new request, is behind all of them, its own agent's included. A shared request never queues behind a shared ticket; an exclusive ticket keeps its place ahead of later shared requests, so an agent that needs a file to itself is not starved by a stream of shared ones. `Ahead` and `Blockers` (decide.go:803, 826) are the board's views of a waiting agent.

| request | other agent's overlapping live lease or older ticket | in the way? |
|---|---|---|
| shared | shared | no |
| shared | exclusive | yes |
| exclusive | shared | yes |
| exclusive | exclusive | yes |

Two shared leases on one file are granted together, and the answer lists the other agent (`Others`). Whether their changes conflict is found by the landing lane when it rebases onto trunk; the lease core never looks at file contents.

Questions:
- *What happens if two agents ask for the same file at the same instant?* There is no same instant: the engine handles one command at a time. The second sees the first one's lease, and the table says whether it waits.
- *Why have shared leases at all?* With exclusive leases the second agent sits idle until the first lands. The measured run of 2026-11-11/12 used exclusive leases and took about twice the plain queue's time, its agents idle on file leases; shared leases (863c506) let both agents work and leave the conflict to the landing lane, which rebases every change anyway.

### 4d. Tickets: `enqueue`, `cycle`, `youngest`, `serve`, `TicketStatus`

A blocked request that asked to wait takes a ticket. Tickets replaced a wait with no place in line, where the first waiter to reach the engine after a release won; in the pilot one agent got a file eleven minutes after another had asked for it, and the earlier one never landed (1beb2ea).

**`enqueue` (decide.go:595).** Taking a place adds the requester's wait-for edges, which can close cycles, and every new cycle passes through the requester because the graph had none before. The loop finds a cycle with `cycle`, picks its youngest member with `youngest`, and repeats with that member left out until no cycle is left. If the requester is ever picked, it is denied `deadlock` and takes no ticket. Each other victim gets `deadlock_victim` and `wait_ended(deadlock)` in this batch, so it loses its ticket. Then `wait_started` records the ticket: number `s.Tickets + 1`, the full request, the dropped hot files, an expiry one TTL out, and the time.

**`cycle` and `waitsFor` (decide.go:742, 774).** Deadlock detection. Nodes are agents. An edge runs from a waiting agent to each holder of a live lease that blocks what it wants, and to each agent with an older live ticket that blocks it. `cycle` walks depth first from the requester's targets looking for a path back to the requester; victims' edges no longer count. Ticket edges only point to older tickets, so tickets alone never close a cycle; and shared-on-shared makes no edge, so shared requests on shared leases can never deadlock.

**`youngest` (decide.go:812).** The cycle member holding the highest-epoch live lease. Epochs are unique, so there are no ties. The youngest work is the cheapest to redo, and the victim is told to release or land what it has.

**`serve` (decide.go:624).** Run by the engine after every batch that frees paths and after every reap. It walks live tickets oldest first (`tickets`, decide.go:684) and grants each one that no live lease of another agent blocks and that nothing in `before` blocks. `before` holds the tickets left waiting earlier in this pass and the leases granted earlier in it. That second clause is strict first-come-first-served: a younger ticket whose paths are free still waits if an older ticket in its way is waiting. Details:
- A ticket of an agent whose token has ended is skipped and not added to `before`, so it holds up nobody; the reaper ends it (line 633).
- An extend ticket is read against the lease as it is now (lines 638–657). If the lease is no longer this agent's, active and live, or the merged lease would pass the pattern cap, the ticket ends at once, before its paths are looked at, so a ticket that can never be granted stands ahead of nobody. The mode is `cur.Shared && l.Shared`, and an upgrade to exclusive needs the whole lease free.
- A grant from a ticket lives for `min(TTL, 2 × RenewStep)` (line 662) until its agent's next call renews it, so a waiter that went away holds the paths for minutes, not thirty. An extend keeps the lease's own expiry when that is later.
- Lapsed active leases of others in the way get `lease_expired` in the same batch, as in `conflicts` (lines 668–673).
- Each grant is `wait_ended(granted)` followed by the grant event carrying the ticket number, with an epoch from a local counter so that several grants in one batch each rise.

**`TicketStatus` (decide.go:698)** answers "where does ticket N stand": queued (with its blockers, the tickets ahead and its position), lapsed, granted (the lease as it is now), or ended with a reason. A ticket whose granted lease has since died answers `not_active`, never the lease (line 721).

**`Frees` (decide.go:731)** says which events can let a ticket be served: a release, an expiry, an eviction, or a ticket ending other than by grant.

**Life of a ticket.** It lives one TTL from its agent's last call and is renewed with its leases (`renewals`). It ends when it is granted, dropped by its agent (`EndWait`, decide.go:333), picked as a deadlock victim, dropped because its agent was revoked, or reaped after its TTL or its agent's token ended.

Questions:
- *How do you avoid deadlock?* Detect, do not prevent: the wait-for graph is computed from the same state, a cycle check runs when a ticket is taken, and the youngest lease loses.
- *Why strict first-come-first-served and not "grant whatever is free"?* Without it a stream of small requests can starve an older one that needs a contested path. The cost is throughput on a contested file.
- *Why the short grace on a grant from a ticket?* The agent may have stopped waiting. Two renew steps is long enough for a waiting agent to confirm (its wait renews the lease at once) and short enough that an absent one does not hold the paths for a full TTL.

### 4e. Renewal, release, freeze, settle

**`renewals` (decide.go:877).** Pushes the agent's live active leases, and its live ticket, to `now + TTL`, but only when that moves the expiry by at least the renew step, so a burst of calls writes one event, not hundreds. A lapsed lease or ticket is never renewed: someone may hold the paths, or the place, by now. Every agent command starts with it, so nobody has to remember to heartbeat.

**`transition` (decide.go:561).** Release and freeze: holder only, checked against the table. An evicted lease is denied `evicted`. A lapsed lease cannot be frozen: you cannot submit work under a lease you no longer hold. A frozen lease cannot be released, because its landing owns it, so "release, then land" is impossible.

**`settle` (decide.go:544).** The landing resolved. A landed job releases its lease; a rejected one gets it back active with a fresh TTL, unless the agent's token has ended, in which case it is released: an agent that cannot call could neither use nor release it.

Questions:
- *Who renews a lease?* Any authenticated call the agent makes. An agent blocked on its ticket is renewed by the wait itself (section 8).

### 4f. The human's controls: `Revoke` and `Evict`

- **`Revoke` (decide.go:285).** `agent_revoked` with the time; a second revoke writes nothing. If the agent holds a ticket, the ticket ends `dropped` in the same batch, since a place it can never use must not hold up the paths. Its leases are left to run out by TTL, because nothing renews them; a frozen one is released when its job is rejected (`settle`). From then on `Decide` refuses every command of that agent (decide.go:271), and the API answers 401 naming the revocation.
- **Token expiry.** `Register` with a TTL records an expiry (decide.go:276); `Token.Ended` makes it take effect with no event. `Reap` ends the tickets of agents whose token has ended (decide.go:326).
- **`Evict` (decide.go:297).** Only an active lease: a frozen lease's change is already past the fence, so the human rejects the job instead. `Apply` (lease.go:258) moves the lease to `evicted`, **raises the global epoch and stamps the new value on the lease**, so the fence moves and nothing carrying the old epoch can match it, and adds the id to `Evicted[agent]`. The agent's calls carry a notice naming the evicted leases until it is granted a new lease by its own request (lease.go:282). An eviction frees paths, so the engine serves.

Both came with the operator controls (39ced68).

Questions:
- *What do revoke, evict and expiry each do to an agent's leases?* Revoke stops the agent and drops its ticket; its leases lapse by TTL. Evict takes back one active lease at once and moves the epoch. Expiry is computed: a lapsed lease is dead to every decision even before an event records it.

### 4g. Edit checks and the early warning: `checkEdit`, `warnEdits`, `Outside`

**`checkEdit` (decide.go:468)** answers the optional edit hook from state alone, and `Decide` records the answer with the agent's renewals (decide.go:349). Hot files are allowed. Otherwise a live active lease of the agent's that covers the path allows the edit; a frozen one of its own denies it as `frozen`; another agent's live lease covering the path is a blocker, and the answer is `held` only if one blocker is exclusive. Shared holders alone leave it `no_lease`, because a shared acquire would be granted. A denial names the agent's newest active lease, the one to extend. Holders are found with `Covers`, not `Overlap`: the question is about one concrete path and the model is told who holds it, so a glob that merely might overlap must not be named.

**`Outside` (lease.go:374)** is the one definition of "out of lease": the paths none of the given leases covers and that are not hot. The queue's fence at landing (internal/queue/decide.go:533), the refusal at submit and the early warning all read it; `OutOfLease` (lease.go:500) applies it to an agent's live leases.

**`warnEdits` (decide.go:505)** records the early warning as changes only: `edit_warned` for paths newly seen outside the agent's leases, with when each was first seen, and `edit_warn_cleared` for paths no longer outside. An agent that stays out of lease across a hundred calls leaves one event. A refused submit is always recorded, and only the whole-workspace checks clear a path. `applyWarned` (lease.go:350) keeps the first-seen time.

### 4h. The daemon's own commands: `Start`, `Reap`, records

- **`Start` (decide.go:306):** `daemon_started`. `Apply` drops waits logged before tickets existed, which belonged to a connection that is gone; tickets survive a restart with their place.
- **`Reap` (decide.go:320):** `lease_expired` for every open active lease past its TTL, and `wait_ended(expired)` for every lapsed ticket and every ticket of an agent whose token has ended. It keeps the audit trail and triggers a serve; grants never depend on it, because `Live` already treats a lapsed lease as dead and `conflicts` expires it in the batch that needs the paths.
- **`RecordWorkspace`, `RecordExport`, `RecordBaselineAccept` (decide.go:308–317):** events whose record is the point; `Apply` changes nothing for them.

---

## 5. Writing the batch: `commit` and `Append`

**`commit` (engine.go:241).**
1. Encode each event to JSON and key the i-th one `eventlog.Key(key, i)`, with `schemaVersion` and `now` (lines 242–250).
2. `Append` (line 251).
3. **The gap check** (lines 255–258): the first stored id must be `lastID + 1`. If it is not, the log holds events memory never applied, so the engine marks itself broken and every later request fails with that reason until a restart replays the log. A healthy log has no gaps, because a refused batch rolls its ids back too (with `AUTOINCREMENT` the counter lives in a table written in the same transaction).
4. For each event, note what it touches (`touches`, taken before `Apply` because a `wait_ended` must still find its ticket number), then `Apply`. If `Apply` fails here, memory and log disagree: mark broken.
5. Record a landing's digest, set `lastID`, and close the watch channels of everything touched, plus `""`.

**`Append` (eventlog.go:89).** It refuses at once if the caller's context has already ended (line 90) and takes the one connection with that context (line 93). From then on every statement runs on `context.WithoutCancel(ctx)` (line 102): `BEGIN IMMEDIATE`, one `INSERT` per event, `COMMIT`. A caller may give up before the write starts, never during it. The driver reports `ctx.Err()` for a statement whose context ended while it ran, even one that succeeded, which would report a committed batch as failed or leave `BEGIN` open on the log's only connection. So an error means nothing was written, and success means the batch is durable. `IMMEDIATE` takes the write lock at `BEGIN`; a deferred transaction takes it at the first write and can fail half-way with `SQLITE_BUSY`. On an insert error it rolls back and maps the unique-constraint error to `ErrDuplicateKey`. A `Close` error after a successful commit does not turn the success into a failure (line 98).

Both rules came from one finding: a caller that hung up during `COMMIT` left an event in the log and out of memory (core review F1/F2, a44d4b8).

Questions:
- *What does "the engine stops when the log is ahead" mean, and why stop?* If the log ever holds events that memory did not apply, every later decision is made on a state that is not the log's. Stopping with a reason and replaying on restart is correct; carrying on diverges silently.
- *Why can a caller not cut a write?* A cut write's outcome cannot be known from inside: the driver can report failure for a commit that happened. Once the write cannot be cut, the answer is true.

---

## 6. Folding: `Apply` (`lease.go`)

**`Apply` (lease.go:241).** A switch over event types that mutates the state. Three things to notice:
1. It never reads the clock. Expiry times come out of the events, so replaying the log gives the same state on any machine at any time.
2. It validates. A grant or extension whose epoch is not above the current one or whose lease is not active, a grant of an id that exists or an extension of one that does not, a renewal of a lease that is not active, a ticket number that does not rise, a renewal naming the wrong ticket, a victim that is not waiting, a second registration or revocation, a move the table forbids: each returns `ErrCorrupt`. A log that does not replay cleanly stops the daemon instead of diverging silently.
3. It keeps the ticket books. `wait_started` stores the ticket (an old row without a number takes the next one in log order, line 324); `wait_ended` records how the ticket ended in `Ended` and deletes it; a grant with a ticket number records the lease id in `Ended`; a grant made on the agent's own request clears its eviction notices (lines 282–284).

**`move` (lease.go:504).** The one place a status changes, guarded by `canMove`, and the place a lease leaves the indexes when it reaches a terminal state.

---

## 7. The event log file (`eventlog.go`)

**`Event` (eventlog.go:20).** One row. `ID` is SQLite's rowid and is the global order of everything. `SchemaVersion` is on every row so an old log can be read by newer code. `Payload` is opaque JSON: the log does not know what a lease is.

**`ErrDuplicateKey` and `Key` (eventlog.go:32, 37).** The `idempotency_key` column is `UNIQUE`. One request can produce several events (a renewal plus a grant, say), and a unique column holds one key per row, so row *n* of request `K` gets the key `K#n`. A request's rows are then exactly the keys with prefix `K#`.

**`Log` (eventlog.go:41).** A struct holding one `*sql.DB`. No package-level state.

**Schema (eventlog.go:43).** One table. `AUTOINCREMENT` matters: without it SQLite may reuse a rowid after the highest row is deleted; with it ids only grow. The two triggers make `UPDATE` and `DELETE` fail *inside the database*, so "append-only" is enforced by the store, not by convention in Go code.

**`Open` (eventlog.go:59).** The DSN sets WAL (readers do not block the writer, and a crash leaves either the whole transaction or none of it), `synchronous(FULL)` (an acknowledged append has reached disk) and a busy timeout. `SetMaxOpenConns(1)` is the single-writer rule: `database/sql` is a pool, and two pooled connections writing to SQLite give `database is locked`. Line 67 reads the journal mode back and refuses to run if it is not WAL: a pragma that silently did not apply passes tests and loses data later.

**`Since`, `ByIdempotencyKey`, `FirstKeyOutside` (eventlog.go:132, 138, 145).** `Since` pages forward by id; replay and the digest use it. `ByIdempotencyKey` is a range scan on the unique index: `'#'+1` is `'$'`, so `key >= "K#" AND key < "K$"` is exactly the prefix `K#`. `FirstKeyOutside` finds an earlier use of a client key under a different body tag, for the API's 409. The API allows only printable ASCII in keys, because this query's `substr` counts characters where Go counts bytes.

**`query` (eventlog.go:155).** A plain scan loop. Timestamps are stored as RFC 3339 text and parsed back; a row that does not parse is an error, not a skipped row.

Questions:
- *Why SQLite and not Postgres or files?* One host, one writer, transactions and durability for free, no service to run. The log sits behind a small API, so a Postgres log is a later swap for several hosts.
- *Why is the single connection enough?* fleetd's own logic takes microseconds; the slow things are git and test runs. Serialising writes costs nothing measurable and removes a class of bugs.
- *What is the order of events?* The rowid. Nothing else, timestamps included, is used for ordering.

---

## 8. Answering and waiting: `outcome`, `Do`, `WaitTicket`, `Await`

**`outcome` and `replayed` (engine.go:317, 303).** A result is rebuilt from events, the same way for a fresh request and a retry, which is what lets a retried request get the same answer from the log. Three rules:
- A grant answers with the lease. On a retry, if that lease has since died, the answer is `not_active`, never the lease as granted (decisions row 25, d9f6073).
- A batch that released an absorbed lease and then extended another ends on the grant, so the answer is the surviving lease.
- A queued request answers with its ticket *as it stands now* (`TicketStatus`): a retry after the grant gets the grant; a retry while still queued gets its place.

**`Do` (engine.go:128).** Runs a command. With `wait > 0` the command is given `StartWait` (`withWait`, engine.go:543), so a blocked acquire or extend takes a ticket, and if the answer is `queued`, `Do` waits on it with `WaitTicket` for up to `wait`. With no wait it is one `exec`.

**`WaitTicket` (engine.go:145).** Checks the ticket is the caller's (or fails with `ErrUnknownTicket`), then loops: `Await` on the key `ticket:N` for at most one renew step; if the caller left, return, and the ticket keeps its place; if the ticket was granted or ended, or the deadline passed, stop; otherwise send a `Touch` for the agent, which renews its ticket and leases, since an agent blocked on its ticket is not absent. After a grant one more `Touch` takes the new lease from its grace to a full TTL. The answer is the ticket's status.

**The two waits.** An acquire or extend blocks at most `lease_wait` (one minute) and then answers with the holders, its place and its ticket. The ticket route (`ticketWait`, internal/api/server.go:303) calls `WaitTicket` with a timeout capped at `TicketCap`, ten minutes by default, and returns the moment the ticket is granted. The first answer is short so the agent learns who holds the path and can work on something else; ten minutes was the first default and cost agents up to 5,121 s in one call in the pilot (lease.go:158). The ticket wait is long because the agent chose to wait and every call is a model turn: at a one-minute cap, four fake agents on agno made 81 waits for five tickets (169913f).

**`touches` (engine.go:281).** What an event changes, for keyed wake-ups: a queue event wakes `queue` and its job; a ticket's end, or a grant from a ticket, wakes that ticket; renewals, edit checks and another agent's lease wake nobody. `""` is woken by every commit.

**`Await` (engine.go:397).** Checks a condition under the lock, registers for the key's channel, and sleeps until the channel is closed or the context ends. A waiter wakes only when what it waits on changes.

Questions:
- *What does a retry of a cut wait see?* The same key finds the `wait_started` row, whose answer is the ticket as it stands now; if it is still queued, `Do` waits on it again. Nothing is appended.
- *Why is waiting free for the agent?* One call blocks inside fleetd and renews as it goes. There is no polling.

---

## 9. Start, time and the rest of the engine

**`Replay` (engine.go:79).** Pages through the log from id 0, decodes and applies every event, and records digests; any failure aborts start-up naming the event id. It also returns the last id and time.

**`Open` (engine.go:105).** Replays **first**, and only then runs `Start` and `Reap` (and ends a drain left from before the restart). No side effect runs against half-built state. The `Reap` is followed by a `Serve`, so a ticket whose turn came while fleetd was down, or whose serve batch was lost to a crash, is granted at start.

**`decode` and the schema version (engine.go:455, 35–39).** fleetd writes version 2 and reads versions 1 and 2. A row with a newer version stops start-up with the version named, instead of being replayed with events this binary does not know. Queue event names go to the queue half; everything else is a lease event. A future version that changes an old payload's meaning adds its upgrade step in `decode`.

**`now` (engine.go:366).** Daemon time follows the wall clock forward. When the wall clock steps back, daemon time keeps running from where it was at the monotonic rate, so time never repeats and never stands still, and a lease granted then expires one real TTL later. Across a restart the floor is the last event's time. `Round(0)` drops Go's monotonic reading so comparisons use the wall time that is stored. The earlier rule, the later of the wall clock and the last time handed out, froze time for two hours after a forward step and its correction (review E, fixed in 1beb2ea).

**`stamp` (decide.go:980)** truncates every time an event carries to UTC milliseconds, which is what survives a JSON round trip, so a replayed state is deeply equal to the live one.

**`SetPolicy`, `View`, `Events` (engine.go:382, 389, 419).** A reloaded policy for future decisions; read access under the lock (the closure must not keep the state); paging through the log.

**`RunReaper` (engine.go:437).** Sends `Reap` every interval: for the audit trail, to end lapsed tickets and to serve. Grants never depend on it.

**`Digest` (engine.go:508) and `digests` (state.go:26).** `trunk_digest(since)` answers from a window of the newest 1,024 landings (state.go:22), kept in memory and rebuilt on start; the log is read only for a cursor older than the window. The window lives beside `Apply` because a digest's cursor is the event id, which `Apply` never sees.

**`RecordTrunkInit` (engine.go:482).** `fleet init` runs with no daemon, so it appends `trunk_initialized` directly under a fixed key; a second init finds the key and leaves the start point where it was.

**`NewKey` (engine.go:453).** A random 128-bit key, 26 base32 characters.

Questions:
- *Why not use the wall clock as it is?* A clock that steps back could make a lapsed lease live again or repeat an expiry. Running on the monotonic rate keeps durations real, and the log's last time is the floor across restarts.

---

## 10. What is deliberately not built

- **No general glob intersection.** `Overlap` over-reports for some globs and never under-reports.
- **No deadlock prevention.** Cycles are detected when a ticket is taken and broken by the youngest lease; there is no lock ordering.
- **No content check between shared leases.** The core grants overlapping shared leases and leaves a real conflict to the landing lane's rebase.
- **No weakening.** An extend never makes an exclusive lease shared, and there is no downgrade command.
- **No merge for acquires.** Only an extend can absorb the agent's own leases.
- **No eviction of a frozen lease, and no release on revoke.** The human rejects the job instead; a revoked agent's leases run out by TTL.
- **No per-agent lease cap in the core.** It is an API rule (section 0), counted with acquires in flight.
- **One ticket per agent.** One set of wait-for edges per agent keeps cycle detection simple; an agent queued for one file may still take free ones.
- **No policy in the log.** Configuration is an input to future decisions only.
- **No snapshot or compaction.** Start replays the whole log; the cost of a command does not grow with history because decisions read the indexes.
- **One host.** One SQLite file, one process, one mutex. The fencing epoch is checked at landing, but only several processes or hosts would make it the only fence.
- **Two concurrent requests that share a client key and differ in body can both run** (internal/api/server.go:536): the check and the write are two steps. A retry that follows a failure cannot.

---

## 11. How it is tested, and how it was proven

- **Overlap** (`internal/lease/property_test.go`, library `rapid`): `TestOverlapIsSound` and `TestOverlapIsSoundExhaustive` check `Overlap` against `doublestar`: if a path matches both patterns, `Overlap` must be true.
- **Lease invariants** (`TestLeaseInvariants`, every request exclusive; `TestLeaseInvariantsMixed`, shared and exclusive drawn): random command sequences against a fake clock that may step back, `Serve` after every step as the engine does, and after every step: epochs only rise; an exclusive lease is never weakened; nothing is granted past an older ticket on its paths; tickets are served in order; no live ticket is left waiting that could be granted; caps hold; hot files never appear in a lease; nobody acts on another agent's lease; a frozen lease is never released by its agent; a lapsed lease is never frozen or renewed back to life; a deadlock victim is never older than the requester; a missing expiry is never live; a frozen lease outlives its TTL; two live leases of different agents overlap only when both are shared; no wait-for cycle is left without a victim; and the indexes answer exactly what a scan of every lease ever granted answers. `TestWaitCyclesAlwaysBroken` aims at deadlock alone: three agents, three hub files, blocking requests only, and every wait that would close a cycle must deny a victim.
- **Shared leases** (`internal/lease/shared_test.go`): granted together, an exclusive request is not starved, shared tickets do not queue behind each other, an upgrade covers the whole lease, an extend never weakens, an old log replays exclusive, a dead extend ticket stands ahead of nobody.
- **The merge**: `TestExtendOverTheAgentsOwnLeaseMergesIt` (internal/lease/lease_test.go:484) and `TestExtendThatAbsorbsALeaseAnswersWithTheSurvivor` (internal/engine/engine_test.go:559).
- **Replay equals live** (`internal/engine`: `TestReplayRebuildsIdenticalState` and `...Mixed`, `TestReviewEngineReplayEqualsLive`, `TestReviewEngineReplayEqualsLiveWhileCallersHangUp`): after random sequences through a real SQLite file, callers hanging up mid-call included, a fresh engine opened on that file has state deeply equal to the live one.
- **Writes that cannot be cut**: `TestCancelledAppendIsAllOrNothing`, `TestRefusedBatchLeavesNoGap` and `TestEndedContextWritesNothing` (internal/eventlog/cancel_test.go); `TestCancelledDoIsAllOrNothing` and `TestGapInTheLogStopsTheEngine` (internal/engine/core_review_test.go).
- **Serving after a lost batch**: `TestTicketServedAtStartWhenServeBatchWasLost`, `TestReapServesATicketWhoseTurnCame`, `TestReleaseCutBeforeServeStillServes`.
- **Clock and schema**: `TestClockSteppingBackDoesNotMoveTime`, `TestClockCorrectionDoesNotFreezeTime`, `TestDecodeReadsOlderVersionsAndRefusesNewer`.
- **Cost against history**: `BenchmarkCommandsAtHistory` runs one agent cycle with 10k and with 50k events of history; no command path scans history, so the two figures should match.

Real-binary proofs (`scripts/proof/`, transcripts under `docs/proof/`):
- `m1.sh` (`docs/proof/m1-transcript.txt`), the milestone proof, now run with `lease_mode: exclusive` because it asserts denials and waits on overlap: init with a bare trunk, grant and denial with the holder's name and goal, add/add detection, a blocked acquire granted on release, a deadlock broken with a named victim, `kill -9` and restart with an identical board and higher epochs afterwards, TTL expiry and re-grant, and one idempotency key sent twice producing one event.
- `shared-leases.sh` (`docs/proof/shared-leases/`), `lease-merge.sh` (`docs/proof/lease-merge/`, with the smoke's failing calls as the before), `ticket-wait.sh` (`docs/proof/ticket-wait/`), `core-review.sh` (`docs/proof/core-review/`, requests cut mid-call), `operations.sh` (`docs/proof/operations/`, revocation and eviction), `schema-upgrade.sh` (`docs/proof/schema-upgrade/`).

---

## 12. What to be able to do closed-book

1. Draw the request path (section "The shape"), including the serve batch, and say what is durable at each arrow.
2. Write the `events` table and say why each column and both triggers exist; write a stored row key and say what each part is for.
3. Write `Live`, `canMove`, `blocks` and `Overlap` from memory, and prove `Overlap` cannot miss a real overlap.
4. Fill in the shared and exclusive table, and say where a conflict between two shared leases is caught.
5. Walk a grant through `grow`: clean, renew, refusals, merge, conflicts, tickets ahead, epoch, expiry, the event.
6. Walk a contested acquire to its grant: the one-minute answer with holders and ticket, the ten-minute wait on the ticket, `serve` and its grace, the touch to a full TTL. Say why serving is strict first-come-first-served.
7. Draw a two-agent deadlock, the wait-for edges from leases and from older tickets, which agent loses and why; say why two shared requests can never deadlock.
8. Tell the lease-merge story (two leases, one commit) and the one fact that makes the merge safe.
9. Explain fencing with the stalled-agent story, and what an eviction does to the epoch.
10. Say what revoke, evict and expiry each do to an agent's leases, its ticket and a frozen lease.
11. Name the crash points in `exec` (before the append, between append and apply, between the request's batch and the serve batch) and what a retry sees at each; say why `Append` cannot be cut by its caller and why the engine stops when the log is ahead of memory.
12. State the rule in `now` and why `stamp` exists.
