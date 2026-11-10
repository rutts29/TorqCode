# Core review 0.1.0: the fixes, proven

Findings F1 to F8 of `reviews/adversarial-0.1.0/core/findings.md` are fixed. Each one has a Go test that fails on 2870bfc (the commit the review read) and passes on this tree. F1, F3, F4 and F6 are also shown on the real `fleetd` and `fleet` binaries.

| File | What |
|---|---|
| `transcript.txt` | `scripts/proof/core-review.sh`, the real binaries. Last line `PASS: 1478 assertions`; the count is fixed, two full runs gave the same. Run with `CORE_REVIEW_LOGS=<main checkout>/.work` |
| `tests-before.txt` | The new tests run on 2870bfc with the tests copied in: 14 fail. The 5 that pass are guards: the no-gap facts, the deadlock branch of F8, and an existing test the filter matched. On 2870bfc the F1 check fires long before the narrower F2 window, so F2 also gets its own loop, `f2only_test.go.txt` (20,000 appends cut at 0 to 60 µs). It failed 2 of 3 runs there, with `cannot start a transaction within a transaction` at iterations 7,292 and 15,697 |
| `tests-after.txt` | The same tests on this tree: 19 pass, and the F2 loop passes 3 of 3 |
| `schema-upgrade-rerun.txt` | `scripts/proof/schema-upgrade.sh` on this tree (`FLEET_PROOF_INNER=1`, so its own transcript is untouched). A version-1 log replays, and then the new engine appends to it with no gap |
| `openlogs.go.txt` | The step-6 checker. It copies each event log, replays it with this tree's engine, and makes `Open`'s appends through the gap check |

## What the proof shows (real binaries)

- **1a, control.** The cut loop runs against the pre-fix fleetd. Within the first few cuts, health reports a `last_event_id` that stays below the log's max id: the F1 ghost. This shows the check in step 1 can fail.
- **1, F1/F2.** 240 `POST /v1/leases` requests are each cut by a raw socket client. The cuts fall between 0 and 3,000 µs after the request is sent, and every tenth is cut at 0. After each cut:
  - fleetd's `last_event_id` equals the log's max id, read by SQLite directly. The check retries for up to 2 s, because a request still in flight can make the two differ briefly, while a real divergence never closes.
  - The log's grants on the file match the board's.
  - If the cut request was written, a2 is denied and a1's retry under its key replays the same lease id (200, `replayed`).
  - If it was not written, a2 gets the file under a lease id that appears in the log exactly once, and a1's retry runs as a new request and is denied.

  Each cut is judged after a2's call and a1's retry, by what the log says, so fleetd's order of the three calls does not matter. Every 60 cuts, fleetd is stopped and started, and the board must come back identical. Every third written lease stays held, so the board compared at each restart is not empty. The per-cut check compares the log and the board for that file; the whole board is compared at the four restarts and in step 5. In this run 176 cuts were written and answered as written, 64 were refused before the write, and none were reported failed but written. The split varies from run to run; the assertion count does not.
- **2, F4.** A second release under a reused key on another lease id gets a 409, and that lease stays active. The same holds for extend. A retry of the first release still replays.
- **3, F6.** The key `clé-1` gets a 400 and nothing runs. The ASCII control `cle-1` replays on its identical retry.
- **4, F3.** The `lease_released` row is written into a stopped daemon's log, which leaves a lost Serve batch exactly as a crash between the two commits would. The pre-fix fleetd starts and leaves the ticket queued behind nothing (`409 ["queued",0,0]`). This tree's fleetd grants the ticket at start.
- **5.** A clean stop and start keeps the same board, and `last_event_id` equals the log's max id.
- **6.** 18 event logs open with this tree's engine with no gap. That is 16 logs kept from earlier proofs and reviews (one of them a version-1 log from the schema-upgrade proof) plus this proof's two. The originals are never touched.

## What is covered by Go tests only

- **F2** (BEGIN left open). The window is microseconds wide. `TestCancelledAppendIsAllOrNothing` makes a live append after each of 3,000 cut appends.
- **F3, live engine.** `TestReapServesATicketWhoseTurnCame` and `TestReleaseCutBeforeServeStillServes`.
- **F5.** `TestWaitOnATicketWhoseLeaseDiedIsDenied` (engine), `TestTicketWaitOnADeadGrantIsNotActive` (API: 409 `not_active` naming the lease), `TestLeaseWaitOnADeadGrantSaysNotActive` (MCP: says "not active", never "held").
- **F7.** `TestRejectedJobOfRevokedAgentFreesItsLease`.
- **F8.** `TestLapsedTicketOverwrittenReadsExpired` and `TestLapsedTicketEndedOnADeadlockDenial`.

F5, F7 and F8 on the real binaries were not asked for and were not done. F5 could be shown with a short `lease_ttl`.

## Rerun

`CORE_REVIEW_LOGS=/path/to/other/.work scripts/proof/core-review.sh` takes about 2 minutes, needs no containers, and uses well under 1 GB. `BEFORE` (default 2870bfc) names the pre-fix commit for steps 1a and 4.
