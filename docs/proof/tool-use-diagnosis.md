# Why benchmark agents edit through Bash (2026-11-06)

The question: three real harness runs showed zero `Read` and `Edit` calls. Is the container steering agents away from normal tools?

**Answer: mostly no.** Container, env vars, disallowed tools, `CLAUDE.md`, permission mode, the operator's real home, model and effort do not change it: on this task, Claude Code 2.1.319 in `-p` mode edits with shell heredocs almost everywhere. One harness detail was found: `Glob` and `Grep` are offered only when `--allowedTools` names them. Ordinary sessions on this machine do not get them either (consequence 1), so it is not a distortion.

Method: `scripts/proof/tool-use-diag.py print-empty-end`, on the host, not in a container: the same binary and task (workload 1's print-empty-end, 5 changed source lines), one change per variant, isolated `HOME` except `real-home`, 2 or 3 runs each. Tool calls are summed over a variant's runs.

```
variant                  mode               Grep offered runs  Bash Read Grep Edit Write other  mean$
accept-edits             acceptEdits        False           2    18    0    0    0     0     0  0.101
bypass-normal-tools      bypassPermissions  True            3    24    5    3    4     0     0  0.107
default-allowed          default            True            2    16    3    2    1     0     0  0.112
dontask-m3style          dontAsk            True            2    20    3    2    0     0     0  0.148
harness-flags-iso-home   bypassPermissions  False           2    14    0    0    0     0     0  0.105
high-effort              bypassPermissions  False           2    32    0    0    1     0     1  0.164
no-claude-md             bypassPermissions  False           2    20    0    0    1     0     0  0.101
no-disable-env           bypassPermissions  False           2    15    0    0    1     0     0  0.093
no-disallowed            bypassPermissions  False           2    16    0    0    0     0     0  0.100
no-effort-flag           bypassPermissions  False           2    14    0    0    0     0     0  0.097
opus                     bypassPermissions  False           2    21    0    0    1     0     0  0.264
real-home                bypassPermissions  False           2    25    0    0    2     0     2  0.252
```

What this shows:

- Bypass with the harness's flags reproduces outside the container: 0 Read, 0 Edit. So the sandbox is not the cause.
- Naming the tools in `--allowedTools` makes `Grep` and `Read` appear (0 to 5 Read, 0 to 3 Grep over 3 runs) and costs about the same. `Edit` stays rare, 4 of 36 calls. Three of those 4 are in one run.
- Permission mode alone (`acceptEdits` with only Bash allowed) changes nothing.
- M3's agents did use Read and Edit (t1: 5 Read, 4 Edit). They ran with the same model, with the tools named, and with fleet's protocol text, which talks about edits and says Bash edits are not checked when made. The three modes above without that text use Edit 0 to 4 times, so that text is the likely reason. This is not separately tested.

Limits: n is 2 or 3 per variant, on one very small task, and not an interactive TTY. Tool mix may change on larger tasks; the S0 calibration on workload 2 reports it.

Consequences:

1. **No flag change (the earlier `--allowedTools` recommendation is withdrawn).** `docs/proof/tool-use-local-sessions.md` counts this machine's 26 long Claude Code sessions: Bash is 60% of calls, Grep and Glob appear in 0 of 26, Edit and Write are a median 5%. So shell-heavy work is the normal behaviour and the harness is not distorting it. All setups run with the default tool set and full access.
2. **A confound to report:** fleet's protocol text may shift the tool mix in S3 relative to the baselines. Compare tool counts per setup in the pilot.
3. **The product decision stands on evidence:** an edit hook sees few headless edits, so the guarantee cannot rest on it. Enforcement belongs at commit, at `land_submit` and on any fleet tool call.
