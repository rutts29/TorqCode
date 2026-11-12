# fleet console: proof

`scripts/proof/console.sh` (transcript: `transcript.txt`) runs the real `fleetd` and `fleet` binaries built from this tree. Three scripted agents (no model) take shared leases on one file and land two changes. A third change hits the line a landing changed and is rejected `rebase_conflict`, naming the file and the landing; another fails a test; a fifth parks for a person; the lane is paused. `fleet console` is then checked against the CLI view by view, against write attempts and foreign origins, against a hostile goal, and through fleetd stopping and restarting. `--replay` is checked against the recorded agno S3-r2 measured run.

## Screenshots (`screens/`)

Real Chromium rendering, through the T3 preview browser, of the proof's own fleet (live) and of the agno run (replay):

| File | What |
|---|---|
| `live-agents-1280-light.png` | Agents: a and b both in `calc.py` under shared leases, each card naming the other; a's goal is the hostile `<img src=x onerror=...>`, shown as text |
| `live-lane-conflict-1280-light.png` | Landing lane: J5 parked at the head; J3 open with its rebase conflict, naming `calc.py` and each landing on it (J2 by b, J1 by a); keyboard focus ring on the row |
| `live-needs-1280-dark.png` | Needs you, dark: the exact `fleet land approve/reject J5` and `fleet queue resume` commands, each with Copy |
| `live-fleetd-down-1280-light.png` | fleetd stopped: Down, the socket named, and the fleet as last read kept on screen with its time |
| `live-lane-390-light.png`, `live-agents-390-dark.png` | Phone width, both themes |
| `replay-agno-event60-agents-1280-dark.png` | Replay scrubbed to event 60 of the measured agno run: agent-3 waits on agent-1's frozen exclusive lease, and agent-1's card shows the waiter |
| `replay-agno-event60-files-1280-light.png` | The same moment as the files view: `agent.py` contended, first |
| `*-before-fix.png` | What the first look found and was fixed after it: truncated words in the overview strip, an idle card's edge, the sticky header taking a quarter of a phone screen, the job row's goal column collapsing at 390 px |

Checked by script in the browser, not only by eye: no `<img>` element in the DOM while the hostile goal shows as text; `scrollWidth` equal to the viewport at 1280 and 390 px in every view captured; an open job row stays open and keeps keyboard focus across repaints; the page reconnects by itself after the console restarts and after fleetd restarts.

These browser checks were run by hand with the T3 preview tools; `console.sh` does not rerun them.
