# Fleet console: proof

`scripts/proof/console.sh` (transcript: `transcript.txt`) runs the real `fleetd` and `fleet` binaries built from this tree. Three scripted agents (no model) take shared leases on one file and land two changes. A third change hits the line a landing changed and is rejected `rebase_conflict`, naming the file and the landing; another fails a test; a fifth parks for a person; the lane is paused. `fleet console` is then checked against the CLI view by view, against requests without its login, against write attempts and foreign origins, against a hostile goal, and through fleetd stopping and restarting. `--replay` is checked against the recorded agno S3-r2 measured run.

The page carries the product's new name, Fleet (the daemon tile reads `fleetd`). The commands it prints for a person stay `fleet ...` until the code rename, because a pasted command must work; one constant in `app.js` (`CMD`) flips them.

## Login

`fleet console` makes a random 32-byte key at start and prints it once inside the URL (`http://127.0.0.1:7474/?key=...`). The first request carrying the key gets an HttpOnly, SameSite=Strict cookie (named per console process, holding a MAC of the key, never the key) and a redirect to `/`, so the key leaves the address bar. Every other request without the cookie is answered 401 with a line saying to open the printed URL. fleetd's socket and token are the owner's only, and the console's TCP port is reachable by every local user; the key keeps that port from handing the owner's reads to them. The key is never logged, never in the page, never sent to fleetd. `--open` hands the browser a 0600 file that forwards to the keyed URL, so the key never appears on a command line. The Host, Origin and Sec-Fetch-Site checks still run first. The transcript redacts the key.

## Screenshots (`screens/`)

Real Chromium rendering, through the T3 preview browser, of the proof's own fleet (live) and of the agno run (replay), with all five embedded font faces confirmed loaded (`document.fonts.check`) before each capture:

| File | What |
|---|---|
| `live-agents-1280-dark.png`, `live-agents-1280-light.png` | Agents, both themes: a and b both in `calc.py` under shared leases, each card naming the other; a's goal is the hostile `<img src=x onerror=...>`, shown as text |
| `live-files-1280-dark.png` | Files: `calc.py` first, two agents, contended |
| `live-lane-rejection-1280-dark.png` | Landing lane: J5 parked at the head (stages up to verifying); J3 open with its rebase conflict, naming `calc.py` and each landing on it (J2 by b, J1 by a), stages failed at rebase; keyboard focus on the row |
| `live-timeline-event-1280-dark.png` | Timeline: J4's `job_rejected` open, its JSON exactly as the log keeps it |
| `live-needs-1280-dark.png` | Needs you: the exact `fleet land approve/reject J5` and `fleet queue resume` commands, each with Copy |
| `live-fleetd-down-1280-light.png` | fleetd stopped: Down, the socket named, and the fleet as last read kept on screen with its time |
| `live-lane-390-light.png`, `live-agents-390-dark.png` | Phone width, both themes |
| `replay-agno-event60-agents-1280-dark.png` | Replay scrubbed to event 60 of the measured agno run: agent-3 waits on agent-1's frozen exclusive lease, and agent-1's card shows the waiter; the lease-mode tile says "configured now" (config reloads are not in the log) |
| `replay-agno-event60-lane-1280-dark.png` | The same moment as the lane: J2 verifying (running stage), J3 just submitted, J1 landed |
| `replay-agno-event60-files-1280-light.png` | The same moment as the files view: `agent.py` contended, first (its lease-mode sub-line reads "as configured now", the wording before the 390 px fix) |
| `replay-overlap-told-1280-dark.png` | Replay of the overlap-warning proof's log (main checkout, read only) at event 96: a and b each told their work does not merge in `calc.py`, via hook and via call |
| `replay-overlap-lane-empty-rejection-1280-light.png` | Its lane: the empty-lane state, and J4's rebase conflict with the stage taken from the rejection reason |
| `replay-overlap-timeline-told-1280-light.png`, `replay-overlap-timeline-390-dark.png` | Its timeline with an `overlap_warned` event open, light; and at phone width with the replay bar (taken before the lease-mode sub-line was shortened to fit 390 px) |
| `*-before-fix.png` | What looking found and was fixed after it: at 390 px the six stage labels truncated and the lane ribbon clipped; in replay the lease-mode sub-line truncated; at 1280 px a long lane time ran into the stages |

Checked by script in the browser, not only by eye: no `<img>` element in the DOM while the hostile goal shows as text; `scrollWidth` equal to the viewport at 1280 and 390 px in every view; no Content-Security-Policy violation reported (a `securitypolicyviolation` listener) through tab changes, an expanded event and replay scrubbing; an open job row stays open and keeps keyboard focus across repaints; the page shows the fleet as last read while fleetd is down; a page whose console restarted (new key) is refused 401 until the new URL is opened; at 390 px every overflowing element sits inside its own scroll box (the files table, an event's JSON). The `--open` path was tried in Chromium by a page on `localhost` (another site) forwarding to the keyed `127.0.0.1` URL, as `--open`'s file does: it ended on `/`, logged in and live. `fleet console --open` itself did not run (this box has no display).

These browser checks were run by hand with the T3 preview tools; `console.sh` does not rerun them.
