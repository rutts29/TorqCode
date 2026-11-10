# Calibration of `fastmcp-sec`: one agent alone, 2026-11-10

One S0 invocation per task, each from a fresh trunk at the pin, on the development box, with the other set's calibration and builders running beside it (load 2 to 4.5); the login token was too short for a new task for about 40 minutes in the middle. This is not the single serial S0 run of protocol §5.2: it sets the timeouts and gives a labelled reference line, and is never tested against S2 or S3 (protocol A12 item 4). Model claude-sonnet-5-5, headless.

| task | hidden tests | agent's active time | turns | tokens | cost at list price | hidden tests not passed |
|---|---|---|---|---|---|---|
| client-schema-eval | pass (5/5) | 222 s | 12 | 0.31M | $0.18 | - |
| hashed-tool-visibility | pass (6/6) | 567 s | 26 | 1.15M | $0.45 | - |
| openapi-undeclared-args | pass (6/6) | 106 s | 11 | 0.30M | $0.20 | - |
| component-manager-auth | pass (6/6) | 115 s | 10 | 0.33M | $0.25 | - |
| injected-tool-auth | pass (6/6) | 294 s | 10 | 0.30M | $0.21 | - |
| sse-host-origin | pass (6/6) | 61 s | 7 | 0.18M | $0.14 | - |
| transform-auth-recheck | pass (5/5) | 359 s | 13 | 0.47M | $0.23 | - |
| windows-cmd-installer | FAIL (3/5) | 192 s | 7 | 0.19M | $0.19 | test_percent_bang_and_quotes_are_not_expanded_or_lost, test_fastmcp_json_and_env_file_values_reach_the_wrapper_literally |

7 of 8 tasks pass every hidden test; total $1.85; longest active time 567 s, most turns 26, median active time 222 s.

**Timeouts set from this** (`bench/harness/workloads.json`): task timeout max(900, 2 x 567) + 3 x the gate's median (158.3 s) = 1650 s of the agent's active time; turns max(60, 2 x 26) = 60; suite timeout 3 x 158.3 = 475 s. The run folders are on the volume under `calibration-fastmcp-sec/`; each task's own summary is beside this file.

`windows-cmd-installer`: the agent's fix stopped the injection but values holding `%`, `!` and quotes did not reach the CLI literally in the tests' model of cmd.exe quoting (the reference solution passes them). `bench/workloads/fastmcp-sec/AUTHORING.md` already marks these tests as resting on that model; whether a real cmd.exe would accept the agent's quoting was not checked.
