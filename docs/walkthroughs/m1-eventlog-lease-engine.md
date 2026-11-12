# Walkthrough 1: event log, leases, engine

This walks the milestone 1 core in reading order, at commit `2a67f96`. Line numbers refer to that commit (`git show 2a67f96:<path>`); later milestones move lines, so function names are given too. The three files are about 1,200 lines and they are the part to know cold.

Read it with the code open. Each section ends with the questions a reviewer is likely to ask and the short answer.

## The shape in one paragraph

Every change to fleetd's state is an **event** appended to one SQLite table. The in-memory state (who holds which lease, who is waiting) is a **projection**: a fold of those events. A request becomes a **command**; a pure function `Decide(state, command, now)` returns the events it produces; the **engine** appends them in one transaction and then folds them into the state with `Apply`. On start the engine replays the whole log before it accepts anything. There is one mutex and one database connection, so there is exactly one order in which things happen.

```
request ──► engine.exec ──► lease.Decide(state, cmd, now) ──► []Event
                 │                                              │
                 │          eventlog.Append (BEGIN IMMEDIATE) ◄─┘
                 │                     │
                 └── state.Apply(ev) ◄─┘      (same code runs at replay)
```

---

## 1. `internal/eventlog/eventlog.go` (147 lines)

**Lines 19–28, `Event`.** One row. `ID` is SQLite's rowid and is the global order of everything. `SchemaVersion` is on every row from day one so an old log can be read by newer code. `Payload` is opaque JSON: the log does not know what a lease is.

**Lines 30–37, `ErrDuplicateKey` and `Key`.** The `idempotency_key` column is `UNIQUE`. One request can produce several events (a renewal plus a grant, say), and a unique column holds one key per row, so row *n* of request `K` gets key `K#n`. A request's rows are then exactly the keys with prefix `K#`.

**Lines 39–41, `Log`.** A struct holding one `*sql.DB`. No package-level state.

**Lines 43–56, schema.** One table. `AUTOINCREMENT` matters: without it SQLite may reuse a rowid after the highest row is deleted; with it ids only grow. The two triggers make `UPDATE` and `DELETE` fail *inside the database*, so "append-only" is enforced by the store, not by convention in Go code.

**Lines 58–74, `Open`.** The DSN sets three pragmas: WAL (readers do not block the writer, and a crash leaves either the whole transaction or none of it), `synchronous(FULL)` (an acknowledged append has reached disk), and a busy timeout. `SetMaxOpenConns(1)` is the single-writer rule: `database/sql` is a pool, and two pooled connections writing to SQLite give `database is locked`. Line 67 reads the journal mode back and refuses to run if it is not WAL: a pragma that silently did not apply is the kind of thing that passes tests and loses data later.

**Lines 79–113, `Append`.** Takes the one connection, issues `BEGIN IMMEDIATE` as a statement, inserts every event of the batch, commits. `IMMEDIATE` takes the write lock at `BEGIN`; the default deferred transaction takes it at the first write and can fail half-way with `SQLITE_BUSY`. On any insert error it rolls back (with `context.WithoutCancel`, so a cancelled request still rolls back) and maps the unique-constraint error to `ErrDuplicateKey`. All or nothing: a command's events are never half-recorded.

**Lines 115–125, `Since` and `ByIdempotencyKey`.** `Since` pages forward by id; replay and the future digest cursor both use it. `ByIdempotencyKey` is a range scan on the unique index: `'#'+1` is `'$'`, so `key >= "K#" AND key < "K$"` is exactly the prefix `K#`.

**Lines 127–147, `query`.** Plain scan loop. Timestamps are stored as RFC 3339 text and parsed back; a row that does not parse is an error, not a skipped row.

Questions:
- *Why SQLite and not Postgres or files?* One host, one writer, transactions and durability for free, zero services to run. The log sits behind a small API, so a Postgres log is a later swap for multi-host.
- *Why is the single connection enough?* fleetd's own logic takes microseconds; the slow things are git and test runs. Serialising writes costs nothing measurable and removes a whole class of bugs.
- *What is the order of events?* The rowid. Nothing else (not timestamps) is used for ordering.

---

## 2. `internal/lease/lease.go` (262 lines): state and `Apply`

**Lines 17–39, `Status` and `canMove`.** Four states. `canMove` is the whole transition table:

| from | to |
|---|---|
| active | frozen, released, expired |
| frozen | active, released |
| released, expired | nothing (terminal) |

(Since 0.0.3 there is a fifth status, `evicted`, also terminal: the human took the lease back with `fleet lease evict`, section 6 of the 0.1.0 walkthrough.) Terminal states are what make expiry safe: once a lease is `expired` it can never be renewed or revived over a lease granted after it. The `exhaustive` linter fails the build if a new status is added and a switch does not handle it.

**Lines 41–53, `Check`.** A pytest node id plus `keep` or `establish`. Stored on the lease now, enforced by the verifier in milestone 2.

**Lines 55–66, `Lease`.** `Paths` are patterns for existing files, `NewPaths` for files the agent will create. Both take part in overlap, which is how two agents planning to create the same file are caught. `Epoch` is the fencing token.

**Lines 68–80, `Live`.** The only definition of liveness, and it is a function of `(lease, now)`, not a stored flag. Frozen is live whatever the clock says. Active is live only if `ExpiresAt` is set and in the future: **a missing expiry counts as expired**. That one line is the fix for the bug found in Gas Town's Refinery, where a claim with no timestamp was held forever.

**Lines 82–95, `Patterns` and `Covers`.** Helpers; `Covers(path)` is what the edit hook and the landing scope check will call.

**Lines 97–109, `Policy`.** TTL (30 minutes), renew step, pattern cap (32), hot files. Policy is configuration, not derived from events: changing the TTL changes future grants, never past ones, because every grant event carries its own `expires_at`.

**Lines 111–130, `Wait` and `State`.** The projection. Five fields: policy, the highest epoch handed out, agents (name → SHA-256 of the token; the token itself is never stored), every lease ever granted by id, and the blocked requests. `Wait` stores what the agent *wants*, not who blocks it: the wait-for edges are computed from the wanted patterns against live leases each time, so they cannot go stale.

**Lines 132–190, `Apply`.** A switch over event types that mutates the state. Three things to notice:
1. It never reads the clock. Expiry times come out of the events. So replaying the log gives the same state on any machine at any time.
2. It validates. A grant whose epoch is not higher than the current one, a renewal of a lease that is not active, a move the table forbids: each returns `ErrCorrupt`. A log that does not replay cleanly stops the daemon instead of silently diverging.
3. `daemon_started` clears `Waits` that were logged before tickets. At this commit a blocked request was a held connection and did not survive a restart; since 0.0.2 a ticket outlives the call and keeps its place across a restart (section 3b).

**Lines 192–203, `move`.** The one place a status changes, guarded by `canMove`.

**Lines 205–241, patterns and `Overlap`.** This is the function to be able to derive on a whiteboard.

A pattern is a literal path (a file, or a directory and everything under it) or a glob. `literal(p)` is the part before the first glob metacharacter. The claim: *every path a pattern covers starts with its literal.* So if some path is covered by both `p` and `q`, that path starts with both literals, which forces one literal to be a prefix of the other. `Overlap` therefore reports overlap when one literal is a prefix of the other.

- It can be wrong in one direction only. `rich/*.py` and `rich/sub/x.py` are reported as overlapping although `*` does not cross `/`. That costs a wait. It never misses a real overlap, which would cost a conflict.
- `rich/exp*.py` and `rich/export*.py` have literals `rich/exp` and `rich/export`: prefix, so overlap. That is the add/add case from the adversarial review.
- Two plain literals get the exact answer (line 229): equal, or one is a directory containing the other. `rich/table.py` and `rich/table.pyi` do not overlap, because the comparison adds the `/`.

General glob intersection is a hard problem people get wrong; this trades a few unnecessary waits for a rule that fits in three lines and has a proof. The property test checks it against the real matcher: for random patterns and random paths, if a path matches both patterns then `Overlap` must be true.

`Covers` (line 235) is the other direction, pattern against a concrete path, and uses the `doublestar` library for globs.

**Lines 243–262, `normalize` and `isHot`.** Patterns are cleaned and rejected if absolute or escaping the repo (`../`). Hot files (CHANGELOG.md by default) are never leased; they are merged by rule at landing, otherwise every task would queue on one file.

Questions:
- *Why is liveness computed and not stored?* A stored "expired" flag needs something to flip it on time. Computing it from `(state, now)` means a crashed reaper cannot leave a dead lease looking alive.
- *What happens if two agents ask for the same file at the same instant?* There is no same instant: the engine handles one command at a time. The second one sees the first one's lease.
- *Is your overlap check exact?* No, deliberately. It is sound: no false negatives. Say which direction it errs and why that direction is the cheap one.

---

## 3. `internal/lease/decide.go` (508 lines): commands and `Decide`

**Lines 11–43, event types and `Event`.** Thirteen event types, one struct with optional fields. `lease_granted` and `lease_extended` carry the *whole* lease after the change, so applying them is an overwrite, not a patch.

**Lines 45–76, `Reason`, `Denial`, `Blocker`.** A refusal is data: the reason, and for a conflict, who holds the paths, for what goal, and when they free up. `FreeAt` is zero for a frozen blocker, because it frees when its landing resolves, not on a clock.

**Lines 78–123, `WaitMode` and commands.** Commands are plain structs implementing `Actor()`. `Touch` is "this agent made some authenticated call": it only renews. `Reap` and `Start` come from the daemon itself.

**Lines 133–179, `Decide`.** Entry point. First the actor must be a registered agent (or the daemon). Then a type switch routes to a helper. Two rules to remember:
- **Policy refusals are events, errors are for nonsense.** "Someone else holds that file" is a `lease_denied` event, recorded and counted. "Unknown lease id" is an error and writes nothing.
- `Decide` does not mutate. It reads the state and returns events.

**Lines 181–232, `acquire`, `extend`, `grow`.** Acquire and extend are the same operation: add patterns to a lease (a brand-new one, or one already held). `grow` in order:
1. Line 198: one blocked request per agent.
2. Line 201, `clean`: normalise patterns, drop hot files, de-duplicate.
3. Line 205: renew the agent's other leases (any call renews).
4. Lines 213–223: refuse if extending someone else's lease, a lease that is not active and live, too many patterns, or a root glob without human approval.
5. Line 224, `conflicts`: find live leases of *other* agents that overlap. If any, hand over to `blocked`.
6. Lines 228–231: otherwise grant. The epoch is `s.Epoch+1`, the expiry is `now + TTL`, and the event carries the full lease.

The lease id is `L<epoch>`, unique because epochs are.

**Lines 234–261, `transition`.** Release, freeze, unfreeze: holder only, table-checked. Line 245 refuses to freeze a lease that has already lapsed: you cannot submit work under a lease you no longer hold.

**Lines 263–304, `blocked`.** What a conflicting request becomes:
- If this agent was already picked as a deadlock victim: denied with `deadlock`.
- `NoWait`: denied (`conflict`, or `timeout` if it had been waiting).
- A retry inside an existing wait: nothing, stay quiet.
- A new wait: first check whether waiting would close a cycle (below). If the requester is the youngest in the cycle, deny it now. Otherwise mark the youngest as victim and record `wait_started`.

**Lines 306–347, `cycle` and `youngest`.** Deadlock detection. Nodes are agents. An edge runs from a waiting agent to each agent holding a live lease that overlaps what it wants. `cycle` is a depth-first walk from the requester's blockers looking for a path back to the requester. Any new cycle must pass through the requester, since the graph had none before. The victim is the member holding the highest-epoch lease: the youngest work is the cheapest to redo. The victim is told to release or land what it has.

**Lines 349–387, `Blockers`, `blockersOf`, `conflicts`.** `conflicts` has the subtle line: when a grant finds an overlapping lease of someone else that is `active` but lapsed, it emits `lease_expired` for it *in the same batch as the grant*. That makes the lapse permanent in the log. Without it, a wall clock stepping backwards could make the old lease look live again next to the new one.

**Lines 389–405, `renewals`.** Push the agent's live leases to `now + TTL`, but only when that moves the expiry by at least the renew step, so a burst of hook calls writes one event, not hundreds. A lapsed lease is never renewed.

**Lines 414–455, `clean` and `refuse`.** Input hygiene and the caps: at most 32 patterns, and no pattern with an empty literal (`**`, `*.py`) unless a human approved it on the CLI, so one agent cannot lease the whole repo.

**Lines 457–508, helpers.** `stamp` truncates times to what survives a JSON round trip (UTC, milliseconds), so a replayed state is deeply equal to the live one. That equality is what the replay property test asserts.

Questions:
- *What is the fencing epoch for?* It is a number that only goes up, stamped on every grant and extension. A submission carries the epoch it was made under; at landing fleetd checks the lease still has that epoch. An agent that stalled, lost its lease, and woke up later cannot land stale work. In single-process v0 it guards against exactly that stale submission; it becomes load-bearing with several processes or hosts.
- *Who renews a lease?* Any call the agent makes. Nobody has to remember to heartbeat. A blocked agent's own leases are renewed by the wait loop.
- *How do you avoid deadlock?* Detect, do not prevent: a wait-for graph kept in the same state, a cycle check when a wait starts, youngest lease loses.
- *Why is a denial an event?* The benchmark counts them, and "why was I refused" is then answerable from the log.

---

## 3b. Tickets (0.0.2, after the pilot and review C/F): `internal/lease/decide.go` `enqueue`, `serve`, `TicketStatus`

The pilot showed what a blocked `lease_acquire` was: a wait with no place in line, where every waiter woke on release and the first request to reach the engine won. One fastmcp agent asked for `server.py` eleven minutes after another and got it first; the earlier one never landed. 0.0.2 replaces the wait with a ticket.

- **`enqueue` (decide.go:580).** A blocked request that asked to wait takes a ticket: the existing `wait_started` event now carries `Ticket` (a counter in state, `s.Tickets + 1`), the full request (`Lease`) and an expiry one TTL out. Before taking the place it runs the deadlock check (`cycle`, `youngest`): tickets add wait-for edges, every cycle goes through the requester, and the youngest member (highest held epoch) is the victim, dropped in the same batch; if that is the requester, the denial says `Deadlock`.
- **Order.** Tickets are ordered by their number, which is the order of their events. A new request with no ticket sits behind every live ticket that overlaps its paths, so a newcomer cannot jump the queue. A denial carries `ticket`, `position`, the holders, and the tickets ahead (`Ahead`, decide.go:779).
- **`serve` (decide.go:609).** After any batch that frees paths, the engine runs one pure `Serve` command in the same lock. It walks live tickets oldest first and grants each one that no live lease of another agent overlaps and no older ticket still waiting overlaps either (`before` holds both). That second clause is strict first-come-first-served: a younger ticket whose paths are free still waits if an older ticket wants any of them. It removes starvation and costs throughput on a contended hub (hub grants at N=100 fell from 51–68 to 34 while landings held; the S3 rerun measures it on real agents). A grant from a ticket lives for `min(TTL, 2 × RenewStep)` until the agent's next call renews it, so a waiter that went away holds the paths for minutes, not thirty.
- **Life of a ticket.** One TTL from the agent's last call, renewed like its leases (`renewals`); it ends when granted, dropped (`POST /v1/leases/tickets/{id}/drop`), chosen as a deadlock victim, or when its TTL passes.
- **`TicketStatus` (decide.go:677)** answers the blocking route `GET /v1/leases/tickets/{id}/wait`: granted (the lease as it is now), ended (a denial naming why), or queued (its place, the holders, the tickets ahead). The route blocks server-side and renews the ticket each renew step, so an agent can wait for free: one call, no polling.
- **Purity kept.** `enqueue` and `serve` take `now`; `Apply` still never reads the clock; the rapid property test checks after every step that grants come in ticket order, no grant passes an older overlapping ticket, no servable ticket is left waiting, and no two live leases overlap.

Also in 0.0.2, same package: the open-lease set and pattern index (per agent) that `blockersOf`, `renewals`, `conflicts`, `checkEdit` and `Reap` use instead of scanning every lease ever granted; `Leases` and `Jobs` stay as by-id maps and are never scanned per command (`BenchmarkCommandsAtHistory`: 583 µs at 10k events, 560 µs at 50k). Lease ids compare numerically (lease.go:482).

## 4. `internal/engine/engine.go` (312 lines): the one write path

**Lines 21–35, `Result` and errors.** A result is rebuilt from events, which is what lets a retried request get the same answer from the log.

**Lines 37–48, `Engine`.** The log, an injected clock, and under one mutex: the state, the last event id, the last time handed out, a `broken` flag, and `changed`, a channel that is closed and replaced on every append (a broadcast: everyone waiting on it wakes).

**Lines 50–86, `Replay` and `Open`.** Replay pages through the log from id 0 and applies every event; any failure aborts start-up. `Open` replays **first**, and only then appends `daemon_started`. No side effect can run against half-built state.

**Lines 88–124, `Do`.** Runs a command. Without a wait it is one call to `exec`. With a wait, and if the first attempt neither granted nor denied, it loops: sleep until something changes, a blocker's TTL runs out, or the deadline passes; then try again in `KeepWaiting` mode. On deadline it retries once more with `NoWait`, which turns the wait into a recorded `timeout` denial. If the client disconnects, it still records `wait_ended(cancelled)` using a context that ignores the cancellation, so the log never shows a wait that nobody is in.

**Lines 126–171, `exec`.** The heart of the daemon, in order, all under the mutex:
1. If the state is broken, refuse.
2. First attempt of a request: look the idempotency key up; if it has rows, answer from them and stop.
3. `now := e.now()`; `Decide`.
4. Encode each event; key them `key#seq`.
5. `Append` in one transaction. If this fails, nothing in memory has changed.
6. `Apply` each event. If `Apply` fails here, memory and log disagree: mark the engine broken so every later request fails loudly until a restart replays.
7. Close and replace `changed` to wake waiters.

The order *append, then apply* is the durability rule: memory never holds something the log does not.

**Lines 173–211, `replayed` and `outcome`.** Rebuild a result from stored rows. A retry of a request whose wait is still in progress gets `ErrInProgress` (HTTP 409) instead of a second wait.

**Lines 213–227, `wakeup`.** How long a waiter may sleep: until its earliest blocker's expiry, and never longer than the renew step, so its own leases keep getting renewed.

**Lines 229–239, `now`.** The clock never goes backwards: it returns the later of the wall clock and the last time it handed out, and on restart it starts from the last event's timestamp. This was added because the build host's clock really did step back half a second during testing.

**Lines 241–285, `View`, `Await`, `Events`, `RunReaper`.** Read access under the lock; a predicate wait (used later by `land_wait`); the reaper, which records expiries for the audit trail and wakes waiters. Grants never depend on the reaper having run.

**Lines 287–312.** Random keys, decoding a row back into an event (unknown schema versions are an error), and setting the wait mode on a command.

Questions:
- *What if fleetd is killed between the append and the apply?* Nothing is lost: on restart the event is in the log and replay applies it. The client did not get an answer; it retries with the same idempotency key and gets the recorded outcome.
- *What if it is killed before the append?* The transaction did not commit; the request never happened; the retry runs fresh.
- *Who makes idempotency keys?* The API layer, per request. Never the model: a model that retries a tool call would invent a new key.
- *Why one mutex instead of finer locks?* Correctness is the product. The critical section is microseconds of logic plus one fsync; the workload is a handful of requests per second at most.

---

### 4b. Engine changes in 0.0.2

- **Idempotency keys are bound to (agent, command kind)** (engine.go:172): a key replayed by another agent or another command gets 422 `ErrKeyReused` (review B5). A replay is answered from state, not from the type of the key's last row: a wait cut by a crash or a departed client re-enters the wait or returns the current decision under the same key (review B3/B4; the 409-forever and the empty replay are gone).
- **Keyed wake-ups** (`Await`, engine.go:351): the broadcast channel is gone. A lane step wakes the queue and that job's waiters; a ticket's end wakes only that ticket's waiter; renewals and edit checks wake nobody.
- **The clock rule** (engine.go:329): daemon time is the wall clock except when the wall clock goes back, when time keeps running from where it was at the monotonic rate, so it never freezes (review E found a 2-hour freeze after a forward step and a correction).
- **Digest window** (state.go): the newest 1,024 landings are kept in memory and rebuilt on start; the log is read only for a cursor older than that.
- **Actors** (`internal/api`): every call needs a token or gets 401; registering agents and the human-only actions (approve a parked job, accept trunk, `human_approved` leases, `exported`) need the human token in `.fleet/human.token` (0600, created by fleetd before the socket exists); `human_approved` is read from the `X-Fleet-Human` header's token and never from the body (review A, F2/F3).

## 5. How it is tested, and how it was proven

- **Property tests** (`internal/lease/*_test.go`, library `rapid`): random command sequences with a fake clock, checking after every step that no two live leases of different agents cover the same concrete path, epochs only rise, a missing expiry is never live, frozen leases outlive their TTL and block grants, a non-holder can never change a lease, hot files never appear in a lease, caps hold, and every wait-for cycle is refused with a victim. The builder then broke the code on purpose in about ten ways; the tests caught each, and they also found one real bug (a pattern listed as both existing and new was counted twice against the cap).
- **Replay property** (`internal/engine`): after any random sequence through a real SQLite file, a fresh engine opened on that file has state deeply equal to the live one.
- **The proof** (`scripts/proof/m1.sh`, transcript in `docs/proof/m1-transcript.txt`): the real `fleetd` and `fleet` binaries against a real Rich checkout. It covers init with a bare trunk, grant and denial with the holder's name and goal, add/add detection, a blocked acquire that is granted on release, a deadlock broken with a named victim, `kill -9` and restart with an identical board and higher epochs afterwards, TTL expiry and re-grant, and the same idempotency key sent twice producing one event. 69 assertions; any mismatch exits non-zero.

## 6. What to be able to do closed-book

1. Draw the request path (section "The shape") and say what is durable at each arrow.
2. Write the `events` table and say why each column exists.
3. Write `Live`, `canMove` and `Overlap` from memory and prove `Overlap` cannot miss.
4. Walk a grant: caps, conflicts, epoch, expiry, the event.
5. Explain fencing with the stalled-agent story.
6. Draw a two-agent deadlock, the wait-for edges, and which agent loses and why.
7. Explain the three crash points in `exec` and what a retry sees in each.
