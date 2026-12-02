# Security model

The threat is an agent that ignores its instructions, and test code written by one. What holds against it, each shown on the real binaries:

- **Scope is enforced at landing, not asked for.** A change that touches a file outside its lease is refused at submit, including an edit moved past the lease through a rename ([m2 step 4](proof/m2-transcript.txt), [review closure](proof/review-closure/transcript.txt)).
- **Trunk moves only to the commit that was verified.** The landing is a compare-and-swap on the trunk ref, and a stale fencing epoch is refused ([m2 step 7](proof/m2-transcript.txt)). A workspace cannot move trunk ([m4](proof/m4-transcript.txt)).
- **Test code cannot write its own verdict.** It runs in a container with no network and a read-only filesystem outside its work directory, under its own uid ([verifier isolation](proof/verifier-isolation/)).
- **Every call needs a token, and a human action needs the human token.** An agent cannot approve its own parked job over the socket ([review closure](proof/review-closure/transcript.txt)).
- **What one agent writes is data to the next.** Goals, paths and test ids reach other agents marked `agent_written` and cut to size, and the CLI prints them escaped ([surface review](proof/surface-review/README.md)).
- **The edit hook fails closed** when the daemon stays down ([operations](proof/operations/transcript.txt)).

Three of these were holes found by an adversarial review of v0.0.1 (a forged verdict, an approval without a token, the rename) and are closed. Known limits: code that manages to run inside the checker's reporter process is outside the fence; fleetd trusts the local user and the machine it runs on; one host only.
